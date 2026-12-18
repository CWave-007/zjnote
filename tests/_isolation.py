"""真库隔离指纹（P1-1）的**门面模块**：核心实现在 `zjnote/core/libfp.py`。

历史：R48-P1-1 把 `scripts/r48_isolate_probe.py`（P0-6 产出）的核心函数抽到这里，供
  · `scripts/r48_isolate_probe.py` —— `--snapshot` / `--diff` 命令行验收；
  · `tests/conftest.py::_guard_real_library` —— 测试会话前后比对，变化即 fail。

R48-P1-11c 把**实现**搬进产品包（`zjnote/core/libfp.py`，纯标准库、不 import 重模块），原因：
`zjnote qa accept` 的 pytest 门要在**不依赖 tests/ 存在**的前提下内嵌 G-ISOLATE（真库指纹
前后比对）。本文件保留原 import 路径（`from tests._isolation import snapshot` 仍然可用），
纯 re-export、零逻辑，因此 `scripts/r48_isolate_probe.py` 的 CLI 输出逐字不变。

快速指纹口径与白名单说明见 `zjnote/core/libfp.py` 模块 docstring（单一真源，不在此重复）。
"""
from __future__ import annotations

from zjnote.core.libfp import (  # noqa: F401  （re-export 门面，保持旧 import 路径可用）
    CONFIG_FILES,
    DATA_DIRS,
    DEFAULT_WHITELIST,
    IGNORE_TOP_KEYS,
    META_SHA_SAMPLE,
    RECENT_FILES,
    SAMPLES_PER_DOMAIN,
    SQLITE_ROWID_ONLY,
    SQLITE_TABLES,
    config_fingerprint,
    diff,
    diff_dicts,
    snapshot,
)

__all__ = [
    "CONFIG_FILES",
    "DATA_DIRS",
    "DEFAULT_WHITELIST",
    "IGNORE_TOP_KEYS",
    "META_SHA_SAMPLE",
    "RECENT_FILES",
    "SAMPLES_PER_DOMAIN",
    "SQLITE_ROWID_ONLY",
    "SQLITE_TABLES",
    "config_fingerprint",
    "diff",
    "diff_dicts",
    "snapshot",
]
