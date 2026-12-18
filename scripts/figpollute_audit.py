"""图区污染体检（v1.38.0 第八十轮 / ⑥ 下半场）。

## 为什么需要它

用户口径（第⑥条）是"**根治 12.6% 污染**：页眉不入图块 + 题注不误判 junk"，并要求
"每张图全量视觉校验，确认完全正优化后才全库推广"。在那之前必须先有一把**可复算的尺子**：
污染的 12.6% 到底指哪些页、哪一类、各多少处。本脚本就是这把尺子 —— 只出事实，不出结论。

## 四类污染（口径与 `figbind`/`layout` 里的实现逐条对齐，不另立标准）

| 类 | 判据 | 为什么算污染 |
|---|---|---|
| `header_in_figure` | 卡（`fig`）的**块文本**是版式家具：单行、无 `.。;；,`、全大写或 ≤12 字，或含 `Preprint`/`arXiv:`/`Proceedings` 等；或 `role=figure` 的**文本块**呈上述形态 | 页眉/作者行被当成图块 ⇒ 图区吞掉页眉，裁图带上页眉 |
| `caption_as_junk` | 文本形态是 `^(Figure|Fig\\.?|TABLE|Table|Algorithm)\\s*\\d+[:.\\-—–]` 但 `role` 是 `junk` | 题注被当垃圾 ⇒ 该图**没有题注**、也不翻译 |
| `card_over_text` | 活卡矩形里落着 body/heading 块（中心在内 或 覆盖 ≥40%） | 卡片里是正文 ⇒ 图内文字混入正文句（`2609.30914` p9 即此类） |
| `caption_inside_card` | 题注块矩形**严格落在**卡内（中心在内且离卡边 >1.5% 页高） | 题注被裁进图里（既有不变量 `enforce_card_invariants` ① 的目标态） |

另附三项"应当为 0"的硬指标（`no_idx` / `dup_idx` / `cross_col`），用来确认第八十轮的
卡身份不变量没有被这轮改动破坏。

## 用法

    PYTHONPATH=<repo>/.pylibs:<repo> python3 scripts/figpollute_audit.py \\
        [--docs a,b,c | --top-fig 20 | --all] [--out /tmp/figpollute.jsonl]

`--top-fig N` = 取"图卡数最多的 N 篇"（配图密集样本，客观可复算）。
默认 `--top-fig 20`。退出码 0 = 跑完（污染数看汇总行）。
"""

from __future__ import annotations

import argparse
import collections
import json
import re
import resource
import sqlite3
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from zjnote.config import load_settings                      # noqa: E402
from zjnote.reading import layout as _layout                # noqa: E402
# P1-9b：脚本隔离守卫（读真实库允许；写真实库需 --allow-real，见 scripts/_guard.py）
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: E402

# 形态题注：与 `layout._capshape` / `figtruth.is_table_caption` 同口径
_CAP = re.compile(r"^\s*(Figure|Fig\.?|Table|TABLE|Algorithm|ALGORITHM)\s*\d+\s*[:.\-—–]", re.I)
# 版式家具（页眉/页脚/预印本水印）：与 `enforce_card_invariants` 里那段判据同口径
_FURNITURE_WORDS = ("preprint", "arxiv:", "proceedings", "journal of", "accepted", "submitted",
                    "copyright", "all rights reserved", "under review")


def _norm(t: str) -> str:
    return re.sub(r"\s+", " ", (t or "").strip())


def _is_furniture(text: str, *, top_band: bool = False) -> bool:
    """版式家具判据（与 `enforce_card_invariants` 同口径，另加"必须在页顶带"这一硬条件）。

    ⚠️ 只靠"短/全大写/无标点"会大量误判：`Ground truth`、`Initial condition`、`Fitness 0.6 Score 0.7`
    这些**图内标注**形态完全一样（实测 `2301.10343` p39、`2611.17323` p16 各 3–6 条）。
    所以默认只在**页顶带**（`y1 ≤ 0.12`）或含家具关键词时才算 —— 页眉/作者行一定在页顶。
    """
    t = _norm(text)
    if not t:
        return False
    low = t.lower()
    if any(w in low for w in _FURNITURE_WORDS):
        return True
    if not top_band:
        return False
    if any(ch in t for ch in ".。;；,"):
        return False
    alpha = [c for c in t if c.isalpha()]
    allcaps = bool(alpha) and all(c.isupper() for c in alpha)
    return allcaps or len(t) <= 40


def _looks_prose(text: str) -> bool:
    """**成段正文**的形态判据（用来把"图内短标注"与"压进卡里的正文"分开）。

    ⚠️ 不能只看块角色：块分类器常把图内标注判成 `heading`/`body`
    （实测 `2611.17323` p16 `Fitness 0.6 Score 0.7`、`2301.10343` p39 `Initial condition`）。
    形态判据：≥10 词、≥60 字符、小写字母占比 ≥60%（正文句的自然特征）。
    """
    t = _norm(text)
    if len(t) < 60:
        return False
    if len(t.split()) < 10:
        return False
    letters = [c for c in t if c.isalpha()]
    if not letters:
        return False
    lower = sum(1 for c in letters if c.islower()) / len(letters)
    return lower >= 0.60


