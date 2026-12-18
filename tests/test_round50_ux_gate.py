"""R50 / B1-07：V61 新语义判据 + G-UX 门的单测（不需要 Chrome / 服务在跑）。

覆盖：
  ① V61 的**强时序断言**在源码里齐备（同步关窗 / 请求发起瞬间 mask 已隐藏 /
     performance resource 交叉验证 / importStart 恰好 1 次 / 失败可恢复 + toast 原因）；
  ② 旧"阻塞 modal / 等响应后关窗 / 跳过状态文案"的判据**已删除**（不是并存放宽）；
  ③ V61 不许出现 skip 分支（不放宽）；
  ④ G-UX 预算常量与三档判定纯函数（忙时关窗 ≤1s；空闲 ≤3s；写锁 ≤5s；skip 必须点名）；
  ⑤ `qa accept` 接线：ux 进 demo/full 子集、`_ux_gate` 对 pass/fail/skip/崩溃的 rc 映射。
"""
from __future__ import annotations

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
BROWSER = ROOT / "zjnote/qa/browser.py"


def _v61_src() -> str:
    """抽 `_v61` 函数体（从 def 到下一个 `_v57` 定义之前）。"""
    src = BROWSER.read_text(encoding="utf-8")
    i = src.index("def _v61(ctx, rows, failures)")
    j = src.index("def _v57(ctx, rows, failures)")
    assert i < j
    return src[i:j]


# ---------------------------------------------------------------------------
# ① V61 新判据齐备
# ---------------------------------------------------------------------------

def test_v61_has_new_timing_assertions():
    body = _v61_src()
    for token in (
        "_V61_HOOKS_JS",                  # fetch / hidden setter 探针
        "_V61_CLICK_JS",
        "_V61_STATE_JS",
        "hiddenSync",                     # 点击返回即已关窗
        "maskHidden",                     # 每个请求发起瞬间的 mask 可见性
        "performance.getEntriesByType",   # resource timing 交叉验证
        "resource startTime",
        "import_hits",                    # POST /api/v1/import 计数（路由桩，只读）
        "importStart",
        "重新打开导入",                    # 失败可恢复入口
        "导入提交失败",                    # 失败 toast
        "已自动跳过",                      # 重复项新语义（不再阻塞弹窗）
        "1000",                           # 关窗硬预算 1s
    ):
        assert token in body, f"V61 缺关键断言/证据字段：{token}"


def test_v61_old_blocking_modal_assertions_removed():
    body = _v61_src()
    for gone in (
        "status_after_skip",              # 旧"点跳过后状态文案"
        "dup_dialog",                     # 旧"等重复弹窗出现"
        "has_overwrite",                  # 旧"弹窗必须有跳过/覆盖"
        "data-x=skip",                    # 旧跳过按钮
        "该文献已在库中",                  # 旧阻塞 modal 文案
        "sent.append",                    # 旧请求记录方式
    ):
        assert gone not in body, f"旧阻塞弹窗/等响应判据残留：{gone}"


def test_v61_does_not_skip_or_weaken():
    body = _v61_src()
    assert "skipped" not in body, "V61 不许有 skip 分支（不放宽）"
    assert body.count("_fail(") >= 8, "关键断言数量不足，疑似被削弱"
    # 每条失败消息都要带 V61 前缀，否则浏览器门输出里定位不到是哪一条
    assert 'failures.append("V61 ' in body


def test_v61_still_registered():
    src = BROWSER.read_text(encoding="utf-8")
    assert 'if _want("V61"):' in src
    assert "_v61(ctx, rows, failures)" in src


# ---------------------------------------------------------------------------
# ② G-UX 预算常量 & 纯判定
# ---------------------------------------------------------------------------

def _measure(**kw) -> dict:
    base = {"close_ms": 200.0, "injected_latency_ms": 6000, "busy_mode": "cdp_latency",
            "requests_after_click": 1, "requests_with_mask_visible": 0,
            "pending_at_sync": 1, "hidden_after_300ms": True,
            "not_waiting_for_response": True, "not_waiting_detail": "ok"}
    base.update(kw)
    return base


def test_ux_budget_constants_pinned():
    from zjnote.qa import ux

    assert ux.BUSY_CLOSE_BUDGET_MS == 1000.0
    assert ux.IDLE_READY_BUDGET_S == 3.0
    assert ux.BUSY_READY_BUDGET_S == 5.0
    assert ux.IDLE_RUNS >= 3, "空闲启动至少 3 次取中位，不许单次拍脑袋"
    assert ux.BUSY_INJECT_LATENCY_MS > ux.BUSY_CLOSE_BUDGET_MS * 3, \
        "注入延迟必须远大于预算，否则'没等响应'不可证"


def test_judge_busy_close_positive():
    from zjnote.qa import ux

    checks = ux.judge_busy_close(_measure())
    assert all(c["ok"] for c in checks), checks


@pytest.mark.parametrize("override,red_name", [
    ({"close_ms": 2500.0}, "close_within_1s"),                 # 超过 1s 预算
    ({"close_ms": None}, "close_within_1s"),                   # 根本没量到关窗
    ({"requests_after_click": 0}, "request_issued_after_click"),   # 没发请求 = 测量无效
    ({"requests_with_mask_visible": 1}, "mask_hidden_before_every_request"),
    ({"pending_at_sync": 0}, "closed_with_request_inflight"),
    ({"not_waiting_for_response": False}, "did_not_wait_for_response"),
    ({"hidden_after_300ms": False}, "mask_hidden_after_300ms"),    # 关窗后复查又出现/没关
])
def test_judge_busy_close_negative(override, red_name):
    from zjnote.qa import ux

    checks = ux.judge_busy_close(_measure(**override))
    by = {c["name"]: c for c in checks}
    assert by[red_name]["ok"] is False, checks
    assert not all(c["ok"] for c in checks)


