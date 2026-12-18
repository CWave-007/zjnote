"""第四十七轮 · 批 1 回归测试（纯缺陷）：F-10 / F-15 / F-11 / F-03 / F-16 / F-06。

纪律（与 `opensource/audit/round47-changes.md` 对齐）：
- 这些缺陷**只在异常/同秒/无 key/亚秒超时**路径上生效，正常路径由七类快照（S1~S7c）把关；
- 因此这里的每条用例都明确写出"修好前会怎样、修好后断言什么"，不允许靠放宽断言变绿；
- 不 mock 被测函数本身（只 mock 它的外部协作者：模型、store.connect、time.sleep）。
"""
from __future__ import annotations

import json
import socket
import threading
import time

import pytest


# ---------------------------------------------------------------------------
# F-10 `survey/compile.py` 缺 `import time` → "database is locked" 重试路径直接 NameError
# ---------------------------------------------------------------------------

def test_compile_retry_actually_sleeps_and_recovers(monkeypatch):
    """修好前：`time` 未导入 → 重试分支抛 NameError，引言被打成空。
    修好后：两次退避后成功，sleep 参数是 2.0 / 4.0（与源码一致）。"""
    from zjnote.survey import compile as K

    calls: list[int] = []
    sleeps: list[float] = []

    def fake_once(*a, **kw):
        calls.append(1)
        if len(calls) < 3:
            raise RuntimeError("database is locked")
        return "正文"

    monkeypatch.setattr(K, "_chat_once", fake_once)
    monkeypatch.setattr(K.time, "sleep", lambda s: sleeps.append(float(s)), raising=False)
    probs: list[dict] = []
    out = K._chat_retry(object(), "prompt", prompt_version="v", cache_meta={}, problems=probs)
    assert out == "正文"
    assert len(calls) == 3
    assert sleeps == [2.0, 4.0]
    assert probs == [], "成功路径不应留下 problem"


def test_compile_retry_gives_up_after_three_and_records_problem(monkeypatch):
    """三次仍 locked → 记录一条可读 problem（不静默、不无限重试）。"""
    from zjnote.survey import compile as K

    def always_locked(*a, **kw):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(K, "_chat_once", always_locked)
    monkeypatch.setattr(K.time, "sleep", lambda s: None, raising=False)
    probs: list[dict] = []
    out = K._chat_retry(object(), "prompt", prompt_version="v", cache_meta={}, problems=probs)
    assert out == ""
    assert probs and "locked" in json.dumps(probs, ensure_ascii=False).lower()


# ---------------------------------------------------------------------------
# F-15 `survey/legacy.py::_register` 把 migrate 放在 try 外 → 自建连接泄漏
# ---------------------------------------------------------------------------

class _SpyConn:
    def __init__(self, conn):
        self._c = conn
        self.closed = False

    def __getattr__(self, name):
        return getattr(self._c, name)

    def close(self):                       # 代理关闭并记一笔
        self.closed = True
        self._c.close()


def test_register_closes_owned_conn_when_migrate_fails(settings, tmp_path, monkeypatch):
    """修好前：migrate 抛错时 if own 的 finally 还没生效 → 连接泄漏。
    修好后：连接被关闭，异常照原样抛出（调用方仍能看到失败原因）。"""
    from zjnote.core import store
    from zjnote.survey import legacy

    real_connect = store.connect
    made: list[_SpyConn] = []

    def spy_connect(*a, **kw):
        c = _SpyConn(real_connect(*a, **kw))
        made.append(c)
        return c

    def boom(*a, **kw):
        raise RuntimeError("migrate failed")

    monkeypatch.setattr(store, "connect", spy_connect)
    monkeypatch.setattr(store, "migrate", boom)
    with pytest.raises(RuntimeError):
        legacy._register(settings, tmp_path, [])
    assert made and made[0].closed, "自建连接必须关闭"


def test_register_does_not_close_caller_conn(settings, tmp_path, monkeypatch):
    """传进来的连接不能被本函数关掉（own=False）。"""
    from zjnote.core import store
    from zjnote.survey import legacy

    conn = store.connect(settings)
    store.migrate(settings, conn)
    try:
        out = legacy._register(settings, tmp_path, [], conn=conn)
        assert out == {"registered": 0, "skipped_no_slice": []}
        assert conn.execute("select 1").fetchone()[0] == 1, "外部连接被误关"
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# F-11 `survey/outline_store.py` 快照名只到秒 → 同秒两次 save 互相覆盖
# ---------------------------------------------------------------------------

def _save(settings, slug="demo"):
    from zjnote.survey import outline_store as OS
    return OS.save(settings, slug=slug, title="T", outline={"groups": []}, valid=True,
                   problems=[], papers=1)


def test_outline_store_same_second_keeps_two_snapshots(settings):
    """修好前：同一秒第二次 save 覆盖第一份（目录里只有 1 个 json）。
    修好后：两份都在，且路径不同。"""
    from zjnote.survey import outline_store as OS
    a = _save(settings)
    b = _save(settings)
    assert a["path"] != b["path"]
    files = sorted((OS.outlines_dir(settings) / "demo").glob("*.json"))
    assert len(files) == 2, [f.name for f in files]


def test_outline_snapshot_names_are_time_ordered(settings):
    """名字必须保持"字典序 = 时间序"（下游按文件名取 latest）。"""
    from zjnote.survey import outline_store as OS
    paths = [_save(settings)["path"] for _ in range(3)]
    names = [p.rsplit("/", 1)[-1] for p in paths]
    assert names == sorted(names), names


def test_outline_latest_is_the_last_saved(settings):
    from zjnote.survey import outline_store as OS
    first = _save(settings)
    second = _save(settings)
    got = OS.get(settings, "demo")
    assert got is not None
    assert got.get("path") == second["path"], (got.get("path"), first["path"], second["path"])


