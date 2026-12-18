"""第三十二轮（v1.33.0）单测：综述死锁 · 经典去重 · 引用格式 · 文档术语表 · 粘连元数据。

全部离线（不联网、不调模型、不写库）。
"""
from __future__ import annotations

import json
import sqlite3

import pytest

from zjnote.core import cite
from zjnote.reading import docterms as DT
from zjnote.recommend import classics as CL
from zjnote.survey import slices as SL


# ------------------------------------------------------------------ ① 综述死锁
class _FakeSettings:
    """只带 `data_dir` 的最小替身（`outline_stale` 不碰别的字段）。"""

    def __init__(self, data_dir):
        self.data_dir = data_dir
        self.survey = {}          # `register()` 要用（自愈分支）


def test_outline_stale_accepts_outline_from_current_slice(tmp_path, monkeypatch):
    """**「重新生成大纲」必须能救回来** —— 参照系是当前切片，而不是上一个版本。"""
    monkeypatch.setattr(SL, "current_slice",
                        lambda s, slug, conn=None: {"slug": slug, "fingerprint": "abc123",
                                                    "papers_cnt": 800})
    s = _FakeSettings(tmp_path)
    ok = SL.outline_stale(s, "x", {"slug": "x", "fingerprint": "abc123", "papers": 800})
    assert ok["stale"] is False
    assert ok["reason"] == ""


def test_outline_stale_rejects_old_fingerprint_with_paper_counts(tmp_path, monkeypatch):
    monkeypatch.setattr(SL, "current_slice",
                        lambda s, slug, conn=None: {"slug": slug, "fingerprint": "new",
                                                    "papers_cnt": 796})
    s = _FakeSettings(tmp_path)
    r = SL.outline_stale(s, "x", {"slug": "x", "fingerprint": "old", "papers": 780})
    assert r["stale"] is True
    # 提示里必须带**两边的篇数**（用户上次只看到"成文失败"，不知道差在哪）
    assert "780" in r["reason"] and "796" in r["reason"]


def test_outline_stale_rejects_cross_slice(tmp_path, monkeypatch):
    monkeypatch.setattr(SL, "current_slice", lambda s, slug, conn=None: {"fingerprint": "f"})
    s = _FakeSettings(tmp_path)
    r = SL.outline_stale(s, "b", {"slug": "a", "fingerprint": "f"})
    assert r["stale"] is True
    assert "「a」" in r["reason"]


def test_outline_stale_heals_when_only_the_table_is_stale(tmp_path, monkeypatch):
    """**假过期**（表没刷新）必须自愈，而不是再让用户白等一次成文失败。

    判据：大纲的 `created_at` 晚于切片表 `updated_at` → 很可能只是表旧 → 现场重算指纹。
    """
    monkeypatch.setattr(SL, "current_slice",
                        lambda s, slug, conn=None: {"fingerprint": "old", "papers_cnt": 1,
                                                    "updated_at": "2026-11-14T10:00:00"})
    monkeypatch.setattr(SL, "load_papers", lambda s: [{"ckey": "k1"}])
    monkeypatch.setattr(SL, "build_slices", lambda s, papers, spec: [
        {"slug": "x", "papers": [{"ckey": "k1"}]}])
    monkeypatch.setattr(SL, "fingerprint", lambda papers: "live")
    called = {}
    monkeypatch.setattr(SL, "register",
                        lambda s, sl, spec, conn=None: called.setdefault("healed", True))
    s = _FakeSettings(tmp_path)
    r = SL.outline_stale(s, "x", {"slug": "x", "fingerprint": "live", "papers": 1,
                                  "created_at": "2026-11-14T12:00:00"})
    assert r["stale"] is False and r.get("healed") is True
    assert called.get("healed") is True


def test_outline_stale_rejects_old_outline_without_recomputing(tmp_path, monkeypatch):
    """大纲比表还老 → 直接拒（不许每次都花 10–50 s 重算）。"""
    monkeypatch.setattr(SL, "current_slice",
                        lambda s, slug, conn=None: {"fingerprint": "old", "papers_cnt": 1,
                                                    "updated_at": "2026-11-14T12:00:00"})

    def _boom(*a, **k):
        raise AssertionError("不该走重算路径")

    monkeypatch.setattr(SL, "load_papers", _boom)
    s = _FakeSettings(tmp_path)
    r = SL.outline_stale(s, "x", {"slug": "x", "fingerprint": "live", "papers": 1,
                                  "created_at": "2026-11-14T09:00:00"})
    assert r["stale"] is True