def _area(r: dict) -> float:
    return max(1e-9, (float(r["x1"]) - float(r["x0"])) * (float(r["y1"]) - float(r["y0"])))


def _audit_page(blocks: list[dict]) -> list[dict]:
    bad: list[dict] = []
    cards = []
    for b in blocks:
        f = b.get("fig") or {}
        if f and isinstance(f.get("idx"), int):
            cards.append((b, f))
        elif f:
            bad.append({"kind": "no_idx", "block": b.get("block_id")})
    seen: dict[int, str] = {}
    for b, f in cards:
        if f["idx"] in seen:
            bad.append({"kind": "dup_idx", "block": b.get("block_id"), "idx": f["idx"]})
        seen[f["idx"]] = str(b.get("block_id"))
        cr = b.get("rect") or {}
        try:
            ox = min(float(cr["x1"]), float(f["x1"])) - max(float(cr["x0"]), float(f["x0"]))
            wm = max(1e-9, min(float(cr["x1"]) - float(cr["x0"]),
                               float(f["x1"]) - float(f["x0"])))
            if ox / wm < 0.25:
                bad.append({"kind": "cross_col", "block": b.get("block_id"), "idx": f["idx"]})
        except Exception:
            pass
        # ① 页眉入图块：卡自己的文本是版式家具，**且卡顶贴在页顶**（页眉一定在页顶）
        _txt = str(b.get("text") or "")
        _y0 = None
        try:
            _y0 = float(f["y0"])
        except Exception:
            _y0 = None
        if _txt and _is_furniture(_txt, top_band=(_y0 is not None and _y0 <= 0.05)):
            bad.append({"kind": "header_in_figure", "block": b.get("block_id"),
                        "idx": f["idx"], "fig_y0": _y0, "text": _norm(_txt)[:80]})
    # ①' role=figure 的文本块呈版式家具形态（页眉/作者行被标成图），同样限定页顶带
    for b in blocks:
        if str(b.get("role") or "") == "figure" and not (b.get("fig") or {}):
            txt = str(b.get("text") or "")
            r = b.get("rect") or {}
            try:
                top_band = float(r["y1"]) <= 0.12
            except Exception:
                top_band = False
            if txt and _is_furniture(txt, top_band=top_band):
                bad.append({"kind": "header_in_figure", "block": b.get("block_id"),
                            "idx": None, "fig_y0": None, "text": _norm(txt)[:80]})
    # ①" 卡的**裁图里含着页顶宽行**（标题/页眉被判 junk/heading 后被卡吞进去）：
    #     这是视觉专员实测到的真实污染（`2605.15284` p2 的论文标题行被 `Figure 1` 的卡框住），
    #     块文本形态判据抓不到（标题带冒号、86 字符），必须按**几何**判。
    for b, f in cards:
        try:
            fy0 = float(f["y0"]); fy1 = float(f["y1"])
        except Exception:
            continue
        for b2 in blocks:
            if b2 is b:
                continue
            if str(b2.get("role") or "") not in ("junk", "title", "heading", "affiliation"):
                continue
            r2 = b2.get("rect") or {}
            try:
                y1 = float(r2["y1"]); w = float(r2["x1"]) - float(r2["x0"])
            except Exception:
                continue
            if y1 <= 0.10 and w >= 0.45 and fy0 + 0.004 < y1 < fy1:
                bad.append({"kind": "header_in_figure", "block": b.get("block_id"),
                            "idx": f["idx"], "over": str(b2.get("block_id") or ""),
                            "text": _norm(str(b2.get("text") or ""))[:80]})
    # ② 题注被误判 junk
    for b in blocks:
        if str(b.get("role") or "") != "junk":
            continue
        txt = str(b.get("text") or "")
        if _CAP.match(txt):
            bad.append({"kind": "caption_as_junk", "block": b.get("block_id"),
                        "text": _norm(txt)[:80]})
    # ③ 卡里压正文 / ④ 题注落在卡内
    for b, f in cards:
        try:
            fr = {k: float(f[k]) for k in ("x0", "y0", "x1", "y1")}
        except Exception:
            continue
        for b2 in blocks:
            if b2 is b:
                continue
            role2 = str(b2.get("role") or "")
            r2 = b2.get("rect") or {}
            try:
                cx = (float(r2["x0"]) + float(r2["x1"])) / 2
                cy = (float(r2["y0"]) + float(r2["y1"])) / 2
                inside = (fr["x0"] <= cx <= fr["x1"] and fr["y0"] <= cy <= fr["y1"])
                ix = max(0.0, min(float(r2["x1"]), fr["x1"]) - max(float(r2["x0"]), fr["x0"]))
                iy = max(0.0, min(float(r2["y1"]), fr["y1"]) - max(float(r2["y0"]), fr["y0"]))
                cover = (ix * iy) / _area(r2)
            except Exception:
                continue
            if role2 in ("body", "heading") and (inside or cover >= 0.40) \
                    and _looks_prose(str(b2.get("text") or "")):
                bad.append({"kind": "card_over_text", "block": b.get("block_id"),
                            "idx": f["idx"], "over": str(b2.get("block_id") or "")})
            elif role2 == "caption" and inside \
                    and (fr["y0"] + 0.015 < cy < fr["y1"] - 0.015):
                bad.append({"kind": "caption_inside_card", "block": b.get("block_id"),
                            "idx": f["idx"], "caption": str(b2.get("block_id") or "")})
    return bad