# ---------------------------------------------------------------------------
# F-03 `llm/prompts.py` 用 isupper() 抓模板 → 把 PROMPT_VERSION 也抓进去
# ---------------------------------------------------------------------------

def test_prompt_templates_exclude_version_constant():
    """修好前：`get("PROMPT_VERSION")` 静默返回版本号字符串（拼错模板名不报错）。"""
    from zjnote.llm import prompts as P
    assert "PROMPT_VERSION" not in P._TEMPLATES
    assert {"TRANSLATE", "ASK_SYSTEM", "ASK_USER", "QUERY_REWRITE", "TLDR"} <= set(P._TEMPLATES)


@pytest.mark.parametrize("name,ver", [
    ("TRANSLATE", "2026-12-08.1+42edfd7a"),   # v1.47.0 B3-02：统一首现解释括号约定
    ("ASK_SYSTEM", "2026-12-08.1+b63725f0"),
    ("QUERY_REWRITE", "2026-12-08.1+9eb868b3"),
])
def test_prompt_versions_unchanged(name, ver):
    """模板版本的黄金值（第四十六轮实测）：改一个字都会让缓存键变，必须钉死。

    v1.47.0（B3-02）**有意**改了 `TRANSLATE` 的术语括号约定并升 `PROMPT_VERSION`，
    这里同步更新黄金值（其余两个模板内容未变，只是全局版本号前缀变了）。
    """
    from zjnote.llm import prompts as P
    assert P.version_of(name) == ver


def test_unknown_prompt_still_raises_keyerror():
    from zjnote.llm import prompts as P
    with pytest.raises(KeyError) as ei:
        P.get("PROMPT_VERSION")
    assert "未知提示词模板" in str(ei.value)


# ---------------------------------------------------------------------------
# F-16 `llm/cache.py` 命中时把 `_cached`/`_key` 写进 payload → 污染 Result.raw
# ---------------------------------------------------------------------------

def test_cache_layer_contract_keeps_internal_marks(settings):
    """缓存层的既有契约不能被顺手改掉：`Cache.get()` 仍然带 `_cached`/`_key`。

    为什么单独钉这条：F-16 的修法**不能**是"从缓存层删掉内部键"——那会破坏
    `_cached` 的既有契约（`tests/test_notes_cache_survey.py` 就在断言它）。
    正确修法是只清理 `Result.raw`（下一条测试）。"""
    from zjnote.core import store
    from zjnote.llm.cache import Cache

    conn = store.connect(settings)
    try:
        store.migrate(settings, conn)
        c = Cache(settings, conn)
        payload = {"text": "hello", "usage": {"prompt_tokens": 1, "completion_tokens": 2}}
        c.put("k1", task="ask", profile="fake", model="fake-model", prompt_version="v",
              payload=payload)
        hit = c.get("k1")
        assert hit is not None and hit.get("text") == "hello"
        assert hit.get("_cached") is True and hit.get("_key") == "k1"
        assert hit.get("usage") == payload["usage"]
    finally:
        conn.close()


def test_result_raw_is_clean_on_cache_hit(settings, monkeypatch):
    """端到端：第一次真调用写缓存，第二次命中；命中时 `Result.raw` 只含上游 payload。"""
    from zjnote.llm import client as CL

    def fake_request(self, profile, model, messages, *, thinking, temperature, max_tokens,
                     json_mode, timeout, deadline_s=None):
        # 必须是**上游原始响应形状**（chat 自己从 choices 里抽正文），不是内部 Result
        return {"model": model,
                "choices": [{"finish_reason": "stop",
                             "message": {"content": "cached!"}}],
                "usage": {"prompt_tokens": 3, "completion_tokens": 2}}

    monkeypatch.setattr(CL.LLM, "_request", fake_request)
    llm = CL.LLM(settings)
    try:
        first = llm.chat("ask", [{"role": "user", "content": "hi"}], prompt_version="v1")
        second = llm.chat("ask", [{"role": "user", "content": "hi"}], prompt_version="v1")
    finally:
        llm.close()
    assert first.text == "cached!" and first.cached is False
    assert second.text == "cached!" and second.cached is True
    assert "_cached" not in (second.raw or {}) and "_key" not in (second.raw or {}), second.raw
    assert (second.raw or {}).get("usage") == {"prompt_tokens": 3, "completion_tokens": 2}


# ---------------------------------------------------------------------------
# F-06 `llm/client.py` 把亚秒 timeout 吞成 300 s
# ---------------------------------------------------------------------------

def _stall_server() -> tuple[socket.socket, int]:
    srv = socket.socket()
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", 0))
    srv.listen(4)

    def accept_forever():
        while True:
            try:
                conn, _ = srv.accept()
                time.sleep(30)              # 只接受、不回包：模拟"黑洞"上游
                conn.close()
            except OSError:
                return

    threading.Thread(target=accept_forever, daemon=True).start()
    return srv, srv.getsockname()[1]


def _reset_breaker():
    from zjnote.llm.client import breaker_clear
    try:
        breaker_clear()
    except TypeError:
        breaker_clear("fake", "fake-model", "ask")


def test_subsecond_timeout_is_honored(settings):
    _reset_breaker()
    """修好前：`timeout=0.5` 被 `int()` 截成 0 → 落成 300 s（想快速失败反而等 5 分钟）。
    修好后：错误在 ~数秒内出现，且消息里带 timeout=0.5。"""
    from zjnote.llm.client import LLM, LLMError

    srv, port = _stall_server()
    settings.raw.setdefault("providers", {}).setdefault("fake", {})["base_url"] = \
        f"http://127.0.0.1:{port}/v1"
    llm = LLM(settings)
    t0 = time.time()
    try:
        with pytest.raises(LLMError):
            llm.chat("ask", [{"role": "user", "content": "x"}], timeout=0.5, use_cache=False)
    finally:
        llm.close()
        srv.close()
    elapsed = time.time() - t0
    assert elapsed < 15, f"亚秒超时没生效，实际等了 {elapsed:.1f}s"


