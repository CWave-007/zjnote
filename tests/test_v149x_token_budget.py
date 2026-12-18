"""v1.49.x 可用性修复：**max token 动态预算 + 截断/解析恢复 + 设置页可调**。

现场（用户实测）：综述编译一次输出 7543 tokens、`survey_compile.max_tokens=8000`、
thinking=high → `finish_reason=length` 截断 → JSON 残缺 → 上层兜底"模型没有任何可用输出"。
根因有两层：
  ① 各任务默认上限是按早期小模型定的（tldr 400 / qa_judge 1500 / ask 3000）；
  ② 除了"空文本"，`chat_json` 对"有文本但被截断/解析不了"**没有任何恢复动作**。

覆盖（全部离线，不联网、不写真实库）：
  A. 动态地板纯函数边界（小输入 / 大输入 / 模型 cap / 未知 cap / 任务下限 / base 只抬不降）
  B. thinking 与正文预算的关系（思考开关时不低于地板）
  C. `finish_reason=length` 且**文本非空** → 触发重试（关思考 + 扩预算）
  D. 解析失败 → 触发重试；重试成功则返回可用 JSON
  E. 全部失败 → `LLMError` 携带 finish_reason / max_tokens / tokens_out / parse_error
  F. 配置默认值确实被抬高（防回归到旧的小上限）
"""
from __future__ import annotations

import json

import pytest


# ---------------------------------------------------------------------------
# A. 动态地板：pure function 的边界
# ---------------------------------------------------------------------------

def test_budget_floor_task_minimums():
    """小输入也要抬起任务地板（tldr≥1000 / translate≥4096 / survey_compile≥12000）。"""
    from zjnote.llm.client import budget_floor

    assert budget_floor("survey_compile") >= 12000
    assert budget_floor("ask") >= 6000
    assert budget_floor("recommend") >= 3000
    assert budget_floor("translate") >= 4096
    assert budget_floor("tldr") >= 1000
    # 具体值（便于发现"悄悄改小"）
    assert budget_floor("survey_compile") == 12000
    assert budget_floor("ask") == 6000


def test_budget_floor_unknown_task_uses_global_minimum():
    """未知任务没有任务下限，但仍要有全局地板（结构化 JSON < 1024 基本都是残缺的）。"""
    from zjnote.llm.client import FLOOR_MIN, budget_floor

    assert budget_floor("no-such-task") == FLOOR_MIN
    assert budget_floor("") == FLOOR_MIN
    assert budget_floor(None) == FLOOR_MIN
    assert FLOOR_MIN >= 1024


def test_budget_floor_large_input_raises_budget():
    """**大输入要大输出**：input_tokens*1.2 超过任务下限时以输入为准。"""
    from zjnote.llm.client import budget_floor

    # 100k 输入 × 1.2 = 120k > 任务下限 6000
    assert budget_floor("ask", input_tokens=100_000) == 120_000
    # 10k 输入 × 1.2 = 12k > ask 的 6000
    assert budget_floor("ask", input_tokens=10_000) == 12_000
    # 刚好在临界点以下：仍取任务下限
    assert budget_floor("ask", input_tokens=1_000) == 6_000


def test_budget_floor_small_input_does_not_shrink_budget():
    """小输入**绝不能把预算拉低**（旧实现里 `max_tokens = 0 or ...` 这种写法很危险）。"""
    from zjnote.llm.client import budget_floor

    assert budget_floor("tldr", input_tokens=10) >= 1000
    assert budget_floor("tldr", input_tokens=0) >= 1000
    assert budget_floor("ask", input_tokens=1) >= 6000


def test_budget_floor_model_cap_clamps():
    """模型 cap 已知时必须夹住（上游对超 cap 的 max_tokens 常直接 400）。"""
    from zjnote.llm.client import budget_floor

    # cap 比任务下限小 → 取 cap
    assert budget_floor("survey_compile", model_cap=8000) == 8000
    # cap 比需求大 → 不受 cap 影响（地板仍是全局最小值 1024）
    assert budget_floor("tldr", model_cap=200_000) == 1024
    # 大输入 + 小 cap → 仍夹到 cap（否则上游 400）
    assert budget_floor("ask", input_tokens=1_000_000, model_cap=16000) == 16000


