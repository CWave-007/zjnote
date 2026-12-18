"""第三十轮（v1.31.0）单测：标题修复 · 任务撤销/幂等 · 导入提速的两个改造点。

全部离线（不联网、不调模型）；临时库用 `indexed` fixture。
"""
from __future__ import annotations

import inspect
import time

import pytest

from zjnote.ingest import titlefix as TF


# ---------------------------------------------------------------- 标题碎裂判定
@pytest.mark.parametrize("bad", [
    "A O -B M E I I C R A",
    "W -S O C S S LLM I D A",
    "R -E R L P -T E E P A",
    "S M -L HPO CASH U P R N",
])
def test_looks_garbled_true_for_initials_strings(bad):
    assert TF.looks_garbled(bad) is True


@pytest.mark.parametrize("ok", [
    "Accelerating Offloading-Based MoE Inference by Interleaving Concurrent Requests",
    "GC-MoE: Overlapping Expert-Parallel Token Dispatch with FP8/FP4 Grouped",
    # 期刊体的全大写标题**不是**碎裂（曾经误判过一次，用中位词长区分）
    "OPTICAL FIBER FLUORESCENCE THERMOMETERS BASED ON MN4+ PHOSPHOR FILMS",
])
def test_looks_garbled_false_for_real_titles(ok):
    assert TF.looks_garbled(ok) is False


def test_join_line_chars_inserts_spaces_on_word_gaps():
    """small-caps 一行：词内间隙很小、词间间隙大 → 只在词间补空格。"""
    def ch(text, x0, size=12.0):
        return {"text": text, "x0": x0, "x1": x0 + size * 0.5, "size": size, "top": 100}
    row = [ch("A", 0), ch("c", 5.2), ch("c", 10.4),           # "Acc" 词内紧凑
           ch("e", 40),                                       # 词间 ~14pt 间隙 → 补空格
           ch("l", 45.2), ch("e", 50.4)]
    out = TF.join_line_chars(row)
    assert out == "Acc ele" or out.startswith("Acc "), out


def test_sane_meta_title_filters_junk():
    assert TF.sane_meta_title("Microsoft Word - draft.doc") == ""
    assert TF.sane_meta_title("untitled") == ""
    assert TF.sane_meta_title("a.pdf") == ""
    good = "Accelerating Offloading-Based MoE Inference by Interleaving Concurrent Requests"
    assert TF.sane_meta_title(good) == good


def test_best_title_keeps_good_title_without_touching_pdf():
    cur = "LiquidCP: Decoupling Attention Tasks from Communication and Kernel Budgets"
    title, src = TF.best_title(cur, "/nonexistent.pdf")
    assert (title, src) == (cur, "keep")


# ---------------------------------------------------------------- 任务撤销 / 幂等
def test_jobs_request_cancel_queued_and_should_stop(settings):
    from zjnote.api import jobs
    jobs.bind(settings)
    # 排队中的任务：撤销应当**立刻**生效
    jid = jobs.submit("probe-queued", lambda: time.sleep(0.2) or "ok")
    r = jobs.request_cancel(jid)
    snap = jobs.get(jid) or {}
    assert r.get("ok") is True
    assert snap.get("cancel_requested") in (1, True) or snap.get("status") == "cancelled"
    # 一个未撤销的任务：should_stop 必须是 False（避免误停）
    jid2 = jobs.submit("probe-ok", lambda: "ok")
    time.sleep(0.3)
    assert jobs.should_stop(jid2) is False


def test_jobs_find_recent_matches_finished_job(settings):
    from zjnote.api import jobs
    jobs.bind(settings)
    key = "test-key-recent"
    jid = jobs.submit("probe-recent", lambda: "ok", job_key=key)
    for _ in range(80):
        time.sleep(0.05)
        if (jobs.get(jid) or {}).get("status") == "done":
            break
    # 刚结束（120 s 内）也算同一批 —— 这正是不让"连点"造出第二个任务的关键
    assert jobs.find_recent(key, within_s=120.0) == jid
    assert jobs.find_recent(key, within_s=0.0) in ("", jid)


