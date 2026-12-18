"""第五十一轮 B3-03 / MC05-H6：**术语顺序不变量 + stale 自动补译**。

契约（要钉死的四条）：
1. **顺序**：所有"全篇翻译"入口在翻译**之前**确保术语表（`docterms.ensure_build_wait`
   同步等待，超时/失败降级）。顺序 = 建表 → 翻译（`terms_wait=True`）。
   正常路径（表已就绪）**翻译调用数与输出逐字节不变**（正优化）。
2. **失败不阻断**：建表失败时翻译继续，页侧车 `terms_pending=True` 可见；
   表就绪后 `docterms.retranslate_stale()` 补译 → `explain_ver=1`、`terms_pending=False`。
3. **stale 判据**：`terms_pending` / `terms_sig` 不符 / `explain_ver` 缺失 / `explain_ver=0`
   （补满 `STALE_MAX_ATTEMPTS` 次后转"需人工"、不再无限重译）；中文页（`lang_skip=zh`）永不列入。
4. **CLI**：`translate stale` 默认 **dry-run（零字节写出）**，`--apply` 才重译且**先落审计**
   （`data/audit/translate-stale-*.jsonl`，before/after），只碰目标文档的 stale 页。

全部离线：不联网、不调真模型（`RecLLM`）、不写真实库（`settings` fixture 是 tmp 库）。
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

import pytest

DOC = "optical-interconnect/2024-chen-cpo-engine"          # 第 0 篇（tmp 库 fixture）
DOC2 = "model-perf/2025-wang-moe-routing"                 # 第 1 篇（同一 tmp 库）

DOC_TERMS = {
    "GPU": {"zh": "图形处理器", "note": "并行计算芯片"},
    "LLM": {"zh": "大语言模型", "note": "生成式模型"},
}


# ---------------------------------------------------------------------------
# 假版面：3 页；GPU/LLM 的首现都在 p1（决定 explain 指令落点）
# ---------------------------------------------------------------------------

def _sent(i: int, text: str, line: int) -> dict:
    return {"i": i, "text": text, "from": 0, "to": len(text),
            "line_from": line, "line_to": line, "rects": [[0, 0, 1, 1]]}


def _block(bid: str, role: str, text: str, *, line: int) -> dict:
    parts = [x for x in re.split(r"(?<=[.!?])\s+", text.strip()) if x.strip()]
    return {"block_id": bid, "role": role, "text": text, "raw": text,
            "line_from": line, "line_to": line, "char_start": 0, "char_end": len(text),
            "rect": [0, 0, 1, 1], "sentences": [_sent(k, p, line)
                                                for k, p in enumerate(parts)]}


def _page_blocks(page: int) -> dict:
    if page == 1:
        blocks = [
            _block("b0", "title", "GPU Scheduling for LLM Serving Systems", line=0),
            _block("b1", "body",
                   "The GPU is the substrate for training. It is widely used today.",
                   line=1),
            _block("b2", "body",
                   "An LLM serves the request. The model is memory bound here.", line=2),
        ]
    elif page == 2:
        blocks = [_block("b0", "body",
                         "Second page body paragraph. It has two sentences.", line=0)]
    else:
        blocks = [_block("b0", "body",
                         "Third page body paragraph. It also has two sentences.", line=0)]
    return {"blocks": blocks, "width": 612, "height": 792, "pages": 3,
            "columns": None, "lv": 26}


def _fake_layout(monkeypatch):
    from zjnote.reading import layout as L

    def _pb(_settings, _doc_id, page, *a, **kw):
        return _page_blocks(int(page))

    monkeypatch.setattr(L, "page_blocks", _pb)


# ---------------------------------------------------------------------------
# 假模型
# ---------------------------------------------------------------------------

class _R:
    cached = False
    model = "fake"
    tokens_out = 5
    profile = "fake"
    latency_ms = 1
    reasoning_tokens = 0

    def __init__(self, text: str = ""):
        self.text = text
        self.usage = {"prompt_tokens": 10, "completion_tokens": 5}
        self.tokens_in = 10
        self.tokens_out = 5
        self.cost_usd = 0.0001
        self.key = "k"


class RecLLM:
    """记录每次调用（kind/prompt）：`build`=术语建模，`translate_json`/`translate`=整页翻译。

    `fail_build=True` 模拟"建表失败"（网络抖动/供应商宕机）：翻译必须继续（红线：不阻断）。
    """

    def __init__(self, *args, fail_build: bool = False, **kwargs):
        # `*args`：CLI/产品路径按 `LLM(settings)` 构造（本类被 monkeypatch 成那个名字）
        self.calls: list[dict] = []
        self.fail_build = fail_build
        self.conn = None

    def _record(self, kind: str, prompt: str) -> None:
        self.calls.append({"kind": kind, "prompt": prompt})

    def chat(self, task, messages, **kw):
        prompt = messages[0]["content"] if messages else ""
        if "术语管理员" in prompt:
            self._record("build", prompt)
            if self.fail_build:
                raise RuntimeError("injected build failure（模拟网络抖动）")
            return _R(json.dumps(
                {"terms": [{"en": k, "zh": v["zh"], "note": v["note"]}
                           for k, v in DOC_TERMS.items()]}, ensure_ascii=False))
        self._record("translate", prompt)
        return _R("中文译文")

    def chat_json(self, task, messages, **kw):
        prompt = messages[0]["content"] if messages else ""
        self._record("translate_json", prompt)
        section = prompt.split("<原文>")[-1].split("</原文>")[0]
        parts = re.split(r"^\[(\d+)\] ", section, flags=re.M)
        texts = [parts[i + 1].strip() for i in range(1, len(parts), 2)]
        return {"s": [f"译{k}：" + t for k, t in enumerate(texts)]}, _R("json")

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()

    # 记录型断言辅助
    def kinds(self) -> list[str]:
        return [c["kind"] for c in self.calls]

    def translate_prompts(self) -> list[str]:
        return sorted(c["prompt"] for c in self.calls if c["kind"] != "build")


# ---------------------------------------------------------------------------
# 工具
# ---------------------------------------------------------------------------

def _write_doc_terms(settings, doc_id: str = DOC, terms: dict | None = None) -> Path:
    """直接落一份合法文档术语表（`docterms.load` 只认自己的 prompt_version）。"""
    from zjnote.reading import docterms as dt
    safe = doc_id.replace("/", "__")
    p = Path(settings.data_dir) / "glossary" / f"{safe}.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"doc_id": doc_id, "terms": terms or DOC_TERMS,
                             "prompt_version": dt.PROMPT_VERSION,
                             "at": "2026-12-08T00:00:00"}, ensure_ascii=False),
                 encoding="utf-8")
    return p


def _sidecar(settings, doc_id: str, page: int) -> dict:
    from zjnote.reading import translate as tr
    p = tr.sidecar_path(settings, doc_id, page)
    return json.loads(p.read_text(encoding="utf-8"))


def _write_sidecar_raw(settings, doc_id: str, page: int, **fields) -> None:
    """写一份"指定字段"的侧车（模拟历史/异常侧车）。"""
    from zjnote.reading import translate as tr
    payload = {"doc_id": doc_id, "page": page, "target": "zh", "source": "en",
               "blocks": [{"block_id": "b0", "source": "Some source text.",
                           "target": "某译文", "skipped": False, "skip_reason": None}],
               "stats": {"blocks": 1, "translated": 1, "cached": 0, "failed": 0},
               "explain_ver": 1, "terms_sig": "", "terms_pending": False}
    payload.update(fields)
    tr.write_sidecar(settings, doc_id, page, payload)


def _tree_snapshot(root: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for f in sorted(Path(root).rglob("*")):
        if f.is_file():
            out[str(f.relative_to(root))] = hashlib.sha256(f.read_bytes()).hexdigest()
    return out


def _sidecar_hashes(settings, doc_id: str) -> dict[int, str]:
    from zjnote.reading import translate as tr
    out: dict[int, str] = {}
    root = tr.sidecar_path(settings, doc_id, 1).parent
    for f in root.glob("p*.json"):
        out[int(f.stem.lstrip("p"))] = hashlib.sha256(f.read_bytes()).hexdigest()
    return out


@pytest.fixture(autouse=True)
def _fresh_term_caches(monkeypatch):
    """清进程级缓存：后台任务表 / 首现扫描 / 术语失败计数（避免测试间顺序依赖）。"""
    from zjnote.reading import docterms as dt
    from zjnote.reading import translate as tr
    monkeypatch.setattr(dt, "_ASYNC_JOBS", {}, raising=False)
    dt._FIRST_CACHE.clear()
    tr._TERMS_TRIED.clear()
    tr._TERMS_FAILS.clear()
    tr._DOC_LANG_CACHE.clear()
    yield
    dt._FIRST_CACHE.clear()
    tr._TERMS_TRIED.clear()
    tr._TERMS_FAILS.clear()
    tr._DOC_LANG_CACHE.clear()


# ---------------------------------------------------------------------------
# ① 顺序不变量：全新整篇翻译 —— 先建表，再翻译；每页 explain_ver=1、无 terms_pending
# ---------------------------------------------------------------------------
def test_fresh_doc_translation_builds_terms_before_translating(settings, monkeypatch):
    from zjnote.ingest import import_ as imp
    from zjnote.reading import docterms as dt

    _fake_layout(monkeypatch)
    fake = RecLLM()
    r = imp.translate_all_pages(settings, DOC, llm=fake, target="zh",
                                make_llm=lambda: RecLLM())

    assert r["terms_status"] == "built", r
    assert r["translated_pages"] == 3, r
    assert r["stale_pages"] == 0 and r["retranslated"] == 0, r     # 正常路径无额外补译
    assert r["failed_pages"] == []

    kinds = fake.kinds()
    assert kinds.count("build") == 1, f"术语表应恰好建模 1 次：{kinds}"
    first_build = kinds.index("build")
    first_tr = next(i for i, k in enumerate(kinds) if k != "build")
    assert first_build < first_tr, f"顺序错了：翻译先于建表（{kinds}）"

    cur = dt.sig(settings, DOC)
    assert cur, "术语表指纹不能为空"
    for p in (1, 2, 3):
        d = _sidecar(settings, DOC, p)
        assert d["explain_ver"] == 1, f"p{p} explain_ver={d.get('explain_ver')}"
        assert d["terms_pending"] is False, f"p{p} 不该 terms_pending"
        assert d["terms_sig"] == cur, f"p{p} terms_sig 与当前表不符"
    # 首现解释真的落在含 GPU/LLM 的块上（p1）
    expl = {b["block_id"]: [e["term"] for e in (b.get("explain") or [])]
            for b in _sidecar(settings, DOC, 1)["blocks"] if b.get("explain")}
    assert sorted(t for v in expl.values() for t in v) == ["GPU", "LLM"], expl
    # 篇后自检：没有应补译未补的页
    assert dt.stale_pages(settings, DOC) == []
    assert dt.doc_report(settings, DOC)["stale_detail"] == []


def test_sync_path_real_layout_translates_with_terms(settings, monkeypatch):
    """**全新整篇翻译**（tmp 副本库 + 真版面抽取 + FakeLLM）：顺序不变量在真版面上也成立。

    这是"导入同步路径"的翻译阶段（`import_.translate_all_pages` 是导入/增强/CLI 的
    **同一个**实现）：真 PDF 抽出的版面 → 首现解释落点真实 → 每页 `explain_ver=1`。
    """
    from zjnote.ingest import import_ as imp
    from zjnote.rag import index as idx
    from zjnote.reading import docterms as dt

    idx.index_document(settings, DOC, with_pdf=True)        # 真版面（tmp 库，不动真库）

    class TitleTermLLM(RecLLM):
        """术语表返回标题里真的出现的术语 ⇒ 首现解释可定位。"""

        def chat(self, task, messages, **kw):
            prompt = messages[0]["content"] if messages else ""
            if "术语管理员" in prompt:
                self._record("build", prompt)
                return _R(json.dumps({"terms": [
                    {"en": "Co-Packaged Optics", "zh": "共封装光学",
                     "note": "把光引擎与交换芯片同封装"}]}, ensure_ascii=False))
            return super().chat(task, messages, **kw)

    r = imp.translate_all_pages(settings, DOC, llm=TitleTermLLM(), target="zh")
    assert r["terms_status"] == "built", r
    assert r["total_pages"] >= 1 and r["translated_pages"] >= 1, r
    assert r["stale_pages"] == 0 and r["retranslated"] == 0, r
    cur = dt.sig(settings, DOC)
    assert cur
    for f in sorted((Path(settings.data_dir) / "translations"
                     / DOC.replace("/", "__")).glob("p*.json")):
        d = json.loads(f.read_text(encoding="utf-8"))
        assert d.get("explain_ver") == 1, f"{f.name} explain_ver={d.get('explain_ver')}"
        assert not d.get("terms_pending"), f"{f.name} terms_pending 应为 False"
        assert d.get("terms_sig") == cur, f"{f.name} terms_sig 与当前表不符"
    assert dt.stale_pages(settings, DOC) == []


# ---------------------------------------------------------------------------
# ② 建表失败：翻译继续（不阻断）+ terms_pending 可见 + 表就绪后补译转 1
# ---------------------------------------------------------------------------
def test_build_failure_degrades_then_stale_retranslate_fixes(settings, monkeypatch):
    from zjnote.ingest import import_ as imp
    from zjnote.reading import docterms as dt

    _fake_layout(monkeypatch)
    failing = RecLLM(fail_build=True)
    r = imp.translate_all_pages(settings, DOC, llm=failing, target="zh",
                                make_llm=lambda: RecLLM(fail_build=True))
    # 红线：**不阻断**翻译
    assert r["translated_pages"] == 3, r
    assert r["terms_status"] == "failed", r
    assert r["terms_error"], "建表失败必须有原因（失败可见）"
    for p in (1, 2, 3):
        d = _sidecar(settings, DOC, p)
        assert d["terms_pending"] is True, f"p{p} 应标 terms_pending"
        assert d["explain_ver"] == 0
        assert d["terms_sig"] == ""

    # 表还没建好时：stale 检测返回空（该做的是"先建表"，不是反复裸翻）
    assert dt.stale_pages(settings, DOC) == []

    # 表就绪 → 补译 → explain_ver=1 / terms_pending=False
    _write_doc_terms(settings)
    cur = dt.sig(settings, DOC)
    st = dt.stale_pages(settings, DOC)
    assert [x["page"] for x in st] == [1, 2, 3], st
    assert all("terms_pending" in x["reasons"] for x in st), st
    rr = dt.retranslate_stale(settings, RecLLM(), DOC)
    assert rr["stale"] == 3 and rr["retranslated"] == 3 and rr["failed"] == 0, rr
    assert rr["stale_left"] == 0, rr
    for p in (1, 2, 3):
        d = _sidecar(settings, DOC, p)
        assert d["explain_ver"] == 1, f"p{p} 补译后 explain_ver={d.get('explain_ver')}"
        assert d["terms_pending"] is False
        assert d["terms_sig"] == cur
    assert dt.stale_pages(settings, DOC) == []


def test_enhance_document_reports_terms_fields(settings, monkeypatch):
    """`enhance_document`（两阶段导入的阶段二）返回体带 terms_status/stale_pages/retranslated。"""
    from zjnote.ingest import import_ as imp

    _fake_layout(monkeypatch)
    out = imp.enhance_document(settings, DOC, note="none", translate=True,
                               llm=RecLLM())
    assert out["ok"] is True, out
    assert out["translated_pages"] == 3, out
    assert out["terms_status"] == "built", out
    assert out["stale_pages"] == 0 and out["retranslated"] == 0, out


def test_enhance_retranslates_stale_even_if_pages_already_translated(settings, monkeypatch):
    """存量形态：页**都译过**（skip_existing 不翻）但当年没术语表 ⇒ 增强仍要补译 stale 页。

    这是真库 1,048 个"裸翻侧车"的形态：`want=[]` 时不能直接返回，否则"篇后补译"
    永远轮不到存量文档。
    """
    from zjnote.ingest import import_ as imp
    from zjnote.reading import docterms as dt

    _fake_layout(monkeypatch)
    _write_doc_terms(settings)
    cur = dt.sig(settings, DOC)
    for p in (1, 2, 3):                                   # 旧表翻的侧车（sig 不符）
        _write_sidecar_raw(settings, DOC, p, explain_ver=1,
                           terms_sig="oldoldold000")
    out = imp.enhance_document(settings, DOC, note="none", translate=True,
                               llm=RecLLM())
    assert out["ok"] is True, out
    assert out["translated_pages"] == 0, "三页都已译（skip_existing 不该重翻）"
    assert out["stale_pages"] == 3, out
    assert out["retranslated"] == 3, out
    for p in (1, 2, 3):
        d = _sidecar(settings, DOC, p)
        assert d["explain_ver"] == 1 and d["terms_sig"] == cur


# ---------------------------------------------------------------------------
# ③ stale 判据：terms_pending / sig 不符 / explain_ver 缺失 / explain_ver=0
# ---------------------------------------------------------------------------
def test_stale_page_detection_covers_all_criteria(settings, monkeypatch):
    from zjnote.reading import docterms as dt

    _fake_layout(monkeypatch)
    _write_doc_terms(settings)
    cur = dt.sig(settings, DOC)
    clean = dict(explain_ver=1, terms_sig=cur, terms_pending=False)
    _write_sidecar_raw(settings, DOC, 1, **clean)                       # 干净
    _write_sidecar_raw(settings, DOC, 2, explain_ver=0, terms_sig=cur)  # ④ explain_ver=0
    _write_sidecar_raw(settings, DOC, 3, explain_ver=1, terms_sig="oldoldold000")  # ② sig
    legacy = {k: v for k, v in dict(clean, explain_ver=1).items()}
    _write_sidecar_raw(settings, DOC, 4, terms_sig=cur)                 # ③ 无 explain_ver?
    # 把 p4 的 explain_ver 彻底删掉（write_sidecar 不会替我们删）
    from zjnote.reading import translate as tr
    p4 = tr.sidecar_path(settings, DOC, 4)
    d4 = json.loads(p4.read_text(encoding="utf-8"))
    d4.pop("explain_ver", None)
    p4.write_text(json.dumps(d4, ensure_ascii=False, indent=1), encoding="utf-8")
    _write_sidecar_raw(settings, DOC, 5, terms_pending=True, explain_ver=1, terms_sig=cur)  # ①
    _write_sidecar_raw(settings, DOC, 6, explain_ver=0, terms_sig="",
                       terms_pending=False, lang_skip="zh")            # 中文页：永不列入

    st = {x["page"]: set(x["reasons"]) for x in dt.stale_pages(settings, DOC)}
    assert set(st) == {2, 3, 4, 5}, f"stale 页集合错了：{st}"
    assert st[2] == {"explain_ver_zero"}, st[2]
    assert st[3] == {"terms_sig"}, st[3]
    assert st[4] == {"explain_ver_missing"}, st[4]
    assert st[5] == {"terms_pending"}, st[5]

    # ④ 的防死循环：补满 STALE_MAX_ATTEMPTS 次仍 explain_ver=0 → 不再列入，但**可见**
    _write_sidecar_raw(settings, DOC, 2, explain_ver=0, terms_sig=cur,
                       retranslate_attempts=dt.STALE_MAX_ATTEMPTS)
    assert 2 not in {x["page"] for x in dt.stale_pages(settings, DOC)}
    assert 2 in dt.stale_exhausted_pages(settings, DOC)
    rep = dt.doc_report(settings, DOC)
    assert rep["stale_count"] >= 1 and 2 in rep["stale_exhausted_pages"], rep


# ---------------------------------------------------------------------------
# ④ 正优化：正常路径（表已就绪）翻译调用数与输出逐字节不变；补译只碰 stale 页
# ---------------------------------------------------------------------------
def test_normal_path_same_calls_and_identical_sidecars(settings, monkeypatch):
    """表已就绪时：`translate_all_pages` 与"逐页旧路径"的调用序列、侧车字节完全一致。"""
    import shutil

    from zjnote.ingest import import_ as imp
    from zjnote.reading import docterms as dt
    from zjnote.reading import translate as tr

    _fake_layout(monkeypatch)
    _write_doc_terms(settings)
    assert dt.sig(settings, DOC)
    tr._DOC_LANG_CACHE.clear()

    fake_all = RecLLM()
    r = imp.translate_all_pages(settings, DOC, llm=fake_all, target="zh")
    assert r["terms_status"] == "built" and r["stale_pages"] == 0, r
    bytes_all = {p: tr.sidecar_path(settings, DOC, p).read_bytes() for p in (1, 2, 3)}

    # 清掉产物与进程缓存，走"逐页旧路径"（等价于 B3-03 之前的调用序列）
    shutil.rmtree(tr.sidecar_path(settings, DOC, 1).parent)
    dt._FIRST_CACHE.clear()
    tr._DOC_LANG_CACHE.clear()
    fake_ref = RecLLM()
    for p in (1, 2, 3):
        res = tr.translate_page_sentences(settings, fake_ref, DOC, p, target="zh",
                                          terms_wait=True)
        tr.write_sidecar(settings, DOC, p, res)

    assert fake_all.translate_prompts() == fake_ref.translate_prompts(), (
        "正常路径的翻译调用（数量/内容）发生了变化")
    assert [c for c in fake_all.calls if c["kind"] == "build"] == [], \
        "表已就绪时不该再调模型建表"
    for p in (1, 2, 3):
        assert tr.sidecar_path(settings, DOC, p).read_bytes() == bytes_all[p], \
            f"p{p} 侧车字节不一致（输出变了）"


def test_retranslate_only_touches_stale_pages(settings, monkeypatch):
    from zjnote.reading import docterms as dt

    _fake_layout(monkeypatch)
    _write_doc_terms(settings)
    cur = dt.sig(settings, DOC)
    _write_sidecar_raw(settings, DOC, 1, explain_ver=1, terms_sig="oldoldold000")
    _write_sidecar_raw(settings, DOC, 2, explain_ver=1, terms_sig=cur)
    _write_sidecar_raw(settings, DOC, 3, explain_ver=1, terms_sig=cur)
    before = _sidecar_hashes(settings, DOC)

    rr = dt.retranslate_stale(settings, RecLLM(), DOC)
    assert rr["stale"] == 1 and rr["retranslated"] == 1, rr
    after = _sidecar_hashes(settings, DOC)
    assert after[2] == before[2] and after[3] == before[3], "补译碰了非 stale 页"
    assert after[1] != before[1], "stale 页没有被重译"
    d1 = _sidecar(settings, DOC, 1)
    assert d1["explain_ver"] == 1 and d1["terms_sig"] == cur
    assert d1.get("retranslate_attempts") == 1


# ---------------------------------------------------------------------------
# ⑤ CLI：`translate stale` dry-run 零写；`--apply` 只改目标 + 审计落盘
# ---------------------------------------------------------------------------
def _cli(monkeypatch, capsys, argv: list[str]) -> tuple[int, dict]:
    from zjnote.cli import main
    rc = main(argv)
    out = capsys.readouterr().out
    try:
        return rc, json.loads(out[out.index("{"):])
    except ValueError:
        return rc, {"raw": out}


def test_cli_stale_dry_run_writes_nothing(settings, monkeypatch, capsys):
    from zjnote.reading import docterms as dt

    _fake_layout(monkeypatch)
    _write_doc_terms(settings)
    _write_sidecar_raw(settings, DOC, 1, explain_ver=1, terms_sig="oldoldold000")
    before = _tree_snapshot(Path(settings.data_dir))

    rc, out = _cli(monkeypatch, capsys, ["translate", "stale", "--dry-run"])
    assert rc == 0, out
    assert out["mode"] == "dry-run"
    assert out["stale_pages"] >= 1 and out["docs"], out
    assert _tree_snapshot(Path(settings.data_dir)) == before, "dry-run 不许写任何字节"


def test_cli_stale_apply_only_target_and_audits(settings, monkeypatch, capsys):
    from zjnote.llm import client as llm_mod
    from zjnote.reading import docterms as dt

    _fake_layout(monkeypatch)
    _write_doc_terms(settings)
    _write_doc_terms(settings, DOC2)
    _write_sidecar_raw(settings, DOC, 1, explain_ver=1, terms_sig="oldoldold000")
    _write_sidecar_raw(settings, DOC, 2, explain_ver=1, terms_sig="oldoldold000")
    _write_sidecar_raw(settings, DOC2, 1, explain_ver=1, terms_sig="oldoldold000")
    before = _sidecar_hashes(settings, DOC2)
    monkeypatch.setattr(llm_mod, "LLM", RecLLM)

    rc, out = _cli(monkeypatch, capsys,
                   ["translate", "stale", "--apply", "--doc", DOC])
    assert rc == 0, out
    assert out["retranslated"] == 2 and out["failed"] == 0, out
    assert out["stale_left"] == 0, out
    assert _sidecar_hashes(settings, DOC2) == before, "apply 不该碰非目标文档"
    for p in (1, 2):
        d = _sidecar(settings, DOC, p)
        assert d["explain_ver"] == 1 and d["terms_sig"] == dt.sig(settings, DOC)
    audit = Path(out["audit"])
    assert audit.is_file(), f"审计未落盘：{audit}"
    recs = [json.loads(x) for x in audit.read_text(encoding="utf-8").splitlines() if x]
    assert len(recs) == 2, recs
    assert {r["page"] for r in recs} == {1, 2}
    for r in recs:
        assert r["doc_id"] == DOC and r["mode"] == "apply"
        assert "before" in r and "after" in r
        assert r["after"]["explain_ver"] == 1
    assert dt.stale_pages(settings, DOC) == []
    # 审计写在 data/audit 下（与 B2-03 的回填审计同处）
    assert audit.parent == Path(settings.data_dir) / "audit"


def test_cli_translate_all_entry(settings, monkeypatch, capsys):
    """`zjnote translate all`（CLI 整篇翻译入口）同样走顺序不变量。"""
    from zjnote.llm import client as llm_mod

    _fake_layout(monkeypatch)
    monkeypatch.setattr(llm_mod, "LLM", RecLLM)
    rc, out = _cli(monkeypatch, capsys, ["translate", "all", "--doc", DOC])
    assert rc == 0, out
    assert out["terms_status"] == "built" and out["translated_pages"] == 3, out
    assert out["stale_pages"] == 0 and out["retranslated"] == 0, out
