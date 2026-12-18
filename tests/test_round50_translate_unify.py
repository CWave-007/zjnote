"""第五十轮 B3-01/B3-02：翻译管线统一（句级接术语/首现解释 + prompt 括号约定 + 修 1571 重复翻译）。

对应 `docs/mechanisms/MC-05.md` 的 MC05-H1 / H2 / H4 / H7。三条路径（**同一页**）：
  · import/CLI 句级主路径 `translate_page_sentences`（本轮接上术语/解释）；
  · 阅读器块级 `translate_page`（`_translate_one_block`）；
  · 增量块 `translate_blocks`（同一块级管线）。
要求：三路径产出的 `explain` 条目集合、`explain_ver`、`terms_sig` **一致**；句级 prompt 里
**确实**出现首现解释指令；批量全成功时**不再**逐块重翻（H7 真 bug）。

不联网、不调真模型（FakeLLM）、不写真库（`settings` fixture 是临时库）。
"""
from __future__ import annotations

import json
import re

import pytest

DOC = "optical-interconnect/2024-chen-cpo-engine"

# 术语表：GPU/LLM 在下面的假版面正文里各出现一次 ⇒ 首现解释落在含它们的块上
DOC_TERMS = {
    "GPU": {"zh": "图形处理器", "note": "并行计算芯片"},
    "LLM": {"zh": "大语言模型", "note": "生成式模型"},
}


def _sent(i: int, text: str, line: int) -> dict:
    return {"i": i, "text": text, "from": 0, "to": len(text),
            "line_from": line, "line_to": line, "rects": [[0, 0, 1, 1]]}


def _block(bid: str, role: str, text: str, *, line: int, sentences: bool = True) -> dict:
    """一块假版面块；`sentences` 用句末标点切（与 layout 层的句级结构对齐）。"""
    sents: list[dict] = []
    if sentences:
        parts = [x for x in re.split(r"(?<=[.!?])\s+", text.strip()) if x.strip()]
        sents = [_sent(k, p, line) for k, p in enumerate(parts)]
    return {"block_id": bid, "role": role, "text": text, "raw": text,
            "line_from": line, "line_to": line, "char_start": 0, "char_end": len(text),
            "rect": [0, 0, 1, 1], "sentences": sents}


# 一页 7 块：标题 / 正文(含 GPU) / 小标题 / junk / 正文(含 LLM) / 正文 / 过短
PAGE_BLOCKS = [
    _block("b0", "title", "Co-Packaged Optics Engine for Switches", line=0),
    _block("b1", "body", "The GPU is the substrate for training. It is widely used today.",
           line=1),
    _block("b2", "heading", "II. METHOD AND SYSTEM DESIGN", line=2),
    _block("b3", "junk", "9.732", line=3, sentences=False),
    _block("b4", "body",
           "An LLM serves the request. The model is memory bound. We measure latency here.",
           line=4),
    _block("b5", "body", "Another body paragraph that also has real words in it.", line=5),
    _block("b6", "body", "42", line=6, sentences=False),
]


class SentenceFakeLLM:
    """FakeLLM：`chat`=块级/建模，`chat_json`=句级批量（严格等长返回并记录每次提示词）。"""

    def __init__(self, fail_json: bool = False):
        self.calls: list[dict] = []
        self.fail_json = fail_json
        self.conn = None

    def chat(self, task, messages, **kw):
        prompt = messages[0]["content"] if messages else ""
        self.calls.append({"kind": "chat", "prompt": prompt})

        class R:
            text = "中文译文"
            cached = False
            model = "fake"
            tokens_out = 5
        return R()

    def chat_json(self, task, messages, **kw):
        prompt = messages[0]["content"] if messages else ""
        self.calls.append({"kind": "chat_json", "prompt": prompt})
        if self.fail_json:
            raise RuntimeError("no key (injected)")
        section = prompt.split("<原文>")[-1].split("</原文>")[0]
        parts = re.split(r"^\[(\d+)\] ", section, flags=re.M)
        texts = [parts[i + 1].strip() for i in range(1, len(parts), 2)]
        data = {"s": [f"译{k}：" + t for k, t in enumerate(texts)]}

        class R:
            cached = False
            model = "fake"
            tokens_out = 5
        return data, R()

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


def _fake_layout(monkeypatch, blocks=None):
    from zjnote.reading import layout as L

    def _pb(*_a, **_kw):
        return {"blocks": [dict(b) for b in (blocks or PAGE_BLOCKS)],
                "width": 612, "height": 792, "pages": 1, "columns": None}

    monkeypatch.setattr(L, "page_blocks", _pb)