def test_jobs_slim_exposes_cancel_flag(settings):
    from zjnote.api import jobs
    jobs.bind(settings)
    jid = jobs.submit("probe-slim", lambda: "ok")
    jobs.request_cancel(jid)
    slim = [j for j in jobs.list_jobs(limit=20) if j["job_id"] == jid]
    assert slim and "cancel_requested" in slim[0]


# ---------------------------------------------------------------- 导入提速的两处改造
def test_import_pdf_has_propose_and_should_stop_params():
    from zjnote.ingest.import_ import import_pdf
    params = inspect.signature(import_pdf).parameters
    assert "propose" in params and params["propose"].default is True
    assert "should_stop" in params


def test_classify_only_does_not_scan_whole_library(indexed, monkeypatch):
    """`classify_all(only=[doc])` **不许**再走 `load_papers()` 全库扫描（实测 10.6 s/篇）。

    做法：把 `load_papers` 换成"一被调用就炸"，再跑单篇分类 —— 不炸就说明没走全库扫描。
    """
    settings, _ = indexed
    from zjnote.ingest import classify as C
    from zjnote.survey import slices

    def _boom(*a, **k):
        raise AssertionError("classify_all(only=…) 不应该调用 load_papers()")

    monkeypatch.setattr(slices, "load_papers", _boom)
    from zjnote.core import store
    conn = store.connect(settings)
    try:
        doc = conn.execute("SELECT doc_id FROM documents LIMIT 1").fetchone()[0]
    finally:
        conn.close()
    r = C.classify_all(settings, only=[doc], write_meta=False)
    assert r.get("total", 0) >= 1


def test_import_upload_endpoint_registered():
    """逐文件上传端点与撤销端点必须在路由表里（前端 C2 方案依赖它们）。"""
    from zjnote.api.app import create_app
    paths = {r.path for r in create_app(readonly=True).routes}
    assert "/api/v1/import/upload" in paths
    assert "/api/v1/jobs/{job_id}/cancel" in paths


# ---------------------------------------------------------------- 侧车丢失检测 / 补偿
def _mk_fig_dir(data_dir, doc_id: str, page: int) -> "object":
    from pathlib import Path
    d = Path(data_dir) / "figures" / doc_id.replace("/", "__")
    d.mkdir(parents=True, exist_ok=True)
    for idx in (0, 1):
        (d / f"p{page}_{idx}.png").write_bytes(b"\x89PNG\r\n\x1a\n")
        (d / f"p{page}_{idx}.rect").write_text("0 0 1 1", encoding="utf-8")
    return d


def test_sidecar_loss_detected_and_repair_is_index_driven(settings):
    """索引登记过、文件丢了 → 必须被 `scan_missing_sidecars` 抓到；
    未登记过的页（"从没写过侧车"）**不算丢失** —— 库里 508 页属于后者，不能误报。"""
    from zjnote.reading import figures as F
    d = _mk_fig_dir(settings.data_dir, "demo/doc-a", 4)
    side = d / "p4.zh.json"
    # ① 从没写过：不算丢失
    assert [x for x in F.scan_missing_sidecars(settings) if x["doc_id"] == "demo/doc-a"] == []
    # ② 写过（写完登记索引）→ 扫描应当没有丢失
    F.write_sidecar(side, {"doc_id": "demo/doc-a", "page": 4, "target": "zh",
                           "regions": [], "manifest": []})
    assert [x for x in F.scan_missing_sidecars(settings) if x["doc_id"] == "demo/doc-a"] == []
    # ③ 把侧车删掉（模拟"写盘后丢了"）→ 必须被抓到，且带 target
    side.unlink()
    loss = [x for x in F.scan_missing_sidecars(settings) if x["doc_id"] == "demo/doc-a"]
    assert len(loss) == 1 and loss[0]["page"] == 4 and loss[0]["target"] == "zh"


