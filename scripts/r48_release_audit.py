#!/usr/bin/env python3
"""第四十八轮 P0-5 · 发布面审计（只读、零第三方依赖）。

审计对象（对应规划 §4 N-03 ~ N-12、§6 P0-5）：
  版本一致性 / 证据新鲜度 / 生成物可追溯 / 发布面杂物 / 文档旧事实 /
  GitHub 就绪 / 缺失文件 / 数据防火墙 / 契约一致性。

用法::

    python3 scripts/r48_release_audit.py                 # 人类可读摘要（默认，同时落盘 JSON + MD）
    python3 scripts/r48_release_audit.py --json          # 机读 JSON 打到 stdout（产物照写）
    python3 scripts/r48_release_audit.py --no-write      # 只打印，不落盘
    python3 scripts/r48_release_audit.py --json-out out.json --report out.md
    python3 scripts/r48_release_audit.py --offline-zip /mnt/e/xxx-offline.zip

退出码：``0`` = 无 FAIL（允许 WARN）；``1`` = 存在 FAIL（发布阻断）；``2`` = 脚本自身异常。

分类：
  * ``must_fix``（发布阻断）——FAIL 计入退出码 1，WARN 为「发布前应收口但不阻断」；
  * ``accepted``（可接受）——历史开发记录 / 开发残留，登记备查，不阻断。

只读约束：不修改任何被审计文件；本脚本只写两处产物
（``.work/r48/evidence/p0-5-release-audit.json`` 与 ``opensource/audit/r48-release-audit.md``）。
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
import re
import subprocess
import sys
import zipfile
from datetime import datetime
from pathlib import Path

# --------------------------------------------------------------------------- #
# 常量
# --------------------------------------------------------------------------- #

ROOT = Path(os.environ.get("ZJNOTE_ROOT") or Path(__file__).resolve().parents[1])
JSON_OUT_DEFAULT = ".work/r48/evidence/p0-5-release-audit.json"
REPORT_DEFAULT = "opensource/audit/r48-release-audit.md"
OFFLINE_GLOB_DIR = Path("/mnt/e")
SCHEMA = "p0-5-release-audit/1"

STATUS_PASS, STATUS_WARN, STATUS_FAIL = "PASS", "WARN", "FAIL"
ICON = {STATUS_PASS: "✅", STATUS_WARN: "⚠️", STATUS_FAIL: "❌"}
MUST_FIX, ACCEPTED = "must_fix", "accepted"


# --------------------------------------------------------------------------- #
# 基础工具（只读）
# --------------------------------------------------------------------------- #

def run(cmd: list[str], cwd: Path | None = None, timeout: int = 120):
    """跑一个子进程；失败不抛异常，返回 (code, stdout, stderr)。"""
    try:
        p = subprocess.run(
            cmd, cwd=str(cwd or ROOT), capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout,
        )
        return p.returncode, p.stdout, p.stderr
    except Exception as exc:  # noqa: BLE001 - 审计脚本必须容错
        return 127, "", f"{type(exc).__name__}: {exc}"


def git(*args: str) -> str:
    code, out, _ = run(["git", *args])
    return out.strip() if code == 0 else ""


def read_text(rel: str | Path) -> str | None:
    path = ROOT / rel
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def read_json(rel: str | Path):
    try:
        return json.loads((ROOT / rel).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def first_match(rel: str | Path, pattern: str, flags: int = re.M):
    """返回 (match, line_no, text)；文件缺失或无命中返回 None。"""
    text = read_text(rel)
    if text is None:
        return None
    m = re.search(pattern, text, flags)
    if not m:
        return None
    line = text.count("\n", 0, m.start()) + 1
    return m, line, text


def find_all_versions(rel: str | Path, flags: int = re.M) -> list[tuple[str, int, str]]:
    """抽出文件里所有 vX.Y.Z / X.Y.Z 版本号 -> [(版本, 行号, 行文本)]。"""
    text = read_text(rel)
    if text is None:
        return []
    hits = []
    for m in re.finditer(r"v?(\d+\.\d+\.\d+)", text, flags):
        line = text.count("\n", 0, m.start()) + 1
        line_text = text.splitlines()[line - 1] if text.splitlines() else ""
        hits.append((m.group(1), line, line_text.strip()))
    return hits


def find_patterns(rel: str | Path, patterns: list[str]) -> list[tuple[str, int, str]]:
    """在文件里找「旧事实」式模式 -> [(模式, 行号, 行文本)]（同 (行号, 行文本) 只保留一条）。"""
    text = read_text(rel)
    if text is None:
        return []
    lines = text.splitlines()
    seen: set[tuple[int, str]] = set()
    hits: list[tuple[str, int, str]] = []
    for pat in patterns:
        for m in re.finditer(pat, text):
            line = text.count("\n", 0, m.start()) + 1
            body = lines[line - 1].strip() if line <= len(lines) else ""
            if (line, body) in seen:
                continue
            seen.add((line, body))
            hits.append((pat, line, body))
    return hits


def _comment_free_hits(rel: str | Path, patterns: list[str]) -> list[tuple[int, str]]:
    """只在"非注释"部分做匹配 -> [(行号, 原行文本)]；用于依赖清单这类不能把注释当事实的文件。"""
    text = read_text(rel)
    if text is None:
        return []
    out: list[tuple[int, str]] = []
    for i, line in enumerate(text.splitlines(), start=1):
        code = re.sub(r"#.*$", "", line)
        if any(re.search(pat, code) for pat in patterns):
            out.append((i, line.strip()))
    return out


def file_age_days(path: Path) -> float | None:
    try:
        return (datetime.now() - datetime.fromtimestamp(path.stat().st_mtime)).total_seconds() / 86400.0
    except OSError:
        return None


def short(sha: str, n: int = 12) -> str:
    return (sha or "")[:n]


def db_none(v) -> str:
    return "（缺失）" if v in (None, "", [], {}) else str(v)


# --------------------------------------------------------------------------- #
# 基线采集（版本/commit/离线包/工作树）
# --------------------------------------------------------------------------- #

BASE: dict = {}


def parse_init_version() -> str | None:
    got = first_match("zjnote/__init__.py", r"^__version__\s*=\s*[\"']([^\"']+)[\"']")
    return got[0].group(1) if got else None


def resolve_offline_zip(explicit: str | None) -> Path:
    if explicit:
        return Path(explicit)
    cands = sorted(OFFLINE_GLOB_DIR.glob("zjnote-v*-offline.zip")) if OFFLINE_GLOB_DIR.is_dir() else []
    if cands:
        return max(cands, key=lambda p: p.stat().st_mtime)
    ver = parse_init_version() or "0.0.0"
    return OFFLINE_GLOB_DIR / f"zjnote-v{ver}-offline.zip"


def read_zip_version(zip_path: Path) -> dict:
    """只读 zip 目录，不解压；只取 VERSION 文本。"""
    info = {"path": str(zip_path), "exists": zip_path.is_file(), "entries": 0,
            "version": None, "package_version": None, "raw": None, "error": None}
    if not info["exists"]:
        return info
    try:
        with zipfile.ZipFile(zip_path) as zf:
            names = zf.namelist()
            info["entries"] = len(names)
            info["names"] = names
            cands = [n for n in names if n.rstrip("/").split("/")[-1] == "VERSION"]
            if cands:
                raw = zf.read(cands[0]).decode("utf-8", errors="replace")
                info["raw"] = raw[:500]
                lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
                if lines:
                    info["version"] = lines[0].lstrip("v")
                for ln in lines[1:4]:
                    m = re.match(r"zjnote\s+(\d+\.\d+\.\d+)", ln)
                    if m:
                        info["package_version"] = m.group(1)
                        break
    except (OSError, zipfile.BadZipFile) as exc:
        info["error"] = f"{type(exc).__name__}: {exc}"
    return info


def collect_baseline(offline_zip: str | None) -> dict:
    version = parse_init_version()
    tag = f"v{version}" if version else ""
    head = git("rev-parse", "HEAD")
    tag_commit = git("rev-list", "-n1", tag) if tag else ""
    head_tags = git("tag", "--points-at", "HEAD").split()
    zip_path = resolve_offline_zip(offline_zip)
    zip_info = read_zip_version(zip_path)
    # 已知 tag -> commit，用来解释"source_commit 落在哪个 tag"
    tag_map = {}
    refs = git("for-each-ref", "--format=%(objectname) %(*objectname) %(refname:short)", "refs/tags")
    for line in refs.splitlines():
        parts = line.split()
        if len(parts) < 2:
            continue
        name = parts[-1]
        commit = parts[1] if len(parts) >= 3 and parts[1] else parts[0]
        if name.startswith("v1."):
            tag_map[commit] = name
    return {
        "version": version,
        "tag": tag,
        "head": head,
        "head_tags": head_tags,
        "head_is_tag": bool(version and f"v{version}" in head_tags),
        "tag_commit": tag_commit,
        "tag_map": tag_map,
        "branch": git("rev-parse", "--abbrev-ref", "HEAD"),
        "remote": git("remote", "-v"),
        # 注意：这里不能用 git()（它会 strip 整体输出，把首行的前导空格吃掉，
        # 导致 porcelain 状态位错位），必须保留原始行。
        "status_lines": [ln for ln in run(["git", "status", "--porcelain"])[1].splitlines() if ln.strip()],
        "offline_zip": zip_info,
        "now": datetime.now().isoformat(timespec="seconds"),
    }


# --------------------------------------------------------------------------- #
# 检查注册表
# --------------------------------------------------------------------------- #

CHECKS: list[dict] = []


def check(cid: str, group: str, title: str, cls: str = MUST_FIX):
    """注册一个检查项；函数返回 dict(expected/actual/status/suggestion/evidence)。"""
    def deco(fn):
        CHECKS.append({"id": cid, "group": group, "title": title, "cls": cls, "fn": fn})
        return fn
    return deco


def _want() -> str:
    return BASE.get("version") or "无法解析"


def _tag_commit() -> str:
    return BASE.get("tag_commit") or ""



#: 允许"发布提交"与"代码提交"之间有差异的路径前缀（只允许元数据/生成物/冻结核查类文件）
_META_DIFF_PREFIXES = (
    "opensource/", "docs/", "tests/", "scripts/",
    "archive/", "CHANGELOG.md", "README.md", "memory/", ".jspace/",
    "AGENTS.md", "CONTRIBUTING.md", "SECURITY.md",
)
#: 产品代码/打包契约——这些一旦在"源提交..tag"之间变化，就不能算"仅元数据差异"
_PRODUCT_PREFIXES = ("zjnote/", "web/", "pyproject.toml", "requirements.txt",
                     "start.sh", "MANIFEST.in", "NOTICE", "LICENSE")


def _ancestor_meta_only(src: str, tag_commit: str) -> tuple[bool, str]:
    """`src` 是 `tag_commit` 的祖先，且两者之间只改了元数据/生成物/冻结类文件？

    发布总有"最后一个代码提交 → 生成子仓/冻结/写清单 → 打 tag"这一步，要求
    `source_commit == tag` 在这条流水线里是不可能满足的（鸡生蛋）。可审计的等价口径是：
    源提交在 tag 之上、且差异**只涉及生成物与元数据**（不含产品代码）。
    """
    if not src or not tag_commit:
        return False, "缺少 commit"
    try:
        r = subprocess.run(["git", "-C", str(ROOT), "merge-base", "--is-ancestor", src, tag_commit],
                           capture_output=True, text=True)
        if r.returncode != 0:
            return False, "源提交不是 tag 的祖先"
        # `core.quotepath=false`：中文文件名默认会被 git 加引号+八进制转义，
        # 前缀判定会因此把 `docs/…中文.md` 当成"非元数据文件"（实测踩过）。
        d = subprocess.run(["git", "-C", str(ROOT), "-c", "core.quotepath=false",
                            "diff", "--name-only", f"{src}..{tag_commit}"],
                           capture_output=True, text=True)
        names = [x for x in (d.stdout or "").splitlines() if x.strip()]
        bad = [x for x in names if not x.startswith(_META_DIFF_PREFIXES)]
        if bad:
            return False, f"差异含非元数据文件：{bad[:3]}"
        return True, f"源提交为 tag 祖先，差异仅元数据/生成物 {len(names)} 个文件"
    except Exception as exc:                                  # noqa: BLE001
        return False, f"检查失败：{type(exc).__name__}: {exc}"

def _generated() -> list[tuple[str, dict]]:
    """9 个 .generated.json -> [(仓名, 内容)]。"""
    out = []
    for path in sorted((ROOT / "opensource/repos").glob("*/.generated.json")):
        try:
            out.append((path.parent.name, json.loads(path.read_text(encoding="utf-8"))))
        except (OSError, ValueError):
            out.append((path.parent.name, {}))
    return out


# ------------------------------ A. 版本一致性 ------------------------------ #

@check("V-01", "版本一致性", "主版本号真源（zjnote/__init__.py）可解析")
def _v01():
    v = BASE.get("version")
    return dict(
        expected=f"`zjnote/__init__.py` 的 __version__ 可解析（当前基线 `{db_none(v)}`，对应 tag `{BASE.get('tag')}`）",
        actual=f"__version__ = `{v}`" if v else "未找到 `__version__` 定义",
        status=STATUS_PASS if v else STATUS_FAIL,
        suggestion="缺失则先恢复版本号定义" if not v else "—",
        evidence={"file": "zjnote/__init__.py", "version": v},
    )


@check("V-02", "版本一致性", "pyproject.toml version 与代码真源一致（pip 元数据用这个）")
def _v02():
    got = first_match("pyproject.toml", r"^version\s*=\s*[\"']([^\"']+)[\"']")
    actual_v = got[0].group(1) if got else None
    line = got[1] if got else None
    ok = actual_v == BASE.get("version")
    return dict(
        expected=f"version = `{_want()}`（= zjnote/__init__.py）",
        actual=f"version = `{db_none(actual_v)}`（pyproject.toml:{line}）" if actual_v else "未找到 version 字段",
        status=STATUS_PASS if ok else STATUS_FAIL,
        suggestion="改为与 zjnote/__init__.py 同号；否则 pip install 出来是旧版本（开源第一天即暴露）",
        evidence={"file": "pyproject.toml", "line": line, "version": actual_v},
    )


@check("V-03", "版本一致性", "CHANGELOG.md 最新条目与代码真源一致")
def _v03():
    got = first_match("CHANGELOG.md", r"^##\s+v(\d+\.\d+\.\d+)")
    latest = got[0].group(1) if got else None
    line = got[1] if got else None
    want = BASE.get("version")
    ok = latest == want
    return dict(
        expected=f"首个 `## vX.Y.Z` 条目 = `v{want}`（v1.45.0 / v1.45.1 已发布，日志不应断链）",
        actual=f"最新条目 = `v{db_none(latest)}`（CHANGELOG.md:{line}）",
        status=STATUS_PASS if ok else STATUS_FAIL,
        suggestion="补 v1.45.0（第四十七轮）与 v1.45.1（冻结基线）两条；发布文档滞后于代码是发布面硬伤",
        evidence={"file": "CHANGELOG.md", "line": line, "latest": latest},
    )


@check("V-04", "版本一致性", "README.md 顶部版本块与代码真源一致")
def _v04():
    # 开发线容差：README 允许写 "vX.Y.x（发布时统一升号）" —— 这不是漂移，
    # 具体版本号在 P7 定稿时统一；定稿后若仍不一致再判红。兼容旧的纯数字写法。
    # 兼容两种写法：`**版本**：**v1.46.0**` 与 `版本：**v1.46.0**`（R48 重写后为前者）
    got = first_match("README.md", r"版本[^\n]{0,12}?\*{0,2}\s*v?(\d+\.\d+\.[0-9x]+)")
    ver = got[0].group(1) if got else None
    line = got[1] if got else None
    want = BASE.get("version")
    if ver and "x" in ver.lower():
        return dict(
            expected=f"README 版本块 = `v{want}`（对外第一屏）；开发线允许 `vX.Y.x` 占位",
            actual=f"版本块 = `v{ver}`（README.md:{line}，开发线占位）",
            status=STATUS_WARN,
            suggestion="发布定稿（P7）时把 `vX.Y.x` 替换为真实版本号并确保与真源一致",
            evidence={"file": "README.md", "line": line, "version": ver, "dev_line": True},
        )
    return dict(
        expected=f"README 版本块 = `v{want}`（对外第一屏）",
        actual=f"版本块 = `v{db_none(ver)}`（README.md:{line}）",
        status=STATUS_PASS if ver == want else STATUS_FAIL,
        suggestion="重写 README 版本块（含对外定位 / 截图 / 安装验证，见规划 N-03）" ,
        evidence={"file": "README.md", "line": line, "version": ver},
    )


@check("V-05", "版本一致性", "docs/freeze/ 最新冻结 tag 等于当前基线")
def _v05():
    freeze_dir = ROOT / "docs/freeze"
    vers = []
    if freeze_dir.is_dir():
        for p in freeze_dir.iterdir():
            m = re.match(r"^v(\d+\.\d+\.\d+)", p.name)
            if m:
                vers.append(m.group(1))
    latest = max(vers, key=lambda s: tuple(int(x) for x in s.split("."))) if vers else None
    want = BASE.get("version")
    return dict(
        expected=f"存在 `docs/freeze/v{want}-{{freeze.md,manifest.tsv}}` 且为最新",
        actual=f"最新冻结 tag = `v{db_none(latest)}`（共 {len(set(vers))} 个版本有冻结记录）",
        status=STATUS_PASS if latest == want else STATUS_FAIL,
        suggestion="跑 `python3 scripts/repo_tool.py freeze --tag v<版本>`（P0-1）",
        evidence={"freeze_dir": str(freeze_dir), "latest": latest, "count": len(set(vers))},
    )


@check("V-06", "版本一致性", "当前基线的冻结产物已入库（git tracked）")
def _v06():
    want = BASE.get("version") or ""
    files = [f"docs/freeze/v{want}-freeze.md", f"docs/freeze/v{want}-manifest.tsv"]
    tracked = []
    for rel in files:
        present = (ROOT / rel).is_file()
        code, _, _ = run(["git", "ls-files", "--error-unmatch", rel])
        tracked.append((rel, present, code == 0))
    missing = [r for r, present, _ in tracked if not present]
    untracked = [r for r, present, tr in tracked if present and not tr]
    if missing:
        status, actual = STATUS_FAIL, f"缺失文件：{', '.join(missing)}"
    elif untracked:
        status, actual = STATUS_WARN, f"已生成但未入库：{', '.join(untracked)}"
    else:
        status, actual = STATUS_PASS, "两个文件均存在且被 git 跟踪"
    return dict(
        expected=f"`docs/freeze/v{want}-*` 存在且 `git ls-files` 可见（冻结即发布基线证据）",
        actual=actual,
        status=status,
        suggestion="P0-1 收口时把冻结摘要 + 清单一起提交（未入库的冻结不算证据）",
        evidence={"files": [{"path": r, "present": p, "tracked": t} for r, p, t in tracked]},
    )


@check("V-07", "版本一致性", "9 个子仓 .generated.json 版本号一致且等于当前基线")
def _v07():
    metas = _generated()
    vers = sorted({str(m.get("version")) for _, m in metas})
    want = BASE.get("version")
    count = len(metas)
    ok = count == 9 and vers == [str(want)]
    return dict(
        expected=f"9/9 仓 `version` = `{want}`",
        actual=f"{count} 个 .generated.json，version = {', '.join(vers)}",
        status=STATUS_PASS if ok else STATUS_FAIL,
        suggestion="改主仓版本后重跑 `python3 opensource/build_repos.py`",
        evidence={"count": count, "versions": vers, "repos": [r for r, _ in metas]},
    )


@check("V-08", "版本一致性", "子仓数量为 9（repos.yml 清单 = 实际生成物）")
def _v08():
    metas = _generated()
    repos_yml = read_text("opensource/repos.yml") or ""
    listed = len(re.findall(r"^  - name:\s*\S+", repos_yml, re.M))
    dirs = len([p for p in (ROOT / "opensource/repos").glob("labs-*") if p.is_dir()])
    ok = len(metas) == 9 and dirs == 9
    return dict(
        expected="`opensource/repos/labs-*` 目录 9 个、`.generated.json` 9 个（含后加的 labs-bibverify）",
        actual=f"目录 {dirs} 个 / 生成元数据 {len(metas)} 个 / repos.yml 顶层条目 {listed} 个",
        status=STATUS_PASS if ok else STATUS_FAIL,
        suggestion="口径统一为 9 仓（规划 N-03：opensource/README.md 仍写 8 个）",
        evidence={"dirs": dirs, "metas": len(metas), "repos_yml": listed},
    )


@check("V-09", "版本一致性", "离线包 VERSION 内容与代码真源一致")
def _v09():
    z = BASE["offline_zip"]
    want = BASE.get("version")
    ok = z.get("exists") and z.get("version") == want and z.get("package_version") in (None, want)
    return dict(
        expected=f"zip 内 `VERSION` = `v{want}` / `zjnote {want}`",
        actual=(f"VERSION = `v{db_none(z.get('version'))}`；包版本 = `{db_none(z.get('package_version'))}`；"
                f"条目 {z.get('entries')}；文件 {z.get('path')}" if z.get("exists")
                else f"离线包不存在：{z.get('path')}（CI 无本地离线包属正常；发布机用 --offline-zip 指定后重跑）"),
        status=STATUS_PASS if ok else (STATUS_WARN if not z.get("exists") else STATUS_FAIL),
        suggestion="用 `opensource/offline/build_offline.py --version-tag v<版本>` 重建",
        evidence={"zip": z.get("path"), "version": z.get("version"),
                  "package_version": z.get("package_version"), "entries": z.get("entries")},
    )


@check("V-10", "版本一致性", "子仓 pyproject 的精确依赖版本与主仓同号")
def _v10():
    pins = {}
    for p in sorted((ROOT / "opensource/repos").glob("labs-*/pyproject.toml")):
        text = read_text(p.relative_to(ROOT)) or ""
        pins[p.parent.name] = sorted(set(re.findall(r"\"labs-[a-z0-9-]+==(\d+\.\d+\.\d+)\"", text)))
    want = BASE.get("version")
    bad = {k: v for k, v in pins.items() if v and v != [str(want)]}
    ok = bool(pins) and not bad
    return dict(
        expected=f"所有 `labs-*==X.Y.Z` 依赖 = `{want}`（RELEASE-PIPELINE.md 要求同号发布）",
        actual="全部同号" if ok else f"不一致仓：{ {k: v for k, v in list(bad.items())[:6]} }",
        status=STATUS_PASS if ok else STATUS_FAIL,
        suggestion="重跑 `opensource/build_repos.py` 让子仓 pyproject 依赖随主仓版本生成",
        evidence={"repos": len(pins), "bad": bad},
    )


# ------------------------------ B. 证据新鲜度 ------------------------------ #

@check("E-01", "证据新鲜度", "opensource/audit/verify-last.json 记录的子仓验收版本等于当前基线")
def _e01():
    data = read_json("opensource/audit/verify-last.json")
    if data is None:
        return dict(expected="文件存在且可解析", actual="缺失/无法解析", status=STATUS_FAIL,
                    suggestion="重跑 `python3 opensource/verify_repos.py` 并把结果存到该路径",
                    evidence={"file": "opensource/audit/verify-last.json"})
    vers = set()
    for item in data.get("results", []):
        imp = str(item.get("steps", {}).get("import", ""))
        m = re.match(r"(\d+\.\d+\.\d+)", imp)
        if m:
            vers.add(m.group(1))
    at = data.get("at")
    want = BASE.get("version")
    ok = vers == {want}
    return dict(
        expected=f"9 仓 import 实测版本 = `{want}`（验收=发布版本）",
        actual=f"记录版本 {', '.join(sorted(vers))}；记录时间 `{at}`（文件 opensource/audit/verify-last.json）",
        status=STATUS_PASS if ok else STATUS_FAIL,
        suggestion=f"发布前在 v{want} 上重跑 `opensource/verify_repos.py` 并更新该 JSON（P0-3/P4）",
        evidence={"file": "opensource/audit/verify-last.json", "versions": sorted(vers), "at": at},
    )


@check("E-02", "证据新鲜度", "verify-last.json 的时间新鲜度（发布前应重拍）")
def _e02():
    data = read_json("opensource/audit/verify-last.json") or {}
    at = data.get("at")
    age = None
    if at:
        try:
            age = (datetime.now() - datetime.fromisoformat(at)).total_seconds() / 86400.0
        except ValueError:
            age = None
    if age is None:
        return dict(expected="≤ 3 天", actual="无法解析记录时间", status=STATUS_WARN,
                    suggestion="重跑子仓验收并更新时间戳", evidence={"at": at})
    status = STATUS_PASS if age <= 3 else STATUS_WARN
    return dict(
        expected="年龄 ≤ 3 天（发布前重拍）",
        actual=f"`{at}` ⇒ 距今 {age:.1f} 天",
        status=status,
        suggestion="P0 阶段在冻结基线上重跑一次，覆盖历史结果" ,
        evidence={"at": at, "age_days": round(age, 2)},
    )


@check("E-03", "证据新鲜度", "dependency-matrix.md 记录的主仓版本等于当前基线")
def _e03():
    got = first_match("opensource/audit/dependency-matrix.md", r"主仓版本：`?(\d+\.\d+\.\d+)`?")
    ver = got[0].group(1) if got else None
    line = got[1] if got else None
    want = BASE.get("version")
    return dict(
        expected=f"主仓版本 = `{want}`",
        actual=f"主仓版本 = `{db_none(ver)}`（dependency-matrix.md:{line}）",
        status=STATUS_PASS if ver == want else STATUS_FAIL,
        suggestion="重跑 `python3 opensource/build_repos.py` 重新生成依赖矩阵",
        evidence={"file": "opensource/audit/dependency-matrix.md", "line": line, "version": ver},
    )


@check("E-04", "证据新鲜度", "dependency-matrix.md 记录的源 commit 等于当前 tag commit")
def _e04():
    got = first_match("opensource/audit/dependency-matrix.md", r"源 commit：`?([0-9a-f]{7,40})`?")
    sha = got[0].group(1) if got else None
    line = got[1] if got else None
    want = _tag_commit()
    ok = bool(sha) and bool(want) and want.startswith(sha)
    note = ""
    if not ok and sha and want:
        ok2, why = _ancestor_meta_only(sha, want)
        ok, note = ok2, why
    return dict(
        expected=f"源 commit = 当前 tag `{BASE.get('tag')}` 的 commit `{short(want, 40)}`",
        actual=f"源 commit = `{db_none(sha)}`（dependency-matrix.md:{line}）" + (f"；{note}" if note else ""),
        status=STATUS_PASS if ok else STATUS_FAIL,
        suggestion="重跑 build_repos.py（生成器应记录发布 tag 的 commit）",
        evidence={"file": "opensource/audit/dependency-matrix.md", "line": line, "commit": sha,
                  "tag_commit": want},
    )


@check("E-05", "证据新鲜度", "tests/golden/round47/MANIFEST.json 的 source_commit 等于当前 tag commit")
def _e05():
    data = read_json("tests/golden/round47/MANIFEST.json")
    if data is None:
        return dict(expected="MANIFEST.json 可解析", actual="缺失/无法解析", status=STATUS_FAIL,
                    suggestion="重拍 golden 基线并写 MANIFEST", evidence={"file": "tests/golden/round47/MANIFEST.json"})
    sha = str(data.get("source_commit", ""))
    want = _tag_commit()
    ok = bool(want) and want == sha
    note = ""
    if not ok and sha and want:
        ok2, why = _ancestor_meta_only(sha, want)
        ok, note = ok2, why
    tag_of = BASE.get("tag_map", {}).get(sha)
    return dict(
        expected=f"source_commit = `{short(want, 40)}`（tag `{BASE.get('tag')}`）",
        actual=f"source_commit = `{db_none(sha)}`" + (f"（= tag `{tag_of}`）" if tag_of else "")
               + (f"；{note}" if note else ""),
        status=STATUS_PASS if ok else STATUS_FAIL,
        suggestion="P0-2/P0-3 重拍基线后在冻结 commit 上重生成 MANIFEST（基线必须可反查到发布 commit）",
        evidence={"file": "tests/golden/round47/MANIFEST.json", "source_commit": sha,
                  "taken_at": data.get("taken_at"), "tag_of_commit": tag_of},
    )


@check("E-06", "证据新鲜度", "golden MANIFEST 记录的版本等于当前基线")
def _e06():
    data = read_json("tests/golden/round47/MANIFEST.json") or {}
    ver = str(data.get("version"))
    want = BASE.get("version")
    return dict(
        expected=f"MANIFEST.version = `{want}`",
        actual=f"MANIFEST.version = `{ver}`（taken_at {data.get('taken_at')}）",
        status=STATUS_PASS if ver == want else STATUS_FAIL,
        suggestion="与 E-05 一起重拍",
        evidence={"version": ver, "taken_at": data.get("taken_at")},
    )


@check("E-07", "证据新鲜度", ".work/os_deploy/fp_r47_final.json 可反查到版本/commit")
def _e07():
    data = read_json(".work/os_deploy/fp_r47_final.json")
    rel = ".work/os_deploy/fp_r47_final.json"
    if data is None:
        return dict(expected="指纹文件存在且可解析", actual="缺失/无法解析", status=STATUS_WARN,
                    suggestion="性能/指纹证据需留档并带可反查字段", evidence={"file": rel})
    keys = set(data)
    probe = {"version", "source_commit", "commit", "tag", "at", "taken_at", "generated_at"}
    found = sorted(keys & probe)
    return dict(
        expected="含 version/source_commit/at 任一可反查字段（指纹 = 基线证据）",
        actual=f"实际字段 {sorted(keys)}（{len(data.get('items', {}))} 项 / {data.get('pages')} 页）",
        status=STATUS_PASS if found else STATUS_WARN,
        suggestion="在指纹 JSON 里补 version + source_commit + taken_at，否则无法证明它是哪一版的基线",
        evidence={"file": rel, "keys": sorted(keys), "traceable_fields": found},
    )


@check("E-08", "证据新鲜度", "v1.45.1 冻结摘要与清单同时存在")
def _e08():
    want = BASE.get("version") or ""
    files = [f"docs/freeze/v{want}-freeze.md", f"docs/freeze/v{want}-manifest.tsv"]
    present = [(r, (ROOT / r).is_file()) for r in files]
    ok = all(p for _, p in present)
    return dict(
        expected="冻结摘要（可读）+ 逐文件清单（可复算）成对存在",
        actual=", ".join(f"{r}: {'存在' if p else '缺失'}" for r, p in present),
        status=STATUS_PASS if ok else STATUS_FAIL,
        suggestion="`python3 scripts/repo_tool.py freeze --tag v<版本>`",
        evidence={"files": present},
    )


# ---------------------------- C. 生成物可追溯 ---------------------------- #

@check("T-01", "生成物可追溯", "9 仓 .generated.json 的 source_commit 等于当前发布 tag 的 commit")
def _t01():
    metas = _generated()
    want = _tag_commit()
    commits = {}
    for repo, m in metas:
        commits[repo] = str(m.get("source_commit", ""))
    bad = {r: c for r, c in commits.items() if c != want}
    note = ""
    if bad and metas:
        _src = next(iter(commits.values()))
        ok2, why = _ancestor_meta_only(_src, want)
        if ok2 and len(set(commits.values())) == 1:
            bad, note = {}, why
    ok = bool(metas) and not bad
    sample = short(next(iter(bad.values()))) if bad else short(want)
    tag_of = BASE.get("tag_map", {}).get(next(iter(bad.values()))) if bad else None
    return dict(
        expected=f"9/9 仓 source_commit = 当前 tag `{BASE.get('tag')}` 的 `{short(want, 40)}`",
        actual=(f"{len(bad)}/{len(metas)} 仓不一致（样例 `{sample}`"
                + (f"，该 commit = tag `{tag_of}`" if tag_of else "") + "）") if bad
               else f"9/9 仓一致 = `{short(want)}`",
        status=STATUS_PASS if ok else STATUS_FAIL,
        suggestion="在干净工作树的发布 tag 上重跑 `opensource/build_repos.py`，让生成物记录发布 commit（N-04 / P4-5）",
        evidence={"tag_commit": want, "commits": commits, "tag_of_commit": tag_of},
    )


@check("T-02", "生成物可追溯", "9 仓 source_commit 彼此一致（同一批生成）")
def _t02():
    metas = _generated()
    commits = {r: str(m.get("source_commit", "")) for r, m in metas}
    uniq = sorted(set(commits.values()))
    return dict(
        expected="9 仓记录同一个 commit（一次生成，非多轮拼接）",
        actual=f"{len(uniq)} 种 commit：{', '.join(short(c) for c in uniq)}",
        status=STATUS_PASS if len(uniq) == 1 else STATUS_FAIL,
        suggestion="统一重跑生成器，禁止跨轮次拼接子仓",
        evidence={"commits": commits},
    )


@check("T-03", "生成物可追溯", "9 仓 source_dirty = false（生成时工作树干净）")
def _t03():
    metas = _generated()
    dirty = {r: m.get("source_dirty") for r, m in metas}
    bad = {r: v for r, v in dirty.items() if v is not False}
    return dict(
        expected="9/9 仓 `source_dirty = false`（RELEASE-PIPELINE.md §3 第 3 条）",
        actual=(f"{len(bad)}/{len(metas)} 仓为 `{', '.join(sorted(set(map(str, bad.values()))))}`"
                if bad else "9/9 仓均为 false"),
        status=STATUS_PASS if not bad else STATUS_FAIL,
        suggestion="发布 tag 上从干净工作树重新生成子仓，并在生成器里记录 dirty 状态（否则外部无法反查）",
        evidence={"dirty": dirty},
    )


@check("T-04", "生成物可追溯", "9 仓逐文件 sha256 可复算（源文件或生成物至少一侧对得上）")
def _t04():
    """`.generated.json` 的 sha256 语义是混合的：未改写文件 = 源文件 sha，
    被改写文件 = 生成物 sha。因此逐条校验「src 原文 或 dst 产物」任一命中即算可复算；
    两侧都不命中才是真漂移。"""
    metas = _generated()
    checked = missing = mismatch = via_src = via_dst = 0
    examples = []
    for repo, meta in metas:
        base = ROOT / "opensource/repos" / repo
        for f in meta.get("files", []) or []:
            dst = f.get("dst")
            want_sha = f.get("sha256")
            if not dst or not want_sha:
                continue
            p = base / dst
            if not p.is_file():
                missing += 1
                examples.append(f"{repo}/{dst} 缺失")
                continue
            checked += 1
            dst_ok = hashlib.sha256(p.read_bytes()).hexdigest() == want_sha
            src_rel = (f.get("src") or "").replace("//", "/")
            src_ok = False
            if src_rel and src_rel != "(generated)":
                sp = ROOT / src_rel
                src_ok = sp.is_file() and hashlib.sha256(sp.read_bytes()).hexdigest() == want_sha
            if dst_ok and src_ok:
                via_src += 1
            elif dst_ok:
                via_dst += 1
            elif src_ok:
                via_src += 1
            else:
                mismatch += 1
                examples.append(f"{repo}/{dst} 两侧 sha 均不符")
    ok = checked > 0 and not missing and not mismatch
    return dict(
        expected="每个 dst 存在；记录 sha256 命中 `src` 原文或 `dst` 产物（至少一侧可复算）",
        actual=f"校验 {checked} 条：命中源文件 {via_src} / 仅命生成物 {via_dst} / 两侧不符 {mismatch} / 缺失 {missing}"
        + (f"；样例：{examples[:3]}" if examples else ""),
        status=STATUS_PASS if ok else STATUS_FAIL,
        suggestion="重跑生成器；若两侧都不符，说明文件被手改，破坏「子仓是派生快照」的约束",
        evidence={"checked": checked, "via_src": via_src, "via_dst_only": via_dst,
                  "mismatch": mismatch, "missing": missing, "examples": examples[:5]},
    )


@check("T-06", "生成物可追溯", ".generated.json 的逐文件清单无重复/歧义记录")
def _t06():
    metas = _generated()
    dup_dst = {}
    same_src_dup = {}
    for repo, meta in metas:
        seen: dict[str, int] = {}
        srcs: dict[str, int] = {}
        for f in meta.get("files", []) or []:
            seen[f.get("dst")] = seen.get(f.get("dst"), 0) + 1
            srcs[f.get("src")] = srcs.get(f.get("src"), 0) + 1
        d = {k: v for k, v in seen.items() if v > 1}
        s = {k: v for k, v in srcs.items() if v > 1}
        if d:
            dup_dst[repo] = d
        if s:
            same_src_dup[repo] = s
    total = sum(len(v) for v in dup_dst.values())
    return dict(
        expected="同一个 `dst` 只出现一条记录（消费方才能唯一校验）；源清单无 `//` 重复项",
        actual=(f"{total} 个 dst 出现多条记录；重复源项 {sum(len(v) for v in same_src_dup.values())} 个"
                f"（实例：labs-core 的 `zjnote/core/migrations//0001_init.sql` 与单斜杠版本同列）"
                if total else "无重复记录"),
        status=STATUS_WARN if total else STATUS_PASS,
        suggestion="给清单条目加显式 `kind`（source / generated），同 dst 只留一条最终记录；"
                   "并修掉迁移文件 glob 的双斜杠重复",
        evidence={"dup_dst": {k: dict(list(v.items())[:5]) for k, v in dup_dst.items()},
                  "dup_src": {k: dict(list(v.items())[:3]) for k, v in same_src_dup.items()}},
    )



@check("T-05", "生成物可追溯", "主仓工作树无被跟踪文件的改动（可生成干净快照）")
def _t05():
    lines = BASE.get("status_lines", [])
    modified = [ln for ln in lines if not ln.startswith("??")]
    untracked = [ln for ln in lines if ln.startswith("??")]
    mod_names = [ln[3:].strip().strip('"') for ln in modified]
    return dict(
        expected="`git status --porcelain` 无 M/A/D/R 行（仅允许未跟踪产物）",
        actual=f"被跟踪改动 {len(modified)} 项" + (f"：{mod_names[:5]}" if mod_names else "")
        + f"；未跟踪 {len(untracked)} 项",
        status=STATUS_PASS if not modified else STATUS_FAIL,
        suggestion="生成子仓前先提交或 stash；否则子仓快照不可复现（source_dirty 的根因）",
        evidence={"modified": modified[:10], "untracked": [ln[3:] for ln in untracked[:10]]},
    )


# ----------------------------- D. 发布面杂物 ----------------------------- #

@check("J-01", "发布面杂物", "git 跟踪文件里没有 0 字节文件（如根目录 `server`）")
def _j01():
    code, out, _ = run(["git", "ls-files", "-z"])
    if code != 0:
        return dict(expected="可读取 git 索引", actual="git ls-files 失败", status=STATUS_WARN,
                    suggestion="确认在仓库根运行", evidence={})
    names = [n for n in out.split("\0") if n]
    zeros = []
    for rel in names:
        p = ROOT / rel
        try:
            if p.is_file() and p.stat().st_size == 0:
                zeros.append(rel)
        except OSError:
            continue
    return dict(
        expected="0 个 0 字节被跟踪文件（空文件通常是重定向残留）",
        actual=f"{len(zeros)} 个：{zeros[:5]}",
        status=STATUS_FAIL if zeros else STATUS_PASS,
        suggestion="`git rm --cached <空文件>` 并确认无人依赖；根目录 `server` 疑似 `> server` 重定向残留",
        evidence={"tracked_total": len(names), "zero_byte": zeros},
    )


@check("J-02", "发布面杂物", "git 跟踪文件里没有临时/备份后缀")
def _j02():
    code, out, _ = run(["git", "ls-files", "-z"])
    names = [n for n in out.split("\0") if n] if code == 0 else []
    bad = [n for n in names if re.search(r"(\.bak|\.orig|\.rej|\.tmp|\.old|~)$", n)]
    return dict(
        expected="0 个 `*.bak / *.orig / *~ / *.tmp / *.old`",
        actual=f"{len(bad)} 个：{bad[:5]}" if bad else "0 个",
        status=STATUS_FAIL if bad else STATUS_PASS,
        suggestion="提交前清理；产物文件走 .gitignore",
        evidence={"tracked_total": len(names), "bad": bad},
    )


@check("J-03", "发布面杂物", "无陈旧 worktree（.work/base-* 等历史基线检出的目录）")
def _j03():
    out = git("worktree", "list", "--porcelain")
    paths = [ln[len("worktree "):] for ln in out.splitlines() if ln.startswith("worktree ")]
    root_resolved = ROOT.resolve()
    inside, outside = [], []
    for p in paths:
        try:
            rp = Path(p).resolve()
        except OSError:
            continue
        if rp == root_resolved:
            continue
        (inside if root_resolved in rp.parents else outside).append(p)
    stale = [p for p in inside if ".work/base-" in p.replace("\\", "/")]
    actual = f"仓库内额外 worktree {len(inside)} 个"
    if stale:
        actual += f"（陈旧 .work/base-* {len(stale)} 个：{[Path(p).name for p in stale]}）"
    if outside:
        actual += f"；仓库外协作 worktree {len(outside)} 个（不计入杂物）"
    return dict(
        expected="0 个仓库内陈旧 worktree（基线检出用后就该 `git worktree remove`）",
        actual=actual,
        status=STATUS_WARN if (stale or inside) else STATUS_PASS,
        suggestion="`git worktree remove .work/base-v1381 .work/base-v1411`；需要旧基线时按需重新检出",
        evidence={"worktrees": paths, "in_repo": inside, "stale_base": stale, "outside_repo": outside},
    )


@check("J-04", "发布面杂物", ".work/prof-* 开发残留档案数量与体积（开发残留，可接受）",
      cls=ACCEPTED)
def _j04():
    dirs = sorted((ROOT / ".work").glob("prof-*")) if (ROOT / ".work").is_dir() else []
    dirs = [d for d in dirs if d.is_dir()]
    count = len(dirs)
    sample = dirs[:8]
    sizes = []
    for d in sample:
        code, out, _ = run(["du", "-sk", str(d)], timeout=60)
        if code == 0 and out.strip():
            try:
                sizes.append(int(out.split()[0]))
            except (ValueError, IndexError):
                pass
    avg_mb = (sum(sizes) / len(sizes) / 1024.0) if sizes else None
    est_gb = (avg_mb * count / 1024.0) if avg_mb else None
    actual = f"{count} 个目录"
    if avg_mb:
        actual += f"；抽样 {len(sizes)} 个平均 {avg_mb:.1f} MB ⇒ 估算 ≈ {est_gb:.1f} GB"
    return dict(
        expected="开发残留（浏览器 profile / 临时目录），`.work/` 已被 .gitignore 忽略；发布不阻塞，但占盘",
        actual=actual,
        status=STATUS_WARN if count else STATUS_PASS,
        suggestion="发布前 `rm -rf .work/prof-*` 或迁移到临时盘；如需保留，写成 `gc_profiles.py` 定期清理",
        evidence={"count": count, "sample_sizes_kb": sizes, "estimated_gb": round(est_gb, 1) if est_gb else None},
    )


@check("J-05", "发布面杂物", "scripts/ 无顶层 `import fitz`（AGPL 许可残余）")
def _j05():
    top_level = []
    lazy = []
    scripts_dir = ROOT / "scripts"
    for p in sorted(scripts_dir.glob("*.py")) if scripts_dir.is_dir() else []:
        text = read_text(p.relative_to(ROOT)) or ""
        try:
            tree = ast.parse(text)
        except SyntaxError:
            if re.search(r"^import fitz|^from fitz", text, re.M):
                top_level.append(f"{p.name}:语法解析失败但疑似顶层 import")
            continue
        for node in tree.body:
            mods = []
            if isinstance(node, ast.Import):
                mods = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                mods = [node.module or ""]
            if any(m == "fitz" or m.split(".")[0] == "fitz" for m in mods):
                top_level.append(f"{p.name}:{node.lineno}")
        for m in re.finditer(r"^[ \t]+import fitz\b|^[ \t]+from fitz\b", text, re.M):
            lazy.append(f"{p.name}:{text.count(chr(10), 0, m.start()) + 1}")
    ok = not top_level
    return dict(
        expected="0 个顶层 `import fitz`（脚本群跑起来就拉 AGPL 依赖；子仓一律不打包 fitz）",
        actual=(f"顶层 {len(top_level)} 处：{top_level}；函数内惰性导入 {len(lazy)} 处：{lazy[:5]}"
                if top_level else f"顶层 0 处；函数内惰性导入 {len(lazy)} 处：{lazy[:5]}"),
        status=STATUS_PASS if ok else STATUS_FAIL,
        suggestion="把 fitz 收进 pdfsrc 直通函数的惰性导入（v1.42.2 已做过），或整体归档 scripts/ v0.1 冻结面",
        evidence={"top_level": top_level, "lazy": lazy},
    )


@check("J-06", "发布面杂物", "离线包内无备份/临时文件（发布物本身要干净）")
def _j06():
    z = BASE["offline_zip"]
    names = z.get("names") or []
    bad = [n for n in names if re.search(r"(\.bak-[^/]+|\.bak|\.orig|\.rej|\.tmp|~)$", n)]
    return dict(
        expected="0 个 `*.bak* / *.orig / *~`（离线包是交付物，备份文件不该随包）",
        actual=f"{len(bad)} 个：{bad[:5]}" if bad else "0 个",
        status=STATUS_FAIL if bad else STATUS_PASS,
        suggestion="构建器按白名单打包 `zjnote/`；同时清掉工作树里的 `zjnote/data/taxonomy.yaml.bak-*`",
        evidence={"bad": bad, "entries": z.get("entries")},
    )


@check("J-07", "发布面杂物", "离线包内不含用户机密/运行时库（secrets.json / .env / *.sqlite）")
def _j07():
    z = BASE["offline_zip"]
    names = z.get("names") or []
    bad = [n for n in names
           if re.search(r"(^|/)(secrets\.json|\.env)$|\.sqlite3?$|\.db$", n)]
    seed_checked, seed_bad = [], []
    zip_path = Path(z.get("path") or "")
    if zip_path.is_file():
        try:
            with zipfile.ZipFile(zip_path) as zf:
                for n in names:
                    if not n.endswith("/zjnote.json"):
                        continue
                    seed_checked.append(n)
                    try:
                        body = zf.read(n).decode("utf-8", errors="replace")
                    except (KeyError, OSError):
                        continue
                    # v1.51.0：demo 种子允许公开 base_url（DeepSeek 官方），
                    # 只拦截真正密钥字段；密钥引用/明文 key 一律仍 FAIL。
                    if re.search(r"\"(api_key|apiKey|token|secret|password)\"\s*:\s*\"[^\"]+\"",
                                 body, re.I) or re.search(r"sk-[A-Za-z0-9_-]{16,}", body):
                        seed_bad.append(n)
        except (OSError, zipfile.BadZipFile):
            pass
    bad += seed_bad
    note = ""
    if seed_checked and not seed_bad:
        note = f"（{len(seed_checked)} 个 zjnote.json 为种子配置，密钥字段为空，已核）"
    return dict(
        expected="0 命中（离线包进公网，密钥/用户库绝不可打包）",
        actual=(f"{len(bad)} 命中：{bad[:5]}" if bad else "0 命中" + note),
        status=STATUS_FAIL if bad else STATUS_PASS,
        suggestion="构建器加黑名单断言（含 zjnote.json 的密钥字段为空断言）；并写进离线包 `--verify` 检查点",
        evidence={"hits": bad, "seed_configs_checked": seed_checked, "entries": z.get("entries")},
    )


@check("J-08", "发布面杂物", "AGENTS.md 被跟踪且含个人工作区路径（发布面决策项）", cls=ACCEPTED)
def _j08():
    text = read_text("AGENTS.md")
    if text is None:
        return dict(expected="若随仓发布，应移除个人路径", actual="AGENTS.md 不存在", status=STATUS_PASS,
                    suggestion="—", evidence={})
    hits = find_patterns("AGENTS.md", [r"/mnt/[a-z]\b", r"C:\\\\Users", r"/home/[a-z]"] )
    return dict(
        expected="随仓的 AGENTS.md 不含本机路径（含则需决策是否随仓 / 走模板化）",
        actual=f"{len(hits)} 处个人路径，样例：" + "; ".join(f"L{l}: {t[:60]}" for _, l, t in hits[:3])
        if hits else "无本机路径",
        status=STATUS_WARN if hits else STATUS_PASS,
        suggestion="发布主仓时替换为通用模板（或 .gitignore 掉 AGENTS.md）；保留则先确认无敏感信息",
        evidence={"hits": [{"line": l, "text": t[:120]} for _, l, t in hits[:10]]},
    )


@check("J-09", "发布面杂物", ".gitignore 覆盖开发目录与产物目录（数据防火墙第一道）")
def _j09():
    text = read_text(".gitignore") or ""
    need = ["papers/", "new/", "data/", "index/", "bib/", ".work/", "archive/", "secrets.json", ".env"]
    missing = [n for n in need if n not in text]
    return dict(
        expected="覆盖 papers/ new/ data/ index/ bib/ .work/ archive/ secrets.json .env",
        actual=f"缺失 {missing}" if missing else "全部覆盖",
        status=STATUS_PASS if not missing else STATUS_WARN,
        suggestion="补 .gitignore 规则；数据防火墙靠机制不靠自觉",
        evidence={"missing": missing},
    )


# ----------------------------- E. 文档旧事实 ----------------------------- #

@check("D-01", "文档旧事实", "opensource/README.md 子仓数量口径 = 9（不再写「8 个」）")
def _d01():
    pats = [r"8 个独立子仓", r"八个可复用子仓", r"落成 8 个", r"8 个子仓"]
    hits = find_patterns("opensource/README.md", pats)
    return dict(
        expected="统一写 9 个子仓（labs-bibverify 是第 9 个）",
        actual=f"{len(hits)} 处旧口径，样例：" + "; ".join(f"L{l}: {t[:70]}" for _, l, t in hits[:3])
        if hits else "无旧口径",
        status=STATUS_FAIL if hits else STATUS_PASS,
        suggestion="改标题图与 §2/§5 的计数；把「第 9 仓」的来源（第四十七轮 D1）写清",
        evidence={"hits": [{"line": l, "text": t[:120]} for _, l, t in hits]},
    )


@check("D-02", "文档旧事实", "opensource/README.md 不再宣称 PyYAML 是硬依赖")
def _d02():
    hits = find_patterns("opensource/README.md", [r"PyYAML[^\n]{0,40}硬依赖", r"硬依赖[^\n]{0,40}PyYAML"])
    return dict(
        expected="PyYAML 现为 `labs-taxonomy` 的可选依赖（optional-dependencies），不是硬依赖",
        actual=f"{len(hits)} 处旧说法，样例：" + "; ".join(f"L{l}: {t[:70]}" for _, l, t in hits[:3])
        if hits else "无旧说法",
        status=STATUS_FAIL if hits else STATUS_PASS,
        suggestion="改为「可选依赖（未装则回退内置解析）」并链接 findings 中的实测结论",
        evidence={"hits": [{"line": l, "text": t[:120]} for _, l, t in hits]},
    )


@check("D-03", "文档旧事实", "opensource/README.md 里的版本号/命令示例 = 当前基线")
def _d03():
    want = BASE.get("version")
    hits = [(v, l, t) for v, l, t in find_all_versions("opensource/README.md") if v != want]
    return dict(
        expected=f"示例命令与版本引用均指向 `v{want}`（或改用 `v<版本>` 占位）",
        actual=f"{len(hits)} 处旧版本，样例：" + "; ".join(f"L{l}: v{v}" for v, l, _ in hits[:5])
        if hits else "无旧版本引用",
        status=STATUS_FAIL if hits else STATUS_PASS,
        suggestion="把 `--version-tag v1.44.28`、`zjnote-v1.44.28-offline.zip`、「主仓 v1.44.28」"
                   "一并改为当前版本",
        evidence={"hits": [{"version": v, "line": l, "text": t[:120]} for v, l, t in hits]},
    )


@check("D-04", "文档旧事实", "CONTRIBUTING.md 不再写「尚未启用 git」")
def _d04():
    hits = find_patterns("CONTRIBUTING.md", [r"尚未启用\s*git", r"未启用\s*[Gg]it", r"尚无\s*git"])
    return dict(
        expected="主仓已有 git 历史与 tag v1.45.1，贡献流程应写实际分支/提交/CI 规则",
        actual=f"{len(hits)} 处旧表述，样例：" + "; ".join(f"L{l}: {t[:70]}" for _, l, t in hits[:3])
        if hits else "无旧表述",
        status=STATUS_FAIL if hits else STATUS_PASS,
        suggestion="重写 CONTRIBUTING：分支策略、提交规范、CI 门、子仓发布流程",
        evidence={"hits": [{"line": l, "text": t[:120]} for _, l, t in hits]},
    )


@check("D-05", "文档旧事实", "CONTRIBUTING.md 与 L1-B 许可口径一致（不再宣称无 AGPL 依赖）")
def _d05():
    hits = find_patterns("CONTRIBUTING.md", [r"pymupdf", r"PyMuPDF", r"\bfitz\b", r"AGPL"])
    bad = find_patterns("CONTRIBUTING.md", [r"不含\s*AGPL", r"宽松许可.*不含", r"MIT-only", r"仅\s*MIT"])
    return dict(
        expected="v1.53.0 L1-B：PyMuPDF 进入阅读器核心依赖/离线包；组合分发按 AGPL-3.0-or-later；"
                 "CONTRIBUTING 不得再写“不含 AGPL / MIT-only”旧口径",
        actual=(f"AGPL/PyMuPDF 说明 {len(hits)} 处；旧口径命中 {len(bad)} 处"
                + ("；样例：" + "; ".join(f"L{l}: {t[:60]}" for _, l, t in hits[:3]) if hits else "")),
        status=STATUS_FAIL if bad else STATUS_PASS,
        suggestion="同步 CONTRIBUTING 的许可/依赖说明；不再要求贡献者避开 PyMuPDF",
        evidence={"hits": [{"line": l, "text": t[:120]} for _, l, t in hits],
                  "bad": [{"line": l, "text": t[:120]} for _, l, t in bad]},
    )


@check("D-06", "文档旧事实", "opensource/RELEASE-PIPELINE.md 的版本示例 = 当前基线")
def _d06():
    want = BASE.get("version")
    hits = [(v, l, t) for v, l, t in find_all_versions("opensource/RELEASE-PIPELINE.md") if v != want]
    return dict(
        expected=f"发布流程示例（git tag / 离线包 / 依赖）用 `v{want}` 或占位符",
        actual=f"{len(hits)} 处旧版本，样例：" + "; ".join(f"L{l}: v{v}" for v, l, _ in hits[:5])
        if hits else "无旧版本引用",
        status=STATUS_FAIL if hits else STATUS_PASS,
        suggestion="流水线文档是发布操作手册，版本示例过期会直接把发布者带到旧包上",
        evidence={"hits": [{"version": v, "line": l, "text": t[:120]} for v, l, t in hits]},
    )


@check("D-07", "文档旧事实", "memory/MEMORY.md 的最新版本号已跟到当前基线", cls=ACCEPTED)
def _d07():
    want = BASE.get("version") or ""
    text = read_text("memory/MEMORY.md") or ""
    has = want in text
    vers = sorted({v for v, _, _ in find_all_versions("memory/MEMORY.md")},
                  key=lambda s: tuple(int(x) for x in s.split(".")))
    return dict(
        expected=f"索引里出现 `v{want}` 的进行中条目（该文件被 .gitignore 忽略，不随发布，属开发记忆）",
        actual=("已包含" if has else f"未包含；文件内最高版本 `v{vers[-1] if vers else '（无）'}`"
                f"（共 {len(vers)} 个版本号）"),
        status=STATUS_PASS if has else STATUS_WARN,
        suggestion="P7 收口时用 sync-memory 补 v1.45.0/v1.45.1 与本轮条目",
        evidence={"has_current": has, "max_version": vers[-1] if vers else None},
    )


@check("D-08", "文档旧事实", ".jspace/WORKSPACE.md 的基线版本已更新", cls=ACCEPTED)
def _d08():
    want = BASE.get("version") or ""
    text = read_text(".jspace/WORKSPACE.md") or ""
    has = want in text
    vers = sorted({v for v, _, _ in find_all_versions(".jspace/WORKSPACE.md")},
                  key=lambda s: tuple(int(x) for x in s.split(".")))
    return dict(
        expected=f"工作区交接档案里出现 `v{want}`（该文件被忽略，属开发记忆）",
        actual=("已包含" if has else f"未包含；最高版本 `v{vers[-1] if vers else '（无）'}`"
                f"（最后同步见文件头 2026-10-31）"),
        status=STATUS_PASS if has else STATUS_WARN,
        suggestion="P0 收口时更新收口档案（Goal/Verified/Open/Next）",
        evidence={"has_current": has, "max_version": vers[-1] if vers else None},
    )


@check("D-09", "文档旧事实", "docs/api-contracts.md 已跟到当前基线（契约不许静默漂移）", cls=ACCEPTED)
def _d09():
    want = BASE.get("version") or ""
    text = read_text("docs/api-contracts.md")
    if text is None:
        return dict(expected="存在且含当前版本", actual="缺失", status=STATUS_WARN,
                    suggestion="补契约文档", evidence={})
    has = want in text
    vers = sorted({v for v, _, _ in find_all_versions("docs/api-contracts.md")
                   if re.match(r"^1\.\d+\.\d+$", v)},
                  key=lambda s: tuple(int(x) for x in s.split(".")))
    age = file_age_days(ROOT / "docs/api-contracts.md")
    return dict(
        expected=f"契约文档内含 `v{want}` 记录（CONTRIBUTING 硬纪律 4：契约不静默变更）",
        actual=(f"未包含；最高版本 `v{vers[-1] if vers else '（无）'}`；文件年龄 "
                f"{age:.0f} 天" if age is not None else "无法判断") if not has else f"已包含 `v{want}`",
        status=STATUS_PASS if has else STATUS_WARN,
        suggestion="P7 收口时补本轮契约变更；或明确其「随版本归档」的维护方式",
        evidence={"has_current": has, "max_version": vers[-1] if vers else None,
                  "age_days": round(age, 1) if age is not None else None},
    )


@check("D-10", "文档旧事实", ".github/workflows/ci.yml 顶部注释不再写「当前本地无 git」")
def _d10():
    hits = find_patterns(".github/workflows/ci.yml", [r"当前本地无 ?git", r"本地无 ?git"])
    return dict(
        expected="CI 注释与事实一致（主仓已有 git，模板已到启用时刻）",
        actual=f"{len(hits)} 处旧注释，样例：" + "; ".join(f"L{l}: {t[:60]}" for _, l, t in hits[:3])
        if hits else "无旧注释",
        status=STATUS_WARN if hits else STATUS_PASS,
        suggestion="随 G-06 ~ G-08 一起改：注释改为「推送到 GitHub 后自动生效」，并打开测试/生成物校验步骤",
        evidence={"hits": [{"line": l, "text": t[:120]} for _, l, t in hits]},
    )


@check("D-11", "文档旧事实", "docs/repo/github-readiness.md 不再是「预备未激活」状态", cls=ACCEPTED)
def _d11():
    hits = find_patterns("docs/repo/github-readiness.md", [r"预备", r"未激活", r"尚未启用"])
    return dict(
        expected="GitHub 就绪文档反映实际状态（或将决策结果写到该文档）",
        actual=f"{len(hits)} 处" + ("（样例：" + "; ".join(f"L{l}" for _, l, _ in hits[:3]) + "）" if hits else ""),
        status=STATUS_WARN if hits else STATUS_PASS,
        suggestion="P4 时把 org/命名/分支策略的最终决策回写此文档",
        evidence={"hits": [{"line": l, "text": t[:120]} for _, l, t in hits]},
    )


# ------------------------------ F. GitHub 就绪 ------------------------------ #

@check("G-01", "GitHub 就绪", "主仓存在 git remote（发布动作存在的第一证据）")
def _g01():
    remote = BASE.get("remote") or ""
    return dict(
        expected="至少一个 remote（origin），且指向目标 org 的仓库",
        actual="无 remote（`git remote -v` 为空）" if not remote else remote.splitlines()[0],
        status=STATUS_FAIL if not remote else STATUS_PASS,
        suggestion="先拍板 org/仓名，再 `git remote add origin ...`（规划 §9.4 / §15-D1）",
        evidence={"remote": remote.splitlines()},
    )


@check("G-02", "GitHub 就绪", "9 个子仓可独立发布（生成物完整；推送时再 init）")
def _g02():
    """口径修正（R48 P7）：主仓内的生成物**不应该**各自带 `.git`。

    嵌套 git 仓会让主仓把它们当"半子模块"（`git add` 记录 gitlink，clone 后是空目录），
    反而是发布陷阱。正确做法：主仓内保持纯目录 + `.generated.json` 溯源，
    推送时用 `publish_dryrun.py` 给出的拓扑序逐仓 `git init/tag/push`。
    所以本项判"生成物完整可发布"，并把"尚未 init"如实记为 WARN 提示。
    """
    repos = sorted((ROOT / "opensource/repos").glob("labs-*"))
    ready, missing = [], []
    for d in repos:
        gen = d / ".generated.json"
        py = d / "pyproject.toml"
        ok = gen.is_file() and py.is_file() and (d / "README.md").is_file()
        (ready if ok else missing).append(d.name)
    has_git = {d.name: (d / ".git").exists() for d in repos}
    n_git = sum(1 for v in has_git.values() if v)
    return dict(
        expected="9/9 仓目录完整（pyproject/README/.generated.json）；推送时按 publish_dryrun 计划 init",
        actual=f"可发布 {len(ready)}/9（缺 {missing[:3] or '无'}）；已 init {n_git}/9（主仓内故意不 init）",
        status=STATUS_PASS if len(ready) == 9 else STATUS_FAIL,
        suggestion=("发布时执行：`python3 opensource/publish_dryrun.py` 按拓扑序逐仓 "
                    "`git init -b main && git add -A && git commit && git tag && git remote add && git push`"),
        evidence={"ready": ready, "missing": missing, "has_git": has_git},
    )


@check("G-03", "GitHub 就绪", "子仓 pyproject 的 Homepage 不含 `<org>` 占位")
def _g03():
    hits = []
    for p in sorted((ROOT / "opensource/repos").glob("labs-*/pyproject.toml")):
        got = first_match(p.relative_to(ROOT), r"Homepage\s*=\s*[\"']([^\"']*)[\"']")
        if got and "<org>" in got[0].group(1):
            hits.append(f"{p.parent.name}（L{got[1]}）")
    return dict(
        expected="9/9 仓 Homepage 指向真实仓库地址",
        actual=f"{len(hits)}/9 仓仍为 `https://github.com/<org>/zjnote` 占位：{hits[:5]}",
        status=STATUS_FAIL if hits else STATUS_PASS,
        suggestion="在 repos.yml 的 meta.homepage 填真实 org 后重跑 build_repos.py",
        evidence={"placeholders": hits},
    )


@check("G-04", "GitHub 就绪", "opensource/repos.yml 的 homepage 不含 `<org>` 占位")
def _g04():
    got = first_match("opensource/repos.yml", r"^\s*homepage:\s*[\"']([^\"']*)[\"']")
    val = got[0].group(1) if got else None
    line = got[1] if got else None
    bad = bool(val and "<org>" in val)
    return dict(
        expected="homepage 为真实地址（它是 9 仓 pyproject 的生成源）",
        actual=f"`{db_none(val)}`（repos.yml:{line}）",
        status=STATUS_FAIL if bad else STATUS_PASS,
        suggestion="改 repos.yml → 重跑 build_repos.py → 9 仓 Homepage 自动跟上",
        evidence={"file": "opensource/repos.yml", "line": line, "homepage": val},
    )


@check("G-05", "GitHub 就绪", "主仓 pyproject.toml 有 [project.urls]（首页/仓库/问题）")
def _g05():
    text = read_text("pyproject.toml") or ""
    has = "[project.urls]" in text
    return dict(
        expected="存在 `[project.urls]`（Homepage / Repository / Issues）",
        actual="缺失（主仓 pyproject 完全没有 urls 段）" if not has else "存在",
        status=STATUS_FAIL if not has else STATUS_PASS,
        suggestion="补 `[project.urls]`；顺带核对 requires-python 与子仓口径（见 X-01）",
        evidence={"has_urls": has},
    )


@check("G-06", "GitHub 就绪", ".github/workflows/ci.yml 跑 pytest")
def _g06():
    text = read_text(".github/workflows/ci.yml") or ""
    has = bool(re.search(r"\bpytest\b", text)) and not all(
        ln.strip().startswith("#") for ln in text.splitlines() if "pytest" in ln)
    return dict(
        expected="CI 包含单元测试步骤（当前只有 compileall + readiness）",
        actual="未包含（现有步骤：compileall + repo_tool readiness）" if not has else "包含",
        status=STATUS_FAIL if not has else STATUS_PASS,
        suggestion="P1/P4：先修好隔离（G-ISOLATE）再开 pytest 步骤，否则 CI 会写用户库",
        evidence={"has_pytest": has},
    )


@check("G-07", "GitHub 就绪", ".github/workflows/ci.yml 校验子仓生成物（build_repos --check）")
def _g07():
    text = read_text(".github/workflows/ci.yml") or ""
    active = [ln for ln in text.splitlines() if "build_repos" in ln and not ln.strip().startswith("#")]
    return dict(
        expected="CI 跑 `python3 opensource/build_repos.py --check`（挡住子仓漂移）",
        actual="未包含" if not active else active[0].strip(),
        status=STATUS_FAIL if not active else STATUS_PASS,
        suggestion="加一步 `--check`；它零第三方依赖，适合放进首个 CI",
        evidence={"lines": active},
    )


@check("G-08", "GitHub 就绪", ".github/workflows/ci.yml 跑子仓独立验收（verify_repos）")
def _g08():
    text = read_text(".github/workflows/ci.yml") or ""
    active = [ln for ln in text.splitlines() if "verify_repos" in ln and not ln.strip().startswith("#")]
    return dict(
        expected="CI 跑 `python3 opensource/verify_repos.py` 或在发布前手动留档（二者至少要有一处）",
        actual="未包含" if not active else active[0].strip(),
        status=STATUS_FAIL if not active else STATUS_PASS,
        suggestion="verify_repos 需要干净 venv，成本较高 → 放发布流水线（tag 触发）而非每次 push",
        evidence={"lines": active},
    )


@check("G-09", "GitHub 就绪", ".github/workflows/ci.yml 已有数据防火墙门（readiness）")
def _g09():
    text = read_text(".github/workflows/ci.yml") or ""
    has = "repo_tool.py readiness" in text
    return dict(
        expected="CI 用 `repo_tool.py readiness` 挡数据泄漏/密钥/超大文件",
        actual="已包含" if has else "未包含",
        status=STATUS_PASS if has else STATUS_FAIL,
        suggestion="保持；后续把 P0-5 本脚本以 `--json` 接入同一 job（FAIL 退出码 1）",
        evidence={"has_readiness": has},
    )


@check("G-10", "GitHub 就绪", "发布流程文档存在（RELEASE-PIPELINE.md）")
def _g10():
    exists = (ROOT / "opensource/RELEASE-PIPELINE.md").is_file()
    return dict(
        expected="`opensource/RELEASE-PIPELINE.md` 存在（含发布前逐条确认）",
        actual="存在" if exists else "缺失",
        status=STATUS_PASS if exists else STATUS_FAIL,
        suggestion="—",
        evidence={"exists": exists},
    )


# ------------------------------ G. 缺失文件 ------------------------------ #

@check("M-01", "缺失文件", "tests/test_round47_graph.py 存在（规划声称有）")
def _m01():
    exists = (ROOT / "tests/test_round47_graph.py").is_file()
    cands = sorted(p.name for p in (ROOT / "tests").glob("test_round47_*.py"))
    return dict(
        expected="规划 §4.12 称第四十七轮新增 `tests/test_round47_graph.py`，应有实际测试文件",
        actual=f"不存在；现有 round47 测试：{cands}" if not exists else "存在",
        status=STATUS_PASS if exists else STATUS_WARN,
        suggestion="二选一收口：补该测试文件（若确有图基线断言），或把规划里的 8 条改为实际 3 条",
        evidence={"exists": exists, "existing": cands},
    )


@check("M-02", "缺失文件", "发布必备文件齐全（LICENSE / NOTICE / SECURITY / README）")
def _m02():
    need = ["LICENSE", "NOTICE", "SECURITY.md", "README.md", "pyproject.toml"]
    missing = [n for n in need if not (ROOT / n).is_file()]
    return dict(
        expected="LICENSE / NOTICE / SECURITY.md / README.md / pyproject.toml 全部存在",
        actual=f"缺失：{missing}" if missing else "全部存在",
        status=STATUS_PASS if not missing else STATUS_FAIL,
        suggestion="发布前补齐（NOTICE 由 build_repos 生成子仓版）",
        evidence={"missing": missing},
    )


@check("M-03", "缺失文件", "docs/api-contracts.md 存在（契约真源）")
def _m03():
    p = ROOT / "docs/api-contracts.md"
    exists = p.is_file()
    age = file_age_days(p)
    return dict(
        expected="存在（契约文档是 CONTRIBUTING 硬纪律 4 的载体）",
        actual=f"存在，{age:.0f} 天未改（{datetime.fromtimestamp(p.stat().st_mtime).date()}）"
        if exists and age is not None else ("存在" if exists else "缺失"),
        status=STATUS_PASS if exists else STATUS_FAIL,
        suggestion="随本轮契约变更更新（见 D-09）",
        evidence={"exists": exists, "age_days": round(age, 1) if age is not None else None},
    )


# ----------------------------- H. 数据防火墙 ----------------------------- #

def _tracked_names() -> list[str]:
    code, out, _ = run(["git", "ls-files", "-z"])
    return [n for n in out.split("\0") if n] if code == 0 else []


@check("F-01", "数据防火墙", "git 跟踪文件不含语料/派生目录（papers/ data/ new/ index/ bib/ archive/）")
def _f01():
    names = _tracked_names()
    dirs = ("papers", "new", "data", "index", "bib", "archive")
    bad = [n for n in names if n.split("/", 1)[0] in dirs]
    return dict(
        expected="0 命中（数据防火墙：换台机器 clone 只拿到产品面）",
        actual=f"{len(bad)} 命中：{bad[:5]}" if bad else "0 命中",
        status=STATUS_FAIL if bad else STATUS_PASS,
        suggestion="`git rm --cached` + 补 .gitignore；这是发布红线",
        evidence={"hits": bad[:20], "tracked_total": len(names)},
    )


@check("F-02", "数据防火墙", "git 跟踪文件不含密钥/本地配置（.env / secrets.json / zjnote.json）")
def _f02():
    names = _tracked_names()
    bad = [n for n in names if n in (".env", "secrets.json", "zjnote.json")]
    return dict(
        expected="0 命中（.env.example 允许）",
        actual=f"{len(bad)} 命中：{bad}" if bad else "0 命中（仅 .env.example 在库，符合预期）",
        status=STATUS_FAIL if bad else STATUS_PASS,
        suggestion="立即 `git rm --cached` 并轮换密钥；secrets.json 已在 .gitignore",
        evidence={"hits": bad},
    )


@check("F-03", "数据防火墙", "git 跟踪文件不含 PDF / zip / sqlite 等二进制大件")
def _f03():
    names = _tracked_names()
    # v1.51.0：用户明确要求的 3 篇 demo 论文 PDF 是发布资产（有 PAPERS-NOTICE/许可说明），
    # 不作为“开发语料”拦截；其余 PDF 仍严格禁止。
    bad = [n for n in names
           if re.search(r"\.(pdf|zip|sqlite|sqlite3|db|png|jpg|jpeg)$", n, re.I)
           and not n.startswith("opensource/offline/demo/papers/")
           # v1.52.0：demo 阅读器 sidecar 的 PNG（图卡裁图/渲染缓存）是产品演示资产；
           # 由 sidecar-manifest 逐文件 sha 校验，不作为开发语料拦截。
           and not n.startswith("opensource/offline/demo/data/figures/")
           and not n.startswith("opensource/offline/demo/data/render/")
           # v1.54.0：README 主页 demo 截图/GIF/OG（docs/assets/）经只读视觉 QA 评审：
           # 仅内置 demo 公开论文、无个人数据/密钥/路径；属产品发布资产，单独评审后放行。
           and not n.startswith("docs/assets/")]
    return dict(
        expected="0 命中（图片若属产品资源需单独评审）",
        actual=f"{len(bad)} 命中：{bad[:5]}" if bad else "0 命中",
        status=STATUS_FAIL if bad else STATUS_PASS,
        suggestion="改走 release 资产或运行时生成",
        evidence={"hits": bad[:20]},
    )


@check("F-04", "数据防火墙", "README/CONTRIBUTING 明写数据防火墙判据（机制可被新贡献者执行）")
def _f04():
    text = (read_text("CONTRIBUTING.md") or "") + (read_text("README.md") or "")
    has = "数据防火墙" in text or "clone 后缺了它就跑不起来" in text
    return dict(
        expected="文档里有明确判据（不是「看情况」）",
        actual="已写明" if has else "未写明",
        status=STATUS_PASS if has else STATUS_WARN,
        suggestion="保持；补充「派生数据必须可重建」的验证命令",
        evidence={"has": has},
    )


# ----------------------------- I. 契约一致性 ----------------------------- #

@check("X-01", "契约一致性", "repos.yml python_requires 与主仓 pyproject requires-python 一致")
def _x01():
    got = first_match("opensource/repos.yml", r"python_requires:\s*[\"']([^\"']+)[\"']")
    sub = got[0].group(1) if got else None
    line = got[1] if got else None
    got2 = first_match("pyproject.toml", r"requires-python\s*=\s*[\"']([^\"']+)[\"']")
    root_req = got2[0].group(1) if got2 else None
    return dict(
        expected="子仓与主仓声明同名 Python 下限",
        actual=f"repos.yml `{db_none(sub)}`（L{line}） vs 主仓 pyproject `{db_none(root_req)}`",
        status=STATUS_PASS if sub and sub == root_req else STATUS_FAIL,
        suggestion="统一口径（建议都以主仓 pyproject 为准，改 repos.yml 后重跑生成器）",
        evidence={"repos_yml": sub, "root": root_req},
    )


@check("X-02", "契约一致性", "L1-B：主仓 pyproject 声明 PyMuPDF（AGPL）且许可为 AGPL-3.0-or-later")
def _x02():
    hits = _comment_free_hits("pyproject.toml", [r"(?i)pymupdf", r"(?i)\bfitz\b"])
    ptxt = read_text(Path("pyproject.toml")) or ""
    lic_ok = bool(re.search(r'license\s*=\s*(?:\{\s*text\s*=\s*)?"AGPL-3\.0-or-later"', ptxt))
    ok = bool(hits) and lic_ok
    return dict(
        expected="L1-B：核心依赖含 PyMuPDF；license=AGPL-3.0-or-later；LICENSE-AGPL 随仓",
        actual=f"依赖命中 {len(hits)} 处；license AGPL={lic_ok}",
        status=STATUS_PASS if ok else STATUS_FAIL,
        suggestion="保持 L1-B 口径；若改回 MIT-only，必须同时移除 PyMuPDF 并重新过许可评审",
        evidence={"hits": [{"line": l, "text": t[:120]} for l, t in hits], "license_agpl": lic_ok},
    )


@check("X-03", "契约一致性", "L1-B：requirements.txt 含 PyMuPDF（与 pyproject/离线包一致）")
def _x03():
    hits = _comment_free_hits("requirements.txt", [r"(?i)pymupdf", r"(?i)^fitz\b"])
    return dict(
        expected="L1-B：requirements.txt 含 PyMuPDF（组合分发 AGPL-3.0-or-later）",
        actual=f"依赖行命中 {len(hits)} 处" if hits else "依赖行无 PyMuPDF（与 L1-B 不一致）",
        status=STATUS_PASS if hits else STATUS_FAIL,
        suggestion="保持与 pyproject / requirements-offline / licenses 一致",
        evidence={"hits": [{"line": l, "text": t[:120]} for l, t in hits]},
    )


# --------------------------------------------------------------------------- #
# 执行 + 汇总
# --------------------------------------------------------------------------- #

def run_checks() -> list[dict]:
    results = []
    for spec in CHECKS:
        try:
            r = spec["fn"]()
        except Exception as exc:  # noqa: BLE001 - 单项异常不许拖垮整份审计
            r = dict(expected="检查项可执行", actual=f"执行异常 {type(exc).__name__}: {exc}",
                     status=STATUS_FAIL if spec["cls"] == MUST_FIX else STATUS_WARN,
                     suggestion="修脚本或补数据后复跑", evidence={})
        r.setdefault("suggestion", "—")
        r.setdefault("evidence", {})
        results.append({
            "id": spec["id"], "group": spec["group"], "title": spec["title"],
            "class": spec["cls"], "expected": r["expected"], "actual": r["actual"],
            "status": r["status"], "suggestion": r["suggestion"], "evidence": r["evidence"],
        })
    return results


def summarize(results: list[dict]) -> dict:
    by_status = {STATUS_PASS: 0, STATUS_WARN: 0, STATUS_FAIL: 0}
    for r in results:
        by_status[r["status"]] = by_status.get(r["status"], 0) + 1
    fails = [r for r in results if r["status"] == STATUS_FAIL]
    warns = [r for r in results if r["status"] == STATUS_WARN]
    accepted = [r for r in results if r["class"] == ACCEPTED]
    groups: dict[str, dict] = {}
    for r in results:
        g = groups.setdefault(r["group"], {STATUS_PASS: 0, STATUS_WARN: 0, STATUS_FAIL: 0})
        g[r["status"]] += 1
    return {
        "total": len(results),
        "pass": by_status[STATUS_PASS],
        "warn": by_status[STATUS_WARN],
        "fail": by_status[STATUS_FAIL],
        "must_fix_fail": len([r for r in fails if r["class"] == MUST_FIX]),
        "must_fix_warn": len([r for r in warns if r["class"] == MUST_FIX]),
        "accepted": len(accepted),
        "exit_code": 1 if fails else 0,
        "by_group": groups,
        "fail_ids": [r["id"] for r in fails],
        "warn_ids": [r["id"] for r in warns],
    }


def build_result(results: list[dict]) -> dict:
    summary = summarize(results)
    return {
        "schema": SCHEMA,
        "tool": "scripts/r48_release_audit.py",
        "generated_at": BASE.get("now"),
        "root": str(ROOT),
        "baseline": {
            "version": BASE.get("version"),
            "tag": BASE.get("tag"),
            "tag_commit": BASE.get("tag_commit"),
            "head": BASE.get("head"),
            "head_is_tag": BASE.get("head_is_tag"),
            "head_tags": BASE.get("head_tags"),
            "branch": BASE.get("branch"),
            "remote": BASE.get("remote"),
            "offline_zip": {k: BASE["offline_zip"].get(k) for k in
                            ("path", "exists", "entries", "version", "package_version")},
            "tracked_files": len(_tracked_names()),
        },
        "summary": summary,
        "checks": results,
    }


# --------------------------------------------------------------------------- #
# 人类可读输出
# --------------------------------------------------------------------------- #

def print_human(result: dict, verbose: bool = False) -> None:
    base = result["baseline"]
    s = result["summary"]
    print("=" * 78)
    print("zjnote 发布面审计（P0-5 / 第四十八轮）")
    print("=" * 78)
    print(f"基线：版本 {base['version']}  tag {base['tag']} @ {short(base['tag_commit'])}"
          f"  HEAD {short(base['head'])}（{'= tag' if base['head_is_tag'] else '≠ tag'}，"
          f"branch {base['branch']}）")
    print(f"离线包：{base['offline_zip']['path']}（VERSION {base['offline_zip']['version']}）")
    print(f"检查项 {s['total']}：PASS {s['pass']} / WARN {s['warn']} / FAIL {s['fail']}"
          f"  ⇒ 退出码 {s['exit_code']}"
          + ("（发布阻断）" if s["exit_code"] else "（无发布阻断）"))
    if s["fail"]:
        print("\n❌ FAIL（发布阻断，必须修）")
        for r in result["checks"]:
            if r["status"] != STATUS_FAIL:
                continue
            print(f"  {r['id']} [{r['group']}] {r['title']}")
            print(f"       期望: {r['expected']}")
            print(f"       实际: {r['actual']}")
            print(f"       建议: {r['suggestion']}")
    if s["warn"]:
        print("\n⚠️ WARN（发布前应收口 / 可接受项）")
        for r in result["checks"]:
            if r["status"] != STATUS_WARN:
                continue
            tag = "（可接受）" if r["class"] == ACCEPTED else ""
            print(f"  {r['id']} [{r['group']}] {r['title']}{tag}")
            print(f"       期望: {r['expected']}")
            print(f"       实际: {r['actual']}")
            print(f"       建议: {r['suggestion']}")
    passes = [r["id"] for r in result["checks"] if r["status"] == STATUS_PASS]
    print(f"\n✅ PASS {len(passes)} 项：{', '.join(passes) if passes else '—'}")
    print(f"\n产物：.work/r48/evidence/p0-5-release-audit.json / opensource/audit/r48-release-audit.md")
    if verbose:
        print("\n分组统计：")
        for g, c in s["by_group"].items():
            print(f"  {g}: PASS {c[STATUS_PASS]} / WARN {c[STATUS_WARN]} / FAIL {c[STATUS_FAIL]}")


# --------------------------------------------------------------------------- #
# Markdown 报告
# --------------------------------------------------------------------------- #

def md_cell(value) -> str:
    s = str(value).replace("|", "\\|")
    s = s.replace("<", "&lt;").replace(">", "&gt;")
    return s.replace("\n", "<br>")


def render_markdown(result: dict) -> str:
    base = result["baseline"]
    s = result["summary"]
    checks = result["checks"]
    lines: list[str] = []
    add = lines.append

    add("# 第四十八轮 P0-5 · 发布面审计报告（P0 基线）")
    add("")
    add(f"> 本报告由 `scripts/r48_release_audit.py` 自动生成（**只读审计，不修改任何被审计文件**）。")
    add(f"> 生成时间：`{result['generated_at']}`；工作区：`{result['root']}`；")
    add(f"> 机读结果：`.work/r48/evidence/p0-5-release-audit.json`（schema `{result['schema']}`）。")
    add("")
    verdict = ("**发布面被阻断**：存在 FAIL 项，修完前不得进入 P4 开源发布。"
               if s["exit_code"] else "**发布面无阻断项**（WARN 项仍需收口）。")
    add("## 0. 结论")
    add("")
    add(f"- 检查项 **{s['total']}** 项：✅ PASS **{s['pass']}** / ⚠️ WARN **{s['warn']}** / ❌ FAIL **{s['fail']}**")
    add(f"- 其中必须修：FAIL **{s['must_fix_fail']}** 项、WARN **{s['must_fix_warn']}** 项；"
        f"可接受（历史开发记录/开发残留）**{s['accepted']}** 项（其中 PASS "
        f"{len([r for r in checks if r['class'] == ACCEPTED and r['status'] == STATUS_PASS])} 项）")
    add(f"- 退出码：`{s['exit_code']}`（任一 FAIL ⇒ 1，可直接接 CI）")
    add(f"- {verdict}")
    add("")

    add("## 1. P0 阶段基线状态")
    add("")
    add("| 基线项 | 值 | 说明 |")
    add("|---|---|---|")
    add(f"| 主版本（代码真源） | `{base['version']}` | `zjnote/__init__.py` 的 `__version__` |")
    add(f"| 发布 tag | `{base['tag']}` @ `{short(base['tag_commit'], 40)}` | `git rev-list -n1 {base['tag']}` |")
    add(f"| HEAD | `{short(base['head'])}`（{'等于 tag' if base['head_is_tag'] else '不等于 tag'}） | "
        f"`git rev-parse HEAD`；分支 `{base['branch']}` |")
    add(f"| 离线包 | `{base['offline_zip']['path']}` | VERSION `{base['offline_zip']['version']}`，"
        f"{base['offline_zip']['entries']} 个条目 |")
    add(f"| git remote | {'无' if not base['remote'] else base['remote'].splitlines()[0]} | 发布动作尚不存在 |")
    add(f"| 跟踪文件数 | {base['tracked_files']} | `git ls-files` |")

    by_id = {c["id"]: c for c in checks}

    def actual_of(cid: str) -> str:
        c = by_id.get(cid)
        return md_cell(c["actual"]) if c else "—"

    add(f"| 9 子仓快照 | {md_cell(by_id.get('V-07', {}).get('actual', '—'))} | "
        f"{md_cell(by_id.get('T-01', {}).get('actual', '—'))} |")
    add(f"| 证据链（子仓验收 / 依赖矩阵） | {actual_of('E-01')} | {actual_of('E-04')} |")
    add(f"| 冻结证据 | {actual_of('V-06')} | `docs/freeze/` 是版本链资产（含 267 个历史文件） |")
    add(f"| CI 门 | {actual_of('G-09')}；pytest / 生成物校验未加 | 见 G-06 / G-07 / G-08 |")
    add(f"| 工作树 | {actual_of('T-05')} | 基线冻结要求干净树（P0 阶段并行任务在写文件） |")
    add("")
    add(f"> **P0 阶段基线结论**：代码基线已冻结在 `{base['tag']}`（commit `{short(base['tag_commit'])}`，"
        f"HEAD {'一致' if base['head_is_tag'] else '不一致'}），离线包版本一致；"
        "但**冻结产物未入库、证据链仍停在上一版/上一轮、文档版本三处漂移、GitHub 侧零动作**，"
        "即「代码面就绪、发布面未就绪」。下表按「发布阻断 / 待收口 / 可接受」三层给出全部证据。")
    add("")

    def _exists(rel: str) -> str:
        return "存在" if (ROOT / rel).is_file() else "缺失"

    freeze_md = f"docs/freeze/v{base['version']}-freeze.md"
    freeze_tsv = f"docs/freeze/v{base['version']}-manifest.tsv"
    add("**P0 阶段其它交付物的现场状态**（只做存在性记录，不参与 PASS/FAIL 判定）：")
    add("")
    add("| P0 任务 | 交付物 | 现场状态 |")
    add("|---|---|---|")
    add(f"| P0-1 冻结基线 | `{freeze_md}` + `{freeze_tsv}` | "
        f"{_exists(freeze_md)} / {_exists(freeze_tsv)}（见 V-06：未入库） |")
    add(f"| P0-2 G2 快照可复现 | `tests/golden/round47/MANIFEST.json` | "
        f"{_exists('tests/golden/round47/MANIFEST.json')}（旧 commit，见 E-05） |")
    add(f"| P0-3 全门基线 | `data/qa/` 留档 | 不在本审计的只读范围（需跑门禁，见 P0-3 报告） |")
    add(f"| P0-4 性能基线 | `data/perf/r48-baseline.json` | {_exists('data/perf/r48-baseline.json')} |")
    add(f"| P0-5 发布面审计 | `scripts/r48_release_audit.py` + 本报告 + JSON 证据 | 存在（本文件） |")
    add(f"| P0-6 隔离审计 | `scripts/r48_isolate_probe.py` | {_exists('scripts/r48_isolate_probe.py')} |")
    add("")

    def section(title: str, items: list[dict], state_note: str):
        add(f"## {title}")
        add("")
        if not items:
            add(f"（{state_note}：无）")
            add("")
            return
        add("| ID | 分组 | 检查项 | 期望 | 实际 | 状态 | 修复建议 |")
        add("|---|---|---|---|---|---|---|")
        for r in items:
            add(f"| {r['id']} | {r['group']} | {md_cell(r['title'])} | {md_cell(r['expected'])} | "
                f"{md_cell(r['actual'])} | {ICON[r['status']]} {r['status']} | {md_cell(r['suggestion'])} |")
        add("")

    fails = [r for r in checks if r["status"] == STATUS_FAIL]
    warns_must = [r for r in checks if r["status"] == STATUS_WARN and r["class"] == MUST_FIX]
    accepted = [r for r in checks if r["class"] == ACCEPTED]
    passed = [r for r in checks if r["status"] == STATUS_PASS and r["class"] == MUST_FIX]

    section("2. ❌ 必须修 · 发布阻断（FAIL，退出码 1）", fails,
            "发布阻断层已清空")
    section("3. ⚠️ 必须修 · 发布前应收口（WARN，不阻断退出码）", warns_must,
            "无待收口项")

    add("## 4. ✅ 可接受（历史开发记录 / 开发残留，登记备查）")
    add("")
    if accepted:
        add("| ID | 检查项 | 实际情况 | 状态 | 处置口径 |")
        add("|---|---|---|---|---|")
        for r in accepted:
            note = r["suggestion"] if r["status"] != STATUS_PASS else "—"
            add(f"| {r['id']} | {md_cell(r['title'])} | {md_cell(r['actual'])} | "
                f"{ICON[r['status']]} {r['status']} | {md_cell(note)} |")
        add("")
        add("> 口径：这些项**不是发布阻断**——`memory/`、`.jspace/`、`.work/` 均被 `.gitignore` 忽略，"
            "不随产品发布；历史冻结记录（`docs/freeze/` 267 个文件）是版本链资产，保留。")
    else:
        add("（无）")
    add("")

    add(f"## 5. ✅ 必须修口径通过项（{len(passed)} 项；可接受项的通过情况见 §4）")
    add("")
    add("| ID | 分组 | 检查项 | 实际 |")
    add("|---|---|---|---|")
    for r in passed:
        add(f"| {r['id']} | {r['group']} | {md_cell(r['title'])} | {md_cell(r['actual'])} |")
    add("")

    add("## 6. 复跑与接入 CI")
    add("")
    add("```bash")
    add("# 人类可读摘要 + 落盘 JSON/MD（默认）")
    add("python3 scripts/r48_release_audit.py")
    add("")
    add("# 机读 JSON 到 stdout（管道给 CI / jq）")
    add("python3 scripts/r48_release_audit.py --json")
    add("")
    add("# 只审不写（不产生任何文件）")
    add("python3 scripts/r48_release_audit.py --no-write")
    add("")
    add("# CI 里当门禁：FAIL 直接退出 1")
    add("python3 scripts/r48_release_audit.py --json > r48-audit.json || exit 1")
    add("```")
    add("")
    add("## 7. 审计边界（诚实声明）")
    add("")
    add("- **只读**：脚本不修改任何被审计文件；只写 `.work/r48/evidence/p0-5-release-audit.json` "
        "与 `opensource/audit/r48-release-audit.md`。")
    add("- **不联网、不跑 pytest、不装依赖**：验证的是「发布面事实一致性」，不是功能正确性；"
        "单元测试/门禁结果见 P0-3 与 P1 报告。")
    add("- **版本基线取自 `zjnote/__init__.py`**：本脚本可在后续轮次直接复跑（改版本号即跟随），"
        "不写死 v1.45.1。")
    add("- **离线包**默认取 `/mnt/e/zjnote-v*-offline.zip` 中最新一个，可用 `--offline-zip` 指定。")
    add("- **点快照**：报告是生成时刻的现场快照。P0 阶段其它任务在共享工作区并行写入"
        "（如 P0-2 改 `scripts/round47_snapshot.py` 与 `tests/golden/round47/*`），"
        "因此 T-05 等工作树类检查会随并行进度翻转——以复跑结果为准。")
    add("")
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# main
# --------------------------------------------------------------------------- #

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="第四十八轮 P0-5 发布面审计（只读，纯标准库）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="退出码：0=无 FAIL / 1=存在 FAIL（发布阻断）/ 2=脚本异常")
    ap.add_argument("--json", action="store_true", help="把机读 JSON 打到 stdout（产物仍落盘）")
    ap.add_argument("--json-out", default=JSON_OUT_DEFAULT, help=f"机读产物路径（默认 {JSON_OUT_DEFAULT}）")
    ap.add_argument("--report", default=REPORT_DEFAULT, help=f"Markdown 报告路径（默认 {REPORT_DEFAULT}）")
    ap.add_argument("--no-write", action="store_true", help="不落盘（只打印）")
    ap.add_argument("--offline-zip", default=None, help="离线包路径（默认 /mnt/e 下最新）")
    ap.add_argument("--verbose", action="store_true", help="人类可读模式追加分组统计")
    args = ap.parse_args(argv)

    try:
        BASE.update(collect_baseline(args.offline_zip))
        results = run_checks()
        result = build_result(results)
    except Exception as exc:  # noqa: BLE001
        print(f"[r48_release_audit] 脚本自身异常：{type(exc).__name__}: {exc}", file=sys.stderr)
        return 2

    if not args.no_write:
        out_json = ROOT / args.json_out
        out_json.parent.mkdir(parents=True, exist_ok=True)
        out_json.write_text(json.dumps(result, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        out_md = ROOT / args.report
        out_md.parent.mkdir(parents=True, exist_ok=True)
        out_md.write_text(render_markdown(result), encoding="utf-8")

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=1))
    else:
        print_human(result, verbose=args.verbose)

    return int(result["summary"]["exit_code"])


if __name__ == "__main__":
    sys.exit(main())
