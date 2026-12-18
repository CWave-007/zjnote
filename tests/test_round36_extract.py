"""P2d：LLM 抽取必须**可被原文证伪**（v1.37.0 / 第三十六轮）。

用户红线：*"引用格式不允许有任何信息编造，如果不确定那就空着。"*
这条测试钉住的不是"模型抽得准不准"，而是"**模型编的东西一定进不来**"。
"""
from __future__ import annotations


def test_verify_extracted_keeps_only_substrings():
    from zjnote.ingest.extract_llm import verify_extracted

    text = ("Proceedings of the 21st European Conference on Computer Systems, 2026, "
            "pp. 1894-1911. DOI: 10.1145/3767295.3769370. ACM.")
    kept, dropped = verify_extracted({
        "venue": "European Conference on Computer Systems",   # 原文有（连续子串）
        "pages": "1894-1911",                                  # 原文有
        "doi": "10.1145/3767295.3769370",                      # 原文有
        "volume": "12",                                        # **原文没有** → 必须丢
        "publisher": "ACM",                                    # 原文有
        "number": "3",                                         # 原文没有 → 丢
    }, text)
    assert set(kept) == {"venue", "pages", "doi", "publisher"}, kept
    assert set(dropped) == {"volume", "number"}, dropped
    assert all(v["why"] == "not_in_text" for v in dropped.values())


def test_verify_extracted_normalizes_spacing_and_dashes():
    from zjnote.ingest.extract_llm import verify_extracted

    text = "IEEE  TRANSACTIONS   ON   COMMUNICATIONS, VOL. 71, NO. 4, pp. 1–19"
    kept, _ = verify_extracted({"venue": "IEEE Transactions on Communications",
                                "pages": "1-19", "volume": "71"}, text)
    # 空白与 en dash 差异不应导致误杀（原文是 "1–19"，模型回 "1-19"）
    assert set(kept) == {"venue", "pages", "volume"}, kept


def test_verify_extracted_rejects_invented_long_values():
    from zjnote.ingest.extract_llm import verify_extracted

    kept, dropped = verify_extracted({"venue": "Journal of " + "X" * 200}, "short text")
    assert not kept and dropped["venue"]["why"] == "too_long"


def test_enrich_llm_is_off_by_default(monkeypatch):
    """默认不调用模型：`use_llm=False` 时即使传了 llm 也不该被调用。"""
    from zjnote.ingest import enrich

    called = {"n": 0}

    class _LLM:
        def chat_json(self, *a, **k):
            called["n"] += 1
            return {}, None

    meta = {"title": "t", "authors": ["A B"], "year": "2026", "venue": "arXiv"}
    enrich.enrich(type("S", (), {"data_dir": __import__("pathlib").Path("/tmp/x"),
                                 "library_root": __import__("pathlib").Path("/tmp/x")})(),
                  "d/p", meta, use_crossref=False, use_published=False, llm=_LLM())
    assert called["n"] == 0