def test_budget_floor_unknown_model_cap_means_no_ceiling():
    """`model_cap=0/未知` **不设上限** —— 绝不能因此把预算变小（旧行为兼容）。"""
    from zjnote.llm.client import budget_floor

    assert budget_floor("ask", input_tokens=500_000, model_cap=0) == 600_000
    assert budget_floor("ask", input_tokens=500_000) == 600_000
    assert budget_floor("ask", input_tokens=500_000, model_cap=None) == 600_000


def test_budget_floor_base_only_raises():
    """调用方显式给了更大的 base → **以 base 为准，只抬不降**。"""
    from zjnote.llm.client import budget_floor

    assert budget_floor("tldr", base=50_000) == 50_000
    assert budget_floor("tldr", base=10) == 1024      # 比地板小的 base 不生效
    # base 很大但已知 cap 时仍要夹（否则上游 400）
    assert budget_floor("tldr", base=50_000, model_cap=16_000) == 16_000


def test_budget_floor_tolerates_bad_inputs():
    """负数 / 非数字 / None 一律按 0 处理，绝不返回负数或抛异常。"""
    from zjnote.llm.client import budget_floor

    assert budget_floor("ask", input_tokens=-5, base=-100, model_cap=-1) >= 6000
    assert budget_floor("ask", input_tokens="oops", base=None, model_cap=0) >= 6000


# ---------------------------------------------------------------------------
# B. thinking 与正文预算：思考开启时不低于地板
# ---------------------------------------------------------------------------

def test_thinking_floor_not_below_budget_floor():
    """**thinking 开着时预算不低于地板**（用户现场：8000 被思考吃光的同类问题）。

    `chat()` 的顺序是：effective_max_tokens → budget_floor → effective_max_tokens，
    最后一步保证"地板算出来的值比 THINKING_MIN_TOKENS 小时，思考档仍守住 8000"。
    """
    from zjnote.llm.client import THINKING_MIN_TOKENS, budget_floor, effective_max_tokens

    # 模拟 chat() 的三步链
    def chain(task, *, thinking, base=0, input_tokens=0, cap=0):
        mt = effective_max_tokens(base, thinking)
        mt = budget_floor(task, input_tokens=input_tokens, base=mt, model_cap=cap)
        return effective_max_tokens(mt, thinking)

    # 未知任务（地板 1024）但 thinking=high → 仍要 8000
    assert chain("no-such-task", thinking="high") >= THINKING_MIN_TOKENS
    # tldr 地板 1000 < 8000，thinking=low → 8000
    assert chain("tldr", thinking="low") >= THINKING_MIN_TOKENS
    # survey_compile 地板 12000 > 8000 → 12000（思考 + 正文共用，仍要够）
    assert chain("survey_compile", thinking="high") == 12000
    # thinking=off → 只看地板，不被抬到 8000
    assert chain("tldr", thinking="off") == 1024
    assert chain("no-such-task", thinking="off") == 1024


def test_effective_max_tokens_backward_compatible():
    """`effective_max_tokens` 保留旧契约（只吃 base/thinking，不看任务与输入）。"""
    from zjnote.llm.client import THINKING_MIN_TOKENS, effective_max_tokens

    assert effective_max_tokens(3000, "high") == THINKING_MIN_TOKENS
    assert effective_max_tokens(12000, "high") == 12000     # 只抬不降
    assert effective_max_tokens(3000, "off") == 3000
    assert effective_max_tokens(0, None) == 0


# ---------------------------------------------------------------------------
# 假 LLM 基础设施（monkeypatch `LLM._request`，绝不联网）
# ---------------------------------------------------------------------------

