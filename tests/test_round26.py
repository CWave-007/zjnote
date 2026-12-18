"""第 25 轮（v1.26.0）回归测试：入库"宽松成功判定"与 arXiv 元数据三档降级。

对应规划 §24.8 三条（用户报的真缺陷）：

  ① `import_arxiv` 只要下到 PDF、切出 chunks 就 `ok=True`；实测 `2406.02539` 的标题被
     pdfplumber 抽成 `"M"`（首页标题是图形化排版）→ 分类器无信号 → `doc_tax` **没有行**，
     用户看到一篇标题为 "M"、没有分类的"已入库"文献。
  ② `doc_tax` 行缺失时要**显式报 `taxonomy_missing`**，不许静默 ok。
  ③ 元数据三档（cache → API → abs 页）必须可离线断言，任一条挂了都能说清是"缺元数据"。

全部离线：不联网、不调模型。
"""
from __future__ import annotations

import pytest

import json

# ---------------------------------------------------------------- 固定样本
ABS_HTML = """<html><head>
<meta name="citation_title" content="Parrot: Multilingual Visual Instruction Tuning" />
<meta name="citation_author" content="Sun, Hai-Long" />
<meta name="citation_author" content="Zhou, Da-Wei" />
<meta name="citation_date" content="2024/06/04" />
<meta name="citation_arxiv_id" content="2406.02539" />
<meta name="citation_abstract" content="The rapid development of Multimodal Large
Language Models (MLLMs) motivates multilingual visual instruction tuning." />
</head><body>Parrot</body></html>"""

API_XML = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <title type="html">ArXiv Query: id_list=2406.02539</title>
  <entry>
    <id>http://arxiv.org/abs/2406.02539v1</id>
    <published>2024-06-04T17:59:59Z</published>
    <title>Parrot: Multilingual Visual Instruction Tuning</title>
    <summary>  The rapid development of Multimodal Large
Language Models (MLLMs).  </summary>
    <author><name>Hai-Long Sun</name></author>
    <author><name>Da-Wei Zhou</name></author>
  </entry>