def _write_doc_terms(settings, terms=None):
    """直接落一份合法文档术语表（`docterms.load` 只认自己的 prompt_version）。"""
    from zjnote.reading import docterms as dt
    safe = DOC.replace("/", "__")
    p = settings.data_dir / "glossary" / f"{safe}.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"doc_id": DOC, "terms": terms or DOC_TERMS,
                             "prompt_version": dt.PROMPT_VERSION,
                             "at": "2026-12-08T00:00:00"}, ensure_ascii=False),
                 encoding="utf-8")
    return p


@pytest.fixture(autouse=True)
def _fresh_term_caches(monkeypatch):
    """清进程级缓存：`_FIRST_CACHE`/`_TERMS_*`/后台任务表，避免测试间顺序依赖。"""
    from zjnote.reading import docterms as dt
    from zjnote.reading import translate as tr
    monkeypatch.setattr(dt, "_ASYNC_JOBS", {}, raising=False)
    dt._FIRST_CACHE.clear()
    tr._TERMS_TRIED.clear()
    tr._TERMS_FAILS.clear()
    yield
    dt._FIRST_CACHE.clear()
    tr._TERMS_TRIED.clear()
    tr._TERMS_FAILS.clear()


def _explain_sets(payload: dict) -> dict:
    out = {}
    for b in payload.get("blocks") or []:
        if b.get("explain"):
            out[str(b.get("block_id"))] = sorted(e["term"] for e in b["explain"])
    return out


# ---------------------------------------------------------------------------
# ① 三路径同页一致性（explain 集合 / explain_ver / terms_sig）
# ---------------------------------------------------------------------------
def test_three_paths_explain_and_sig_consistent(settings, monkeypatch):
    from zjnote.reading import translate as tr

    _fake_layout(monkeypatch)
    _write_doc_terms(settings)

    page = tr.translate_page(settings, SentenceFakeLLM(), DOC, 1, terms_wait=True)
    blocks = tr.translate_blocks(settings, SentenceFakeLLM(), DOC, 1,
                                 list(range(len(PAGE_BLOCKS))), terms_wait=True)
    sent_fake = SentenceFakeLLM()
    sent = tr.translate_page_sentences(settings, sent_fake, DOC, 1, terms_wait=True)

    exp_page, exp_blocks, exp_sent = (_explain_sets(page), _explain_sets(blocks),
                                     _explain_sets(sent))
    assert exp_page, "块级路径应产出首现解释条目（用例前提失败）"
    assert exp_sent == exp_page, f"句级 explain 集合与块级不一致：{exp_sent} vs {exp_page}"
    assert exp_blocks == exp_page, f"增量块 explain 集合与块级不一致：{exp_blocks} vs {exp_page}"
    # 同一术语首现只解释一次（I-3）
    flat = [t for v in exp_page.values() for t in v]
    assert sorted(flat) == sorted(set(flat)), f"同一术语被解释多遍：{flat}"

    for name, res in (("translate_page", page), ("translate_blocks", blocks),
                      ("translate_page_sentences", sent)):
        assert res.get("explain_ver") == 1, f"{name} 的 explain_ver 应为 1，实得 {res.get('explain_ver')!r}"
        assert res.get("terms_sig"), f"{name} 缺 terms_sig（侧车审计会判不了 stale）"
        assert res.get("terms_pending") is False, f"{name} 术语表已就绪，不该 pending"
    assert page["terms_sig"] == blocks["terms_sig"] == sent["terms_sig"]
    assert page["explain_ver"] == blocks["explain_ver"] == sent["explain_ver"] == 1


def test_sentence_path_injects_first_occurrence_instruction(settings, monkeypatch):
    """句级 prompt 里**确实**出现首现解释指令 + 文档术语（而不是只有领域表）。"""
    from zjnote.reading import translate as tr

    _fake_layout(monkeypatch)
    _write_doc_terms(settings)

    fake = SentenceFakeLLM()
    res = tr.translate_page_sentences(settings, fake, DOC, 1, terms_wait=True)
    prompts = [c["prompt"] for c in fake.calls]
    instr = [p for p in prompts if "术语首次出现" in p]
    assert len(instr) == len(_explain_sets(res)), \
        f"被指令块数（{len(_explain_sets(res))}）与含指令的提示词数（{len(instr)}）不一致"
    for p in instr:
        assert "图形处理器" in p or "大语言模型" in p, "指令里没有文档术语的中文译名"
    # 文档术语表也必须进入句级术语区（旧实现只读领域表）
    assert any("图形处理器" in p for p in prompts), "句级 prompt 里没有文档术语表条目"


