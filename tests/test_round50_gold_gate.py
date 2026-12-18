"""R50-B4-09：gold 门真实化 —— 评估冻结基线、不重生成、跑门不改基线。

覆盖四件事：
  1. 评估器（`zjnote/qa/gold.py`）的打分口径：retrieval hit@5、grounding 确定性规则、
     translate/survey 结构断言；负例必须红；
  2. `qa gold` **默认评估**（不写文件），`--build` 才重生成且必须有理由；
  3. `qa accept` 的 gold 门 = 评估 + "baseline 字节未变 / git 工作树干净"硬断言；
  4. 缓存复用不得绕过基线断言（旧假绿 pass 不能被复用）。
"""
from __future__ import annotations

import json
import types
from pathlib import Path

import pytest

from zjnote.qa import accept as acc_mod
from zjnote.qa import cli as cli_mod
from zjnote.qa import gold as G

ROOT = Path(__file__).resolve().parents[1]
PY = __import__("sys").executable


# ---------------------------------------------------------------------------
# 造 gold 基线（数量对齐全量口径：retrieval 50 / grounding 25 / translate 30 / survey 3）
# ---------------------------------------------------------------------------

def _retrieval(n: int = 50) -> dict:
    return {"version": 1, "note": "test", "cases": [
        {"id": f"r{i:02d}", "kind": "title" if i % 2 else "summary",
         "query": f"frozen query {i:02d}", "expect_doc": f"dom/d{i:02d}", "domain": "dom"}
        for i in range(1, n + 1)]}


def _grounding(n: int = 25) -> dict:
    cases = []
    for i in range(1, n + 1):
        claim = f"claim sentence number {i:02d}"
        if i % 5 == 4:                       # 每 5 条掺 1 条错配（与 goldgen 同口径）
            kind, ev = "unsupported", f"unrelated context {i} without the sentence"
        else:
            kind, ev = "support", f"ctx before. {claim}. ctx after."
        cases.append({"id": f"g{i:02d}", "kind": kind, "claim": claim, "evidence": ev,
                      "doc_id": f"dom/g{i:02d}", "page": i})
    return {"version": 1, "cases": cases}


def _translate(n: int = 30) -> dict:
    return {"version": 1, "note": "target 留空", "cases": [
        {"id": f"t{i:02d}", "doc_id": f"dom/t{i:02d}", "page": i,
         "char_start": 100 * i, "char_end": 100 * i + 400,
         "source": (f"english source segment {i:02d} " * 4).strip(), "target": ""}
        for i in range(1, n + 1)]}


def _survey(n: int = 3) -> dict:
    return {"version": 1, "dimensions": list(G.SURVEY_DIMENSIONS), "pass_score": 4.0,
            "cases": [{"slug": f"tax__slice{i}", "title": f"切片 {i}", "papers": 100 + i}
                      for i in range(1, n + 1)]}


def _write_gold(base: Path, **over: dict) -> dict:
    base.mkdir(parents=True, exist_ok=True)
    data = {"retrieval": _retrieval(), "grounding": _grounding(),
            "translate": _translate(), "survey": _survey()}
    data.update(over)
    for name in G.GOLD_NAMES:
        (base / f"{name}.json").write_text(
            json.dumps(data[name], ensure_ascii=False, indent=1), encoding="utf-8")
    return data


def _install_offline(monkeypatch, data: dict) -> dict:
    """把外部依赖全部换成替身：检索（query→expect_doc）、真库追溯、综述话题树。"""
    qmap = {c["query"]: c["expect_doc"] for c in data["retrieval"]["cases"]}

    def fake_search(settings, query, *, limit=5, **kw):
        doc = qmap.get(query)
        return ([{"doc_id": doc}] if doc else []) + [{"doc_id": "noise/0"}]

    monkeypatch.setattr("zjnote.rag.retrieve.search", fake_search)
    monkeypatch.setattr("zjnote.rag.retrieve.warmup", lambda s: {"ok": False,
                                                                 "skipped": "test"})
    monkeypatch.setattr(G, "_doc_ids_in_db", lambda s, ids: (set(ids), ""))
    monkeypatch.setattr("zjnote.survey.runs.list_slugs",
                        lambda s: [{"slug": c["slug"]} for c in data["survey"]["cases"]])
    return qmap


