"""labs_core 命令行入口：仅提供 `--selftest`（不联网、不写库）。"""
from __future__ import annotations

import sys

from labs_core import __version__


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] not in ("--selftest", "-s"):
        print("用法: python -m labs_core --selftest")
        return 2
    print(f"labs_core {__version__} 自检")
    import tempfile, pathlib
    from labs_core.config import load_settings
    from labs_core import store
    with tempfile.TemporaryDirectory() as td:
        load_settings(root=pathlib.Path(td))
        c = store.connect(load_settings(root=pathlib.Path(td)))
        store.migrate(load_settings(root=pathlib.Path(td)), c)
        n = c.execute("select count(*) from sqlite_master where type='table'").fetchone()[0]
        print(f"  表数量={n}")
        assert n >= 5, n
    print("OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
