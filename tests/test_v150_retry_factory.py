"""v1.50.0 / V50-103/104/105：跨进程 retry/resume 的白名单 factory 与失败语义。

覆盖（全部 tmp 库，不联网、不写用户真库）：
  1. 清空 `_RECIPES` 模拟进程重启后，recommend / survey_compile / import / enhance
     四类 factory 分别用**合法 retry_spec** 重建并跑出可观测终态；
  2. 非法参数（路径逃逸/越界/模式不可信）与缺暂存文件被明确拒绝；
  3. legacy 无配方任务的 retry/resume 返回 `ok:false` + `code=no_recipe` + 可操作文案，
     且 HTTP 层是 **409**（不再让用户点必败的"重试"）；
  4. 双击 retry 同一 operation 只产生一个活动 attempt；
  5. paused → resume（factory 重建）→ 终态可观测；重复 resume 明确 409 语义；
     恢复后 watchdog 仍然安装（超时能落到 timeout）。
"""
from __future__ import annotations

import base64
import hashlib
import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture(autouse=True)
def _reset_jobs():
    from zjnote.api import jobs
    with jobs._LOCK:
        jobs._JOBS.clear()
        jobs._RETIRED.clear()
        jobs._RETIRED_AT.clear()
    jobs._RECIPES.clear()
    jobs._TLS.jid = ""
    jobs._LAST_BOUND.update({"jid": "", "at": 0.0})
    jobs._FUTURE_ERRORS.clear()
    yield
    with jobs._LOCK:
        jobs._JOBS.clear()
        jobs._RETIRED.clear()
        jobs._RETIRED_AT.clear()
    jobs._RECIPES.clear()
    jobs._TLS.jid = ""
    jobs._FUTURE_ERRORS.clear()


@pytest.fixture()
def app_env(settings):
    """tmp 库 + 已注册 4 类 factory 的 app（readonly：不跑启动期写库/预热）。"""
    from zjnote.api import jobs
    from zjnote.api.app import create_app
    jobs.bind(settings)
    app = create_app(settings, readonly=True)
    return settings, app


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def _wait(jobs, jid, statuses=("done", "error", "timeout", "cancelled"), timeout=20.0) -> dict:
    t0 = time.time()
    last: dict = {}
    while time.time() - t0 < timeout:
        last = jobs.get(jid) or {}
        if last.get("status") in statuses:
            return last
        time.sleep(0.02)
    return last


def _failed_job(jobs, spec: dict, *, checkpoint: dict | None = None,
                name: str = "v150-probe", job_key: str = "") -> str:
    """提交一个必定失败的任务（带 retry_spec/检查点），清掉内存配方模拟重启。"""
    def work():
        if checkpoint:
            jobs.save_checkpoint(dict(checkpoint))
        raise RuntimeError("synthetic failure for retry factory test")

    jid = jobs.submit(name, work, retry_spec=spec, job_key=job_key)
    j = _wait(jobs, jid, {"error"})
    assert j.get("status") == "error", j
    jobs._RECIPES.pop(jid, None)          # ← 模拟进程重启：内存配方丢失
    return jid


def _block_workers(jobs, n: int = 2):
    """占满线程池的全部 worker，让后续任务确定性地停在 queued（不靠 sleep 猜）。"""
    release = threading.Event()

    def _block():
        release.wait(8.0)
        return {"ok": True}

    jids = [jobs.submit(f"v150-block-{i}", _block) for i in range(n)]
    return release, jids


# ---------------------------------------------------------------------------
# 1. 四类白名单 factory：清空 _RECIPES 后仍能重建并跑出可观测终态
# ---------------------------------------------------------------------------

def test_recommend_factory_rebuilds_after_restart(app_env, monkeypatch):
    from zjnote.api import jobs
    from zjnote.recommend import rank

    seen = {}

    def _run_daily(settings, **kw):
        seen.update(kw)
        return {"ok": True, "stub": "recommend", "limit": kw.get("limit")}

    monkeypatch.setattr(rank, "run_daily", _run_daily)
    jid = _failed_job(jobs, {"kind": "recommend", "limit": 3, "use_web": False})
    r = jobs.retry(jid)
    assert r.get("ok") is True, r
    j = _wait(jobs, r["job_id"])
    assert j.get("status") == "done", j
    res = j.get("result") or {}
    assert res.get("stub") == "recommend", res
    assert res.get("limit") == 3, res
    assert seen.get("force") is True and "deadline_s" in seen, seen


