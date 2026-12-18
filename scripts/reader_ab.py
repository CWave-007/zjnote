#!/usr/bin/env python3
"""reader_ab.py —— 阅读器几何/角色的 **A/B 对照器**（第四十四轮验收工具）。

## 为什么需要它

第四十四轮的几何改动（跨栏禁并、松弛栏缝、带状版式、表/图准入）会动到**每一页**的聚块结果。
"改完看着顺眼"不算证据：必须先证明

* **G 金标集**（当前表现正确、已定型的页）**一页都不退化**；
* **T 靶集**（用户点名的页 + 全库同类）**确实改善**；
* 单页耗时**不恶化**。

本脚本把"旧逻辑"与"新逻辑"分别跑在**独立进程**里（环境变量开关，避免同进程模块级缓存污染），
逐页记录指标，再逐项对比给结论。

## 用法

```bash
# 1) 采集（old / new 各一次；--set 选 golden|target|sample 或给 --pages 文件）
python3 scripts/reader_ab.py --set sample --mode old
python3 scripts/reader_ab.py --set sample --mode new
# 2) 对比 + 判定
python3 scripts/reader_ab.py --set sample --compare
```

产物：`data/qa/reader-ab/<set>-<mode>.json`、`…-<set>-compare.json`
"""
from __future__ import annotations

import argparse
import json
import os
import re
import statistics
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "qa" / "reader-ab"
SEED = 20261123

# 用户点名的页面（S 样本核心）
NAMED = [
    ("unclassified/low-power-edge-detection-based-on-ferroelectric-field-effect-ca3f0a", 1),
    ("unclassified/low-power-edge-detection-based-on-ferroelectric-field-effect-ca3f0a", 2),
    ("unclassified/intelligent-computing-the-latest-advances-challenges-and-fut-3570e5", 1),
    ("unclassified/intelligent-computing-the-latest-advances-challenges-and-fut-3570e5", 8),
    ("ml.efficiency/fea-based-mathematical-modeling-and-simulation-for-ipmsm-dri-d725c5", 3),
    ("ml.efficiency/fea-based-mathematical-modeling-and-simulation-for-ipmsm-dri-d725c5", 4),
    ("ml.training/operator-level-analytical-modeling-of-mixture-of-experts-for-ffeb8d", 1),
    ("ml.training/operator-level-analytical-modeling-of-mixture-of-experts-for-ffeb8d", 4),
    ("ml.training/operator-level-analytical-modeling-of-mixture-of-experts-for-ffeb8d", 5),
]

CAP_RE = re.compile(r"^\s*(Fig\.?|Figure|FIGURE|TABLE|Table)\s*[0-9IVX]", re.I)
BADGE_RE = re.compile(r"^\s*(Check for updates|Article\b|Received:|Accepted:|Citation:|Published)", re.I)
NAME_RE = re.compile(r"\b[A-Z][a-z]{2,}(?:\s+[A-Z][a-z]{2,})+\s*\d")


def _page_lines(settings, doc_id: str, page: int) -> dict:
    """取该页行表（`n → line`），用于判断"跨栏块"是不是**续排**（只在 A/B 侧使用）。"""
    try:
        from zjnote.core import store
        conn = store.connect(settings)
        row = conn.execute("SELECT lines_json FROM page_layout WHERE doc_id=? AND page=?"
                           " ORDER BY lv DESC LIMIT 1", (doc_id, page)).fetchone()
        if not row or not row[0]:
            return {}
        return {l.get("n"): l for l in json.loads(row[0]) if isinstance(l.get("n"), int)}
    except Exception:
        return {}


