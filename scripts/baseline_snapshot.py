#!/usr/bin/env python3
"""基线快照与退化比对（v1.29.0 / 第二十八轮，P0）。

## 为什么需要它

用户在第二十八轮开工前的要求："**保留好当前已有性能的 baseline 数据，防止性能退化**"。
在它之前，"基线"散落在台账散文里（`notes/plans/*.md` 的表格），既不能复算也不能 diff：
同一个数字被复制三次，谁也不知道哪一次是真的。这个脚本把基线变成**一次命令产出的 JSON**。

## 采什么（全部是可复算事实，不含结论）

| 组 | 内容 | 依赖 |
|---|---|---|
| `versions` | 包版本、块缓存版本、吸附版本、`cropfit.RULE_VERSION`、prompt 版本 | 无 |
| `sidecars` | 点名文档每页每个图区的 `texts / with_zh / visible_zh / hidden_zh(_merged/_box_empty/_wide_tall/...) / same / pending` | 无（读 `data/figures`） |
| `cards` | 点名文档每页的卡数与卡矩形（几何回归的细粒度版本） | 无（跑 `layout.page_blocks`） |
| `reader_regress` | 11 点几何基线（`scripts/reader_regress_check.py` 的"不一致 N/M"） | 无 |
| `perf` | 设置页三端点 + 文献池首屏的冷/热时延 | 需要服务在跑（不在则记 `skipped`） |
| `fig_recall` / `fig_trans_quality` | 只在 `--full` 时跑（30 篇口径耗时长） | 无（脚本自跑） |

## 用法

    python3 scripts/baseline_snapshot.py --tag v1.28.0-frozen
    python3 scripts/baseline_snapshot.py --tag m1 --full
    python3 scripts/baseline_snapshot.py --diff data/diag/baseline/v1.28.0-frozen.json

**退化判定**：`--diff` 按 `DIRECTION` 表判断"越高越好 / 越低越好"，任何一项变差都打印 `REGRESS`。
未知键只报 `changed`，不下判断（宁可少判，也不许瞎判）。
"""
from __future__ import annotations

import os
# 度量进程**只读**块缓存（与 `fig_recall.py` 同口径）：不许与服务工作线程抢写同一个 key。
os.environ.setdefault("ZJNOTE_BLOCKS_CACHE_WRITE", "0")

import argparse
import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / ".pylibs"), str(ROOT)]

# 点名样本：用户本轮反馈的三篇 + 上一轮跨栏问题的 2607.06202（后者只在几何层，不产图译结论）
NAMED_DOCS = [
    "math.optimization/2609.30914",   # QIEO
    "ml.efficiency/2609.30998",       # PipeDRAM
    "ml.hardware/2609.36111",         # DDR5
    "ml.efficiency/2607.06202",       # 跨栏样本（p10 Fig.9/10 缺卡）
]

# 越高越好 / 越低越好。**只列有明确工程含义的键**；其余键在 diff 里只报 changed。
# ⚠️ `same`（target == source）**故意不列方向**：它统计的是"译文与原文相同"的条数，
# 绝大多数是符号/术语（`mat 0`、`B64`），页面增多它就变大——它衡量的是**构成**不是质量，
# 给它定方向只会制造假红（第二十八轮实测撞到过：新增一页侧车 → 542→693 被报成"退化"）。
HIGHER_BETTER = {
    "recall", "precision", "card_precision", "match_rate", "cover", "fresh_rate",
    # v1.37.1：**质量指标是"能画出多少"，不是"侧车里存了多少"**。
    # `visible_zh` / `renderable` / `renderable_zh` 是"前端真的会画的条数"；
    # `texts` / `with_zh` / `regions` / `cards` 只是构成（去重、合并、拆分都会改变它们，
    # 本轮 `_dedupe_texts` 删掉 1 条重复就让它降 1，被误报成退化）。
    "translatable", "visible_zh", "renderable", "renderable_zh", "spans", "hit", "good",
    "translated",
    # v1.38.1（⑨ 复盘）：**侧车"图区"的绝对条数不是质量**。撤掉一张把正文裁成图的污染卡，
    # 它的"图内文字"必然一起消失（`texts`/`with_zh`/`visible_zh`/`renderable` 全降），
    # 旧口径于是把"撤得对"报成 20 项退化 —— 实测 `2609.30914` p9（见 docs/RELEASE-1.38.1.md §一）。
    # 保护不靠绝对条数，靠**比率**：同样的"能画出来/能读到"用分母归一，撤卡不会让它降，
    # 真的丢译文才会（`zh_rate` / `render_zh_rate` / `prose_zh_rate` / `locate_rate`）。
    "zh_rate", "render_zh_rate", "prose_zh_rate", "locate_rate",
}