</feed>"""


def test_title_ok_rejects_garbage():
    """`"M"` / 裸 arXiv 号 / 文件名兜底值都不算标题。"""
    from zjnote.ingest.import_ import title_ok

    assert title_ok("Parrot: Multilingual Visual Instruction Tuning") is True
    assert title_ok("M") is False
    assert title_ok("") is False
    assert title_ok("2406.02539") is False           # 裸 arXiv 号
    assert title_ok("2406.02539", stem="2406.02539") is False
    assert title_ok("   ") is False
    assert title_ok("图卡识别") is False              # <8 字
    assert title_ok("Load-Balanced MoE Routing") is True


def test_parse_abs_html():
    from zjnote.ingest.import_ import parse_arxiv_abs_html

    m = parse_arxiv_abs_html(ABS_HTML)
    assert m["title"] == "Parrot: Multilingual Visual Instruction Tuning"
    # 姓前名后 → 名前姓后（与库内口径一致）
    assert m["authors"] == ["Hai-Long Sun", "Da-Wei Zhou"]
    assert m["year"] == 2024
    assert "multilingual visual instruction tuning" in m["abstract"].lower()
    # 空/无关 HTML 不许炸，返回空 dict（调用方据此判定"元数据缺失"）
    assert parse_arxiv_abs_html("<html>nothing</html>") == {}
    assert parse_arxiv_abs_html("") == {}


def test_parse_arxiv_api():
    from zjnote.ingest.import_ import parse_arxiv_api

    m = parse_arxiv_api(API_XML)
    assert m["title"] == "Parrot: Multilingual Visual Instruction Tuning"
    assert m["authors"] == ["Hai-Long Sun", "Da-Wei Zhou"]
    assert m["year"] == 2024
    assert "Multimodal Large" in m["abstract"]
    assert parse_arxiv_api("<feed/>") == {}
    assert parse_arxiv_api("not xml") == {}


def test_fetch_arxiv_meta_prefers_cache_and_never_hits_network(tmp_path, monkeypatch):
    """缓存命中时必须**不打网络**（回归点：否则每篇导入都吃 429 与 3 s 节流）。"""
    from zjnote.config import load_settings
    from zjnote.ingest import import_ as imp

    root = tmp_path / "lib"
    (root / "papers").mkdir(parents=True)
    monkeypatch.setenv("ZJNOTE_HOME", str(root))
    monkeypatch.setenv("ZJNOTE_DATA_DIR", str(root / "data"))
    s = load_settings(root)

    cp = imp._meta_cache(s, "2406.02539")
    cp.parent.mkdir(parents=True, exist_ok=True)
    cp.write_text(json.dumps({"fetched": imp.time.time(), "source": "abs",
                              "title": "Parrot: Multilingual Visual Instruction Tuning",
                              "authors": ["Hai-Long Sun"], "year": 2024,
                              "abstract": "cached"}), encoding="utf-8")

    def boom(*a, **k):
        raise AssertionError("缓存命中时不该打网络")

    monkeypatch.setattr(imp, "_http_get", boom)
    meta, src = imp.fetch_arxiv_meta(s, "2406.02539")
    assert src == "cache"
    assert meta["title"].startswith("Parrot")


def test_fetch_arxiv_meta_falls_back_to_abs_when_api_429(tmp_path, monkeypatch):
    """API 429（实测现状）→ 自动降级到 abs 页；两条都挂 → 返回空 + source=""。"""
    from zjnote.config import load_settings
    from zjnote.ingest import import_ as imp

    root = tmp_path / "lib"
    (root / "papers").mkdir(parents=True)
    monkeypatch.setenv("ZJNOTE_HOME", str(root))
    monkeypatch.setenv("ZJNOTE_DATA_DIR", str(root / "data"))
    s = load_settings(root)

    calls = []

    def fake_get(url, timeout=25.0):
        calls.append(url)
        if "export.arxiv.org" in url:
            raise RuntimeError("HTTP Error 429: Too Many Requests")
        return ABS_HTML

    monkeypatch.setattr(imp, "_http_get", fake_get)
    monkeypatch.setattr(imp, "_throttle", lambda *a, **k: None)
    meta, src = imp.fetch_arxiv_meta(s, "2406.02539")
    assert src == "abs"
    assert meta["title"].startswith("Parrot")
    assert meta["authors"] == ["Hai-Long Sun", "Da-Wei Zhou"]
    assert len(calls) == 2                       # 先 API 再 abs，不许跳过 API
    assert imp._meta_cache(s, "2406.02539").is_file()   # 成功结果落缓存

    # 两条都失败 → 不许编造，返回空 + 空 source
    def all_fail(url, timeout=25.0):
        raise RuntimeError("offline")

    monkeypatch.setattr(imp, "_http_get", all_fail)
    meta2, src2 = imp.fetch_arxiv_meta(s, "9999.99999", force=True)
    assert (meta2, src2) == ({}, "")


def test_ingest_diagnosis_rejects_title_m_and_missing_tax():
    """§24.8 的核心断言：标题 "M" + doc_tax 无行 ⇒ 不返回 ok；文件在 ⇒ partial。"""
    from zjnote.ingest.import_ import ingest_diagnosis, ingest_warnings

    d = ingest_diagnosis({"title": "M", "authors": []}, None, stem="2406.02539",
                         has_pdf=True, chunks=98)
    assert d["ok"] is False
    assert d["partial"] is True
    assert d["title_ok"] is False
    assert d["meta_incomplete"] is True
    assert d["taxonomy_missing"] is True
    assert any("标题不可信" in w for w in d["warnings"])
    assert any("分类行缺失" in w for w in d["warnings"])
    # 兼容旧名
    assert ingest_warnings({"title": "M"}, None) == d["warnings"]


def test_ingest_diagnosis_accepts_good_meta_and_unclassified_tax():
    """标题正常 + 分类行存在（哪怕 status=unclassified）⇒ ok；缺作者只是软警告。"""
    from zjnote.ingest.import_ import ingest_diagnosis

    d = ingest_diagnosis(
        {"title": "Parrot: Multilingual Visual Instruction Tuning", "authors": []},
        {"topic": None, "confidence": 0.0, "status": "unclassified"},
        has_pdf=True, chunks=98)
    assert d["ok"] is True
    assert d["taxonomy_missing"] is False
    assert d["warnings"] == ["缺作者"]           # 软警告不影响 ok
    # 有行但 status 非法（分类"未落位"）⇒ 硬缺陷
    d2 = ingest_diagnosis(
        {"title": "Parrot: Multilingual Visual Instruction Tuning", "authors": ["X"]},
        {"topic": None, "confidence": 0.0, "status": "auto"})
    assert d2["ok"] is False
    assert d2["tax_unplaced"] is True
    # 传 _UNSET = 只体检元数据，不判分类
    d3 = ingest_diagnosis({"title": "Parrot: Multilingual Visual Instruction Tuning",
                           "authors": ["X"]})
    assert d3["ok"] is True and d3["taxonomy_missing"] is False


def test_title_short_but_plausible_is_soft_only():
    """8–15 字的标题（如 "GPT-4 System"）只记软警告，不判失败。"""
    from zjnote.ingest.import_ import ingest_diagnosis

    d = ingest_diagnosis({"title": "GPT-4 System", "authors": ["A"]},
                         {"topic": "ml.vision", "confidence": 0.7, "status": "classified"})
    assert d["ok"] is True
    assert any("标题偏短" in w for w in d["warnings"])


# ---------------------------------------------------------------- 超时预算与熔断（v1.26.0）
def test_request_has_total_deadline_and_single_timeout_retry(settings, monkeypatch):
    """黑洞来源只能吃**一次重试**，且整次调用不超过 deadline（旧实现 3×180 s = 544.7 s）。"""
    from zjnote.llm import client as C

    calls: list[int] = []

    def fake_post(url, key, payload, timeout):
        calls.append(int(timeout))
        return 0, "TimeoutError: timed out", None

    monkeypatch.setattr(C, "_post_json", fake_post)
    monkeypatch.setattr(C.time, "sleep", lambda *_: None)
    llm = C.LLM(settings)
    try:
        with pytest.raises(C.LLMError):
            C.LLM._request(llm, "fake", "fake-model",
                           [{"role": "user", "content": "hi"}], thinking="off",
                           temperature=0.3, max_tokens=8, json_mode=False,
                           timeout=1, deadline_s=3.0)
    finally:
        llm.close()
    assert 1 <= len(calls) <= 2            # 超时最多再试一次
    assert all(t <= 1 for t in calls)      # 每次尝试都被剩余预算钳住


def test_breaker_fails_fast_then_expires(monkeypatch):
    """熔断器：超时后同一 (来源,模型,任务) 立刻失败；TTL 到期恢复。"""
    from zjnote.llm import client as C

    C.breaker_clear()
    C.breaker_record("nanhuinfer", "Kimi-K3", "survey_compile", "TimeoutError: timed out")
    with pytest.raises(C.LLMError) as ei:
        C.breaker_check("nanhuinfer", "Kimi-K3", "survey_compile")
    assert "冷却期" in str(ei.value)
    # 不同任务不受影响（熔断粒度是"来源×模型×任务"）
    C.breaker_check("nanhuinfer", "Kimi-K3", "notes_gen")
    # TTL 到期后允许重试
    monkeypatch.setattr(C, "_BREAKER_TTL_S", 0.0)
    import time as _t
    _t.sleep(0.01)
    C.breaker_check("nanhuinfer", "Kimi-K3", "survey_compile")
    assert C.breaker_clear("nanhuinfer", "Kimi-K3", "survey_compile") in (0, 1)
    assert C.breaker_clear() >= 0


# ---------------------------------------------------------------- 重复导入（v1.26.0）
def test_reimport_same_arxiv_reuses_existing_doc(settings, tmp_path):
    """已在库的 arXiv 文献再导一次：必须落在**原 doc_id**，不许造出第二份。

    真 bug（本轮实测）：`--note none` 让预分类落 `unclassified`，于是算出
    `unclassified/2406.02539` 这个新 doc_id → 复制出第二份 PDF/chunks/documents，
    而 `relocate` 因目标目录已存在又不搬 → 库里同一篇论文出现两份。
    """
    import json

    from conftest import make_pdf

    from zjnote.core import store
    from zjnote.ingest import import_ as imp

    ax = "2406.02539"
    # 模拟 `import_arxiv` 的落盘约定：文件名带 arXiv 号（`data/import/incoming/<ax>.pdf`）
    src = make_pdf(["Parrot: Multilingual Visual Instruction Tuning", "Hai-Long Sun"],
                   tmp_path / f"{ax}.pdf")
    old = settings.papers_dir / "ml.moe" / ax
    old.mkdir(parents=True, exist_ok=True)
    (old / "paper.pdf").write_bytes(src.read_bytes())
    (old / "meta.json").write_text(json.dumps({
        "id": ax, "type": "paper", "title": "Parrot: Multilingual Visual Instruction Tuning",
        "authors": ["Hai-Long Sun"], "year": 2024, "venue": "arXiv", "arxiv": ax,
        "pdf": "paper.pdf", "domain": "ml.moe", "tags": [], "status": "unread",
        "has_note": True, "added": "2026-11-07",
    }, ensure_ascii=False), encoding="utf-8")
    conn = store.connect(settings)
    try:
        conn.execute("INSERT OR REPLACE INTO documents(doc_id, domain, paper_id, title,"
                     " authors_json, year, venue, arxiv, has_pdf, has_note, added)"
                     " VALUES(?,?,?,?,?,?,?,?,1,1,?)",
                     ("ml.moe/" + ax, "ml.moe", ax,
                      "Parrot: Multilingual Visual Instruction Tuning", "[]", 2024, "arXiv",
                      ax, "2026-11-07"))
        conn.commit()
    finally:
        conn.close()

    assert imp._existing_doc(settings, ax) == "ml.moe/" + ax

    # 只把**导入入口的预分类**固定成 unclassified（等价于 --note none 的效果）；
    # `classify_all` 内部的分类必须照常（它用标题 + 首页正文，会把方向算回来）。
    from zjnote.ingest import taxonomy as _tax
    orig = _tax.classify
    n = {"i": 0}

    def fake_classify(**kw):
        n["i"] += 1
        if n["i"] == 1:
            return {"status": "unclassified", "confidence": 0.0, "topic": None,
                    "field": None, "candidates": [], "reason": "test"}
        return orig(**kw)

    _tax.classify = fake_classify
    try:
        out = imp.import_pdf(settings, src, domain="auto", note="none",
                             authors_hint=["Hai-Long Sun"])
    finally:
        _tax.classify = orig

    # 关键不变量：**库里只有一份**（一行 documents + 一个目录）。
    # 目录可能因分类校正被搬走（那是既定行为），但绝不能出现两份。
    conn = store.connect(settings)
    try:
        rows = [r[0] for r in conn.execute(
            "SELECT doc_id FROM documents WHERE paper_id=?", (ax,)).fetchall()]
    finally:
        conn.close()
    dirs = sorted(p.parent.name for p in settings.papers_dir.glob("*/" + ax))
    assert len(rows) == 1, f"重复导入造出了多行 documents：{rows}"
    assert len(dirs) == 1, f"重复导入造出了多个目录：{dirs}"
    assert out["doc_id"] == rows[0]


# ---------------------------------------------------------------- 审查补测（v1.26.0 收口）
def test_title_ok_table_and_entities():
    """表驱动：中英文/纯数字/短标题/v 后缀，以及 abs 页 HTML 实体的解码。"""
    from zjnote.ingest.import_ import parse_arxiv_abs_html, title_ok

    cases = [
        ("MoE", False),                       # 3 字
        ("12345", False),                     # 纯数字
        ("图卡识别与重建", False),              # 7 个汉字 <8
        ("图卡识别与重建流程", True),           # 9 字 ≥8
        ("2406.02539", False),
        ("2406.02539v2", False),              # v 后缀不许漏网
        ("Neural Machine Translation", True),
    ]
    for t, want in cases:
        assert title_ok(t) is want, f"title_ok({t!r}) != {want}"
    # 与 pdf.stem 相同（文件名兜底）必须判坏
    assert title_ok("parrot-tutorial", "parrot-tutorial") is False
    # `&amp;` 实体必须解码，否则标题里会留 `&amp;`
    html = ('<meta name="citation_title" content="Attention &amp; Memory: A Study" />'
            '<meta name="citation_date" content="2024/01/02" />')
    assert parse_arxiv_abs_html(html)["title"] == "Attention & Memory: A Study"


def test_import_pdf_marks_half_product_when_title_untrustworthy(settings, tmp_path):
    """**真实路径**：标题不可信 + 无分类行 ⇒ `ok=False / partial=True / taxonomy_missing`。

    审查指出的测试盲区：旧用例把两条硬门都绕过了（hint 可信、doc_tax 有行），
    于是"半成品被标 ok"的回归永远不会被抓到。
    """
    from conftest import make_pdf

    from zjnote.ingest import import_ as imp

    # 构造 PDF 的字号是均匀的，造不出"最大字号只有一个 M"这种病态版式（真实 2406.02539 就是）。
    # 这里直接复现**抽取结果**（`_first_page_title` 返回 "M"），其余链路仍走真实代码。
    pdf = make_pdf(["M", "Some body text that is long enough to be a paragraph line."],
                   tmp_path / "scan.pdf")
    orig_title = imp._first_page_title
    imp._first_page_title = lambda _p: ("M", [])          # noqa: SLF001
    try:
        out = imp.import_pdf(settings, pdf, domain="auto", note="none")
    finally:
        imp._first_page_title = orig_title
    assert out["title_ok"] is False
    assert out["ok"] is False
    assert out["partial"] is True                      # 文件与块都在
    assert out["meta_incomplete"] is True
    assert any("标题不可信" in w for w in out["warnings"])
    assert out["doc_id"]
    # 分类行：classify_all 无条件跑过 → 行存在（状态可能是 unclassified，属合法）
    assert out["taxonomy_missing"] is False


def test_breaker_clear_partial_keys(monkeypatch):
    """审查修正：`breaker_clear(profile=…)` 必须能清掉该来源下的所有 (model,task) 键。"""
    from zjnote.llm import client as C

    C.breaker_clear()
    C.breaker_record("nanhuinfer", "Kimi-K3", "survey_compile", "timeout")
    C.breaker_record("nanhuinfer", "Kimi-K3", "notes_gen", "timeout")
    C.breaker_record("deepseek-official", "deepseek-flash", "ask", "timeout")
    assert C.breaker_clear(profile="nanhuinfer") == 2
    assert C.breaker_clear(profile="nanhuinfer") == 0
    assert C.breaker_clear(profile="deepseek-official") == 1
    C.breaker_clear()


# ---------------------------------------------------------------- 裁图：符号判定矩阵不许被当正文扣
def test_cropfit_keeps_symbol_matrix_as_figure_content():
    """全库 A/B 抓到的真退化：图内"✓/✗ 判定矩阵"这类**长标签行**曾被当成正文遮罩扣掉。

    实测 `ml.attention/2609.17652 p15`：图底整行 `✓ ✓ ✓ ✗ … verdict: head A / head B top-2 recovered`
    被 cropfit 的 subtract 切掉（视觉复核判定 CUT-REAL-CONTENT）。
    判据：**前 200 字符里"纯符号 token"占比 ≥0.5** 即视为图内判定矩阵（这类块常夹着几句散文，
    所以不能用"整段是否 graphic"判——实测该块 `_graphic_like` 原文口径返回 False）。
    """
    from zjnote.reading import cropfit

    fig = {"x0": 0.0941, "y0": 0.0727, "x1": 0.4853, "y1": 0.1834}
    label_row = {
        "role": "body", "junk": False,
        "rect": {"x0": 0.0941, "y0": 0.1834, "x1": 0.4853, "y1": 0.2266},
        "text": " ".join(["✓", "✗"] * 110 + ["verdict:", "head", "A", "/", "head", "B",
                                             "top-2", "recovered."]),
    }
    assert len(label_row["text"]) > 400                 # 确认样本命中"长文本"分支
    assert cropfit.text_masks([label_row], fig) == []    # 图内标签行不得当遮罩

    # 真正的正文段落仍然**可以**被扣（不能把规则改死）
    prose = {
        "role": "body", "junk": False,
        "rect": {"x0": 0.0941, "y0": 0.19, "x1": 0.4853, "y1": 0.30},
        "text": ("We evaluate the proposed method on three benchmarks and report the results. "
                 "The baseline is slower than ours in every setting we tested. "
                 "All numbers are averaged over five runs with the same seed."),
    }
    assert len(prose["text"]) < 400
    assert cropfit.text_masks([prose], fig) != []


def test_existing_doc_finds_dir_only_entry(settings):
    """`_existing_doc` 的快路径：目录名 = arXiv 号（没有 documents 行也要能找到）。"""
    import json

    from zjnote.ingest import import_ as imp

    ax = "2401.99999"
    d = settings.papers_dir / "unclassified" / ax
    d.mkdir(parents=True, exist_ok=True)
    (d / "meta.json").write_text(json.dumps({"id": ax, "arxiv": ax}), encoding="utf-8")
    assert imp._existing_doc(settings, ax) == f"unclassified/{ax}"
    assert imp._existing_doc(settings, "2401.99998") == ""