def test_survey_compile_factory_rebuilds_and_keeps_single_judgement(app_env, monkeypatch):
    """合法 retry_spec → factory 重建 → 复用 `_run_survey_compile` 同一套判据跑完。"""
    from zjnote.api import jobs
    from zjnote.survey import compare as compare_mod
    from zjnote.survey import compile as compile_mod
    from zjnote.survey import runs as runs_mod
    from zjnote.survey import slices as slices_mod

    target = {"slug": "tax__ml", "title": "机器学习",
              "papers": [{"ckey": "k1", "doc_id": "ml.training/p1", "title": "T", "year": 2025}]}
    monkeypatch.setattr(slices_mod, "load_papers", lambda _s: [])
    monkeypatch.setattr(slices_mod, "build_slices", lambda _s, _p, _c: [target])
    monkeypatch.setattr(slices_mod, "register", lambda *_a, **_k: None)
    monkeypatch.setattr(slices_mod, "fingerprint", lambda _p: "fp-v150")
    monkeypatch.setattr(slices_mod, "spec_hash", lambda _c: "sh-v150")
    monkeypatch.setattr(compile_mod, "compile_slice", lambda *_a, **_k: SimpleNamespace(
        markdown="# 正文", allowed={"k1"}, sections=[], problems=[],
        info={"llm_sections_ok": 1}))
    monkeypatch.setattr(compare_mod, "metrics", lambda *_a, **_k: {"score": 1})
    saved = {}
    monkeypatch.setattr(runs_mod, "save", lambda *_a, **kw: saved.update(kw) or {
        "run_id": "v001", "slug": "tax__ml"})

    jid = _failed_job(jobs, {"kind": "survey_compile", "slug": "tax__ml", "mode": "full",
                             "use_llm": False, "candidates": 1, "outline": None})
    r = jobs.retry(jid)
    assert r.get("ok") is True, r
    j = _wait(jobs, r["job_id"])
    assert j.get("status") == "done", j
    res = j.get("result") or {}
    assert (res.get("run") or {}).get("run_id") == "v001", res
    assert saved.get("slug") == "tax__ml", saved
    # 复用同一套任务体：指纹/论文键与路由路径完全一致
    assert saved.get("input_fingerprint") == "fp-v150", saved
    assert saved.get("paper_keys") == ["k1"], saved


@pytest.mark.parametrize("spec, keyword", [
    ({"kind": "survey_compile", "slug": "../../etc/passwd"}, "slug"),
    ({"kind": "survey_compile", "slug": "tax__ml", "mode": "bogus"}, "模式"),
    ({"kind": "survey_compile", "slug": "tax__ml", "candidates": 99}, "候选数量"),
    ({"kind": "survey_compile", "slug": "tax__ml", "candidates": "many"}, "候选数量"),
    ({"kind": "survey_compile", "slug": "tax__ml",
      "outline": {"slug": "other-slice", "groups": []}}, "大纲"),
    ({"kind": "survey_compile", "slug": "tax__ml", "outline": "not-a-dict"}, "大纲"),
    ({"kind": "survey_compile", "slug": "tax__ml", "profiles": [1, 2]}, "profile"),
])
def test_survey_factory_rejects_untrusted_specs(app_env, spec, keyword):
    from zjnote.api import jobs
    jid = _failed_job(jobs, spec)
    r = jobs.retry(jid)
    assert r.get("ok") is False, r
    assert r.get("code") == "factory_error", r
    assert "拒绝重建" in (r.get("error") or ""), r
    assert keyword in (r.get("error") or ""), r


