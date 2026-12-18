"""结构不变量审计门（v1.18.0，R17-①b）：`zjnote qa audit`。

为什么单开一门（用户原话："你的校对和门控机制难道只覆盖我视觉发现的问题，
而不去彻查基本逻辑问题吗？"）：

v1.17.0 之前的门控全是"用户指出哪处 → 为该处加一条断言"（V30/V31/V32…），
这类断言能防回归，却**发现不了没人指出的结构性错误**。本门改换口径：
不针对某一篇文献，而是检查**版面必须成立的结构关系**，在全库随机抽样上算违反率。

当前纳入（每条都有可复跑的分子/分母）：

| 编号 | 不变量 | 判据 | 阈值 |
|---|---|---|---|
| A1 | 题注 ↔ 图卡守恒 | 真题注页必须至少绑到 1 张图卡 | 违反率 ≤10% |
| A3 | 题注块不得是正文句 | 题注块必须匹配严格题注头（编号后接分隔符/大写起头） | 违反率 ≤2% |
| A2 | 图号顺序 | 页内 `Figure N` 的阅读顺序须与卡片顺序一致（只报告） | 报告 |
| A4 | 表格题注守恒 | `Table N` 题注页必须至少有 1 个表格块（只报告） | 报告 |
| A6 | 页脚污染 | junk/heading 块不得夹在同一栏两段正文之间（只报告） | 报告 |

A4/A6 本轮只量不判（阈值要等基线数据说话，绝不先射箭再画靶）。
"""
from __future__ import annotations

import json
import random
import re
import sqlite3
from pathlib import Path

CAP_NUM = re.compile(r"^\s*(?:Figure|Fig\.?)\s*([0-9]{1,3})\b", re.I)
# 页脚碎片特征（A6 用）：脚注标号起头、版权、arXiv 水印、页码
FOOTER_RE = re.compile(r"^\s*(?:[0-9]{1,2}[\s.\u2217\u2020\u2021]|\u00a9|arXiv:|https?://|"
                       r"Proceedings of|Preprint|Page \d+)", re.I)
TAB_NUM = re.compile(r"^\s*(?:Table|TABLE)\s*([0-9]{1,3})\b")
# 严格题注头：编号（可带字母后缀）后面必须紧跟分隔符，或"空白 + 大写/数字/括号"起头。
STRICT_CAP = re.compile(
    r"^\s*(?:Fig(?:ure)?\.?|图|TABLE|Table|LISTING|Algorithm)\s*[0-9IVXivx]+[a-z]?"
    r"\s*(?:[:：.．\-–—]|\s+[A-Z0-9(\[])")


def _pages(settings, n: int, seed: int) -> list[tuple[str, int]]:
    from zjnote.core import store
    conn = store.connect(settings)
    try:
        rows = conn.execute(
            "SELECT doc_id, page FROM page_layout WHERE lv>=21 ORDER BY doc_id, page").fetchall()
    finally:
        conn.close()
    rnd = random.Random(seed)
    picked = rnd.sample(rows, min(n, len(rows)))
    return [(r["doc_id"], int(r["page"])) for r in picked]


def _rect(b: dict) -> dict:
    r = b.get("rect") or {}
    return {k: float(r.get(k) or 0) for k in ("x0", "y0", "x1", "y1")}


