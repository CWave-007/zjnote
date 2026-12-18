"""任务上下文桥（v1.49.x）。

产品模块（recommend/survey/ingest）只依赖 core，不能 import `zjnote.api.jobs`
（那会把 api 层拖进 labs-* 子仓；build_repos 会直接判失败）。这里提供一个
**可选**的轻量桥：API 启动时 `jobs.bind()` 把实现注册进来；CLI/库模式没有注册时
所有函数都是 no-op（检查点不生效，但功能不受影响）。
"""
from __future__ import annotations

from typing import Any, Callable

_IMPL: dict[str, Callable[..., Any]] = {}


def configure(**impl: Callable[..., Any]) -> None:
    """由 `zjnote.api.jobs.bind()` 调用，注册真实实现。"""
    for k, fn in impl.items():
        if callable(fn):
            _IMPL[str(k)] = fn


def checkpoint(msg: str = "", done: int | None = None, total: int | None = None,
               *, jid: str = "") -> None:
    fn = _IMPL.get("checkpoint")
    if fn is not None:
        fn(msg, done, total, jid=jid)


def progress(done: int, total: int, msg: str = "", *, jid: str = "",
             unit: str = "") -> None:
    fn = _IMPL.get("progress")
    if fn is not None:
        fn(done, total, msg, jid=jid, unit=unit)


def resume_context(*, jid: str = "") -> dict:
    fn = _IMPL.get("resume_context")
    return dict(fn(jid=jid) or {}) if fn is not None else {}


def save_checkpoint(data: dict, *, jid: str = "") -> None:
    fn = _IMPL.get("save_checkpoint")
    if fn is not None:
        fn(data, jid=jid)
