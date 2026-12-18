#!/usr/bin/env python3
"""README/docs 相对链接与图片存在性检查（发布预备；只读）。

检查 README.md、docs/README.md、docs/user/*.md、docs/releases/*.md 中的相对链接/图片：
- 跳过 http(s)、mailto、锚点、代码块/行内代码；
- 目标文件/目录必须存在（去掉 #anchor / ?query）；
- 输出缺失清单；有缺失返回 1。
"""
from __future__ import annotations
import re, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FILES = [ROOT/'README.md', ROOT/'docs/README.md'] + sorted((ROOT/'docs/user').glob('*.md')) + sorted((ROOT/'docs/releases').glob('*.md'))
LINK = re.compile(r'!?\[[^\]]*\]\(([^)]+)\)')
SKIP = re.compile(r'^(https?://|mailto:|#)')

def strip_code(text: str) -> str:
    text = re.sub(r'```.*?```', '', text, flags=re.S)
    text = re.sub(r'`[^`]*`', '', text)
    return text

def main() -> int:
    bad = []
    checked = 0
    for f in FILES:
        if not f.is_file():
            bad.append((str(f.relative_to(ROOT)), '<file missing>')); continue
        text = strip_code(f.read_text(encoding='utf-8'))
        for m in LINK.finditer(text):
            raw = m.group(1).strip().strip('<>')
            if not raw or SKIP.match(raw): continue
            target = raw.split('#', 1)[0].split('?', 1)[0]
            if not target: continue
            p = (f.parent / target).resolve()
            checked += 1
            if not p.exists():
                bad.append((str(f.relative_to(ROOT)), raw))
    print(f'checked_links={checked} files={len(FILES)} bad={len(bad)}')
    for f, raw in bad:
        print(f'MISSING {f} -> {raw}')
    return 1 if bad else 0

if __name__ == '__main__':
    raise SystemExit(main())
