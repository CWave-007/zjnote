#!/usr/bin/env python3
"""配置守卫（第四十二轮 D20 的补丁）：在跑门禁/自动化前后**快照真库配置**，有漂移就报警。

## 为什么需要

D20 实测事故：某次自动化之后，`secrets.json` 里 `deepseek-official` 那一项**没了**
（`/health` 从 `secret 6eda` 退化成 `env f6db`），同时 `zjnote.json` 的 `providers.models`
被从 list 改写成 dict。两处都没人察觉——直到 30 分钟后 `qa tasks` 的 W84 报红。

更麻烦的是：这类"配置被自动化改掉"的事故**看起来像功能正常**（key 还能用，只是换了把），
只有对着快照比对才能发现。

## 用法

```bash
python3 scripts/config_guard.py snapshot --tag before        # 跑门禁前
python3 scripts/config_guard.py snapshot --tag after         # 跑完
python3 scripts/config_guard.py diff before after           # 有漂移 → 退出码 1
```

比对口径：**结构化指纹**，不是文件字节（`zjnote.json` 的键顺序/缩进变化不算漂移）：
- `secrets.json`：每个 profile 的 **尾 4 位**（绝不落全量 key）+ 键集合；
- `zjnote.json`：递归展平成 `a.b.c` → 值，逐键比；
- 另记 `/api/v1/health` 的 `llm_key.{profile,tail4,source}`（可选，服务在跑时）。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "qa" / "round42" / "config-guard"


def _flatten(d, p=""):
    out = {}
    if isinstance(d, dict):
        for k, v in d.items():
            out.update(_flatten(v, f"{p}.{k}" if p else str(k)))
    elif isinstance(d, list):
        out[p] = f"list[{len(d)}]:{hashlib.sha1(json.dumps(d, sort_keys=True).encode()).hexdigest()[:8]}"
    else:
        out[p] = d
    return out


def snapshot(tag: str, *, base: str = "http://127.0.0.1:8788") -> dict:
    snap: dict = {"tag": tag}
    sec = ROOT / "secrets.json"
    try:
        d = json.loads(sec.read_text(encoding="utf-8")) or {}
        snap["secrets"] = {k: {"tail4": (str(v)[-4:] if v else ""), "len": len(str(v or ""))}
                           for k, v in d.items()}
    except Exception as e:                                  # noqa: BLE001
        snap["secrets"] = {"_error": f"{type(e).__name__}: {e}"}
    cfg = ROOT / "zjnote.json"
    try:
        snap["config"] = _flatten(json.loads(cfg.read_text(encoding="utf-8")) or {})
    except Exception as e:                                  # noqa: BLE001
        snap["config"] = {"_error": f"{type(e).__name__}: {e}"}
    try:
        with urllib.request.urlopen(base.rstrip("/") + "/api/v1/health", timeout=10) as r:
            h = json.loads(r.read())
        snap["health_key"] = h.get("llm_key")
    except Exception:                                       # noqa: BLE001
        snap["health_key"] = None
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / f"{tag}.json").write_text(json.dumps(snap, ensure_ascii=False, indent=1), encoding="utf-8")
    return snap


def diff(a: str, b: str) -> int:
    sa = json.loads((OUT / f"{a}.json").read_text(encoding="utf-8"))
    sb = json.loads((OUT / f"{b}.json").read_text(encoding="utf-8"))
    lines = []
    for sect in ("secrets", "config"):
        ka, kb = sa.get(sect) or {}, sb.get(sect) or {}
        for k in sorted(set(ka) | set(kb)):
            if ka.get(k) != kb.get(k):
                lines.append(f"  [{sect}] {k}: {ka.get(k)!r} → {kb.get(k)!r}")
    if sa.get("health_key") != sb.get("health_key"):
        lines.append(f"  [health] llm_key: {sa.get('health_key')} → {sb.get('health_key')}")
    if lines:
        print(f"❌ 配置漂移 {len(lines)} 处（{a} → {b}）：")
        print("\n".join(lines[:40]))
        return 1
    print(f"✓ 配置无漂移（{a} → {b}）")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="真库配置守卫")
    ap.add_argument("cmd", choices=["snapshot", "diff"])
    ap.add_argument("args", nargs="+")
    ap.add_argument("--base", default="http://127.0.0.1:8788")
    a = ap.parse_args(argv)
    if a.cmd == "snapshot":
        s = snapshot(a.args[0], base=a.base)
        print(f"✓ 快照 {a.args[0]}：secrets {len(s.get('secrets') or {})} 项、"
              f"config {len(s.get('config') or {})} 键、health_key={s.get('health_key')}")
        return 0
    return diff(a.args[0], a.args[1] if len(a.args) > 1 else "after")


if __name__ == "__main__":
    sys.exit(main())