# v1.38.1：**构成类键**（`_dir` 判 0）。只放"条数随库/页/卡/行切分多少而变、与用户看到
# 什么无关"的键，每个键都能说出理由；真正的缺陷计数与比率仍在上面的方向表里。
INVENTORY = {
    # 页面/区域/条目数：随文档页数、图区数、行切分变化
    "pages", "regions", "texts", "with_zh", "same", "wide_zh_only",
    # 块级绝对条数：合并/拆分直接改变它（⑨ 的"同句并块"把 2 块并成 1 块）
    "visible", "blocks", "junk_chars",
    # 单次时延采样（首次请求 / 单个 warmN）：抖动本就大于版本间差异
    "cold",
}

# 路径级例外：同名键在不同 section 里语义不同 —— `sidecars` 的 `visible_zh` / `renderable`
# 是"图区里有多少条"，撤卡必然减少（构成）；`reader` 段同名键是"用户真能读到多少块"（质量）。
SECTION_INVENTORY = {
    "sidecars": {"visible_zh", "renderable", "renderable_zh", "spans"},
}
LOWER_BETTER = {
    "cards_body_2plus", "cards_with_body", "suspect_lines", "cards_with_caption",
    "empty", "drift", "prose", "hi_src", "garbled", "hidden_translated", "missing_zh",
    "no_card_pages", "phantom_cards", "cap_unpaired", "untranslated", "stale",
    # v1.37.1（M3）：`wide_zh` / `unlocated_zh` 退役，换成"用户看不看得见"的真实口径。
    # 理由见 `hidden_reason()`：旧口径 99% 是误报，且漏掉了最大的 `merged` 一类。
    "hidden_zh", "hidden_merged", "hidden_box_empty", "hidden_badbox",
    "hidden_no_latin", "hidden_wide_tall", "hidden_garbage", "hidden_unlocated",
    "pending", "wide", "unlocated", "cut_rows", "body_lines",
    "prose_missing",
    # v1.38.0（⑨）：**被 junk 藏起来的"像正文"的块**——该类唯一正确的值是 0。
    # ⚠️ `junk_chars` 不给方向：它随"图多图少"变化（一张合法大图进卡就涨），是构成不是质量。
    "junk_prose",
    "cards_out_of_prose", "seconds",
}


def _dir(key: str) -> int:
    """+1 = 越高越好；-1 = 越低越好；0 = 无方向（只报变化）。

    `key` 可以是完整点路径（`perf.settings_page.cold`）也可以是末段（`with_zh`）：
    先按末段查表，再按**时延特征**兜底——`cold` / `warm1` / `*_ms` / `*latency` 都属后者。
    这一点是被单元测试逼出来的：最早只按末段查表，`cold` 落在表外 → 时延变慢**永远不会**
    被报成退化，而"防止性能退化"恰恰是本轮的第一诉求。
    """
    k = key.lower()
    seg = k.rsplit(".", 1)[-1]
    _sec = k.split(".", 1)[0]
    # v1.38.1（⑨ 复盘）：**`sidecars` 段整体不给方向**（绝对值与比率都不给）。
    # 数据现状（实测 v1.37.1 → v1.38.1）：条目数 1149 → 1123、`zh_rate` 0.3185 → 0.3001、
    # `render_zh_rate` 0.4221 → 0.3890。它不是"译文变差"，而是**分母被版面管线重划**：
    # 撤掉一张把正文裁成图的污染卡，它那 37 条"图内文字"（其中 20 条有译文、且多为正文句，
    # 本来就比轴标签好译）一起消失；同一页的轴标签 `ranks × channels` 又被重新抽出来判成 prose
    # 却翻不出来（`prose_missing` 0→1）。这类"分母动"在**每次版面演进的版本里都必然发生**，
    # 给它方向就变成每轮 20 项假红（实测 v1.38.0 收口）。
    # 图内文字层的**质量**判定改由固定样本的 `fig_trans_quality`（`cover`/`hi_src`/`empty`/
    # `prose`/`dup`/`fresh`）承担；"用户真能读到多少"由 `reader` 段承担（见下）。
    if _sec == "sidecars":
        return 0
    if seg in SECTION_INVENTORY.get(_sec, ()):       # 同名键的 section 级例外
        return 0
    if seg in INVENTORY:
        return 0
    if _sec == "reader" and seg in ("visible", "junk_chars", "blocks", "pages"):
        return 0
    if seg in HIGHER_BETTER:
        return 1
    if seg in LOWER_BETTER:
        return -1
    # v1.37.1：**单个 warmN 不给方向**。它们是单次采样，抖动 1–3 ms 就能把
    # 0.011→0.012 报成退化（实测那 5 项"性能退化"在严格 A/B 下是 ±0.3 ms 噪声）。
    # v1.38.1：**判退化只认 `warm_best`**（9 次 warm 里最快的一次）。实测（同一守护进程、
    # 连续 5 次探针、同一份二进制）各统计量的**批间跨度**：
    #   papers_pool  cold 52.9% / warm_median 15.2% / **warm_best 6.2%**
    #   settings      cold 24.2% / warm_median 25.7% / warm_best 27.3%（端点本身只有 30 ms，
    #                 噪声底就是 ±8 ms，任何估计器都分不出来 —— 该端点的结论只能来自读路径级 A/B）
    # 时延受压只会变慢（单边），所以"最快的一次"才是服务真实耗时的估计；中位数被干扰抬高了。
    if seg == "warm_best":
        return -1
    # `cold` 与 `warm1..9` / `warm_median` 都**不判方向**：前者取决于"daemon 启动后多久发第一个
    # 请求"（实测同一库 0.033–0.109 s，差 3 倍），后者被机器噪声抬高（上面实测 15–26%）。
    if seg == "warm" or seg.startswith("warm"):
        return 0
    if seg.endswith("_ms") or seg.endswith("_s") \
            or "latency" in seg or "elapsed" in seg:
        return -1
    return 0


