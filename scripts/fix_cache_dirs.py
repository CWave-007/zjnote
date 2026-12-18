#!/usr/bin/env python3
"""按**当前 doc_id** 校正缓存目录名（v1.19.0，R18-⑤ 迁移收尾）。

`data/figures/<doc_id 的 / 换成 __>/`、`data/translations/<同规则>/` 用 doc_id 命名。
迁移后实测 5 个目录仍带更早的领域前缀（`dc-network__2401.02669` 其实是 `ml.attention/2401.02669`），
这类错位的后果是**图卡与译文静默丢失**（按新名字查不到），而门禁只看 DB↔papers，看不见缓存目录。

判定与动作：
  · 目录名里 `__` 前的前缀不是当前领域，或 `<前缀>__<pid>` ≠ 该 pid 的现行 doc_id；
  · 现行 doc_id 的目标目录不存在 → 改名；已存在 → 报告为"重复"，不动（人工决定）。
用法：python3 scripts/fix_cache_dirs.py [--apply]
"""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path
# P1-9b：脚本隔离守卫（读真实库允许；写真实库需 --allow-real，见 scripts/_guard.py）
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / ".pylibs"))


def main() -> int:
    apply_ = "--apply" in sys.argv
    c = _guard.sqlite_ro(ROOT / "data" / "index.sqlite", timeout=20)
    live: dict[str, str] = {}
    domains: set[str] = set()
    for doc_id, pid, dom in c.execute("SELECT doc_id, paper_id, domain FROM documents"):
        live[pid] = doc_id
        domains.add(dom)
    c.close()
    out = {"renamed": [], "dup": [], "unknown_pid": [], "ok": 0}
    for base in ("figures", "translations"):
        d = ROOT / "data" / base
        if not d.is_dir():
            continue
        for p in sorted(x for x in d.iterdir() if x.is_dir()):
            if "__" not in p.name:
                out["unknown_pid"].append(f"{base}/{p.name}")
                continue
            prefix, pid = p.name.split("__", 1)
            doc_id = live.get(pid)
            if not doc_id:
                out["unknown_pid"].append(f"{base}/{p.name}")
                continue
            want = doc_id.replace("/", "__")
            if p.name == want:
                out["ok"] += 1
                continue
            tgt = d / want
            if tgt.exists():
                out["dup"].append(f"{base}/{p.name} → {want}（目标已存在，未动）")
                continue
            out["renamed"].append(f"{base}/{p.name} → {want}"
                                  + ("" if prefix in domains else "（旧前缀）"))
            if apply_:
                p.rename(tgt)
    print(json.dumps({"applied": apply_, "ok": out["ok"], "renamed": out["renamed"],
                      "dup": out["dup"], "unknown_pid": out["unknown_pid"][:6]},
                     ensure_ascii=False, indent=1)[:1800])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
