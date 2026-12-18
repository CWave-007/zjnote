#!/usr/bin/env python3
"""library_sweep.py —— 把"库里的历史版本尾巴"数出来、修干净、并证明性能没退化（第四十三轮）。

## 为什么要有它

用户的要求是：**本轮迭代之后，库内所有细节都应该是最新版的，不应留任何历史版本的尾巴**；
而且"涉及大规模改动时，样本 / 小批量验收通过（性能零退化，只允许正优化）以后再推广到全库"。

`zjnote qa tails` 已经在查这些，但它用的是**比例阈值**（例如"落后 sidecar 占比 ≤2%"），
于是"少量尾巴"能长期躺着不被发现——本轮实测就有：

| 尾巴 | 实测（v1.42.9 收尾时） |
|---|---|
| `page_layout.lv` 落后当前 `LAYOUT_VERSION=25` | 18 页 / 5 篇 |
| `page_layout` 行所属文档已不存在（孤儿） | 9 行 / 1 篇 |
| `documents.tags_json` 里挂着**已退役**的门类 slug | 195 篇 / 197 个标签 |
| 译文 sidecar 存在但**整页没有一个非空 target**（LLM 空返回） | 3 页 / 1 篇 |

所以这里改成**绝对计数**：每一类都要归零，且每类都有可复算的 before/after。

## 四类尾巴与处置

| class | 处置 | 是否调模型 |
|---|---|---|
| `layout` | `zjnote index reflow`（本地重抽版面行，不动 chunks） | 否 |
| `orphans` | 删掉所属文档已不存在的 `page_layout` / `page_tables` 行 | 否 |
| `tags` | 退役 slug → 当前 topic（`taxonomy.map_legacy` / 同名 topic）；映射不到的**删除**并记账 | 否 |
| `tr-empty` | 对这些页重跑 `/doc/translate`（每页一次，带 `force`） | 是（极小） |

## 用法（样本 → 性能 → 全库）

```bash
python3 scripts/library_sweep.py                      # 只体检（绝对计数 + 清单）
python3 scripts/library_sweep.py --apply --class tags  # 单类修复
python3 scripts/library_sweep.py --apply --all         # 全库推广（先抽样验收过再用）
python3 scripts/library_sweep.py --perf                # 复测 3 个高频端点（p50，前后对比）
```

产物：`data/qa/round43/library-sweep.json`（每次运行追加一节，含 before/after/逐项明细）。
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import statistics
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
# P1-9b：脚本隔离守卫（读真实库允许；写真实库需 --allow-real，见 scripts/_guard.py）
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
# 是否允许写真实库（main 里由 --allow-real / ZJNOTE_ALLOW_REAL_WRITES 决定；
# 下面 apply_* 里的 sqlite_rw 复用该值，保证"main 过门禁 = helper 可写"同源）
_ALLOW_REAL = False
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / ".pylibs"))

OUT = ROOT / "data" / "qa" / "round43" / "library-sweep.json"
BASE = "http://127.0.0.1:8788"


def set_base(url: str) -> None:
    """运行期改服务地址（默认真库 8788；隔离副本/临时端口用它）。"""
    global BASE
    BASE = url.rstrip("/")


# ---------------------------------------------------------------------------
# 体检：每类都是**绝对计数**
# ---------------------------------------------------------------------------
def inventory(settings) -> dict:
    from zjnote.ingest import taxonomy as tax
    from zjnote.rag.index import LAYOUT_VERSION

    conn = sqlite3.connect(f"file:{settings.data_dir / 'index.sqlite'}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        lv_rows = {int(r["lv"] or 0): int(r["n"]) for r in conn.execute(
            "SELECT lv, COUNT(*) n FROM page_layout GROUP BY lv")}
        lag_pages = sum(n for lv, n in lv_rows.items() if lv < LAYOUT_VERSION)
        lag_docs = [dict(r) for r in conn.execute(
            "SELECT doc_id, COUNT(*) pages FROM page_layout WHERE lv<?"
            " GROUP BY doc_id ORDER BY pages DESC", (LAYOUT_VERSION,))]

        orphan_layout = [dict(r) for r in conn.execute(
            "SELECT p.doc_id, COUNT(*) n FROM page_layout p"
            " LEFT JOIN documents d ON d.doc_id=p.doc_id WHERE d.doc_id IS NULL GROUP BY p.doc_id")]
        orphan_tables = [dict(r) for r in conn.execute(
            "SELECT p.doc_id, COUNT(*) n FROM page_tables p"
            " LEFT JOIN documents d ON d.doc_id=p.doc_id WHERE d.doc_id IS NULL GROUP BY p.doc_id")]

        known = {t["slug"] for t in tax.topics()}
        retired_ok = {"model-perf", "dc-network", "moe", "all-to-all", "load-balancing"}
        legacy = []
        for r in conn.execute("SELECT doc_id, tags_json FROM documents"):
            try:
                tags = json.loads(r["tags_json"] or "[]")
            except Exception:                                   # noqa: BLE001
                continue
            bad = [t for t in tags if t in retired_ok and t not in known]
            if bad:
                legacy.append({"doc_id": r["doc_id"], "tags": bad, "all": tags})
        tag_counter: dict[str, int] = {}
        for x in legacy:
            for t in x["tags"]:
                tag_counter[t] = tag_counter.get(t, 0) + 1
    finally:
        conn.close()

    # 译文空页（sidecar 在、整页零非空 target）
    tr_empty = []
    for f in sorted((settings.data_dir / "translations").glob("*/p*.json")):
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except Exception:                                       # noqa: BLE001
            continue
        blocks = d.get("blocks") or []
        # ⚠ 只算"**该有**译文却空着"的页。跳过块（`skipped`：表格/代码/junk/meta/参考文献范围）
        # 和空源块按设计就没有译文——把它们算成"尾巴"会永远清不掉（实测 3 页里 3 页都是这种：
        # p12 表格单元格、p20 空源 figure、p23 `skip_reason=meta`）。
        need = [b for b in blocks
                if not b.get("skipped")
                and (b.get("source") or b.get("text") or "").strip()]
        if need and not any((b.get("target") or b.get("zh") or b.get("text_zh") or "").strip()
                            for b in need):
            tr_empty.append({"file": str(f.relative_to(ROOT)), "doc_id": d.get("doc_id"),
                             "page": d.get("page"), "blocks": len(blocks),
                             "need_blocks": len(need)})

    return {
        "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "layout": {"version": LAYOUT_VERSION, "by_lv": lv_rows,
                   "lag_pages": lag_pages, "lag_docs": lag_docs},
        "orphans": {"page_layout": orphan_layout, "page_tables": orphan_tables,
                    "rows": sum(x["n"] for x in orphan_layout) + sum(x["n"] for x in orphan_tables)},
        "tags": {"docs": len(legacy), "count": sum(len(x["tags"]) for x in legacy),
                 "by_tag": tag_counter, "items": legacy},
        "tr_empty": {"pages": len(tr_empty), "items": tr_empty},
        "tails_total": lag_pages + len(orphan_layout) + len(orphan_tables)
        + sum(len(x["tags"]) for x in legacy) + len(tr_empty),
    }


# ---------------------------------------------------------------------------
# 修复
# ---------------------------------------------------------------------------
def apply_layout(settings, *, limit: int = 0, workers: int = 2) -> dict:
    """`index reflow` 重抽落后文档的版面行（本地、幂等）。"""
    docs = [x["doc_id"] for x in inventory(settings)["layout"]["lag_docs"]]
    if limit:
        docs = docs[:limit]
    if not docs:
        return {"class": "layout", "docs": [], "note": "没有 lv 落后的文档"}
    # `--pdf-timeout 20`：这批病理 PDF 会让 pdfplumber 卡到 120 s 才被 kill，
    # 给 20 s 让 **fitz 兜底**尽快接管（实测兜底本身 < 2 s，3 页 197–236 行）。
    cmd = [sys.executable, "-m", "zjnote", "index", "reflow", "--docs", ",".join(docs),
           "--workers", str(workers), "--max-load", "6.0", "--pdf-timeout", "20"]
    t0 = time.time()
    r = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True,
                       env={**__import__("os").environ,
                            "PYTHONPATH": f"{ROOT / '.pylibs'}:{ROOT}"})
    return {"class": "layout", "docs": docs, "cmd": " ".join(cmd[1:]),
            "rc": r.returncode, "seconds": round(time.time() - t0, 1),
            "tail": (r.stdout or "")[-600:] + (r.stderr or "")[-400:]}


def apply_orphans(settings) -> dict:
    """删掉所属文档已不存在的版面/表格行（纯行，没有文件要删）。"""
    inv = inventory(settings)
    conn = _guard.sqlite_rw(settings.data_dir / "index.sqlite", script="library_sweep", allow_real=_ALLOW_REAL, timeout=30)
    removed = {}
    try:
        for t, items in (("page_layout", inv["orphans"]["page_layout"]),
                         ("page_tables", inv["orphans"]["page_tables"])):
            n = 0
            for x in items:
                n += conn.execute(f"DELETE FROM {t} WHERE doc_id=?", (x["doc_id"],)).rowcount
            removed[t] = n
        conn.commit()
    finally:
        conn.close()
    return {"class": "orphans", "removed": removed}


def apply_tags(settings) -> dict:
    """退役 slug → 当前 topic；映射不到的删除（逐条记账）。"""
    from zjnote.ingest import taxonomy as tax

    inv = inventory(settings)
    known = {t["slug"] for t in tax.topics()}
    conn = sqlite3.connect(str(settings.data_dir / "index.sqlite"), timeout=30)
    changed, mapping_log = 0, []
    try:
        for item in inv["tags"]["items"]:
            tags = list(item["all"])
            new_tags, moves = [], []
            for t in tags:
                if t not in {"model-perf", "dc-network", "moe", "all-to-all", "load-balancing"} \
                        or t in known:
                    new_tags.append(t)
                    continue
                cand = tax.map_legacy(t) or ""
                # `unclassified` 是"没映射上"的**哨兵值**，不是门类；把它当标签写回去等于
                # 换了个名字的垃圾（实测 `all-to-all` 就被映射成它）。这类直接丢弃并记账。
                if cand == "unclassified":
                    cand = ""
                if cand in known and cand:
                    if cand not in new_tags:
                        new_tags.append(cand)
                    moves.append({"from": t, "to": cand})
                elif t in known:
                    new_tags.append(t)
                else:
                    moves.append({"from": t, "to": None})
            if new_tags != tags:
                conn.execute("UPDATE documents SET tags_json=? WHERE doc_id=?",
                             (json.dumps(new_tags, ensure_ascii=False), item["doc_id"]))
                changed += 1
                mapping_log.append({"doc_id": item["doc_id"], "before": tags,
                                    "after": new_tags, "moves": moves})
        conn.commit()
    finally:
        conn.close()
    return {"class": "tags", "docs_changed": changed, "items": mapping_log[:20],
            "items_total": len(mapping_log)}


def apply_tr_empty(settings, *, limit: int = 0) -> dict:
    """空译页重跑 `/doc/translate`（每页一次；模型调用量 = 页数）。"""
    inv = inventory(settings)
    items = inv["tr_empty"]["items"]
    if limit:
        items = items[:limit]
    done = []
    for it in items:
        body = json.dumps({"doc_id": it["doc_id"], "page": int(it["page"] or 1),
                           "force": True}).encode()
        req = urllib.request.Request(BASE + "/api/v1/doc/translate", data=body,
                                     headers={"Content-Type": "application/json"}, method="POST")
        t0 = time.time()
        try:
            with urllib.request.urlopen(req, timeout=300) as r:
                d = json.loads(r.read())
            blocks = d.get("blocks") or []
            nonempty = sum(1 for b in blocks
                           if (b.get("target") or "").strip())
            done.append({"doc_id": it["doc_id"], "page": it["page"], "ok": True,
                         "blocks": len(blocks), "nonempty": nonempty,
                         "seconds": round(time.time() - t0, 1)})
        except Exception as e:                                  # noqa: BLE001
            done.append({"doc_id": it["doc_id"], "page": it["page"], "ok": False,
                         "error": f"{type(e).__name__}: {str(e)[:120]}"})
    return {"class": "tr-empty", "pages": done}


# ---------------------------------------------------------------------------
# 性能：高频端点 p50（只允许"不慢于"）
# ---------------------------------------------------------------------------
def perf(paths=("/api/v1/papers?limit=20", "/api/v1/notes", "/api/v1/settings"), n: int = 15) -> dict:
    out = {}
    for p in paths:
        xs = []
        for _ in range(n):
            t0 = time.perf_counter()
            try:
                with urllib.request.urlopen(BASE + p, timeout=60) as r:
                    r.read()
                xs.append((time.perf_counter() - t0) * 1000)
            except Exception:                                   # noqa: BLE001
                pass
        out[p] = {"n": len(xs), "p50_ms": round(statistics.median(xs), 1) if xs else None}
    return out


# ---------------------------------------------------------------------------
def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="库内历史版本尾巴：绝对计数 + 修复 + 性能证明")
    ap.add_argument("--apply", action="store_true", help="真修（默认只体检）")
    _guard.add_allow_real(ap)
    ap.add_argument("--class", dest="cls", default="",
                    help="layout|orphans|tags|tr-empty（逗号分隔）")
    ap.add_argument("--all", action="store_true", help="四类全做（等价 --class 全写）")
    ap.add_argument("--limit", type=int, default=0, help="每类最多处理 N 个（样本验收用）")
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--perf", action="store_true", help="顺带测 3 个高频端点 p50")
    ap.add_argument("--base", default=BASE, help="服务地址（默认 8788 真库）")
    a = ap.parse_args(argv)
    global _ALLOW_REAL
    _guard.gate_write("library_sweep", write=a.apply, allow_real=a.allow_real)
    _ALLOW_REAL = bool(a.apply and a.allow_real)

    set_base(a.base)
    out = _guard.qa_dir("round43", "library-sweep.json")
    from zjnote.config import load_settings
    s = load_settings()
    before = inventory(s)
    rep = {"before": before}
    if a.perf:
        rep["perf_before"] = perf()
    if a.apply:
        classes = (["layout", "orphans", "tags", "tr-empty"] if a.all
                   else [c.strip() for c in a.cls.split(",") if c.strip()])
        if not classes:
            print("--apply 需要 --class 或 --all")
            return 2
        rep["applied"] = []
        for c in classes:
            if c == "layout":
                rep["applied"].append(apply_layout(s, limit=a.limit, workers=a.workers))
            elif c == "orphans":
                rep["applied"].append(apply_orphans(s))
            elif c == "tags":
                rep["applied"].append(apply_tags(s))
            elif c == "tr-empty":
                rep["applied"].append(apply_tr_empty(s, limit=a.limit))
            else:
                rep["applied"].append({"class": c, "error": "未知类别"})
        rep["after"] = inventory(s)
        if a.perf:
            rep["perf_after"] = perf()

    out.parent.mkdir(parents=True, exist_ok=True)
    hist = []
    if out.is_file():
        try:
            hist = json.loads(out.read_text(encoding="utf-8")).get("runs") or []
        except Exception:                                       # noqa: BLE001
            hist = []
    hist.append(rep)
    out.write_text(json.dumps({"runs": hist}, ensure_ascii=False, indent=1), encoding="utf-8")

    def _brief(inv):
        return (f"layout 落后 {inv['layout']['lag_pages']} 页/{len(inv['layout']['lag_docs'])} 篇｜"
                f"孤儿行 {inv['orphans']['rows']}｜旧标签 {inv['tags']['count']}（{inv['tags']['docs']} 篇）｜"
                f"空译页 {inv['tr_empty']['pages']}｜合计 {inv['tails_total']}")

    print("改前：", _brief(before))
    if "after" in rep:
        print("改后：", _brief(rep["after"]))
        for x in rep["applied"]:
            print("  ·", json.dumps({k: v for k, v in x.items() if k != "items"},
                                    ensure_ascii=False)[:300])
    if a.perf:
        print("性能 改前:", json.dumps(rep.get("perf_before"), ensure_ascii=False))
        if "perf_after" in rep:
            print("性能 改后:", json.dumps(rep["perf_after"], ensure_ascii=False))
    print("→", OUT)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
