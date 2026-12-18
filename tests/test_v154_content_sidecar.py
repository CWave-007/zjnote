"""v1.54.0 内容管线 · 图内侧车完整性与状态语义回归（LAY-05）。

背景（v1.53.11 严格验收 P1）：
  · `full_regen_figures` 只看"进程没抛异常"就记 `ok=True`（2,108/2,108），实际：
    32 页 `regions=0`（31 页无侧车 + 1 页空侧车）、2 页有 regions 但 texts=0、
    5 个 empty target 被静默、4 页 stage=partial；
  · 空页因 `stage = "translated" if n_un == 0` 被标成 translated（假成功）。

要求：
  · 状态只从侧车真实数据推：`translated / partial / no_regions / failed`；
  · `regions=0` 不再算成功（记 `no_regions`）；有 regions 但 0 译/空 target → 重试或 partial；
  · 目标页 vs 有效侧车完整性对账（缺口语义明确）；不伪造侧车。
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
ACC = Path(os.environ.get("ZJNOTE_V154_ACC_LIB", "/var/tmp/v15311-acc-lib"))
FIG_LOG = ROOT / ".work" / "v153" / "accept" / "fig-full.jsonl"


def _load_regen():
    spec = importlib.util.spec_from_file_location(
        "v154_full_regen_figures", str(ROOT / "scripts" / "full_regen_figures.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _sidecar(tmp_path, doc, page, data):
    p = tmp_path / "figures" / doc.replace("/", "__") / f"p{page}.zh.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return p


# ---------------------------------------------------------------------------
# 1. 状态语义（纯函数）
# ---------------------------------------------------------------------------

def test_sidecar_stage_never_claims_translated_for_empty():
    from zjnote.reading import figures as F
    assert F.sidecar_stage(0, 0, 0) == "no_regions"
    assert F.sidecar_stage(1, 0, 0) == "no_texts"
    assert F.sidecar_stage(1, 2, 2) == "translated"
    assert F.sidecar_stage(1, 2, 0) == "recognized"
    assert F.sidecar_stage(1, 2, 1) == "partial"
    # 关键回归：空页/0 文字不能被算成 translated
    assert F.sidecar_stage(0, 0, 0) != "translated"
    assert F.sidecar_stage(1, 0, 0) != "translated"


def test_figure_page_status_classification():
    from zjnote.reading import figures as F
    assert F.figure_page_status(None)["status"] == "missing"
    assert F.figure_page_status({})["status"] == "missing"
    st = F.figure_page_status({"regions": []})
    assert st["status"] == "no_regions" and st["ok"] is False
    st = F.figure_page_status({"regions": [{"texts": []}], "stage": "translated"})
    assert st["status"] == "no_texts" and st["ok"] is False and st["partial"] is True
    st = F.figure_page_status({"stage": "partial", "regions": [{"texts": [
        {"source": "a", "target": "甲"}, {"source": "b", "target": ""}]}]})
    assert st["status"] == "partial" and st["ok"] is False
    assert st["empty_targets"] == 1 and st["texts"] == 2 and st["targets"] == 1
    st = F.figure_page_status({"stage": "translated", "regions": [{"texts": [
        {"source": "a", "target": "甲"}]}]})
    assert st["status"] == "translated" and st["ok"] is True and st["partial"] is False
    # 区域带 error → failed（不算成功）
    st = F.figure_page_status({"stage": "translated", "regions": [
        {"texts": [{"source": "a", "target": "甲"}], "translation_error": "timeout"}]})
    assert st["status"] == "failed" and st["ok"] is False


# ---------------------------------------------------------------------------
# 2. 目标页 vs 有效侧车 对账
# ---------------------------------------------------------------------------

def test_reconcile_counts_and_unexplained(tmp_path):
    from zjnote.reading import figures as F
    s = SimpleNamespace(data_dir=tmp_path)
    targets = [("d/a", 1), ("d/a", 2), ("d/a", 3), ("d/a", 4), ("d/a", 5), ("d/a", 6)]
    # 1 完整译文
    _sidecar(tmp_path, "d/a", 1, {"doc_id": "d/a", "page": 1, "stage": "translated",
                                  "regions": [{"texts": [{"source": "x", "target": "甲"}]}]})
    # 2 有文字但空 target（partial）
    _sidecar(tmp_path, "d/a", 2, {"doc_id": "d/a", "page": 2, "stage": "partial",
                                  "regions": [{"texts": [{"source": "x", "target": "甲"},
                                                         {"source": "y", "target": ""}]}]})
    # 3 有 regions 但 0 文字（no_texts → 记 partial）
    _sidecar(tmp_path, "d/a", 3, {"doc_id": "d/a", "page": 3, "stage": "no_texts",
                                  "regions": [{"texts": []}]})
    # 4 空侧车（no_regions）
    _sidecar(tmp_path, "d/a", 4, {"doc_id": "d/a", "page": 4, "stage": "no_regions",
                                  "regions": []})
    # 5 目标页但无侧车；6 目标页无侧车且日志登记 no_regions
    res = F.reconcile_figure_sidecars(s, targets, no_regions_pages=[("d/a", 6)])
    assert res["targets"] == 6
    assert res["sidecar_present"] == 4
    assert res["translated"] == 1
    assert res["partial"] == 2                      # 页 2（空 target）+ 页 3（no_texts）
    assert res["valid"] == 3                        # 有 regions 的侧车（含 partial）
    assert res["no_regions"] == 2                   # 页 4（空侧车）+ 页 6（登记 no_regions）
    assert res["missing"] == 1                      # 页 5：既无侧车也未登记
    assert res["empty_targets"] == 1
    assert res["unexplained"] == 1
    assert any("d/a#p2" in x["page"] for x in res["empty_target_pages"])
    assert "d/a#p5" in res["missing_pages"]
    assert "d/a#p6" in res["no_regions_pages"]


# ---------------------------------------------------------------------------
# 3. full_regen_figures：状态拆分 / 兼容旧日志 / 重试
# ---------------------------------------------------------------------------

def test_regen_status_backcompat_old_log():
    regen = _load_regen()
    # 旧日志：32 个 regions=0 且 ok=True → 必须识别为 no_regions（不再是成功）
    assert regen._status_of({"ok": True, "regions": 0, "texts": 0, "zh": 0,
                             "stage": "translated"}) == "no_regions"
    # 有 regions 但 0 文字 → partial
    assert regen._status_of({"ok": True, "regions": 1, "texts": 0, "zh": 0,
                             "stage": "translated"}) == "partial"
    # 有文字但有空 target → partial
    assert regen._status_of({"ok": True, "regions": 1, "texts": 302, "zh": 300,
                             "stage": "partial"}) == "partial"
    # 正常译文
    assert regen._status_of({"ok": True, "regions": 2, "texts": 30, "zh": 30,
                             "stage": "translated"}) == "translated"
    # 新日志 status 字段优先
    assert regen._status_of({"status": "no_regions", "ok": False}) == "no_regions"
    assert regen._status_of({"status": "failed", "ok": False}) == "failed"


def test_regen_run_page_retries_partial_then_translated(monkeypatch):
    regen = _load_regen()
    from zjnote.reading import figures as F

    calls = {"n": 0}

    def fake_analyze(s, llm, doc, page, **kw):
        calls["n"] += 1
        if calls["n"] == 1:
            return {"doc_id": doc, "page": page, "stage": "partial",
                    "regions": [{"texts": [{"source": "a", "target": "甲"},
                                           {"source": "b", "target": ""}]}]}
        return {"doc_id": doc, "page": page, "stage": "translated",
                "regions": [{"texts": [{"source": "a", "target": "甲"},
                                       {"source": "b", "target": "乙"}]}]}

    monkeypatch.setattr(F, "analyze_page", fake_analyze)
    rec = regen._run_page(object(), object(), "d/x", 1, retries=1)
    assert rec["status"] == "translated" and rec["ok"] is True
    assert rec["attempts"] == 2 and calls["n"] == 2
    assert rec["regions"] == 1 and rec["texts"] == 2 and rec["zh"] == 2 and rec["empty"] == 0


def test_regen_run_page_no_regions_is_not_ok(monkeypatch):
    regen = _load_regen()
    from zjnote.reading import figures as F
    monkeypatch.setattr(F, "analyze_page", lambda *a, **k: {
        "doc_id": "d/x", "page": 2, "stage": "no_regions", "regions": []})
    rec = regen._run_page(object(), object(), "d/x", 2, retries=1)
    assert rec["status"] == "no_regions"
    assert rec["ok"] is False
    assert rec["regions"] == 0


def test_regen_run_page_partial_stays_partial_after_retry(monkeypatch):
    regen = _load_regen()
    from zjnote.reading import figures as F
    calls = {"n": 0}

    def fake_analyze(*a, **k):
        calls["n"] += 1
        return {"doc_id": "d/x", "page": 3, "stage": "no_texts",
                "regions": [{"texts": []}]}

    monkeypatch.setattr(F, "analyze_page", fake_analyze)
    rec = regen._run_page(object(), object(), "d/x", 3, retries=1)
    assert rec["status"] == "partial" and rec["ok"] is False
    assert rec["attempts"] == 2 and calls["n"] == 2


def test_regen_run_page_exception_is_failed(monkeypatch):
    regen = _load_regen()
    from zjnote.reading import figures as F

    def boom(*a, **k):
        raise RuntimeError("ocr boom")

    monkeypatch.setattr(F, "analyze_page", boom)
    rec = regen._run_page(object(), object(), "d/x", 4, retries=1)
    assert rec["status"] == "failed" and rec["ok"] is False
    assert "ocr boom" in str(rec.get("error") or "")
    assert rec["attempts"] == 2


# ---------------------------------------------------------------------------
# 4. 真实 acc-lib 对账（只读；无夹具时跳过）
# ---------------------------------------------------------------------------

@pytest.mark.real_library
def test_real_acc_lib_sidecar_reconcile(monkeypatch):
    if not (ACC / "data" / "index.sqlite").is_file():
        pytest.skip("acc-lib 夹具库不存在")
    if not FIG_LOG.is_file():
        pytest.skip("缺少 v1.53.11 fig-full.jsonl 夹具日志")
    monkeypatch.setenv("ZJNOTE_HOME", str(ACC))
    # `.env` 的 ZJNOTE_DATA_DIR 优先级高于库根：前面 real_library 测试跑过 load_settings()
    # 后它可能留在 os.environ 里（指向 dev 库），必须清掉才能真正读 acc-lib 夹具。
    monkeypatch.delenv("ZJNOTE_DATA_DIR", raising=False)
    from zjnote.config import load_settings
    from zjnote.reading import figures as F
    s = load_settings()
    recs = [json.loads(l) for l in FIG_LOG.read_text(encoding="utf-8").splitlines() if l.strip()]
    targets = sorted({(r["doc"], int(r["page"])) for r in recs})
    regen = _load_regen()
    nr_pages = [(r["doc"], int(r["page"])) for r in recs
                if regen._status_of(r) == "no_regions"]
    res = F.reconcile_figure_sidecars(s, targets, no_regions_pages=nr_pages)
    # 目标页 = 2,108；旧日志把 32 页 no_regions 记成 ok → 现在必须被显式归类
    assert res["targets"] == 2108
    assert res["no_regions"] == 32
    assert res["missing"] == 0
    assert res["unexplained"] == 0
    # 2 页 regions>0 但 texts=0 + 4 页 partial（共 6 页）不得静默算成功
    assert res["partial"] >= 6
    # 5 个 empty target 必须被对账点名
    assert res["empty_targets"] == 5
    assert res["translated"] + res["partial"] + res["no_regions"] + res["missing"] == 2108
    # 有效侧车（有图区）页数应与 A/B 口径可对齐（2076±1）
    assert 2070 <= res["valid"] <= 2080
