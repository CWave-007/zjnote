#!/usr/bin/env python3
"""qa_webgui.py —— webapp.html 接线结构化检查（防回归门禁）。

检查清单（任一失败退出码 1）：
  1. 每个 .tab 的 data-tab 值都有对应 <main id="tab-X">（一一对应、无遗漏）
  2. 初始隐藏态：除激活 tab 外，其余 <main id="tab-*"> 均带 hidden 属性
  3. 全文 id 唯一（无重复 id 属性，否则 JS/CSS 选择器行为不可预期）
  4. JS 中以 "#id" / getElementById("id") 引用的 id 均存在于 HTML
  5. inline onclick="func(...)" 引用的函数在 <script> 中都有定义
  6. CSS 必须含 [hidden]{display:none} 守卫（A1 修复回归门——author rule
     main{display:flex} 会覆盖 UA 的 [hidden]，缺守卫则标签页切换整体失效）

用法：python3 qa_webgui.py [webapp.html 路径]
"""
from __future__ import annotations

import re
import sys
from html.parser import HTMLParser
from pathlib import Path

DEFAULT = Path(__file__).resolve().parent / "webapp.html"


class _Collector(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids: list[str] = []
        self.tabs: list[str] = []
        self.tab_mains: dict[str, bool] = {}   # id -> hidden?
        self.onclicks: list[str] = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if "id" in a:
            self.ids.append(a["id"])
        cls = a.get("class", "")
        if "tab" in cls.split() and a.get("data-tab"):
            self.tabs.append(a["data-tab"])
        if tag == "main" and a.get("id", "").startswith("tab-"):
            self.tab_mains[a["id"]] = "hidden" in a
        if "onclick" in a:
            self.onclicks.append(a["onclick"])


def check(path: Path) -> list[str]:
    html = path.read_text(encoding="utf-8")
    p = _Collector()
    p.feed(html)
    issues: list[str] = []

    # 1. tabs ↔ mains 一一对应
    tab_set = set(p.tabs)
    main_set = {i[len("tab-"):] for i in p.tab_mains}
    if tab_set != main_set:
        issues.append(f"tab↔main 不对应: tabs={sorted(tab_set)} mains={sorted(main_set)}")

    # 2. 初始隐藏态：main 中带 hidden 的应 == tab_set - {"papers"}
    hidden_now = {i[len("tab-"):] for i, h in p.tab_mains.items() if h}
    expect_hidden = tab_set - {"papers"}
    if hidden_now != expect_hidden:
        issues.append(f"初始 hidden 态异常: hidden={sorted(hidden_now)} 期望={sorted(expect_hidden)}")

    # 3. id 唯一
    seen, dup = set(), set()
    for i in p.ids:
        (dup if i in seen else seen).add(i)
    if dup:
        issues.append(f"重复 id: {sorted(dup)}")

    # 4. JS 引用的 id 存在性
    script = "\n".join(re.findall(r"<script>(.*?)</script>", html, re.S))
    js_ids = set(re.findall(r'\$\("#([A-Za-z0-9_-]+)"\)', script))
    js_ids |= set(re.findall(r'getElementById\("([A-Za-z0-9_-]+)"\)', script))
    id_set = set(p.ids)
    # 动态 id（运行时创建）白名单
    runtime_ok = {"cg-loc", "dr-close",
                  "s-results", "a-results",
                  "citcard-tldr",
                  "refs-toggle", "sv-refs"}
    missing = {i for i in js_ids - id_set - runtime_ok}
    if missing:
        issues.append(f"JS 引用但 HTML 缺失的 id: {sorted(missing)}")

    # 5. onclick 函数已定义
    defined = set(re.findall(r"(?:async )?function (\w+)\(", script))
    defined |= set(re.findall(r"(?:const|let)\s+(\w+)\s*=", script))  # 兜底状态名
    called = set()
    for oc in p.onclicks:
        m = re.match(r"\s*(\w+)\s*\(", oc)
        if m:
            called.add(m.group(1))
    # 全局内建事件名白名单
    builtin = {"event"}
    undef = {f for f in called if f not in defined and f not in builtin}
    if undef:
        issues.append(f"onclick 引用未定义函数: {sorted(undef)}")

    # 6. hidden CSS 守卫（A1 回归门）
    if "[hidden]" not in html or "display:none" not in html.split("[hidden]")[-1][:80]:
        issues.append("缺少 [hidden]{display:none} CSS 守卫——标签页切换将整体失效")

    return issues


def main(argv=None) -> int:
    path = Path(argv[1]) if argv and len(argv) > 1 else DEFAULT
    issues = check(path)
    if issues:
        print(f"[qa_webgui] {path.name}: {len(issues)} 个问题")
        for i in issues:
            print("  ✗ " + i)
        return 1
    print(f"[qa_webgui] {path.name}: 全部接线检查通过 ✅")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