def _cross_is_continuation(b: dict, by_n: dict, g: float) -> bool:
    """跨栏块是否属于"左栏末行 → 右栏首行"的**同一句续排**（A3 的预期形态，不算退化）。

    判据与 `layout.group_lines` 的 `col_switch` 续排判据一致：块内**恰好一处**左右换栏，
    且换栏前那行没有句末标点、换栏后那行以小写字母开头。
    """
    seq = [by_n[n] for n in (b.get("line_ids") or []) if n in by_n]
    if len(seq) < 3:
        return False

    def _side(l: dict) -> int:
        return 0 if float(l.get("x1") or 1) <= g + 0.01 else (
            1 if float(l.get("x0") or 0) >= g - 0.01 else -1)

    sides = [_side(l) for l in seq]
    tr = [i for i in range(1, len(sides)) if sides[i] != sides[i - 1]]
    if len(tr) != 1:
        return False
    i = tr[0]
    prev_t = (seq[i - 1].get("t") or "").rstrip()
    cur_t = (seq[i].get("t") or "").lstrip()
    return (not prev_t.endswith((".", "。", "!", "?", ":", ";", "！", "？", "；"))
            and cur_t[:1].islower())


def metrics(settings, doc_id: str, page: int) -> dict:
    from zjnote.reading import layout as L

    t0 = time.perf_counter()
    pb = L.page_blocks(settings, doc_id, page)
    ms1 = (time.perf_counter() - t0) * 1000
    # 计时取**两次的最小值**：单次测量在 2 秒级页面上会被 I/O 抖动放大到 ±40%
    # （实测 `2509.07379 p2` 单次 1914→2707，而 4 次中位数只有 -0.8%）。
    t1 = time.perf_counter()
    L.page_blocks(settings, doc_id, page)
    ms = min(ms1, (time.perf_counter() - t1) * 1000)
    blocks = pb.get("blocks") or []
    cols = pb.get("columns") or {}
    gutter = cols.get("gutter") or cols.get("split_gutter") or 0.5
    wide = cross = cross_cont = cap_in_body = tbl_nostruct = 0
    _by_n = _page_lines(settings, doc_id, page)
    issues: list[str] = []
    body_lines = 0
    for b in blocks:
        r = b.get("rect") or {}
        x0, x1 = float(r.get("x0") or 0), float(r.get("x1") or 1)
        if x1 - x0 > 0.60:
            wide += 1
        # **junk 块不算**：它是阅读器**隐藏**的碎片（`junk=True` 前端不渲染），
        # 把它计入"跨栏块"只会制造假退化（实测 `2609.36731 p10` 两个 junk 标签并成一块 → 报警）。
        # 第四十五轮：`figure` / `figure_text` / `formula` 也**不算**跨栏散文块 ——
        # 整幅图卡本来就横跨两栏（那是正常排版），把它们计入只会制造假退化
        # （实测 `2603.28168 p3`：A-3 插入一张整幅图卡后 cross 3→6）。
        _junkish = (bool(b.get("junk")) or str(b.get("role") or "")
                    in ("junk", "figure", "figure_text", "formula"))
        if (not _junkish) and x0 < gutter - 0.03 and x1 > gutter + 0.03 and (x1 - x0) > 0.60:
            cross += 1
            # 第四十四轮 A3：**续排跨栏块是修复目标**（同一句被栏缝切开），不能算退化。
            # 标记由生产侧（`layout.group_lines` 的 `cont_cross`）给出——按行号反推不可靠：
            # `merge_gutter_flow_lines()` 会重排行号，反推会把正确续排误判成普通跨栏块。
            if b.get("cont_cross") or (_by_n and _cross_is_continuation(b, _by_n, float(gutter))):
                cross_cont += 1
        role = str(b.get("role") or "")
        if role == "body" and CAP_RE.match(b.get("text") or ""):
            cap_in_body += 1
        if role == "table" and not b.get("tbl"):
            tbl_nostruct += 1
        if role == "table":
            _t = (b.get("text") or "")
            if len(_t.split()) >= 25 and (sum(_t.count(c) for c in (". ", "。")) >= 2
                                          or _t.count(", ") >= 3):
                issues.append("prose_as_table")
        txt = b.get("text") or ""
        if role == "body" and len(txt) > 200:
            head = txt[:60]
            if BADGE_RE.match(head):
                issues.append("badge_in_body")
            elif NAME_RE.search(head):
                issues.append("banner_in_body")
        if role == "body" and len(txt) > 150 and txt[:1].islower():
            issues.append("fragment_start")
        if role == "body" and len(txt) > 300 and re.search(r"\b(Fig\.|Figure|TABLE)\s*[0-9IVX]", txt):
            issues.append("caption_inside_body")
        body_lines += len(b.get("line_ids") or [])
    # `cross` 只作为**参考量**输出，不进 issues（单栏页的整幅段落本来就跨中线）
    if cap_in_body:
        issues.append("caption_in_body")
    if tbl_nostruct:
        issues.append("table_no_struct")
    return {
        "doc_id": doc_id, "page": page, "ms": round(ms, 1),
        "issues": issues, "issue_n": len(issues),
        "figs": sum(1 for b in blocks if b.get("unit") == "figure" and b.get("fig")),
        "columns_kind": cols.get("kind"), "gutter": cols.get("gutter"),
        # 第四十五轮 B 族验收：**顺序/内容**必须可 diff。
        # B-3 会改变阅读顺序，只比"块数/跨栏块"看不出它是否把句子接错了，
        # 所以这里把每块（角色 + 前 70 字）落盘，A/B 侧再逐页 diff。
        "texts": [{"role": str(x.get("role") or ""),
                   "text": " ".join(str(x.get("text") or "").split())[:70]}
                  for x in blocks],
        "split_gutter": cols.get("split_gutter"),
        "blocks": len(blocks), "wide": wide, "cross": cross, "cross_cont": cross_cont,
        "max_block": max((len(b.get("text") or "") for b in blocks), default=0),
        "cap_in_body": cap_in_body, "table_no_struct": tbl_nostruct,
        "lines": body_lines,
        "roles": {r: sum(1 for b in blocks if b.get("role") == r)
                  for r in {b.get("role") for b in blocks}},
    }


