"""labs_taxonomy 命令行入口：仅提供 `--selftest`（不联网、不写库）。"""
from __future__ import annotations

import sys

from labs_taxonomy import __version__


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] not in ("--selftest", "-s"):
        print("用法: python -m labs_taxonomy --selftest")
        return 2
    print(f"labs_taxonomy {__version__} 自检")
    from labs_taxonomy import taxonomy as tx
    t = tx.load()
    print(f"  门类={len(t.get('disciplines') or [])} 默认={t.get('default_topic')}")
    assert t.get("disciplines")
    print("OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
