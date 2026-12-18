"""第四十五轮 P2（D-2）：绝对分差过小时弃权（不硬分方向）。"""
from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from zjnote.ingest import taxonomy as tax          # noqa: E402


def test_gap_switch_default_off(monkeypatch):
    monkeypatch.delenv("ZJNOTE_CLASSIFY_GAP", raising=False)
    assert tax._gap_abstain_on() is False
    monkeypatch.setenv("ZJNOTE_CLASSIFY_GAP", "1")
    assert tax._gap_abstain_on() is True


def test_gap_abstain_keeps_clear_winners(monkeypatch):
    """分差很大时**不受影响**：FeFET 那篇仍应落到 fer.fe-hfo2。"""
    monkeypatch.setenv("ZJNOTE_CLASSIFY_GAP", "1")
    r = tax.classify(title="An AND-type 1T-FeFET array with robust write and read operations")
    assert r["status"] in ("classified", "multi"), r
    assert r["topic"] == "fer.fe-hfo2", r


def test_gap_abstain_on_ambiguous_title(monkeypatch):
    """两端都沾一点、分差很小时 ⇒ pending_topic（不硬分）。"""
    monkeypatch.setenv("ZJNOTE_CLASSIFY_GAP", "1")
    r = tax.classify(title="mixture of experts serving energy efficiency hardware")
    if r.get("topic") is None:
        assert r["status"] in ("pending_topic", "unclassified"), r
    else:
        # 若这首名分差足够大，允许 classified/multi —— 只要求不是"硬塞到差距极小的方向"
        c = r.get("candidates") or []
        if len(c) >= 2:
            assert (c[0]["score"] - c[1]["score"]) >= 0.05 or r["status"] in ("multi",), r