def test_default_timeout_unchanged(settings, monkeypatch):
    _reset_breaker()
    """默认与显式整数秒的解析结果必须与旧实现一致（180 / 300），防止顺手改默认值。
    口径（旧实现 `int(timeout or 0) or int(route.timeout_s or 0) or 300` 实测）：
      chat() 默认 timeout=180 → 180；显式传 None/0 且路由无 timeout_s → 300。"""
    from zjnote.llm import client as CL

    seen: dict = {}

    def fake_request(self, profile, model, messages, *, thinking, temperature, max_tokens,
                     json_mode, timeout, deadline_s=None):
        seen["timeout"] = timeout
        raise CL.LLMError("stop", status=0)

    monkeypatch.setattr(CL.LLM, "_request", fake_request)
    llm = CL.LLM(settings)
    try:
        with pytest.raises(CL.LLMError):
            llm.chat("ask", [{"role": "user", "content": "x"}], use_cache=False)
    finally:
        llm.close()
    assert seen.get("timeout") == 180, seen

    seen.clear()
    _reset_breaker()
    llm = CL.LLM(settings)
    try:
        with pytest.raises(CL.LLMError):
            llm.chat("ask", [{"role": "user", "content": "x"}], timeout=None, use_cache=False)
    finally:
        llm.close()
    assert seen.get("timeout") == 300, seen


# ---------------------------------------------------------------------------
# F-12 真源 meta.json 原子写（内容逐字节不变，坏输入不留半截）
# ---------------------------------------------------------------------------

def test_atomic_write_json_is_byte_identical_and_cleans_up(tmp_path):
    """原子写不得改变内容：`indent=2,newline=False` 与旧 `write_text(json.dumps(...))` 逐字节相同。"""
    from zjnote.core import files as F
    p = tmp_path / "meta.json"
    obj = {"b": 1, "a": [1, 2], "中文": "值"}
    F.atomic_write_json(p, obj, indent=2, newline=False)
    assert p.read_text(encoding="utf-8") == json.dumps(obj, ensure_ascii=False, indent=2)
    assert not list(tmp_path.glob("*.tmp")), "临时文件必须被 replace 掉"


def test_atomic_write_json_leaves_old_file_on_failure(tmp_path):
    """序列化失败时旧文件必须原样保留（这正是"原子"的意义）。"""
    from zjnote.core import files as F
    p = tmp_path / "meta.json"
    p.write_text('{"old": true}', encoding="utf-8")
    with pytest.raises(TypeError):
        F.atomic_write_json(p, {"bad": object()})
    assert p.read_text(encoding="utf-8") == '{"old": true}'


# ---------------------------------------------------------------------------
# F-04 / F-07 迁移：失败必须全撤（目录 + meta 字节 + 索引）
# ---------------------------------------------------------------------------

def _seed_document(settings, domain, pid, *, pdf_path=None, pdf_on_disk=True):
    """把 conftest 造的文献补上 `documents` 行（conftest 只造文件，不造库行）。"""
    from zjnote.core import store
    pdir = settings.papers_dir / domain / pid
    assert (pdir / "meta.json").is_file(), f"缺 {pdir}/meta.json"
    if not pdf_on_disk:
        for f in pdir.glob("*.pdf"):
            f.unlink()
    row = {"doc_id": f"{domain}/{pid}", "domain": domain, "paper_id": pid,
           "title": "T", "pdf_path": pdf_path if pdf_path is not None
           else (str(pdir / "paper.pdf") if pdf_on_disk else ""),
           "note_path": str(pdir / "note.md")}
    conn = store.connect(settings)
    try:
        cols = ", ".join(row)
        conn.execute(f"insert or replace into documents ({cols}) values "
                     f"({', '.join('?' * len(row))})", tuple(row.values()))
        conn.commit()
    finally:
        conn.close()
    return pdir


def test_move_paper_success_is_consistent(settings):
    """成功路径：目录 / meta / 索引三处一致（与基线行为相同）。"""
    from zjnote.core import store
    from zjnote.ingest import relocate as rel
    old = "optical-interconnect/2024-chen-cpo-engine"
    _seed_document(settings, "optical-interconnect", "2024-chen-cpo-engine")
    res = rel.move_paper(settings, old, "model-perf")
    assert res["ok"] and res["moved"], res
    assert res["doc_id"] == "model-perf/2024-chen-cpo-engine"
    dst = settings.papers_dir / "model-perf" / "2024-chen-cpo-engine"
    assert dst.is_dir() and json.loads((dst / "meta.json").read_text())["domain"] == "model-perf"
    conn = store.connect(settings)
    try:
        assert conn.execute("select count(*) n from documents where doc_id=?", (old,)).fetchone()["n"] == 0
        assert conn.execute("select count(*) n from documents where doc_id=?",
                            (res["doc_id"],)).fetchone()["n"] == 1
    finally:
        conn.close()


def test_move_paper_postcheck_failure_restores_db(settings, monkeypatch):
    """F-04 的核心：后置校验失败时，**索引也必须撤**（旧实现只撤目录 → DB 指向新 doc_id）。"""
    from zjnote.core import files as F
    from zjnote.core import store
    from zjnote.ingest import relocate as rel

    old = "optical-interconnect/2024-chen-cpo-engine"
    src = _seed_document(settings, "optical-interconnect", "2024-chen-cpo-engine")
    meta_before = (src / "meta.json").read_bytes()
    monkeypatch.setattr(F, "pdf_path", lambda *a, **k: None)
    res = rel.move_paper(settings, old, "model-perf")
    assert res["ok"] is False and res.get("rolled_back") is True, res
    assert src.is_dir() and (src / "meta.json").read_bytes() == meta_before, "meta 未逐字节还原"
    assert not (settings.papers_dir / "model-perf" / "2024-chen-cpo-engine").exists()
    conn = store.connect(settings)
    try:
        assert conn.execute("select count(*) n from documents where doc_id=?", (old,)).fetchone()["n"] == 1
        row = conn.execute("select domain from documents where doc_id=?", (old,)).fetchone()
        assert row["domain"] == "optical-interconnect"
        assert conn.execute("select count(*) n from documents where doc_id=?",
                            ("model-perf/2024-chen-cpo-engine",)).fetchone()["n"] == 0
    finally:
        conn.close()


