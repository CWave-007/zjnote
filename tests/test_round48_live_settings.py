"""第 48 轮 P1-3b：后端长任务 `_live()` 修复 + W62 门禁盲区收口 的回归测试。

纯离线、不碰真库、不联网、不烧模型。

背景（`.work/r48/analysis/p1-scan-b-contract-geom-state.md` C1/C2/C3）：
v1.24.0 把 7 处长任务从启动快照 `LLM(s)` 改成 `_live()`，但 W62 静态门只查字面 `LLM(s)` +
`def job()/def run()`，于是 `jobs.submit(... lambda: merge.propose(s, slug))` 这类**lambda 快照**
整类漏网（改路由不生效复发），另有 `"def run(():",` typo 永不匹配。

覆盖：
  · 静态：`zjnote/api/app.py` 的三处长任务（propose / apply / advice）必须用当前配置；
  · 静态：W62 纯函数 `_w62_live_settings` 的正例（当前 app.py → 0 违规）与反例（坏字符串 → 必红）；
  · 静态：注释/docstring 里引用旧实现不得假红，且不得把注释里的 `_live()` 当真实调用；
  · 行为：monkeypatch `_live()` 的取值源与 `jobs.submit` 的"执行队列"，断言任务体在**执行时**
    取配置（排队期间改配置也生效）；旧实现（闭包 `s`）与"提交时取一次"两种错法都会让本测试变红。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / ".pylibs"))

from zjnote.qa.gates import _py_code_only, _w62_live_settings  # noqa: E402

APP_PY = ROOT / "zjnote" / "api" / "app.py"
GATES_PY = ROOT / "zjnote" / "qa" / "gates.py"


def _app_src() -> str:
    return APP_PY.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# ① 静态：三处 lambda 快照已改成"任务体内取当前配置"
# ---------------------------------------------------------------------------

def test_app_py_long_tasks_no_longer_use_startup_snapshot() -> None:
    """C1/C2 的直接回归：三处长任务不许再把启动快照 `s` 传进去。"""
    code = _py_code_only(_app_src())
    # 旧实现（必须消失）
    assert "merge.propose(s" not in code, "propose 又用启动快照 s 了（改路由不生效）"
    assert "merge.apply(s" not in code, "apply 又用启动快照 s 了（改路由不生效）"
    assert "triggers.analyze(s" not in code, "advice 又用启动快照 s 了（改路由不生效）"
    # 新实现（必须存在）
    assert "merge.propose(cur, slug)" in code
    assert "merge.apply(cur, slug)" in code
    assert "triggers.analyze(cur," in code


def test_w62_positive_current_app_py_passes() -> None:
    """正例：当前 app.py 必须 0 违规（否则门禁一上线就是假红）。"""
    assert _w62_live_settings(_app_src()) == []


def test_w62_wired_into_check_web_and_typo_removed() -> None:
    """门必须真的接进 `check_web`，且 `def run(():` typo 必须删掉（它永不匹配）。"""
    src = GATES_PY.read_text(encoding="utf-8")
    # 只看**代码**：注释/docstring 里可以引用这个 typo 说明历史，但那不算门里的判据
    code = _py_code_only(src)
    assert '"def run(():",' not in code, "W62 的 `def run(():` typo 又回来了（永不匹配 ⇒ 假绿）"
    assert "_w62_live_settings(_app_src)" in code, "W62 纯函数没接进 check_web"


# ---------------------------------------------------------------------------
# ② 静态：W62 反例——坏字符串必须判红（门可红，不是摆设）
# ---------------------------------------------------------------------------

BAD_SNIPPETS = {
    "propose-lambda-snapshot": (
        'x = jobs.submit("propose:tax__x", lambda: merge.propose(s, slug))\n',
        "merge.propose",
    ),
    "apply-lambda-snapshot": (
        'x = jobs.submit("apply:tax__x", lambda: merge.apply(\n    s, slug))\n',
        "merge.apply",
    ),
    "advice-lambda-snapshot": (
        'x = jobs.submit("advice", lambda: triggers.analyze(s, None))\n',
        "triggers.analyze",
    ),
    "llm-startup-snapshot": (
        "with LLM(s) as llm:\n    pass\n",
        "LLM(s)",
    ),
    "named-job-def-snapshot": (
        "def job():\n    return merge.propose(s, slug)\n"
        'x = jobs.submit("propose:tax__x", job)\n',
        "merge.propose",
    ),
    "task-body-without-live": (
        'x = jobs.submit("advice", lambda: triggers.analyze(fake_settings, None))\n',
        "_live()",
    ),
}


@pytest.mark.parametrize("label", sorted(BAD_SNIPPETS))
def test_w62_negative_snippets_fail(label: str) -> None:
    src, needle = BAD_SNIPPETS[label]
    bad = _w62_live_settings(src)
    assert bad, f"W62 没抓到坏写法（假绿）：{label}"
    assert any(needle in v for v in bad), f"{label} 的判红理由不含 {needle!r}：{bad}"


def test_w62_good_snippets_pass() -> None:
    """反例的反面：任务体内取当前配置（含请求时 `x = _live()` 的合法形态）不得假红。"""
    good = (
        "def job():\n"
        "    cur = _live()\n"
        "    return merge.propose(cur, slug)\n"
        'x = jobs.submit("propose:tax__x", job)\n'
        'y = jobs.submit("propose:tax__x", lambda: merge.propose(_live(), slug))\n'
        "def route():\n"
        "    cur = _live()\n"
        '    return jobs.submit("recommend", lambda: rank.run_daily(cur, limit=8))\n'
    )
    assert _w62_live_settings(good) == []


def test_w62_ignores_comments_and_docstrings() -> None:
    """注释/docstring 里引用旧实现不得假红；注释里写 `_live()` 也不得掩盖真违规。"""
    src = (
        "def job():\n"
        '    """旧实现：jobs.submit("p", lambda: merge.propose(s, slug))"""\n'
        "    cur = _live()\n"
        "    return merge.propose(cur, slug)\n"
        'x = jobs.submit("p", job)\n'
        "# with LLM(s) as llm:\n"
        "#     merge.apply(s, slug)\n"
    )
    assert _w62_live_settings(src) == []
    # 反向：任务体真违规 + 注释里写了 _live() —— 仍必须判红
    sneaky = (
        'x = jobs.submit("p", lambda: merge.propose(s, slug))  # 应该改成 _live()\n'
    )
    assert _w62_live_settings(sneaky), "注释里的 `_live()` 把真违规掩盖了（假绿）"


def test_w62_no_submit_parsed_is_red() -> None:
    """一处 jobs.submit 都解析不到 ⇒ 门禁不成立 ⇒ 必须红（不许静默通过）。"""
    assert _w62_live_settings("def f():\n    return 1\n")


# ---------------------------------------------------------------------------
# ③ 行为：任务体在**执行时**取当前配置（排队期间改配置也生效）
# ---------------------------------------------------------------------------

ROUTES = {
    "propose": ("/api/v1/survey/propose", {"slug": "tax__x"}),
    "apply": ("/api/v1/survey/apply", {"slug": "tax__x"}),
    "advice": ("/api/v1/survey/advice/analyze", {"slug": "tax__x"}),
}


def _patch_long_tasks(monkeypatch, seen: dict) -> None:
    """替掉 merge.propose / merge.apply / triggers.analyze，只记录**任务体拿到的 settings**。"""
    from zjnote.survey import merge, triggers

    def _record(key):
        def _fn(cur, *a, **kw):
            seen[key] = cur
            return {"ok": True, "key": key}
        return _fn

    monkeypatch.setattr(merge, "propose", _record("propose"))
    monkeypatch.setattr(merge, "apply", _record("apply"))
    monkeypatch.setattr(triggers, "analyze", _record("advice"))


def _fresh_settings(settings):
    """同库再 load 一次 → 一个**不同对象**的 Settings（模拟"设置页改了配置后的当前配置"）。"""
    from zjnote.config import load_settings
    return load_settings(settings.library_root)


@pytest.mark.parametrize("route", sorted(ROUTES))
def test_task_body_reads_live_settings(route, settings, monkeypatch) -> None:
    """任务体拿到的必须是 `_live()`（当前配置），不是 create_app 时捕获的启动快照。"""
    from fastapi.testclient import TestClient

    from zjnote.api import jobs as jobs_mod
    from zjnote.api.app import create_app

    snap = settings
    live = _fresh_settings(settings)
    assert live is not snap
    monkeypatch.setattr("zjnote.settings_store.current", lambda: live)

    seen: dict = {}
    _patch_long_tasks(monkeypatch, seen)

    calls: list[str] = []

    def _sync_submit(name, fn, *a, **kw):        # 假执行队列：提交即执行
        calls.append(name)
        fn(*a, **kw)
        return "jid-sync"

    monkeypatch.setattr(jobs_mod, "submit", _sync_submit)
    client = TestClient(create_app(snap, readonly=True))
    path, payload = ROUTES[route]
    r = client.post(path, json=payload)
    assert r.status_code == 200, r.text[:300]
    assert r.json().get("job_id") == "jid-sync", r.text[:300]

    got = seen.get(route)
    assert got is not None, f"{route} 的任务体没跑到（calls={calls}）"
    assert got is live, f"{route} 的任务体用了启动快照（应为当前配置 _live()）"
    assert got is not snap


def test_task_reads_settings_at_execution_time_not_submit_time(settings, monkeypatch) -> None:
    """关键语义：`_live()` 必须在**任务体执行时**取。

    反例一（旧实现）：闭包捕获启动快照 `s` → 执行时拿到 snap（本测试变红）；
    反例二（半吊子）：提交时先 `cur = _live()` 再塞进 lambda → 执行时拿到 at_submit（本测试变红）。
    """
    from fastapi.testclient import TestClient

    from zjnote.api import jobs as jobs_mod
    from zjnote.api.app import create_app

    snap = settings
    at_submit = _fresh_settings(settings)
    at_run = _fresh_settings(settings)
    assert len({id(snap), id(at_submit), id(at_run)}) == 3

    monkeypatch.setattr("zjnote.settings_store.current", lambda: at_submit)
    seen: dict = {}
    _patch_long_tasks(monkeypatch, seen)

    queue: list[tuple[str, object]] = []

    def _defer(name, fn, *a, **kw):              # 假执行队列：只排队，不执行
        queue.append((name, fn))
        return "jid-queued"

    monkeypatch.setattr(jobs_mod, "submit", _defer)
    client = TestClient(create_app(snap, readonly=True))

    for route, (path, payload) in ROUTES.items():
        r = client.post(path, json=payload)
        assert r.status_code == 200, r.text[:300]
        assert r.json().get("job_id") == "jid-queued"

    # "排队期间用户在设置页改了配置" → 任务真正执行时必须读到 at_run
    monkeypatch.setattr("zjnote.settings_store.current", lambda: at_run)
    assert len(queue) == len(ROUTES)
    for _name, fn in queue:
        fn()

    assert set(seen) == {"propose", "apply", "advice"}, seen
    for key, got in seen.items():
        assert got is at_run, f"{key} 的任务体没在执行时取当前配置（提交时取 = 仍是快照）"
        assert got is not at_submit and got is not snap