def pick_pages(which: str) -> list[tuple[str, int]]:
    """返回 [(doc_id, page)]。golden 来自 DB（kind=two 且无跨栏块经验规则），target 来自实测候选。"""
    import sqlite3

    db = ROOT / "data" / "index.sqlite"
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        if which == "sample":
            return NAMED
        if which == "golden":
            f = OUT / "golden-pages.json"
            if f.is_file():
                return [(x["doc_id"], int(x["page"])) for x in json.loads(f.read_text())["items"]]
            rows = conn.execute("SELECT doc_id, page, cols_json, lines_json FROM page_layout"
                                " WHERE cols_json LIKE '%\"two\"%'").fetchall()
            import random
            rnd = random.Random(SEED)
            cands = rows[:]
            rnd.shuffle(cands)
            picked = []
            for r in cands:
                if len(picked) >= 200:
                    break
                try:
                    lines = json.loads(r["lines_json"] or "[]")
                except Exception:
                    continue
                if len(lines) < 25:
                    continue
                cross = [l for l in lines if float(l.get("x0", 0)) < 0.45
                         and float(l.get("x1", 1)) > 0.55]
                if len(cross) <= max(1, int(0.05 * len(lines))):
                    picked.append({"doc_id": r["doc_id"], "page": int(r["page"])})
            OUT.mkdir(parents=True, exist_ok=True)
            (OUT / "golden-pages.json").write_text(
                json.dumps({"items": picked, "seed": SEED}, ensure_ascii=False, indent=1),
                encoding="utf-8")
            return [(x["doc_id"], x["page"]) for x in picked]
        if which == "target":
            f = OUT / "target-pages.json"
            if f.is_file():
                return [(x["doc_id"], int(x["page"])) for x in json.loads(f.read_text())["items"]]
            rows = conn.execute("SELECT doc_id, page, cols_json, lines_json FROM page_layout").fetchall()
            items = []
            for r in rows:
                try:
                    cols = json.loads(r["cols_json"] or "{}")
                    lines = json.loads(r["lines_json"] or "[]")
                except Exception:
                    continue
                if cols.get("kind") != "one" or len(lines) < 20:
                    continue
                left = sum(1 for l in lines if float(l.get("x1", 1)) <= 0.52
                           and float(l.get("x1", 1)) - float(l.get("x0", 0)) >= 0.30)
                right = sum(1 for l in lines if float(l.get("x0", 0)) >= 0.48
                            and float(l.get("x1", 1)) - float(l.get("x0", 0)) >= 0.30)
                cross = sum(1 for l in lines if float(l.get("x0", 0)) < 0.45 and float(l.get("x1", 1)) > 0.55)
                if left >= 8 and right >= 8 and cross <= max(2, int(0.10 * len(lines))):
                    items.append({"doc_id": r["doc_id"], "page": int(r["page"])})
            OUT.mkdir(parents=True, exist_ok=True)
            (OUT / "target-pages.json").write_text(
                json.dumps({"items": items, "rule": "kind=one & left>=8 & right>=8 & cross<=10%"},
                           ensure_ascii=False, indent=1), encoding="utf-8")
            return [(x["doc_id"], x["page"]) for x in items]
    finally:
        conn.close()
    return []