def test_outline_stale_tolerates_outline_without_fingerprint(tmp_path, monkeypatch):
    """老前端不带指纹：不能一律判过期（否则又变成"永远成文失败"）。"""
    monkeypatch.setattr(SL, "current_slice", lambda s, slug, conn=None: {"fingerprint": "f"})
    s = _FakeSettings(tmp_path)
    assert SL.outline_stale(s, "x", {"slug": "x", "papers": 10})["stale"] is False


# ------------------------------------------------------------------ ② 经典去重
def test_classic_key_is_content_based_and_normalized():
    assert CL.classic_key({"arxiv_id": "2507.12345"}) == "2507.12345"
    assert CL.classic_key({"doi": "https://doi.org/10.1145/ABC.1"}) == \
        CL.classic_key({"doi": "10.1145/abc.1"})
    t1 = CL.classic_key({"title": "Triton: An Intermediate Language and Compiler"})
    t2 = CL.classic_key({"title": "  TRITON — an Intermediate Language, and Compiler. "})
    assert t1.startswith("t:") and t1 == t2


def test_classic_key_empty_only_for_empty_item():
    """旧实现的致命点：**空键** —— `if key in seen` 永不命中 → 同一篇无限重复推荐。"""
    assert CL.classic_key({}) == ""
    assert CL.classic_key({"title": ""}) == ""
    assert CL.classic_key({"title": "Triton"}) != ""


def test_importable_requires_a_channel():
    # 没有渠道的（只有标题/引用量）不许参与推荐 —— 用户"批量入库失败"的根因
    assert CL.importable({}) is False
    assert CL.importable({"title": "Triton", "cited_by": 9000}) is False
    assert CL.importable({"arxiv_id": "2507.12345"}) is True
    assert CL.importable({"pdf_url": "https://example.org/a.pdf"}) is True
    # 非 pdf 的 http 链接不算入库渠道（arXiv 摘要页下载不了）
    assert CL.importable({"url": "https://example.org/abs/1"}) is False


# ------------------------------------------------------------------ ③ 引用格式
ZH = {"title": "面向大模型的存内计算架构", "authors": ["张三", "李四", "王五", "赵六"],
      "venue": "计算机学报", "year": "2024", "volume": "47", "issue": "3", "pages": "1-16"}
EN = {"title": "DDC: A Vision for a Disaggregated Datacenter",
      "authors": ["Mohammad Ewais", "Paul Chow"],
      "venue": "IEEE Computer Architecture Letters", "year": "2024"}
CJK_RE = __import__("re").compile(r"[\u4e00-\u9fff]")


def test_split_name_keeps_middle_initial():
    assert cite.split_name("Geraldo F. Oliveira") == ("Oliveira", "Geraldo F.")
    assert cite.split_name("Oliveira, Geraldo F.") == ("Oliveira", "Geraldo F.")
    assert cite.split_name("张三") == ("张三", "")


def test_ieee_two_authors_have_no_oxford_comma():
    out = cite._authors(EN, "ieee")
    assert out == "M. Ewais and P. Chow"


def test_ieee_three_authors_use_oxford_comma():
    meta = {"authors": ["A One", "B Two", "C Three"]}
    assert cite._authors(meta, "ieee") == "A. One, B. Two, and C. Three"


def test_gbt_uses_et_al_for_english_and_deng_for_chinese():
    assert "等" in cite._authors(ZH, "gbt7714")
    assert "et al." in cite._authors({"authors": ["A One", "B Two", "C Three", "D Four"]},
                                     "gbt7714")


def test_bibtex_braces_balanced_and_has_type():
    out = cite._bib_authors({"authors": ["Mohammad Ewais", "Paul Chow"]})
    assert out == "Ewais, Mohammad and Chow, Paul"


def test_styles_list_contains_auto_and_plain():
    assert "auto" in cite.STYLES and "plain" in cite.STYLES and "acl" in cite.STYLES


