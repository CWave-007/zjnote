"""库的**对外身份**（User-Agent / 联系邮箱）—— 单一入口，可配置，默认值与历史一致。

为什么要有这个模块（第四十七轮 F-24）：UA 与 `mailto` 以前**散落在三个文件里硬编码**，
而且各写各的（`classics` 用 `zjnote@local`、`bibverify`/`crossref` 用 `noreply@example.com`，
版本号还停留在 1.27/1.37/1.44）。开源之后所有用户共用同一个假身份打进 OpenAlex 的礼貌池，
恰好撞上"无 key 共享出口额度 → 天天 429"那条已知问题（`classics.py` 里就记着）。

判据：
  · 默认值 = 历史值（`zjnote@local` / 既有的 UA 前缀），**不改变任何现有请求**；
  · 想换成自己的身份只需在设置里写 `recommend.contact_email` / `recommend.user_agent`；
  · 版本号自动跟随 `zjnote.__version__`，不再手工漂移。
"""
from __future__ import annotations

DEFAULT_EMAIL = "zjnote@local"


def _setting(key: str) -> str:
    """从当前设置里读身份字段（读不到就返回空串，绝不抛）。"""
    try:
        from labs_core.settings_store import current
        raw = getattr(current(), "raw", None) or {}
        return str(((raw.get("recommend") or {}).get(key)) or "").strip()
    except Exception:                                            # noqa: BLE001
        return ""


def contact_email(settings=None) -> str:
    """对外联系邮箱：设置优先 → 默认 `zjnote@local`（历史值）。"""
    if settings is not None:
        try:
            raw = getattr(settings, "raw", None) or {}
            v = str(((raw.get("recommend") or {}).get("contact_email")) or "").strip()
            if v:
                return v
        except Exception:                                        # noqa: BLE001
            pass
    return _setting("contact_email") or DEFAULT_EMAIL


def user_agent(settings=None, *, name: str = "zjnote") -> str:
    """User-Agent：`<name>/<版本> (local research library; mailto:<邮箱>)`。"""
    if settings is not None:
        try:
            raw = getattr(settings, "raw", None) or {}
            v = str(((raw.get("recommend") or {}).get("user_agent")) or "").strip()
            if v:
                return v
        except Exception:                                        # noqa: BLE001
            pass
    custom = _setting("user_agent")
    if custom:
        return custom
    try:
        from labs_core import __version__ as _ver
    except Exception:                                            # noqa: BLE001
        _ver = "0"
    return f"{name}/{_ver} (local research library; mailto:{contact_email(settings)})"