def _settings(tmp_path: Path) -> types.SimpleNamespace:
    return types.SimpleNamespace(db_path=tmp_path / "nodb.sqlite",
                                 library_root=tmp_path)


# ---------------------------------------------------------------------------
# 1. 评估器口径
# ---------------------------------------------------------------------------

def test_evaluate_all_green_and_read_only(tmp_path, monkeypatch):
    gold_dir = tmp_path / "gold"
    data = _write_gold(gold_dir)
    qmap = _install_offline(monkeypatch, data)
    before = {p.name: p.read_bytes() for p in gold_dir.glob("*.json")}

    r = G.evaluate(_settings(tmp_path), gold_dir=gold_dir)

    assert r["ok"] is True, r["failures"]
    assert r["metrics"]["retrieval"]["hit_at_5"] == 1.0
    assert r["metrics"]["retrieval"]["ran"] == 50
    assert len(qmap) == 50
    assert r["failures"] == []
    assert r["baseline"] == r["baseline_after"], "评估器必须只读（基线指纹前后一致）"
    after = {p.name: p.read_bytes() for p in gold_dir.glob("*.json")}
    assert after == before, "评估器不许改写冻结基线"


def test_retrieval_miss_listed_and_threshold_red(tmp_path, monkeypatch):
    gold_dir = tmp_path / "gold"
    data = _write_gold(gold_dir)
    qmap = _install_offline(monkeypatch, data)
    # 12 例查不到 expect_doc → hit@5 = 38/50 = 0.76 < 0.80 → 红
    for i in range(1, 13):
        qmap[f"frozen query {i:02d}"] = None
    r = G.evaluate(_settings(tmp_path), gold_dir=gold_dir, sections=("retrieval",))
    assert r["ok"] is False
    ret = r["metrics"]["retrieval"]
    assert ret["hit_at_5"] == pytest.approx(0.76)
    misses = [f for f in r["failures"] if f["kind"] == "miss"]
    assert len(misses) == 12
    assert {f["id"] for f in misses} == {f"r{i:02d}" for i in range(1, 13)}
    assert all("expect" in f and "got" in f for f in misses), "失败必须逐例给 expect/got"


def test_retrieval_shrunk_baseline_red(tmp_path, monkeypatch):
    gold_dir = tmp_path / "gold"
    data = {"retrieval": _retrieval(49), "grounding": _grounding(),
            "translate": _translate(), "survey": _survey()}
    for name in ("retrieval", "grounding", "translate", "survey"):
        (gold_dir / f"{name}.json").parent.mkdir(parents=True, exist_ok=True)
        (gold_dir / f"{name}.json").write_text(
            json.dumps(data[name], ensure_ascii=False), encoding="utf-8")
    _install_offline(monkeypatch, data)
    r = G.evaluate(_settings(tmp_path), gold_dir=gold_dir, sections=("retrieval",))
    assert r["ok"] is False
    assert any(f["kind"] == "baseline_shrunk" for f in r["failures"])


def test_retrieval_expect_doc_not_traceable_is_red(tmp_path, monkeypatch):
    """负例：把 expect_doc 改成库里不存在的 id → 门红（不是"少一道题"而是基线坏了）。"""
    gold_dir = tmp_path / "gold"
    data = _write_gold(gold_dir)
    _install_offline(monkeypatch, data)

    def fake_docs(settings, ids):
        return set(ids) - {"dom/d01"}, ""

    monkeypatch.setattr(G, "_doc_ids_in_db", fake_docs)
    r = G.evaluate(_settings(tmp_path), gold_dir=gold_dir, sections=("retrieval",))
    assert r["ok"] is False
    bad = [f for f in r["failures"] if f["kind"] == "expect_doc_not_traceable"]
    assert bad and bad[0]["doc_id"] == "dom/d01"


