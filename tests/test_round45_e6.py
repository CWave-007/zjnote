"""第四十五轮 E6（上半）：术语建模失败必须可重试（旧实现一次失败永久放弃）。"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from zjnote.reading import translate as T          # noqa: E402


def test_retry_until_max_fails():
    doc = "unit/test-doc-e6"
    T._TERMS_FAILS.pop(doc, None)
    T._TERMS_TRIED.discard(doc)
    assert T.terms_should_build(doc) is True
    for i in range(T.TERMS_MAX_FAILS):
        assert T.terms_should_build(doc) is True, f"第 {i+1} 次之前应当还能试"
        T.terms_build_failed(doc)
    assert T.terms_should_build(doc) is False, "连续失败达到上限后应当放弃"


def test_success_clears_failure_counter():
    doc = "unit/test-doc-e6b"
    T._TERMS_FAILS.pop(doc, None)
    T.terms_build_failed(doc)
    T.terms_build_failed(doc)
    assert T.terms_should_build(doc) is True
    T.terms_build_ok(doc)
    assert T.terms_should_build(doc) is True
    assert T._TERMS_FAILS.get(doc) is None