def test_move_paper_allows_doc_without_pdf(settings):
    """F-07：只有元数据+笔记的文献也能跨方向搬（旧实现必失败并回滚）。"""
    from zjnote.ingest import relocate as rel
    old = "model-perf/2025-wang-moe-routing"
    _seed_document(settings, "model-perf", "2025-wang-moe-routing", pdf_path="", pdf_on_disk=False)
    res = rel.move_paper(settings, old, "optical-interconnect")
    assert res["ok"] and res["moved"], res
    assert (settings.papers_dir / "optical-interconnect" / "2025-wang-moe-routing" / "meta.json").is_file()


def test_move_paper_rejects_declared_missing_pdf(settings):
    """F-07 的另一面：声明了 pdf 但文件不在 → 仍判失败，且**全撤**。"""
    from zjnote.core import store
    from zjnote.ingest import relocate as rel
    old = "model-perf/2025-wang-moe-routing"
    src = _seed_document(settings, "model-perf", "2025-wang-moe-routing",
                         pdf_path="/nonexistent/paper.pdf", pdf_on_disk=False)
    res = rel.move_paper(settings, old, "optical-interconnect")
    assert res["ok"] is False and res.get("rolled_back") is True, res
    assert src.is_dir()
    conn = store.connect(settings)
    try:
        assert conn.execute("select count(*) n from documents where doc_id=?", (old,)).fetchone()["n"] == 1
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# F-14 `survey/runs.py::delete_run` 越界 unlink
# ---------------------------------------------------------------------------

def _insert_run(settings, run_id: str, path: str, *, chosen: int = 0) -> None:
    from zjnote.core import store
    conn = store.connect(settings)
    try:
        conn.execute(
            "insert or replace into survey_runs(run_id, slug, seq, mode, profile, model,"
            " prompt_version, spec_hash, input_fingerprint, status, chosen, pinned, parent_run,"
            " sections_json, metrics_json, problems_json, tokens_in, tokens_out, cost_usd, path,"
            " created_at, doc_ids_json, paper_keys_json)"
            " values(?,?,0,'full','','','','','','ok',?,0,NULL,'{}','{}','[]',0,0,0,?,?, '[]','[]')",
            (run_id, "demo", chosen, path, "2026-01-01T00:00:00"))
        conn.commit()
    finally:
        conn.close()


def test_delete_run_refuses_path_outside_library(settings, tmp_path):
    """F-14：DB 里的 path 指向库外时，拒绝删除且不动文件（迁库/复制 DB 后的真实风险）。"""
    from zjnote.survey import runs as R
    outside = tmp_path / "outside.md"
    outside.write_text("# 库外文件", encoding="utf-8")
    _insert_run(settings, "r-outside", str(outside))
    res = R.delete_run(settings, "r-outside", force=True)
    assert res["ok"] is False and res.get("refused") is True, res
    assert outside.is_file(), "库外文件被删了"


def test_delete_run_removes_inside_path(settings):
    """正常路径不变：库内版本文件照旧删除，DB 行也删掉。"""
    from zjnote.core import store
    from zjnote.survey import runs as R
    md = settings.notes_dir / "surveys" / "demo-run.md"
    md.parent.mkdir(parents=True, exist_ok=True)
    md.write_text("# 版本", encoding="utf-8")
    _insert_run(settings, "r-inside", str(md))
    res = R.delete_run(settings, "r-inside", force=True)
    assert res.get("ok") is True, res
    assert not md.exists()
    conn = store.connect(settings)
    try:
        assert conn.execute("select count(*) n from survey_runs where run_id=?",
                            ("r-inside",)).fetchone()["n"] == 0
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# F-02 熔断命中必须落 llm_calls（可观测性）
# ---------------------------------------------------------------------------

def _llm_calls(settings) -> list[dict]:
    from zjnote.core import store
    conn = store.connect(settings)
    try:
        return [dict(r) for r in conn.execute(
            "select task, ok, tokens_in, tokens_out, error from llm_calls order by call_id").fetchall()]
    finally:
        conn.close()


def test_breaker_rejection_is_recorded(settings, monkeypatch):
    """熔断拒绝也是"一次失败的调用"：必须留一行零 token 的 `llm_calls`，且不再打上游。"""
    from zjnote.llm import client as CL

    _reset_breaker()
    calls = {"n": 0}

    def fake_request(self, profile, model, messages, *, thinking, temperature, max_tokens,
                     json_mode, timeout, deadline_s=None):
        calls["n"] += 1
        raise CL.LLMError("HTTP 0: TimeoutError: timed out", status=0)

    monkeypatch.setattr(CL.LLM, "_request", fake_request)
    llm = CL.LLM(settings)
    try:
        with pytest.raises(CL.LLMError):
            llm.chat("ask", [{"role": "user", "content": "x"}], use_cache=False)
        first = _llm_calls(settings)
        assert len(first) == 1 and first[0]["ok"] == 0, first
        with pytest.raises(CL.LLMError) as ei:
            llm.chat("ask", [{"role": "user", "content": "x"}], use_cache=False)
        assert "冷却期" in str(ei.value)
    finally:
        llm.close()
    rows = _llm_calls(settings)
    assert len(rows) == 2, rows
    assert rows[1]["error"].startswith("breaker:"), rows[1]
    assert rows[1]["tokens_in"] == 0 and rows[1]["tokens_out"] == 0
    assert calls["n"] == 1, "熔断命中不应再打上游"
    _reset_breaker()


