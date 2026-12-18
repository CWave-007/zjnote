"""段落/水印质量硬门（W1/W2）：只用落库的版面数据，秒级可跑、可复现。

W1 水印零入侵
    判据：正文块以"单个字母/符号 + 空格"开头、且该块首行贴在页面左边距（x0<0.05）→ 竖排戳/水印入侵。
    为什么这么判：arXiv 竖排戳被 pdfplumber 逐字拆开后，表现为行首多出 `i`/`p`/`s`/`]` 这类单字符，
    并贴在页面左边距。数字开头的（"2 Background …"、"1 Pronounced …"）是**编号标题/脚注**，不算水印。
    历史基线：修复前 10 篇抽样 12 例，修复后 0 例（旋转词按 upright 过滤后）。

W2 段落纯净
    ①标题块里不得含正文句（heading 被并进段落，逐段翻译会把标题当句子译）；
    ②含图题/表格残片的块不得同时含 ≥2 行正文；
    ③块均行数 3–12（太低=碎，太高=多段并一块）。
"""
from __future__ import annotations

from zjnote.qa.ids import fix as _fix_doc

import re

from zjnote.config import Settings
from zjnote.reading import layout

SAMPLE = [_fix_doc("dc-network/2610.02240"), _fix_doc("dc-network/2609.30914"), _fix_doc("dc-network/2401.02669"),
          _fix_doc("model-perf/1908.06649"), _fix_doc("model-perf/2205.14135"), _fix_doc("model-perf/2311.18677"),
          _fix_doc("dc-network/2609.15889"), _fix_doc("dc-network/2610.24328"), _fix_doc("model-perf/2401.16492"),
          _fix_doc("dc-network/2603.03736")]

_STAMP_HEAD = re.compile(r"^[A-Za-z\]\[\)\('\"|·•]\s+")
_SENT_IN_HEAD = re.compile(r"[a-z]{3,}\s+[a-z]{3,}\s+[a-z]{3,}[.,]")
_CAPTION_LINE = re.compile(r"^(?:TABLE|FIGURE|Fig\.?|Figure)\b")


def _open_margin(block: dict, lines: dict[int, dict]) -> bool:
    ln = lines.get(block.get("line_from") or -1)
    return bool(ln) and float(ln.get("x0") or 1) < 0.05


def _head_row_problems(blocks: list[dict]) -> tuple[list[str], list[str]]:
    """W2b 的两类问题：作者行被栏缝切开 / 跨栏正文块与其它块大面积重叠。"""
    from zjnote.reading.layout import AUTHOR_ROLES, TOPBAND_Y1
    split: list[str] = []
    head = [b for b in blocks
            if b.get("role") in AUTHOR_ROLES
            and float((b.get("rect") or {}).get("y0") or 1) <= TOPBAND_Y1]
    for i in range(len(head)):
        for j in range(i + 1, len(head)):
            a, b = head[i], head[j]
            ra, rb = a.get("rect") or {}, b.get("rect") or {}
            ha = max(1e-6, ra["y1"] - ra["y0"])
            hb = max(1e-6, rb["y1"] - rb["y0"])
            ov = max(0.0, min(ra["y1"], rb["y1"]) - max(ra["y0"], rb["y0"]))
            x_overlap = min(ra["x1"], rb["x1"]) - max(ra["x0"], rb["x0"])
            if ov / min(ha, hb) > 0.6 and x_overlap < 0.02:
                split.append(f"{a.get('block_id')}+{b.get('block_id')} 同一行被切开"
                             f"（y {ra['y0']:.3f}-{ra['y1']:.3f} / {rb['y0']:.3f}-{rb['y1']:.3f}）")
    # 重叠判据用**行区间**而不是 bbox 面积：跨栏合并块的 bbox 本来就是并集，
    # 用面积会把它和邻居判成"重叠"（实测 b6×b3 误报）；真正的问题是"同一批行被算了两次"。
    # 作者区必须是**一块**（合并后）：页首带里 role∈{contact,affiliation} 的块数 >1 就是没合并干净
    if len(head) > 1:
        split.append(f"页首带作者块 {len(head)} 个（应为 1 个通栏块）："
                     + ", ".join(f"{b.get('block_id')}" for b in head))
    overlap: list[str] = []
    body = [b for b in blocks if b.get("role") == "body"]
    for i in range(len(body)):
        for j in range(i + 1, len(body)):
            a, b = body[i], body[j]
            fa, ta = int(a.get("line_from") or -1), int(a.get("line_to") or -1)
            fb, tb = int(b.get("line_from") or -1), int(b.get("line_to") or -1)
            if min(fa, fb) < 0:
                continue
            if max(fa, fb) <= min(ta, tb):
                overlap.append(f"{a.get('block_id')}×{b.get('block_id')} 行区间重叠"
                               f"（{fa}-{ta} / {fb}-{tb}）")
    return split, overlap


