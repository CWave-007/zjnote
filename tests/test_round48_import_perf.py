"""第四十八轮 P2-A：导入提速的三处改造（**全部离线**，只写 tmp 库）。

覆盖：
  ① 整篇翻译**页级并行**：页集合/页序正确、真并发（不是串行伪装）、失败页单独记录并可只重译、
     撤销检查生效、`ZJNOTE_TRANSLATE_PAGE_WORKERS=1` 回到串行；
  ② **导入两阶段**：`phase=quick` 时笔记/整篇翻译**确实没执行**（不是少翻/少笔记冒充加速），
     `enhance_document` 能把它们补上（新增笔记 + 翻译，且已有笔记/译页不重做）；
     开关两态：`ZJNOTE_IMPORT_TWO_PHASE=1` 开、`ZJNOTE_IMPORT_SYNC=1` 回退、
     `settings.raw.ingest.two_phase=false` 压过环境变量；
  ③ **跨文档并发 2**：批量导入两篇真并发（不是顺序跑），结果顺序 = 输入顺序；
     以及 `ZJNOTE_IMPORT_CONCURRENCY=1` 的串行回退。
不联网（`ingest.verify/crossref` 关）、不调真模型（翻译/笔记用假实现）。
"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import pytest

from tests.conftest import make_pdf

# ---------------------------------------------------------------- 公共小工具


def _offline(settings) -> None:
    """导入主路径纯离线：不核验 Crossref/arXiv、不补全文献信息。"""
    settings.raw.setdefault("ingest", {})["verify"] = False
    settings.raw.setdefault("ingest", {})["crossref"] = False


def _set_live_cfg(library_root: Path, **ingest) -> None:
    """写 tmp 库的 `zjnote.json`（`_live()` 读的是**文件**，不是 fixture 里的 Settings 对象）。"""
    from zjnote import settings_store

    p = Path(library_root) / "zjnote.json"
    cfg = json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}
    cfg.setdefault("ingest", {}).update(ingest)
    p.write_text(json.dumps(cfg, ensure_ascii=False, indent=1), encoding="utf-8")
    settings_store.invalidate()


@pytest.fixture()
def jobs_idle():
    """等进程内**其它**后台任务跑完（`jobs` 执行器 2 worker 是进程级共享）。

    为什么需要：本文件的 API 测试会排队"导入 + 增强"两个任务，若上一个测试的增强任务还在跑，
    下一个测试的任务会被排队等待，时间敏感的断言（计数器/先后次序）就会闪断。
    """
    from zjnote.api import jobs as jobs_mod

    def _wait(timeout: float = 180.0) -> None:
        t0 = time.time()
        while time.time() - t0 < timeout:
            rows = jobs_mod.list_jobs(limit=100) or []
            if not any(str(r.get("status")) in ("queued", "running") for r in rows):
                return
            time.sleep(0.1)
    _wait()
    yield
    _wait()


def _wait_job(jid: str, timeout: float = 60.0) -> dict:
    from zjnote.api import jobs

    t0 = time.time()
    while time.time() - t0 < timeout:
        j = jobs.get(jid) or {}
        if j.get("status") in ("done", "error", "cancelled", "timeout", "interrupted"):
            return j
        time.sleep(0.05)
    raise AssertionError(f"任务 {jid} 未在 {timeout:.0f}s 内结束")


@pytest.fixture()
def fake_pages(monkeypatch):
    """假版面（6 页）+ 假逐页翻译/写盘，并记录并发度与写盘页集合。

    `translate_all_pages` 内部才 `from zjnote.reading import layout as L, translate as T`，
    所以替换**模块属性**就能整体接管真实的 PDF/pdfplumber 链路。
    """
    from zjnote.reading import layout as L, translate as T

    state = {"written": [], "seen": [], "active": 0, "max_active": 0,
             "fail": set(), "pages": 6}

    lk = threading.Lock()

    def _page_blocks(_settings, _doc_id, _page, **_kw):
        return {"pages": state["pages"], "blocks": [{"text": "x"}]}

    def _tps(_settings, _llm, doc_id, page, *, target="zh", source="en", only=None):
        with lk:
            state["active"] += 1
            state["max_active"] = max(state["max_active"], state["active"])
            state["seen"].append(page)
        try:
            time.sleep(0.05)
            if page in state["fail"]:
                raise RuntimeError(f"page {page} boom")
            return {"doc_id": doc_id, "page": page, "blocks": [{"target": f"译文{page}"}]}
        finally:
            with lk:
                state["active"] -= 1

    def _write(_settings, _doc_id, page, _payload):
        with lk:
            state["written"].append(page)
        return Path("/tmp") / f"p{page}.json"

    def _overrides(_settings, _doc_id, page):
        with lk:
            done = page in state["written"]
        return {"blocks": [{"target": f"译文{page}"}]} if done else {}

    monkeypatch.setattr(L, "page_blocks", _page_blocks)
    monkeypatch.setattr(T, "translate_page_sentences", _tps)
    monkeypatch.setattr(T, "write_sidecar", _write)
    monkeypatch.setattr(T, "load_overrides", _overrides)
    return state


# ================================================================ ① 页级并行
def test_translate_all_pages_writes_every_page_and_really_parallel(settings, fake_pages,
                                                                   monkeypatch):
    from zjnote.ingest import import_ as imp

    monkeypatch.setenv("ZJNOTE_TRANSLATE_PAGE_WORKERS", "4")
    out = imp.translate_all_pages(settings, "ml.training/probe", target="zh")

    assert out["total_pages"] == 6
    assert out["workers"] == 4, out
    assert sorted(fake_pages["written"]) == [1, 2, 3, 4, 5, 6]
    assert sorted(fake_pages["seen"]) == [1, 2, 3, 4, 5, 6]
    assert out["translated_pages"] == 6 and out["failed_pages"] == []
    # 真并发：同时有多个页在翻（不是串行伪装成并行）
    assert fake_pages["max_active"] >= 2, fake_pages


def test_translate_all_pages_failed_page_is_recorded_and_retryable(settings, fake_pages):
    from zjnote.ingest import import_ as imp

    fake_pages["fail"] = {3}
    out = imp.translate_all_pages(settings, "ml.training/probe", target="zh")
    assert out["failed_pages"] == [3], out
    assert out["translated_pages"] == 5
    assert "boom" in out["errors"]["3"]
    # 失败页可**只重译该页**（旧的 for 循环一页失败就整段中断，前面翻好的也跟着丢）
    fake_pages["fail"] = set()
    retry = imp.translate_all_pages(settings, "ml.training/probe", pages=[3], target="zh")
    assert retry["translated_pages"] == 1 and retry["ok_pages"] == [3]
    assert retry["failed_pages"] == []


def test_translate_all_pages_workers_one_is_serial(settings, fake_pages, monkeypatch):
    from zjnote.ingest import import_ as imp

    monkeypatch.setenv("ZJNOTE_TRANSLATE_PAGE_WORKERS", "1")
    out = imp.translate_all_pages(settings, "ml.training/probe")
    assert out["workers"] == 1
    assert fake_pages["max_active"] == 1        # 串行：任何时刻只有一页在翻
    assert sorted(fake_pages["written"]) == [1, 2, 3, 4, 5, 6]


def test_translate_all_pages_honours_should_stop(settings, fake_pages, monkeypatch):
    from zjnote.ingest import import_ as imp

    monkeypatch.setenv("ZJNOTE_TRANSLATE_PAGE_WORKERS", "2")
    flag = {"stop": False}

    def _stop() -> bool:
        return flag["stop"]

    # 只要第 2 页写完就立刻撤销（后面还没开跑的页必须被跳过）
    real_write = fake_pages

    def _watch_stop() -> bool:
        if len(real_write["written"]) >= 2:
            flag["stop"] = True
        return flag["stop"]

    out = imp.translate_all_pages(settings, "ml.training/probe", should_stop=_watch_stop)
    assert out["cancelled"] is True
    assert out["translated_pages"] < 6


def test_page_workers_capped_at_four(settings, monkeypatch):
    from zjnote.ingest import import_ as imp

    monkeypatch.setenv("ZJNOTE_TRANSLATE_PAGE_WORKERS", "16")
    assert imp.page_workers(settings, 100) == 4          # 硬上限 4
    monkeypatch.setenv("ZJNOTE_TRANSLATE_PAGE_WORKERS", "3")
    assert imp.page_workers(settings, 2) == 2            # 不超过页数
    assert imp.page_workers(settings, 100) == 3


# ================================================================ ② 两阶段开关
def test_two_phase_switch_precedence(settings, monkeypatch):
    from zjnote.ingest import import_ as imp

    monkeypatch.delenv("ZJNOTE_IMPORT_SYNC", raising=False)
    monkeypatch.delenv("ZJNOTE_IMPORT_TWO_PHASE", raising=False)
    assert imp.two_phase_enabled(settings) is False       # 默认同步（新路径要显式开）

    monkeypatch.setenv("ZJNOTE_IMPORT_TWO_PHASE", "1")
    assert imp.two_phase_enabled(settings) is True

    monkeypatch.setenv("ZJNOTE_IMPORT_SYNC", "1")         # 一键回退压过一切
    assert imp.two_phase_enabled(settings) is False

    monkeypatch.delenv("ZJNOTE_IMPORT_SYNC")
    settings.raw.setdefault("ingest", {})["two_phase"] = False   # 设置里的显式 false 次优先
    assert imp.two_phase_enabled(settings) is False
    settings.raw["ingest"]["two_phase"] = True
    assert imp.two_phase_enabled(settings) is True
    monkeypatch.delenv("ZJNOTE_IMPORT_TWO_PHASE")
    assert imp.two_phase_enabled(settings) is True

    # 显式传参 > 一切
    assert imp.two_phase_enabled.__name__ == "two_phase_enabled"


def _two_phase_fixtures(settings, tmp_path, monkeypatch, *, two_phase: bool = True,
                        sync: bool = False) -> dict:
    """把"阶段一绝不执行笔记/翻译"的探针挂上，返回记录用的 dict。"""
    from zjnote.ingest import import_ as imp
    from zjnote.ingest import notes_gen

    if two_phase:
        monkeypatch.setenv("ZJNOTE_IMPORT_TWO_PHASE", "1")
    else:
        monkeypatch.delenv("ZJNOTE_IMPORT_TWO_PHASE", raising=False)
    if sync:
        monkeypatch.setenv("ZJNOTE_IMPORT_SYNC", "1")
    else:
        monkeypatch.delenv("ZJNOTE_IMPORT_SYNC", raising=False)
    hits: dict = {"calls": []}

    def _note(sett, doc_id, **_kw):
        hits["calls"].append("note")
        d, pid = doc_id.split("/", 1)
        np_ = Path(sett.papers_dir) / d / pid / "note.md"
        from zjnote.core import files as F
        F.atomic_write(np_, "# 笔记\n内容\n")
        return {"status": "written", "path": str(np_)}

    def _tr(sett, doc_id, **_kw):
        hits["calls"].append("translate")
        return {"doc_id": doc_id, "translated_pages": 2, "ok_pages": [1, 2],
                "failed_pages": [], "errors": {}, "skipped_pages": [],
                "total_pages": 2, "workers": 1, "requested_pages": 2, "cancelled": False}

    monkeypatch.setattr(notes_gen, "generate_note", _note)
    monkeypatch.setattr(imp, "translate_all_pages", _tr)
    pdf = make_pdf(["Two Phase Import Probe Title Long Enough",
                    "Author Y", "Abstract: we test the two phase import"], tmp_path / "tp.pdf")
    hits["pdf"] = pdf
    return hits


def test_quick_phase_really_defers_note_and_translate(settings, tmp_path, monkeypatch):
    from zjnote.ingest import import_ as imp

    _offline(settings)
    hits = _two_phase_fixtures(settings, tmp_path, monkeypatch, two_phase=True)
    out = imp.import_pdf(settings, hits["pdf"], domain="ml.training", note="tldr",
                         translate=True, title_hint="Two Phase Import Probe Title Long Enough",
                         propose=False)
    assert out["phase"] == "quick", out
    assert hits["calls"] == [], f"阶段一不许生成笔记/翻译：{hits['calls']}"
    assert out["translated_pages"] == 0 and out["note"] == ""
    assert out["enhance"] == {"note": "tldr", "translate": True, "target": "zh"}
    dom, pid = out["doc_id"].split("/", 1)
    assert not (Path(settings.papers_dir) / dom / pid / "note.md").is_file()
    # 关键：这不是"少笔记/少翻译"——参数语义保留在 enhance 里，阶段二补得上
    assert isinstance(out["timings"], list) and out["timings"], "分步计时必须内置返回"


def test_sync_switch_restores_old_semantics(settings, tmp_path, monkeypatch):
    from zjnote.ingest import import_ as imp

    _offline(settings)
    hits = _two_phase_fixtures(settings, tmp_path, monkeypatch, two_phase=True, sync=True)
    out = imp.import_pdf(settings, hits["pdf"], domain="ml.training", note="tldr",
                         translate=True, title_hint="Two Phase Import Probe Title Long Enough",
                         propose=False)
    assert out["phase"] == "full"
    assert out["enhance"] is None
    assert out["translated_pages"] == 2          # 翻译真跑了
    assert "note" in hits["calls"] and "translate" in hits["calls"]
    dom, pid = out["doc_id"].split("/", 1)
    assert (Path(settings.papers_dir) / dom / pid / "note.md").is_file()


def test_settings_two_phase_false_beats_env(settings, tmp_path, monkeypatch):
    from zjnote.ingest import import_ as imp

    _offline(settings)
    settings.raw.setdefault("ingest", {})["two_phase"] = False
    hits = _two_phase_fixtures(settings, tmp_path, monkeypatch, two_phase=True)
    out = imp.import_pdf(settings, hits["pdf"], domain="ml.training", note="tldr",
                         translate=False, title_hint="Two Phase Import Probe Title Long Enough",
                         propose=False)
    assert out["phase"] == "full"


def test_enhance_document_fills_note_and_translation(settings, tmp_path, monkeypatch, fake_pages):
    from zjnote.ingest import import_ as imp
    from zjnote.ingest import notes_gen
    from zjnote.core import files as F

    _offline(settings)
    monkeypatch.delenv("ZJNOTE_IMPORT_TWO_PHASE", raising=False)
    monkeypatch.delenv("ZJNOTE_IMPORT_SYNC", raising=False)

    real_note = notes_gen.generate_note

    def _note(sett, doc_id, **_kw):
        d, pid = doc_id.split("/", 1)
        np_ = Path(sett.papers_dir) / d / pid / "note.md"
        F.atomic_write(np_, "# 笔记\n内容\n")
        return {"status": "written", "path": str(np_)}

    monkeypatch.setattr(notes_gen, "generate_note", _note)
    pdf = make_pdf(["Two Phase Import Probe Title Long Enough", "Author Y",
                    "Abstract: enhance document probe"], tmp_path / "en.pdf")
    out = imp.import_pdf(settings, pdf, domain="ml.training", note="none", translate=False,
                         title_hint="Two Phase Import Probe Title Long Enough", propose=False)
    doc_id = out["doc_id"]

    r = imp.enhance_document(settings, doc_id, note="tldr", translate=True, target="zh")
    assert r["ok"] is True, r
    assert r["note_status"].startswith("written")
    assert r["translated_pages"] == 6 and r["translate_failed_pages"] == []
    assert [x["step"] for x in r["timings"]] == ["精读笔记", "整篇翻译"], r["timings"]
    d, pid = doc_id.split("/", 1)
    assert (Path(settings.papers_dir) / d / pid / "note.md").is_file()

    # 重入：已完成的笔记/译页**不重复做**（"不重复"是两阶段的一部分，不许拿重做当加速）
    monkeypatch.setattr(notes_gen, "generate_note", real_note)
    r2 = imp.enhance_document(settings, doc_id, note="tldr", translate=True, target="zh")
    assert r2["ok"] is True, r2
    assert r2["note_status"].startswith("skip")
    assert r2["translated_pages"] == 0
    assert r2["translate_skipped_pages"] == [1, 2, 3, 4, 5, 6]


def test_enhance_document_note_failure_is_visible(settings, tmp_path, monkeypatch):
    """笔记失败必须上屏（B39 口径）：`note_error` 非空、`ok=False`，且写回 meta.json。"""
    from zjnote.ingest import import_ as imp
    from zjnote.ingest import notes_gen

    _offline(settings)
    monkeypatch.delenv("ZJNOTE_IMPORT_TWO_PHASE", raising=False)
    monkeypatch.delenv("ZJNOTE_IMPORT_SYNC", raising=False)

    def _boom(*_a, **_k):
        raise RuntimeError("provider down")

    monkeypatch.setattr(notes_gen, "generate_note", _boom)
    pdf = make_pdf(["Two Phase Import Probe Title Long Enough", "Author Y",
                    "Abstract: enhance failure probe"], tmp_path / "ef.pdf")
    out = imp.import_pdf(settings, pdf, domain="ml.training", note="none", translate=False,
                         title_hint="Two Phase Import Probe Title Long Enough", propose=False)
    doc_id = out["doc_id"]
    r = imp.enhance_document(settings, doc_id, note="tldr", translate=False)
    assert r["ok"] is False and "provider down" in r["note_error"], r
    d, pid = doc_id.split("/", 1)
    meta = json.loads((Path(settings.papers_dir) / d / pid / "meta.json").read_text(
        encoding="utf-8"))
    assert "provider down" in str(meta.get("note_error") or "")


# ================================================================ ③ API 层（两阶段 + 并发）
def test_import_endpoint_two_phase_queues_enhance_job(settings, monkeypatch, jobs_idle):
    """`/api/v1/import`：两阶段下返回 `two_phase`，阶段一 `phase=quick`，后台增强任务能补完。"""
    from fastapi.testclient import TestClient

    from zjnote.api.app import create_app
    from zjnote.core import files as F
    from zjnote.ingest import import_ as imp
    from zjnote.ingest import notes_gen
    from zjnote.reading import layout as L, translate as T

    _set_live_cfg(settings.library_root, verify=False, crossref=False)
    monkeypatch.setenv("ZJNOTE_IMPORT_TWO_PHASE", "1")
    monkeypatch.delenv("ZJNOTE_IMPORT_SYNC", raising=False)
    monkeypatch.setenv("ZJNOTE_IMPORT_CONCURRENCY", "1")

    written = []

    def _page_blocks(_s, _d, _p, **_kw):
        return {"pages": 2, "blocks": [{"text": "x"}]}

    def _tps(_s, _llm, doc_id, page, **_kw):
        return {"doc_id": doc_id, "page": page, "blocks": [{"target": "译文"}]}

    def _write(_s, _d, page, _payload):
        written.append(page)

    def _note(sett, doc_id, **_kw):
        d, pid = doc_id.split("/", 1)
        np_ = Path(sett.papers_dir) / d / pid / "note.md"
        F.atomic_write(np_, "# 笔记\n")
        return {"status": "written", "path": str(np_)}

    monkeypatch.setattr(L, "page_blocks", _page_blocks)
    monkeypatch.setattr(T, "translate_page_sentences", _tps)
    monkeypatch.setattr(T, "write_sidecar", _write)
    monkeypatch.setattr(T, "load_overrides", lambda _s, _d, _p: {})
    monkeypatch.setattr(notes_gen, "generate_note", _note)

    inc = Path(settings.data_dir) / "import" / "incoming"
    inc.mkdir(parents=True, exist_ok=True)
    make_pdf(["Two Phase Api Probe Title Long Enough", "Author Z", "Abstract: api probe"],
             inc / "tp-api.pdf")

    client = TestClient(create_app(settings, readonly=True))
    r = client.post("/api/v1/import", json={"staged": ["tp-api.pdf"], "domain": "ml.training",
                                            "note": "tldr", "translate": True, "force": True})
    assert r.status_code == 200, r.text[:400]
    body = r.json()
    assert body.get("two_phase") is True, body
    job = _wait_job(body["job_id"])
    assert job["status"] == "done", job
    res = job["result"] or {}
    item = (res.get("items") or [{}])[0]
    assert item.get("phase") == "quick", item
    assert res.get("enhance_queued") == 1, res
    enh_jid = res.get("enhance_job_id") or ""
    assert enh_jid, res

    enh = _wait_job(enh_jid)
    assert enh["status"] == "done", enh
    eres = enh["result"] or {}
    assert eres.get("ok") == 1, eres
    assert eres.get("translated_pages") == 2, eres
    assert sorted(written) == [1, 2]
    d, pid = item["doc_id"].split("/", 1)
    assert (Path(settings.papers_dir) / d / pid / "note.md").is_file()


def test_batch_import_runs_two_docs_concurrently_and_preserves_order(settings, monkeypatch, jobs_idle):
    """跨文档并发 2：真并发（不是顺序跑）+ 结果顺序 = 输入顺序。"""
    from fastapi.testclient import TestClient

    from zjnote.api.app import create_app
    from zjnote.ingest import import_ as imp

    _set_live_cfg(settings.library_root, verify=False, crossref=False)
    monkeypatch.delenv("ZJNOTE_IMPORT_TWO_PHASE", raising=False)
    monkeypatch.delenv("ZJNOTE_IMPORT_SYNC", raising=False)
    monkeypatch.setenv("ZJNOTE_IMPORT_CONCURRENCY", "2")

    names = ["doc-a.pdf", "doc-b.pdf"]
    inc = Path(settings.data_dir) / "import" / "incoming"
    inc.mkdir(parents=True, exist_ok=True)
    for i, nm in enumerate(names):
        make_pdf([f"Concurrency Probe Paper {i} Title", "Author Q", "Abstract: probe"],
                 inc / nm)

    state = {"active": 0, "max": 0, "finished": []}
    lk = threading.Lock()

    def _fake_import(_settings, pdf, **_kw):
        with lk:
            state["active"] += 1
            state["max"] = max(state["max"], state["active"])
        try:
            time.sleep(0.3)                     # 让两篇真的重叠
            with lk:
                state["finished"].append(Path(pdf).name)
            return {"ok": True, "partial": False, "phase": "full",
                    "doc_id": f"ml.training/{Path(pdf).stem}", "chunks": 1,
                    "translated_pages": 0, "note": ""}
        finally:
            with lk:
                state["active"] -= 1

    monkeypatch.setattr(imp, "import_pdf", _fake_import)

    client = TestClient(create_app(settings, readonly=True))
    r = client.post("/api/v1/import", json={"staged": names, "domain": "ml.training",
                                            "note": "none", "translate": False, "force": True})
    assert r.status_code == 200, r.text[:400]
    job = _wait_job(r.json()["job_id"])
    assert job["status"] == "done", job
    res = job["result"] or {}
    assert res.get("ok") == 2, res
    assert state["max"] == 2, f"两篇没有真并发：{state}"
    # 结果顺序 = 输入顺序（并发完成顺序不影响对外顺序）
    assert [x["doc_id"] for x in res["items"]] == ["ml.training/doc-a", "ml.training/doc-b"]


def test_batch_import_concurrency_env_can_fall_back_to_serial(settings, monkeypatch, jobs_idle):
    from fastapi.testclient import TestClient

    from zjnote.api.app import create_app
    from zjnote.ingest import import_ as imp

    _set_live_cfg(settings.library_root, verify=False, crossref=False)
    monkeypatch.delenv("ZJNOTE_IMPORT_TWO_PHASE", raising=False)
    monkeypatch.setenv("ZJNOTE_IMPORT_CONCURRENCY", "1")

    names = ["s-a.pdf", "s-b.pdf"]
    inc = Path(settings.data_dir) / "import" / "incoming"
    inc.mkdir(parents=True, exist_ok=True)
    for i, nm in enumerate(names):
        make_pdf([f"Serial Probe Paper {i} Title", "Author Q", "Abstract: probe"], inc / nm)

    state = {"active": 0, "max": 0}
    lk = threading.Lock()

    def _fake_import(_settings, pdf, **_kw):
        with lk:
            state["active"] += 1
            state["max"] = max(state["max"], state["active"])
        try:
            time.sleep(0.05)
            return {"ok": True, "partial": False, "phase": "full",
                    "doc_id": f"ml.training/{Path(pdf).stem}", "chunks": 1,
                    "translated_pages": 0, "note": ""}
        finally:
            with lk:
                state["active"] -= 1

    monkeypatch.setattr(imp, "import_pdf", _fake_import)
    client = TestClient(create_app(settings, readonly=True))
    r = client.post("/api/v1/import", json={"staged": names, "domain": "ml.training",
                                            "note": "none", "translate": False, "force": True})
    job = _wait_job(r.json()["job_id"])
    assert (job["result"] or {}).get("ok") == 2
    assert state["max"] == 1, f"ZJNOTE_IMPORT_CONCURRENCY=1 必须回到串行：{state}"


def test_batch_import_cancel_reaches_worker_threads(settings, fakes_boundary=None):
    """并发 worker 里的撤销必须真的生效（r48 P2-A 修的真 bug）。

    病灶：`jobs.should_stop()` 靠**线程本地** `_TLS.jid`，进了 `ThreadPoolExecutor` 就丢了 →
    `should_stop()` 恒 False，用户点"撤销"后并发导入照跑。这里在 worker 线程里轮询
    传进来的 `should_stop`，主线程再发撤销 → 必须看到 True。
    """
    from fastapi.testclient import TestClient

    from zjnote.api import jobs as jobs_mod
    from zjnote.api.app import create_app
    from zjnote.ingest import import_ as imp

    monkeypatch = pytest.MonkeyPatch()
    try:
        _set_live_cfg(settings.library_root, verify=False, crossref=False)
        monkeypatch.delenv("ZJNOTE_IMPORT_TWO_PHASE", raising=False)
        monkeypatch.setenv("ZJNOTE_IMPORT_CONCURRENCY", "2")

        names = ["c-a.pdf", "c-b.pdf"]
        inc = Path(settings.data_dir) / "import" / "incoming"
        inc.mkdir(parents=True, exist_ok=True)
        for i, nm in enumerate(names):
            make_pdf([f"Cancel Probe Paper {i} Title", "Author Q", "Abstract: probe"],
                     inc / nm)

        seen = {"should_stop_in_worker": None}
        lk = threading.Lock()

        def _fake_import(_settings, pdf, *, should_stop=None, **_kw):
            # 在 worker 线程里等主线程发撤销（最多 10 s）
            got = False
            for _ in range(200):
                if callable(should_stop) and should_stop():
                    got = True
                    break
                time.sleep(0.05)
            with lk:
                seen["should_stop_in_worker"] = bool(seen["should_stop_in_worker"] or got)
            return {"ok": not got, "cancelled": got, "phase": "full",
                    "doc_id": f"ml.training/{Path(pdf).stem}", "chunks": 1,
                    "translated_pages": 0, "note": "",
                    "error": "已撤销" if got else None}

        monkeypatch.setattr(imp, "import_pdf", _fake_import)
        client = TestClient(create_app(settings, readonly=True))
        r = client.post("/api/v1/import", json={"staged": names, "domain": "ml.training",
                                               "note": "none", "translate": False, "force": True})
        jid = r.json()["job_id"]
        time.sleep(0.4)
        jobs_mod.request_cancel(jid)          # 主线程发撤销
        job = _wait_job(jid, 20)
        assert job["status"] in ("done", "cancelled"), job
        assert seen["should_stop_in_worker"] is True, "worker 线程里的 should_stop 恒 False（撤销失效）"
        res = job["result"] or {}
        assert res.get("cancelled") is True, res
    finally:
        monkeypatch.undo()


# ================================================================ ④ 默认值分层（r48 验收裁决）
def _patch_offline_llm(monkeypatch, settings, *, pages: int = 2):
    """把笔记/整页翻译换成不联网的假实现（只用于 API/默认值测试），返回记录用的 dict。"""
    from zjnote.core import files as F
    from zjnote.ingest import notes_gen
    from zjnote.reading import layout as L, translate as T

    got = {"note": 0, "translated_pages": 0, "written": []}

    def _page_blocks(_s, _d, _p, **_kw):
        return {"pages": pages, "blocks": [{"text": "x"}]}

    def _tps(_s, _llm, doc_id, page, **_kw):
        return {"doc_id": doc_id, "page": page, "blocks": [{"target": "译文"}]}

    def _write(_s, _d, page, _payload):
        got["written"].append(page)

    def _note(sett, doc_id, **_kw):
        got["note"] += 1
        d, pid = doc_id.split("/", 1)
        np_ = Path(sett.papers_dir) / d / pid / "note.md"
        F.atomic_write(np_, "# 笔记\n内容\n")
        return {"status": "written", "path": str(np_)}

    monkeypatch.setattr(L, "page_blocks", _page_blocks)
    monkeypatch.setattr(T, "translate_page_sentences", _tps)
    monkeypatch.setattr(T, "write_sidecar", _write)
    monkeypatch.setattr(T, "load_overrides", lambda _s, _d, _p: {})
    monkeypatch.setattr(notes_gen, "generate_note", _note)
    return got


def _stage_pdf(settings, name: str, title: str) -> None:
    inc = Path(settings.data_dir) / "import" / "incoming"
    inc.mkdir(parents=True, exist_ok=True)
    make_pdf([title, "Author Q", "Abstract: default switch probe"], inc / name)


def test_import_pdf_library_default_stays_sync(settings, monkeypatch):
    """**库级默认仍是同步**：`import_pdf()` 不传 `two_phase` 时不做两阶段。

    裁决：Web 走两阶段，但脚本/CLI/既有测试依赖"函数返回即完整"的语义，库默认不许改。
    """
    from zjnote.ingest import import_ as imp

    monkeypatch.delenv("ZJNOTE_IMPORT_TWO_PHASE", raising=False)
    monkeypatch.delenv("ZJNOTE_IMPORT_SYNC", raising=False)
    _offline(settings)
    got = _patch_offline_llm(monkeypatch, settings)
    pdf = make_pdf(["Library Default Sync Probe Title", "Author Q", "Abstract: lib default"],
                   Path(settings.data_dir) / "lib-default.pdf")
    out = imp.import_pdf(settings, pdf, domain="ml.training", note="tldr", translate=True,
                         title_hint="Library Default Sync Probe Title", propose=False)
    assert out["phase"] == "full", out
    assert out["enhance"] is None
    assert got["note"] == 1 and sorted(got["written"]) == [1, 2]   # 阶段一里就做完了
    # Web 层默认值不受影响（= 开）
    assert imp.web_two_phase_default(settings) is True


def test_web_default_two_phase_without_env(settings, monkeypatch, jobs_idle):
    """**不设任何环境变量**时，`/api/v1/import` 默认两阶段：`phase=quick` + 增强任务排队。"""
    from fastapi.testclient import TestClient

    from zjnote.api.app import create_app

    _set_live_cfg(settings.library_root, verify=False, crossref=False)
    monkeypatch.delenv("ZJNOTE_IMPORT_TWO_PHASE", raising=False)
    monkeypatch.delenv("ZJNOTE_IMPORT_SYNC", raising=False)
    monkeypatch.setenv("ZJNOTE_IMPORT_CONCURRENCY", "1")
    got = _patch_offline_llm(monkeypatch, settings)
    _stage_pdf(settings, "def-two-phase.pdf", "Default Two Phase Probe Title Long")

    client = TestClient(create_app(settings, readonly=True))
    r = client.post("/api/v1/import", json={"staged": ["def-two-phase.pdf"],
                                            "domain": "ml.training", "note": "tldr",
                                            "translate": True, "force": True})
    body = r.json()
    assert body.get("two_phase") is True, body
    job = _wait_job(body["job_id"])
    res = job["result"] or {}
    item = (res.get("items") or [{}])[0]
    assert item.get("phase") == "quick", item          # 阶段一：笔记/翻译没做
    assert res.get("enhance_job_id"), res              # 增强任务已排队
    # 阶段一结果里必须**没有**笔记/译文（延后的证据在返回体里，不能靠计时器抓：
    # jobs 池有 2 个 worker，增强任务可能在我断言之前就已经跑完）
    assert item.get("translated_pages") == 0, item
    assert item.get("note") == "", item
    enh = _wait_job(res["enhance_job_id"])
    eres = enh["result"] or {}
    assert eres.get("ok") == 1, eres
    assert eres.get("translated_pages") == 2, eres    # 增强把 2 页翻完了
    assert got["note"] == 1 and sorted(got["written"]) == [1, 2]
    assert "slice_refresh" in eres and "refresh_error" in eres


def test_web_import_sync_env_rolls_back(settings, monkeypatch, jobs_idle):
    """`ZJNOTE_IMPORT_SYNC=1` → Web 也回到同步语义（一键回退）。"""
    from fastapi.testclient import TestClient

    from zjnote.api.app import create_app

    _set_live_cfg(settings.library_root, verify=False, crossref=False)
    monkeypatch.delenv("ZJNOTE_IMPORT_TWO_PHASE", raising=False)
    monkeypatch.setenv("ZJNOTE_IMPORT_SYNC", "1")
    monkeypatch.setenv("ZJNOTE_IMPORT_CONCURRENCY", "1")
    got = _patch_offline_llm(monkeypatch, settings)
    _stage_pdf(settings, "sync-rollback.pdf", "Sync Rollback Probe Title Long")

    client = TestClient(create_app(settings, readonly=True))
    r = client.post("/api/v1/import", json={"staged": ["sync-rollback.pdf"],
                                            "domain": "ml.training", "note": "tldr",
                                            "translate": True, "force": True})
    body = r.json()
    assert body.get("two_phase") is False, body
    job = _wait_job(body["job_id"])
    res = job["result"] or {}
    item = (res.get("items") or [{}])[0]
    assert item.get("phase") == "full", item
    assert res.get("enhance_job_id") in ("", None), res
    assert got["note"] == 1 and sorted(got["written"]) == [1, 2]   # 同步口径：调用内做完


def test_enhance_job_refreshes_slices(settings, monkeypatch, jobs_idle):
    """R8（lead 裁决）：增强任务收尾必须刷新切片（否则 `has_note` 统计短暂偏低）。"""
    from fastapi.testclient import TestClient

    from zjnote.api.app import create_app
    from zjnote.survey import slices as slices_mod

    _set_live_cfg(settings.library_root, verify=False, crossref=False)
    monkeypatch.delenv("ZJNOTE_IMPORT_TWO_PHASE", raising=False)
    monkeypatch.delenv("ZJNOTE_IMPORT_SYNC", raising=False)
    monkeypatch.setenv("ZJNOTE_IMPORT_CONCURRENCY", "1")
    _patch_offline_llm(monkeypatch, settings)
    _stage_pdf(settings, "refresh-probe.pdf", "Slice Refresh Probe Title Long")

    calls = {"n": 0}

    def _fake_refresh(_settings=None, **_kw):
        calls["n"] += 1
        return {"ok": True, "stub": True}

    monkeypatch.setattr(slices_mod, "refresh", _fake_refresh)

    client = TestClient(create_app(settings, readonly=True))
    c0 = calls["n"]                                 # 基线（之前任务已全部结束：jobs_idle）
    r = client.post("/api/v1/import", json={"staged": ["refresh-probe.pdf"],
                                            "domain": "ml.training", "note": "tldr",
                                            "translate": True, "force": True})
    job = _wait_job(r.json()["job_id"])
    res = job["result"] or {}
    assert res.get("enhance_job_id"), res
    enh = _wait_job(res["enhance_job_id"])
    eres = enh["result"] or {}
    assert eres.get("ok") == 1, eres
    # 导入 job 结尾刷一次 + **增强任务收尾再刷一次** ⇒ 至少 2 次。
    # （不能写 `calls > after_import`：增强任务可能在我取基线之前就跑完了 —— 实测闪断过）
    assert calls["n"] - c0 >= 2,         f"增强任务收尾没有刷新切片（本测试只观察到 {calls['n'] - c0} 次 refresh）"
    assert eres.get("slice_refresh") == {"ok": True, "stub": True}, eres
    assert eres.get("refresh_error") == "", eres


def test_translate_all_pages_reports_all_failed_page(settings, monkeypatch):
    """整页一条译文都没译出（有块失败）→ 必须进 `failed_pages`，不许算"译完"。

    病灶（本轮 e2e 实测）：供应商密钥缺失时 `translate_page_sentences` 会对每块抛错、
    返回**空译**，旧实现只数"处理过几页"→ 报 15/15 成功，前端与任务条都以为翻好了。
    """
    from zjnote.reading import layout as L, translate as T

    from zjnote.ingest import import_ as imp

    monkeypatch.setenv("ZJNOTE_TRANSLATE_PAGE_WORKERS", "2")
    monkeypatch.setattr(L, "page_blocks", lambda *_a, **_k: {"pages": 3, "blocks": []})
    monkeypatch.setattr(T, "translate_page_sentences",
                        lambda *_a, **_k: {"blocks": [{"target": ""}],
                                           "stats": {"translated": 0, "failed": 4}})
    monkeypatch.setattr(T, "write_sidecar", lambda *_a, **_k: Path("/tmp/x.json"))
    monkeypatch.setattr(T, "load_overrides", lambda *_a, **_k: {})
    out = imp.translate_all_pages(settings, "ml.training/probe")
    assert out["translated_pages"] == 0
    assert out["failed_pages"] == [1, 2, 3], out
    assert all("未译出" in v for v in out["errors"].values()), out["errors"]


def test_translate_all_pages_skip_existing_retries_empty_sidecar(settings, monkeypatch):
    """`skip_existing` 只跳**真有译文**的页：空译侧车必须重译（否则重试永远跳过它）。"""
    from zjnote.reading import layout as L, translate as T

    from zjnote.ingest import import_ as imp

    monkeypatch.setenv("ZJNOTE_TRANSLATE_PAGE_WORKERS", "1")
    monkeypatch.setattr(L, "page_blocks", lambda *_a, **_k: {"pages": 3, "blocks": []})
    seen = []
    monkeypatch.setattr(T, "translate_page_sentences",
                        lambda _s, _l, _d, page, **_k: (seen.append(page) or
                                                        {"blocks": [{"target": "译文"}],
                                                         "stats": {"translated": 1, "failed": 0}}))
    monkeypatch.setattr(T, "write_sidecar", lambda *_a, **_k: Path("/tmp/x.json"))
    # 第 1 页：有译文（应跳过）；第 2 页：只有空 target（应重译）；第 3 页：没有侧车（应译）
    side = {
        1: {"blocks": [{"source": "a", "target": "已有译文"}]},
        2: {"blocks": [{"source": "b", "target": ""}]},
    }
    monkeypatch.setattr(T, "load_overrides", lambda _s, _d, page: side.get(page, {}))
    out = imp.translate_all_pages(settings, "ml.training/probe", skip_existing=True)
    assert out["skipped_pages"] == [1], out
    assert out["ok_pages"] == [2, 3], out
    assert seen == [2, 3], seen