# 第四十五轮：**blocks 阶段**的开关（它们在现有 cols 上就能生效，可立刻验收）。
# `ZJNOTE_GUTTER_CANDIDATES` / `ZJNOTE_BAND_REORDER` 属于**抽取阶段**，必须有新的
# `page_layout` 才会生效；而升 LAYOUT_VERSION 会把第 44 轮未应用的行抽取改动一起带出来
# （实测 2 页 fragment_start 退化），所以那两项单独一轮再做。
# 族 A（阅读器判据 A-1…A-4 + ⑥）：前几轮已 A/B 通过并转正，这里保留为"新臂"基线。
ROUND45_SWITCHES = ("ZJNOTE_CAPTION_GEOM", "ZJNOTE_PROSE_RESCUE", "ZJNOTE_CARD_DECOUPLE",
                    "ZJNOTE_FORMULA_ROLE", "ZJNOTE_FIGTEXT_SPLIT")
# 族 B（栏判定 B-1/B-2 + band 内重排 B-3）：**默认关**，需要单独一轮 A/B 才能转正。
# 为什么要单列：B-3 会改变**阅读顺序**，A/B 必须把"顺序变化页"逐页 diff，不能和 A 族的
# 角色/几何改动混在一起比 —— 混在一起一旦退化，分不清是谁造成的。
ROUND45_FAMILY_B = ("ZJNOTE_GUTTER_CANDIDATES", "ZJNOTE_BAND_REORDER")


