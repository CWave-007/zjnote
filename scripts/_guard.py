#!/usr/bin/env python3
"""scripts/_guard.py —— 脚本隔离守卫（P1-9b / 第四十八轮 D-11）。

## 为什么要有它

`scripts/` 下有 186 个历史脚本。实测（`.work/r48/analysis/p1-scan-c-resource-license.md`
D-11，本文件复核后见 `.work/r48/analysis/p1-scripts-isolation.md`）：

* 110 个文件调用**无参** `load_settings()` → 默认解析到**用户真实库**；
* 18 处直连 `<库根>/data/index.sqlite`，只有 11 处带 `mode=ro`；
* 40+ 个脚本带 `--apply/--fix/--write` 真写开关，另有若干**默认就写**（连开关都没有）。

用户红线是"**脚本默认不得写真实库**、不许破坏用户数据"。这件事不能靠自觉，
所以这里把三条口径做成**机制**（脚本里少一行都会在 `scripts/r48_scripts_audit.py` 里露馅）：

| 口径 | 机制 |
|---|---|
| 读真库**允许** | `settings_for_script(..., write=False)` 直接返回 `load_settings()` 结果 |
| 写真库**默认拒绝** | `write=True` 且库根 == 真实库根且未授权 → `RealWriteDenied` |
| 显式授权才放行 | `--allow-real` 或环境变量 `ZJNOTE_ALLOW_REAL_WRITES=1` |
| 只读连接**强制 ro** | `sqlite_ro()` 用 `file:...?mode=ro` URI，库不存在直接抛错（不再静默新建空库） |
| 隔离副本**自动放行** | `ZJNOTE_HOME=/tmp/xxx` 指向副本 → 副本不是真库，写副本不需要授权 |

## "真库"怎么判定（关键）

本仓库的**真实库根**是仓库根（`scripts/` 的父目录；这里 `zjnote/`、`papers/`、`data/`
同处一层）。`ZJNOTE_HOME` 是**目标库根**覆盖：

* 不设 `ZJNOTE_HOME` → 目标 == 真实库根 → **写要授权**；
* 设 `ZJNOTE_HOME=/tmp/copy`（全仓隔离/演练的既有约定）→ 目标 != 真实库根 → **写免授权**。

所以"隔离副本里跑 --apply"照旧可用，只有"真的往用户库写"才需要 `--allow-real`。

## 典型接入（三步）

```python
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from _guard import add_allow_real, add_apply, gate_write, settings_for_script  # noqa: E402

ap = argparse.ArgumentParser()
add_apply(ap)          # --apply：真写（默认 dry-run）
add_allow_real(ap)     # --allow-real：确认真写用户真实库
args = ap.parse_args()

s = settings_for_script("figs_rebuild", write=args.apply, allow_real=args.allow_real)
```

只读脚本就 `settings_for_script("caption_audit")`（等价于 `load_settings()`，
但审计门禁能看出"这里声明了只读意图"）；只读打开的 DB 一律 `sqlite_ro(path)`。

## ⛔ 事故纪律（2026-12-07，必须遵守）

**禁止在真库环境下运行旧版（HEAD）脚本做"行为对比"。** 当天本任务为证明"迁移前后行为不变"，
把 `git show HEAD:scripts/<name> > scripts/_tmp_old_<name>.py` 后跑 `--help` 对比 —— 但旧版
`rehome_finish.py` / `fix_published_falsepos.py` **没有 dry-run 概念，`--help` 被忽略后直接执行**，
改写了真实库 52 个 `papers/**/meta.json`（48 个 domain 陈旧值校正 + 4 个 published 状态，后者已恢复）。
正确做法：**所有脚本验证一律在 `ZJNOTE_HOME=/tmp/<copy>` 副本库上跑**（`scripts/r48_scripts_audit.py
--dryrun-probe` 就是这条纪律的可执行版）；要对比旧版行为，只读 `git show` 看源码，不执行。

## 白名单：什么写入**不**受门禁约束

派生诊断/日志/缓存目录（`data/qa`、`data/diag`、`data/logs`、`data/cache`、
`data/figures`、`data/translations` 之外的临时产物）属于"库的诊断外设"，
`gate_write` 不拦它们 —— 但**内容写入**（`papers/`、`notes/`、`bib/`、`domains/`、
`data/index.sqlite`、`meta.json`、`note.md`、`ref.bib`、侧车）必须过门禁。
判断口径：`is_content_path(p)`（见下）；脚本写报告请用 `report_path()`。
"""
from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from pathlib import Path