def test_grounding_deterministic_rule_green(tmp_path, monkeypatch):
    gold_dir = tmp_path / "gold"
    data = _write_gold(gold_dir)
    _install_offline(monkeypatch, data)
    r = G.evaluate(_settings(tmp_path), gold_dir=gold_dir, sections=("grounding",))
    assert r["ok"] is True, r["failures"]
    m = r["metrics"]["grounding"]
    assert m["accuracy"] == 1.0 and m["tp"] == 20 and m["tn"] == 5 and m["fp"] == 0
    assert "不调 LLM" in m["rule"]


def test_grounding_false_negative_red(tmp_path, monkeypatch):
    gold_dir = tmp_path / "gold"
    g = _grounding()
    # 3 条 support 例的 evidence 被改坏（claim 不再出现）→ recall 17/20 = 0.85 < 0.90 → 红
    for cid in ("g01", "g02", "g03"):
        case = next(c for c in g["cases"] if c["id"] == cid)
        case["evidence"] = "corrupted evidence without the claim"
    data = _write_gold(gold_dir, grounding=g)
    _install_offline(monkeypatch, data)
    r = G.evaluate(_settings(tmp_path), gold_dir=gold_dir, sections=("grounding",))
    assert r["ok"] is False
    assert len([f for f in r["failures"] if f["kind"] == "false_negative"]) == 3


def test_grounding_false_positive_red(tmp_path, monkeypatch):
    gold_dir = tmp_path / "gold"
    g = _grounding()
    neg = next(c for c in g["cases"] if c["kind"] == "unsupported")
    neg["evidence"] = f"now contains {neg['claim']} by mistake"
    data = _write_gold(gold_dir, grounding=g)
    _install_offline(monkeypatch, data)
    r = G.evaluate(_settings(tmp_path), gold_dir=gold_dir, sections=("grounding",))
    assert r["ok"] is False
    assert any(f["kind"] == "false_positive" for f in r["failures"])


def test_translate_structure_target_must_stay_empty(tmp_path, monkeypatch):
    gold_dir = tmp_path / "gold"
    t = _translate()
    t["cases"][0]["target"] = "译好的答案（不许硬编码进基线）"
    data = _write_gold(gold_dir, translate=t)
    _install_offline(monkeypatch, data)
    r = G.evaluate(_settings(tmp_path), gold_dir=gold_dir, sections=("translate",))
    assert r["ok"] is False
    assert any(f["kind"] == "target_not_empty" for f in r["failures"])


def test_translate_missing_field_and_shrunk_red(tmp_path, monkeypatch):
    gold_dir = tmp_path / "gold"
    t = _translate()
    del t["cases"][1]["doc_id"]
    data = _write_gold(gold_dir, translate=t)
    _install_offline(monkeypatch, data)
    r = G.evaluate(_settings(tmp_path), gold_dir=gold_dir, sections=("translate",))
    assert r["ok"] is False
    kinds = {f["kind"] for f in r["failures"]}
    assert "case_malformed" in kinds


def test_translate_doc_not_traceable_red(tmp_path, monkeypatch):
    gold_dir = tmp_path / "gold"
    data = _write_gold(gold_dir)
    _install_offline(monkeypatch, data)
    monkeypatch.setattr(G, "_doc_ids_in_db", lambda s, ids: (set(), ""))
    r = G.evaluate(_settings(tmp_path), gold_dir=gold_dir, sections=("translate",))
    assert r["ok"] is False
    assert any(f["kind"] == "doc_not_traceable" for f in r["failures"])


def test_survey_structure_and_pass_score_not_downgraded(tmp_path, monkeypatch):
    gold_dir = tmp_path / "gold"
    base = _write_gold(gold_dir)
    _install_offline(monkeypatch, base)
    assert G.evaluate(_settings(tmp_path), gold_dir=gold_dir,
                      sections=("survey",))["ok"] is True
    # 下调 rubric 门槛 → 红（不降门槛）
    s = _survey()
    s["pass_score"] = 3.0
    data = dict(base, survey=s)
    _write_gold(gold_dir, survey=s)
    _install_offline(monkeypatch, data)
    r = G.evaluate(_settings(tmp_path), gold_dir=gold_dir, sections=("survey",))
    assert r["ok"] is False
    assert any(f["kind"] == "pass_score_downgraded" for f in r["failures"])


