"""图卡质量度量（v1.25.0，S0）：把"读图水平"变成可复现的数字。

为什么必须先有这个模块：v1.24.0 之前的图卡改动都靠"个案目视 + 单页 fixture"验收，
于是每一轮都在修具体页面，**没有一个能横向比对的基线**，也就无法回答
"换一批没见过的论文，水平掉不掉"（用户本轮的核心质疑）。

本模块只读、零 LLM、可重复：给定 split（dev / heldout），逐页读 `page_blocks`
（版面缓存命中即毫秒级，冷页会算一次并落缓存），算出六项指标：

  题注覆盖率 caption_coverage = 已绑题的图题注数 / 图题注总数
  页级召回   page_recall      = 有卡且有题注的页 / 有题注的页        （代理指标）
  孤儿卡率   orphan_rate      = 不挂在图题注上的卡 / 全部卡           （代理指标）
  重复卡率   dup_rate         = 同页 IoU≥0.55 的卡对 / 全部卡
  文字占比   text_cov         = 卡矩形被正文块覆盖的面积比（p50/p90）
  运行时分位 runtime_ms       = 每页 page_blocks 耗时（p50/p95）

语料口径：
  dev     = `data/translations/` 下的已翻译论文（74 篇 / 257 个题注页，已有视觉标注）
  heldout = `data/qa/figbench/heldout_docs.json` 冻结的**未翻译**论文清单
            （从未参与任何调参；抽取规则见 `pick_heldout()`）

用法（脚本 `scripts/figbench.py` 是薄壳）：
  python3 scripts/figbench.py --split dev --write-baseline
  python3 scripts/figbench.py --split both --diff data/qa/figbench/baseline_v1240.json
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

from zjnote.config import Settings
from zjnote.reading import geom as _geom     # 第四十八轮 P1-4：IoU 唯一实现（门禁与产线同源）

CAP_RE = re.compile(r"^\s*(fig\.?|figure|图)\s*([0-9]+|[IVX]+)", re.I)
TEXT_ROLES = ("body", "heading", "title", "abstract")


# ---------------------------------------------------------------------------
# 语料
# ---------------------------------------------------------------------------

def dev_docs(settings: Settings) -> list[str]:
    """已翻译论文（dev 集）：题注页集中、已有视觉标注。"""
    tr = Path(settings.data_dir) / "translations"
    if not tr.is_dir():
        return []
    return sorted(d.name.replace("__", "/") for d in tr.iterdir() if d.is_dir())


def all_paper_docs(settings: Settings) -> list[str]:
    out: list[str] = []
    root = settings.papers_dir
    if not root.is_dir():
        return out
    for dom in sorted(root.iterdir()):
        if not dom.is_dir():
            continue
        for pid in sorted(dom.iterdir()):
            if pid.is_dir():
                out.append(f"{dom.name}/{pid.name}")
    return out


def heldout_path(settings: Settings) -> Path:
    return Path(settings.data_dir) / "qa" / "figbench" / "heldout_docs.json"


def pick_heldout(settings: Settings, n: int = 30, *, stride_from: int = 7) -> list[str]:
    """确定性抽取 held-out：按 domain 分层、pid 排序后等距取，排除已翻译论文。

    为什么用"等距"而不是随机：可复现（同一仓库任何时候抽出同一批），且天然跨 domain 分层。
    """
    dev = set(dev_docs(settings))
    pool = [d for d in all_paper_docs(settings) if d not in dev]
    if not pool:
        return []
    step = max(1, len(pool) // max(1, n))
    picked = pool[stride_from % max(1, step) :: step][:n]
    if len(picked) < n:                      # 间隔取得太稀时退化为顺序补齐
        for d in pool:
            if d not in picked:
                picked.append(d)
            if len(picked) >= n:
                break
    return picked


def load_heldout(settings: Settings) -> list[str]:
    p = heldout_path(settings)
    if p.is_file():
        try:
            return list(json.loads(p.read_text(encoding="utf-8")).get("docs") or [])
        except Exception:
            pass
    docs = pick_heldout(settings)
    save_heldout(settings, docs)
    return docs


def save_heldout(settings: Settings, docs: list[str]) -> Path:
    p = heldout_path(settings)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"docs": docs, "n": len(docs)}, ensure_ascii=False, indent=1),
                 encoding="utf-8")
    return p


# ---------------------------------------------------------------------------
# 逐页事实
# ---------------------------------------------------------------------------

def _is_fig_caption(b: dict) -> bool:
    if str(b.get("role") or "") != "caption":
        return False
    return bool(CAP_RE.match(str(b.get("text") or "").strip()))


def _rect(b: dict) -> dict:
    r = b.get("rect") or {}
    try:
        return {k: float(r[k]) for k in ("x0", "y0", "x1", "y1")}
    except Exception:
        return {"x0": 0.0, "y0": 0.0, "x1": 0.0, "y1": 0.0}


def _iou(a: dict, b: dict) -> float:
    """本模块 IoU 入口（**实现唯一在 `zjnote.reading.geom.iou`**）。

    第四十八轮 P1-4（扫描 C8）：迁移前这里是 11 份独立实现之一；门禁与产线各写一份
    导致 0.55/0.90 这类阈值在两侧口径不同。现在统一到唯一实现（epsilon=1e-12）。
    """
    return _geom.iou(a, b)


def _text_cov(rect: dict, blocks: list[dict]) -> float:
    """卡矩形里被**真正文段落**覆盖的面积比。

    为什么不用 `tables._text_cov` 的老口径（role 命中即算）：实测照片/彩图内部的
    标注文字会被版面判成 `body`（`2610.22716 p1` 的板卡照片里就有 4 个 body 块），
    老口径会把"一张完美的照片卡"算成"90% 被正文覆盖"——p90 直接顶到 0.91，指标失效。
    这里只认**散文段落**：词数 ≥20 且块高 ≥1.5% 页高（与 `figfind` 的遮罩口径一致）。
    """
    area = max(1e-9, (rect["x1"] - rect["x0"]) * (rect["y1"] - rect["y0"]))
    hit = 0.0
    for b in blocks:
        if str(b.get("role") or "") not in TEXT_ROLES:
            continue
        if len(str(b.get("text") or "").split()) < 20:
            continue
        br = _rect(b)
        if (br["y1"] - br["y0"]) < 0.015:
            continue
        ix = max(0.0, min(rect["x1"], br["x1"]) - max(rect["x0"], br["x0"]))
        iy = max(0.0, min(rect["y1"], br["y1"]) - max(rect["y0"], br["y0"]))
        hit += ix * iy
    return min(1.0, hit / area)


def page_facts(blocks: list[dict]) -> dict:
    caps = [b for b in blocks if _is_fig_caption(b)]
    cards = [b for b in blocks if b.get("unit") == "figure" and b.get("fig")]
    cap_bound = [b for b in caps if b.get("fig")]
    orphan = [b for b in cards if b not in caps]
    rects = [{"x0": float((b["fig"]).get("x0") or 0), "y0": float((b["fig"]).get("y0") or 0),
              "x1": float((b["fig"]).get("x1") or 0), "y1": float((b["fig"]).get("y1") or 0)}
             for b in cards]
    dups = 0
    for i in range(len(rects)):
        for j in range(i + 1, len(rects)):
            if _iou(rects[i], rects[j]) >= 0.55:
                dups += 1
    covs = [_text_cov(r, blocks) for r in rects]
    kinds: dict[str, int] = {}
    for b in cards:
        k = str((b["fig"] or {}).get("kind") or "?")
        kinds[k] = kinds.get(k, 0) + 1
    return {"captions": len(caps), "captions_bound": len(cap_bound),
            "cards": len(cards), "orphan": len(orphan), "dups": dups,
            "covs": covs, "kinds": kinds}


# ---------------------------------------------------------------------------
# 度量
# ---------------------------------------------------------------------------

def _pct(xs: list[float], q: float) -> float:
    if not xs:
        return 0.0
    ys = sorted(xs)
    i = min(len(ys) - 1, max(0, int(round(q * (len(ys) - 1)))))
    return float(ys[i])


def measure(settings: Settings, docs: list[str], *, label: str = "",
            max_pages: int = 0, log=print, budget_s: float = 900.0) -> dict:
    """逐篇逐页度量。`max_pages`>0 时每篇只扫前 N 页（调试用）。

    `budget_s`（第四十四轮 A5e）：**总时长预算**。实测 `qa tasks` 的 W65 会因个别病理图页
    每页吃满 90 s 硬超时，整门被拖到 >60 min（v1.44.3 实测 3600 s 超时）。到预算就停，
    并置 `capped=True` 写进报告——门禁要的是"抽样结论"，不是"扫完整个库"。
    """
    from zjnote.reading import layout as L

    t0 = time.time()
    _deadline = t0 + float(budget_s)
    agg = {"docs": 0, "pages_scanned": 0, "caption_pages": 0, "captions_total": 0,
           "timeouts": 0,
           "captions_bound": 0, "pages_with_card": 0, "cards_total": 0, "orphan_cards": 0,
           "dup_pairs": 0, "kinds": {}, "covs": [], "runtimes": [], "cold_pages": 0}
    per_doc: dict[str, dict] = {}
    miss: list[dict] = []
    for k, doc in enumerate(docs, 1):
        d = {"pages": 0, "caption_pages": 0, "captions": 0, "captions_bound": 0,
             "cards": 0, "orphan": 0, "dups": 0, "errors": []}
        try:
            npages = _page_count(settings, doc)
        except Exception as e:                              # noqa: BLE001
            d["errors"].append(f"{type(e).__name__}: {e}")
            per_doc[doc] = d
            continue
        if max_pages:
            npages = min(npages, max_pages)
        for pg in range(1, npages + 1):
            if time.time() > _deadline:
                d["errors"].append(f"budget {budget_s:.0f}s 用尽，剩余页跳过")
                agg["capped"] = True
                break
            ts = time.time()
            # 第四十四轮（门禁挂死根治）：**逐页硬超时**。
            # 实测 `qa tasks` 在 W65 处"进程活着但进度冻结"（同一进度点不再前进，`ps` elapsed 几乎不增）——
            # 某个 PDF 的图卡真值计算（PyMuPDF/pypdfium2）**不返回**，整门被拖死。
            # 这里用 `pdfguard.bounded()`（独立进程 + 硬超时）逐页兜底：超时页记 `timeout` 并跳过，
            # 不再让整门挂死；`pdfguard` 在非主线程会退化为就地执行（避免 fork 自锁）。
            from zjnote.reading import pdfguard as _pg
            # 每页硬超时 90 s → **45 s**（p50 实测 0.4–1.2 s，45 s 已是 40 倍余量；
            # 90 s 只会让病理页把整门拖死）。
            ok, pb = _pg.bounded(lambda: L.page_blocks(settings, doc, pg), doc_id=doc,
                                 timeout=45.0, settings=settings)
            if not ok or pb is None:
                d["errors"].append(f"p{pg}: timeout(>45s)/skip")
                agg.setdefault("timeouts", 0)
                agg["timeouts"] = int(agg.get("timeouts") or 0) + 1
                continue
            dt = (time.time() - ts) * 1000.0
            agg["runtimes"].append(dt)
            if dt > 800:
                agg["cold_pages"] += 1
            blocks = pb.get("blocks") or []
            f = page_facts(blocks)
            agg["pages_scanned"] += 1
            d["pages"] += 1
            if f["captions"]:
                agg["caption_pages"] += 1
                d["caption_pages"] += 1
                if f["cards"]:
                    agg["pages_with_card"] += 1
                if f["cards"] < f["captions"]:
                    miss.append({"doc": doc, "page": pg, "captions": f["captions"],
                                 "cards": f["cards"]})
            agg["captions_total"] += f["captions"]
            agg["captions_bound"] += f["captions_bound"]
            agg["cards_total"] += f["cards"]
            agg["orphan_cards"] += f["orphan"]
            agg["dup_pairs"] += f["dups"]
            agg["covs"].extend(f["covs"])
            for kk, vv in f["kinds"].items():
                agg["kinds"][kk] = agg["kinds"].get(kk, 0) + vv
            d["captions"] += f["captions"]
            d["captions_bound"] += f["captions_bound"]
            d["cards"] += f["cards"]
            d["orphan"] += f["orphan"]
            d["dups"] += f["dups"]
        per_doc[doc] = d
        agg["docs"] += 1
        if k % 5 == 0:
            log(f"  … {label} {k}/{len(docs)} 篇 · 题注页 {agg['caption_pages']} · "
                f"卡 {agg['cards_total']}")

    agg.setdefault("capped", False)
    cp = max(1, agg["caption_pages"])
    rep = {
        "ver": 2,
        "split": label,
        "when": time.strftime("%Y-%m-%d %H:%M:%S"),
        "docs": agg["docs"],
        "pages_scanned": agg["pages_scanned"],
        "caption_pages": agg["caption_pages"],
        "captions_total": agg["captions_total"],
        "captions_bound": agg["captions_bound"],
        "caption_coverage": round(agg["captions_bound"] / max(1, agg["captions_total"]), 4),
        "pages_with_card": agg["pages_with_card"],
        "page_recall": round(agg["pages_with_card"] / cp, 4),
        "cards_total": agg["cards_total"],
        "orphan_cards": agg["orphan_cards"],
        "orphan_rate": round(agg["orphan_cards"] / max(1, agg["cards_total"]), 4),
        "dup_pairs": agg["dup_pairs"],
        "dup_rate": round(agg["dup_pairs"] / max(1, agg["cards_total"]), 4),
        "text_cov": {"p50": round(_pct(agg["covs"], 0.5), 4),
                     "p90": round(_pct(agg["covs"], 0.9), 4),
                     "max": round(max(agg["covs"] or [0.0]), 4)},
        "runtime_ms": {"p50": round(_pct(agg["runtimes"], 0.5), 1),
                       "p95": round(_pct(agg["runtimes"], 0.95), 1),
                       "cold_pages": agg["cold_pages"]},
        "kinds": dict(sorted(agg["kinds"].items(), key=lambda kv: -kv[1])),
        "timeouts": int(agg.get("timeouts") or 0),
        "elapsed_s": round(time.time() - t0, 1),
        "under_bound": miss[:200],
        "per_doc": per_doc,
        # P1-10d：把逐篇错误汇总出来。旧版只存在 per_doc 里没人看，并发窗口下
        # "页面读不出来"会表现为 docs/caption_pages=0 而被误读成"图卡能力退化"。
        "errors": len([e for d in per_doc.values() for e in (d.get("errors") or [])]),
        "error_samples": [e for d in per_doc.values() for e in (d.get("errors") or [])][:5],
    }
    return rep


def _page_count(settings: Settings, doc: str) -> int:
    from zjnote.core import files as F
    import pdfplumber
    domain, pid = F.split_doc_id(doc)
    pdf = F.pdf_path(settings, domain, pid)
    if not pdf:
        raise FileNotFoundError(doc)
    with pdfplumber.open(str(pdf)) as d:
        return len(d.pages)


# ---------------------------------------------------------------------------
# 基线 / 对比
# ---------------------------------------------------------------------------

def baseline_path(settings: Settings, tag: str) -> Path:
    return Path(settings.data_dir) / "qa" / "figbench" / f"baseline_{tag}.json"


def write_baseline(settings: Settings, reports: dict[str, dict], tag: str) -> Path:
    p = baseline_path(settings, tag)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"tag": tag, "reports": reports}, ensure_ascii=False, indent=1),
                 encoding="utf-8")
    return p


def load_baseline(settings: Settings, path: str | Path) -> dict:
    p = Path(path)
    if not p.is_absolute():
        p = Path(settings.data_dir) / "qa" / "figbench" / p.name
    return json.loads(p.read_text(encoding="utf-8"))


KEYS = ("caption_pages", "captions_total", "captions_bound", "caption_coverage",
        "pages_with_card", "page_recall", "cards_total", "orphan_cards", "orphan_rate",
        "dup_pairs", "dup_rate")


def diff_report(old: dict, new: dict) -> dict:
    """基线 vs 现状：指标差 + 卡片级增删改（用于"已绑定卡逐字节不变"这条硬保证）。"""
    d = {k: {"before": old.get(k), "after": new.get(k),
             "delta": (round((new.get(k) or 0) - (old.get(k) or 0), 4)
                       if isinstance(new.get(k), (int, float)) else None)} for k in KEYS}
    oc = (old.get("per_doc") or {})
    nc = (new.get("per_doc") or {})
    changed = sorted([k for k in nc if k in oc and oc[k].get("cards") != nc[k].get("cards")])
    added = sorted([k for k in nc if k not in oc])
    removed = sorted([k for k in oc if k not in nc])
    return {"metrics": d, "cards_changed_docs": changed[:100],
            "docs_added": added[:50], "docs_removed": removed[:50],
            "text_cov": {"before": old.get("text_cov"), "after": new.get("text_cov")}}


def fmt_table(rep: dict) -> str:
    """一行式摘要（报告里贴表格用）。"""
    return (f"| {rep.get('split','?'):<7} | {rep['docs']:>3} 篇 | {rep['caption_pages']:>3} 页 | "
            f"{rep['caption_coverage']*100:5.1f}% | {rep['page_recall']*100:5.1f}% | "
            f"{rep['cards_total']:>4} | {rep['orphan_rate']*100:4.1f}% | "
            f"{rep['dup_rate']*100:4.1f}% | {rep['text_cov']['p90']:.2f} | "
            f"{rep['runtime_ms']['p50']:.0f}/{rep['runtime_ms']['p95']:.0f} ms |")
