#!/usr/bin/env python3
"""check_note_quality.py —— 批量体检 note.md：LLM 失败标记、空字数、缺小节。

输出 Markdown 报告到 notes/reports/note_quality_<date>.md，并在 meta.json 上
打/清 tag：`needs-note-retry`（失败）/ `scan-only`（本应扫描却未跑）暂不写。
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

import common

REQUIRED_SECTIONS = ["TL;DR", "核心贡献", "方法", "结果",
                     "与我的方向的关系", "存疑与局限", "可复用点", "引用块"]
FAIL_MARKS = ["LLM 调用失败", "调用失败", "未生成", "(待精读后再补)", "待精读后再补"]
MIN_BODY_CHARS = 200          # 摘要正文（去 frontmatter）低于该字数视为"空"
SKIP_SOURCES = ("untitled-placeholder",)   # 已知坏型


def split_frontmatter(text: str):
    if not text.startswith("---"):
        return {}, text
    end = text.find("\n---", 3)
    if end == -1:
        return {}, text
    return common._parse_fm(text[3:text.find("\n---", 3)]), text[text.find("\n---", 3) + 4:]


def evaluate(note_path: Path) -> dict:
    text = note_path.read_text(encoding="utf-8", errors="replace")
    has_fail = any(m in text for m in FAIL_MARKS)
    fm, body = common.split_frontmatter(text)
    sections_missing = [s for s in REQUIRED_SECTIONS if f"## {s}" not in text]
    body_len = len(re.sub(r"\s", "", body))
    return {
        "path": note_path,
        "has_fail_mark": has_fail,
        "missing_sections": sections_missing,
        "body_len": body_len,
    }


def main(argv=None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--domain", default=None)
    p.add_argument("--report", default=None, help="报告输出路径")
    args = p.parse_args(argv)

    groups = {"fail": [], "short": [], "missing_sec": [], "ok": 0}
    total = 0
    for dom, pdir, meta in common.iter_papers():
        if args.domain and dom != args.domain:
            continue
        total += 1
        note = pdir / "note.md"
        if not note.exists():
            continue
        r = evaluate(note)
        if r["has_fail_mark"]:
            groups["fail"].append((meta.get("id"), r["path"]))
        elif r["missing_sections"]:
            groups["missing_sec"].append((meta.get("id"), ",".join(r["missing_sections"])))
        elif r["body_len"] < MIN_BODY_CHARS:
            groups["short"].append((meta.get("id"), r["body_len"]))
        else:
            groups["ok"] += 1

    report = [
        f"# note.md 质量体检 {__import__('time').strftime('%Y-%m-%d %H:%M')}",
        "",
        f"- 扫描论文：{total}",
        f"- 合格：{groups['ok']}",
        f"- 失败标记：{len(groups['fail'])}",
        f"- 过短(<{MIN_BODY_CHARS} 正文字符)：{len(groups['short'])}",
        f"- 缺小节：{len(groups['missing_sec'])}",
        "",
        "## 失败（含 LLM 失败标记）",
    ]
    for i, (pid, path) in enumerate(groups["fail"][:60], 1):
        report.append(f"{i}. `{pid}` — {path.relative_to(common.ROOT)}")
    if len(groups["fail"]) > 60:
        report.append(f"… 其余 {len(groups['fail']) - 60} 条略")
    report += ["", "## 过短", ]
    for pid, ln in groups["short"][:30]:
        report.append(f"- `{pid}` body_len={ln}")
    report += ["", "## 缺小节"]
    for pid, sec in groups["missing_sec"][:30]:
        report.append(f"- `{pid}` 缺 {sec}")

    out = args.report or (common.NOTES_DIR / "reports" / f"note_quality_{__import__('time').strftime('%Y-%m-%d')}.md")
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    Path(out).write_text("\n".join(report), encoding="utf-8")
    print(f"合格 {groups['ok']} / 失败 {len(groups['fail'])} / 过短 {len(groups['short'])} / 缺节 {len(groups['missing_sec'])} / 总 {total}")
    print(f"报告: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