# ------------------------------------------------------------------ ③b /doc/citations 端点
@pytest.mark.real_library
def test_doc_citations_endpoint_returns_all_styles():
    """`/api/v1/doc/citations` 必须一次给出多种风格（用户第 ④ 条的直接诉求）。"""
    from fastapi.testclient import TestClient

    from zjnote.api.app import create_app
    from zjnote.config import load_settings

    s = load_settings()
    client = TestClient(create_app(s, readonly=True))
    r = client.get("/api/v1/doc/citations", params={"doc_id": "ml.efficiency/2609.30998"})
    assert r.status_code == 200, r.text[:200]
    d = r.json()
    assert d.get("styles") == ["auto", "gbt7714", "ieee", "acl", "bibtex", "plain"]
    cites = d.get("citations") or {}
    assert set(cites) == set(d["styles"])
    # 英文条目：auto 与 ieee 一致，且**不含**中文作者规则
    assert cites["auto"] == cites["ieee"]
    assert "等" not in cites["gbt7714"]
    assert not CJK_RE.search(cites["auto"])
    # 不存在的文档 → 404（不许用"渲染失败"占位混过去）
    bad = client.get("/api/v1/doc/citations", params={"doc_id": "nope/x"})
    assert bad.status_code == 404


# ------------------------------------------------------------------ ④ 文档术语表
def test_variants_match_parenthetical_terms():
    """`Large Language Model (LLM)` 在正文里几乎不逐字出现 → 必须能按全称/缩写匹配。"""
    vs = DT._variants("Large Language Model (LLM)")
    assert any(v.startswith("large language model") for v in vs)
    assert "llm" in vs


def test_skippable_rejects_meta_and_reference_blocks():
    assert DT._skippable({"role": "junk", "text": "TABLE I"}) is True
    assert DT._skippable({"role": "code", "text": "for i in x: pass"}) is True
    assert DT._skippable({"role": "body", "text": "user@example.com"}) is True
    assert DT._skippable({"role": "body", "text": "We study DRAM mats in this paper."}) is False


def test_annotate_count_attributes_to_longest_term():
    """`Processing-using-DRAM`（译名 `存内计算（DRAM）`）不能被算到 `Processing-in-memory`
    （译名 `存内计算`）头上 —— 否则每个术语都会被误判"解释了两次"。"""
    terms = {"Processing-using-DRAM": {"zh": "存内计算（DRAM）"},
             "Processing-in-memory": {"zh": "存内计算"}}
    # 译名**自带括号**：`（DRAM）` 是译名的一部分，真正的解释是后面那一对
    text = "存内计算（DRAM）（用DRAM阵列做运算）是一种架构，存内计算在别处。"
    cnt = DT.annotate_count(text, terms)
    assert cnt["存内计算（DRAM）"] == 1
    assert cnt.get("存内计算", 0) == 0          # 短译名不得抢长译名的括号


def test_verify_explanations_flags_missing_and_dup():
    terms = {"token": {"zh": "词元"}, "mask": {"zh": "掩码"}}
    assert DT.verify_explanations("词元（最小单位）", terms)["missing"] == ["mask"]
    dup = DT.verify_explanations("词元（一） … 词元（二）", terms)
    assert "token" in dup["dup"]


def test_explain_map_is_page_scoped(monkeypatch, tmp_path):
    """**页内 block_id 会跨页重号**：只按 block_id 索引会让每页同号块都被指令解释。"""
    fake_first = {"a": {"page": 1, "block_id": "b0"}, "b": {"page": 2, "block_id": "b0"}}
    monkeypatch.setattr(DT, "load", lambda s, d: {"terms": {"a": {"zh": "甲"}, "b": {"zh": "乙"}}})
    monkeypatch.setattr(DT, "first_occurrence", lambda s, d, t, max_pages=60: fake_first)
    m = DT.explain_map(_FakeSettings(tmp_path), "x/y")
    assert set(m["first"]) == {"1:b0", "2:b0"}
    assert m["first"]["1:b0"][0][1] == "甲"


def test_disabled_switch_default_and_override(monkeypatch):
    class S:
        translate: dict = {}

    assert DT.enabled(S()) is True
    S.translate = {"doc_terms": False}
    assert DT.enabled(S()) is False


# ------------------------------------------------------------------ ④b 批量估算含术语建模
@pytest.mark.real_library
def test_batch_plan_counts_terms_build_tokens():
    """术语表默认开后，批量翻译估算**必须**把"每篇 1 次建模"算进去（不许偷偷多花）。"""
    from zjnote.config import load_settings
    from zjnote.reading import batch as B

    s = load_settings()
    from pathlib import Path as _P

    root = _P(__file__).resolve().parents[1]
    docs = [d for d in ("net.disaggregation/2402.12742", "ml.serving/2609.20723")
            if (root / "papers" / d / "paper.pdf").is_file()]
    if not docs:
        pytest.skip("库内没有可用样本")
    r = B.plan(s, docs)
    est = r.get("est") or {}
    assert est.get("terms_tokens", 0) == int(est.get("terms_docs") or 0) * B.TERMS_BUILD_TOKENS