def check(settings: Settings, docs: list[str] | None = None, pages: int = 3) -> dict:
    rows, failures = [], []
    tot = {"stamp": 0, "head_body": 0, "caption_mix": 0, "blocks": 0,
           "author_split": 0, "span_overlap": 0}
    for doc in (docs or SAMPLE):
        body = head = mixed = blocks = 0
        line_rows = 0
        samples: list[str] = []
        total = int(layout.page_blocks(settings, doc, 1, with_cont=False).get("pages") or 0)
        for pg in range(1, min(pages, total) + 1):
            pb = layout.page_blocks(settings, doc, pg)
            lines = {l["n"]: l for l in (pb.get("_lines") or [])}
            # page_blocks 已经把 _lines 弹掉 → 重新从库里取一次只用于边距判定
            try:
                from zjnote.core import store as _store
                import json as _json
                conn = _store.connect(settings)
                r = conn.execute("SELECT lines_json FROM page_layout WHERE doc_id=? AND page=?"
                                 " ORDER BY lv DESC LIMIT 1", (doc, pg)).fetchone()
                conn.close()
                lines = {l["n"]: l for l in _json.loads(r[0])} if r else {}
            except Exception:
                lines = {}
            for b in pb["blocks"]:
                t = (b.get("text") or "").strip()
                if b["role"] not in ("body", "heading") or len(t) < 20:
                    continue
                blocks += 1
                line_rows += (b.get("line_to") or 0) - (b.get("line_from") or 0) + 1
                if b["role"] == "body" and _STAMP_HEAD.match(t) and _open_margin(b, lines):
                    body += 1
                    if len(samples) < 3:
                        samples.append(f"p{pg} {b['block_id']} 水印 {t[:42]!r}")
                if b["role"] == "heading" and _SENT_IN_HEAD.search(t[10:]):
                    head += 1
                    if len(samples) < 6:
                        samples.append(f"p{pg} {b['block_id']} 标题含正文 {t[:46]!r}")
                if _CAPTION_LINE.search(t) and t.count("\n") + 1 >= 3:
                    n_prose = sum(1 for ln in t.splitlines() if len(ln) > 60)
                    if n_prose >= 2:
                        mixed += 1
                        if len(samples) < 9:
                            samples.append(f"p{pg} {b['block_id']} 图题混正文 {t[:40]!r}")
        avg = round(line_rows / blocks, 2) if blocks else 0.0
        # ---- W2b：首页作者行通栏（v1.10.0）----
        pb1 = layout.page_blocks(settings, doc, 1, with_cont=False)
        author_rows_split, span_overlap = _head_row_problems(pb1.get("blocks") or [])
        rows.append({"doc": doc, "blocks": blocks, "stamp": body, "head_body": head,
                     "caption_mix": mixed, "avg_lines": avg, "samples": samples,
                     "author_split": len(author_rows_split), "span_overlap": len(span_overlap),
                     "w2b_samples": (author_rows_split + span_overlap)[:3]})
        if author_rows_split:
            failures.append(f"{doc}: W2b 首页作者行被栏缝切开 {len(author_rows_split)} 组"
                            f"（例：{author_rows_split[0]}）")
        if span_overlap:
            failures.append(f"{doc}: W2b 正文块行区间重叠 {len(span_overlap)} 处"
                            f"（例：{span_overlap[0]}）")
        tot["stamp"] += body
        tot["head_body"] += head
        tot["caption_mix"] += mixed
        tot["blocks"] += blocks
        tot["author_split"] += len(author_rows_split)
        tot["span_overlap"] += len(span_overlap)
        if body:
            failures.append(f"{doc}: W1 水印入侵 {body} 例（阈值 0）")
        if head:
            failures.append(f"{doc}: W2 标题块含正文 {head} 例（阈值 0）")
        if mixed:
            failures.append(f"{doc}: W2 图题与正文同块 {mixed} 例（阈值 0）")
        if avg and not (3 <= avg <= 12):
            failures.append(f"{doc}: W2 块均行数 {avg} 越界（要求 3–12）")

        # ---- W2c：Abstract 边界（v1.13.0，T6）----
        # 用户报的现象："Abstract 和 introduction 第一段大部分文字都被当 Abstract 了"。
        # 口径：第 1 页里以 Abstract/摘要 开头的块 ≤2200 字符，且**不得**包含章节标题
        # （`1. Introduction` / `I. INTRODUCTION`）—— 含了就说明标题没被切出来。
        abs_row = None
        for b in (pb1.get("blocks") or []):
            if b.get("junk"):
                continue
            t = (b.get("text") or "").strip()
            if re.match(r"^(?:abstract|a\s*b\s*s\s*t\s*r\s*a\s*c\s*t|摘要)\b", t, re.I):
                abs_row = b
                break
        tot.setdefault("w2c_abs_chars", 0)
        if abs_row is not None:
            at = (abs_row.get("text") or "")
            tot["w2c_abs_chars"] = max(tot["w2c_abs_chars"], len(at))
            if len(at) > 2200:
                failures.append(f"{doc}: W2c Abstract 块 {len(at)} 字 >2200"
                                f"（摘要把后续正文吞进来了）")
            if re.search(r"(?:^|\n)\s*(?:1\.?\s+Introduction|I\.\s+INTRODUCTION)", at):
                failures.append(f"{doc}: W2c Abstract 块里含 Introduction 标题"
                                f"（章节标题没被切出来）")
        # ---- W2d：空格丢失（v1.13.0，T6）----
        # 口径：整页"纯字母长 token（>24 字）"占比 <2%；若这页被标了 text_broken
        # （PDF 字符位置损坏，无法恢复），则**必须**有标记 —— 允许坏 PDF 存在，
        # 不允许"坏了还当正常"。这是诚实性断言，不是放宽。
        long_chars = all_chars = 0
        broken_blocks = 0
        for b in (pb1.get("blocks") or []):
            if b.get("junk"):
                continue
            t = b.get("text") or ""
            all_chars += len(t)
            for tok in re.split(r"\s+", t):
                # 连字符不能豁免：`Short-reachopticalfibercommunications…` 就是粘连词
                if len(tok) > 24 and sum(c.isalpha() for c in tok) >= 20:
                    long_chars += len(tok)
            if b.get("text_broken"):
                broken_blocks += 1
        ratio_d = round(long_chars / max(1, all_chars), 4)
        rows[-1].update({"w2c_abs_chars": len(abs_row.get("text") or "") if abs_row is not None else 0,
                         "w2d_glued": ratio_d, "w2d_broken_blocks": broken_blocks})
        tot.setdefault("w2d_max_glued", 0)
        tot["w2d_max_glued"] = max(tot["w2d_max_glued"], ratio_d)
        if ratio_d >= 0.02 and broken_blocks == 0:
            failures.append(f"{doc}: W2d 缺空格占比 {ratio_d*100:.1f}% ≥2% 且未标 text_broken"
                            f"（要么修好空格，要么标记为文本层异常）")
    return {"gate": "para", "pass": not failures, "totals": tot, "docs": rows,
            "failures": failures}