def test_half_crops_are_cleaned(settings):
    """只有 `.rect` 没有 `.png`（或反之）必须被清掉 —— 否则 `qa tails` 的 stamps_no_crop 永远红。"""
    from zjnote.reading import figures as F
    d = _mk_fig_dir(settings.data_dir, "demo/doc-b", 2)
    (d / "p2_9.rect").write_text("0 0 1 1", encoding="utf-8")      # 只有 rect
    (d / "p2_10.png").write_bytes(b"\x89PNG\r\n\x1a\n")            # 只有 png
    r = F.clean_half_crops(settings)
    assert r["rect"] >= 1 and r["png"] >= 1
    assert not (d / "p2_9.rect").exists() and not (d / "p2_10.png").exists()


def test_startup_repair_is_budgeted_and_cancellable(settings):
    """自动补偿必须**有预算上限**、且能被撤销（不能变成无界循环）。"""
    from zjnote.reading import figures as F
    items = [{"doc_id": "demo/x", "page": i, "target": "zh"} for i in range(1, 10)]
    calls = []
    out = F.repair_missing_sidecars(settings, None, items, budget_pages=3,
                                    on_page=lambda d, t: calls.append((d, t)))
    assert len(out["deferred"]) == 6, out            # 超出预算的留给下次启动
    assert out["budget_pages"] == 3
    # should_stop=True 时立刻停，且剩余全部记 deferred（可撤销）
    out2 = F.repair_missing_sidecars(settings, None, items, budget_pages=9,
                                     should_stop=lambda: True)
    assert not out2["repaired"] and len(out2["deferred"]) == 9


def test_finish_page_translation_reports_missing_sidecar(settings):
    """`finish_page_translation` 在没侧车时必须**明确报错**，不能假装成功。"""
    from zjnote.reading import figures as F
    r = F.finish_page_translation(settings, None, "demo/none", 1)
    assert r["ok"] is False and "missing" in str(r.get("error"))


# ---------------------------------------------------------------- v1.32.0（第 31 轮）
def test_pdf_preflight_rejects_broken_and_accepts_good(tmp_path):
    """坏 PDF：立刻拒绝（不解析正文）；好 PDF：通过并给出页数。"""
    from zjnote.ingest.import_ import pdf_preflight
    bad = tmp_path / "bad.pdf"
    bad.write_bytes(b"%PDF-1.4\nnot-a-real-pdf\n")
    t0 = time.time()
    r = pdf_preflight(bad)
    assert r["ok"] is False and "无法解析" in r["reason"]
    assert time.time() - t0 < 5, "坏件预检必须很快（旧路径要 55 s）"
    # 好件：用 conftest 的 make_pdf 现场造一个
    from tests.conftest import make_pdf
    good = tmp_path / "good.pdf"
    make_pdf(["A Test Title About Sparse Attention", "Author X",
              "Abstract: we test pdf preflight behaviour"], good)
    r2 = pdf_preflight(good)
    assert r2["ok"] is True and r2["pages"] >= 1


def test_import_pdf_refuses_broken_pdf_without_creating_doc(settings):
    """坏 PDF 在**创建任何目录**之前就被拒（旧实现会落一条半成品文档）。"""
    from zjnote.ingest.import_ import import_pdf
    from pathlib import Path
    bad = Path(settings.data_dir) / "bad-probe.pdf"
    bad.parent.mkdir(parents=True, exist_ok=True)
    bad.write_bytes(b"%PDF-1.4\nbroken\n")
    before = {p.name for p in (Path(settings.library_root) / "papers").rglob("*") if p.is_dir()}
    r = import_pdf(settings, bad, domain="unclassified", note="none", translate=False)
    after = {p.name for p in (Path(settings.library_root) / "papers").rglob("*") if p.is_dir()}
    assert r["ok"] is False and r.get("rejected") is True
    assert after == before, "坏 PDF 不许新建任何文献目录"


def test_import_endpoint_propose_defaults_off():
    """导入端点的 `propose` 必须默认关（只有显式 true 才排综述提案任务）。"""
    from pathlib import Path
    src = (Path(__file__).resolve().parents[1] / "zjnote" / "api" / "app.py").read_text(
        encoding="utf-8")
    assert '_want_propose = bool(payload.get("propose"))' in src
    assert "if _want_propose and out" in src
