"""真库指纹（G-ISOLATE 的唯一实现）：stat 级快速指纹 + 前后比对 + 配置文件字节哨兵。

来源与用途
----------
本模块是 `scripts/r48_isolate_probe.py`（P0-6 产出）与 `tests/conftest.py::_guard_real_library`
核心算法的**唯一实现**；`tests/_isolation.py` 只是本模块的 re-export 门面（保持旧 import 路径
可用、`scripts/r48_isolate_probe.py` 输出逐字不变）。R48-P1-11c 把实现搬进产品包，是为了让
`zjnote qa accept` 的 pytest 门可以直接内嵌 G-ISOLATE（真库前后指纹比对），而**不必依赖 tests/
目录的存在**（CI/发布环境里 tests/ 可能不在 PYTHONPATH 上）。

纯标准库、零产品依赖
--------------------
**只 import 标准库**（fnmatch/hashlib/json/os/sqlite3/time/pathlib），不 import zjnote 的任何
重模块（fastapi/pdfplumber/uvicorn…）。因此它可以在最小环境里独立 import：
`python3 -c "from zjnote.core.libfp import snapshot"` 不会触发任何第三方包。

快速指纹口径（≤60 s，适配 9p/drvfs 挂载）
----------------------------------------
  (a) papers/  —— 每 domain 前 3 篇的 paper.pdf/note.md 只取 (size, mtime_ns)，
                  外加全部 meta.json 的 (size, mtime_ns) + 前 50 篇 meta.json 的 sha256；
  (b) data/    —— 每个关键目录只给 (文件数, 总字节, max(mtime_ns))；translations/figures
                  再各取最近修改的 20 个文件路径+大小；
  (c) sqlite   —— jobs/chunks/documents/page_layout/notes/survey_runs 的 (count, max(rowid))，
                  llm_calls 只取 max(rowid)。
  (d) configs  —— `zjnote.json` / `secrets.json` 的**字节级**哨兵（size + sha256）。
                  为什么单独一条：R48-W36 事故里门禁被 kill 后 `routes.ask` 被留成
                  probe-profile，直到 22 分钟才发现——配置文件不在 (a)(b)(c) 任何一段里，
                  旧指纹门对它完全失守。字节相同 = 没被写（同内容重写不误报）。

白名单（相对库根，fnmatch 风格）默认：`.pytest_cache/**`、`**/__pycache__/**`、
`data/index.sqlite-wal`、`data/index.sqlite-shm`、`data/logs/**`、`data/.port`、
`data/.server.pid`。**绝不写真库**：本模块只有 read/stat/lstat（sqlite 用 query_only）。
"""
from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import sqlite3
import time
from pathlib import Path

DEFAULT_WHITELIST = [
    ".pytest_cache/**",
    "**/__pycache__/**",
    "data/index.sqlite-wal",
    "data/index.sqlite-shm",
    "data/logs/**",
    "data/.port",
    "data/.server.pid",
]

SAMPLES_PER_DOMAIN = 3
META_SHA_SAMPLE = 50          # meta.json 全量 sha256 太重 → 只抽前 50 篇做内容哨兵
RECENT_FILES = 20             # figures/translations 各保留最近修改的 N 个文件

# P6-3（第四十八轮复审）：`data/render` 也是**用户库里的派生数据**（页/图区渲染 PNG 缓存，
# `reading/render.py::crop_png` 会按 `(doc,page,rect,dpi)` 落盘），只读路径一旦漏掉线程本地
# 标志就会在这里写文件。G-ISOLATE 要能看见它 —— 否则"只读请求不落盘"无法被真库指纹证明。
DATA_DIRS = ["data/translations", "data/figures", "data/diag", "data/cache", "data/render"]

# sqlite 关键表：count + max(rowid)（llm_calls 的 COUNT 太慢，只留 max(rowid)）
SQLITE_TABLES = ["jobs", "chunks", "documents", "page_layout", "notes", "survey_runs"]
SQLITE_ROWID_ONLY = ["llm_calls"]

# 快照里会被跳过比对的顶层键（时间戳等天然可变）
IGNORE_TOP_KEYS = {"created_at"}

# (d) 配置文件字节哨兵：不在 a/b/c 覆盖面内，但被改写 = 用户配置被门禁污染（W36 事故）
CONFIG_FILES = ("zjnote.json", "secrets.json")