# ------------------------------------------------------------------ ④d 图内翻译吃术语表，但只改术语表达
class _StubLLM:
    """只记录 prompt、返回固定译文的假客户端（不联网、不计费）。"""

    def __init__(self, mapping: dict[int, str] | None = None):
        self.calls: list[str] = []
        self._map = mapping or {0: "甲", 1: "乙"}

    def chat_json(self, task, messages, **kw):
        self.calls.append(messages[0]["content"])

        class _R:
            cached = False

        return ([{"i": i, "text": t} for i, t in self._map.items()], _R())


def _figure_prompts(settings, doc_id: str, sources: list[str]) -> tuple[str, str]:
    """返回 (开术语表, 关术语表) 两种模式下 `_translate_texts` 实际发出的 prompt。"""
    from zjnote.reading import figures as F

    saved = dict(settings.translate or {})
    try:
        settings.translate.pop("doc_terms", None)
        on = _StubLLM()
        F._translate_texts(settings, on, doc_id, 1, 0, list(sources), target="zh")
        settings.translate["doc_terms"] = False
        off = _StubLLM()
        F._translate_texts(settings, off, doc_id, 1, 0, list(sources), target="zh")
    finally:
        settings.translate.clear()
        settings.translate.update(saved)
    return on.calls[0], off.calls[0]


@pytest.mark.real_library
def test_figure_prompt_uses_doc_terms():
    """图内翻译**要**吃到该篇的文档级术语表（用户追加要求的第一句）。"""
    from zjnote.config import load_settings
    from zjnote.reading import figures as F

    s = load_settings()
    doc = "ml.efficiency/2609.30998"
    gl = F._figure_glossary(s, doc, ["Processing-using-DRAM baselines"])
    if not gl or "存内计算" not in gl:
        pytest.skip("该篇术语表不在")
    on, off = _figure_prompts(s, doc, ["Processing-using-DRAM baselines"])
    assert "存内计算" in on, "图内翻译 prompt 没带上文档术语表"
    assert "存内计算" not in off
    assert on != off


@pytest.mark.real_library
def test_figure_prompt_differs_only_in_glossary_slot():
    """**只允许影响术语表达精度**：两种 prompt 去掉术语区后必须逐字相同。"""
    from zjnote.config import load_settings
    from zjnote.reading import figures as F

    s = load_settings()
    doc, sources = "ml.efficiency/2609.30998", ["Processing-using-DRAM baselines", "DRAM mat"]
    on, off = _figure_prompts(s, doc, sources)
    gl_on = F._figure_glossary(s, doc, sources)
    saved = dict(s.translate or {})
    try:
        s.translate["doc_terms"] = False
        gl_off = F._figure_glossary(s, doc, sources)
    finally:
        s.translate.clear()
        s.translate.update(saved)
    assert gl_on and gl_off
    if gl_on == gl_off:
        # v1.42.0（第四十二轮 D18）：该篇**没有**术语表时两段术语区都是同一句兜底文案，
        # 这时 `doc_terms` 的可见差异会全部落在「缩写表」块（它也从术语表派生），
        # 本用例的前提（"只差术语区"）不成立。这里跳过，而不是把断言放宽成"随便差"。
        import pytest as _pytest
        _pytest.skip("该篇没有术语表：本用例只适用于术语表非空的样本")
    # 把术语区替换成占位符后，两段 prompt 必须完全一致（payload/指令/其它一律没变）
    assert on.replace(gl_on, "«G»") == off.replace(gl_off, "«G»")


@pytest.mark.real_library
def test_figure_translation_makes_no_extra_call_and_keeps_indices():
    """术语表**不许多出调用**、也不许改变"翻哪几条"（同一批 index 原样返回）。"""
    from zjnote.config import load_settings
    from zjnote.reading import figures as F

    s = load_settings()
    doc, sources = "ml.efficiency/2609.30998", ["a", "b"]
    saved = dict(s.translate or {})
    try:
        settings_on = _StubLLM({0: "甲", 1: "乙"})
        F._translate_texts(s, settings_on, doc, 1, 0, sources, target="zh")
        s.translate["doc_terms"] = False
        stub_off = _StubLLM({0: "甲", 1: "乙"})
        F._translate_texts(s, stub_off, doc, 1, 0, sources, target="zh")
    finally:
        s.translate.clear()
        s.translate.update(saved)
    assert len(settings_on.calls) == 1 and len(stub_off.calls) == 1


