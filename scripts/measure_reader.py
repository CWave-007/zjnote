#!/usr/bin/env python3
"""阅读器量测（真渲染 + 页内探针）：同屏率 / 成对率 / 超高行 / 版心宽度。

为什么用 `--dump-dom` 而不是 CDP：无头 Chrome 的虚拟时间预算能把异步加载跑完，
探针把 JSON 写进隐藏节点 `#__probe`，dump 后直接取，稳定可复现（CDP 连接常被策略挡住）。

用法：
  python3 scripts/measure_reader.py                     # 默认量测锚点文献
  python3 scripts/measure_reader.py doc=dc-network/2610.02240:4 doc=...:7
  python3 scripts/measure_reader.py survey
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
import time
from pathlib import Path

CHROME = "/mnt/c/Program Files/Google/Chrome/Application/chrome.exe"
BASE = "http://127.0.0.1:8788"
DEFAULTS = ["doc=dc-network/2610.02240:4", "doc=dc-network/2609.30914:7",
            "doc=dc-network/2609.30914:12", "survey"]

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / ".pylibs"))
from zjnote.qa import render as _render      # noqa: E402  （统一走进程锁 + 硬超时）


def probe(hash_url: str, *, budget: int = 0) -> dict:
    """统一入口：不自己起 Chrome（避免并发把机器拖死）。"""
    return _render.probe(hash_url, budget=budget or _render.BUDGET_DEFAULT)


def main(argv):
    specs = [a for a in argv if not a.startswith("--")] or DEFAULTS
    out = []
    for spec in specs:
        if spec == "survey":
            res = probe("#survey?probe=2")
            res["target"] = "survey"
        else:
            doc, _, page = spec.partition(":")[0], ":", spec.partition(":")[2]
            doc = doc.split("=", 1)[-1]
            docq = doc.replace("/", "%2F")
            res = probe(f"#reader?doc={docq}&page={page or 1}&probe=2")
            res["target"] = f"{doc} p{page or 1}"
        out.append(res)
        print(json.dumps(res, ensure_ascii=False))
    rpt = Path("notes/reports") / f"reader_measure_{time.strftime('%Y-%m-%d')}.json"
    rpt.parent.mkdir(parents=True, exist_ok=True)
    rpt.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print("报告：", rpt)


if __name__ == "__main__":
    main(sys.argv[1:])