# 仓库根 = 真实库根（本仓库里两者同层；见模块 docstring）
REPO_ROOT = Path(__file__).resolve().parent.parent

#: 环境变量授权开关（CI/演练时整体授权用；单脚本仍建议 `--allow-real`）
ALLOW_ENV = "ZJNOTE_ALLOW_REAL_WRITES"

#: 派生诊断目录（写入不受门禁约束，见 docstring 末节）
DIAGNOSTIC_DIRS = ("data/qa", "data/diag", "data/logs", "data/cache", "data/tmp")

#: 内容路径前缀（写入必须过门禁）
CONTENT_DIRS = ("papers", "notes", "bib", "domains", "data/translations", "data/figures")


class RealWriteDenied(RuntimeError):
    """拒绝写真实库（未授权）。"""


def real_root() -> Path:
    """真库根：`ZJNOTE_HOME` 优先（显式声明"这就是当前库"），否则仓库根。

    注意：这是**目标库根**语义；`REPO_ROOT` 才是"用户真实库"的物理位置。
    两者相等 ⇔ 正在对用户真实库操作（见 :func:`is_real_library`）。
    """
    env = os.environ.get("ZJNOTE_HOME")
    if env:
        try:
            return Path(env).expanduser().resolve()
        except OSError:                                    # pragma: no cover - 极端路径
            return REPO_ROOT
    return REPO_ROOT


def is_real_library(root: Path | str | None = None) -> bool:
    """目标库根是否就是用户真实库（`REPO_ROOT`）。"""
    r = Path(root).expanduser().resolve() if root is not None else real_root()
    return r == REPO_ROOT


def env_allows_real() -> bool:
    """环境变量是否已授权写真库。"""
    return os.environ.get(ALLOW_ENV, "").strip() in ("1", "true", "yes", "on")


def authorized(allow_real: bool = False) -> bool:
    return bool(allow_real) or env_allows_real()


def _hint(script: str) -> str:
    return (
        f"脚本 {script!r} 试图写用户真实库 {REPO_ROOT}，但未获得显式授权。\n"
        f"  · 只想看影响面：去掉 --apply 走默认 dry-run；\n"
        f"  · 确实要写真库：加 --allow-real（或在隔离副本里跑：ZJNOTE_HOME=/tmp/<copy>）；\n"
        f"  · 批量演练/CI：export {ALLOW_ENV}=1。"
    )


def gate_write(
    script: str,
    *,
    write: bool = True,
    allow_real: bool = False,
    targets: object = None,
) -> bool:
    """写门禁：`write=False` 直接放行（dry-run）；真库写入需授权。

    `targets`：可选的"影响面"描述（路径列表/计数/说明），会先打印出来再放行 ——
    这就是"写操作前打印影响面"。返回是否放行（被拒时抛 :class:`RealWriteDenied`）。
    """
    if not write:
        return False
    if authorized(allow_real):
        _echo(f"[guard] {script}: 写模式（授权：{'--allow-real' if allow_real else ALLOW_ENV}）")
        _echo_targets(targets)
        return True
    if is_real_library():
        raise RealWriteDenied(_hint(script))
    # 隔离副本：写免授权，但仍打印目标，便于留证
    _echo(f"[guard] {script}: 写模式（隔离副本 {real_root()}，非真实库）")
    _echo_targets(targets)
    return True


def _echo(msg: str) -> None:
    print(msg, file=sys.stderr)


def _echo_targets(targets: object) -> None:
    """打印影响面：list = 逐行路径；dict = 键值；str = 原样；None = 跳过。"""
    if targets is None:
        return
    _echo("[guard] 影响面：")
    if isinstance(targets, dict):
        for k, v in targets.items():
            _echo(f"  · {k}: {v}")
    elif isinstance(targets, (list, tuple, set)):
        items = list(targets)
        for t in items[:20]:
            _echo(f"  · {t}")
        if len(items) > 20:
            _echo(f"  · …… 共 {len(items)} 项")
    else:
        _echo(f"  · {targets}")


def settings_for_script(
    script: str,
    *,
    write: bool = False,
    allow_real: bool = False,
    targets: object = None,
):
    """脚本的 `load_settings()` 替代：读免授权，写真库要授权。

    返回 `zjnote.config.Settings`（与 `load_settings()` 等价，root 解析同源）。
    """
    gate_write(script, write=write, allow_real=allow_real, targets=targets)
    from zjnote.config import load_settings

    return load_settings()