def test_judge_startup_positive():
    from zjnote.qa import ux

    idle = [{"ok": True, "create_app_s": v, "health_ok": True} for v in (0.4, 0.45, 0.5)]
    busy = {"ok": True, "create_app_s": 0.6, "health_ok": True, "load1": "1.0"}
    checks = ux.judge_startup(idle, busy)
    assert all(c["ok"] for c in checks), checks


def test_judge_startup_over_budget_red():
    from zjnote.qa import ux

    idle = [{"ok": True, "create_app_s": 3.5, "health_ok": True}] * 3
    busy = {"ok": True, "create_app_s": 5.5, "health_ok": True}
    checks = {c["name"]: c for c in ux.judge_startup(idle, busy)}
    assert checks["idle_startup_budget"]["ok"] is False
    assert checks["busy_startup_budget"]["ok"] is False


def test_judge_startup_missing_run_never_green():
    from zjnote.qa import ux

    idle = [{"ok": False, "error": "boom"}] * 3
    busy = {"ok": False, "error": "boom"}
    checks = {c["name"]: c for c in ux.judge_startup(idle, busy)}
    assert checks["idle_startup_budget"]["ok"] is False
    assert checks["busy_startup_budget"]["ok"] is False


# ---------------------------------------------------------------------------
# ③ skip 必须点名（不假绿）
# ---------------------------------------------------------------------------

def test_ux_skip_names_chrome_and_service(monkeypatch):
    from zjnote.qa import ux

    monkeypatch.setattr(ux, "_playwright_problem",
                        lambda settings: "无可用 Chrome/Chromium（探针注入）")
    monkeypatch.setattr(ux, "_service_problem",
                        lambda base: "服务不可达 http://127.0.0.1:1（探针注入）")
    monkeypatch.setattr(ux, "startup_budget", lambda **kw: (
        [{"ok": True, "create_app_s": 0.4, "health_ok": True}] * 3,
        {"ok": True, "create_app_s": 0.5, "health_ok": True}))
    r = ux.run(base="http://127.0.0.1:1", settings=object())
    assert r["skipped"] is True and r["pass"] is False and int(r["rc"]) == 3
    assert "无可用 Chrome/Chromium" in r["skip_reason"]
    assert "服务不可达" in r["skip_reason"]
    assert "SKIP" in r["skip_reason"], "skip 必须在理由里明说 SKIP"
    # 启动预算照测（信息证据），但整门不得是 pass
    assert r["checks"], "skip 时也要落启动预算结果"
    assert r["pass"] is False


# ---------------------------------------------------------------------------
# ④ qa accept 接线
# ---------------------------------------------------------------------------

def test_ux_gate_registered_in_demo_and_full():
    from zjnote.qa import accept

    full = dict(accept.FULL)
    assert full.get("ux") == "_ux_gate", "ux 门必须进 FULL（demo 由 FULL 派生）"
    assert "ux" in [n for n, _ in accept.DEMO]
    assert "ux" in [n for n, _ in accept._select_gates("demo")]


def test_ux_gate_skip_maps_to_named_skip(monkeypatch, tmp_path):
    from zjnote.qa import accept, ux

    monkeypatch.setattr(ux, "run", lambda **kw: {
        "pass": False, "skipped": True, "rc": 3,
        "skip_reason": "无可用 Chrome/Chromium：探针注入", "checks": []})
    rec = accept._ux_gate(env={}, gate_timeout=60.0, outdir=tmp_path)
    assert rec["pass"] is False and rec["skipped"] is True and rec["rc"] == 3
    assert "探针注入" in rec["skip_reason"]


def test_ux_gate_pass_and_fail_map_to_rc(monkeypatch, tmp_path):
    from zjnote.qa import accept, ux

    monkeypatch.setattr(ux, "run", lambda **kw: {
        "pass": True, "skipped": False, "rc": 0,
        "checks": [{"name": "close_within_1s", "ok": True}]})
    rec = accept._ux_gate(env={}, gate_timeout=60.0, outdir=tmp_path)
    assert rec["pass"] is True and rec["rc"] == 0
    monkeypatch.setattr(ux, "run", lambda **kw: {
        "pass": False, "skipped": False, "rc": 1,
        "checks": [{"name": "close_within_1s", "ok": False}]})
    rec = accept._ux_gate(env={}, gate_timeout=60.0, outdir=tmp_path)
    assert rec["pass"] is False and rec["rc"] == 1


def test_ux_gate_crash_is_red_not_skip(monkeypatch, tmp_path):
    from zjnote.qa import accept, ux

    def boom(**kw):
        raise RuntimeError("kaboom")

    monkeypatch.setattr(ux, "run", boom)
    rec = accept._ux_gate(env={}, gate_timeout=60.0, outdir=tmp_path)
    assert rec["pass"] is False and rec["skipped"] is False and rec["rc"] == 1
    assert "kaboom" in rec.get("error", "")
