"""定位前端静态资产目录（R48-P1-0，发布阻断修复）。

背景：`zjnote/api/app.py` 原来写死 `WEB_DIR = Path(__file__).parent.parent.parent / "web"`，
只有"从仓库根运行源码"才成立；`pip install` 之后 site-packages 的上一级没有 `web/`，
整个 GUI 404（仓库根的 `web/` 也不在任何 Python 包里）。

本模块按**安装形态**解析前端目录，命中判据是「目录存在 **且** 含 `index.html`」——
只有一部分资产的前端目录不算命中（否则 `/` 会 500 而不是走"前端未安装"降级）。

解析顺序（先命中先用）：
  1. env `ZJNOTE_WEB_DIR`：显式覆盖（自定义前端构建产物/开发时的另一份前端）
  2. 仓库根 `web/`：源码开发态（本文件在 `zjnote/` 下，故仓库根 = 包的上一级）
  3. `sys.prefix/share/zjnote/web`：普通安装 / venv 安装时
     `[tool.setuptools.data-files]` 的落点（`pip install .` → 前缀共享目录）
  4. `sysconfig.get_path("data")/share/zjnote/web`：`pip install --user` 时
     `sys.prefix` 指不到用户 site 的 data 前缀，这一条兜住
  5. `importlib.metadata` 的分布文件记录推出的位置：`pip install --target` /
     自定义 `--prefix` 等前三条都算不出来的安装形态

设计约束：**绝不抛异常**。前端缺失时 `web_dir()` 返回 None，API 照常起服务（GUI 404），
由调用方打印 `web_dir_reason()` 的降级告警——"GUI 不可用"是降级，不是崩溃。
"""
from __future__ import annotations

import importlib.metadata as _md
import os
import sys
import sysconfig
from pathlib import Path

ENV_WEB_DIR = "ZJNOTE_WEB_DIR"
_MARKER = "index.html"                       # 判定"这是完整前端目录"的唯一标志
_SHARE_REL = ("share", "zjnote", "web")      # data-files 的安装相对路径
_META_NEEDLE = "share/zjnote/web/"           # wheel RECORD 里的 data-files 路径片段


def _is_web_dir(path: Path | None) -> bool:
    """目录存在且含 index.html 才算命中（只有 css/ 或半个前端不算）。"""
    if path is None:
        return False
    try:
        return path.is_dir() and (path / _MARKER).is_file()
    except OSError:                          # 权限/坏挂载点：当作没命中，绝不抛
        return False


def _repo_root() -> Path:
    """源码仓库根：`zjnote/webdir.py` 的上一级（pip 安装后等于 site-packages，没有 web/）。"""
    return Path(__file__).resolve().parent.parent


def _metadata_web_dir() -> Path | None:
    """从已安装分布反推 data-files 的落点（覆盖 `--target` / 自定义 `--prefix` 安装）。

    两条路径一起用：
      ① **分布根及其祖先 + `share/zjnote/web`**：`dist.locate_file("")` 是分布根
         （普通安装 = `site-packages`，`pip --target` = target 根），往上找几级总能碰到
         data 前缀（`<prefix>/share`、`~/.local/share`、`<target>/share` 都覆盖）；
      ② wheel RECORD 里 `share/zjnote/web/` 条目反推（RECORD 完整时可精确定位）。
    注意：**Python 3.14 的 `importlib.metadata.files` 会过滤掉带 `..` 的 RECORD 条目**
    （实测 301 行 RECORD → 278 条 `files`，22 个 web data-file 全被滤掉），
    所以不能只靠 `files`，① 才是 `--target` 形态的真正兜底。
    """
    try:
        dist = _md.distribution("zjnote")
    except Exception:                        # 未安装/元数据损坏：这条来源直接放弃
        return None

    def _hit(base: Path) -> Path | None:
        cand = base / "share" / "zjnote" / "web"
        return cand if _is_web_dir(cand) else None

    try:
        root = Path(dist.locate_file(""))
    except Exception:
        root = None
    if root is not None:
        for base in (root, *list(root.parents)[:4]):
            found = _hit(base)
            if found is not None:
                return found

    try:
        files = list(dist.files or [])
    except Exception:
        return None
    for entry in files:
        rel = str(entry).replace("\\", "/")
        if _META_NEEDLE not in rel:
            continue
        tail = rel.split(_META_NEEDLE, 1)[1].strip("/")
        try:
            path = Path(dist.locate_file(entry))
        except Exception:
            continue
        for _ in range(len(Path(tail).parts)):   # 从文件回退到 share/zjnote/web 目录
            path = path.parent
        if _is_web_dir(path):
            return path
    return None


