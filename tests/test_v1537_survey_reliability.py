"""v1.53.7：综述可靠性（熔断按 thinking 隔离、集合指纹、大纲陈旧/自愈元数据、off 回退）。"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from zjnote.llm import client as C
from zjnote.llm.client import LLMError
from zjnote.survey import compile as SC
from zjnote.survey import outline_store as O
from zjnote.survey import slices as S


def _paper(ck: str, *, note: str = "", title: str = "T", added: str = "2026-01-01") -> dict:
    return {"ckey": "@" + ck, "doc_id": "d" + ck, "domain": "ml", "id": ck,
            "note": note, "added": added, "title": title, "year": 2024, "tags": []}


def _sl(papers, slug="col--x"):
    return {"slug": slug, "kind": "collection", "domain": "", "key": "x", "title": "X",
            "papers": papers}


def _reg(settings, papers, slug="col--x"):
    S.register(settings, [_sl(papers, slug)], {"x": 1})
    return S.current_slice(settings, slug)


def test_breaker_scoped_by_thinking():
    """high 超时只封 high，off 回退不能被 600s 冷却一起封死。"""
    C.breaker_clear()
    try:
        C.breaker_record("nanhuinfer", "DeepSeek-V4.1-Flash", "survey_compile",
                         "HTTP 0: TimeoutError: timed out", thinking="high")
        with pytest.raises(LLMError) as ei:
            C.breaker_check("nanhuinfer", "DeepSeek-V4.1-Flash", "survey_compile",
                            thinking="high")
        assert "冷却期" in str(ei.value)
        C.breaker_check("nanhuinfer", "DeepSeek-V4.1-Flash", "survey_compile", thinking="off")
        assert C.breaker_clear("nanhuinfer", "DeepSeek-V4.1-Flash", "survey_compile",
                               thinking="high") == 1
        C.breaker_check("nanhuinfer", "DeepSeek-V4.1-Flash", "survey_compile", thinking="off")
    finally:
        C.breaker_clear()


def test_set_fingerprint_ignores_metadata_but_tracks_papers(settings):
    p1 = [_paper("a"), _paper("b")]
    cur = _reg(settings, p1)
    out_set = S.outline_set_fingerprint({"groups": [{"keys": ["@a", "@b"]}]})
    assert cur["set_fingerprint"] == out_set
    # 元数据（note/title/added）变化：集合指纹不变、元数据指纹变
    p2 = [_paper("a", note="long note", title="Changed", added="2026-02-02"), _paper("b")]
    cur2 = _reg(settings, p2)
    assert cur2["set_fingerprint"] == out_set
    assert cur2["fingerprint"] != cur["fingerprint"]
    # 增论文：集合指纹变
    cur3 = _reg(settings, p2 + [_paper("c")])
    assert cur3["set_fingerprint"] != out_set


def test_outline_stale_metadata_only_not_stale_but_new_paper_is(settings):
    p1 = [_paper("a"), _paper("b")]
    _reg(settings, p1)
    out = {"slug": "col--x", "fingerprint": S.fingerprint(p1), "papers": 2,
           "groups": [{"title": "g", "keys": ["@a", "@b"], "leads": ["@a"]}]}
    assert S.outline_stale(settings, "col--x", out)["stale"] is False
    # 元数据变化（无新增论文）→ 旧 metadata 指纹不同，但集合一致 ⇒ 不应 stale
    p2 = [_paper("a", note="x" * 50, title="Renamed"), _paper("b")]
    _reg(settings, p2)
    st = S.outline_stale(settings, "col--x", out)
    assert st["stale"] is False, st
    # 增论文 → 真旧论文集
    _reg(settings, p2 + [_paper("c")])
    st = S.outline_stale(settings, "col--x", out)
    assert st["stale"] is True
    assert st["stale_kind"] == "paper_set"
    assert "旧论文集" in st["reason"]


def test_old_outline_without_set_fp_uses_group_keys(settings):
    p = [_paper("a"), _paper("b")]
    _reg(settings, p)
    # 旧大纲：没有 set_fingerprint，fingerprint 还是元数据旧值（故意给错）
    out = {"slug": "col--x", "fingerprint": "deadbeef", "papers": 2,
           "groups": [{"title": "g", "keys": ["@a", "@b"], "leads": ["@a"]}]}
    st = S.outline_stale(settings, "col--x", out)
    assert st["stale"] is False, st


def test_save_injects_created_at_and_set_fp(settings):
    p = [_paper("a"), _paper("b")]
    cur = _reg(settings, p)
    out = {"narrative": "n", "groups": [{"title": "g", "keys": ["@a", "@b"], "leads": ["@a"]}]}
    O.save(settings, slug="col--x", title="T", outline=out, valid=True, problems=[],
           papers=2, fingerprint=S.fingerprint(p),
           set_fingerprint=cur["set_fingerprint"])
    got = O.get(settings, "col--x")
    inner = got["outline"]
    assert got.get("created_at") and inner.get("set_fingerprint") == cur["set_fingerprint"]
    # created_at 走顶层列（不写进 outline_json，保持旧读取契约）；自愈调用方把它传入。
    assert "created_at" not in inner
    assert S.outline_stale(settings, "col--x",
                           dict(inner, created_at=got["created_at"]))["stale"] is False


def test_outline_stale_missing_slice(settings):
    out = {"slug": "col--gone", "papers": 1, "groups": [{"keys": ["@a"]}]}
    st = S.outline_stale(settings, "col--gone", out)
    assert st["stale"] is True and st["stale_kind"] == "missing_slice"


def test_chat_retry_high_then_off_fallback(monkeypatch):
    calls = []

    class Fake:
        def chat(self, task, messages, **kw):
            calls.append((kw.get("thinking"), kw.get("timeout"), kw.get("deadline_s")))
            if kw.get("thinking") != "off":
                raise LLMError("HTTP 0: TimeoutError: timed out", status=0)
            return SimpleNamespace(text="正文成功")

    probs = []
    txt = SC._chat_retry(Fake(), "prompt", prompt_version="v", cache_meta={},
                         problems=probs, where="x/intro")
    assert txt == "正文成功"
    assert [c[0] for c in calls] == [None, "off"]
    assert calls[0][1] == SC.SURVEY_HIGH_TIMEOUT and calls[0][2] == SC.SURVEY_HIGH_DEADLINE
    assert calls[1][1] == SC.SURVEY_OFF_TIMEOUT and calls[1][2] == SC.SURVEY_OFF_DEADLINE
    assert any("TimeoutError" in str(p.get("error")) for p in probs)


def test_chat_retry_off_fallback_survives_high_breaker(monkeypatch):
    """真实链路：high 超时记熔断（thinking=high）后，off 仍能成功。"""
    C.breaker_clear()
    try:
        C.breaker_record("nanhuinfer", "DeepSeek-V4.1-Flash", "survey_compile",
                         "HTTP 0: TimeoutError: timed out", thinking="high")

        class Fake:
            def chat(self, task, messages, **kw):
                th = str(kw.get("thinking") or "high")
                C.breaker_check("nanhuinfer", "DeepSeek-V4.1-Flash", "survey_compile",
                                thinking=th)
                return SimpleNamespace(text="off 成功")

        probs = []
        txt = SC._chat_retry(Fake(), "prompt", prompt_version="v", cache_meta={},
                             problems=probs, where="x/intro")
        assert txt == "off 成功"
    finally:
        C.breaker_clear()


def test_chat_retry_high_empty_then_off():
    calls = []

    class Fake:
        def chat(self, task, messages, **kw):
            calls.append(kw.get("thinking"))
            return SimpleNamespace(text="" if kw.get("thinking") != "off" else "off 正文")

    probs = []
    txt = SC._chat_retry(Fake(), "prompt", prompt_version="v", cache_meta={},
                         problems=probs, where="x/group")
    assert txt == "off 正文"
    assert calls == [None, "off"]
    # 空正文会留一条可诊断记录（不抛异常，随后 off 成功）；不再是「整篇无输出」。
    assert any("空正文" in str(p.get("error")) for p in probs)


def test_outline_stale_equal_count_message_mentions_membership(settings):
    p1 = [_paper("a"), _paper("b")]
    _reg(settings, p1)
    out = {"slug": "col--x", "papers": 2,
           "groups": [{"title": "g", "keys": ["@a", "@b"], "leads": ["@a"]}]}
    # 同篇数但成员变化：a→c（删 a 加 c）
    _reg(settings, [_paper("c"), _paper("d")])
    st = S.outline_stale(settings, "col--x", out)
    assert st["stale"] is True and st["stale_kind"] == "paper_set"
    assert "篇数仍为 2" in st["reason"] and "成员" in st["reason"]


def test_probe_no_breaker_does_not_poison(settings, monkeypatch):
    """8s 探活超时不得写熔断（否则 600s 内真实调用全被挡）。"""
    C.breaker_clear()
    try:
        from zjnote.llm.client import LLM

        def boom(self, *a, **k):
            raise LLMError("HTTP 0: TimeoutError: timed out", status=0)

        monkeypatch.setattr(LLM, "_request", boom)
        with LLM(settings) as llm:
            with pytest.raises(LLMError):
                llm.chat("survey_compile", [{"role": "user", "content": "ping"}],
                         max_tokens=8, thinking="off", use_cache=False,
                         timeout=1, deadline_s=2, _no_breaker=True)
        assert C._BREAKER == {}, C._BREAKER
    finally:
        C.breaker_clear()


def test_candidate_model_handles_list_dict_and_str_providers():
    from types import SimpleNamespace
    from zjnote.survey.compare import candidate_model

    def _s(models, route_model="DeepSeek-V4.1-Flash"):
        return SimpleNamespace(provider=lambda p: {"models": models},
                               route=lambda t: {"profile": "x", "model": route_model})

    # 用户/南湖配置：models 是 list（旧实现这里 AttributeError）
    assert candidate_model(_s(["DeepSeek-V4.1-Flash", "Kimi-K3"]), "nanhuinfer") == "DeepSeek-V4.1-Flash"
    assert candidate_model(_s(["Kimi-K3"]), "nanhuinfer") == "Kimi-K3"
    # 默认配置：models 是 dict
    assert candidate_model(_s({"deepseek-flash": {}}, "deepseek-flash"),
                           "deepseek-official") == "deepseek-flash"
    # 逗号字符串
    assert candidate_model(_s("m1, m2", "m9"), "p") == "m1"
    # 空列表回路由模型
    assert candidate_model(_s([], "m9"), "p") == "m9"
