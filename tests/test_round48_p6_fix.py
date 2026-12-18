"""第四十八轮复审（p6-review）**必须修**的回归测试：并发闸门 / note_error 清理 / 失败原因。

覆盖：
  P6-2 —— 页级并行 × 块级并发下的**真实 LLM 调用峰值 ≤4**（`llm/client.py::_GLOBAL_SLOTS`）；
  P6-4 —— 笔记**生成成功后**清掉 `meta.json.note_error`（同步 / enhance 两条路径）；
  P6-5 —— enhance 失败原因不许只回"未知原因"，要给出"笔记失败 + 翻译失败 N 页"这类摘要。

全部在 tmp 库/离线环境跑：`_post_json` 打桩（不联网、不调真模型），不写用户真库。
"""
from __future__ import annotations

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from tests.conftest import make_pdf

# ---------------------------------------------------------------- 小工具


class _Peak:
    """记录"同一时刻有多少个真实 HTTP 调用在飞"。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.now = 0
        self.peak = 0
        self.n = 0

    def enter(self) -> None:
        with self._lock:
            self.now += 1
            self.n += 1
            self.peak = max(self.peak, self.now)

    def leave(self) -> None:
        with self._lock:
            self.now -= 1


def _offline(settings) -> None:
    settings.raw.setdefault("ingest", {})["verify"] = False
    settings.raw.setdefault("ingest", {})["crossref"] = False


# ================================================================ P6-2 全局并发闸门


def test_translate_all_pages_peak_llm_calls_capped_at_4(settings, monkeypatch):
    """P6-2：页级并行(4) × 块级并发(4) 时，**真实 HTTP 调用**峰值必须 ≤4。

    病灶（p6-review 实测）：`translate_all_pages` 的 `page_workers`（≤4）叠
    `translate_page_sentences` 的块级 `concurrency`（≤4）⇒ 峰值 16 个请求同时在飞，
    违背项目"同时 ≤4"的上限（南湖 MaaS 会直接回 429）。修复是在 `llm/client.py`
    给真实 HTTP 调用加进程级 `BoundedSemaphore(4)`。

    这里不 monkeypatch `LLM.chat`（那会把闸门本身替换掉，测不到），而是在**真实 HTTP
    调用区间**（`client._post_json`）打桩计数 —— 那正是闸门包住的那一段。
    """
    from zjnote.llm import client as C
    from zjnote.reading import layout as L, translate as T
    from zjnote.ingest import import_ as imp

    conc = _Peak()

    def fake_post(url, key, payload, timeout):         # noqa: ARG001
        conc.enter()
        try:
            time.sleep(0.05)
            raw = {"choices": [{"message": {"content": "译"}, "finish_reason": "stop"}],
                   "usage": {"prompt_tokens": 1, "completion_tokens": 1}}
            return 200, raw, raw
        finally:
            conc.leave()

    monkeypatch.setattr(C, "_post_json", fake_post)
    monkeypatch.setattr(L, "page_blocks", lambda *_a, **_k: {"pages": 4, "blocks": []})
    monkeypatch.setenv("ZJNOTE_TRANSLATE_PAGE_WORKERS", "4")
    monkeypatch.setenv("ZJNOTE_TRANSLATE_WORKERS", "4")

    def fake_page(settings_, llm, doc_id, page, *, target="zh", source="en", only=None):
        """一页 4 个块并发 —— 复刻 `translate_page_sentences` 的块级并发形状。"""
        def one(i: int) -> None:
            llm.chat("translate", [{"role": "user", "content": f"p{page}b{i}"}],
                     use_cache=False, max_tokens=8)
        with ThreadPoolExecutor(max_workers=4) as ex:
            list(ex.map(one, range(4)))
        return {"blocks": [{"target": "译"}],
                "stats": {"blocks": 1, "translated": 1, "failed": 0}}

    monkeypatch.setattr(T, "translate_page_sentences", fake_page)
    monkeypatch.setattr(T, "write_sidecar", lambda *_a, **_k: None)
    monkeypatch.setattr(T, "load_overrides", lambda *_a, **_k: {})

    out = imp.translate_all_pages(settings, "ml.training/p6-gate-probe")
    assert out["translated_pages"] == 4, out
    assert conc.n == 16, f"应当发出 4 页 × 4 块 = 16 次真实调用，实测 {conc.n}"
    assert conc.peak <= 4, f"全局闸门应把真实 LLM 调用峰值钉在 ≤4，实测峰值 {conc.peak}"
    assert conc.peak >= 2, f"闸门不该把并发压成串行（实测峰值 {conc.peak}）"


# ================================================================ P6-4 note_error 只写不清


def _mk_pdf(settings, tmp_path: Path, *, name: str, title: str) -> Path:
    _offline(settings)
    return make_pdf([title, "Author Z", "Abstract: p6 note error probe"],
                    tmp_path / name)


def _read_meta(settings, doc_id: str) -> dict:
    d, pid = doc_id.split("/", 1)
    p = Path(settings.papers_dir) / d / pid / "meta.json"
    return json.loads(p.read_text(encoding="utf-8"))


def test_sync_note_success_clears_stale_note_error(settings, tmp_path, monkeypatch):
    """P6-4（同步路径）：重导成功生成笔记后，`meta.json.note_error` 必须被清掉。"""
    from zjnote.ingest import import_ as imp
    from zjnote.ingest import notes_gen

    monkeypatch.delenv("ZJNOTE_IMPORT_TWO_PHASE", raising=False)
    monkeypatch.delenv("ZJNOTE_IMPORT_SYNC", raising=False)
    settings.raw.setdefault("ingest", {})["two_phase"] = False
    pdf = _mk_pdf(settings, tmp_path, name="p6-note.pdf",
                  title="P6 Note Error Sync Probe Title")

    # 第一次：笔记生成失败 ⇒ meta.json 写入 note_error
    def _boom(*_a, **_k):
        raise RuntimeError("provider down")

    monkeypatch.setattr(notes_gen, "generate_note", _boom)
    out1 = imp.import_pdf(settings, pdf, domain="ml.training", note="tldr",
                          translate=False, title_hint="P6 Note Error Sync Probe Title",
                          propose=False)
    doc_id = out1["doc_id"]
    assert "provider down" in str(_read_meta(settings, doc_id).get("note_error") or "")

    # 第二次：同一篇重导（enrich），笔记成功 ⇒ note_error 必须被清掉
    def _ok(sett, did, **_kw):
        d, pid = did.split("/", 1)
        np_ = Path(sett.papers_dir) / d / pid / "note.md"
        np_.parent.mkdir(parents=True, exist_ok=True)
        np_.write_text("# 笔记\n内容\n", encoding="utf-8")
        return {"status": "written", "path": str(np_)}

    monkeypatch.setattr(notes_gen, "generate_note", _ok)
    out2 = imp.import_pdf(settings, pdf, domain="ml.training", note="tldr",
                          translate=False, title_hint="P6 Note Error Sync Probe Title",
                          propose=False)
    assert out2["doc_id"] == doc_id
    assert "note_error" not in _read_meta(settings, doc_id), \
        "同步路径：笔记成功后 note_error 没被清掉（会永久误报「生成失败」）"


def test_enhance_note_success_clears_stale_note_error(settings, tmp_path, monkeypatch):
    """P6-4（enhance 路径）：成功补出笔记后，`meta.json.note_error` 必须被清掉。"""
    from zjnote.ingest import import_ as imp
    from zjnote.ingest import notes_gen

    monkeypatch.delenv("ZJNOTE_IMPORT_TWO_PHASE", raising=False)
    monkeypatch.delenv("ZJNOTE_IMPORT_SYNC", raising=False)
    settings.raw.setdefault("ingest", {})["two_phase"] = False
    pdf = _mk_pdf(settings, tmp_path, name="p6-enh.pdf",
                  title="P6 Note Error Enhance Probe Titl")
    out = imp.import_pdf(settings, pdf, domain="ml.training", note="none",
                         translate=False, title_hint="P6 Note Error Enhance Probe Titl",
                         propose=False)
    doc_id = out["doc_id"]

    # 先制造一次失败的 enhance（写 note_error）
    def _boom(*_a, **_k):
        raise RuntimeError("provider down")

    monkeypatch.setattr(notes_gen, "generate_note", _boom)
    r1 = imp.enhance_document(settings, doc_id, note="tldr", translate=False)
    assert r1["ok"] is False and "provider down" in r1["note_error"]
    assert "provider down" in str(_read_meta(settings, doc_id).get("note_error") or "")

    # 再增强成功 ⇒ note_error 清掉
    def _ok(sett, did, **_kw):
        d, pid = did.split("/", 1)
        np_ = Path(sett.papers_dir) / d / pid / "note.md"
        np_.parent.mkdir(parents=True, exist_ok=True)
        np_.write_text("# 笔记\n内容\n", encoding="utf-8")
        return {"status": "written", "path": str(np_)}

    monkeypatch.setattr(notes_gen, "generate_note", _ok)
    r2 = imp.enhance_document(settings, doc_id, note="tldr", translate=False)
    assert r2["ok"] is True, r2
    assert "note_error" not in _read_meta(settings, doc_id), \
        "enhance 路径：笔记成功后 note_error 没被清掉（会永久误报「生成失败」）"
    # 体检软缺陷也不再挂这条
    diag = imp.ingest_diagnosis(_read_meta(settings, doc_id))
    assert not any("精读笔记生成失败" in w for w in diag["warnings"]), diag["warnings"]


# ================================================================ P6-5 失败原因可读


def test_enhance_fail_reason_prefers_translate_summary():
    """P6-5：`note_error/error` 都为空时，要回退到 `translate_failed_pages` 摘要。"""
    from zjnote.api.app import _enhance_fail_reason

    r = _enhance_fail_reason({"doc_id": "d/x", "ok": False,
                              "note_error": "", "note_status": "",
                              "translate_failed_pages": [2, 3, 7]})
    assert "未知原因" not in r
    assert "翻译失败 3 页" in r, r

    # 笔记 + 翻译都失败：两条都要出现（不是只取 note_error）
    r2 = _enhance_fail_reason({"note_error": "LLMError: timeout",
                               "translate_failed_pages": [1]})
    assert "笔记失败" in r2 and "翻译失败 1 页" in r2, r2

    # 什么证据都没有才允许"未知原因"
    assert _enhance_fail_reason({}) == "未知原因"