def report_markdown(result: dict) -> str:
    t = result["totals"]
    lines = ["# 段落/水印硬门（W1/W2）", "",
             f"- 结论：**{'通过' if result['pass'] else '未通过'}**",
             f"- 抽样 {len(result['docs'])} 篇 × 前 3 页：正文块 {t['blocks']}，"
             f"水印 {t['stamp']}，标题含正文 {t['head_body']}，图题混正文 {t['caption_mix']}，"
             f"作者行切开 {t.get('author_split', 0)}，跨栏重叠 {t.get('span_overlap', 0)}", "",
             "| 文档 | 块 | 水印 | 标题含正文 | 图题混正文 | 块均行数 | 作者行切开 | 跨栏重叠 |",
             "|---|---|---|---|---|---|---|---|"]
    for r in result["docs"]:
        lines.append(f"| `{r['doc']}` | {r['blocks']} | {r['stamp']} | {r['head_body']} | "
                     f"{r['caption_mix']} | {r['avg_lines']} | {r.get('author_split', 0)} | "
                     f"{r.get('span_overlap', 0)} |")
    if result["failures"]:
        lines += ["", "## 失败项", *[f"- {f}" for f in result["failures"]]]
    bad = [s for r in result["docs"] for s in r["samples"]]
    if bad:
        lines += ["", "## 样本", *[f"- {s}" for s in bad[:12]]]
    return "\n".join(lines) + "\n"