# 采集期"读不到"的路径（权限/坏挂载点/表缺失）。指纹必须继续扫完（不能因为一个坏文件整个门变成
# "无法证明干净"），但**不许静默丢弃**：条目记录在这里（`skipped_paths()` 可取），
# `ZJNOTE_LIBFP_VERBOSE=1` 时同时打到 stderr。G-NOSILENT 的审计把 `_record_skip(...)` 计为上报。
SKIPPED: list[tuple[str, str]] = []


def _record_skip(what: str, exc: BaseException) -> None:
    """记录一个被跳过的采集项（不是静默 return/continue）：默认不打印，保持快照/探针输出稳定。"""
    SKIPPED.append((what, f"{type(exc).__name__}: {exc}"))
    if os.environ.get("ZJNOTE_LIBFP_VERBOSE"):
        print(f"[libfp] 跳过 {what}: {exc}", file=sys.stderr)


def skipped_paths() -> list[tuple[str, str]]:
    """本次进程里采集时被跳过的 `(路径, 错误)` 列表（诊断用；只读，不清空）。"""
    return list(SKIPPED)


def _sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _is_whitelisted(rel: str, whitelist: list[str]) -> bool:
    rel = rel.replace(os.sep, "/")
    for pat in whitelist:
        pat = pat.replace(os.sep, "/")
        if fnmatch.fnmatch(rel, pat) or fnmatch.fnmatch(rel, pat + "/*"):
            return True
    return False


def _fingerprint_papers(root: Path, whitelist: list[str]) -> dict:
    papers = root / "papers"
    sampled: dict[str, list] = {}     # rel -> [size, mtime_ns]
    meta_stat: dict[str, list] = {}   # rel -> [size, mtime_ns]
    meta_sha: dict[str, str] = {}     # rel -> sha256（抽样）

    if papers.is_dir():
        domains = sorted(d for d in papers.iterdir() if d.is_dir())
        meta_paths = sorted(papers.rglob("meta.json"))
        for mp in meta_paths:
            rel = str(mp.relative_to(root))
            if _is_whitelisted(rel, whitelist):
                continue
            try:
                st = mp.stat()
                meta_stat[rel] = [st.st_size, st.st_mtime_ns]
            except OSError as e:
                _record_skip(rel, e)
                continue
        for mp in meta_paths[:META_SHA_SAMPLE]:
            rel = str(mp.relative_to(root))
            try:
                meta_sha[rel] = _sha256(mp)
            except OSError as e:
                _record_skip(rel, e)
                continue

        for d in domains:
            pdirs = sorted(x for x in d.iterdir() if x.is_dir())
            for pdir in pdirs[:SAMPLES_PER_DOMAIN]:
                for name in ("paper.pdf", "note.md"):
                    f = pdir / name
                    if not f.is_file():
                        continue
                    rel = str(f.relative_to(root))
                    if _is_whitelisted(rel, whitelist):
                        continue
                    try:
                        st = f.stat()
                        sampled[rel] = [st.st_size, st.st_mtime_ns]
                    except OSError as e:
                        _record_skip(rel, e)
                        continue

    return {
        "sampled_count": len(sampled),
        "sampled": sampled,
        "meta_count": len(meta_stat),
        "meta_stat": meta_stat,
        "meta_sha_count": len(meta_sha),
        "meta_sha": meta_sha,
    }


def _dir_aggregate(d: Path, root: Path, whitelist: list[str]) -> dict:
    agg = {"file_count": 0, "total_bytes": 0, "max_mtime_ns": 0}
    recent: list[list] = []           # [mtime_ns, rel, size]
    if d.is_dir():
        for dirpath, _dirs, files in os.walk(d):
            for fn in files:
                p = os.path.join(dirpath, fn)
                rel = os.path.relpath(p, root)
                if _is_whitelisted(rel, whitelist):
                    continue
                try:
                    st = os.lstat(p)
                except OSError as e:
                    _record_skip(rel, e)
                    continue
                agg["file_count"] += 1
                agg["total_bytes"] += st.st_size
                if st.st_mtime_ns > agg["max_mtime_ns"]:
                    agg["max_mtime_ns"] = st.st_mtime_ns
                recent.append([st.st_mtime_ns, rel, st.st_size])
    recent.sort(reverse=True)
    agg["recent"] = recent[:RECENT_FILES]
    return agg


def _fingerprint_data(root: Path, whitelist: list[str]) -> dict:
    out: dict[str, dict] = {}
    for rel_dir in DATA_DIRS:
        out[rel_dir] = _dir_aggregate(root / rel_dir, root, whitelist)
    return out