def test_survey_slug_not_traceable_red(tmp_path, monkeypatch):
    gold_dir = tmp_path / "gold"
    data = _write_gold(gold_dir)
    _install_offline(monkeypatch, data)
    monkeypatch.setattr("zjnote.survey.runs.list_slugs", lambda s: [])
    r = G.evaluate(_settings(tmp_path), gold_dir=gold_dir, sections=("survey",))
    assert r["ok"] is False
    assert len([f for f in r["failures"] if f["kind"] == "slug_not_traceable"]) == 3


def test_evaluate_detects_baseline_mutated(tmp_path, monkeypatch):
    gold_dir = tmp_path / "gold"
    data = _write_gold(gold_dir)
    _install_offline(monkeypatch, data)
    before = G.baseline_fingerprints(gold_dir)
    changed = {**before, "retrieval": {"sha256": "0" * 64, "bytes": 1}}
    calls = {"n": 0}

    def fake_fp(gd=None):
        calls["n"] += 1
        return before if calls["n"] == 1 else changed

    monkeypatch.setattr(G, "baseline_fingerprints", fake_fp)
    r = G.evaluate(_settings(tmp_path), gold_dir=gold_dir)
    assert r["ok"] is False
    assert any(f["kind"] == "baseline_mutated" for f in r["failures"])


def test_evaluate_real_frozen_baseline_is_read_only(tmp_path, monkeypatch):
    """真实冻结基线：评估全程只读（文件字节不变、指纹前后一致），且能在替身检索下判绿。"""
    real = ROOT / "zjnote" / "gold"
    data = {"retrieval": json.loads((real / "retrieval.json").read_text(encoding="utf-8")),
            "grounding": json.loads((real / "grounding.json").read_text(encoding="utf-8")),
            "translate": json.loads((real / "translate.json").read_text(encoding="utf-8")),
            "survey": json.loads((real / "survey.json").read_text(encoding="utf-8"))}
    _install_offline(monkeypatch, data)
    before = {p.name: p.read_bytes() for p in real.glob("*.json")}

    r = G.evaluate(_settings(tmp_path))

    assert r["baseline"] == r["baseline_after"]
    assert {p.name: p.read_bytes() for p in real.glob("*.json")} == before
    ret = r["metrics"]["retrieval"]
    assert ret["ran"] == ret["cases"] == 50, "50 例必须全部实跑"


# ---------------------------------------------------------------------------
# 2. `qa gold` 默认评估；`--build` 受控
# ---------------------------------------------------------------------------

def _args(**kw):
    base = {"build": False, "reason": "", "budget_s": None, "no_progress": True}
    base.update(kw)
    return types.SimpleNamespace(**base)


def test_cli_gold_default_evaluates_and_does_not_regenerate(tmp_path, monkeypatch, capsys):
    gold_dir = tmp_path / "gold"
    data = _write_gold(gold_dir)
    _install_offline(monkeypatch, data)
    monkeypatch.setattr(G, "GOLD_DIR", gold_dir)
    monkeypatch.setattr(cli_mod, "load_settings", lambda: _settings(tmp_path))

    def boom(*a, **k):
        raise AssertionError("默认 `qa gold` 绝不能重生成冻结基线（旧假绿路径）")

    monkeypatch.setattr("zjnote.qa.goldgen.build_all", boom)
    before = {p.name: p.read_bytes() for p in gold_dir.glob("*.json")}

    rc = cli_mod._gold(_args())

    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["pass"] is True and out["ok"] is True
    assert out["metrics"]["retrieval"]["hit_at_5"] == 1.0
    assert {p.name: p.read_bytes() for p in gold_dir.glob("*.json")} == before


