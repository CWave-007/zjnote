#!/usr/bin/env python3
"""md2html.py —— Markdown → 自包含 HTML。

用 python-markdown 将单个 .md 转为带基本 CSS 的独立 HTML 文件。
供文档导出与 dashboard 使用。

用法：
  python3 md2html.py input.md [-o output.html]

规范真源：docs/2026-10-14-知识库架构规范.md §11。v1.0 冻结。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import common

_CSS = """
body { font-family: -apple-system, 'Segoe UI', 'Helvetica Neue', 'PingFang SC',
       'Microsoft YaHei', sans-serif; line-height: 1.6; max-width: 860px;
       margin: 2em auto; padding: 0 1.5em; color: #222; }
h1, h2, h3 { border-bottom: 1px solid #eee; padding-bottom: 0.3em; }
code { background: #f5f5f5; padding: 0.2em 0.4em; border-radius: 3px;
       font-family: 'SF Mono', Menlo, Consolas, monospace; font-size: 0.9em; }
pre { background: #f6f8fa; padding: 1em; overflow-x: auto; border-radius: 6px; }
pre code { background: none; padding: 0; }
blockquote { border-left: 4px solid #dfe2e5; color: #6a737d; margin: 0;
             padding-left: 1em; }
table { border-collapse: collapse; }
th, td { border: 1px solid #dfe2e5; padding: 6px 13px; }
a { color: #0366d6; text-decoration: none; }
a:hover { text-decoration: underline; }
"""


def md_to_html(md_text: str, title: str = "") -> str:
    import markdown

    body = markdown.markdown(md_text, extensions=["tables", "fenced_code", "sane_lists"])
    return f"<!DOCTYPE html>\n<html lang=\"zh\">\n<head>\n<meta charset=\"utf-8\">\n" \
           f"<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">\n" \
           f"<title>{title or '文档'}</title>\n<style>{_CSS}</style>\n</head>\n<body>\n" \
           f"{body}\n</body>\n</html>\n"


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="Markdown → 自包含 HTML")
    p.add_argument("input", help="输入 .md")
    p.add_argument("-o", "--output", help="输出 .html（默认同目录同名 .html）")
    args = p.parse_args(argv)

    src = Path(args.input)
    if not src.exists():
        print(f"文件不存在: {src}", file=sys.stderr)
        return 1
    dst = Path(args.output) if args.output else src.with_suffix(".html")
    text = src.read_text(encoding="utf-8")
    html = md_to_html(text, title=src.stem)
    dst.write_text(html, encoding="utf-8")
    print(f"已生成: {dst}")
    return 0


if __name__ == "__main__":
    sys.exit(main())