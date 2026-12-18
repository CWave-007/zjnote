#!/usr/bin/env python3
"""report_html.py —— 把验收/执行报告 Markdown 渲染成**自包含** HTML。

与 `md2html.py` 的区别：给长报告用的（目录 + 表格斑马纹 + 代码折叠），
不引外部 CSS/JS，单文件可直接发给别人看。

用法：
  python3 scripts/report_html.py README.md -o out.html [--title "标题"]
"""
from __future__ import annotations

import argparse
import re
from pathlib import Path

_CSS = """
:root{--fg:#1f2328;--muted:#59636e;--bd:#d1d9e0;--bg:#fff;--soft:#f6f8fa;--acc:#0969da}
*{box-sizing:border-box}
body{margin:0;padding:2.2em 1.2em 4em;background:var(--bg);color:var(--fg);
 font:15px/1.65 -apple-system,'Segoe UI','PingFang SC','Microsoft YaHei',sans-serif}
.wrap{max-width:1080px;margin:0 auto}
h1{font-size:1.9em;border-bottom:2px solid var(--bd);padding-bottom:.35em;margin:0 0 .8em}
h2{font-size:1.35em;margin:2em 0 .6em;padding-bottom:.25em;border-bottom:1px solid var(--bd)}
h3{font-size:1.12em;margin:1.5em 0 .5em;color:#24292f}
h4{font-size:1em;margin:1.2em 0 .4em;color:var(--muted)}
table{border-collapse:collapse;width:100%;margin:.8em 0 1.2em;font-size:.94em;display:block;overflow-x:auto}
th,td{border:1px solid var(--bd);padding:6px 10px;text-align:left;vertical-align:top}
th{background:var(--soft);font-weight:600;white-space:nowrap}
tbody tr:nth-child(even){background:#fbfcfd}
code{background:var(--soft);padding:.15em .35em;border-radius:4px;
 font:.9em/1.4 ui-monospace,'SF Mono',Menlo,Consolas,monospace}
pre{background:var(--soft);padding:.9em 1em;border-radius:6px;overflow-x:auto;border:1px solid var(--bd)}
pre code{background:none;padding:0}
blockquote{margin:1em 0;padding:.2em 1em;border-left:4px solid var(--bd);color:var(--muted)}
nav.toc{background:var(--soft);border:1px solid var(--bd);border-radius:8px;padding:1em 1.4em;margin:0 0 2em}
nav.toc b{display:block;margin-bottom:.4em}
nav.toc ol{margin:0;padding-left:1.3em}
nav.toc li{margin:.18em 0}
nav.toc a{color:var(--acc);text-decoration:none}
nav.toc a:hover{text-decoration:underline}
a{color:var(--acc)}
hr{border:0;border-top:1px solid var(--bd);margin:2.4em 0}
"""


def _slug(text: str, used: dict) -> str:
    s = re.sub(r"[^\w\u4e00-\u9fff]+", "-", text).strip("-").lower() or "sec"
    n = used.get(s, 0)
    used[s] = n + 1
    return s if n == 0 else f"{s}-{n}"


def build(md_text: str, title: str = "") -> str:
    import markdown

    # 先在 Markdown 里给 h2/h3 加锚点，再交给 markdown 渲染
    used: dict[str, int] = {}
    toc: list[tuple[int, str, str]] = []

    def add_anchor(m):
        level, text = len(m.group(1)), m.group(2).strip()
        sid = _slug(text, used)
        toc.append((level, text, sid))
        return f'<h{level} id="{sid}">{text}</h{level}>'

    prepared = re.sub(r"^(#{2,3})\s+(.+)$", add_anchor, md_text, flags=re.M)
    body = markdown.markdown(
        prepared,
        extensions=["tables", "fenced_code", "sane_lists", "nl2br", "toc"],
        output_format="html5",
    )
    items = "\n".join(
        f'<li class="lv{lv}"><a href="#{sid}">{txt}</a></li>' for lv, txt, sid in toc
    )
    nav = f'<nav class="toc"><b>目录</b><ol>{items}</ol></nav>' if toc else ""
    head = f'<!doctype html>\n<html lang="zh-CN"><head><meta charset="utf-8">' \
           f'<meta name="viewport" content="width=device-width,initial-scale=1">' \
           f"<title>{title}</title><style>{_CSS}</style></head><body><div class=\"wrap\">"
    return f"{head}\n{nav}\n{body}\n</div></body></html>\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Markdown 报告 → 自包含 HTML")
    ap.add_argument("src")
    ap.add_argument("-o", "--out", default="")
    ap.add_argument("--title", default="")
    a = ap.parse_args(argv)
    src = Path(a.src)
    text = src.read_text(encoding="utf-8")
    title = a.title or (text.splitlines()[0].lstrip("# ").strip() if text else src.stem)
    html = build(text, title)
    out = Path(a.out) if a.out else src.with_suffix(".html")
    out.write_text(html, encoding="utf-8")
    print(f"{src} → {out}（{len(html) / 1024:.0f} KB）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