def test_cli_gold_returns_one_when_evaluation_red(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(G, "GOLD_DIR", tmp_path / "gold")
    monkeypatch.setattr(cli_mod, "load_settings", lambda: _settings(tmp_path))
    monkeypatch.setattr(G, "evaluate", lambda *a, **k: {
        "ok": False, "metrics": {}, "failures": [{"kind": "miss", "id": "r01"}],
        "baseline": {}, "sections": {}, "elapsed_s": 0.1, "gold_dir": "x"})
    monkeypatch.setattr(G, "report_text", lambda r: "FAIL")
    rc = cli_mod._gold(_args())
    assert rc == 1
    assert json.loads(capsys.readouterr().out)["pass"] is False


def test_cli_gold_build_requires_reason(tmp_path, monkeypatch, capsys):
    gold_dir = tmp_path / "gold"
    _write_gold(gold_dir)
    monkeypatch.setattr(G, "GOLD_DIR", gold_dir)
    monkeypatch.setattr(cli_mod, "load_settings", lambda: _settings(tmp_path))
    called = {"build": 0}

    def fake_build(settings):
        called["build"] += 1
        return {}

    monkeypatch.setattr("zjnote.qa.goldgen.build_all", fake_build)
    rc = cli_mod._gold(_args(build=True, reason=""))
    assert rc == 2, "没有 --reason 必须拒绝重建冻结基线"
    assert called["build"] == 0, "拒绝时不许动基线"
    assert "拒绝重建" in capsys.readouterr().err


def test_cli_gold_build_prints_diff_and_audits(tmp_path, monkeypatch, capsys):
    gold_dir = tmp_path / "gold"
    _write_gold(gold_dir)
    monkeypatch.setattr(G, "GOLD_DIR", gold_dir)
    monkeypatch.setattr(cli_mod, "load_settings", lambda: _settings(tmp_path))
    audit = tmp_path / "gold-build.log"
    monkeypatch.setattr(cli_mod, "_gold_audit_path", lambda: audit)

    def fake_build(settings):
        p = gold_dir / "retrieval.json"
        p.write_text(json.dumps(_retrieval(50), ensure_ascii=False, indent=2),
                     encoding="utf-8")
        return {"retrieval": {"cases": 50}}

    monkeypatch.setattr("zjnote.qa.goldgen.build_all", fake_build)
    rc = cli_mod._gold(_args(build=True, reason="语料库重灌后重建基线"))
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["build"] is True and out["reason"] == "语料库重灌后重建基线"
    assert out["diff"]["retrieval"]["changed"] is True, "必须打印 before/after diff"
    assert audit.is_file()
    entry = json.loads(audit.read_text(encoding="utf-8").strip().splitlines()[-1])
    assert entry["reason"] == "语料库重灌后重建基线" and entry["changed"] == ["retrieval"]


# ---------------------------------------------------------------------------
# 3. `qa accept` 的 gold 门 = 评估 + 基线不变/工作树干净断言
# ---------------------------------------------------------------------------

class _FakeProc:
    def __init__(self, rc: int, stdout: str = "", stderr: str = ""):
        self.returncode = rc
        self.stdout = stdout
        self.stderr = stderr


def _eval_json(**over) -> str:
    body = {"pass": True, "ok": True, "failures": [], "elapsed_s": 1.2,
            "metrics": {"retrieval": {"hit_at_5": 0.96}}}
    body.update(over)
    return json.dumps(body, ensure_ascii=False)


def _patch_gate(monkeypatch, *, rc=0, stdout=None, git=("", ""), baseline=None):
    base = {"retrieval": {"sha256": "aa", "bytes": 10}}
    states = {"git": list(git), "baseline": list(baseline or [base, base])}

    def git_status(root=None):
        return states["git"].pop(0) if len(states["git"]) > 1 else states["git"][0]

    def gold_baseline(root=None):
        return states["baseline"].pop(0) if len(states["baseline"]) > 1 \
            else states["baseline"][0]

    captured = {}

    def fake_run(cmd, **kw):
        captured["cmd"] = cmd
        return _FakeProc(rc, stdout if stdout is not None else _eval_json(), "")

    monkeypatch.setattr(acc_mod, "_gold_baseline", gold_baseline)
    monkeypatch.setattr(acc_mod, "_gold_git_status", git_status)
    monkeypatch.setattr(acc_mod.subprocess, "run", fake_run)
    return captured


def test_accept_gold_gate_is_evaluate_mode_green(tmp_path, monkeypatch):
    captured = _patch_gate(monkeypatch)
    rec = acc_mod._gold_gate(env=dict(), gate_timeout=900.0, outdir=tmp_path)
    assert rec["pass"] is True, rec
    assert rec["rc"] == 0
    assert captured["cmd"] == [PY, "-m", "zjnote", "qa", "gold"], "门必须跑默认评估命令"
    assert "--build" not in captured["cmd"]
    names = {c["name"] for c in rec["checks"]}
    assert {"eval_pass", "baseline_unchanged", "baseline_clean_before",
            "baseline_clean_after"} <= names
    assert rec["gold_baseline"] == {"retrieval": "aa"}


def test_accept_gold_gate_red_when_baseline_changed(tmp_path, monkeypatch):
    base = {"retrieval": {"sha256": "aa", "bytes": 10}}
    changed = {"retrieval": {"sha256": "bb", "bytes": 11}}
    _patch_gate(monkeypatch, baseline=[base, changed])
    rec = acc_mod._gold_gate(env=dict(), gate_timeout=900.0, outdir=tmp_path)
    assert rec["pass"] is False
    assert rec["rc"] == 1
    assert "改写了冻结基线" in rec["reason"]
    check = next(c for c in rec["checks"] if c["name"] == "baseline_unchanged")
    assert check["ok"] is False and "retrieval" in check["detail"]


def test_accept_gold_gate_red_when_git_dirty_after(tmp_path, monkeypatch):
    _patch_gate(monkeypatch, git=("", " M zjnote/gold/retrieval.json"))
    rec = acc_mod._gold_gate(env=dict(), gate_timeout=900.0, outdir=tmp_path)
    assert rec["pass"] is False
    assert "不干净" in rec["reason"] or "工作树变脏" in rec["reason"]


def test_accept_gold_gate_red_when_eval_fails(tmp_path, monkeypatch):
    bad = {"pass": False, "ok": False,
           "failures": [{"kind": "miss", "id": "r07"}]}
    _patch_gate(monkeypatch, rc=1, stdout=_eval_json(**bad))
    rec = acc_mod._gold_gate(env=dict(), gate_timeout=900.0, outdir=tmp_path)
    assert rec["pass"] is False
    assert "gold 评估未过" in rec["reason"]


def test_gold_gate_registered_as_callable_evaluate_gate():
    assert dict(acc_mod.FULL)["gold"] == "_gold_gate"
    assert "gold" not in [n for n, _s in acc_mod.DEMO]


def test_cache_schema_bumped_for_gold_semantics():
    """v2 缓存里的 gold pass 是"跑门改基线"的假绿产物，绝不能被复用。"""
    assert acc_mod.CACHE_SCHEMA >= 3
    key = {"schema": acc_mod.CACHE_SCHEMA, "version": "v", "code_fp": "f"}
    old = {"pass": True, "skipped": False, "cache_schema": 2, "version": "v", "code_fp": "f"}
    assert acc_mod._cache_reuse_reason(old, key) is None


def test_gold_cache_fresh_requires_same_baseline_bytes(monkeypatch):
    cached = {"pass": True, "gold_baseline": {"retrieval": "aa"}}
    monkeypatch.setattr(acc_mod, "_gold_baseline",
                        lambda root=None: {"retrieval": {"sha256": "aa"}})
    monkeypatch.setattr(acc_mod, "_gold_git_status", lambda root=None: "")
    ok, why = acc_mod._gold_cache_fresh(cached)
    assert ok is True, why

    monkeypatch.setattr(acc_mod, "_gold_baseline",
                        lambda root=None: {"retrieval": {"sha256": "bb"}})
    ok, why = acc_mod._gold_cache_fresh(cached)
    assert ok is False and "已变" in why

    monkeypatch.setattr(acc_mod, "_gold_baseline",
                        lambda root=None: {"retrieval": {"sha256": "aa"}})
    monkeypatch.setattr(acc_mod, "_gold_git_status",
                        lambda root=None: " M zjnote/gold/retrieval.json")
    ok, why = acc_mod._gold_cache_fresh(cached)
    assert ok is False and "不干净" in why

    ok, why = acc_mod._gold_cache_fresh({"pass": True})
    assert ok is False and "没有基线指纹" in why