# ---------------------------------------------------------------------------
# F-18 熔断按库根隔离
# ---------------------------------------------------------------------------

def test_breaker_is_scoped_per_library(settings, tmp_path, monkeypatch):
    """A 库熔断不影响 B 库（旧实现是进程级全局键）。"""
    from zjnote.llm import client as CL
    from zjnote.config import load_settings

    _reset_breaker()
    CL.breaker_record("fake", "fake-model", "ask", "unit-test")
    root_b = tmp_path / "libB"
    (root_b / "papers").mkdir(parents=True)
    (root_b / "data").mkdir(parents=True)
    monkeypatch.setenv("ZJNOTE_HOME", str(root_b))
    try:
        CL.breaker_check("fake", "fake-model", "ask")      # B 库不该被 A 库的熔断挡住
    finally:
        monkeypatch.undo()
    monkeypatch.setenv("ZJNOTE_HOME", str(settings.library_root))
    with pytest.raises(CL.LLMError):
        CL.breaker_check("fake", "fake-model", "ask")      # A 库自己仍被挡
    _reset_breaker()


# ---------------------------------------------------------------------------
# F-09 惰性模型客户端
# ---------------------------------------------------------------------------

def test_lazy_llm_does_not_construct_until_used(settings, monkeypatch):
    from zjnote.llm.client import LazyLLM, LLM
    monkeypatch.delenv("FAKE_KEY", raising=False)          # 没有密钥
    lazy = LazyLLM(settings)
    assert lazy.created is False                           # 关键：还没构造
    with pytest.raises(Exception):
        lazy.chat("ask", [{"role": "user", "content": "x"}])   # 真用到才炸（ProviderError）
    assert lazy.created is False or isinstance(lazy._real, LLM)


def test_compare_use_llm_false_works_without_key(settings, monkeypatch):
    """F-09 的靶心：`use_llm=False` 的"纯逻辑"路径在没有密钥时也必须能跑。

    做法：删掉密钥环境变量 + 把 `compile_slice` 打成桩（它才是真正需要模型的那一步），
    只验证 `generate_candidates` **不会因为"没有密钥"而在入口就抛 ProviderError**。
    """
    from zjnote.survey import compare as C
    from zjnote.survey import compile as K

    monkeypatch.delenv("FAKE_KEY", raising=False)

    def fake_compile(s, sl, llm=None, *, use_llm=True, **kw):
        return K.CompileResult(slug=sl["slug"], title=sl["title"], markdown="# 骨架\n",
                               sections={"intro": "骨架"}, info={"llm_intro": False},
                               problems=[], allowed=[])

    monkeypatch.setattr(K, "compile_slice", fake_compile)
    sl = {"slug": "demo", "title": "Demo Slice", "key": "", "domain": "",
          "papers": [{"ckey": "k1", "doc_id": "model-perf/2025-wang-moe-routing",
                      "domain": "model-perf", "id": "2025-wang-moe-routing",
                      "note": "", "added": "2026-01-01", "title": "T", "year": "2025"}]}
    out = C.generate_candidates(settings, sl, n=1, use_llm=False)
    assert out and isinstance(out, list) and out[0], out
    assert not any("ProviderError" in json.dumps(x, ensure_ascii=False) for x in out), out


# ---------------------------------------------------------------------------
# F-17 models 为 list + json_mode 400 降级重试
# ---------------------------------------------------------------------------

def test_model_names_supports_list_and_dict(settings):
    from zjnote.llm import providers as PV
    settings.raw.setdefault("providers", {}).setdefault("fake", {})["models"] = {
        "a": {"json": True}, "b": {}}
    assert PV.model_names(settings, "fake") == ["a", "b"]
    settings.raw["providers"]["fake"]["models"] = ["m1", " m2 ", ""]
    assert PV.model_names(settings, "fake") == ["m1", "m2"]
    assert PV.model_caps(settings, "fake", "m1") == {}


def test_json_mode_degrades_on_400_response_format(settings, monkeypatch):
    """上游明确说"不认识 response_format"时，去掉 json 模式重试一次并成功。"""
    from zjnote.llm import client as CL

    _reset_breaker()
    seen: list[bool] = []

    def fake_request(self, profile, model, messages, *, thinking, temperature, max_tokens,
                     json_mode, timeout, deadline_s=None):
        seen.append(bool(json_mode))
        if json_mode:
            raise CL.LLMError("HTTP 400: bad request", status=400,
                              body='{"error":{"message":"response_format is not supported"}}')
        return {"model": model, "choices": [{"finish_reason": "stop",
                                             "message": {"content": "ok"}}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1}}

    monkeypatch.setattr(CL.LLM, "_request", fake_request)
    llm = CL.LLM(settings)
    try:
        res = llm.chat("ask", [{"role": "user", "content": "x"}], json_mode=True, use_cache=False)
    finally:
        llm.close()
    assert res.text == "ok"
    assert seen == [True, False], seen
    _reset_breaker()


def test_other_400_does_not_retry(settings, monkeypatch):
    """其它 400（例如模型名写错）不许重试 —— 那是配置问题，重试只会加倍等待。"""
    from zjnote.llm import client as CL

    _reset_breaker()
    seen: list[bool] = []

    def fake_request(self, profile, model, messages, *, thinking, temperature, max_tokens,
                     json_mode, timeout, deadline_s=None):
        seen.append(bool(json_mode))
        raise CL.LLMError("HTTP 400: model not found", status=400,
                          body='{"error":{"message":"model not found"}}')

    monkeypatch.setattr(CL.LLM, "_request", fake_request)
    llm = CL.LLM(settings)
    try:
        with pytest.raises(CL.LLMError):
            llm.chat("ask", [{"role": "user", "content": "x"}], json_mode=True, use_cache=False)
    finally:
        llm.close()
    assert seen == [True], seen
    _reset_breaker()