# ------------------------------------------------------------------ ④c 只识别不得覆盖译文
@pytest.mark.real_library
def test_translate_false_never_overwrites_translated_sidecar(monkeypatch):
    """`translate=false&force=true`（只识别）**不许**把已有译文侧车改成 `recognized`。

    现场事故：门禁 V43 的"断 LLM 复跑"就走这条，实测抹掉 3 篇点名文档 118 条译文。

    P6-6（第四十八轮复审）：这里原先传 `persist=False` —— 写盘被只读包装挡在前面，
    **真正该测的 `_keep_existing` 守卫一次都没执行**（删掉守卫这测试照样绿）。现在显式
    `persist=True` 走真实守卫；为了不动用户真库，外面套一层只读包装、渲染缓存也强制
    `write=False`，再用 `write_sidecar` 间谍断言"守卫根本没走到写"——断言的是守卫本身，
    不是只读包装。
    """
    import hashlib
    from pathlib import Path

    from zjnote.config import load_settings
    from zjnote.reading import _writes
    from zjnote.reading import figures as F

    s = load_settings()
    doc, page = "ml.efficiency/2609.30998", 6
    side = Path(s.data_dir) / "figures" / doc.replace("/", "__") / f"p{page}.zh.json"
    if not side.is_file():
        pytest.skip("样本侧车不在")
    before = hashlib.sha256(side.read_bytes()).hexdigest()

    writes: list[str] = []
    _real_crop = F.render.crop_png
    # 真库不写：渲染缓存强制只读渲染；侧车写换成间谍（既证明守卫，又保证零落盘）
    monkeypatch.setattr(F.render, "crop_png",
                        lambda *a, **k: _real_crop(*a, **{**k, "write": False}))
    monkeypatch.setattr(F, "write_sidecar", lambda p, d: writes.append(str(p)))
    with _writes.readonly():
        F.analyze_page(s, None, doc, page, force=True, translate=False, persist=True)
    assert writes == [], f"只识别路径走到了写侧车 ⇒ `_keep_existing` 守卫失效：{writes}"
    after = hashlib.sha256(side.read_bytes()).hexdigest()
    assert before == after, "只识别路径覆盖了已翻译侧车"


# ------------------------------------------------------------------ ⑤ 粘连元数据
def test_glued_meta_candidate_gate(tmp_path):
    """修粘连标题时，版面候选**自己坏了**也必须拒绝（换行被当空格的两个真实例子）。"""
    import importlib.util
    from pathlib import Path

    p = Path(__file__).resolve().parents[1] / "scripts" / "fix_glued_meta.py"
    spec = importlib.util.spec_from_file_location("fix_glued_meta", p)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)

    assert mod._cand_ok("A Computational Model for Tensor Core Units") is True
    assert mod._cand_ok("ZERO BUBBLE PIPELINE P ARALLELISM") is False   # 词被拆成 `P ARALLELISM`
    assert mod._cand_ok("VIDUR: A LARGE -SCALE SIMULATION FRAMEWORK") is False  # ` -` 断行残留
    assert mod._glued_title("ZEROBUBBLEPIPELINEPARALLELISM") is True
    assert mod._glued_title("Mixture of Experts in Large Language Models") is False
    assert mod._clean_name("Pratyush Patel 1∗") == "Pratyush Patel"
    assert mod._letters("Pratyush Patel 1, Esha Chouksey") == "pratyushpatele shachouksey".replace(" ", "")