def _make_llm(monkeypatch, responses, *, task_route=None):
    """造一个 `LLM`，把 `_request` 换成按调用顺序返回预置响应。

    `responses`：`[{text, finish_reason, usage?}, ...]`，每次 `_request` 消费一个。
    返回 `(llm, seen)`，`seen` 记录每次调用实际用的 `max_tokens / thinking`。
    """
    from zjnote.config import load_settings
    from zjnote.llm.client import LLM
    import zjnote.llm.providers as providers

    s = load_settings()
    # 给路由一个确定的默认值（不依赖用户本机 zjnote.json）
    s.raw["routes"] = {
        "ask": {"profile": "deepseek-official", "model": "deepseek-flash",
                "thinking": "off", "max_tokens": 3000},
        "survey_compile": {"profile": "deepseek-official", "model": "deepseek-flash",
                           "thinking": "high", "max_tokens": 8000},
        "notes_gen": {"profile": "deepseek-official", "model": "deepseek-flash",
                      "thinking": "off", "max_tokens": 6000},
    }
    if task_route:
        s.raw["routes"].update(task_route)

    # 模型 cap 由测试显式控制（默认未知 = 不设上限；这让断言只依赖纯函数）
    monkeypatch.setattr(providers, "model_caps",
                        lambda _s, _p, _m: {"json": True, "vision": True})

    llm = LLM(s)
    # 测试隔离：不读/不写任何真实缓存（否则同文件后面的用例会命中前一个用例的响应，
    # 表现为"seen 为空/直接返回旧 JSON"）。
    from zjnote.llm import cache as _cache_mod
    monkeypatch.setattr(_cache_mod.Cache, "get", lambda *_a, **_k: None)
    monkeypatch.setattr(_cache_mod.Cache, "put", lambda *_a, **_k: None)
    try:
        from zjnote.llm import client as _c
        _c._BREAKER.clear()
    except Exception:
        pass
    seen: list[dict] = []
    queue = list(responses)

    def fake_request(profile, model, messages, *, thinking, temperature, max_tokens,
                     json_mode, timeout, deadline_s=None):
        seen.append({"max_tokens": max_tokens, "thinking": thinking,
                     "json_mode": json_mode})
        if not queue:
            raise AssertionError("_request 被多调用了一次（重试层数超出预期）")
        r = queue.pop(0)
        if isinstance(r, Exception):
            raise r
        raw = {
            "model": model,
            "choices": [{"index": 0,
                         "message": {"role": "assistant", "content": r.get("text", "")},
                         "finish_reason": r.get("finish_reason", "stop")}],
            "usage": r.get("usage") or {"prompt_tokens": 100,
                                        "completion_tokens": len(r.get("text", "")) // 4},
        }
        return raw

    monkeypatch.setattr(llm, "_request", fake_request)
    # 预算闸门与缓存都绕开（本测试只验证预算/重试策略）。
    # ⚠️ 缓存必须关掉：真实的 `Cache` 会按 (task,messages,params) 命中，
    # 不同用例送出相似消息时会读到上一个用例的缓存响应，导致"看起来没走 _request"。
    monkeypatch.setattr("zjnote.llm.client.budget.require", lambda *_a, **_k: None)
    monkeypatch.setattr("zjnote.llm.client.budget.record", lambda *_a, **_k: None)
    monkeypatch.setattr("zjnote.llm.cache.Cache.get", lambda *_a, **_k: None)
    monkeypatch.setattr("zjnote.llm.cache.Cache.put", lambda *_a, **_k: None)
    return llm, seen


# ---------------------------------------------------------------------------
# C. finish_reason=length 且文本非空 → chat_json 必须重试
# ---------------------------------------------------------------------------

def test_chat_json_retries_on_nonempty_truncated_json(monkeypatch):
    """**核心回归**：非空但被截断的 JSON（用户现场 7543/8000）必须触发重试并成功。

    旧实现：文本非空 → 直接 `parse_json` → `JSONParseError` → 上层兜底。
    新实现：`finish_reason=length` → 扩预算(×2) + thinking=off → 第二次拿到完整 JSON。
    """
    truncated = '{"summary": "本文提出一种共封装光学引擎，面向 51.2T 交换机", "points": [{"t": "8 通道'
    good = '{"summary": "本文提出一种共封装光学引擎", "points": [{"t": "8 通道硅光"}]}'
    llm, seen = _make_llm(monkeypatch, [
        {"text": truncated, "finish_reason": "length", "usage": {"prompt_tokens": 500,
                                                                 "completion_tokens": 8000}},
        {"text": good, "finish_reason": "stop", "usage": {"prompt_tokens": 500,
                                                           "completion_tokens": 900}},
    ])
    data, res = llm.chat_json("survey_compile", [{"role": "user", "content": "写综述"}])

    assert data == {"summary": "本文提出一种共封装光学引擎", "points": [{"t": "8 通道硅光"}]}
    assert len(seen) == 2, f"应当重试一次，实际请求 {len(seen)} 次"
    # 第二次：thinking 必须被强制关掉（思考与正文共用预算）
    assert seen[1]["thinking"] == "off"
    # 第二次：预算必须扩大
    assert seen[1]["max_tokens"] > seen[0]["max_tokens"], \
        f"重试没扩预算：{seen[0]['max_tokens']} -> {seen[1]['max_tokens']}"
    # Result.finish_reason 暴露给调用方（新属性）
    assert res.finish_reason == "stop"


def test_chat_json_truncation_retry_capped_by_model_cap(monkeypatch):
    """扩预算时**不能超过模型 cap**（上游会 400）。"""
    truncated = '{"a": [1, 2, 3'
    good = '{"a": [1, 2, 3]}'
    llm, seen = _make_llm(monkeypatch, [
        {"text": truncated, "finish_reason": "length"},
        {"text": good, "finish_reason": "stop"},
    ])
    import zjnote.llm.providers as providers
    # 模型上限 16000：首次若已 12000，翻倍应被封到 16000
    monkeypatch.setattr(providers, "model_caps",
                        lambda _s, _p, _m: {"json": True, "max_tokens": 16000})
    # 用显式 max_tokens 让首轮基数确定
    data, _ = llm.chat_json("survey_compile", [{"role": "user", "content": "x" * 35000}],
                            max_tokens=12000)
    assert data == {"a": [1, 2, 3]}
    assert seen[0]["max_tokens"] <= 16000
    assert seen[1]["max_tokens"] <= 16000, "扩预算必须夹在模型 cap 内"
    assert seen[1]["max_tokens"] > seen[0]["max_tokens"]


def test_chat_recover_retries_on_length_even_without_json_mode(monkeypatch):
    """**`chat()` 本身**在 `finish=length` 时也至少重试一次（不只 chat_json 路径）。"""
    llm, seen = _make_llm(monkeypatch, [
        {"text": "被截断的正文前半段", "finish_reason": "length"},
        {"text": "完整正文", "finish_reason": "stop"},
    ])
    res = llm.chat("notes_gen", [{"role": "user", "content": "写笔记"}])
    assert res.text == "完整正文"
    assert len(seen) == 2
    assert seen[1]["thinking"] == "off"
    assert seen[1]["max_tokens"] > seen[0]["max_tokens"]


# ---------------------------------------------------------------------------
# D. 解析失败 → 重试；重试成功则返回
# ---------------------------------------------------------------------------

def test_chat_json_retries_on_parse_failure(monkeypatch):
    """文本非空、`finish=stop`，但**根本不是 JSON**（模型输出废话）→ 也要重试。"""
    llm, seen = _make_llm(monkeypatch, [
        {"text": "好的，我来帮你分析这篇论文。首先……（完全不是 JSON）",
         "finish_reason": "stop"},
        {"text": '{"ok": true, "items": []}', "finish_reason": "stop"},
    ])
    data, _ = llm.chat_json("ask", [{"role": "user", "content": "给 JSON"}])
    assert data == {"ok": True, "items": []}
    assert len(seen) == 2
    assert seen[1]["thinking"] == "off"


def test_chat_json_accepts_code_fenced_json_without_retry(monkeypatch):
    """围栏/前后废话能被 `parse_json` 容忍时**不该**浪费一次重试。"""
    llm, seen = _make_llm(monkeypatch, [
        {"text": '这里是结果：\n```json\n{"v": 1}\n```\n以上。', "finish_reason": "stop"},
    ])
    data, _ = llm.chat_json("ask", [{"role": "user", "content": "q"}])
    assert data == {"v": 1}
    assert len(seen) == 1, "可解析时不应重试（钱不能白花）"


def test_chat_json_recover_can_be_disabled(monkeypatch):
    """调用方显式 `recover=False` 时保持旧行为（抛 JSONParseError，不重试）。"""
    from zjnote.llm.client import JSONParseError

    llm, seen = _make_llm(monkeypatch, [{"text": "not json", "finish_reason": "stop"}])
    with pytest.raises(JSONParseError):
        llm.chat_json("ask", [{"role": "user", "content": "q"}], recover=False)
    assert len(seen) == 1


# ---------------------------------------------------------------------------
# E. 全部失败 → LLMError 带诊断字段
# ---------------------------------------------------------------------------

def test_chat_json_final_failure_carries_diagnostics(monkeypatch):
    """重试全失败 → `LLMError` 消息里必须有 **finish_reason / max_tokens / tokens_out / parse_error**。

    这是"不得静默返回空对象"的落地：用户/日志必须能一眼判断
    "是预算不够（length）还是模型没按格式给（parse）"。
    """
    from zjnote.llm.client import LLMError

    trunc = '{"partial": "被截断的内容'
    llm, seen = _make_llm(monkeypatch, [
        {"text": trunc, "finish_reason": "length",
         "usage": {"prompt_tokens": 800, "completion_tokens": 8000}},
        {"text": trunc, "finish_reason": "length",
         "usage": {"prompt_tokens": 800, "completion_tokens": 16000}},
        # 第三次（×4）也许还存在；给足响应以免 AssertionError 掩盖真实断言
        {"text": trunc, "finish_reason": "length",
         "usage": {"prompt_tokens": 800, "completion_tokens": 32000}},
    ])
    with pytest.raises(LLMError) as ei:
        llm.chat_json("survey_compile", [{"role": "user", "content": "写综述"}])
    msg = str(ei.value)
    assert "finish_reason" in msg, msg
    assert "length" in msg, msg
    assert "max_tokens" in msg, msg
    assert "tokens_out" in msg, msg
    assert "parse_error" in msg, msg
    # 不得返回空对象（旧实现会静默返回 {}）
    assert ei.value.task == "survey_compile"
    # 至少尝试过一次重试
    assert len(seen) >= 2


def test_chat_json_never_silently_returns_empty_object(monkeypatch):
    """**不得静默返回空对象**：模型给 `{}` 是合法的（那是真的空），
    但"解析不了"必须抛错 —— 两者语义完全不同。"""
    from zjnote.llm.client import LLMError

    # 合法空对象：应当正常返回 {}
    llm, _ = _make_llm(monkeypatch, [{"text": "{}", "finish_reason": "stop"}])
    data, _ = llm.chat_json("ask", [{"role": "user", "content": "q"}])
    assert data == {}

    # 解析不了：必须抛错
    llm2, _ = _make_llm(monkeypatch, [
        {"text": "<<<garbage>>>", "finish_reason": "stop"},
        {"text": "<<<garbage>>>", "finish_reason": "stop"},
        {"text": "<<<garbage>>>", "finish_reason": "stop"},
    ])
    with pytest.raises(LLMError):
        llm2.chat_json("ask", [{"role": "user", "content": "q"}])


# ---------------------------------------------------------------------------
# F. 默认配置值确实被抬高（防回归）
# ---------------------------------------------------------------------------

def test_default_route_max_tokens_raised():
    """各任务默认上限**不得退回**到缺陷版本的小值（用户现场的直接原因）。"""
    from zjnote.config import DEFAULT_ROUTES

    expected = {
        "ask": 8000,
        "recommend": 4000,
        "tldr": 1200,
        "survey_compile": 16000,
        "notes_gen": 6000,
        "translate": 8192,
        "figure_ocr": 4096,
        "qa_judge": 3000,
        "query_rewrite": 1024,
        "rerank": 1600,
        "verify_claim": 1600,
    }
    for task, want in expected.items():
        assert task in DEFAULT_ROUTES, f"默认路由缺少任务 {task}"
        got = DEFAULT_ROUTES[task].get("max_tokens")
        assert got == want, f"{task}.max_tokens 期望 {want}，实际 {got}"


def test_default_route_thinking_settings_preserved():
    """**thinking 设置保留**（survey_compile 仍是 high 等），不能为了预算把能力降掉。"""
    from zjnote.config import DEFAULT_ROUTES

    assert DEFAULT_ROUTES["survey_compile"]["thinking"] == "high"
    assert DEFAULT_ROUTES["ask"]["thinking"] == "low"
    assert DEFAULT_ROUTES["notes_gen"]["thinking"] == "off"


def test_default_budget_raised_and_zero_means_unlimited():
    """预算默认值抬高；`0 = 不限制` 的语义由 `budget.check` 保持。"""
    from zjnote.config import DEFAULT_BUDGET

    assert DEFAULT_BUDGET["daily_tokens"] >= 50_000_000
    assert DEFAULT_BUDGET["monthly_tokens"] >= 1_000_000_000
    assert DEFAULT_BUDGET["on_exceed"] in ("degrade", "refuse")


def test_defaults_are_deep_copied_not_shared():
    """F-27 回归：默认值必须深拷贝，测试/运行期改 raw 不能污染模块级 DEFAULT_*。"""
    from zjnote.config import DEFAULT_ROUTES, load_settings

    s = load_settings()
    s.raw["routes"]["ask"]["max_tokens"] = 1
    assert DEFAULT_ROUTES["ask"]["max_tokens"] == 8000


# ---------------------------------------------------------------------------
# G. 设置页保存路径：max_tokens 能经既有 PUT 写进去（后端字段级合并）
# ---------------------------------------------------------------------------

def test_settings_put_merges_max_tokens_without_dropping_siblings(tmp_path, monkeypatch):
    """设置页只发一张路由的一个字段时，**同路由的其它字段不能被清掉**。

    前端保存 max_tokens 用的是 `api.settingsSave({routes:{task:{max_tokens}}})`，
    后端 `_merge_section` 负责逐层合并；这里直接测那个合并语义（不启服务、不联网）。
    """
    from zjnote.api.app import _merge_section

    old = {"routes": {"survey_compile": {"profile": "p", "model": "m",
                                         "thinking": "high", "max_tokens": 8000}}}
    new = {"routes": {"survey_compile": {"max_tokens": 16000}}}
    merged = {k: _merge_section(old.get(k), new.get(k)) for k in new}
    r = merged["routes"]["survey_compile"]
    assert r["max_tokens"] == 16000
    assert r["profile"] == "p" and r["model"] == "m" and r["thinking"] == "high", \
        "只改预算不能把 profile/model/thinking 清掉"


def test_truncation_retry_plan_doubles_and_caps():
    """重试计划：×2 递增、thinking 强制 off、到模型上限即停止。"""
    from zjnote.llm.client import truncation_retry_plan

    plan = truncation_retry_plan(max_tokens=8000)
    assert [p["max_tokens"] for p in plan] == [16000, 32000]
    assert all(p["thinking"] == "off" for p in plan)

    # 有 cap：翻倍会超过 cap 时封到 cap，之后不再产生重复档
    capped = truncation_retry_plan(max_tokens=8000, model_cap=20000)
    assert [p["max_tokens"] for p in capped] == [16000, 20000]
    # 第二步恰好等于 cap → 只剩一步（不含重复的 cap 档）
    capped2 = truncation_retry_plan(max_tokens=16000, model_cap=20000)
    assert [p["max_tokens"] for p in capped2] == [20000]
    # 已经在上限 → 无重试计划
    assert truncation_retry_plan(max_tokens=20000, model_cap=20000) == []


def test_approx_tokens_reasonable():
    """输入 token 近似值：中文/英文都不至于差一个量级。"""
    from zjnote.llm.client import approx_tokens

    msgs = [{"role": "user", "content": "x" * 3500}]
    n = approx_tokens(msgs)
    assert 900 <= n <= 1200, n            # 3500/3.5 = 1000（+ JSON 包装开销）
    assert approx_tokens([]) == 0         # "[]" 长度 2 / 3.5 → 0（空输入不抬预算）
    assert approx_tokens(None) == 0


def test_result_finish_reason_property():
    """`Result.finish_reason` 暴露给调用方；缓存命中/raw 缺失时为 ""，不抛异常。"""
    from zjnote.llm.client import Result

    r = Result(text="x", profile="p", model="m", task="t",
               raw={"choices": [{"finish_reason": "length"}]})
    assert r.finish_reason == "length"
    assert Result(text="x", profile="p", model="m", task="t").finish_reason == ""
    assert Result(text="x", profile="p", model="m", task="t", raw={}).finish_reason == ""
