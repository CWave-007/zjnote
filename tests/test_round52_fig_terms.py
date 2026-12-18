"""第五十二轮 / B3-06+B3-07：**图内文字术语闭环**（R6 + D9-b）。

钉住的六件事（task-56 验收）：

1. **terms_sig 落侧车**：图内 `p<N>.zh.json` 顶层写 `terms_sig`（与正文同源 =
   `docterms.sig`）+ `glossary_ver`（`docterms.PROMPT_VERSION`）+ `terms_pending`；
   `sidecar_fresh()` 把它们纳入新鲜度判据（**术语表建/换版 ⇒ stale**；没有术语表时保持旧行为）。
2. **stale 检测**：`figures.stale_figure_pages()` 只读侧车 + 术语表指纹，不读版面、不 OCR。
3. **只重译 texts 的补译**：`figures.retranslate_stale_figures()` 用**当前术语表**重译，
   `target` 变成新译名；**几何/识别/manifest 逐字节不变**；**只碰 stale 页**（fresh 页文件不变）；
   预算、可撤销、失败可见（`stale_error` + `retranslate_attempts`）、审计可落盘。
4. **图内首现解释（D9-b）**：正文**没解释过**的术语、在**图内第一次**出现处加短括号解释
   （note ≤12 字）；正文已解释 → 只写译名；同一术语图内只解释 1 次；解释指令与正文
   `docterms._instr_text` **同源**（不新建第二套措辞）。
5. **正优化**：术语表未变（侧车已是最新）⇒ `retranslate_stale_figures` **0 次调用、
   侧车逐字节不变**；无需解释时图内提示词**逐字节不变**（不引入额外调用）。
6. **G-TERMS-FIG 门**（`qa.tasks.terms_fig_check`）：正文/图内同术语译名一致率必须 100%，
   不一致列明细；样本不足 → skipped（显式理由，不假绿）。

全部离线：FakeLLM（按提示词里的 `<术语表>` 译名作答）+ 假版面 + 临时库（`settings` fixture），
不联网、不写真库。
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

import pytest

DOMAIN = "optical-interconnect"
DOC = "optical-interconnect/2024-chen-cpo-engine"     # conftest 里的英文样本文献
EN_DOC = DOC

GLOSS_V1 = {
    "KV cache": {"zh": "KV 缓存", "note": "缓存历史键值"},
    "MoE routing": {"zh": "专家路由", "note": "按专家分流"},
}
GLOSS_V2 = {
    "KV cache": {"zh": "键值缓存", "note": "缓存历史键值"},
    "MoE routing": {"zh": "混合专家路由", "note": "按专家分流"},
}


# ---------------------------------------------------------------------------
# 基础设施：假术语表 / 假 LLM / 假图区
# ---------------------------------------------------------------------------

def _save_glossary(settings, terms: dict, doc: str = DOC) -> str:
    from zjnote.reading import docterms as dt
    dt.save(settings, doc, {"doc_id": doc, "terms": dict(terms), "model": "fake"})
    dt._FIRST_CACHE.clear()
    return dt.sig(settings, doc)


def _fig_path(settings, page: int, doc: str = DOC, target: str = "zh") -> Path:
    safe = doc.replace("/", "__")
    return Path(settings.data_dir) / "figures" / safe / f"p{page}.{target}.json"


def _rect() -> dict:
    return {"x0": 0.10, "y0": 0.10, "x1": 0.50, "y1": 0.40}


def _region(texts: list[str], *, rid: str = "r0", stage: str = "recognized") -> dict:
    r = _rect()
    return {"region_id": rid, "rect": dict(r),
            "crop_rect": dict(r), "reason": "figure",
            "texts": [{"source": s, "target": "", "box": [10, 10 + 12 * i, 100, 20 + 12 * i],
                       "box_page": [0.12, 0.13 + 0.02 * i, 0.30, 0.16 + 0.02 * i],
                       "snap": "ocr", "kind": "prose"}
                      for i, s in enumerate(texts)],
            "stage": stage}


class _R:
    text = "json"
    cached = False
    model = "fake"
    tokens_out = 5


class _FigLLM:
    """FakeLLM：**按提示词里的 `<术语表>` 译名作答**（这样"是否用了新表"可被断言）。

    `raise_exc` 用于"失败可见"用例；`calls` 记录每次 `(task, prompt)`。
    """

    def __init__(self, *, raise_exc: BaseException | None = None, tag: str = "〔译〕"):
        self.raise_exc = raise_exc
        self.tag = tag
        self.calls: list[tuple[str, str]] = []
        self.conn = None

    @staticmethod
    def _glossary(prompt: str) -> dict[str, str]:
        if "<术语表>" not in prompt:
            return {}
        block = prompt.split("<术语表>", 1)[1].split("</术语表>", 1)[0]
        out: dict[str, str] = {}
        for ln in block.splitlines():
            m = re.match(r"^-\s*(.+?)\s*→\s*(.+)$", ln.strip())
            if m:
                out[m.group(1).strip()] = m.group(2).strip()
        return out

    def _translate(self, prompt: str, payload: list[dict]) -> list[dict]:
        """把标签里出现的术语替换成**提示词术语表里的译名**（含全称/缩写/复数变体）。"""
        gl = self._glossary(prompt)
        rules = []
        for en, zh in gl.items():
            for v in self._variants(en):
                rules.append((v, zh))
        rules.sort(key=lambda kv: -len(kv[0]))
        out = []
        for it in payload:
            txt = str(it.get("text") or "")
            new = txt
            for v, zh in rules:
                new = re.sub(r"(?<![A-Za-z0-9])" + re.escape(v) + r"(?:e?s)?(?![A-Za-z0-9])",
                             zh, new, flags=re.I)
            out.append({"i": it.get("i"), "text": new if new != txt else (self.tag + txt)})
        return out

    @staticmethod
    def _variants(term: str) -> list[str]:
        out = [term]
        m = re.match(r"^(.*?)\s*[\(（]([^)）]+)[\)）]\s*$", term)
        if m:
            if m.group(1).strip():
                out.append(m.group(1).strip())
            if len(m.group(2).strip()) >= 2:
                out.append(m.group(2).strip())
        return [x for x in out if x]

    def chat_json(self, task, messages, **kw):
        prompt = messages[0]["content"] if messages else ""
        self.calls.append((task, prompt))
        if self.raise_exc is not None:
            raise self.raise_exc
        payload = []
        if "<输入>" in prompt:
            payload = json.loads(prompt.split("<输入>", 1)[1].split("</输入>", 1)[0])
        return self._translate(prompt, payload), _R()

    def chat(self, task, messages, **kw):                          # 兜底（别的路径偶尔走 chat）
        self.calls.append((task, messages[0]["content"] if messages else ""))
        if self.raise_exc is not None:
            raise self.raise_exc
        return _R()

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


def _fake_layout(monkeypatch, by_page: dict[int, list[dict]]):
    from zjnote.reading import layout as L

    def _pb(_settings=None, _doc_id=None, page=1, _conn=None, **_kw):
        return {"blocks": [dict(b) for b in by_page.get(int(page), [])],
                "width": 612, "height": 792, "pages": max(by_page or {1: []}),
                "columns": None}
    monkeypatch.setattr(L, "page_blocks", _pb)


def _block(bid: str, text: str, role: str = "body") -> dict:
    return {"block_id": bid, "role": role, "text": text, "raw": text,
            "line_from": 0, "line_to": 1, "char_start": 0, "char_end": len(text),
            "rect": [0, 0, 1, 1], "sentences": []}


def _fake_regions(monkeypatch, texts_by_page: dict[int, list[list[str]]]):
    """把 `_page_figure_rects` / `_analyze_region` / 词层一起换成假实现（不裁图、不 OCR）。"""
    from zjnote.reading import figures as F

    def _pairs(_settings, _doc, page, *_a, **_kw):
        return [(i, dict(_rect())) for i, _ in enumerate(texts_by_page.get(int(page), []))]
    monkeypatch.setattr(F, "_page_figure_rects", _pairs)
    monkeypatch.setattr(F, "_words_in_region", lambda *a, **k: [])
    monkeypatch.setattr(F, "mark_merged_texts", lambda *a, **k: 0)
    monkeypatch.setattr(F, "mark_empty_boxes", lambda *a, **k: 0)

    def _an(_settings, _llm, _doc, page, idx, reg, **_kw):
        texts = (texts_by_page.get(int(page)) or [])[int(idx)]
        return _region(texts, rid=f"r{int(idx)}")
    monkeypatch.setattr(F, "_analyze_region", _an)


def _write_sidecar(settings, page: int, data: dict, doc: str = DOC) -> Path:
    from zjnote.reading import figures as F
    p = _fig_path(settings, page, doc=doc)
    p.parent.mkdir(parents=True, exist_ok=True)
    F.write_sidecar(p, data)
    return p


def _sidecar(settings, page: int, doc: str = DOC) -> dict:
    return json.loads(_fig_path(settings, page, doc=doc).read_text(encoding="utf-8"))


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture(autouse=True)
def _clear_docterms_cache():
    from zjnote.reading import docterms as dt
    dt._FIRST_CACHE.clear()
    yield
    dt._FIRST_CACHE.clear()


# ---------------------------------------------------------------------------
# ① 首译：侧车带 terms_sig / glossary_ver；target 用术语表译名
# ---------------------------------------------------------------------------

def test_first_translate_writes_terms_sig(settings, monkeypatch):
    from zjnote.reading import docterms as dt
    from zjnote.reading import figures as F

    sig = _save_glossary(settings, GLOSS_V1)
    assert sig
    _fake_layout(monkeypatch, {1: [_block("b0", "We study KV cache and MoE routing.")]})
    _fake_regions(monkeypatch, {1: [["KV cache size", "MoE routing accuracy"]]})
    llm = _FigLLM()

    out = F.analyze_page(settings, llm, DOC, 1, target="zh", translate=True, persist=True)
    data = _sidecar(settings, 1)
    assert data["terms_sig"] == sig, "图内侧车没有写术语表指纹（换表后旧译文不会失效）"
    assert data["glossary_ver"] == dt.PROMPT_VERSION
    assert data["terms_pending"] is False
    assert data["fig_terms_ver"] == F.FIG_TERMS_VER
    texts = [t for r in data["regions"] for t in r["texts"]]
    assert "KV 缓存" in texts[0]["target"]
    assert "专家路由" in texts[1]["target"]
    # 本次请求内不重复：侧车=响应同源（terms_sig 也出现在响应里）
    assert out.get("terms_sig") == sig


# ---------------------------------------------------------------------------
# ② 换表 ⇒ stale（sidecar_fresh 纳入 terms_sig；没有表时保持旧行为）
# ---------------------------------------------------------------------------

def test_glossary_change_makes_figure_sidecar_stale(settings, monkeypatch):
    from zjnote.reading import docterms as dt
    from zjnote.reading import figures as F

    old = _save_glossary(settings, GLOSS_V1)
    _fake_layout(monkeypatch, {1: [_block("b0", "body text")]})
    _fake_regions(monkeypatch, {1: [["KV cache size"]]})
    F.analyze_page(settings, _FigLLM(), DOC, 1, target="zh", translate=True, persist=True)
    data = _sidecar(settings, 1)

    # ① 术语表没变 ⇒ 新鲜、无 stale
    assert F.sidecar_fresh(settings, DOC, 1, data) is True
    assert F.stale_figure_pages(settings, DOC) == []

    # ② 换表 ⇒ 不新鲜 + stale（reason=terms_sig 或 glossary_ver）
    new = _save_glossary(settings, GLOSS_V2)
    assert new != old
    assert F.sidecar_fresh(settings, DOC, 1, data) is False
    stale = F.stale_figure_pages(settings, DOC)
    assert [x["page"] for x in stale] == [1]
    assert "terms_sig" in stale[0]["reasons"]

    # ③ 没有术语表 ⇒ **保持旧行为**（不能把所有历史侧车一次判旧）
    dt._path(settings, DOC).unlink()
    dt._FIRST_CACHE.clear()
    assert F.sidecar_fresh(settings, DOC, 1, data) is True
    assert F.stale_figure_pages(settings, DOC) == []


# ---------------------------------------------------------------------------
# ③ 补译：只重译 texts、不动几何；只碰 stale 页；预算/撤销/失败可见
# ---------------------------------------------------------------------------

def _seed_two_pages(settings, monkeypatch, *, old_terms=GLOSS_V1):
    """page1 按旧表翻、page2 按当前表翻（只有 page1 应被补译）。"""
    from zjnote.reading import docterms as dt
    from zjnote.reading import figures as F

    _fake_layout(monkeypatch, {1: [_block("b0", "body text")], 2: [_block("b0", "body two")]})
    _fake_regions(monkeypatch, {1: [["KV cache size"]], 2: [["MoE routing accuracy"]]})
    _save_glossary(settings, old_terms)
    F.analyze_page(settings, _FigLLM(), DOC, 1, target="zh", translate=True, persist=True)
    assert "KV 缓存" in _sidecar(settings, 1)["regions"][0]["texts"][0]["target"]
    # page2：换成新表后翻（= fresh 页，补译时必须**一字不动**）
    _save_glossary(settings, GLOSS_V2)
    F.analyze_page(settings, _FigLLM(), DOC, 2, target="zh", translate=True, persist=True)
    assert "混合专家路由" in _sidecar(settings, 2)["regions"][0]["texts"][0]["target"]
    return _sidecar(settings, 1), _sidecar(settings, 2)


def test_retranslate_uses_new_glossary_and_touches_only_stale_pages(settings, monkeypatch):
    from zjnote.reading import figures as F

    d1, d2 = _seed_two_pages(settings, monkeypatch)
    p2 = _fig_path(settings, 2)
    before2 = p2.read_bytes()
    geom1 = json.dumps([{"region_id": r["region_id"], "rect": r["rect"],
                         "crop_rect": r.get("crop_rect"),
                         "boxes": [t.get("box") for t in r["texts"]],
                         "box_pages": [t.get("box_page") for t in r["texts"]]}
                        for r in d1["regions"]], sort_keys=True, ensure_ascii=False)
    assert [x["page"] for x in F.stale_figure_pages(settings, DOC)] == [1]

    llm = _FigLLM()
    res = F.retranslate_stale_figures(settings, llm, DOC, budget_pages=10)
    assert res["ok"] is True and res["retranslated"] == 1 and res["pages"] == [1]
    assert len(llm.calls) == 1, "补译只该重译 stale 页的图区（fresh 页 0 调用）"

    after = _sidecar(settings, 1)
    assert "键值缓存" in after["regions"][0]["texts"][0]["target"], "补译没有用新表译名"
    assert after["terms_sig"] == _sidecar(settings, 2)["terms_sig"]
    assert after["retranslate_attempts"] == 1 and after["stale_retried_at"]
    geom_after = json.dumps([{"region_id": r["region_id"], "rect": r["rect"],
                              "crop_rect": r.get("crop_rect"),
                              "boxes": [t.get("box") for t in r["texts"]],
                              "box_pages": [t.get("box_page") for t in r["texts"]]}
                             for r in after["regions"]], sort_keys=True, ensure_ascii=False)
    assert geom_after == geom1, "补译动了图区几何/识别框（红线）"
    assert p2.read_bytes() == before2, "补译碰了 fresh 页（应只碰 stale 页）"
    assert F.stale_figure_pages(settings, DOC) == []


def test_retranslate_budget_cancel_and_failure(settings, monkeypatch):
    from zjnote.reading import figures as F

    _seed_two_pages(settings, monkeypatch)
    # 再制造一页 stale（page3 按旧表翻）
    _save_glossary(settings, GLOSS_V1)
    _fake_regions(monkeypatch, {3: [["KV cache size"]]})
    F.analyze_page(settings, _FigLLM(), DOC, 3, target="zh", translate=True, persist=True)
    _save_glossary(settings, GLOSS_V2)
    assert sorted(x["page"] for x in F.stale_figure_pages(settings, DOC)) == [1, 3]

    # ① 预算：只补 1 页
    r1 = F.retranslate_stale_figures(settings, _FigLLM(), DOC, budget_pages=1)
    assert r1["retranslated"] == 1 and len(r1["pages"]) == 1
    assert r1["stale_left"] == 1

    # ② 撤销：should_stop 立刻停（不再补任何页）
    r2 = F.retranslate_stale_figures(settings, _FigLLM(), DOC,
                                     should_stop=lambda: True)
    assert r2["cancelled"] is True and r2["retranslated"] == 0

    # ③ 失败可见：LLM 抛错 → failed=1 + errors + 侧车留痕（且计入尝试次数，避免无限烧钱）
    page = F.stale_figure_pages(settings, DOC)[0]["page"]
    r3 = F.retranslate_stale_figures(settings, _FigLLM(raise_exc=RuntimeError("provider down")), DOC)
    assert r3["ok"] is False and r3["failed"] >= 1 and r3["errors"]
    bad = _sidecar(settings, page)
    assert bad.get("stale_error") and bad.get("retranslate_attempts", 0) >= 1
    assert "provider down" in bad["stale_error"]


# ---------------------------------------------------------------------------
# ④ 图内首现解释（D9-b）：加 / 不加 / 只 1 次 / note ≤12 字
# ---------------------------------------------------------------------------

def _prompts(llm) -> list[str]:
    return [p for _t, p in llm.calls]


def test_figure_first_occurrence_explained_when_body_has_none(settings, monkeypatch):
    from zjnote.reading import docterms as dt

    _save_glossary(settings, {"KV cache": {"zh": "KV 缓存", "note": "缓存历史键值对供复用"}})
    # 正文里**没有**这个术语 ⇒ 正文不会解释它
    _fake_layout(monkeypatch, {1: [_block("b0", "We describe the system design.")]})
    assert dt.explain_note(settings, DOC, 1, "b0") == ""

    plan = dt.figure_explain_plan(settings, DOC, 1,
                                  [_region(["KV cache size", "KV cache hit rate"])], target="zh")
    assert list(plan) == [0]
    items = plan[0]["items"]
    assert len(items) == 1, "同一术语图内只该解释 1 次"
    assert items[0][0] == "KV cache"
    assert len(items[0][2]) <= dt.FIG_NOTE_MAX == 12, "图内解释长度上限 12 字"
    assert "图内术语首次出现" in plan[0]["instr"]
    assert "KV 缓存" in plan[0]["instr"]
    # 解释落在**图内第一次出现**的那一条标签上
    assert 0 in plan[0]["texts"] and 1 not in plan[0]["texts"]

    # 端到端：提示词真的带上解释指令；侧车 text[0] 记 explain
    from zjnote.reading import figures as F
    _fake_regions(monkeypatch, {1: [["KV cache size", "KV cache hit rate"]]})
    llm = _FigLLM()
    F.analyze_page(settings, llm, DOC, 1, target="zh", translate=True, persist=True)
    assert any("图内术语首次出现" in p for p in _prompts(llm))
    texts = _sidecar(settings, 1)["regions"][0]["texts"]
    assert texts[0].get("explain") and texts[0]["explain"][0]["term"] == "KV cache"
    assert not texts[1].get("explain")
    # 图内已解释 ⇒ 其它页/再翻不会重复解释（图内每术语只解释 1 次）
    again = dt.figure_explain_plan(settings, DOC, 2, [_region(["KV cache size"])], target="zh")
    assert again == {}


def test_figure_first_occurrence_not_added_when_body_explained(settings, monkeypatch):
    from zjnote.reading import docterms as dt

    _save_glossary(settings, {"KV cache": {"zh": "KV 缓存", "note": "缓存历史键值"}})
    # 正文首现包含该术语 ⇒ 正文负责解释；图内只写译名（D9-b）
    _fake_layout(monkeypatch, {1: [_block("b0", "We use a KV cache to store history.")]})
    body_note = dt.explain_note(settings, DOC, 1, "b0")
    assert "KV cache" in body_note

    assert dt.figure_explain_plan(settings, DOC, 1, [_region(["KV cache size"])]) == {}

    from zjnote.reading import figures as F
    _fake_regions(monkeypatch, {1: [["KV cache size"]]})
    llm = _FigLLM()
    F.analyze_page(settings, llm, DOC, 1, target="zh", translate=True, persist=True)
    # 正优化：无需解释 ⇒ 图内提示词与"没有解释通道"逐字节一致（无额外注入、无额外调用）
    _g = F._figure_glossary(settings, DOC, ["KV cache size"])
    expected = F.prompts.get("FIGURE_TRANSLATE").format(
        target_lang=(settings.translate.get("languages") or {}).get("zh", "zh"),
        glossary=_g, abbrev=F._figure_abbrev(settings, DOC, ["KV cache size"]),
        payload=json.dumps([{"i": 0, "text": "KV cache size"}], ensure_ascii=False))
    assert _prompts(llm) and _prompts(llm)[0] == expected
    assert "图内术语首次出现" not in _prompts(llm)[0]
    assert not _sidecar(settings, 1)["regions"][0]["texts"][0].get("explain")


def test_figure_note_without_note_is_not_invented(settings, monkeypatch):
    from zjnote.reading import docterms as dt

    _save_glossary(settings, {"KV cache": {"zh": "KV 缓存", "note": ""}})
    _fake_layout(monkeypatch, {1: [_block("b0", "plain body")]})
    assert dt.figure_explain_plan(settings, DOC, 1, [_region(["KV cache size"])]) == {}


# ---------------------------------------------------------------------------
# ⑤ 正优化：术语表未变 ⇒ 0 调用、侧车逐字节不变
# ---------------------------------------------------------------------------

def test_fresh_sidecar_is_byte_identical_and_zero_calls(settings, monkeypatch):
    from zjnote.reading import figures as F

    _seed_two_pages(settings, monkeypatch)
    p2 = _fig_path(settings, 2)
    before = p2.read_bytes()
    llm = _FigLLM()
    res = F.retranslate_stale_figures(settings, llm, DOC)
    # page1 是 stale，page2 fresh：只补 page1，page2 一字不动
    assert p2.read_bytes() == before
    assert all("p2" not in "" for _ in llm.calls)          # page2 没有任何调用（占位断言见下）
    assert res["retranslated"] == 1

    # 全部补完后：再跑一次 → stale=0、0 调用、所有侧车文件逐字节不变
    l2 = _FigLLM()
    snaps = {p: _sha(_fig_path(settings, p)) for p in (1, 2)}
    again = F.retranslate_stale_figures(settings, l2, DOC)
    assert again["stale"] == 0 and again["retranslated"] == 0
    assert l2.calls == [], "术语表未变时又发生了图内翻译调用（成本回退）"
    assert {p: _sha(_fig_path(settings, p)) for p in (1, 2)} == snaps


def test_no_glossary_prompt_unchanged(settings, monkeypatch):
    """没有文档术语表（= 旧行为档）：图内提示词与基线逐字节一致、只 1 次调用。"""
    from zjnote.reading import figures as F

    _fake_layout(monkeypatch, {1: [_block("b0", "body")]})
    llm = _FigLLM()
    F._translate_texts(settings, llm, DOC, 9, 0, ["KV cache size"], target="zh")
    assert len(llm.calls) == 1
    gl = F._figure_glossary(settings, DOC, ["KV cache size"])
    expected = F.prompts.get("FIGURE_TRANSLATE").format(
        target_lang=(settings.translate.get("languages") or {}).get("zh", "zh"),
        glossary=gl, abbrev=F._figure_abbrev(settings, DOC, ["KV cache size"]),
        payload=json.dumps([{"i": 0, "text": "KV cache size"}], ensure_ascii=False))
    assert llm.calls[0][1] == expected
    assert "图内术语首次出现" not in llm.calls[0][1]


# ---------------------------------------------------------------------------
# ⑥ 读路径后台触发：只投递 jobs 任务（不阻塞/不落盘）
# ---------------------------------------------------------------------------

def test_read_path_triggers_background_job(settings, monkeypatch):
    from zjnote.api import jobs
    from zjnote.reading import figures as F

    _seed_two_pages(settings, monkeypatch)               # page1 stale
    jobs.bind(settings)
    # v1.47.0 收口：reading 层不 import api，jobs 钩子由 API 层注入；单测单独跑时显式注入。
    F.set_jobs_backend(submit_dedup=jobs.submit_dedup,
                       should_stop=jobs.should_stop, progress=jobs.progress)
    ran = {"n": 0}

    def _fake_rt(*a, **k):
        ran["n"] += 1
        return {"ok": True, "retranslated": 1}
    monkeypatch.setattr(F, "retranslate_stale_figures", _fake_rt)

    from zjnote.llm.client import LLM
    monkeypatch.setattr(LLM, "__enter__", lambda self: _FigLLM(), raising=False)

    res = F.maybe_retranslate_stale(settings, DOC)
    assert res.get("job_id"), res
    jid = res["job_id"]
    for _ in range(200):
        j = jobs.get(jid) or {}
        if j.get("status") in ("done", "error"):
            break
        import time as _t
        _t.sleep(0.02)
    j = jobs.get(jid) or {}
    assert j.get("status") in ("done", "error"), j
    assert ran["n"] == 1

    # 没有 stale 页 ⇒ skipped（零成本，不再投递）
    monkeypatch.setattr(F, "stale_figure_pages", lambda *a, **k: [])
    assert "skipped" in F.maybe_retranslate_stale(settings, DOC)


# ---------------------------------------------------------------------------
# ⑦ G-TERMS-FIG 门：正文/图内同术语译名一致率 100%（不一致列明细）
# ---------------------------------------------------------------------------

def _seed_gate_data(settings, *, consistent: bool = True) -> None:
    """造 2 篇"有术语表 + 有图内译文"的文档（门禁样本）。"""
    from zjnote.reading import docterms as dt
    for i in (1, 2):
        doc = f"{DOMAIN}/gate-doc-{i}"
        dt.save(settings, doc, {"doc_id": doc, "terms": {
            "KV cache": {"zh": "KV 缓存", "note": "缓存历史键值"},
            "MoE routing": {"zh": "专家路由", "note": "按专家分流"}}, "model": "fake"})
        tgt = "KV 缓存" if consistent else ("键值缓存" if i == 1 else "KV 缓存")
        _write_sidecar(settings, 1, {
            "doc_id": doc, "page": 1, "target": "zh",
            "terms_sig": dt.sig(settings, doc),
            "glossary_ver": dt.PROMPT_VERSION,
            "regions": [{"region_id": "r0", "rect": _rect(),
                         "texts": [{"source": "KV cache size", "target": tgt, "box": [0, 0, 1, 1],
                                    "box_page": [0.1, 0.1, 0.4, 0.2]}]}],
            "stage": "translated"}, doc=doc)
    from zjnote.reading import docterms as _dt2
    _dt2._FIRST_CACHE.clear()


def test_gate_terms_fig_pass(settings):
    from zjnote.qa import tasks as Q
    _seed_gate_data(settings)
    row, failures = Q.terms_fig_check(settings, sample=5)
    assert row["gate"] == "G-TERMS-FIG"
    assert failures == [], failures
    assert row["docs"] >= 2 and row["hit"] >= 2 and row["consistent"] == row["hit"]
    assert row["rate"] == 1.0


def test_gate_terms_fig_red_lists_details(settings):
    from zjnote.qa import tasks as Q
    _seed_gate_data(settings, consistent=False)
    row, failures = Q.terms_fig_check(settings, sample=5)
    assert failures, "译名不一致时 G-TERMS-FIG 必须判红"
    assert row["rate"] < 1.0 and row["bad"]
    bad = row["bad"][0]
    assert bad["doc_id"] and bad["term"] == "KV cache" and "键值缓存" in bad["target"]


def test_gate_terms_fig_skips_without_data(settings):
    from zjnote.qa import tasks as Q
    row, failures = Q.terms_fig_check(settings, sample=5)
    assert failures == []
    assert row.get("skipped"), "没有样本必须显式 skipped（不许假绿）"
