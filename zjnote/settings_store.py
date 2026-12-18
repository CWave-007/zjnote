"""配置读写与热加载（设置页的后端）。

三个文件各司其职：
  - `zjnote.json`（库根，已在 .gitignore）—— 非密钥配置：providers 的 label/base_url/models/enabled、
    routes、budget、translate/retrieval 默认值；
  - `secrets.json`（库根，已在 .gitignore）—— 密钥，按 provider 名索引，**永不进日志**；
  - `.env`（可选）—— 环境变量兜底（D42）。

热加载：`LiveSettings` 每次取属性前比对 `zjnote.json` 的 mtime，变了就重建配置对象，
因此设置页保存后**不需要重启服务**。
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
from pathlib import Path

from zjnote.config import Settings, load_settings

CONFIG_NAME = "zjnote.json"
SECRETS_NAME = "secrets.json"

_lock = threading.RLock()
_cached: Settings | None = None
_mtime: float = 0.0


def _root() -> Path:
    """配置/密钥所在目录 = **库根**（与 `config._library_root()` 同一处判定）。

    ⚠ 第四十三轮 D37（**我改崩用户环境的原因**）：旧实现写死 `Path(__file__).parent.parent`
    —— 源码仓库根。而所有"库副本"（`ZJNOTE_HOME=/tmp/copy`）跑的是同一份源码，于是
    **副本上的任何设置写入都落到真库的 `zjnote.json`**：设置页保存一次，真库的 provider
    `enabled` / `base_url` 就被改掉（实测 `deepseek-official` 被置 false、
    `nanhuinfer` 的 base_url 被写成 `127.0.0.1:8788` —— 正指向本服务自己，必然连不上）。

    现在直接复用 `config._library_root()`：一处判定，永不发散；副本写副本、真库写真库。
    """
    from zjnote.config import _library_root
    return _library_root()


def config_path() -> Path:
    return _root() / CONFIG_NAME


def secrets_path() -> Path:
    return _root() / SECRETS_NAME


def _mtime_of(p: Path) -> float:
    try:
        return p.stat().st_mtime
    except FileNotFoundError:
        return 0.0


def current() -> Settings:
    global _cached, _mtime
    with _lock:
        mt = max(_mtime_of(config_path()), _mtime_of(secrets_path()))
        if _cached is None or mt != _mtime:
            _cached = load_settings()
            _mtime = mt
        return _cached


def invalidate() -> None:
    global _cached, _mtime
    with _lock:
        _cached = None
        _mtime = 0.0


class LiveSettings:
    """属性访问时代理到最新配置（app 里把它当 settings 用）。"""

    def __getattr__(self, item):
        return getattr(current(), item)

    def __repr__(self) -> str:      # pragma: no cover
        return f"<LiveSettings {current().library_root}>"


def live() -> LiveSettings:
    return LiveSettings()


# ------------------------------------------------------------------ 读写
def read_config(*, with_defaults: bool = True) -> dict:
    """读 `zjnote.json`；默认**与内置默认配置深合并**（v1.34.0 / 第 33 轮）。

    为什么必须合并：文件经常只含"用户改过的那几段"。若原样返回，
    设置写入路径的"未知模型"校验就看不到 provider 目录（`providers` 缺失/为空），
    于是**任何模型名都被接受** —— 实测 `W41` 与 `test_settings_rejects_model_outside_profile`
    同时红，且会把非法值写回文件（污染后续所有运行）。
    """
    p = config_path()
    cfg: dict = {}
    if p.is_file():
        try:
            cfg = json.loads(p.read_text(encoding="utf-8"))
        except Exception as e:
            raise ValueError(f"zjnote.json 解析失败：{e}") from e
    if not with_defaults:
        return cfg
    try:
        from zjnote.config import (DEFAULT_BUDGET, DEFAULT_PROVIDERS, DEFAULT_ROUTES,
                                   _merge, apply_demo_filter, apply_provider_tombstones)
        base = {"providers": DEFAULT_PROVIDERS, "routes": DEFAULT_ROUTES,
                "budget": DEFAULT_BUDGET}
        merged = _merge(base, cfg)
        # v1.52.0：tombstone 先于 demo 过滤；两者都只读合并结果，不改磁盘原文。
        merged = apply_provider_tombstones(merged, user_cfg=cfg)
        return apply_demo_filter(merged, user_cfg=cfg)
    except Exception as e:                                    # noqa: BLE001
        # r48 P1-2a（A7）：默认配置合并失败不许无痕降级——旧实现静默退回未合并 cfg，
        # 会让下游"未知模型校验"失效。打 stderr 留痕，返回仍退 cfg（不改接口）。
        print(f"[settings] 默认配置合并失败：{type(e).__name__}: {e}", file=sys.stderr, flush=True)
        return cfg


def write_config(cfg: dict) -> None:
    p = config_path()
    # v1.21.0（R20-①）：临时文件名必须**唯一**。固定 `.json.tmp` 在两个进程同时保存时
    # 会互相踩：一个 rename 走了，另一个 rename 报 FileNotFoundError（实测门禁 W36 红）。
    tmp = p.with_suffix(f".json.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(p)
    invalidate()


def read_secrets() -> dict:
    p = secrets_path()
    if not p.is_file():
        return {}                                             # 不存在 → {}（正常分支）
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception as e:                                    # noqa: BLE001
        # r48 P1-2a（A6）：secrets.json **存在却读不出** ⇒ 损坏/不可读，与"不存在"区分开：
        # 记 warning（返回仍 {}，不改接口），用户不再把"文件坏了"误读成"未配置密钥"。
        print(f"[settings] secrets.json 损坏或不可读：{type(e).__name__}: {e}",
              file=sys.stderr, flush=True)
        return {}


def write_secrets(d: dict) -> None:
    p = secrets_path()
    # v1.21.0（R20-①）：临时文件名必须**唯一**。固定 `.json.tmp` 在两个进程同时保存时
    # 会互相踩：一个 rename 走了，另一个 rename 报 FileNotFoundError（实测门禁 W36 红）。
    tmp = p.with_suffix(f".json.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(p)
    try:
        os.chmod(p, 0o600)          # WSL/NTFS 上可能不生效，尽力而为
    except Exception:
        pass
    invalidate()


def mask(key: str | None) -> str:
    if not key:
        return "（未设置）"
    k = str(key)
    if len(k) <= 10:
        return k[:2] + "…"
    return f"{k[:5]}…{k[-4:]}"


def provider_view(profile: str, cfg: dict, secrets: dict, state: dict) -> dict:
    """给前端的 provider 视图（密钥只给掩码）。"""
    p = (cfg.get("providers") or {}).get(profile) or {}
    from zjnote.config import resolve_secret
    ref = p.get("api_key_ref") or ""
    key = secrets.get(profile) or resolve_secret(ref) or ""
    # models 可能是数组 / 逗号分隔字符串 / 空：统一归一化为数组（历史配置里是字符串，
    # 曾导致设置页 TypeError，API Key 输入框因此从未渲染）
    _m = p.get("models")
    if isinstance(_m, str):
        models = [x.strip() for x in _m.replace("，", ",").split(",") if x.strip()]
    elif isinstance(_m, dict):
        # DEFAULT_PROVIDERS 里的 models 是 {模型名: {label, context, vision…}} 字典
        models = [str(k).strip() for k in _m.keys() if str(k).strip()]
    elif isinstance(_m, (list, tuple)):
        models = [str(x).strip() for x in _m if str(x).strip()]
    else:
        models = []
    # 连通性徽章的"陈旧结论"必须作废：库里存的上次探测结果可能是**填密钥之前**的
    # `no_key`，于是"官方已配密钥却显示未配置密钥"（第五轮用户实测投诉，V8 要防的就是这个）。
    health = (state or {}).get("health", "未检测")
    if health == "no_key" and key:
        health = "未检测"
    elif health not in ("no_key", "未检测") and not key:
        health = "未检测"
    try:
        from zjnote.config import DEFAULT_PROVIDERS as _DP
    except Exception:
        _DP = {}
    return {
        "profile": profile,
        "label": p.get("label", profile),
        "base_url": p.get("base_url", ""),
        "models": models,
        "enabled": bool(p.get("enabled", True)),
        "api_key_masked": mask(key),
        "has_key": bool(key),
        "key_source": "secrets.json" if secrets.get(profile) else ("env" if key else "none"),
        "api_style": p.get("api_style", "openai"),
        "health": health,
        "last_check": (state or {}).get("last_check", ""),
        # v1.52.0：区分内置默认与用户来源；仅提示用途，删除语义由后端统一（含 tombstone）。
        "builtin": profile in _DP,
        "user_defined": profile not in _DP,
    }