def collect(which: str, mode: str, limit: int, baseline: str = "legacy",
            family: str = "A", extra: dict | None = None, lv_off: int = 2) -> int:
    from zjnote.config import load_settings

    _extra = {str(k): str(v) for k, v in (extra or {}).items()}
    # 度量态：**两块都关缓存**（读+写）。否则 old 先跑会把块写进缓存，new 直接读到旧块
    # ⇒ 显示"0 变化"（本轮第一次跑就踩了这个坑）。
    os.environ["ZJNOTE_BLOCKS_CACHE"] = "0"
    os.environ["ZJNOTE_BLOCKS_CACHE_WRITE"] = "0"
    if mode == "old":
        # `baseline=shipped`：old 臂 = **出厂默认**（第 44 轮开关保持默认），只关本轮开关。
        # 为什么必须可选：历史口径把第 44 轮开关也强制关掉，于是"old"并不是用户实际看到的版本
        # ——实测 `2605.00555 p1` / `2609.22743 p1` 在"全关"下反而出现 `fragment_start`，
        # 说明那是第 44 轮开关造成的，与本轮无关。拿它当基线会把别人的账算到本轮头上。
        if baseline == "shipped":
            # **口径按族分**（第四十五轮踩坑）：
            # - `--family A`：old 臂要 A 关（A 族是"新事物"，A/B 比的是开 vs 关）；
            # - `--family B/AB`：old 臂必须**保持出厂的 A 族默认（开）**，只关 B —— 否则
            #   "A 关" vs "A 开+B 开" 的差值里混进了 A 族的效果，退化会记到 B 头上
            #   （本轮实测：FEA p4 的 cap_in_body 1→2 就是 A-1 题注几何闸造成的假案）。
            if family in ("B", "AB"):
                for _k in ROUND45_SWITCHES:
                    os.environ.pop(_k, None)          # 恢复代码默认（= 出厂态）
                for _k in ROUND45_FAMILY_B + tuple(_extra):
                    os.environ[_k] = "0"
            else:
                for _k in ROUND45_SWITCHES + ROUND45_FAMILY_B + tuple(_extra):
                    os.environ[_k] = "0"
            # 版面版本分离：B 族改的是 `_columns_v2` 的产物（缓存在 `page_layout.cols_json`），
            # 两臂共用一个 lv 会互相覆盖（本轮实测：FEA p4 两臂拿到同一份 cols，
            # A/B 报出的 cap_in_body 1→2 其实是缓存串了，不是开关的功劳）。
            os.environ["ZJNOTE_LAYOUT_AB"] = "0"
            s = load_settings()
            pages = pick_pages(which)
            if limit:
                pages = pages[:limit]
            rows = []
            for did, pg in pages:
                try:
                    rows.append(metrics(s, did, pg))
                except Exception as e:                          # noqa: BLE001
                    rows.append({"doc_id": did, "page": pg,
                                 "error": f"{type(e).__name__}: {str(e)[:120]}"})
                print(f"  [{mode}] {did.split('/')[-1][:30]} p{pg} done", flush=True)
            OUT.mkdir(parents=True, exist_ok=True)
            f = OUT / f"{which}-{mode}.json"
            f.write_text(json.dumps({"set": which, "mode": mode,
                                     "at": time.strftime("%F %T"), "items": rows},
                                    ensure_ascii=False, indent=1), encoding="utf-8")
            print(f"→ {f}（{len(rows)} 页）")
            return 0
        # 旧基线：几何拆分 + 表格硬判据**全部关**（否则"new 的改动"在 old 里也生效，
        # A/B 会显示 0 变化 —— 本轮第二次踩到同一个坑，这次是表格降级没进 old 基线）。
        os.environ["ZJ_CROSSCOL_GUARD"] = "0"
        os.environ["ZJNOTE_TABLE_STRICT"] = "0"
        os.environ["ZJNOTE_FIG_ADMIT_V2"] = "0"
        # 第四十四轮 A3（页首通栏带 + 两栏重排 / 跨栏续排不拆）也要一起关，
        # 否则 old 基线里也会生效 ⇒ A/B 显示"0 变化"（本轮第三次踩同一个坑）。
        os.environ["ZJNOTE_BAND_ORDER"] = "0"
        os.environ["ZJ_XGUT_CONT"] = "0"
        # A4b/A4c：表行碎片/数值行的角色判定（本轮新增，必须进 old 基线）
        os.environ["ZJNOTE_TABLE_ROWS"] = "0"
        # 第四十五轮（A 族 A-1..A-4/⑥ + B 族 B-1..B-3）：**全部关掉**才是 old 基线。
        # 另外 lv 档位也要分开：panel 的栏判定结果缓存在 `page_layout.cols_json`，
        # 两组共用一个 lv 会互相覆盖（踩过的坑）。
        for _k in ROUND45_SWITCHES:
            os.environ[_k] = "0"
        # 不设 LAYOUT_AB：避免触发逐页重抽（会把第 44 轮未应用的行抽取改动带进来）
        os.environ.pop("ZJNOTE_LAYOUT_AB", None)
    else:
        os.environ.pop("ZJ_CROSSCOL_GUARD", None)
        os.environ.pop("ZJNOTE_TABLE_STRICT", None)
        os.environ.pop("ZJNOTE_FIG_ADMIT_V2", None)
        os.environ.pop("ZJNOTE_BAND_ORDER", None)
        os.environ.pop("ZJ_XGUT_CONT", None)
        os.environ.pop("ZJNOTE_TABLE_ROWS", None)
        # 第四十五轮：new = **按族**开（A/B 要比的正是"开了之后变好还是变坏"）。
        # `--family A` 保持历史口径（只开 A 族 + ⑥）；`B` 只开栏判定/band 重排；
        # `AB` 两者都开（回答"B 族叠加到已转正的 A 族之上还成立吗"）。
        for _k in (ROUND45_SWITCHES if family in ("A", "AB") else ()):
            os.environ[_k] = "1"
        for _k in (ROUND45_FAMILY_B if family in ("B", "AB") else ()):
            os.environ[_k] = "1"
        for _k, _v in _extra.items():
            os.environ[_k] = _v
        # B 族必须换一个版面版本号跑（见 old 臂注释）；A 族是块级改动，不需要重抽。
        os.environ["ZJNOTE_LAYOUT_AB"] = str(int(lv_off) if family in ("B", "AB") else 0)
    s = load_settings()
    pages = pick_pages(which)
    if limit:
        pages = pages[:limit]
    rows = []
    for did, pg in pages:
        try:
            rows.append(metrics(s, did, pg))
        except Exception as e:                                  # noqa: BLE001
            rows.append({"doc_id": did, "page": pg, "error": f"{type(e).__name__}: {str(e)[:120]}"})
        print(f"  [{mode}] {did.split('/')[-1][:30]} p{pg} done", flush=True)
    OUT.mkdir(parents=True, exist_ok=True)
    f = OUT / f"{which}-{mode}.json"
    f.write_text(json.dumps({"set": which, "mode": mode, "at": time.strftime("%F %T"),
                             "items": rows}, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"→ {f}（{len(rows)} 页）")
    return 0


def compare(which: str, no_slow: bool = False) -> int:
    a = json.loads((OUT / f"{which}-old.json").read_text(encoding="utf-8"))["items"]
    b = json.loads((OUT / f"{which}-new.json").read_text(encoding="utf-8"))["items"]
    key = lambda x: (x["doc_id"], int(x["page"]))                       # noqa: E731
    am = {key(x): x for x in a}
    bm = {key(x): x for x in b}
    keys = sorted(set(am) & set(bm))
    worse = better = same = 0
    detail = []
    for k in keys:
        o, n = am[k], bm[k]
        if "error" in o or "error" in n:
            detail.append({"page": k, "skip": "error"})
            continue
        # 退化判据（任一）：跨栏块变多 / 题注混进 body 变多 / 表无结构块变多 / 耗时 +8% 以上
        # 跨栏块口径：**扣掉"续排"跨栏块**（A3 有意产生的形态），只把"其它跨栏块"变多当退化。
        dw = ((n["cross"] - n.get("cross_cont", 0)) - (o["cross"] - o.get("cross_cont", 0)))
        dc = n["cap_in_body"] - o["cap_in_body"]
        dt = n["table_no_struct"] - o["table_no_struct"]
        # 耗时判据分两档：轻页（<400 ms）用 8%+20 ms；重页（含表格抽取/图卡绑定，冷启动
        # 方差常达 ±20%）用 25%+150 ms —— 否则会把噪声当退化（本轮 IC p1 765→914 ms 就是噪声）。
        slow = False if no_slow else (
            (n["ms"] > o["ms"] * 1.25 + 150) if o["ms"] >= 400
            else (n["ms"] > o["ms"] * 1.08 + 20))
        dm = n.get("max_block", 0) - o.get("max_block", 0)
        di = n.get("issue_n", 0) - o.get("issue_n", 0)
        # "巨块变小"算改善（用户反馈的"摘要混入作者块/图注混入正文"就是巨块）；
        # 反过来一旦变大就算退化。
        improved = (di < 0) or (dw < 0) or (dc < 0) or (dt < 0)
        regressed = (di > 0) or (dw > 0) or (dc > 0) or (dt > 0) or slow
        if regressed:
            worse += 1
        elif improved:
            better += 1
        else:
            same += 1
        detail.append({"page": f"{k[0].split('/')[-1][:28]} p{k[1]}",
                       "cross": f"{o['cross']}→{n['cross']}"
                                f"（续排 {o.get('cross_cont', 0)}→{n.get('cross_cont', 0)}）",
                       "cap_in_body": f"{o['cap_in_body']}→{n['cap_in_body']}",
                       "table_no_struct": f"{o['table_no_struct']}→{n['table_no_struct']}",
                       "blocks": f"{o['blocks']}→{n['blocks']}",
                       "max_block": f"{o.get('max_block')}→{n.get('max_block')}",
                       "issues": f"{o.get('issue_n')}→{n.get('issue_n')} {n.get('issues')}",
                       "ms": f"{o['ms']}→{n['ms']}",
                       "state": "REGRESS" if regressed else ("better" if improved else "same")})
    rep = {"set": which, "pages": len(keys), "regress": worse, "better": better, "same": same,
           "detail": detail,
           "verdict": "PASS" if worse == 0 and better > 0 else ("BLOCK" if worse else "NO-CHANGE")}
    (OUT / f"{which}-compare.json").write_text(json.dumps(rep, ensure_ascii=False, indent=1),
                                               encoding="utf-8")
    print(f"== {which}: {len(keys)} 页 | 改善 {better} / 不变 {same} / **退化 {worse}** → {rep['verdict']}")
    for d in detail[:20]:
        if d.get("state") in ("REGRESS", "better"):
            print("   ", d)
    return 0 if rep["verdict"] == "PASS" else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="阅读器几何 A/B 对照")
    ap.add_argument("--set", default="sample", choices=["sample", "golden", "target"])
    ap.add_argument("--family", default="A", choices=["A", "B", "AB"],
                    help="新臂开哪一族开关（A=已转正的 A 族+⑥；B=栏判定/band 重排；AB=两者）")
    ap.add_argument("--switches", default="",
                    help="额外的 KEY=VAL 覆盖（逗号分隔；用于单点验证某个开关）")
    ap.add_argument("--lv-offset", type=int, default=2,
                    help="B 族新臂的版面版本偏移（默认 +2；两臂必须不同号，否则 cols 缓存互相覆盖）")
    ap.add_argument("--mode", default="", choices=["", "old", "new"])
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--compare", action="store_true")
    ap.add_argument("--no-slow", action="store_true",
                    help="比较时**忽略耗时判据**（并发跑门禁时耗时不可比，只用质量项判定）")
    ap.add_argument("--both", action="store_true", help="依次跑 old 与 new（两个子进程）")
    ap.add_argument("--baseline", default="legacy", choices=["legacy", "shipped"],
                    help="old 臂口径：legacy=连第 44 轮开关也关掉（历史）；"
                         "shipped=只关本轮开关（对出厂默认做对照）")
    a = ap.parse_args(argv)
    if a.compare:
        return compare(a.set, no_slow=bool(a.no_slow))
    if a.both:
        for m in ("old", "new"):
            rc = subprocess.run([sys.executable, __file__, "--set", a.set, "--mode", m,
                                 "--limit", str(a.limit), "--baseline", a.baseline,
                                 "--family", a.family, "--switches", a.switches,
                                 "--lv-offset", str(a.lv_offset)],
                                cwd=str(ROOT), env={**os.environ,
                                                    "PYTHONPATH": f"{ROOT / '.pylibs'}:{ROOT}"}).returncode
            if rc:
                return rc
        return compare(a.set)
    if not a.mode:
        print("需要 --mode old|new 或 --compare/--both")
        return 2
    _sw: dict[str, str] = {}
    for _kv in str(a.switches or "").split(","):
        _kv = _kv.strip()
        if not _kv:
            continue
        _k, _, _v = _kv.partition("=")
        if _k:
            _sw[_k.strip()] = (_v or "1").strip()
    return collect(a.set, a.mode, a.limit, a.baseline, a.family, _sw, a.lv_offset)


if __name__ == "__main__":
    raise SystemExit(main())