# ---------------------------------------------------------------------------
# sqlite
# ---------------------------------------------------------------------------

def sqlite_ro(path: Path | str, *, timeout: float = 30.0) -> sqlite3.Connection:
    """只读连接（强制 `mode=ro`）。库不存在 → `FileNotFoundError`（绝不静默建空库）。"""
    p = Path(path)
    if not p.is_file():
        raise FileNotFoundError(f"只读打开失败：数据库不存在 {p}")
    conn = sqlite3.connect(f"file:{p}?mode=ro", uri=True, timeout=timeout)
    conn.row_factory = sqlite3.Row
    return conn


def sqlite_rw(
    path: Path | str,
    *,
    script: str,
    write: bool = True,
    allow_real: bool = False,
    timeout: float = 30.0,
) -> sqlite3.Connection:
    """可写连接：先过 :func:`gate_write`，再连通库（`write=False` 时退化为只读）。"""
    p = Path(path)
    gate_write(script, write=write, allow_real=allow_real, targets={"可写数据库": p})
    if not write:
        return sqlite_ro(p, timeout=timeout)
    conn = sqlite3.connect(str(p), timeout=timeout)
    conn.row_factory = sqlite3.Row
    return conn


# ---------------------------------------------------------------------------
# 路径分类
# ---------------------------------------------------------------------------

def is_content_path(path: Path | str) -> bool:
    """是否属于"用户内容"（写入需授权）。相对路径按当前库根解析。"""
    try:
        p = Path(path).expanduser()
        if not p.is_absolute():
            p = real_root() / p
        rel = p.resolve().relative_to(REPO_ROOT).as_posix()
    except (ValueError, OSError):
        return False
    if rel == "data/index.sqlite" or rel.startswith(("papers/", "notes/", "bib/", "domains/")):
        return True
    if rel.startswith(("data/translations/", "data/figures/")):
        return True
    return False


def report_path(settings, *parts: str) -> Path:
    """诊断报告路径（`<库>/data/qa/...`）：写入**不受**写门禁约束。"""
    p = Path(settings.data_dir).joinpath(*parts)
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def qa_dir(*parts: str) -> Path:
    """`<当前库根>/data/qa/...`（**跟随 `ZJNOTE_HOME`**）。

    历史脚本把诊断路径写成模块级 `OUT = ROOT / "data" / "qa" / ...`（`ROOT` = 仓库根），
    于是"在副本里跑"仍会写真实库 —— 2026-12-07 事故的一部分。新/迁移脚本请用本函数。
    """
    return real_root().joinpath("data", "qa", *parts)


def notes_dir(*parts: str) -> Path:
    """`<当前库根>/notes/...`（跟随 `ZJNOTE_HOME`）。"""
    return real_root().joinpath("notes", *parts)


# ---------------------------------------------------------------------------
# argparse helpers
# ---------------------------------------------------------------------------

def add_apply(p: argparse.ArgumentParser, *, flag: str = "--apply") -> None:
    """加真写开关（**默认 dry-run**）。"""
    p.add_argument(flag, action="store_true",
                   help="真写（默认 dry-run：只打印影响面，不落盘）")


def add_allow_real(p: argparse.ArgumentParser) -> None:
    """加 `--allow-real`（默认拒绝写用户真实库）。"""
    p.add_argument("--allow-real", action="store_true",
                   help=f"允许写用户真实库 {REPO_ROOT}（默认拒绝；隔离副本请用 ZJNOTE_HOME）")


def add_dry_run(p: argparse.ArgumentParser) -> None:
    """给"历史上默认就写"的脚本加 `--dry-run`（保留旧调用方式时的安全网）。"""
    p.add_argument("--dry-run", action="store_true",
                   help="只打印影响面，不落盘（等价于默认行为）")


def resolve_write(args, *, attr: str = "apply") -> bool:
    """从 args 里取"是否真写"：`--dry-run` 的优先级高于 apply 开关。"""
    if getattr(args, "dry_run", False):
        return False
    return bool(getattr(args, attr, False))


def banner(script: str, *, writes: dict | list | str | None = None,
           dry_run: bool = True) -> None:
    """打印脚本意图与影响面（每个脚本开工时调一次）。"""
    mode = "dry-run（不落盘）" if dry_run else "WRITE"
    _echo(f"[{script}] mode={mode} root={real_root()}")
    _echo_targets(writes)