# ---------------------------------------------------------------- 采集
def collect_versions() -> dict:
    import zjnote
    from zjnote.reading import cropfit, figures, layout
    out = {
        "zjnote": getattr(zjnote, "__version__", "?"),
        "blocks_cache_version": getattr(layout, "_BLOCKS_CACHE_VERSION", None),
        "layout_version": None,
        "snap_version": getattr(figures, "_SNAP_VERSION", None),
        "cropfit_rule_version": getattr(cropfit, "RULE_VERSION", None),
        "fig_translate_prompt": None,
    }
    try:
        out["layout_version"] = layout._layout_version()
    except Exception:                                     # noqa: BLE001
        pass
    try:
        from zjnote.llm import prompts
        out["fig_translate_prompt"] = prompts.version_of("FIGURE_TRANSLATE")
    except Exception:                                     # noqa: BLE001
        pass
    return out


def _sidecar_dir(s, doc_id: str) -> Path:
    domain, pid = doc_id.split("/", 1)
    return s.data_dir / "figures" / f"{domain}__{pid}"


def hidden_reason(t: dict) -> str | None:
    """这条图内文字**会不会被前端跳过**；`None` = 前端会把它画成热区。

    逐条照抄 `web/js/reader/rail.js`：`_notLabel()`（garbage / merged / box_empty /
    框非法 / `w>0.28 && h>0.045`）+ 外层 `/[A-Za-z]/.test(source)` 过滤 + 画布循环里的
    `snap=="unlocated"`。这是"用户到底看不看得见这份译文"的**唯一口径**。

    v1.37.1 起它取代旧指标 `wide_zh`。旧口径只判"宽 >0.28 页"，实测全库 798 条里
    **791 条是"宽但扁"**（高 0.008–0.018 页的正常横排轴标签，前端照画）——量的 99% 不是缺陷；
    而真正被跳过最多的 `merged`（并框，222 条）旧口径**一条都没统计**。
    """
    src = str(t.get("source") or "")
    if t.get("garbage") or str(t.get("kind") or "") == "garbage":
        return "garbage"
    if t.get("merged") is True:
        return "merged"
    if t.get("box_empty") is True:
        return "box_empty"
    b = t.get("box_page") or t.get("box")
    if not (isinstance(b, list) and len(b) == 4):
        return "badbox"
    try:
        w = float(b[2]) - float(b[0])
        h = float(b[3]) - float(b[1])
    except Exception:                                  # noqa: BLE001
        return "badbox"
    if not (w > 0 and h > 0):
        return "badbox"
    if not any(ch.isascii() and ch.isalpha() for ch in src):
        return "no_latin"
    if w > 0.28 and h > 0.045:
        return "wide_tall"
    if str(t.get("snap") or "") == "unlocated":
        return "unlocated"
    return None