def _fingerprint_sqlite(db_path: Path) -> dict:
    if not db_path.is_file():
        return {"db_path": str(db_path), "error": "missing"}
    tables: dict[str, dict] = {}
    conn = sqlite3.connect(str(db_path), timeout=5, check_same_thread=False)
    try:
        conn.execute("PRAGMA query_only=ON")
        for t in SQLITE_TABLES:
            row: dict = {}
            try:
                row["count"] = conn.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0]
            except sqlite3.Error as e:
                _record_skip(f"sqlite:{t}", e)
                continue
            try:
                row["max_rowid"] = conn.execute(f'SELECT MAX(rowid) FROM "{t}"').fetchone()[0]
            except sqlite3.Error:
                row["max_rowid"] = None
            tables[t] = row
        for t in SQLITE_ROWID_ONLY:
            try:
                tables[t] = {
                    "max_rowid": conn.execute(f'SELECT MAX(rowid) FROM "{t}"').fetchone()[0],
                }
            except sqlite3.Error as e:
                _record_skip(f"sqlite:{t}", e)
                continue
    finally:
        conn.close()
    return {"db_path": str(db_path), "table_count": len(tables), "tables": tables}


def config_fingerprint(root: Path, names: tuple[str, ...] | list[str] = CONFIG_FILES) -> dict:
    """配置文件**字节级**哨兵：`{文件名: {"size": n, "sha256": ...} | None}`。

    只比较 size + sha256（不比较 mtime）：同内容重写不误报，"内容真的变了"必红。
    缺失/读失败记为 None；None ↔ dict 的转换会被 `diff_dicts` 报成"类型变化"。
    """
    out: dict[str, dict | None] = {}
    for name in names:
        p = root / name
        try:
            st = p.stat()
        except OSError:
            out[name] = None
            continue
        try:
            digest = _sha256(p)
        except OSError:
            out[name] = {"size": None, "sha256": None}
            continue
        out[name] = {"size": st.st_size, "sha256": digest}
    return out


def snapshot(root: Path, db_path: Path, whitelist: list[str],
             config_names: tuple[str, ...] | list[str] | None = None) -> dict:
    """拍一张只读指纹快照。

    `config_names` 缺省为 None = **不采集** configs 段（保持 `scripts/r48_isolate_probe.py`
    的输出与 P0-6 逐字一致）；传 `CONFIG_FILES` 则追加 (d) 段（`qa accept` 的 pytest 门用）。
    """
    snap = {
        "version": 2,
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "root": str(root),
        "db_path": str(db_path),
        "whitelist": whitelist,
        "papers": _fingerprint_papers(root, whitelist),
        "data": _fingerprint_data(root, whitelist),
        "sqlite": _fingerprint_sqlite(db_path),
    }
    if config_names is not None:
        snap["configs"] = config_fingerprint(root, config_names)
    return snap


# ---------------------------------------------------------------------------
# diff（通用递归比对，逐条报告差异）
# ---------------------------------------------------------------------------

def _diff_walk(path: str, b, a, out: list[str]) -> None:
    if type(b) is not type(a):
        out.append(f"{path}: 类型变化 {type(b).__name__} -> {type(a).__name__}")
        return
    if isinstance(b, dict):
        for k in sorted(set(b) | set(a)):
            p = f"{path}.{k}" if path else k
            if k in IGNORE_TOP_KEYS and not path:
                continue
            if k not in b:
                out.append(f"+ 新增 {p} = {a[k]!r}")
            elif k not in a:
                out.append(f"- 删除 {p}（原 {b[k]!r}）")
            else:
                _diff_walk(p, b[k], a[k], out)
    elif isinstance(b, list):
        if len(b) != len(a):
            out.append(f"{path}: 长度变化 {len(b)} -> {len(a)}")
        for i in range(min(len(b), len(a))):
            _diff_walk(f"{path}[{i}]", b[i], a[i], out)
    else:
        if b != a:
            out.append(f"~ {path}: {b!r} -> {a!r}")


def diff_dicts(b: dict, a: dict, sections=("papers", "data", "sqlite")) -> list[str]:
    """返回两张快照之间的变化条目（空 = 无变化）。"""
    changed: list[str] = []
    for section in sections:
        _diff_walk(section, b.get(section), a.get(section), changed)
    return changed


def diff(before_path: Path, after_path: Path) -> int:
    b = json.loads(before_path.read_text(encoding="utf-8"))
    a = json.loads(after_path.read_text(encoding="utf-8"))
    changed = diff_dicts(b, a)
    if not changed:
        print("✓ 无变化（指纹一致）")
        return 0
    print(f"✗ 检测到 {len(changed)} 处变化：")
    for c in changed:
        print("  " + c)
    return 1