# ---------------------------------------------------------------------------
# F-01 无 PyYAML 时的兜底解析（必须与 yaml.safe_load 逐字段相等）
# ---------------------------------------------------------------------------

def _taxo_text() -> str:
    from pathlib import Path as _P
    return (_P(__file__).resolve().parent.parent / "zjnote" / "data" / "taxonomy.yaml") \
        .read_text(encoding="utf-8")


def test_mini_parse_equals_yaml_on_real_taxonomy():
    """真实 112 KB taxonomy.yaml：兜底解析结果必须与 yaml.safe_load **逐字段相等**。"""
    import yaml
    from zjnote.ingest import taxonomy as T
    text = _taxo_text()
    assert T._mini_parse(text) == yaml.safe_load(text)


def test_mini_parse_edge_cases():
    """注释 / 引号键 / 空列表 / 跨行 flow 列表 / 带 # 的引号值。"""
    from zjnote.ingest import taxonomy as T
    text = (
        "# 头注释\n"
        "version: 2\n"
        "legacy_domains:\n"
        "  old-perf: ml.efficiency\n"
        '  "待分类": unclassified\n'
        "default_topic: unclassified\n"
        "low_confidence_threshold: 0.55   # 行尾注释\n"
        "disciplines:\n"
        "  - slug: d1\n"
        "    name: 门类一\n"
        "    keywords: []\n"
        "    fields:\n"
        "      - slug: f1\n"
        "        name: 一级\n"
        "        keywords: [a, 'b c', \"d#e\"]\n"
        "        topics:\n"
        "          - slug: t1\n"
        "            name: 方向\n"
        "            keywords: [k1, k2,\n"
        "                       k3, 中文词]\n"
    )
    got = T._mini_parse(text)
    assert got["version"] == 2 and got["low_confidence_threshold"] == 0.55
    assert got["legacy_domains"] == {"old-perf": "ml.efficiency", "待分类": "unclassified"}
    d = got["disciplines"][0]
    assert d["slug"] == "d1" and d["keywords"] == []
    f = d["fields"][0]
    assert f["keywords"] == ["a", "b c", "d#e"]
    assert f["topics"][0]["keywords"] == ["k1", "k2", "k3", "中文词"]


def test_load_without_yaml_gives_full_tree(monkeypatch):
    """`sys.modules['yaml']=None`（模拟没装 PyYAML）时，load() 必须给出完整的树。

    修好前：`_mini_parse` 在 `None.strip()` 上 AttributeError —— 直接崩。"""
    import sys
    from zjnote.ingest import taxonomy as T
    monkeypatch.setitem(sys.modules, "yaml", None)
    T.load.cache_clear()
    try:
        tree = T.load()
        assert len(tree["disciplines"]) >= 14
        topics = [t for d in tree["disciplines"] for f in (d.get("fields") or [])
                  for t in (f.get("topics") or [])]
        assert len(topics) >= 110
        assert all(t.get("keywords") for t in topics if t["slug"] != "unclassified")
    finally:
        T.load.cache_clear()


def test_classify_without_yaml_matches_with_yaml(monkeypatch):
    """无 yaml 的兜底解析必须得出**同样的分类**（否则等于静默降级）。"""
    import sys
    from zjnote.ingest import taxonomy as T
    titles = ["Co-packaged optics for 1.6T optical interconnects",
              "Efficient Serving of Large Language Models with Paged Attention",
              "Load-Balanced MoE Routing for LLM Serving"]
    T.load.cache_clear()
    with_yaml = [(T.classify(title=x)["topic"], T.classify(title=x)["confidence"]) for x in titles]
    monkeypatch.setitem(sys.modules, "yaml", None)
    T.load.cache_clear()
    try:
        without = [(T.classify(title=x)["topic"], T.classify(title=x)["confidence"])
                   for x in titles]
    finally:
        T.load.cache_clear()
    assert without == with_yaml, (without, with_yaml)


# ---------------------------------------------------------------------------
# F-08 短词跨词误命中：默认不变 + explain 可诊断 + 严格模式可选
# ---------------------------------------------------------------------------

def test_classify_default_unchanged_for_known_false_positive():
    """黄金值（第四十六轮实测）：默认口径下 `Database indexing` 仍落 `me.battery` 0.476。

    这条**故意锁住旧行为**：F-08 的修法是"可诊断 + 可开关"，不是"偷偷改分类"。"""
    from zjnote.ingest import taxonomy as T
    r = T.classify(title="Database indexing")
    assert r["topic"] == "me.battery" and abs(float(r["confidence"]) - 0.476) < 1e-6, r


def test_explain_flags_crossed_short_keyword():
    from zjnote.ingest import taxonomy as T
    r = T.classify(title="Database indexing", explain=True)
    hits = [e for e in r["explain"] if e.get("crossed")]
    assert any(e["kw"] == "sei" for e in hits), r["explain"][:5]
    assert any("sei" in w for w in r["warnings"]), r["warnings"]
    assert r["strict"] is False


def test_explain_keys_absent_by_default():
    """默认返回**不得**多出 explain/warnings 键（否则 S2 快照 1460 篇会集体变化）。"""
    from zjnote.ingest import taxonomy as T
    r = T.classify(title="Database indexing")
    assert "explain" not in r and "warnings" not in r and "strict" not in r


def test_strict_mode_fixes_short_keyword_false_positive(monkeypatch):
    """开严格模式后，`sei` 不再跨词命中 → 不再被误分到 `me.battery`。"""
    from zjnote.ingest import taxonomy as T
    monkeypatch.setenv("ZJNOTE_CLASSIFY_STRICT", "1")
    r = T.classify(title="Database indexing")
    assert r["topic"] != "me.battery", r
    assert r["topic"] == "db.query", r