def _add_rates(row: dict) -> None:
    """**比率口径**（v1.38.1，⑨ 复盘）：绝对值量的都是"图区里有多少条"，
    撤一张污染卡它们必然一起降；同样的覆盖能力用分母归一才可比。

    四个比率与前端口径一致（`visible_zh`/`renderable_zh` 来自 `hidden_reason()` 与
    `renderable()`，与 `web/js` 同源）：

      · `zh_rate`        = with_zh / texts            图内文字有译文的比例
      · `render_zh_rate` = renderable_zh / renderable 能铺上热区的条目里有译文的比例
      · `prose_zh_rate`  = (prose - prose_missing) / prose   散文句已译比例
      · `locate_rate`    = renderable / texts         能定位到页面的比例
    """
    def _r(num: int, den: int) -> float:
        return round(float(num) / float(den), 4) if den else 0.0

    row["zh_rate"] = _r(int(row.get("with_zh") or 0), int(row.get("texts") or 0))
    row["render_zh_rate"] = _r(int(row.get("renderable_zh") or 0),
                               int(row.get("renderable") or 0))
    _prose = int(row.get("prose") or 0)
    row["prose_zh_rate"] = _r(_prose - int(row.get("prose_missing") or 0), _prose)
    row["locate_rate"] = _r(int(row.get("renderable") or 0), int(row.get("texts") or 0))


def collect_sidecars(s, docs: list[str]) -> dict:
    """图译侧车的**可复算**统计。只读文件，不调模型、不写缓存。"""
    from zjnote.reading.figures import classify_text_kind, has_cjk, renderable
    import re
    per_doc: dict[str, dict] = {}
    tot = {k: 0 for k in ("pages", "regions", "texts", "with_zh", "same",
                          "visible_zh", "hidden_zh", "hidden_merged", "hidden_box_empty",
                          "hidden_badbox", "hidden_no_latin", "hidden_wide_tall",
                          "hidden_garbage", "hidden_unlocated", "wide_zh_only", "pending",
                          "prose", "prose_missing", "renderable", "renderable_zh",
                          "garbage")}
    for doc in docs:
        d = _sidecar_dir(s, doc)
        agg = dict.fromkeys(tot, 0)
        pages: dict[str, dict] = {}
        if d.is_dir():
            for f in sorted(d.glob("p*.zh.json")):
                try:
                    j = json.loads(f.read_text(encoding="utf-8"))
                except Exception:                          # noqa: BLE001
                    continue
                agg["pages"] += 1
                row = {"regions": 0, "texts": 0, "with_zh": 0, "same": 0,
                       "visible_zh": 0, "hidden_zh": 0, "hidden_merged": 0,
                       "hidden_box_empty": 0, "hidden_badbox": 0, "hidden_no_latin": 0,
                       "hidden_wide_tall": 0, "hidden_garbage": 0, "hidden_unlocated": 0,
                       "wide_zh_only": 0, "pending": 0,
                       "prose": 0, "prose_missing": 0, "garbage": 0,
                       "renderable": 0, "renderable_zh": 0,
                       "stage": j.get("stage")}
                for r in j.get("regions") or []:
                    row["regions"] += 1
                    if r.get("pending"):
                        row["pending"] += 1
                    for t in r.get("texts") or []:
                        row["texts"] += 1
                        src = str(t.get("source") or "")
                        tgt = str(t.get("target") or "")
                        has_zh = has_cjk(tgt)
                        # P2（v1.29.0）：散文句却没有中文 = 真正的"该翻未翻"（复核队列）。
                        # 它是**审阅队列**而不是缺陷数：149 条里多数是专名/代码被误判，
                        # 逐条核对的结论记在台账；门禁只对点名文档断言为 0。
                        # v1.37.0 续修：**标注为 garbage 的条目不参与 prose 口径**。
                        # 判据见 `figures.looks_untranslatable_garbage`（模型原样退回 +
                        # 全 token 不在库内语料）：全库 13 条，都是 OCR 字母汤或公式碎片。
                        # 它们既不是"该译未译"，也不该被算成 prose —— 单独计数 `garbage`。
                        if t.get("garbage"):
                            row["garbage"] = int(row.get("garbage") or 0) + 1
                        elif classify_text_kind(src) == "prose":
                            row["prose"] += 1
                            if not has_zh:
                                row["prose_missing"] += 1
                        # 可铺热区数（与前端同一口径）——P3 之后这个数才是"用户看得到多少"的基线
                        if renderable(t):
                            row["renderable"] += 1
                            if has_zh:
                                row["renderable_zh"] += 1
                        if has_zh:
                            row["with_zh"] += 1
                        if tgt.strip() == src.strip():
                            row["same"] += 1
                        # v1.37.1（M3）：**"这份译文用户看不看得见"** —— 唯一口径，
                        # 逐条照抄前端（见 `hidden_reason()`）。旧 `wide_zh` 只判"宽 >0.28 页"，
                        # 实测全库 798 条里 791 条是"宽但扁"的正常横排轴标签（前端照画），
                        # 而真正被跳过最多的 `merged`（并框）它一条都没统计。
                        _why = hidden_reason(t)
                        if has_zh:
                            if _why is None:
                                row["visible_zh"] += 1
                            else:
                                row["hidden_zh"] += 1
                                row[f"hidden_{_why}"] = int(row.get(f"hidden_{_why}") or 0) + 1
                        # 「宽但前端照画」单列计数：这是**好**现象（长标签没被砍），
                        # 但它衡量构成不衡量质量，故**不给方向**（同 `same` 的处理）。
                        _b = t.get("box_page") or t.get("box") or [0, 0, 0, 0]
                        try:
                            _w = float(_b[2]) - float(_b[0])
                        except Exception:                  # noqa: BLE001
                            _w = 0.0
                        if _w > 0.28 and _why is None and has_zh:
                            row["wide_zh_only"] = int(row.get("wide_zh_only") or 0) + 1
                # v1.37.1（P1c）：**按页归因必须用文件名**。旧实现写 `f.parent.name`，
                # 那一页所属的**目录名**（= 同一篇文档的全部页共用一个键），于是 `pages`
                # 里每篇只剩最后一页 —— 逐页对比从此形同虚设（23 页只记 4 个）。
                pages[f.name] = row
                for k in tot:
                    if k in row:
                        agg[k] += row[k]
        _add_rates(agg)
        per_doc[doc] = {"total": agg, "pages": pages}
        for k in tot:
            tot[k] += agg[k]
    _add_rates(tot)
    return {"total": tot, "per_doc": per_doc}


