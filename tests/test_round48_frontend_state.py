"""P1-3a 前端跨页/跨文档串数据修复 + W88 静态门的回归测试。

纯静态、离线：不碰真库、不联网、不烧模型。

覆盖：
  · 静态断言 `web/js/reader/rail.js` 已带 page 前缀键（`_figErr`、`st.tblZh`）与 docGen 守卫；
  · W88 纯函数 `_w88_frontend_state_contract` 的正反例（正例 = 当前 rail.js，反例 = 构造坏字符串），
    证明「门可红」——规则一变就立刻红。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / ".pylibs"))

from zjnote.qa.gates import _strip_js_comments, _w88_frontend_state_contract  # noqa: E402

RAIL = ROOT / "web" / "js" / "reader" / "rail.js"


def _rail_src() -> str:
    return RAIL.read_text(encoding="utf-8")


def test_rail_state_keys_carry_page_and_docgen_guard() -> None:
    """静态断言 rail.js 源码：键带 page、写前有 docGen 守卫（防回溯改动）。"""
    code = _strip_js_comments(_rail_src())
    # A1：`_figErr` 键带 page
    assert "_figErrKey" in code
    assert "${st.page}:${idx}" in code
    # A3：`st.tblZh` 键带 page（block_id 是页内序号，跨页重号）
    assert "${st.page}:${blockId}" in code
    assert "st.tblZh[blockId]" not in code
    # A2：`_figZh` 写入路径有 docGen 守卫
    assert "const _docAt = st.docGen" in code
    assert "if (_docAt !== st.docGen)" in code


def test_w88_positive_current_source_passes() -> None:
    assert _w88_frontend_state_contract(_rail_src()) == []


def test_w88_negative_tblzh_bare_blockid_fails() -> None:
    src = _rail_src().replace("const key = `${st.page}:${blockId}`;", "const key = blockId;")
    bad = _w88_frontend_state_contract(src)
    assert any("st.tblZh" in v for v in bad), bad


def test_w88_negative_figerr_bare_idx_fails() -> None:
    src = (_rail_src()
           .replace("_figErr.set(_figErrKey(idx)", "_figErr.set(String(idx)")
           .replace("_figErr.delete(_figErrKey(idx)", "_figErr.delete(String(idx)"))
    bad = _w88_frontend_state_contract(src)
    assert any("_figErr" in v for v in bad), bad


def test_w88_negative_missing_docgen_guard_fails() -> None:
    src = _rail_src().replace("const _docAt = st.docGen", "const _docAt = 0")
    bad = _w88_frontend_state_contract(src)
    assert any("docGen" in v for v in bad), bad