def test_strict_mode_default_off(monkeypatch):
    from zjnote.ingest import taxonomy as T
    monkeypatch.delenv("ZJNOTE_CLASSIFY_STRICT", raising=False)
    assert T._strict_on() is False
    monkeypatch.setenv("ZJNOTE_CLASSIFY_STRICT", "0")
    assert T._strict_on() is False


def test_ingest_diagnosis_surfaces_tax_warnings(settings):
    """分类器的"疑似误判"要出现在入库诊断里（软缺陷，不翻 ok=False）。"""
    from zjnote.ingest import import_ as I
    meta = {"title": "A Reasonable Title For Testing", "authors": ["A B"],
            "tax": {"warnings": ["关键词 'sei' 疑似跨词误命中"]}}
    diag = I.ingest_diagnosis(meta)
    assert diag["ok"] is True, diag
    assert any("分类提示" in w and "sei" in w for w in diag["soft"]), diag["soft"]


# ---------------------------------------------------------------------------
# F-19 内存登记表下沉到各模块（输出逐字一致）
# ---------------------------------------------------------------------------

_OLD_REGISTRY = [
    ("zjnote.reading.figtruth", "_ROWS_CACHE"), ("zjnote.reading.figtruth", "_INK_CACHE"), ("zjnote.reading.figtruth", "_DRAWS_CACHE"),
    ("zjnote.reading.cropfit", "_CLUSTER_CACHE"), ("zjnote.reading.cropfit", "_PAGE_INK_CACHE"), ("zjnote.reading.figures", "_REGION_CACHE"),
    ("zjnote.reading.figures", "_LLM_GATE"), ("zjnote.reading.layout", "_HEALED"), ("zjnote.reading.translate", "_TERMS_TRIED"),
    ("zjnote.reading.translate", "_REALIGN_CACHE"), ("zjnote.reading.tables", "_PAGE_DATA"), ("zjnote.reading.docterms", "_FIRST_CACHE"),
    ("zjnote.reading.docterms", "_ASYNC_JOBS"), ("zjnote.reading.domainterms", "_CACHE"), ("zjnote.rag.retrieve", "_TITLES_CACHE"),
    ("zjnote.rag.retrieve", "_TITLE_CACHE"), ("zjnote.ingest.import_", "_META_ARXIV_CACHE"), ("zjnote.survey.slices", "_PAPERS_CACHE"),
    ("zjnote.core.memo", "_STORE"), ("zjnote.core.memo", "_COMPUTING"), ("zjnote.api.jobs", "_JOBS"),
    ("zjnote.llm.client", "_BREAKER"), ("zjnote.core.cite", "_CACHE"), ("zjnote.reading.figbind", "_TITLE_CACHE"),
]


def test_meminfo_registry_matches_old_table():
    """F-19：登记表下沉后，**顺序与内容必须与旧硬编码表逐条相同**（S7c 快照就比这个）。"""
    from zjnote.core import meminfo
    assert [(a, b) for a, b, _ in meminfo.registry()] == _OLD_REGISTRY
    assert [c["name"] for c in meminfo.report(deep=False)["caches"]] == \
        [f"{m.split('.')[-1]}.{a}" for m, a in _OLD_REGISTRY]


def test_meminfo_does_not_import_reading_at_import_time():
    """懒导入：只 `import zjnote.core.meminfo` 不应把 reading/rag 拖进来。"""
    import subprocess
    import sys
    code = ("import sys, zjnote.core.meminfo as m;"
            "bad=[x for x in ('zjnote.reading','zjnote.rag','zjnote.survey') if x in sys.modules];"
            "print('BAD' if bad else 'OK', bad)")
    from pathlib import Path as _P
    root = _P(__file__).resolve().parent.parent
    r = subprocess.run([sys.executable, "-c", code], cwd=str(root), capture_output=True, text=True,
                       env={**__import__("os").environ, "PYTHONPATH": f"{root}:{root / '.pylibs'}"})
    assert (r.stdout or "").strip().startswith("OK"), r.stdout + r.stderr


# ---------------------------------------------------------------------------
# D1 arxivmeta 抽出（与 import_ 的转发逐字等价）+ 循环依赖已断
# ---------------------------------------------------------------------------

def test_arxivmeta_matches_import_facade():
    from zjnote.ingest import arxivmeta as A
    from zjnote.ingest import import_ as I
    xml = ('<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>T</title>'
           '<summary>S</summary><author><name>N</name></author>'
           '<published>2024-05-17T00:00:00Z</published></entry></feed>')
    assert A.parse_arxiv_api(xml) == I.parse_arxiv_api(xml)
    html = '<meta name="citation_title" content="X"><meta name="citation_date" content="2023/01/02">'
    assert A.parse_arxiv_abs_html(html) == I.parse_arxiv_abs_html(html)


def test_bibverify_no_longer_imports_import_module():
    """D1 的核心：`bibverify` 不再 import `import_`（否则 labs-bibverify 拆不出去）。"""
    import pathlib
    src = (pathlib.Path(__file__).resolve().parent.parent / "zjnote" / "ingest"
           / "bibverify.py").read_text(encoding="utf-8")
    assert "from zjnote.ingest.import_" not in src
    assert "zjnote.ingest.arxivmeta" in src


# ---------------------------------------------------------------------------
# F-21 / F-22 / F-23 / F-27（recommend / config）
# ---------------------------------------------------------------------------

