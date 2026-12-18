#!/usr/bin/env python3
"""只打印某条门的 pass/failures（避免整份 JSON 被输出上限截断）。

用法：python3 scripts/gate_probe.py reader|tasks|ui|browser|audit|tails
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / ".pylibs"))

from zjnote.config import load_settings   # noqa: E402


def main() -> int:
    name = (sys.argv[1] if len(sys.argv) > 1 else "reader").strip()
    s = load_settings()
    if name == "reader":
        from zjnote.qa import reader_gate as m
    elif name == "tasks":
        from zjnote.qa import tasks as m
    elif name == "ui":
        from zjnote.qa import ui as m
    elif name == "browser":
        from zjnote.qa import browser as m
    elif name == "audit":
        from zjnote.qa import audit as m
    elif name == "tails":
        from zjnote.qa import tails as m
    else:
        print("unknown gate:", name)
        return 2
    fn = getattr(m, "check", None) or getattr(m, "run", None) or getattr(m, "scan", None)
    if fn is None:
        print("no entrypoint in", name)
        return 2
    res = fn(s)
    fails = res.get("failures") or []
    print(f"[{name}] pass={res.get('pass')} failures={len(fails)}")
    for f in fails[:25]:
        print("  -", str(f)[:300])
    out = Path(s.data_dir) / "qa" / f"gate_{name}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    print("->", out)
    return 0 if res.get("pass") else 1


if __name__ == "__main__":
    raise SystemExit(main())