def test_import_factory_relocates_staged_file(app_env, monkeypatch):
    """retry_spec 只存文件名 → factory 在 incoming 里重新定位并复用两阶段导入任务体。"""
    from zjnote.api import jobs
    from zjnote.ingest import import_ as imp
    from zjnote.survey import slices as slices_mod

    settings, _app = app_env
    inc = Path(settings.data_dir) / "import" / "incoming"
    inc.mkdir(parents=True, exist_ok=True)
    (inc / "v150-retry.pdf").write_bytes(b"%PDF-1.4\n% retry probe\n")
    monkeypatch.setattr(slices_mod, "refresh", lambda *_a, **_k: {"ok": True, "stub": True})
    monkeypatch.setattr(imp, "web_two_phase_default", lambda _s: False)
    calls: list[str] = []

    def _fake_import(_settings, pdf, **_kw):
        calls.append(Path(pdf).name)
        return {"ok": True, "doc_id": "ml.training/p1", "phase": "full",
                "note": "", "translated_pages": 0}

    monkeypatch.setattr(imp, "import_pdf", _fake_import)
    spec = {"kind": "import", "staged": ["v150-retry.pdf"], "arxiv": [], "metas": {},
            "opts": {"domain": "ml.training", "note": "none", "translate": False,
                     "target": "zh", "two_phase": False},
            "import_key": "ik-v150"}
    jid = _failed_job(jobs, spec)
    r = jobs.retry(jid)
    assert r.get("ok") is True, r
    j = _wait(jobs, r["job_id"])
    assert j.get("status") == "done", j
    res = j.get("result") or {}
    assert res.get("ok") == 1, res
    assert res.get("total") == 1, res
    assert calls == ["v150-retry.pdf"], calls


def test_import_retry_inherits_checkpoint_without_reimport(app_env, monkeypatch):
    """checkpoint 继承：已成功入库的项（内容 sha）不重复导入。"""
    from zjnote.api import jobs
    from zjnote.ingest import import_ as imp
    from zjnote.survey import slices as slices_mod

    settings, _app = app_env
    inc = Path(settings.data_dir) / "import" / "incoming"
    inc.mkdir(parents=True, exist_ok=True)
    staged = inc / "v150-done.pdf"
    staged.write_bytes(b"%PDF-1.4\n% already imported\n")
    digest = hashlib.sha256(staged.read_bytes()).hexdigest()
    calls: list[str] = []

    def _fake_import(_settings, pdf, **_kw):
        calls.append(Path(pdf).name)
        return {"ok": True, "doc_id": "ml.training/p2", "phase": "full"}

    monkeypatch.setattr(imp, "import_pdf", _fake_import)
    monkeypatch.setattr(slices_mod, "refresh", lambda *_a, **_k: {"ok": True})
    spec = {"kind": "import", "staged": ["v150-done.pdf"], "arxiv": [], "metas": {},
            "opts": {"two_phase": False}, "import_key": "ik-v150-done"}
    cp = {"v": 2, "total": 1, "items": {f"sha256:{digest}": True},
          "watermark": 0, "seq": 1}
    jid = _failed_job(jobs, spec, checkpoint=cp)
    r = jobs.retry(jid)
    assert r.get("ok") is True, r
    j = _wait(jobs, r["job_id"])
    assert j.get("status") == "done", j
    assert calls == [], f"检查点里已完成的项被重复导入：{calls}"
    assert (j.get("checkpoint") or {}).get("items"), j.get("checkpoint")


@pytest.mark.parametrize("spec, keyword", [
    ({"kind": "import", "staged": ["v150-definitely-missing.pdf"], "arxiv": [],
      "metas": {}, "opts": {}, "import_key": "ik-missing"}, "暂存文件已不存在"),
    ({"kind": "import", "staged": ["../escape.pdf"], "arxiv": [], "metas": {},
      "opts": {}, "import_key": "ik-escape"}, "路径逃逸"),
    ({"kind": "import", "staged": ["/etc/passwd"], "arxiv": [], "metas": {},
      "opts": {}, "import_key": "ik-abs"}, "路径逃逸"),
    ({"kind": "import", "staged": [], "arxiv": [], "metas": {},
      "opts": {}, "import_key": "ik-empty"}, "没有可用"),
    ({"kind": "import", "staged": ["x.pdf"], "arxiv": [{"evil": 1}], "metas": {},
      "opts": {}, "import_key": "ik-ax"}, "arXiv"),
])
def test_import_factory_rejects_missing_or_escaping_inputs(app_env, spec, keyword):
    from zjnote.api import jobs
    jid = _failed_job(jobs, spec)
    r = jobs.retry(jid)
    assert r.get("ok") is False, r
    assert r.get("code") == "factory_error", r
    assert keyword in (r.get("error") or ""), r


