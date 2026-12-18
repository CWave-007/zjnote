"""v1.27.0 两个新机制的单测（W70 重复入库预检 / W71 经典联动检索）。

这两个函数就是门禁本体（`zjnote/qa/tasks.py`），这里直接调用，让它们在 `pytest` 里也能红：
门禁跑一次要几十秒（`tasks` 门还含 figbench 等重活），单测保证**规则一变就立刻红**。
两者都在临时库里跑：不碰真库、不联网、不烧模型。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / ".pylibs"))

from zjnote.qa import tasks as T            # noqa: E402


def test_w70_duplicate_precheck() -> None:
    """①库内有 documents 行 ②只有 meta.json ③库里没有 ④文件名识别/unknown —— 缺一即红。"""
    row, fails = T.w70_check()
    assert fails == [], fails
    assert row["gate"] == "W70"
    assert row["items"] == 5
    assert row["db"] is True and row["meta"] is True
    assert row["new"] is True                     # 不许误报
    assert row["file"] is True and row["unknown"] is True


@pytest.mark.real_library
def test_w71_classics_mechanism_offline() -> None:
    """经典检索机制：入库/推过/无关/低引用都要被剔除；联网失败必须降级为空。"""
    row, fails = T.w71_check()
    assert fails == [], fails
    assert row["gate"] == "W71"
    assert "1701.06538" in row["picked"]          # 真经典被选中
    assert row["not_lib"] is True                 # 已入库的排除
    assert row["not_seen"] is True                # 推过的永久排除
    assert row["rel"] is True                     # 相关性闸门
    assert row["floor"] is True                   # 引用门槛
    assert row["evidence"] is True                # 带可溯源证据
    assert row["degraded_ok"] is True             # 断网时用锚点清单兜底（而不是凑数/空推荐）
    # 兜底条目必须来自人工核验过的锚点清单，且确实排除了已入库/推过的
    fb = row.get("fallback") or []
    assert fb, "断网兜底没有给出任何锚点"
    assert "1701.06538" in fb
    assert "1909.08053" not in fb and "2412.19437" not in fb
