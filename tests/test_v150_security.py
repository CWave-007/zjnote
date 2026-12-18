"""v1.50.0 / F11：路径逃逸与非回环默认拒绝。"""
from __future__ import annotations

from pathlib import Path

import pytest


def test_paper_dir_rejects_traversal(settings):
    from zjnote.core import files as F
    for dom, pid in (("..", "x"), ("ml", ".."), ("ml", "../x"),
                     ("/abs", "x"), ("ml", "a/b"), ("ml", "a\\b")):
        with pytest.raises(ValueError):
            F.paper_dir(settings, dom, pid)


def test_paper_dir_accepts_legal_id_and_stays_under_root(settings):
    from zjnote.core import files as F
    p = F.paper_dir(settings, "ml.training", "2601.00001")
    root = Path(settings.papers_dir).resolve()
    assert root == p or root in p.parents
    assert p.name == "2601.00001"


def test_pdf_path_ignores_meta_traversal(settings):
    from zjnote.core import files as F
    pdir = F.paper_dir(settings, "ml.training", "2601.00002")
    pdir.mkdir(parents=True, exist_ok=True)
    (pdir / "paper.pdf").write_bytes(b"%PDF-1.4")
    # 即使 meta 被篡改成 ../，也只能读到本目录的 pdf
    got = F.pdf_path(settings, "ml.training", "2601.00002",
                     meta={"pdf": "../../outside.pdf"})
    assert got is not None
    assert Path(got).resolve().parent == pdir
    assert Path(got).name == "paper.pdf"


def test_loopback_classifier():
    from zjnote.api.cli import _is_loopback
    assert _is_loopback("127.0.0.1")
    assert _is_loopback("localhost")
    assert _is_loopback("::1")
    assert not _is_loopback("0.0.0.0")
    assert not _is_loopback("192.168.1.10")
