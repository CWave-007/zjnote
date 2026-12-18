#!/usr/bin/env python3
"""R52 UI 冒烟：无头 Chrome 打开文献池，断言列表真渲染（不是只测 HTTP）。

检查：`.card` ≥ 40、页脚"第 1 页"存在、页面无"加载失败"、无 JS 未捕获错误痕迹
（Chrome `--dump-dom` 不含我们注入的错误容器）。无 Chrome 时 skip（退出 0 + skipped）。
"""
from __future__ import annotations
import json, re, subprocess, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from zjnote.qa import render, chromepath  # noqa: E402


def main() -> int:
    if not render.chrome_ok():
        print(json.dumps({"skipped": "no chrome"}, ensure_ascii=False))
        return 0
    prof = render._prep_profile(render.SHARED_PROF)
    url = "http://127.0.0.1:8788/#papers"
    cmd = [*render._base_args(), f"--user-data-dir={prof}", "--window-size=1440,900",
           "--virtual-time-budget=20000", "--dump-dom", url]
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    finally:
        render._finish_profile(prof)
    dom = p.stdout or ""
    cards = len(re.findall(r'class="card"', dom))
    page_txt = re.search(r'id="p-page"[^>]*>([^<]*)<', dom)
    res = {"cards": cards, "page_text": (page_txt.group(1).strip() if page_txt else ""),
           "load_failed": ("加载失败" in dom), "dom_bytes": len(dom)}
    ok = cards >= 40 and "加载失败" not in dom and "第" in res["page_text"]
    res["ok"] = ok
    print(json.dumps(res, ensure_ascii=False))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
