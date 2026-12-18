#!/usr/bin/env python3
"""scripts/backfill_authors.py —— 作者回填（v1.35.0 / 第 34 轮 · P0/A5）

## 病灶（2026-11-15 全库实测，1448 篇）

| 类别 | 篇数 | 说明 |
|---|---|---|
| 粘连成一条 | 102 | 整页作者行粘成**一条**字符串（最长 824 字符，如 PaLM） |
| 空 | 66 | 最新导入的 61 篇里 60 篇如此（入库短路 bug，已在 A3/A4 修） |
| 粘机构 / 带角标 | 147 | 真名里混进 `…NVIDIA Corporation`、`∗` 角标、`Editor:` 等 |

## 来源（全部本地：零网络、零 LLM、零编造）

按"最小改动"排序，先就地修，再找新真值：

1. **现有 `authors` 清洗** —— 若清洗后仍有合法真名，只是去掉了脏项（repair，不动真名）；
2. **PDF 元数据 `/Author`** —— 实测 Nov 导入的 61 篇里 56 篇字段干净（`A; B; C`）；
3. **`ref.bib` 的 `author`** —— ⚠️ 实测多数**与 meta 同样粘连**（同一批解析产物），
   因此只在清洗后合法时才采用；这纠正了"ref.bib 一定有干净作者"的错误假设。

**自证**：`cite._clean_authors()` 判合法才算数（机构词/粘连串/角标/超长一律不认）。
一条都不合法就**不写** —— 该篇在引用里显示 `[作者缺失]`（显式报缺，绝不猜名字）。

## 用法

    python3 scripts/backfill_authors.py                 # 干跑（默认），只报告
    python3 scripts/backfill_authors.py --apply         # 落盘（meta.json + documents）
    python3 scripts/backfill_authors.py --apply --limit 20
    python3 scripts/backfill_authors.py --only glued    # 只处理某一类

报告落 `data/qa/backfill_authors.json`（逐篇 before/after/source/why）。
幂等：已干净的条目不会再被改写。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / ".pylibs"))

from zjnote.config import load_settings                      # noqa: E402
from zjnote.core import files as F                           # noqa: E402
from zjnote.core.cite import _clean_authors                  # noqa: E402
# P1-9b：脚本隔离守卫（读真实库允许；写真实库需 --allow-real，见 scripts/_guard.py）
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: E402


def _load_meta(p: Path) -> dict:
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _bib_authors(doc_dir: Path) -> list[str]:
    """取 `ref.bib` 的 author 字段 → 人名列表（清洗在调用方做）。"""
    rb = doc_dir / "ref.bib"
    if not rb.is_file():
        return []
    try:
        txt = rb.read_text(encoding="utf-8", errors="ignore")
    except Exception:
        return []
    m = re.search(r"author\s*=\s*\{(.+?)\}\s*,?\s*\n", txt, re.S | re.I)
    if not m:
        return []
    return [x.strip(" {}") for x in re.split(r"\s+and\s+", m.group(1), flags=re.I) if x.strip()]


def _classify(raw: list[str]) -> str:
    """给一篇的作者现状定性（只为报告与 `--only` 过滤，不影响写入）。"""
    if not raw:
        return "empty"
    if len(raw) == 1 and len(raw[0]) > 50 and len(re.findall(r"[a-z][A-Z]", raw[0])) >= 3:
        return "glued"
    if _clean_authors(raw) == raw:
        return "ok"
    return "dirty"


def _norm_title(t: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (t or "").lower())


def _title_matches(a: str, b: str) -> bool:
    """标题自证：arXiv 返回的元数据必须**确实是这一篇**（防串篇，v1.35.0·A5）。

    零编造纪律：宁可这篇留 `[作者缺失]`，也不能把别的论文的作者写进去。
    判据：归一化后互相包含，或首 60 字符相同，或相似度 ≥0.9。
    """
    x, y = _norm_title(a), _norm_title(b)
    if not x or not y:
        return False
    if x == y or (len(x) > 20 and len(y) > 20 and (x in y or y in x)):
        return True
    if x[:60] == y[:60]:
        return True
    import difflib
    return difflib.SequenceMatcher(None, x, y).ratio() >= 0.9


_SETTINGS = None


def _arxiv_id(raw: str) -> str:
    """把 `arxiv` 字段归一成裸号（v1.35.0·A5）。

    实测坑：库里 34 篇的 `arxiv` 字段存的是 **DOI**（`10.48550/arXiv.2204.02311`），
    直接拼进 `?id_list=` 会拿到空结果 —— 这就是"arXiv 兜底只补上 3 篇"的真正原因。
    """
    s = (raw or "").strip()
    s = re.sub(r"^(?:https?://arxiv\.org/(?:abs|pdf)/)", "", s, flags=re.I)
    s = re.sub(r"^(?:10\.48550/arXiv\.|arXiv:|arxiv/)", "", s, flags=re.I)
    return re.sub(r"v\d+$", "", s.strip())


def _arxiv_authors(ax: str, meta_title: str) -> tuple[list[str], str]:
    """从 arXiv 取作者（cache → API → abs 页，复用 `import_.fetch_arxiv_meta`）。

    **免费**（不是 LLM 调用，不进 `llm_calls` 台账）；每篇 1 次请求，结果落
    `data/import/meta/<ax>.json` 缓存，重复跑不再请求。取回来的作者同样过
    `_clean_authors`，并且必须通过**标题自证**才采用。
    """
    ax = _arxiv_id(ax)
    if not ax:
        return [], "没有可用的 arXiv 号"
    try:
        from zjnote.ingest.import_ import fetch_arxiv_meta
        m, src = fetch_arxiv_meta(_SETTINGS, ax)
    except Exception as e:                                    # noqa: BLE001
        return [], f"arXiv 取失败：{type(e).__name__}"
    t = str(m.get("title") or "")
    if not _title_matches(t, meta_title):
        return [], f"arXiv 标题不匹配（{t[:40]!r}），拒绝采用"
    got = _clean_authors(m.get("authors") or [])
    return got, f"arXiv {src or 'meta'}（{len(got)} 人，标题已验证）"


def _sync_meta_json(settings, apply: bool) -> int:
    """把 `documents.meta_json` 快照与磁盘 `meta.json` 对齐（v1.35.0·A5 补）。

    为什么需要：T7 门禁要求两者**完全相等**；而作者回填只 `json_set($.authors)` 了
    `meta_json`，漏了新增的 `authors_source` 字段 → 560 行快照过期（本轮 tails 真红）。
    这里按整份 `meta.json` 重写快照，幂等，不发任何请求。
    """
    from zjnote.core import store
    papers = Path(settings.papers_dir)
    n = 0
    conn = store.connect(settings)
    try:
        for mp in sorted(papers.glob("*/*/meta.json")):
            doc_id = f"{mp.parent.parent.name}/{mp.parent.name}"
            try:
                m = json.loads(mp.read_text(encoding="utf-8"))
            except Exception:
                continue
            row = conn.execute("SELECT meta_json FROM documents WHERE doc_id=?",
                               (doc_id,)).fetchone()
            if not row:
                continue
            try:
                cur = json.loads(row[0] or "{}")
            except Exception:
                cur = None
            if cur == m:
                continue
            n += 1
            if apply:
                conn.execute("UPDATE documents SET meta_json=? WHERE doc_id=?",
                             (json.dumps(m, ensure_ascii=False), doc_id))
        if apply:
            conn.commit()
    finally:
        conn.close()
    print(f"meta_json 快照{'已对齐' if apply else '待对齐'} {n} 行")
    return n


def _sync_ref_bib(settings, apply: bool) -> int:
    """给缺 ref.bib（或 ref.bib 里作者仍是粘连串）的文献重写 BibTeX（v1.35.0·尾巴 ②）。"""
    from zjnote.core import cite as _cite
    papers = Path(settings.papers_dir)
    n = 0
    for mp in sorted(papers.glob("*/*/meta.json")):
        doc_id = f"{mp.parent.parent.name}/{mp.parent.name}"
        rb = mp.parent / "ref.bib"
        need = not rb.is_file()
        if not need:
            try:
                txt = rb.read_text(encoding="utf-8", errors="ignore")
            except Exception:
                txt = ""
            m = re.search(r"author\s*=\s*\{(.+?)\}", txt, re.S | re.I)
            if m and len(m.group(1)) > 120:
                need = True            # 粘连作者（PaLM 那种 824 字符）
        if not need:
            continue
        n += 1
        if not apply:
            continue
        try:
            _cite._CACHE.pop(doc_id, None)
            bib = _cite.render_one(settings, doc_id, "bibtex")
            if bib and bib.lstrip().startswith("@"):
                rb.write_text(bib + "\n", encoding="utf-8")
        except Exception as e:                                # noqa: BLE001
            print(f"  ! {doc_id}: {type(e).__name__}")
    print(f"ref.bib {'已补齐' if apply else '待补齐'} {n} 篇")
    return n


def _mark_incomplete(settings, apply: bool) -> int:
    """给"清洗后一条合法作者都没有"的文献打 `meta_incomplete` 标记（v1.35.0·尾巴 ③）。

    为什么要标记：这类条目（63 篇，全部无 arXiv 号）在引用里已经显式 `[作者缺失]`，
    但**元数据层面没有痕迹** —— 无法统计、无法在界面提示"这条需要人工补"。
    """
    from zjnote.core.cite import _clean_authors
    papers = Path(settings.papers_dir)
    n = 0
    for mp in sorted(papers.glob("*/*/meta.json")):
        try:
            m = json.loads(mp.read_text(encoding="utf-8"))
        except Exception:
            continue
        if _clean_authors(m.get("authors") or []):
            continue
        # 实测坑：库里有条目的 `meta_incomplete` 是**布尔**（旧脚本写的），
        # `list(True)` 直接 TypeError。这里按类型归一，非列表/字符串一律重建。
        _raw = m.get("meta_incomplete")
        if isinstance(_raw, list):
            inc = [str(x) for x in _raw]
        elif isinstance(_raw, str) and _raw:
            inc = [_raw]
        else:
            inc = []
        if "authors" in inc:
            continue
        n += 1
        if not apply:
            continue
        m["meta_incomplete"] = inc + ["authors"]
        F.atomic_write(mp, json.dumps(m, ensure_ascii=False, indent=1) + "\n")
    print(f"meta_incomplete {'已标记' if apply else '待标记'} {n} 篇")
    return n


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="真正落盘（默认只干跑）")
    _guard.add_allow_real(ap)
    ap.add_argument("--limit", type=int, default=0, help="最多处理多少篇（0=全部）")
    ap.add_argument("--only", choices=["glued", "empty", "dirty"], default="",
                    help="只处理某一类")
    ap.add_argument("--sync-ref-bib", action="store_true",
                    help="补齐/重写缺失或粘连的 ref.bib（修导出漏项）")
    ap.add_argument("--mark-incomplete", action="store_true",
                    help="给缺作者的条目标 meta_incomplete（可统计，不再静默）")
    ap.add_argument("--sync-meta-json", action="store_true",
                    help="只把 documents.meta_json 快照与磁盘 meta.json 对齐（修 T7）")
    ap.add_argument("--from-arxiv", action="store_true",
                    help="本地无真值时用 arXiv 元数据兜底（免费，1 请求/篇，需过标题自证）")
    args = ap.parse_args()
    _guard.gate_write("backfill_authors", write=args.apply, allow_real=args.allow_real)

    settings = load_settings()
    global _SETTINGS
    _SETTINGS = settings
    if args.sync_ref_bib:
        _sync_ref_bib(settings, args.apply)
        return 0
    if args.mark_incomplete:
        _mark_incomplete(settings, args.apply)
        if args.apply:
            _sync_meta_json(settings, True)
        return 0
    if args.sync_meta_json:
        _sync_meta_json(settings, args.apply)
        return 0
    papers = Path(settings.papers_dir)
    rows: list[dict] = []
    stat = {"ok": 0, "glued": 0, "empty": 0, "dirty": 0,
            "fixed": 0, "unfixable": 0, "src_pdf": 0, "src_repair": 0, "src_bib": 0,
            "src_arxiv": 0}

    for mp in sorted(papers.glob("*/*/meta.json")):
        meta = _load_meta(mp)
        if not meta:
            continue
        doc_id = f"{mp.parent.parent.name}/{mp.parent.name}"
        raw = [str(x) for x in (meta.get("authors") or []) if str(x).strip()]
        kind = _classify(raw)
        stat[kind] = stat.get(kind, 0) + 1
        if kind == "ok":
            continue
        if args.only and kind != args.only:
            continue

        # ① 就地修（保留真名、去掉脏项）
        cand, src, why = [], "", ""
        repaired = _clean_authors(raw)
        if repaired:
            cand, src, why = repaired, "repair", "去掉机构/角标/粘连项后仍有合法真名"
        else:
            # ② PDF /Author
            try:
                from zjnote.ingest.import_ import pdf_authors
                got = pdf_authors(mp.parent / "paper.pdf")
            except Exception:
                got = []
            if got:
                cand, src, why = got, "pdf", f"PDF 元数据 /Author（{len(got)} 人）"
            else:
                # ③ ref.bib（多数与 meta 同样粘连，清洗后仍合法才用）
                got = _clean_authors(_bib_authors(mp.parent))
                if got:
                    cand, src, why = got, "bib", f"ref.bib author（{len(got)} 人）"
                elif args.from_arxiv and meta.get("arxiv"):
                    # ④ arXiv 元数据（网络；免费、无 LLM token）——**必须过标题自证**
                    got, why2 = _arxiv_authors(str(meta.get("arxiv")), str(meta.get("title") or ""))
                    if got:
                        cand, src, why = got, "arxiv", why2

        rec = {"doc_id": doc_id, "kind": kind, "source": src,
               "before": raw[:3], "before_n": len(raw),
               "after": cand[:6], "after_n": len(cand), "why": why}
        rows.append(rec)
        if not cand:
            stat["unfixable"] += 1
            continue
        stat["fixed"] += 1
        stat[f"src_{src}"] += 1
        if args.limit and stat["fixed"] > args.limit:
            break

        if not args.apply:
            continue
        # ---- 落盘：meta.json + documents.authors_json ----
        meta["authors"] = cand
        meta["authors_source"] = f"backfill:{src}"
        F.atomic_write(mp, json.dumps(meta, ensure_ascii=False, indent=1) + "\n")
        try:
            from zjnote.core import store
            conn = store.connect(settings)
            try:
                payload = json.dumps(cand, ensure_ascii=False)
                conn.execute("UPDATE documents SET authors_json=? WHERE doc_id=?",
                             (payload, doc_id))
                want = json.dumps({"authors": cand}, ensure_ascii=False)
                conn.execute(
                    "UPDATE documents SET meta_json=json_set(meta_json, '$.authors', json(?))"
                    " WHERE doc_id=? AND meta_json IS NOT NULL", (payload, doc_id))
                conn.commit()
            finally:
                conn.close()
        except Exception as e:                                # noqa: BLE001
            print(f"  ! {doc_id}: 写库失败 {type(e).__name__}: {e}")

    out = Path(settings.data_dir) / "qa" / "backfill_authors.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"stat": stat, "rows": rows}, ensure_ascii=False, indent=1),
                   encoding="utf-8")

    print(f"扫描 {sum(v for k, v in stat.items() if k in ('ok','glued','empty','dirty'))} 篇："
          f"ok {stat['ok']} / 粘连 {stat['glued']} / 空 {stat['empty']} / 脏 {stat['dirty']}")
    print(f"可修 {stat['fixed']}（就地修 {stat['src_repair']} · PDF {stat['src_pdf']} · "
          f"ref.bib {stat['src_bib']} · arXiv {stat['src_arxiv']}）；无本地真值 {stat['unfixable']} 篇 → 引用显示 [作者缺失]")
    print(f"{'已落盘' if args.apply else '干跑（未写盘）'}；报告：{out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
