"""问答与引用核验测试：claim 分级、拒答、预算降级、锚定强度。"""
from __future__ import annotations

import json

from conftest import FakeLLM


def test_check_claim_levels():
    from zjnote.rag import verify
    ev = ("We demonstrate a co-packaged optics engine achieving 35 percent lower power "
          "for 51.2T datacenter switches with 8 silicon photonic channels.")
    strong = verify.check_claim(
        "A co-packaged optics engine achieves 35 percent lower power for 51.2T switches.", [ev])
    assert strong.verdict == "strong", strong

    # 数字被改写 → 必须降级（数字幻觉是最常见的幻觉）
    bad_num = verify.check_claim(
        "A co-packaged optics engine achieves 65 percent lower power for 51.2T switches.", [ev])
    assert bad_num.verdict in ("weak", "unsupported")
    assert "65" in " ".join(bad_num.numbers_missing)

    unrelated = verify.check_claim("Quantum key distribution spans 500 km of fiber.", [ev])
    assert unrelated.verdict == "unsupported"

    none = verify.check_claim("anything", [])
    assert none.verdict == "unsupported"


def test_verify_claims_citations():
    from zjnote.rag import verify
    ev = {1: "silicon photonic channels reduce power by 35 percent",
          2: "expert load imbalance below 3 percent with online statistics"}
    claims = [{"text": "Silicon photonic channels reduce power by 35 percent.", "citations": [1]},
              {"text": "Expert load imbalance is below 3 percent.", "citations": [2]},
              {"text": "Something entirely different about bananas.", "citations": [1]}]
    out = verify.verify_claims(claims, ev)
    assert out[0]["anchor_strength"] == "strong"
    assert out[1]["anchor_strength"] in ("strong", "weak")
    assert out[2]["anchor_strength"] == "unsupported"
    assert out[0]["citations"] == [1]


def test_ask_pipeline_with_fake_llm(indexed):
    """整条问答链：改写 → 检索 → 重排 → 生成 → 核验，LLM 全部走 fake。"""
    from zjnote.rag import answer as answer_mod
    settings, _ = indexed
    fake = FakeLLM({
        "query_rewrite": json.dumps({"queries": ["co-packaged optics 51.2T"],
                                     "keywords": ["cpo"]}),
        "rerank": json.dumps({"scores": [{"id": 1, "score": 3, "why": "直接相关"}]}),
        "ask": json.dumps({"claims": [
            {"text": "The paper demonstrates a co-packaged optics engine achieving 35 percent lower power.",
             "citations": [1]},
            {"text": "It also cures cancer in mice.",
             "citations": [1]},
        ], "unanswered": "", "confidence": "high"}),
    })
    ans = answer_mod.ask(settings, "What power saving does the co-packaged optics engine achieve?",
                         limit=5, llm=fake)
    assert not ans.refused
    texts = [c["text"] for c in ans.claims]
    assert any("co-packaged" in t for t in texts)
    # 无证据支撑的论断必须被剔除
    assert not any("cancer" in t for t in texts)
    assert ans.claims[0]["sources"], "引用的来源必须解析成 doc/page"
    assert ans.claims[0]["sources"][0]["page"] >= 1
    assert "剔除" in (ans.unanswered or "")


def test_ask_refuses_on_empty_library(settings):
    """没有任何索引时，必须拒答而不是瞎编。"""
    from zjnote.rag import answer as answer_mod
    ans = answer_mod.ask(settings, "co-packaged optics power", llm=FakeLLM({}))
    assert ans.refused
    assert ans.unanswered


def test_ask_budget_degrade(indexed):
    from zjnote.llm import budget
    from zjnote.rag import answer as answer_mod
    settings, _ = indexed
    # v1.24.0（R23-D）：预算口径改为 **token**（金额口径已从产品面移除）。
    settings.raw["budget"] = {"daily_tokens": 1, "monthly_tokens": 1, "on_exceed": "degrade"}
    conn = None
    from zjnote.core import store
    conn = store.connect(settings)
    # 注意：`budget.used()` 用**本地时间**切分"今天/本月"（time.strftime）。
    # 这里若用 SQLite 的 `strftime('now')`（UTC），在 UTC+8 的 00:00–08:00 之间
    # 插进去的日期会落在"昨天"，预算统计读不到 → 断言假失败（v1.13.0 凌晨实测）。
    import time as _time
    conn.execute("INSERT INTO llm_calls(task, profile, model, cached, ok, latency_ms, tokens_in,"
                 " tokens_out, cost_usd, at) VALUES('ask','fake','fake',0,1,1,1,1,10,?)",
                 (_time.strftime("%Y-%m-%dT%H:%M:%S"),))
    conn.commit()
    b = budget.check(settings, conn)
    conn.close()
    # v1.24.0：超限原因改说"token 上限"（金额口径已删）
    assert not b["ok"] and "token 上限" in b["reason"], b
    ans = answer_mod.ask(settings, "co-packaged optics", llm=FakeLLM({}))
    assert ans.refused
    assert "预算" in ans.unanswered, ans.unanswered


def test_answer_rendering(indexed):
    from zjnote.rag import answer as answer_mod
    settings, _ = indexed
    fake = FakeLLM({"ask": json.dumps({"claims": [
        {"text": "The engine lowers power by 35 percent.", "citations": [1]}],
        "unanswered": "", "confidence": "high"})})
    ans = answer_mod.ask(settings, "power reduction of the co-packaged optics engine",
                         limit=3, llm=fake)
    txt = answer_mod.answer_text(ans)
    assert txt and ("35" in txt or "拒答" in txt)
    md = answer_mod.render_markdown(ans)
    assert "### 证据" in md