def test_import_retry_spec_has_no_base64_or_absolute_path(app_env, monkeypatch):
    """写进库的 retry_spec 只允许白名单字段：不得含 base64 内容或绝对路径。"""
    from fastapi.testclient import TestClient
    from zjnote.api import jobs
    from zjnote.ingest import import_ as imp
    from zjnote.survey import slices as slices_mod

    _settings, app = app_env
    monkeypatch.setattr(imp, "import_pdf", lambda *_a, **_k: {
        "ok": True, "doc_id": "ml.training/p3", "phase": "full"})
    monkeypatch.setattr(slices_mod, "refresh", lambda *_a, **_k: {"ok": True})
    pdf = b"%PDF-1.4\n% base64 probe\n"
    b64 = base64.b64encode(pdf).decode()
    client = TestClient(app)
    r = client.post("/api/v1/import", json={
        "files": [{"name": "v150-b64.pdf", "b64": b64}], "force": True})
    assert r.status_code == 200, r.text[:300]
    jid = r.json()["job_id"]
    j = _wait(jobs, jid)
    spec = (j.get("retry_spec") or {})
    assert spec.get("kind") == "import", spec
    assert spec.get("staged") == ["v150-b64.pdf"], spec
    raw = json.dumps(spec, ensure_ascii=False)
    assert b64 not in raw, "retry_spec 里出现了 base64 内容"
    assert str(_settings.data_dir) not in raw, "retry_spec 里出现了绝对路径"


def test_enhance_factory_rebuilds_items(app_env, monkeypatch):
    from zjnote.api import jobs
    from zjnote.ingest import import_ as imp
    from zjnote.survey import slices as slices_mod

    calls: list[tuple] = []

    def _fake_enhance(_settings, doc_id, **kw):
        calls.append((doc_id, kw.get("note"), bool(kw.get("translate")),
                      kw.get("target")))
        return {"ok": True, "doc_id": doc_id, "note_status": "written",
                "translated_pages": 1}

    monkeypatch.setattr(imp, "enhance_document", _fake_enhance)
    monkeypatch.setattr(slices_mod, "refresh", lambda *_a, **_k: {"ok": True, "stub": True})
    spec = {"kind": "enhance",
            "items": [{"doc_id": "ml.training/p1", "note": "tldr",
                       "translate": True, "target": "zh"}],
            "import_key": "ik-enh"}
    jid = _failed_job(jobs, spec, job_key="enhance:ik-enh")
    r = jobs.retry(jid)
    assert r.get("ok") is True, r
    j = _wait(jobs, r["job_id"])
    assert j.get("status") == "done", j
    res = j.get("result") or {}
    assert res.get("ok") == 1 and res.get("total") == 1, res
    assert calls == [("ml.training/p1", "tldr", True, "zh")], calls


@pytest.mark.parametrize("spec, keyword", [
    ({"kind": "enhance", "items": [{"doc_id": "../../etc/passwd"}]}, "doc_id"),
    ({"kind": "enhance", "items": [{"doc_id": "ml.training/p1", "note": "bogus"}]}, ""),
    ({"kind": "enhance", "items": []}, "items"),
    ({"kind": "enhance", "items": "nope"}, "items"),
    ({"kind": "enhance"}, "items"),
])
def test_enhance_factory_rejects_untrusted_specs(app_env, spec, keyword):
    from zjnote.api import jobs
    if keyword == "":
        # 非法 note 会被**白名单归一**成 none（不拒绝），而不是把任意值带进任务体
        jid = _failed_job(jobs, spec)
        recipe, err, code = jobs._factory_recipe_ex(spec)
        assert recipe is not None and code == "", (recipe, err, code)
        assert recipe["retry_spec"]["items"][0]["note"] == "none", recipe["retry_spec"]
        return
    jid = _failed_job(jobs, spec)
    r = jobs.retry(jid)
    assert r.get("ok") is False, r
    assert r.get("code") == "factory_error", r
    assert keyword in (r.get("error") or ""), r