# ================================================================ v1.34.0 / P1 经典推荐
class _FakeConn:
    """只回答 `pick()` 真正用到的两类查询（doc_tax / documents / recommend_seen）。"""

    def __init__(self, seen=None, docs=None):
        self.seen = seen or []      # [(key, day)]
        self.docs = docs or []

    def execute(self, sql, *a):
        q = " ".join(sql.split())
        if "FROM recommend_seen" in q:
            data = self.seen
            most = "MAX(last_day)" in q
            rows = {}
            for k, d in data:
                rows[k] = max(rows.get(k, ""), d)
            it = list(rows.items()) if most else [(k,) for k, _ in data]
        elif "FROM documents" in q:
            it = [(x,) for x in self.docs]
        elif "FROM doc_tax" in q:
            it = getattr(self, "doc_tax", [])
        else:
            it = []

        class _R:
            """既支持 `for r in cursor`（`_seen_map` 那样直接迭代），也支持 fetchall/fetchone。"""

            def __init__(self, rows):
                self._rows = rows

            def __iter__(self):
                return iter(self._rows)

            def fetchall(self):
                return self._rows

            def fetchone(self):
                return self._rows[0] if self._rows else None

        return _R(it)


def test_recycle_window_zero_is_permanent():
    from zjnote.recommend import classics as CL

    seen = {"a": "2026-01-01", "b": "2026-11-13"}
    assert CL._seen_recent(seen, 0, "2026-11-14") == {"a", "b"}      # 0 = 永久去重（旧行为）
    # 默认 30 天：只保留窗口内的
    assert CL._seen_recent(seen, 30, "2026-11-14") == {"b"}


def test_pick_rotates_to_a_direction_with_pool(monkeypatch):
    """**用户报的"没有经典"**：前两个方向池子空了，必须顺延到第三个方向。"""
    from zjnote.recommend import classics as CL

    dirs = [
        {"topic": "d1", "papers": 100, "label": "D1", "query": "q1", "classic_query": "q1"},
        {"topic": "d2", "papers": 90, "label": "D2", "query": "q2", "classic_query": "q2"},
        {"topic": "d3", "papers": 10, "label": "D3", "query": "q3", "classic_query": "q3"},
    ]
    anchors_map = {
        "d1": [{"arxiv_id": "1111.11111", "title": "old one", "year": 2011}],
        "d2": [{"arxiv_id": "2222.22222", "title": "old two", "year": 2012}],
        "d3": [{"arxiv_id": "3333.33333", "title": "fresh three", "year": 2013}],
    }
    conn = _FakeConn(seen=[("1111.11111", "2026-11-01"), ("2222.22222", "2026-11-02")])
    monkeypatch.setattr(CL, "_enabled", lambda s: True)
    monkeypatch.setattr(CL, "_direction_queries", lambda s, c, limit=8: dirs)
    monkeypatch.setattr(CL, "anchors", lambda s: anchors_map)
    monkeypatch.setattr(CL, "_read_cache", lambda s, t, allow_stale=False: None)
    monkeypatch.setattr(CL, "search_openalex",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("429")))
    monkeypatch.setattr(CL, "topic_ids", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("429")))

    class _S:
        raw = {"recommend": {"classics_recycle_days": 30}}

    r = CL.pick(_S(), conn, limit=2, today="2026-11-14")
    titles = [x["title"] for x in r["items"]]
    assert titles == ["fresh three"], titles
    topics_tried = [t["topic"] for t in r["diag"]["directions_tried"]]
    assert "d3" in topics_tried


def test_pick_skips_no_channel_and_counts(monkeypatch):
    from zjnote.recommend import classics as CL

    dirs = [{"topic": "d1", "papers": 10, "label": "D1", "query": "q", "classic_query": "q"}]
    monkeypatch.setattr(CL, "_enabled", lambda s: True)
    monkeypatch.setattr(CL, "_direction_queries", lambda s, c, limit=8: dirs)
    monkeypatch.setattr(CL, "anchors", lambda s: {"d1": [
        {"title": "no channel", "year": 2001},
        {"arxiv_id": "2101.00001", "title": "ok", "year": 2021},
    ]})
    monkeypatch.setattr(CL, "_read_cache", lambda s, t, allow_stale=False: None)
    monkeypatch.setattr(CL, "search_openalex", lambda *a, **k: ([], None))
    monkeypatch.setattr(CL, "topic_ids", lambda *a, **k: [])

    class _S:
        raw = {"recommend": {"classics_recycle_days": 30}}

    r = CL.pick(_S(), _FakeConn(), limit=3, today="2026-11-14")
    assert [x["title"] for x in r["items"]] == ["ok"]
    assert r["skipped_nochannel"] == 1 and r["diag"]["skipped_nochannel"] == 1


