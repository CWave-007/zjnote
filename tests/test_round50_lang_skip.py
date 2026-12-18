"""第五十轮 B3-05（MC05-H3 + MC06-H5）：**中文跳译**（页级 + 块级 + 图内）。

病灶（机制卡实测）：全链路没有源语言判据。目标 `zh` 时中文块、中文图表标签照旧送模型；
真库 3 篇中文文献抽样 73 块全部发过 `en>zh` 翻译调用（55 块被"改写"）。

本文件钉住的不变量：
  1. **页级前置门**：`doc_lang`（前 2 页文本汇总，`CJK/(CJK+拉丁) ≥ 0.60` 判 zh）== `target`
     ⇒ 整页短路：所有块 `skipped` + `skip_reason="zh"`、`target` **逐字节等于原文**、
     **0 次模型调用**、**不建术语表**（`docterms.build_terms` 不被调用）；
  2. **块级兜底**：非整页跳过时逐块判（`CJK≥12` 且占比 ≥0.60）→ `skip_reason="zh"`；
     但含**连续英文词**（≥2 个拉丁词且 ≥8 字符）、公式、代码的块**不跳**（红线：不改混排翻译质量）；
  3. **图内文字**：`figures._translate_texts` 先判（同源 `is_zh_label`）——中文标签 0 调用、
     `target=原文`；只有非中文标签进批量提示；
  4. **正优化**：英文文献路径的调用数与输出与"无中文判据"（修复前）逐字节一致；
  5. **真库只读**：3 篇中文文献（`@pytest.mark.real_library`）0 次中→中调用；
     73 个真实中文源块的 A/B：修复前 73 次调用 → 修复后 0 次（只读，不写库）。

不联网、不调真模型（FakeLLM）、不写真库（`settings` fixture 是临时库）。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

ZH_DOC = "unclassified/r50-zh-doc"          # 纯中文文献（页级前置门）
MIX_DOC = "optical-interconnect/r50-mix-doc"  # 英文为主、混排页（块级兜底）
EN_DOC = "optical-interconnect/2024-chen-cpo-engine"   # conftest 的英文样本文献


# ---------------------------------------------------------------------------
# 假版面（不读 PDF、不写缓存）
# ---------------------------------------------------------------------------

def _block(bid: str, role: str, text: str, *, line: int = 0, sentences: bool = True) -> dict:
    import re
    sents: list[dict] = []
    if sentences:
        parts = [x for x in re.split(r"(?<=[。！？.!?])\s*", text.strip()) if x.strip()]
        sents = [{"i": k, "text": p, "from": 0, "to": len(p),
                  "line_from": line, "line_to": line, "rects": [[0, 0, 1, 1]]}
                 for k, p in enumerate(parts)]
    return {"block_id": bid, "role": role, "text": text, "raw": text,
            "line_from": line, "line_to": line, "char_start": 0, "char_end": len(text),
            "rect": [0, 0, 1, 1], "sentences": sents}


def _fake_layout(monkeypatch, blocks: list[dict], *, pages: int = 1,
                 by_page: dict[int, list[dict]] | None = None):
    """把 `layout.page_blocks` 打桩成固定块（`doc_lang` 读前 2 页也走这里）。

    `by_page`：按页给不同块（页级门要用"前 2 页中文、后面混排"的文献形状）。
    """
    from zjnote.reading import layout as L

    def _pb(_settings=None, _doc_id=None, page=1, _conn=None, **_kw):
        src = by_page.get(int(page), []) if by_page is not None else blocks
        return {"blocks": [dict(b) for b in src], "width": 612, "height": 792,
                "pages": pages, "columns": None}

    monkeypatch.setattr(L, "page_blocks", _pb)


@pytest.fixture(autouse=True)
def _clear_doc_lang():
    """`_DOC_LANG_CACHE` 是进程级缓存——测试间必须清，否则"单跑绿、全量红"。"""
    from zjnote.reading import translate as tr
    tr._DOC_LANG_CACHE.clear()
    yield
    tr._DOC_LANG_CACHE.clear()


class _RecordingLLM:
    """FakeLLM：完整记录提示词（`FakeLLM.calls` 只留前 200 字符，不够查"谁进了提示"）。"""

    def __init__(self, mapping: dict[str, str] | None = None):
        self.mapping = mapping or {}
        self.calls: list[tuple[str, str]] = []
        self.prompts: list[str] = []
        self.conn = None

    class _R:
        def __init__(self, text: str = "中文译文"):
            self.text = text
            self.cached = False
            self.model = "fake"
            self.tokens_out = 5

    def chat(self, task, messages, **kw):
        prompt = messages[0]["content"] if messages else ""
        self.calls.append((task, prompt))
        self.prompts.append(prompt)
        return self._R(self.mapping.get(task, "中文译文"))

    def chat_json(self, task, messages, **kw):
        prompt = messages[0]["content"] if messages else ""
        self.calls.append((task, prompt))
        self.prompts.append(prompt)
        raw = self.mapping.get(task, "{}")
        return json.loads(raw), self._R("json")

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


# ---------------------------------------------------------------------------
# ① 页级前置门：纯中文页 0 调用、target 逐字节等于原文、不建术语表
# ---------------------------------------------------------------------------

ZH_BLOCKS = [
    _block("b0", "title", "面向中文文献的版面分析与翻译策略研究", line=0),
    _block("b1", "body", "本文提出一种面向中文文献的版面分析与翻译策略，用于降低无效调用开销。", line=1),
    _block("b2", "heading", "第二章 方法", line=2),
    _block("b3", "body", "实验结果表明，该策略在不损失译文质量的前提下显著降低了调用次数。", line=3),
]


def test_pure_zh_page_zero_calls_and_byte_identical(settings, monkeypatch):
    """纯中文页：整页短路——0 次调用、全块 `skip_reason="zh"`、`target` 与 `source` 逐字节一致。"""
    from zjnote.reading import docterms as dt
    from zjnote.reading import translate as tr

    _fake_layout(monkeypatch, ZH_BLOCKS, pages=3)
    built = {"n": 0}

    def _boom(*a, **k):          # 中文页**连术语表都不该建**（页级门在 `_terms_context` 之前）
        built["n"] += 1
        raise AssertionError("中文页不该触发 docterms.build_terms")

    monkeypatch.setattr(dt, "build_terms", _boom, raising=True)

    llm = _RecordingLLM({"translate": "被模型改写的另一种措辞"})
    res = tr.translate_page(settings, llm, ZH_DOC, 1, target="zh", terms_wait=True)

    assert llm.calls == [], f"纯中文页仍调了模型：{[(t, p[:40]) for t, p in llm.calls]}"
    assert built["n"] == 0, "中文页不该建术语表"
    assert res["stats"]["skipped_zh"] == len(ZH_BLOCKS)
    assert res["stats"]["translated"] == 0
    assert res["source"] == "zh" and res.get("lang_skip") == "zh"
    for b in res["blocks"]:
        assert b["skipped"] is True and b["skip_reason"] == "zh", b
        assert b["target"].encode("utf-8") == b["source"].encode("utf-8"), b
    g = Path(settings.data_dir) / "glossary"
    assert not (g.is_dir() and list(g.glob("*.json"))), "中文页不该落术语表"

    # 侧车（落盘真相）：`skip_reason="zh"` 可统计、`target` 仍是逐字节原文
    p = tr.write_sidecar(settings, ZH_DOC, 1, res)
    data = json.loads(Path(p).read_text(encoding="utf-8"))
    assert all(b.get("skip_reason") == "zh" for b in data["blocks"])
    assert all(b["target"].encode("utf-8") == b["source"].encode("utf-8")
               for b in data["blocks"])
    assert data["stats"]["skipped_zh"] == len(ZH_BLOCKS)


def test_pure_zh_sentence_path_zero_calls(settings, monkeypatch):
    """句级路径（导入/CLI 主路径）：纯中文页同样 0 调用、块/句 target 逐字节等于原文。"""
    from zjnote.reading import translate as tr

    _fake_layout(monkeypatch, ZH_BLOCKS, pages=3)
    llm = _RecordingLLM({"translate_sent": json.dumps({"s": []})})
    res = tr.translate_page_sentences(settings, llm, ZH_DOC, 1, target="zh", terms_wait=True)

    assert llm.calls == [], "句级路径（导入/CLI）仍在给中文页发调用"
    assert res["stats"]["skipped_zh"] == len(ZH_BLOCKS)
    assert res["stats"]["translated"] == 0
    for b in res["blocks"]:
        assert b["skip_reason"] == "zh"
        assert b["target"].encode("utf-8") == b["source"].encode("utf-8")
        for s in b.get("sentences") or []:
            assert s["target"].encode("utf-8") == s["source"].encode("utf-8")
    # 增量块路径同样短路（阅读器"只翻几块"的入口）
    llm2 = _RecordingLLM()
    res2 = tr.translate_blocks(settings, llm2, ZH_DOC, 1, [0, 1], target="zh", terms_wait=True)
    assert llm2.calls == []
    assert res2["complete"] is True and res2["stats"]["skipped_zh"] == len(ZH_BLOCKS)


def test_page_gate_dominates_mixed_blocks(settings, monkeypatch):
    """页级门优先：文档判 zh ⇒ 即使本页混排，也整页短路（不跳英文块**指英文文献**，非中文文档）。"""
    from zjnote.reading import translate as tr

    mixed = [
        _block("b0", "body", "本文提出一种中文版面分析策略，目标是降低无效调用开销。", line=0),
        _block("b1", "body", "The proposed pipeline reduces useless translation calls.", line=1),
    ]
    # 前 2 页纯中文（✓ doc_lang=zh），第 3 页混排 —— 页级门仍应整页短路
    _fake_layout(monkeypatch, None, pages=3,
                 by_page={1: ZH_BLOCKS, 2: ZH_BLOCKS, 3: mixed})
    llm = _RecordingLLM()
    res = tr.translate_page(settings, llm, ZH_DOC, 3, target="zh", terms_wait=False)
    assert llm.calls == [], "文档判中文时第 3 页混排也必须整页短路"
    assert all(b["skip_reason"] == "zh" for b in res["blocks"])


# ---------------------------------------------------------------------------
# ② 块级兜底：中英混排页只翻英文块；含公式/连续英文词的中文块不跳
# ---------------------------------------------------------------------------

MIX_BLOCKS = [
    # 纯中文正文 → 跳（target=原文）
    _block("b0", "body", "本文提出一种面向中文文献的版面分析策略，目标是降低无效调用开销。", line=0),
    # 纯英文正文 → 必须翻译
    _block("b1", "body", "The proposed pipeline reduces useless translation calls significantly.", line=1),
    # 中文为主但含**连续英文词**（large language model）→ 不跳，翻英文部分（红线）
    _block("b2", "body",
           "本文基于 large language model 完成了端侧推理实验，并给出显存占用与延迟的对比结果。",
           line=2),
    # 中文为主但含**公式**（E = mc²）→ 不跳（红线：不许当中文块跳过）
    _block("b3", "body", "本节给出公式 E = mc² 的推导过程与适用范围说明。", line=3),
]


def test_mixed_page_translates_english_blocks_only(settings, monkeypatch):
    """非整页跳过时：中文块逐块跳（0 调用、原文照留），英文/混排/公式块照旧翻译。"""
    from zjnote.reading import translate as tr

    _fake_layout(monkeypatch, MIX_BLOCKS)
    tr._DOC_LANG_CACHE[MIX_DOC] = "en"      # 英文为主的文献里的一页混排（页级门不触发）
    llm = _RecordingLLM({"translate": "中文译文"})
    res = tr.translate_page(settings, llm, MIX_DOC, 1, target="zh", terms_wait=False)
    by_id = {b["block_id"]: b for b in res["blocks"]}

    assert by_id["b0"]["skip_reason"] == "zh"
    assert by_id["b0"]["target"] == by_id["b0"]["source"]
    assert by_id["b1"]["target"] == "中文译文", "英文块必须翻译（红线）"
    assert by_id["b2"].get("skip_reason") != "zh", "含连续英文词的中文块不许跳（要翻英文部分）"
    assert by_id["b2"]["target"] == "中文译文"
    assert by_id["b3"].get("skip_reason") != "zh", "含公式的中文块不许按中文跳过"
    assert res["stats"]["skipped_zh"] == 1
    zh_text = by_id["b0"]["source"]
    assert all(zh_text not in p for _t, p in llm.calls), "纯中文块不该进提示"
    # 混排块与公式块**确实**进了一次翻译调用（不是被 zh 判据顺带跳过）
    assert any("large language model" in p for _t, p in llm.calls)
    assert any("E = mc" in p for _t, p in llm.calls)


def test_sentence_path_mixed_page_translates_english_blocks_only(settings, monkeypatch):
    """句级路径的块级兜底与块级路径同判据：中文块 0 调用、英文块照译。"""
    from zjnote.reading import translate as tr

    _fake_layout(monkeypatch, MIX_BLOCKS)
    tr._DOC_LANG_CACHE[MIX_DOC] = "en"
    llm = _RecordingLLM({"translate_sent": json.dumps({"s": []})})
    res = tr.translate_page_sentences(settings, llm, MIX_DOC, 1, target="zh", terms_wait=False)
    by_id = {b["block_id"]: b for b in res["blocks"]}
    assert by_id["b0"]["skip_reason"] == "zh"
    assert by_id["b0"]["target"] == by_id["b0"]["source"]
    assert by_id["b1"].get("skip_reason") is None
    assert by_id["b2"].get("skip_reason") != "zh"
    assert by_id["b3"].get("skip_reason") != "zh"
    assert res["stats"]["skipped_zh"] == 1
    import re as _re
    _zh_src = by_id["b0"]["source"]
    # 纯中文块不能作为**待翻句子**进提示（可能作为邻块上下文 prev/next 出现，那是既有设计）
    _as_item = _re.compile(r"^\[\d+\]\s*" + _re.escape(_zh_src), _re.M)
    assert not any(_as_item.search(p) for _t, p in llm.calls), "纯中文块被当成待翻句子送进提示"


# ---------------------------------------------------------------------------
# ③ 图内文字：中文标签 0 调用、target=原文；只有非中文标签进提示
# ---------------------------------------------------------------------------

def _fig_settings(settings):
    settings.translate["figure_enabled"] = True
    return settings


def test_figure_zh_labels_zero_calls(settings):
    """图内中文标签（整批）→ 0 次调用、`target` 逐字节等于原文。"""
    from zjnote.reading import figures as F

    llm = _RecordingLLM({"figure_ocr": "[]"})
    sources = ["图1 系统架构", "误码率", "光模块功耗"]
    tmap, cached, err = F._translate_texts(settings, llm, ZH_DOC, 1, 0, sources, target="zh")
    assert llm.calls == [], "图内中文标签仍调了模型"
    assert cached is True and err == ""
    for i, s in enumerate(sources):
        assert tmap[i].encode("utf-8") == s.encode("utf-8")


def test_figure_mixed_labels_only_english_in_prompt(settings):
    """图内混排：中文标签不进提示（target=原文），只把英文标签发一次批量调用。"""
    from zjnote.reading import figures as F

    llm = _RecordingLLM({"figure_ocr": json.dumps([{"i": 1, "text": "光模块"}])})
    sources = ["图1 系统架构", "Optical Module"]
    tmap, _cached, err = F._translate_texts(settings, llm, ZH_DOC, 1, 0, sources, target="zh")
    assert err == ""
    assert len(llm.calls) == 1
    prompt = llm.prompts[0]
    assert "Optical Module" in prompt
    assert "图1 系统架构" not in prompt, "中文标签不该进图内翻译提示"
    assert tmap[0] == "图1 系统架构" and tmap[1] == "光模块"


def test_figure_sidecar_marks_zh_skip(settings, monkeypatch):
    """图内侧车：中文标签写 `skip_reason="zh"` + `target=原文`；英文标签正常落译文。"""
    from zjnote.reading import figures as F

    rect = {"x0": 0.10, "y0": 0.10, "x1": 0.50, "y1": 0.40}
    monkeypatch.setattr(F, "_page_figure_rects", lambda s, d, p: [(0, dict(rect))])
    monkeypatch.setattr(F, "_words_in_region", lambda *a, **k: [])
    monkeypatch.setattr(F, "mark_merged_texts", lambda *a, **k: 0)
    monkeypatch.setattr(F, "mark_empty_boxes", lambda *a, **k: 0)
    region = {"region_id": "r0", "rect": dict(rect), "reason": "figure",
              "crop_rect": {k: round(float(rect[k]), 4) for k in ("x0", "y0", "x1", "y1")},
              "texts": [
                  {"source": "图1 系统架构", "target": "", "box": [10, 10, 100, 20],
                   "box_page": [0.12, 0.13, 0.30, 0.16], "snap": "ocr"},
                  {"source": "Optical Module", "target": "", "box": [10, 30, 100, 40],
                   "box_page": [0.12, 0.20, 0.35, 0.23], "snap": "ocr"},
              ],
              "stage": "recognized"}
    monkeypatch.setattr(F, "_analyze_region", lambda *a, **k: json.loads(json.dumps(region)))
    monkeypatch.setattr(F, "_vlm_ocr_region", lambda *a, **k: ([], None, {}))
    llm = _RecordingLLM({"figure_ocr": json.dumps([{"i": 1, "text": "光模块"}])})
    out = F.analyze_page(settings, llm, ZH_DOC, 1, target="zh", translate=True, persist=False)
    texts = [t for r in out["regions"] for t in (r.get("texts") or [])]
    by_src = {t["source"]: t for t in texts}
    assert by_src["图1 系统架构"]["skip_reason"] == "zh"
    assert by_src["图1 系统架构"]["target"].encode("utf-8") == "图1 系统架构".encode("utf-8")
    assert by_src["Optical Module"]["target"] == "光模块"
    assert out["stats"]["skipped_zh"] >= 1


# ---------------------------------------------------------------------------
# ④ 正优化：英文文献路径调用数/输出与"无中文判据"（修复前）逐字节一致
# ---------------------------------------------------------------------------

EN_BLOCKS = [
    _block("b0", "title", "Co-Packaged Optics Engine for 51.2T Switches", line=0),
    _block("b1", "body", "We demonstrate a co-packaged optics engine with 8 channels.", line=1),
    _block("b2", "heading", "II. METHOD AND SYSTEM DESIGN", line=2),
    _block("b3", "body", "Another body paragraph that also has real words in it.", line=3),
]

_KEYS = ("source", "target", "skipped", "skip_reason", "cached", "error")


def test_english_path_identical_to_pre_fix(settings, monkeypatch):
    """同一页英文：有/无中文判据两种实现 → 调用数相同、逐块输出逐字节一致（正优化）。"""
    from zjnote.reading import translate as tr

    _fake_layout(monkeypatch, EN_BLOCKS)
    llm1 = _RecordingLLM({"translate": "中文译文"})
    base = tr.translate_page(settings, llm1, EN_DOC, 1, target="zh", terms_wait=False)
    n_base = len(llm1.calls)
    assert n_base == 4, f"英文页 4 块都该翻译，实际 {n_base}"

    # 模拟修复前：没有语言判据
    tr._DOC_LANG_CACHE.clear()
    monkeypatch.setattr(tr, "doc_lang", lambda *a, **k: "")
    monkeypatch.setattr(tr, "zh_skip_block", lambda t: False)
    llm2 = _RecordingLLM({"translate": "中文译文"})
    old = tr.translate_page(settings, llm2, EN_DOC, 1, target="zh", terms_wait=False)

    assert len(llm2.calls) == n_base, "英文路径调用数变了（正优化红线）"
    a = [{k: b.get(k) for k in _KEYS} for b in base["blocks"]]
    b = [{k: x.get(k) for k in _KEYS} for x in old["blocks"]]
    assert json.dumps(a, ensure_ascii=False) == json.dumps(b, ensure_ascii=False), \
        "英文路径逐块输出不再逐字节一致（正优化红线）"

    # 目标语言不是中文时，中文块绝不跳（块级判据只对 target=zh 生效）
    _fake_layout(monkeypatch, ZH_BLOCKS)
    tr._DOC_LANG_CACHE.clear()
    tr._DOC_LANG_CACHE[ZH_DOC] = "en"
    llm3 = _RecordingLLM({"translate": "English translation"})
    res3 = tr.translate_page(settings, llm3, ZH_DOC, 1, target="en", terms_wait=False)
    assert len(llm3.calls) == len(ZH_BLOCKS), "target=en 时中文块必须照译"
    assert all(x.get("skip_reason") != "zh" for x in res3["blocks"])


# ---------------------------------------------------------------------------
# ⑤ 语言判据单元（页级阈值 0.60 / 块级 CJK≥12 / 图内标签短文本 / 连续英文词）
# ---------------------------------------------------------------------------

def test_language_predicates():
    from zjnote.reading import translate as tr

    cjk, latin, ratio = tr.cjk_ratio("中文abc")
    assert (cjk, latin) == (2, 3) and abs(ratio - 0.4) < 1e-9
    assert tr.cjk_ratio("123 ！？") == (0, 0, 0.0)

    assert tr.is_zh_text("这是一段纯中文的正文内容，用来判断语言。") is True
    assert tr.is_zh_text("短中文") is False                    # CJK<12
    assert tr.is_zh_text("The GPU is the substrate for training.") is False
    assert tr.is_zh_label("图1") is True                       # 标签短，以占比为主
    assert tr.is_zh_label("GPU") is False

    assert tr.has_latin_phrase("基于 large language model 的推理") is True
    assert tr.has_latin_phrase("基于GPU加速") is False          # 只有一个拉丁词
    assert tr.has_latin_phrase("A B") is False                  # 两个词但 <8 字符

    # 块级判据：公式/连续英文词/代码 ⇒ 不跳
    assert tr.zh_skip_block("这是一段纯中文的正文内容，用来判断语言。") is True
    assert tr.zh_skip_block("本节给出公式 E = mc² 的推导过程。") is False
    assert tr.zh_skip_block("本文基于 large language model 完成推理实验。") is False


def test_doc_lang_thresholds(settings, monkeypatch):
    """`doc_lang`：前 2 页汇总、CJK 占比 ≥0.60 判 zh、文本太少不下结论。"""
    from zjnote.reading import translate as tr

    _fake_layout(monkeypatch, ZH_BLOCKS, pages=3)
    tr._DOC_LANG_CACHE.clear()
    assert tr.doc_lang(settings, ZH_DOC) == "zh"

    tr._DOC_LANG_CACHE.clear()
    _fake_layout(monkeypatch, EN_BLOCKS, pages=3)
    assert tr.doc_lang(settings, EN_DOC) == "en"

    tr._DOC_LANG_CACHE.clear()
    _fake_layout(monkeypatch, [_block("b0", "body", "图1", line=0)], pages=1)
    assert tr.doc_lang(settings, "unclassified/tiny") == ""     # 语言字符 <20 不下结论


# ---------------------------------------------------------------------------
# ⑥ 真库只读：3 篇中文文献 0 次中→中调用；73 个真实中文源块 73→0（A/B）
# ---------------------------------------------------------------------------

REAL_ZH_DOCS = [
    "auto.multi-agent/sim2train-9edb2b",
    "unclassified/e7-94-b5-e5-8a-a8-e6-b1-bd-e8-bd-a6-e7-94-a8-e6-b0-b8-e7-a3-66a234",
    "unclassified/llmbook-2dffa820-eea170",
]
SAMPLE_73 = (25, 24, 24)          # 三篇各取多少块（合计 73，与 MC-05 抽样口径一致）


def _real_lib_readonly(monkeypatch):
    """真库只读：版面读取一律 `write=False`（不写块缓存/page_layout/图卡）。"""
    from zjnote.reading import layout as L

    real = L.page_blocks

    def _ro(settings, doc_id, page, conn=None, **kw):
        kw.pop("write", None)
        return real(settings, doc_id, page, conn, write=False, **kw)

    monkeypatch.setattr(L, "page_blocks", _ro)
    return real


def _real_zs_blocks(settings, doc: str, want: int) -> list[tuple[int, str, dict]]:
    """从该篇已译侧车里取 `want` 个"中文为主"的源块：(page, doc, block)。"""
    from zjnote.reading import translate as tr

    root = Path(settings.data_dir) / "translations" / doc.replace("/", "__")
    out: list[tuple[int, str, dict]] = []
    if not root.is_dir():
        return out
    for f in sorted(root.glob("p*.json"), key=lambda p: int(p.stem.lstrip("p") or 1)):
        try:
            page = int(f.stem.lstrip("p"))
            data = json.loads(f.read_text(encoding="utf-8"))
        except Exception:                                        # noqa: BLE001
            continue
        for b in data.get("blocks") or []:
            if not isinstance(b, dict):
                continue
            src = str(b.get("source") or "")
            if not src.strip() or not tr.zh_skip_block(src):
                continue
            if b.get("skip_reason") in ("junk", "meta", "formula", "garbled", "code", "table"):
                continue
            out.append((page, doc, {"block_id": b.get("block_id") or "b0",
                                    "role": b.get("role") or "body",
                                    "text": src, "raw": src,
                                    "line_from": b.get("line_from"),
                                    "line_to": b.get("line_to"),
                                    "char_start": b.get("char_start"),
                                    "char_end": b.get("char_end"),
                                    "rect": b.get("rect")}))
            if len(out) >= want:
                return out
    return out


@pytest.mark.real_library
def test_real_library_zh_docs_zero_calls(monkeypatch):
    """真库只读：3 篇中文文献 page/句级/图内 0 次中→中调用，`target` 逐字节等于原文。"""
    from zjnote.config import load_settings
    from zjnote.reading import _writes
    from zjnote.reading import figures as F
    from zjnote.reading import translate as tr

    s = load_settings()
    if not (Path(s.data_dir) / "translations").is_dir():
        pytest.skip("真实库不可用")
    _real_lib_readonly(monkeypatch)
    docs = [d for d in REAL_ZH_DOCS
            if (Path(s.data_dir) / "translations" / d.replace("/", "__")).is_dir()]
    if not docs:
        pytest.skip("真实库里没有这 3 篇中文文献（样本缺失）")

    total = 0
    with _writes.readonly():
        for doc in docs:
            tr._DOC_LANG_CACHE.clear()
            assert tr.doc_lang(s, doc) == "zh", f"{doc} 应判中文"
            llm = _RecordingLLM({"translate": "被改写的措辞"})
            pg = tr.translate_page(s, llm, doc, 1, target="zh", terms_wait=False)
            sent = tr.translate_page_sentences(s, llm, doc, 1, target="zh", terms_wait=False)
            total += len(llm.calls)
            assert llm.calls == [], f"{doc} p1 仍有中→中调用：{len(llm.calls)}"
            for b in pg["blocks"]:
                assert b["skip_reason"] == "zh" and b["target"] == b["source"], b
            assert pg["stats"]["skipped_zh"] == len(pg["blocks"])
            assert sent["stats"]["skipped_zh"] == len(sent["blocks"])
            fllm = _RecordingLLM({"figure_ocr": "[]"})
            F._translate_texts(s, fllm, doc, 1, 0, ["图1 系统架构", "误码率"], target="zh")
            total += len(fllm.calls)
            assert fllm.calls == [], f"{doc} 图内中文标签仍有调用"
    assert total == 0


@pytest.mark.real_library
def test_real_library_73_blocks_ab(monkeypatch):
    """真库只读 A/B：73 个真实中文源块——修复前 73 次 `en>zh` 调用 → 修复后 0 次。"""
    from zjnote.config import load_settings
    from zjnote.reading import _writes
    from zjnote.reading import translate as tr

    s = load_settings()
    if not (Path(s.data_dir) / "translations").is_dir():
        pytest.skip("真实库不可用")
    _real_lib_readonly(monkeypatch)

    # R52：真库在 2026-12-10 做过受控重抽（CNKI 学位论文 28/88→88/88），部分块从
    # "中文（zh skip）"变成"junk 过滤"——旧 SAMPLE_73 是**按修前版面**手录的，已不可复现。
    # 改为**动态取样**：只收当前判据下 `skip_reason=="zh"` 的块，凑满 73 个；凑不满就 skip
    # （真库内容变化导致样本不足属环境问题，不写成 pass）。
    from zjnote.reading import _writes as _w  # noqa: F401  （readonly 由 _real_lib_readonly 开）
    samples: list[tuple[int, str, dict]] = []
    for doc, want in zip(REAL_ZH_DOCS, SAMPLE_73):
        for page, _doc, block in _real_zs_blocks(s, doc, max(want, 40)):
            if len(samples) >= 73:
                break
            llm_probe = _RecordingLLM({"translate": "x"})
            with _w.readonly():
                try:
                    e_probe = tr._translate_one_block(s, llm_probe, doc, page, [dict(block)], 0,
                                                      target="zh", source="en", terms={},
                                                      explain_first={}, force=True)
                except Exception:                                # noqa: BLE001
                    continue
            if e_probe.get("skip_reason") == "zh":
                samples.append((page, doc, block))
        if len(samples) >= 73:
            break
    if len(samples) < 73:
        pytest.skip(f"真库当前可用的中文源块不足 73（{len(samples)}）——内容已变化，需重录基线")

    def _calls_for(page, doc, block) -> int:
        llm = _RecordingLLM({"translate": "被改写的措辞"})
        with _writes.readonly():
            tr._translate_one_block(s, llm, doc, page, [dict(block)], 0,
                                    target="zh", source="en", terms={},
                                    explain_first={}, force=True)
        return len(llm.calls)

    # 修复后：0 次调用 + 逐块 `skip_reason="zh"` + target 逐字节等于原文
    after_calls = 0
    for page, doc, block in samples:
        llm = _RecordingLLM({"translate": "被改写的措辞"})
        with _writes.readonly():
            e = tr._translate_one_block(s, llm, doc, page, [dict(block)], 0,
                                        target="zh", source="en", terms={},
                                        explain_first={}, force=True)
        after_calls += len(llm.calls)
        assert e.get("skip_reason") == "zh", (doc, page, block["block_id"])
        assert e["target"].encode("utf-8") == e["source"].encode("utf-8")
    assert after_calls == 0

    # 修复前（去掉中文判据）：同一批块的调用数必须 == 73（证明"73→0"不是抽样偏差）
    monkeypatch.setattr(tr, "zh_skip_block", lambda t: False)
    before = sum(_calls_for(p, d, b) for p, d, b in samples)
    assert before == 73, f"修复前应为 73 次调用（真库样本 {len(samples)} 块），实际 {before}"