def web_dir_candidates() -> list[tuple[str, Path | None]]:
    """按解析顺序返回 `(来源说明, 候选路径)`；候选可能不存在，None 表示该来源没给出路径。"""
    out: list[tuple[str, Path | None]] = []
    for label, path in _cheap_candidates():
        out.append((label, path))
    out.append(("importlib.metadata 分布文件", _metadata_web_dir()))
    return out


def _cheap_candidates() -> list[tuple[str, Path | None]]:
    """候选 1–4：纯路径推导，单次 `is_dir/is_file` 级别代价（顺序见模块 docstring）。"""
    out: list[tuple[str, Path | None]] = []
    env = (os.environ.get(ENV_WEB_DIR) or "").strip()
    out.append((f"env {ENV_WEB_DIR}", Path(env).expanduser() if env else None))
    out.append((f"仓库根 web/ ({_repo_root()})", _repo_root() / "web"))
    prefix_web = Path(sys.prefix, *_SHARE_REL)
    out.append((f"sys.prefix ({prefix_web})", prefix_web))
    try:
        data_root = sysconfig.get_path("data") or ""
    except Exception:
        data_root = ""
    data_web = Path(data_root, *_SHARE_REL) if data_root else None
    out.append((f"sysconfig data ({data_web})", data_web))
    return out


def web_dir() -> Path | None:
    """返回存在的完整前端目录；找不到返回 None（调用方据此降级，不抛异常）。

    性能（v1.47.0 B1-06）：候选 5 的 `_metadata_web_dir()` 要走 `importlib.metadata`，
    在本机 9p 盘上实测 **292 ms**（734 次 `posix.stat`）——**源码运行/普通安装根本用不到它**。
    旧实现把 5 条候选一次性算完再逐条判定，于是「仓库根 web/ 明明命中」也要先付这 292 ms，
    且这段在 `import zjnote.api.app` 的模块体里（`WEB_DIR = web_dir()`）。改成**懒判定**：
    候选 1–4 命中就直接返回，只有都没命中才算 metadata 兜底。返回路径与旧实现逐字一致
    （顺序不变，只是不再提前求值后面那条）。
    """
    for _label, path in _cheap_candidates():
        if _is_web_dir(path):
            return path
    meta = _metadata_web_dir()
    return meta if _is_web_dir(meta) else None


def web_dir_reason() -> str:
    """启动日志/错误页用的诊断文本：逐条列出尝试过的位置与未命中原因 + 修复建议。"""
    lines: list[str] = []
    for label, path in web_dir_candidates():
        if path is None:
            lines.append(f"  - {label}: 未提供")
        elif _is_web_dir(path):
            lines.append(f"  - {label}: 命中 {path}")
        elif not path.is_dir():
            lines.append(f"  - {label}: 不存在 {path}")
        else:
            lines.append(f"  - {label}: 目录存在但缺 {_MARKER} {path}")
    return (
        "前端目录未找到：API 可用，但 GUI（/）会 404。已尝试：\n"
        + "\n".join(lines)
        + "\n修复：① 源码运行 → 确认仓库根 web/index.html 存在；"
        "② pip 安装 → `pip install --force-reinstall --no-cache-dir zjnote`"
        "（web 资产应落在 `<prefix>/share/zjnote/web`，由 pyproject 的 "
        "[tool.setuptools.data-files] 安装）；"
        f"③ 自定义 → `export {ENV_WEB_DIR}=/abs/path/to/web`。"
    )