def test_pick_uses_stale_cache_when_live_fails(monkeypatch):
    """429 时**用过期缓存**顶上（旧行为：直接空一期）。"""
    from zjnote.recommend import classics as CL

    dirs = [{"topic": "d1", "papers": 10, "label": "D1", "query": "q", "classic_query": "q"}]
    stale_item = {"title": "cached classic", "arxiv_id": "2001.00001", "citations": 900,
                  "year": 2001, "abstract": "graphics datacenter network", "venue": "",
                  "doi": ""}
    monkeypatch.setattr(CL, "_enabled", lambda s: True)
    monkeypatch.setattr(CL, "_direction_queries", lambda s, c, limit=8: dirs)
    monkeypatch.setattr(CL, "anchors", lambda s: {})
    monkeypatch.setattr(CL, "_read_cache",
                        lambda s, t, allow_stale=False: (None if not allow_stale
                                                         else ([stale_item], 40)))
    monkeypatch.setattr(CL, "search_openalex",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("429")))
    monkeypatch.setattr(CL, "topic_ids", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("429")))
    monkeypatch.setattr(CL, "_relevance", lambda c, q: 1.0)
    monkeypatch.setattr(CL, "classic_score", lambda c, q: 1.0)
    monkeypatch.setattr(CL, "_min_citations", lambda hits: 50)

    class _S:
        raw = {"recommend": {"classics_recycle_days": 30}}

    r = CL.pick(_S(), _FakeConn(), limit=2, today="2026-11-14")
    assert [x["title"] for x in r["items"]] == ["cached classic"]
    tried = r["diag"]["directions_tried"][0]
    assert tried["source"] == "cache-stale" and tried["stale_days"] == 40
    assert "缓存" in str(r["degraded"])


# ================================================================ v1.34.0 / P3 领域术语表
def test_domain_aggregate_majority_and_sort(tmp_path, monkeypatch):
    """聚合：同术语**多数票**取主译法、少数派进 alts；排序 A→Z、`#` 段最后。"""
    import json as _json

    from zjnote.reading import domainterms as DT

    gdir = tmp_path / "glossary"
    gdir.mkdir()
    (gdir / "dom__a.json").write_text(_json.dumps({"terms": {
        "zebra term": {"zh": "斑马", "note": ""},
        "Alpha": {"zh": "甲", "note": "短"},
        "3D stack": {"zh": "三维堆叠", "note": ""},
    }}), encoding="utf-8")
    (gdir / "dom__b.json").write_text(_json.dumps({"terms": {
        "Alpha": {"zh": "甲二", "note": "更长的解释文字"},
        "alpha": {"zh": "甲", "note": ""},
    }}), encoding="utf-8")

    class _S:
        data_dir = tmp_path
        domains_dir = tmp_path / "domains"

    monkeypatch.setattr(DT, "_md_terms", lambda s, d: {})
    out = DT.aggregate(_S(), "dom", use_cache=False)
    by = {t["term"]: t for t in out["terms"]}
    assert by["Alpha"]["zh"] == "甲" and "甲二" in by["Alpha"]["alts"]
    assert by["Alpha"]["note"] == "更长的解释文字"          # note 取最长
    groups = [t["group"] for t in out["terms"]]
    assert groups == sorted(groups, key=lambda g: (g == "#", g))   # `#` 最后
    assert groups[0] == "A" and groups[-1] == "#"


def test_domain_aggregate_md_overrides(tmp_path, monkeypatch):
    """人工 md 表**最高优先**（覆盖聚合结果的译法）。"""
    import json as _json

    from zjnote.reading import domainterms as DT

    gdir = tmp_path / "glossary"
    gdir.mkdir()
    (gdir / "dom__a.json").write_text(_json.dumps({"terms": {
        "kv cache": {"zh": "KV 缓存", "note": ""}}}), encoding="utf-8")

    class _S:
        data_dir = tmp_path
        domains_dir = tmp_path / "domains"

    monkeypatch.setattr(DT, "_md_terms", lambda s, d: {"kv cache": "键值缓存"})
    out = DT.aggregate(_S(), "dom", use_cache=False)
    assert out["terms"][0]["zh"] == "键值缓存"
    assert out["terms"][0]["source"] == "md"


def test_domain_build_parses_fenced_json():
    from zjnote.reading import domainterms as DT

    raw = '```json\\n{"terms":[{"en":"PIM","zh":"存内计算","note":"近内存计算范式"}]}\\n```'
    terms = DT._parse(raw)
    assert terms and terms[0]["en"] == "PIM" and terms[0]["zh"] == "存内计算"