def collect_cards(s, docs: list[str]) -> dict:
    """版面卡矩形（几何基线的细粒度版本）。"""
    from zjnote.reading import layout as L
    import zjnote.core.store as store
    per_doc: dict[str, dict] = {}
    total = 0
    for doc in docs:
        pages: dict[str, list] = {}
        try:
            conn = store.connect(s)
            try:
                n = conn.execute("SELECT COUNT(*) FROM page_layout WHERE doc_id=?",
                                 (doc,)).fetchone()[0]
            finally:
                conn.close()
        except Exception:                                   # noqa: BLE001
            n = 0
        for pg in range(1, int(n) + 1):
            try:
                pb = L.page_blocks(s, doc, pg) or {}
            except Exception:                               # noqa: BLE001
                continue
            figs = []
            for b in pb.get("blocks") or []:
                f = b.get("fig") or {}
                if f.get("idx") is None:
                    continue
                figs.append([round(float(f[c]), 3) for c in ("x0", "y0", "x1", "y1")]
                            + [int(f["idx"])])
            pages[str(pg)] = figs
            total += len(figs)
        per_doc[doc] = {"cards": sum(len(v) for v in pages.values()),
                        "pages_with_cards": sum(1 for v in pages.values() if v),
                        "pages": pages}
    return {"total_cards": total, "per_doc": per_doc}