def test_sentence_and_block_sidecar_fields_identical(settings, monkeypatch):
    """落盘：句级侧车的 explain_ver/terms_sig/terms_pending 与块级同名同义（H1 的验收口径）。"""
    from zjnote.reading import translate as tr

    _fake_layout(monkeypatch)
    _write_doc_terms(settings)
    sent = tr.translate_page_sentences(settings, SentenceFakeLLM(), DOC, 1, terms_wait=True)
    tr.write_sidecar(settings, DOC, 1, sent)
    sc_sent = json.loads(tr.sidecar_path(settings, DOC, 1).read_text(encoding="utf-8"))
    page = tr.translate_page(settings, SentenceFakeLLM(), DOC, 1, terms_wait=True)
    tr.write_sidecar(settings, DOC, 1, page)
    sc_page = json.loads(tr.sidecar_path(settings, DOC, 1).read_text(encoding="utf-8"))

    for k in ("explain_ver", "terms_sig", "terms_pending"):
        assert sc_sent.get(k) == sc_page.get(k) == sent.get(k), f"侧车字段 {k} 不一致"
    assert sc_sent["explain_ver"] == 1 and sc_sent["terms_sig"]
    assert _explain_sets(sc_sent) == _explain_sets(sc_page)


def test_sentence_path_without_doc_terms_keeps_old_behavior(settings, monkeypatch):
    """文档术语表关闭时**不注入**解释（不能把"关"做成"关不掉"）。"""
    from zjnote.reading import translate as tr

    settings.translate["doc_terms"] = False
    _fake_layout(monkeypatch)
    _write_doc_terms(settings)
    res = tr.translate_page_sentences(settings, SentenceFakeLLM(), DOC, 1, terms_wait=True)
    assert _explain_sets(res) == {}
    assert res.get("explain_ver") == 0
    assert res.get("terms_sig") == ""


def test_sentence_sidecar_is_auditable_by_doc_report(settings, monkeypatch):
    """句级侧车现在能被 `docterms.doc_report` 审计（旧实现里导入路径的侧车**恒被判 stale**）。"""
    from zjnote.reading import docterms as dt
    from zjnote.reading import translate as tr

    _fake_layout(monkeypatch)
    _write_doc_terms(settings)
    res = tr.translate_page_sentences(settings, SentenceFakeLLM(), DOC, 1, terms_wait=True)
    tr.write_sidecar(settings, DOC, 1, res)
    rep = dt.doc_report(settings, DOC)
    assert rep["pages"] == 1
    assert rep["stale_pages"] == [], f"句级侧车被判 stale（缺 explain_ver/terms_sig？）：{rep}"
    assert rep["instructed"] == len(_explain_sets(res)) >= 1
    assert rep["instructed_dup"] == []
    assert rep["ok"] is True, rep


# ---------------------------------------------------------------------------
# ①b 页级并行导入：文档术语表只建模**一次**（新增的 per-doc 单飞锁）
# ---------------------------------------------------------------------------
def test_parallel_pages_build_doc_terms_once(settings, monkeypatch):
    """import 的页级并行：多个页线程同时进 `_terms_context` 时只能建模一次（否则白烧 N 倍）。"""
    import threading as _th
    import time as _time
    from concurrent.futures import ThreadPoolExecutor

    from zjnote.reading import translate as tr

    blocks = [_block("b0", "title", "A Study of GPU Scheduling Systems", line=0),
              _block("b1", "body", "The GPU is the substrate for training. It is widely used.",
                     line=1)]
    _fake_layout(monkeypatch, blocks)

    class BuildLLM(SentenceFakeLLM):
        build_calls = 0

        def chat(self, task, messages, **kw):
            prompt = messages[0]["content"] if messages else ""
            if "术语管理员" in prompt:
                type(self).build_calls += 1
                self.calls.append({"kind": "chat", "prompt": prompt})
                _time.sleep(0.15)          # 放大竞态窗口
                terms = json.dumps({"terms": [{"en": "GPU", "zh": "图形处理器",
                                               "note": "并行计算芯片"}]},
                                   ensure_ascii=False)

                class R:
                    text = terms
                    cached = False
                    model = "fake"
                    tokens_out = 10
                return R()
            return super().chat(task, messages, **kw)

    with ThreadPoolExecutor(max_workers=4) as ex:
        outs = list(ex.map(lambda pg: tr.translate_page_sentences(
            settings, BuildLLM(), DOC, pg, terms_wait=True), [1, 2, 3, 4]))
    assert BuildLLM.build_calls == 1, f"文档术语表被建模了 {BuildLLM.build_calls} 次（应单飞=1）"
    assert all(o.get("explain_ver") == 1 for o in outs), "建模完成后各页都应拿到首现解释"
    assert all(o.get("terms_sig") for o in outs)