def _pick_docs(settings, top: int, docs_arg: str, all_docs: bool) -> list[str]:
    if docs_arg:
        return [d.strip() for d in docs_arg.split(",") if d.strip()]
    con = _guard.sqlite_ro(settings.data_dir / "index.sqlite", timeout=30)
    con.row_factory = sqlite3.Row
    try:
        if all_docs:
            rows = con.execute(
                "SELECT DISTINCT doc_id FROM page_layout WHERE blocks_json LIKE '%\"fig\":%'"
                " ORDER BY doc_id").fetchall()
            return [r["doc_id"] for r in rows]
        cnt: collections.Counter = collections.Counter()
        for r in con.execute("SELECT doc_id, blocks_json FROM page_layout"
                             " WHERE blocks_json LIKE '%\"fig\":%'"):
            cnt[r["doc_id"]] += r["blocks_json"].count('"fig":')
            del r
        return [d for d, _ in cnt.most_common(top)]
    finally:
        con.close()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--docs", default="", help="逗号分隔的 doc_id 列表")
    ap.add_argument("--top-fig", type=int, default=20, help="取图卡数最多的 N 篇")
    ap.add_argument("--all", action="store_true", help="全库所有有图卡的文档")
    ap.add_argument("--out", default="/tmp/figpollute.jsonl")
    args = ap.parse_args()

    settings = load_settings()
    docs = _pick_docs(settings, args.top_fig, args.docs, args.all)
    out = Path(args.out).open("w", encoding="utf-8")
    kinds: collections.Counter = collections.Counter()
    per_doc: dict[str, collections.Counter] = {}
    pages = cards = 0
    t0 = time.time()
    for doc in docs:
        con = _guard.sqlite_ro(settings.data_dir / "index.sqlite", timeout=30)
        con.row_factory = sqlite3.Row
        try:
            rows = con.execute("SELECT page FROM page_layout WHERE doc_id=?"
                               " AND blocks_json IS NOT NULL ORDER BY page", (doc,)).fetchall()
        finally:
            con.close()
        per_doc.setdefault(doc, collections.Counter())
        for r in rows:
            pg = int(r["page"])
            try:
                pb = _layout.page_blocks(settings, doc, pg, write=False)  # P1-9b：只读审计零落盘
            except Exception as exc:                            # noqa: BLE001
                out.write(json.dumps({"kind": "error", "doc_id": doc, "page": pg,
                                      "error": f"{type(exc).__name__}: {exc}"},
                                     ensure_ascii=False) + "\n")
                continue
            blocks = pb.get("blocks") or []
            pages += 1
            cards += sum(1 for b in blocks if b.get("fig"))
            for v in _audit_page(blocks):
                v.update({"doc_id": doc, "page": pg})
                kinds[v["kind"]] += 1
                per_doc[doc][v["kind"]] += 1
                out.write(json.dumps(v, ensure_ascii=False) + "\n")
    out.write(json.dumps({"kind": "summary", "docs": len(docs), "pages": pages, "cards": cards,
                          "kinds": dict(kinds), "seconds": round(time.time() - t0, 1)},
                         ensure_ascii=False) + "\n")
    out.close()
    print(f"[污染体检] 文档 {len(docs)} · 页 {pages} · 卡 {cards} · 用时 {time.time()-t0:.1f}s")
    tot_bad = sum(kinds.values())
    print(f"[污染体检] 污染合计 {tot_bad} 处（占卡数 {100.0*tot_bad/max(1,cards):.1f}%）：{dict(kinds)}")
    worst = sorted(per_doc.items(), key=lambda kv: -sum(kv[1].values()))[:10]
    for d, c in worst:
        if sum(c.values()):
            print(f"   {sum(c.values()):>3} 处  {d[:80]}  {dict(c)}")
    print(f"[污染体检] 峰值 RSS {resource.getrusage(resource.RUSAGE_SELF).ru_maxrss/1024:.0f} MB"
          f" · 明细 {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