# ---------------------------------------------------------------------------
# 2. legacy 无配方：明确失败语义（jobs 层 + HTTP 409）
# ---------------------------------------------------------------------------

def test_legacy_without_recipe_retry_and_resume_are_actionable(app_env):
    from zjnote.api import jobs
    settings, _app = app_env

    def work():
        raise RuntimeError("legacy boom")

    jid = jobs.submit("v150-legacy", work)
    j = _wait(jobs, jid, {"error"})
    assert j.get("status") == "error", j
    jobs._RECIPES.pop(jid, None)

    r = jobs.retry(jid)
    assert r.get("ok") is False, r
    assert r.get("code") == "no_recipe", r
    assert "该任务无持久化配方" in (r.get("error") or ""), r
    assert "从原页面重新发起" in (r.get("error") or ""), r

    # paused 但无配方 → resume 同样明确拒绝（不假装能恢复）
    release, blockers = _block_workers(jobs)
    try:
        jid2 = jobs.submit("v150-legacy-paused", lambda: {"ok": True})
        _p = jobs.request_pause(jid2)
        assert _p.get("ok") is True, _p
        assert (jobs.get(jid2) or {}).get("status") == "paused"
        jobs._RECIPES.pop(jid2, None)
        rr = jobs.resume(jid2)
        assert rr.get("ok") is False, rr
        assert rr.get("code") == "no_recipe", rr
        assert "该任务无持久化配方" in (rr.get("error") or ""), rr
    finally:
        release.set()
        for b in blockers:
            _wait(jobs, b)


def test_legacy_retry_http_is_409(app_env):
    from fastapi.testclient import TestClient
    from zjnote.api import jobs
    _settings, app = app_env
    client = TestClient(app)

    def work():
        raise RuntimeError("legacy http boom")

    jid = jobs.submit("v150-legacy-http", work)
    _wait(jobs, jid, {"error"})
    jobs._RECIPES.pop(jid, None)
    r = client.post(f"/api/v1/jobs/{jid}/retry")
    assert r.status_code == 409, (r.status_code, r.text[:300])
    body = r.json()
    assert body.get("code") == "no_recipe", body
    assert "从原页面重新发起" in (body.get("error") or ""), body
    # 不存在的任务仍是 404（旧契约不变）
    r404 = client.post("/api/v1/jobs/does-not-exist/retry")
    assert r404.status_code == 404, (r404.status_code, r404.text[:200])


# ---------------------------------------------------------------------------
# 3. 双击 retry / 并发 resume：同一 operation 最多一个活动 attempt
# ---------------------------------------------------------------------------

def test_double_click_retry_creates_one_active_attempt(app_env, monkeypatch):
    from zjnote.api import jobs
    from zjnote.recommend import rank

    gate = threading.Event()

    def _slow(_settings, **_kw):
        gate.wait(10.0)
        return {"ok": True, "stub": "gated"}

    monkeypatch.setattr(rank, "run_daily", _slow)
    jid = _failed_job(jobs, {"kind": "recommend", "limit": 2}, job_key="op-v150-double")
    results: list[dict] = []

    def _one():
        results.append(jobs.retry(jid))

    try:
        th1 = threading.Thread(target=_one)
        th2 = threading.Thread(target=_one)
        th1.start()
        time.sleep(0.05)             # 让第一个先进入 _RETRY_LOCK（仍并发发起）
        th2.start()
        th1.join(15)
        th2.join(15)
    finally:
        gate.set()
    assert len(results) == 2, results
    ok = [r for r in results if r.get("ok")]
    bad = [r for r in results if not r.get("ok")]
    assert len(ok) == 1, results
    assert bad and bad[0].get("code") in ("active_attempt", "busy"), bad
    assert "同一操作已有活动尝试" in (bad[0].get("error") or "") or \
           "任务还在运行" in (bad[0].get("error") or ""), bad
    with jobs._LOCK:
        active = [j for j in jobs._JOBS.values()
                  if j.get("operation_key") == "op-v150-double"
                  and j.get("status") in ("queued", "running", "pausing")]
    assert len(active) == 1, active
    _wait(jobs, ok[0]["job_id"])