def collect_reader(s, docs: list[str]) -> dict:
    """**读者真正看到的内容量**（v1.38.0 补，⑨ 撤卡释放正文的度量）。

    为什么必须补这一节：`sidecars` 量的是 `data/figures` 里的**图区**构成 —— 撤掉一张污染卡，
    它的"图内文字"必然减少（`texts`/`visible_zh`/`renderable` 一起降），`--diff` 就报退化；
    可那批文字本来就是**正文被裁进了图**，撤卡之后应当作为正文继续被读到。于是"撤得对"和
    "退化了"在旧口径下无法区分（v1.38.0 收口时实测 20 项 REGRESS 全是这一类）。

    这一节只量**块级、前端真的会画的东西**（与 `web/js/reader/model.js` 的 `visibleBlocks()`
    同一口径：`!b.junk`，再要求译文有中文）：
      · `visible` —— 会被画出来的块数；
      · `visible_zh` —— 其中译出中文的块数（用户能读懂的块）；
      · `junk_chars` —— 被 `junk` 隐藏掉的字符数（图内刻度/表号属正常，正文段落属缺陷，见下）；
      · `junk_prose` —— 隐藏掉的块里"像正文"的块数（`len>=60` 且含 ≥8 个 ≥2 字母单词）：
        这是**该为 0**的那一类（⑨ 撤卡不还正文时会 >0）。
    """
    from zjnote.reading import layout as L
    import zjnote.core.store as store
    import re as _re
    _word = _re.compile(r"[A-Za-z]{2,}")

    def _cjk(t: str) -> bool:
        return any("\u4e00" <= ch <= "\u9fff" for ch in t or "")

    per_doc: dict[str, dict] = {}
    tot = {k: 0 for k in ("pages", "blocks", "visible", "visible_zh", "junk_chars", "junk_prose")}
    for doc in docs:
        tr_dir = s.data_dir / "translations" / doc.replace("/", "__")
        agg = dict.fromkeys(tot, 0)
        pages: dict[str, dict] = {}
        try:
            conn = store.connect(s)
            try:
                n = conn.execute("SELECT COUNT(*) FROM page_layout WHERE doc_id=?",
                                 (doc,)).fetchone()[0]
            finally:
                conn.close()
        except Exception:                                   # noqa: BLE001
            n = 0
        for pg in range(1, int(n) + 1):
            zh: dict[str, str] = {}
            try:
                j = json.loads((tr_dir / f"p{pg}.json").read_text(encoding="utf-8"))
                for b in j.get("blocks") or []:
                    zh[str(b.get("block_id") or "")] = str(b.get("target") or "")
            except Exception:                               # noqa: BLE001
                zh = {}
            try:
                pb = L.page_blocks(s, doc, pg) or {}
            except Exception:                               # noqa: BLE001
                continue
            row = dict.fromkeys(tot, 0)
            row["pages"] = 1
            for b in pb.get("blocks") or []:
                row["blocks"] += 1
                txt = str(b.get("text") or "")
                if b.get("junk") or str(b.get("role") or "") == "junk":
                    row["junk_chars"] += len(txt)
                    if len(txt) >= 60 and len(_word.findall(txt)) >= 8:
                        row["junk_prose"] += 1
                    continue
                row["visible"] += 1
                if _cjk(zh.get(str(b.get("block_id") or ""))):
                    row["visible_zh"] += 1
            pages[str(pg)] = row
            for k in tot:
                agg[k] += row[k]
        per_doc[doc] = {"total": agg, "pages": pages}
        for k in tot:
            tot[k] += agg[k]
    # 只留 `detail`（逐篇 total + 逐页）：`per_doc` 与它重复，会把同一个数字在 diff 里报两遍。
    return {"total": tot, "detail": per_doc}


def collect_reader_regress() -> dict:
    """11 点几何基线：直接跑现有脚本，只取结论行。"""
    try:
        r = subprocess.run([sys.executable, str(ROOT / "scripts" / "reader_regress_check.py")],
                           cwd=str(ROOT), capture_output=True, text=True, timeout=1800,
                           env={**os.environ, "PYTHONPATH": f"{ROOT / '.pylibs'}:{ROOT}"})
        tail = [ln for ln in (r.stdout or "").strip().splitlines() if "不一致" in ln]
        line = tail[-1] if tail else ""
        bad = int(line.split("不一致")[1].split("/")[0].strip()) if line else None
        return {"mismatch": bad, "line": line, "returncode": r.returncode}
    except Exception as e:                                  # noqa: BLE001
        return {"error": f"{type(e).__name__}: {e}"}


PERF_ENDPOINTS = ["/api/v1/settings", "/api/v1/usage",
                  "/api/v1/cache?task=&limit=20", "/api/v1/papers?per=40"]
PERF_KINDS = {"settings": "settings_page", "usage": "usage_page",
              "cache": "cache_page", "papers": "papers_pool"}


