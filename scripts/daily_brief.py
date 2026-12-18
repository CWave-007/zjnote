#!/usr/bin/env python3
"""daily_brief.py —— ResearchSpace 日/周/月报 md → 结构化 json（kb-paper-ingest v2.0 配套）。

解析目标（rules.md §5/§7）：
  1) overview 总览表：# 序号 / arXiv id / rating(★) / hot(🔥⭐) / aidc_relevance / cleaned(🗑️)
  2) details 详细摘要：### N. <标题> (★) …… **核心方法**：/**主要局限**：/**AIDC启示**：
  3) cleaned 清理集合（三态来源：清理记录行 / 总览表行内 🗑️已清理 / 散体 ### ~~id~~ [已清理...]）

降级纪律：任何字段缺失置 None/缺省，不丢整篇；解析失败数量写入 meta.parsed_issues。

用法：
  python3 scripts/daily_brief.py --report path/to/daily_report.md          # 单报告 → stdout json
  python3 scripts/daily_brief.py --root <workspace目录> --json out.json     # 扫全部报告聚合
  python3 scripts/daily_brief.py --root <workspace> --extract-cleaned       # 只输出清理集合
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ARXIV_RE = re.compile(r"\d{4}\.\d{4,5}")
# 总览表行：| 3 | **FastEEP** (2610.18451) | 核心贡献 | AIDC相关度 | ★★★★★ | 🔥 |
#   或 10-23 态：| 1 | **Piper** (2605.05049) | 贡献 | AIDC相关度 | 🔥★★★★★ |
#   或周报态：| 7 | **ByteSplat** (2610.02851) | ... | ... | 🗑️已清理 | ★★★★☆ | ⭐ |
ROW_RE = re.compile(r"^\|\s*(\d+)\s*\|(.+?)\|?\s*$")
STAR_RE = re.compile(r"★{1,5}(?:☆{0,4})?")
CLEAN_MARK = "🗑️已清理"
BLOCK_HDR_RE = re.compile(r"^###\s+(\d+)[\.\、]\s*(.+?)\s*$")
CLEAN_LINE_RE = re.compile(r"已清理（[^）]*）：([0-9.,\s、]+)")
CLEAN_STRIKE_RE = re.compile(r"^###\s+~~(\d{4}\.\d{4,5})~~\s*\[已清理")
DETAIL_FIELDS = ("核心方法", "关键定量结果", "主要局限", "AIDC启示")
FIELD_RE = re.compile(r"^\*\*(核心方法|关键定量结果|主要局限|AIDC启示)\*\*[:：]\s*(.*)$")


def _split_row(line: str) -> list[str]:
    body = line.strip().strip("|")
    return [c.strip() for c in body.split("|")]


def _extract_hot_rating(cells: list[str]) -> tuple[str, str]:
    """从任意单元格组合中拆出 hot(🔥/⭐) 与 rating(★…)。"""
    hot, rating = "", ""
    for c in cells:
        if "🔥" in c:
            hot = "🔥"
        elif "⭐" in c:
            hot = "⭐"
        m = STAR_RE.search(c)
        if m and m.group(0).count("★"):
            candidate = m.group(0)
            if len(candidate) > len(rating):
                rating = candidate
    return rating, hot


def parse_report(path: Path) -> dict:
    text = path.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()
    issues = []

    # --- cleaned 集合（来源 1：清理记录行）
    cleaned: set[str] = set()
    for ln in lines:
        m = CLEAN_LINE_RE.search(ln)
        if m:
            cleaned.update(ARXIV_RE.findall(m.group(1)))
    # --- cleaned 集合（来源 3：散体 ~~id~~）
    for ln in lines:
        m = CLEAN_STRIKE_RE.match(ln)
        if m:
            cleaned.add(m.group(1))

    # --- overview 总览表
    overview: dict[str, dict] = {}   # id -> {idx, rating, hot, aidc_relevance, cleaned, name}
    in_table = False
    hdr_seen = False
    for ln in lines:
        if re.match(r"^\|\s*#\s*\|", ln) and "论文" in ln:
            in_table, hdr_seen = True, True
            continue
        if in_table:
            if re.match(r"^\|[\s\-:|]+\|\s*$", ln):
                continue  # markdown 分隔行 |---|---| —— 跳过但保持表格状态
            if not (ln.startswith("|") and ROW_RE.match(ln)):
                if hdr_seen:
                    in_table = False  # 表格结束
                continue
            cells = _split_row(ln)
            if len(cells) < 4:
                continue
            try:
                idx = int(cells[0])
            except ValueError:
                continue
            body = "|".join(cells[1:])
            ids = ARXIV_RE.findall(body)
            if not ids:
                continue
            aid = ids[0]
            name_m = re.search(r"\*\*(.+?)\*\*", cells[1])
            name = name_m.group(1) if name_m else ""
            row_cleaned = any(CLEAN_MARK in c for c in cells)
            if row_cleaned:
                cleaned.add(aid)
            rating, hot = _extract_hot_rating(cells[1:])
            # AIDC 相关度列：通常倒数第2或第3列；取含中文字符、非★、非🗑️、最长的短文本列（截 80 字）
            cand = []
            for c in cells[2:]:
                if STAR_RE.search(c) or CLEAN_MARK in c or c in ("🔥", "⭐"):
                    continue
                if ARXIV_RE.search(c) and len(c) < 25:
                    continue
                cand.append(c)
            aidc = cand[-1][:120] if cand else ""
            if aid not in overview:  # 首现优先：防同名统计表覆写总览表
                overview[aid] = {
                    "idx": idx, "name": name, "rating": rating or None, "hot": hot,
                    "aidc_relevance": aidc or None, "cleaned": row_cleaned,
                }
            elif row_cleaned:
                overview[aid]["cleaned"] = True

    # --- details 详细摘要（按 ### N. 序号对齐 overview idx）
    details: dict[str, dict] = {}
    cur_no: int | None = None
    cur_field: str | None = None
    cur_aid: str | None = None
    cur_plain: list[str] = []
    cur_buf: dict[str, list[str]] = {}
    order2id: dict[int, str] = {}
    for k, v in overview.items():
        order2id.setdefault(v["idx"], k)  # 首个 idx 优先

    def flush():
        nonlocal cur_no, cur_buf, cur_aid, cur_plain
        if cur_no is None:
            return
        aid = cur_aid or order2id.get(cur_no)
        rec: dict[str, str] = {}
        for f, buf in cur_buf.items():
            rec[{"核心方法": "brief_method", "主要局限": "brief_limitations",
                 "AIDC启示": "aidc_implications", "关键定量结果": "brief_results"}[f]] = "\n".join(buf).strip()
        if not rec and cur_plain:
            # 月报形态：无中文字段，正文为英文摘要拷贝 → brief_abstract（截 400 字）
            joined = " ".join(x for x in cur_plain if x and not x.startswith("**arXiv**"))
            if joined.strip():
                rec["brief_abstract"] = joined.strip()[:400]
        if aid and rec:
            details[aid] = rec
        elif rec and not aid:
            issues.append(f"detail #{cur_no} 无法对齐总览表 id")
    in_detail = False
    for ln in lines:
        h = BLOCK_HDR_RE.match(ln)
        if h:
            flush()
            cur_no, cur_buf, cur_field, cur_aid, cur_plain = int(h.group(1)), {}, None, None, []
            in_detail = True
            continue
        if in_detail and (ln.startswith("## ") or (ln.startswith("### ") and not h)):
            flush()
            cur_no, in_detail = None, False
            continue
        if in_detail and cur_no is not None:
            ax = re.match(r"^\*\*arXiv\*\*[:：]\s*(\d{4}\.\d{4,5})\s*$", ln)
            if ax:
                cur_aid = ax.group(1)
                continue
            fm = FIELD_RE.match(ln)
            if fm:
                cur_field = fm.group(1)
                cur_buf.setdefault(cur_field, []).append(fm.group(2))
            elif cur_field and ln.strip() and not ln.startswith("---"):
                cur_buf[cur_field].append(ln.strip())
            elif ln.strip() and not cur_buf:
                cur_plain.append(ln.strip())
    flush()

    return {
        "report_file": path.name,
        "report_kind": ("monthly" if "monthly" in path.stem else
                        "weekly" if "weekly" in path.stem else "daily"),
        "overview": overview,
        "details": details,
        "cleaned": sorted(cleaned),
        "meta": {
            "overview_rows": len(overview),
            "details_parsed": len(details),
            "cleaned_count": len(cleaned),
            "parsed_issues": issues[:20],
        },
    }


def aggregate(workspace: Path) -> dict:
    """扫 workspace/**/05_reports/*.md 聚合成 id→brief 映射（首个报告优先，不覆盖）。"""
    out: dict[str, dict] = {}
    cleaned_all: set[str] = set()
    reports = sorted(workspace.glob("*/05_reports/*_report_*.md"))
    for rp in reports:
        p = parse_report(rp)
        cleaned_all.update(p["cleaned"])
        for aid, ov in p["overview"].items():
            if aid in out:
                continue
            det = p["details"].get(aid, {})
            out[aid] = {
                "report": rp.name,
                "report_kind": p["report_kind"],
                "rating": ov.get("rating"), "hot": ov.get("hot") or "",
                "aidc_relevance": ov.get("aidc_relevance"),
                "brief_method": det.get("brief_method"),
                "brief_limitations": det.get("brief_limitations"),
                "aidc_implications": det.get("aidc_implications"),
                "brief_abstract": det.get("brief_abstract"),
                "cleaned": bool(ov.get("cleaned")),
            }
        for aid in p["cleaned"]:
            if aid not in out:
                out[aid] = {"report": rp.name, "report_kind": p["report_kind"],
                            "rating": None, "hot": "", "aidc_relevance": None,
                            "brief_method": None, "brief_limitations": None,
                            "aidc_implications": None, "brief_abstract": None,
                            "cleaned": True}
            else:
                out[aid]["cleaned"] = True
    return {"briefs": out, "cleaned": sorted(cleaned_all),
            "reports_scanned": [r.name for r in reports]}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--report", help="单报告路径")
    ap.add_argument("--root", help="workspace 根目录（聚合模式）")
    ap.add_argument("--json", help="输出 json 路径")
    ap.add_argument("--extract-cleaned", action="store_true", help="只输出清理集合")
    args = ap.parse_args(argv)

    if args.report:
        res = parse_report(Path(args.report))
    elif args.root:
        res = aggregate(Path(args.root))
    else:
        ap.error("--report 或 --root 必填其一")

    if args.extract_cleaned:
        print("\n".join(res["cleaned"] if "cleaned" in res else []))
        return 0
    data = json.dumps(res, ensure_ascii=False, indent=2)
    if args.json:
        Path(args.json).write_text(data, encoding="utf-8")
        print(f"写入 {args.json}（overview={res.get('meta', {}).get('overview_rows') or len(res['briefs'])}）")
    else:
        print(data)
    return 0


if __name__ == "__main__":
    sys.exit(main())