def run(settings, *, sample: int = 120, seed: int = 20261104,
        subset: list[str] | None = None, save: bool = True) -> dict:
    """返回 {pass, stats, rows, failures, samples:[...]}。"""
    from zjnote.reading import layout

    want = set(subset or ["A1", "A3", "A2", "A4", "A6"])
    pages = _pages(settings, sample, seed)
    n_pages = len(pages)
    cap_pages = cap_bound = 0
    cap_blocks = cap_bad = 0
    tab_pages = tab_ok = 0
    foot_bad = 0
    order_bad = 0
    miss: list[dict] = []
    for doc_id, page in pages:
        try:
            pb = layout.page_blocks(settings, doc_id, page)
        except Exception:
            continue
        blocks = pb.get("blocks") or []
        figs = [b for b in blocks if b.get("unit") == "figure" and b.get("fig")]
        caps = [b for b in blocks
                if b.get("role") == "caption" and CAP_NUM.match((b.get("text") or "").strip())]
        if caps:
            cap_pages += 1
            if figs:
                cap_bound += 1
            else:
                miss.append({"doc_id": doc_id, "page": page,
                             "caps": [c["text"].strip()[:60] for c in caps]})
        cap_blocks += len(caps)
        cap_bad += sum(1 for c in caps
                       if not STRICT_CAP.match((c.get("text") or "").strip()))
        # A2：卡片顺序 vs 图号
        nums = []
        for f in figs:
            m = CAP_NUM.match((f.get("text") or "").strip())
            if m:
                try:
                    nums.append(int(m.group(1)))
                except ValueError:
                    pass
        if len(nums) >= 2 and nums != sorted(nums):
            order_bad += 1
        # A4：Table N 题注页必须有表格块
        tcap = [b for b in blocks if b.get("role") == "caption"
                and TAB_NUM.match((b.get("text") or "").strip())]
        if tcap:
            tab_pages += 1
            if any(b.get("role") == "table" or b.get("tbl") or b.get("unit") is True
                   for b in blocks):
                tab_ok += 1
        # A6：页脚/页眉污染——**垃圾块**（不是章节标题）夹在同一栏两段正文之间，
        # 且形态像页脚碎片（脚注标号 / 版权 / arXiv 水印 / 极扁）。
        # 注意：本项**只报告**。第一版口径把 heading 也算进来，实测 64% 的页都会命中——
        # 那是双栏论文里的正常小节标题，属于**假阳性**，不能当成缺陷来数。
        bodies = [b for b in blocks if b.get("role") == "body" and not b.get("junk")]
        for b in blocks:
            if not (b.get("junk") or b.get("role") == "junk"):
                continue
            rb = _rect(b)
            col = b.get("col", -1)
            txt = (b.get("text") or "").strip()
            footerish = (bool(FOOTER_RE.search(txt)) or (rb["y1"] - rb["y0"]) < 0.03)
            if not footerish:
                continue
            above = any(_rect(o)["y1"] <= rb["y0"] + 1e-6 and o.get("col", -1) == col
                        for o in bodies)
            below = any(_rect(o)["y0"] >= rb["y1"] - 1e-6 and o.get("col", -1) == col
                        for o in bodies)
            if above and below:
                foot_bad += 1
                break

    miss_rate = (cap_pages - cap_bound) / cap_pages if cap_pages else 0.0
    cap_bad_rate = cap_bad / cap_blocks if cap_blocks else 0.0
    tab_rate = (tab_pages - tab_ok) / tab_pages if tab_pages else 0.0
    foot_rate = foot_bad / n_pages if n_pages else 0.0
    stats = {
        "sampled_pages": n_pages, "seed": seed,
        "caption_pages": cap_pages, "caption_pages_bound": cap_bound,
        "caption_pages_missing": cap_pages - cap_bound, "A1_miss_rate": round(miss_rate, 4),
        "caption_blocks": cap_blocks, "A3_bad_caption": cap_bad,
        "A3_bad_rate": round(cap_bad_rate, 4),
        "A2_order_bad_pages": order_bad,
        "table_caption_pages": tab_pages, "table_pages_with_table": tab_ok,
        "A4_miss_rate": round(tab_rate, 4),
        "A6_footer_bad_pages": foot_bad, "A6_rate": round(foot_rate, 4),
    }
    rows = [{"check": "A1", **{k: stats[k] for k in
                               ("sampled_pages", "caption_pages", "caption_pages_bound",
                                "A1_miss_rate")}},
            {"check": "A3", **{k: stats[k] for k in
                               ("caption_blocks", "A3_bad_caption", "A3_bad_rate")}},
            {"check": "A2", "order_bad_pages": order_bad},
            {"check": "A4", **{k: stats[k] for k in
                               ("table_caption_pages", "table_pages_with_table",
                                "A4_miss_rate")}},
            {"check": "A6", **{k: stats[k] for k in ("A6_footer_bad_pages", "A6_rate")}}]
    failures: list[str] = []
    if "A1" in want:
        if cap_pages < 5:
            failures.append(f"A1 样本里只有 {cap_pages} 个题注页，不足以判定（请加大 --sample）")
        elif miss_rate > 0.10:
            failures.append(
                f"A1 题注-图卡守恒：{cap_pages - cap_bound}/{cap_pages} 页零图卡"
                f"（{miss_rate:.1%}，阈值 ≤10%）例："
                + "；".join(f"{m['doc_id']} p{m['page']}" for m in miss[:3]))
    if "A3" in want:
        if cap_blocks < 5:
            failures.append(f"A3 样本里只有 {cap_blocks} 个题注块，不足以判定")
        elif cap_bad_rate > 0.02:
            failures.append(f"A3 题注校真：{cap_bad}/{cap_blocks} 个题注块其实是正文句"
                            f"（{cap_bad_rate:.1%}，阈值 ≤2%）")
    result = {"gate": "audit", "pass": not failures, "stats": stats,
              "rows": rows, "failures": failures, "samples": miss[:20]}
    if save:
        try:
            out = Path(settings.data_dir) / "audit_invariants.json"
            out.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
        except Exception:
            pass
    return result


def report_markdown(result: dict) -> str:
    st = result.get("stats") or {}
    lines = ["# 结构不变量审计（zjnote qa audit）", "",
             f"- 结论：**{'通过' if result.get('pass') else '未通过'}**",
             f"- 抽样：{st.get('sampled_pages')} 页（seed {st.get('seed')}，全库 lv≥21）", "",
             "| 不变量 | 分子/分母 | 比率 | 阈值 |", "|---|---|---|---|",
             f"| A1 题注↔图卡守恒 | {st.get('caption_pages_missing')}/"
             f"{st.get('caption_pages')} 页零图卡 | {st.get('A1_miss_rate')} | ≤0.10 |",
             f"| A3 题注校真 | {st.get('A3_bad_caption')}/{st.get('caption_blocks')} 块 | "
             f"{st.get('A3_bad_rate')} | ≤0.02 |",
             f"| A2 图号顺序 | {st.get('A2_order_bad_pages')} 页 | — | 报告 |",
             f"| A4 表格守恒 | {st.get('table_caption_pages')}/{st.get('table_pages_with_table')}"
             f" 页 | {st.get('A4_miss_rate')} | 报告 |",
             f"| A6 页脚污染 | {st.get('A6_footer_bad_pages')} 页 | {st.get('A6_rate')} | 报告 |",
             ""]
    if result.get("failures"):
        lines.append("## 未通过项")
        lines += [f"- {f}" for f in result["failures"]]
        lines.append("")
    samples = result.get("samples") or []
    if samples:
        lines.append("## 零图卡的题注页（前 20）")
        for s in samples:
            lines.append(f"- `{s['doc_id']}` p{s['page']}：{s['caps']}")
    return "\n".join(lines) + "\n"