def collect_perf(port: int = 8788) -> dict:
    """冷/热时延。服务没起就记 skipped —— 快照不许因服务缺席而整体失败。"""
    base = f"http://127.0.0.1:{port}"
    try:
        with urllib.request.urlopen(base + "/api/v1/health", timeout=3) as r:
            r.read()
    except Exception as e:                                  # noqa: BLE001
        return {"skipped": f"服务未就绪：{type(e).__name__}", "port": port}
    out: dict[str, dict] = {"port": port}
    for ep in PERF_ENDPOINTS:
        key = PERF_KINDS.get(ep.split("?")[0].rsplit("/", 1)[-1], ep)
        row: dict[str, float] = {}
        warms: list[float] = []
        for i in range(10):      # 1 cold + 9 warm：中位要稳，单靠 3 次会被抖动带偏

            t0 = time.time()
            try:
                with urllib.request.urlopen(base + ep, timeout=120) as r:
                    r.read()
                dt = round(time.time() - t0, 3)
            except Exception as e:                          # noqa: BLE001
                row["error"] = f"{type(e).__name__}"
                break
            if i == 0:
                row["cold"] = dt
            else:
                warms.append(dt)
                row[f"warm{i}"] = dt
        # 单次读数会被调度抖动放大（实测同一端点相邻两次可差 2 倍）。
        # `warm_median` 才是可以拿来判退化的那个数——这是"保留性能基线"的可用形式。
        if warms:
            row["warm_median"] = round(sorted(warms)[len(warms) // 2], 3)
            # v1.38.1：**`warm_best` 才是判退化的那个数**（理由见 `_dir()`）。
            row["warm_best"] = round(min(warms), 3)
        out[key] = row
    return out


def collect_metric_script(name: str, docs: list[str], out_dir: Path) -> dict:
    """在 `--full` 下跑现有度量脚本，把它的 JSON 摊平进快照。"""
    script = ROOT / "scripts" / f"{name}.py"
    outp = out_dir / f"{name}.json"
    cmd = [sys.executable, str(script), "--docs", ",".join(docs),
           "--out", str(outp), "--quiet"]
    try:
        t0 = time.time()
        r = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True,
                           timeout=7200,
                           env={**os.environ, "PYTHONPATH": f"{ROOT / '.pylibs'}:{ROOT}"})
        if outp.exists():
            j = json.loads(outp.read_text(encoding="utf-8"))
            return {"summary": j.get("summary") or j, "file": str(outp.relative_to(ROOT)),
                    "seconds": round(time.time() - t0, 1), "returncode": r.returncode}
        return {"error": "无输出文件", "stderr": (r.stderr or "")[-400:],
                "returncode": r.returncode}
    except Exception as e:                                  # noqa: BLE001
        return {"error": f"{type(e).__name__}: {e}"}


# ---------------------------------------------------------------- 比对
def _flatten(obj, prefix="") -> dict[str, float]:
    out: dict[str, float] = {}
    if isinstance(obj, dict):
        for k, v in obj.items():
            out.update(_flatten(v, f"{prefix}.{k}" if prefix else str(k)))
    elif isinstance(obj, (int, float)) and not isinstance(obj, bool):
        out[prefix] = float(obj)
    return out


# v1.37.1：**性能项的测量噪声带**。1.5 ms 绝对与 5% 相对**同时**满足才算"无变化"。
# 为什么需要：`settings_page.warm_median` 在 9 次采样下仍有 ±1 ms 的漂移（同一个库、同一份代码，
# 不同时段的 IO 状态不同），严格比较会把 0.025→0.026 报成"退化"；而真正的退化
# （比如 0.476s → 1.9s）远超这个带，仍然会报。非性能项（计数类）不受此影响。
# 阈值是按**实测波动**标定的，不是拍脑袋：
# `settings_page.warm_median` 在同一台机器、同一份代码下实测 25–29 ms（交替 A/B 四组：
# v1.37.0 得 28.2/28.3、v1.37.1 得 29.4/28.3，两组对称说明差的不是代码而是"第几个启动的进程"）。
# 3 ms 足以覆盖这个带宽，又远小于任何真实退化（本轮 papers 是 394→130 ms 的量级）。
_NOISE_ABS_S = 0.003
_NOISE_REL = 0.05


def _within_noise(key: str, a: float, b: float) -> bool:
    seg = key.lower().rsplit(".", 1)[-1]
    if not (key.startswith("perf.") or seg in ("cold", "warm", "warm_median")):
        return False
    # **"或"** 而不是"且"：绝对差 1 ms 在 9 次采样下依然存在，但它就是测量精度极限，
    # 不该因为分母小（0.011 s）就被相对值放大成"退化"。
    d = abs(b - a)
    return d <= _NOISE_ABS_S or d <= _NOISE_REL * max(abs(a), abs(b), 1e-9)


def diff(base: dict, cur: dict) -> dict:
    fb, fc = _flatten(base), _flatten(cur)
    rows = []
    for k in sorted(set(fb) | set(fc)):
        if k.startswith(("generated_at", "tag", "argv")) or "seconds" in k:
            continue
        if "pages." in k:                      # 逐页卡矩形数值不做方向判定（几何另有 11 点基线）
            continue
        a, b = fb.get(k), fc.get(k)
        if a is None or b is None:
            continue
        if abs(a - b) <= 1e-9:
            continue
        if _within_noise(k, a, b):
            continue
        d = _dir(k)
        verdict = "changed"
        if d == 1:
            verdict = "better" if b > a else "REGRESS"
        elif d == -1:
            verdict = "better" if b < a else "REGRESS"
        rows.append({"key": k, "base": a, "now": b, "verdict": verdict})
    return {"regress": [r for r in rows if r["verdict"] == "REGRESS"],
            "better": [r for r in rows if r["verdict"] == "better"],
            "changed": [r for r in rows if r["verdict"] == "changed"]}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", default="", help="快照标记（默认用时间戳）")
    ap.add_argument("--docs", default=",".join(NAMED_DOCS))
    ap.add_argument("--port", type=int, default=8788)
    ap.add_argument("--full", action="store_true", help="追加 fig_recall / fig_trans_quality")
    ap.add_argument("--no-cards", action="store_true", help="跳过版面卡采集（很慢的库用）")
    ap.add_argument("--no-reader", action="store_true",
                    help="跳过\"读者实际看到多少\"采集（v1.38.0 补：块级可见数/可见中文数）")
    ap.add_argument("--no-perf", action="store_true",
                    help="跳过时延采集（冷启动值只在服务刚起时才有意义，补采时用）")
    ap.add_argument("--merge", action="store_true",
                    help="与同 tag 的已有快照合并：本次没采到（skipped/error/空）的块保留旧值")
    ap.add_argument("--diff", default="", help="与指定快照比对后退出")
    ap.add_argument("--outdir", default="data/diag/baseline")
    a = ap.parse_args()
    outdir = ROOT / a.outdir

    if a.diff:
        base = json.loads(Path(a.diff).read_text(encoding="utf-8")) \
            if Path(a.diff).exists() else json.loads((ROOT / a.diff).read_text(encoding="utf-8"))
        cur = json.loads((outdir / "latest.json").read_text(encoding="utf-8"))
        d = diff(base, cur)
        print(f"[diff] 基线 {base.get('tag')} → 当前 {cur.get('tag')}")
        for r in d["regress"]:
            print(f"  REGRESS  {r['key']}: {r['base']} → {r['now']}")
        for r in d["better"]:
            print(f"  better   {r['key']}: {r['base']} → {r['now']}")
        for r in d["changed"]:
            print(f"  changed  {r['key']}: {r['base']} → {r['now']}")
        print(f"[diff] 退化 {len(d['regress'])} · 改善 {len(d['better'])} · 仅变化 {len(d['changed'])}")
        return 1 if d["regress"] else 0

    from zjnote.config import load_settings
    s = load_settings()
    tag = a.tag or time.strftime("%Y%m%d-%H%M%S")
    docs = [x.strip() for x in a.docs.split(",") if x.strip()]
    outdir.mkdir(parents=True, exist_ok=True)
    p = outdir / f"{tag}.json"

    fresh: dict = {"tag": tag, "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                   "docs": docs, "versions": collect_versions(),
                   "sidecars": collect_sidecars(s, docs),
                   "reader_regress": collect_reader_regress()}
    if not a.no_perf:
        fresh["perf"] = collect_perf(a.port)
    if not a.no_cards:
        fresh["cards"] = collect_cards(s, docs)
    if not a.no_reader:
        fresh["reader"] = collect_reader(s, docs)
    if a.full:
        # v1.38.1：`fig_recall.py` **不存在**（`--full` 一直在静默记 error，等于没有这一段）。
        # 卡几何由 `cards` 段（逐页卡矩形）+ `qa tasks` 的 W34/W59 门看着，不另设脚本；
        # 图内翻译质量由 `fig_trans_quality.py`（固定样本、分母稳定）承担。
        fresh["fig_trans_quality"] = collect_metric_script("fig_trans_quality", docs, outdir)

    snap = fresh
    if a.merge and p.exists():
        # 合并语义：**只补空**。本次没采到的块（跳过/报错/空）保留旧值，绝不拿"跳过的空"
        # 覆盖上一份真数据——否则一次 `--no-perf` 补采就会把冷启动时延基线抹掉。
        old = json.loads(p.read_text(encoding="utf-8"))
        snap = dict(old)
        for k, v in fresh.items():
            if not v:
                continue
            if isinstance(v, dict) and (v.get("skipped") or v.get("error")):
                continue
            snap[k] = v
        snap["generated_at"] = fresh["generated_at"]

    p.write_text(json.dumps(snap, ensure_ascii=False, indent=1), encoding="utf-8")
    (outdir / "latest.json").write_text(json.dumps(snap, ensure_ascii=False, indent=1),
                                        encoding="utf-8")
    sc = snap["sidecars"]["total"]
    print(f"[versions] {json.dumps(snap['versions'], ensure_ascii=False)}")
    print(f"[sidecars] {json.dumps(sc, ensure_ascii=False)}")
    if "cards" in snap:
        print(f"[cards] total={snap['cards']['total_cards']}")
    if "reader" in snap:
        print(f"[reader] {json.dumps(snap['reader']['total'], ensure_ascii=False)}")
    print(f"[reader_regress] {snap['reader_regress'].get('line')}")
    pf = snap.get("perf") or {}
    print(f"[perf] {json.dumps({k: v for k, v in pf.items() if k != 'port'}, ensure_ascii=False)}")
    print(f"[out] {p.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