def test_f21_openalex_broaden_branch_actually_works(monkeypatch):
    """F-21：0 命中且门槛 >20 时，放宽分支必须真的重查一次（旧代码 `items` 未定义 → NameError）。"""
    from zjnote.recommend import classics as C

    calls: list[str] = []

    def fake_http(url, timeout=30, *, tries=2):
        calls.append(url)
        if "cited_by_count%3A%3E50" in url or "cited_by_count:>50" in url:
            return {"meta": {"count": 0}, "results": []}
        return {"meta": {"count": 1}, "results": [{
            "id": "https://openalex.org/W1", "title": "A Relaxed Threshold Classic",
            "publication_year": 2019, "cited_by_count": 42,
            "doi": "https://doi.org/10.48550/arxiv.1901.00001", "type": "article",
            "primary_location": {"source": {"display_name": "V"}}, "locations": []}]}

    monkeypatch.setattr(C, "_http_json", fake_http)
    out, hits = C.search_openalex("some query", min_cites=50, per_page=5)
    assert len(calls) == 2, calls
    assert out and out[0]["title"] == "A Relaxed Threshold Classic"
    assert out[0]["_min_cites_used"] == 20, out[0]


def test_f22_arxiv_api_is_https():
    from zjnote.recommend import fetch
    assert fetch.ARXIV_API.startswith("https://"), fetch.ARXIV_API


def test_f23_evidence_source_reflects_real_source():
    from zjnote.recommend import classics as C
    assert C._source_label("live") == "OpenAlex"
    assert C._source_label("cache") == "OpenAlex(cache)"
    assert C._source_label("anchor") == "anchor_list"
    assert C._source_label("") == "unknown"


def test_f27_defaults_are_deep_copied(tmp_path):
    """F-27：改一份 settings 的 raw 不能污染模块级默认值（也不能串到新实例）。"""
    import copy
    from zjnote import config as CF
    before = copy.deepcopy(CF.DEFAULT_RECOMMEND)
    s1 = CF.load_settings(tmp_path / "a")
    s1.raw.setdefault("recommend", {}).setdefault("probe", {})["x"] = 1
    s2 = CF.load_settings(tmp_path / "b")
    assert CF.DEFAULT_RECOMMEND == before
    assert "probe" not in (s2.raw.get("recommend") or {})


# ---------------------------------------------------------------------------
# 补充：把这几条"改到但还没被测到"的行为钉住（第四十七轮收尾，凑齐 520）
# ---------------------------------------------------------------------------

def test_strict_mode_does_not_affect_cjk_keywords(monkeypatch):
    """严格模式只治 ASCII 短词；中文关键词本来就没有"词边界"，必须照旧命中。"""
    from zjnote.ingest import taxonomy as T
    monkeypatch.setenv("ZJNOTE_CLASSIFY_STRICT", "1")
    on = T.classify(title="共封装光学与硅光引擎")
    monkeypatch.delenv("ZJNOTE_CLASSIFY_STRICT")
    off = T.classify(title="共封装光学与硅光引擎")
    assert on["topic"] == off["topic"] and on["confidence"] == off["confidence"], (on, off)


def test_explain_marks_whole_word_hit_as_not_crossed():
    """整词命中（`LLM` 在标题里是独立词）不应被报成"跨词误命中"。"""
    from zjnote.ingest import taxonomy as T
    r = T.classify(title="PagedAttention for LLM Serving", explain=True)
    assert r["warnings"] == [], r["warnings"]


def test_atomic_write_json_indent1_newline_matches_old_bytes(tmp_path):
    """relocate 的 meta 写盘路径：indent=1 + 末尾换行必须与旧 `write_text(... + "\\n")` 字节相同。"""
    from zjnote.core import files as F
    p = tmp_path / "meta.json"
    obj = {"domain": "ml.serving", "title": "T"}
    F.atomic_write_json(p, obj, indent=1, newline=True)
    assert p.read_text(encoding="utf-8") == json.dumps(obj, ensure_ascii=False, indent=1) + "\n"


def test_budget_call_count_excludes_breaker_rows(settings):
    """F-02 的副作用防线：熔断行落库，但**不计入** `today_calls`（成本页语义不变）。"""
    from zjnote.core import store
    from zjnote.llm import budget
    conn = store.connect(settings)
    try:
        store.migrate(settings, conn)
        budget.record(conn, task="ask", profile="fake", model="m", cached=False, ok=False,
                      latency_ms=0, tokens_in=0, tokens_out=0, error="breaker: 冷却期")
        budget.record(conn, task="ask", profile="fake", model="m", cached=False, ok=True,
                      latency_ms=10, tokens_in=3, tokens_out=2)
        u = budget.used(conn)
        assert u["today_calls"] == 1, u
        assert u["today_tokens"] == 5
    finally:
        conn.close()


def test_lazy_llm_constructs_once_and_reuses(settings, monkeypatch):
    from zjnote.llm.client import LazyLLM
    lazy = LazyLLM(settings)
    first = lazy._get()
    assert lazy.created is True and lazy._get() is first
    lazy.close()
    assert lazy.created is False


def test_model_names_empty_for_unknown_provider(settings):
    from zjnote.llm import providers as PV
    assert PV.model_names(settings, "nope") == []
    assert PV.model_caps(settings, "nope", "x") == {}


def test_outline_store_keeps_source_field(settings):
    """快照里的 `source`（llm/user）是既定契约：用户手改过的大纲不能被当成模型生成。"""
    from zjnote.survey import outline_store as OS
    r = OS.save(settings, slug="demo2", title="T", outline={"groups": []}, valid=True,
                problems=[], papers=1, source="user")
    assert r["source"] == "user"
    assert OS._source_of(r["path"]) == "user"


def test_meminfo_register_caches_is_idempotent():
    from zjnote.core import meminfo
    entry = ("zjnote.test.fake", "_CACHE", "测试用假缓存")
    before = len(meminfo.registry())
    meminfo.register_caches([entry])
    meminfo.register_caches([entry])
    now = meminfo.registry()
    assert len(now) == before + 1 and now[-1] == entry
