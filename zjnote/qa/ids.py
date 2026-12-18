"""测试/门禁用 doc_id 解析（v1.19.0，R18-⑤ 迁移配套）。

为什么需要：v1.19.0 把文献目录从"旧文件夹"搬到"学科方向"，`doc_id` 随之改变
（`dc-network/2609.30998` → `ml.efficiency/2609.30998`）。门禁里写死的那些 id 会全部失效，
但**不应该**为了兼容而在生产路径里加别名（那会变成幽灵代码）。所以把映射放在门禁层：
`fix("dc-network/2609.30998")` 读迁移映射表返回新 id，找不到就原样返回。
"""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MAP = ROOT / "data" / "migrate" / "v1.19.0-map.tsv"


@lru_cache(maxsize=1)
def _alias() -> dict[str, str]:
    out: dict[str, str] = {}
    if MAP.exists():
        for line in MAP.read_text(encoding="utf-8").splitlines():
            if not line or line.startswith("#"):
                continue
            parts = line.split("\t")
            if len(parts) >= 2:
                out[parts[0]] = parts[1]
    return out


def fix(doc_id: str) -> str:
    """旧 doc_id → 迁移后的 doc_id（未迁移/未知则原样返回）。"""
    if not doc_id:
        return doc_id
    return _alias().get(doc_id, doc_id)