# ---------------------------------------------------------------------------
# 4. paused → resume（factory 重建）→ 终态；重复 resume 明确状态
# ---------------------------------------------------------------------------

def test_resume_from_paused_rebuilds_recipe_and_writes_terminal_state(app_env, monkeypatch):
    from zjnote.api import jobs
    from zjnote.recommend import rank

    monkeypatch.setattr(rank, "run_daily", lambda _s, **_k: {"ok": True, "stub": "resumed"})
    release, blockers = _block_workers(jobs)
    try:
        jid = jobs.submit("v150-resume", lambda: {"ok": True, "stub": "original"},
                          retry_spec={"kind": "recommend", "limit": 2})
        # 两个 worker 被占住 → 目标任务确定停在 queued，此时暂停是确定性的
        assert (jobs.get(jid) or {}).get("status") == "queued", jobs.get(jid)
        assert jobs.request_pause(jid).get("ok") is True
        assert (jobs.get(jid) or {}).get("status") == "paused"
        jobs._RECIPES.pop(jid, None)          # 模拟服务重启：内存配方丢失

        r = jobs.resume(jid)
        assert r.get("ok") is True, r
        assert r.get("rebuilt") is True, r
        # 重复 resume：只接受 paused → 明确状态冲突（不能又起一个执行闭包）
        r2 = jobs.resume(jid)
        assert r2.get("ok") is False, r2
        assert r2.get("code") == "not_paused", r2
        assert "只有已暂停任务可继续" in (r2.get("error") or ""), r2
    finally:
        release.set()
        for b in blockers:
            _wait(jobs, b)
    j = _wait(jobs, jid)
    assert j.get("status") == "done", j
    res = j.get("result") or {}
    # 证明跑的是**factory 重建**出来的任务体，而不是旧的排队闭包（代次守卫生效）
    assert res.get("stub") == "resumed", res


def test_resume_reinstalls_watchdog(app_env):
    """恢复路径必须重装 watchdog：到点仍在跑 → 落 timeout（而不是永远 running）。"""
    from zjnote.api import jobs

    release = threading.Event()

    def _slow_run():
        release.wait(5.0)
        return {"ok": True}

    def _builder(spec: dict) -> dict:
        return {"fn": _slow_run, "args": (), "kwargs": {}, "run": _slow_run,
                "name": "v150-watchdog", "deadline": 0.5, "job_key": "",
                "retry_spec": {"kind": "v150-watchdog"}}

    jobs.register_factory("v150-watchdog", _builder)
    blockers_release, blockers = _block_workers(jobs)
    jid = ""
    try:
        jid = jobs.submit("v150-watchdog", lambda: {"ok": True},
                          retry_spec={"kind": "v150-watchdog"})
        assert (jobs.get(jid) or {}).get("status") == "queued", jobs.get(jid)
        assert jobs.request_pause(jid).get("ok") is True
        jobs._RECIPES.pop(jid, None)
        r = jobs.resume(jid)
        assert r.get("ok") is True, r
        j = _wait(jobs, jid, {"timeout", "done", "error"}, timeout=8.0)
        assert j.get("status") == "timeout", j
        assert j.get("timed_out") is True, j
    finally:
        jobs._FACTORIES.pop("v150-watchdog", None)
        blockers_release.set()
        release.set()
        for b in blockers:
            _wait(jobs, b)
        _wait(jobs, jid, {"done", "timeout", "error", "cancelled"}, timeout=8.0)