# ---------------------------------------------------------------------------
# ② MC05-H7：批量全成功时不再逐块重翻（translate.py 旧 `still` 判据类型错配）
# ---------------------------------------------------------------------------
def test_batch_success_no_per_block_retranslate(settings, monkeypatch):
    from zjnote.reading import translate as tr

    settings.translate["doc_terms"] = False        # 本用例只测调用次数
    blocks = [_block(f"b{i}", "body",
                     f"Paragraph {i} has four sentences. Second sentence of {i}. "
                     f"Third sentence of {i}. Fourth sentence of {i}.", line=i)
              for i in range(4)]
    _fake_layout(monkeypatch, blocks)
    fake = SentenceFakeLLM()
    res = tr.translate_page_sentences(settings, fake, DOC, 1, terms_wait=True)

    # 一页 16 句 = 一个批量 chunk；全部成功 ⇒ **恰好 1 次**调用（旧实现 1 + 4 个块 = 5 次）
    assert len(fake.calls) == 1, (
        f"批量已全部成功却调了 {len(fake.calls)} 次模型（应在批量成功后不再逐块重翻）")
    ok = [s for b in res["blocks"] for s in (b.get("sentences") or []) if s.get("target")]
    assert len(ok) == 16, f"16 句都应有译文，实得 {len(ok)}"


def test_batch_partial_failure_falls_back_per_block(settings, monkeypatch):
    """批量失败时仍要兜底逐块翻（修 1571 不能把兜底一起删掉）。"""
    from zjnote.reading import translate as tr

    settings.translate["doc_terms"] = False
    # MC05-H11（已知残余写面）：`_log_translate_error` 把异常日志写到**代码树** data/logs/，
    # 而不是 settings.logs_dir ⇒ 故障注入类用例会往真库派生日志追行。这里打桩掉，
    # 让"注入失败"只验行为、不污染真库日志（产品侧修法归 MC05-H11/B4 专项）。
    monkeypatch.setattr(tr, "_log_translate_error", lambda **kw: None)

    class HalfFailLLM(SentenceFakeLLM):
        """前 2 次 chat_json 失败（模拟 provider 抖动），之后成功。"""

        def __init__(self):
            super().__init__()
            self.json_n = 0

        def chat_json(self, task, messages, **kw):
            self.json_n += 1
            if self.json_n <= 2:                  # 批量 + 第一次 fill 都失败
                self.calls.append({"kind": "chat_json", "prompt": ""})
                raise RuntimeError("injected failure")
            return super().chat_json(task, messages, **kw)

    blocks = [_block(f"b{i}", "body", f"One sentence only for block {i}.", line=i)
              for i in range(2)]
    _fake_layout(monkeypatch, blocks)
    res = tr.translate_page_sentences(settings, HalfFailLLM(), DOC, 1, terms_wait=True)
    got = [s for b in res["blocks"] for s in (b.get("sentences") or []) if s.get("target")]
    assert got, "批量失败后应退回逐块路径拿到译文，而不是整页空译"


# ---------------------------------------------------------------------------
# ③ B3-02：块级/句级 prompt 的括号约定统一（首现=中文译名（解释），其后=中文译名）
# ---------------------------------------------------------------------------
def _rule_line(template: str) -> str:
    for line in template.splitlines():
        if "术语必须遵循" in line:
            return line.split("：", 1)[1]
    raise AssertionError("模板里找不到术语规则行")


def test_prompt_bracket_convention_unified():
    from zjnote.llm import prompts as P

    block_rule = _rule_line(P.TRANSLATE)
    sent_rule = _rule_line(P.TRANSLATE_SENT)
    assert block_rule == sent_rule, "块级与句级的术语括号约定必须**逐字一致**（H2：曾经相反）"
    assert "中文译名（简短通俗解释）" in block_rule, "首现必须是「中文译名（解释）」"
    assert "只写中文译名、不再加括号" in block_rule, "其后出现必须只写译名"
    assert "英文原词" in block_rule, "缩写/注音场景的英文原词括号必须仍被允许"
    # 旧的相反约定必须消失
    assert "optical engine（光学引擎）" not in P.TRANSLATE
    assert "光学引擎（optical engine）" not in P.TRANSLATE_SENT
    # 缓存键含模板哈希，但语义变化仍要求显式升版
    assert P.PROMPT_VERSION >= "2026-12-08", f"改模板必须升 PROMPT_VERSION，实得 {P.PROMPT_VERSION}"


def test_prompt_rule_aligned_with_explain_note_single_source():
    """prompt 约定与 `docterms.explain_note`（解释指令唯一来源）口径一致。"""
    import inspect

    from zjnote.reading import docterms as dt

    src = inspect.getsource(dt.explain_note)
    assert "译名（简短解释）" in src or "译名（" in src, \
        "explain_note 的指令文案应与 prompt 的「中文译名（解释）」同口径"
    from zjnote.llm import prompts as P
    assert "中文译名（" in _rule_line(P.TRANSLATE_SENT)
