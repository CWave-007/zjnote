#!/usr/bin/env python3
"""P4-E · 发布 dry-run：主仓 + 9 子仓的发布就绪检查与拓扑序发布计划（只读，不 touch 远端）。

这个脚本只回答两个问题：

1. **现在能不能发？** —— 按"发布阻断项"逐条判定（版本统一 / 冻结产物 / 工作树 / tag /
   remote / 子仓元数据 / 子仓 .git / 生成物可追溯 / 三项子进程门）。
2. **如果能发，按什么顺序发、发什么命令？** —— 按 `.generated.json` 的**声明 deps** 做拓扑排序，
   每个仓打印将执行的 `git init/add/commit/tag/remote/push` 命令。**只打印，不执行**。

设计约束（硬性）：

* 纯标准库、零第三方依赖；**只读**：不写远端、不跑任何 git 写命令（只跑 `git status/rev-parse/tag/remote`）；
* 不联网；`--execute` 参数存在，但**永远拒绝执行**（git 写操作必须由发布人逐条人工确认后执行）；
* 子进程只跑三项**只读门**：`python3 -m zjnote qa release`、`scripts/r48_release_audit.py`、
  `opensource/build_repos.py --check`。**不跑** `qa tasks` / pytest / 快照 / 真库写操作。

退出码：``0`` = 可发布（无阻断）/ ``1`` = 有阻断项 / ``2`` = 脚本自身错误或拒绝执行。

用法::

    python3 opensource/publish_dryrun.py                    # 人读摘要 + 落盘 JSON/MD 证据
    python3 opensource/publish_dryrun.py --json             # 机读 JSON 打到 stdout
    python3 opensource/publish_dryrun.py --allow-dirty      # 开发期：dirty 降级为 WARN（其余阻断仍生效）
    python3 opensource/publish_dryrun.py --skip-subprocess  # 跳三项子进程门（约省 60 s）
    python3 opensource/publish_dryrun.py --release-version v1.46.0
    python3 opensource/publish_dryrun.py --execute          # 永远拒绝（见 §退出码）

产物（默认）：``.work/r48/evidence/p4-publish-dryrun.json`` + ``.work/r48/evidence/p4-publish-dryrun.md``。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

# --------------------------------------------------------------------------- #
# 常量
# --------------------------------------------------------------------------- #

ROOT = Path(os.environ.get("ZJNOTE_ROOT") or Path(__file__).resolve().parents[1])
REPOS_DIR = ROOT / "opensource" / "repos"
JSON_OUT_DEFAULT = ".work/r48/evidence/p4-publish-dryrun.json"
REPORT_OUT_DEFAULT = ".work/r48/evidence/p4-publish-dryrun.md"
SCHEMA = "p4-publish-dryrun/1"

DEFAULT_ORG = "CWave-007"
MAIN_REPO_NAME = "zjnote"
SUBERO_DIR_PREFIX = "labs-"

STATUS_PASS, STATUS_WARN, STATUS_FAIL = "PASS", "WARN", "FAIL"
ICON = {STATUS_PASS: "✅", STATUS_WARN: "⚠️", STATUS_FAIL: "❌"}

# 子仓必备文件（缺一即阻断：独立仓库没有这些就不是可发布产物）
REPO_REQUIRED_FILES = ("LICENSE", "NOTICE", "README.md", "tests/test_contract.py")

SUBPROC_TIMEOUT = 300


# --------------------------------------------------------------------------- #
# 基础工具
# --------------------------------------------------------------------------- #

def run(cmd: list[str], cwd: Path | None = None, env: dict | None = None,
        timeout: int = 60) -> tuple[int, str, str]:
    """跑一个**只读**子进程；失败不抛异常，返回 (rc, stdout, stderr)。"""
    try:
        p = subprocess.run(cmd, cwd=str(cwd or ROOT), capture_output=True, text=True,
                           timeout=timeout, env=env)
        return p.returncode, p.stdout, p.stderr
    except FileNotFoundError as e:
        return 127, "", f"命令不存在：{e}"
    except subprocess.TimeoutExpired:
        return 124, "", f"超时（{timeout}s）"
    except OSError as e:                                    # pragma: no cover
        return 126, "", f"执行失败：{e}"


def git(*args: str, cwd: Path | None = None) -> tuple[int, str, str]:
    """只跑只读 git 命令（本脚本调用点全部只读；写命令只进计划文本）。"""
    return run(["git", *args], cwd=cwd, timeout=60)


def read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def parse_version(text: str) -> str | None:
    """从 `__version__ = "1.2.3"` 取版本号。"""
    m = re.search(r'^__version__\s*=\s*["\']([0-9]+\.[0-9]+\.[0-9]+)["\']', text, re.M)
    if m:
        return m.group(1)
    m = re.search(r'__version__\s*=\s*["\']([0-9]+\.[0-9]+\.[0-9]+)["\']', text)
    return m.group(1) if m else None


def bump_patch(version: str) -> str:
    parts = [int(x) for x in version.split(".")[:3]] + [0, 0, 0]
    return f"{parts[0]}.{parts[1]}.{parts[2] + 1}"


def short(commit: str) -> str:
    return commit[:8] if commit else "?"


def check(cid: str, group: str, title: str, status: str, expected: str,
          actual: str, fix: str = "") -> dict:
    return {"id": cid, "group": group, "title": title, "status": status,
            "expected": expected, "actual": actual, "fix": fix}


# --------------------------------------------------------------------------- #
# 读取主仓基线（版本真源 / pyproject / README / CHANGELOG / git 状态）
# --------------------------------------------------------------------------- #

def load_version_source() -> tuple[str | None, str]:
    path = ROOT / "zjnote" / "__init__.py"
    text = read_text(path)
    v = parse_version(text)
    return v, f"zjnote/__init__.py（{'解析成功' if v else '未解析到 __version__'}）"


def load_pyproject() -> dict:
    path = ROOT / "pyproject.toml"
    text = read_text(path)
    out: dict = {"path": "pyproject.toml", "exists": path.is_file(),
                 "version": None, "requires_python": None,
                 "has_project_urls": False, "urls": {}}
    try:
        import tomllib
        data = tomllib.loads(text)
        proj = data.get("project", {}) or {}
        out["version"] = proj.get("version")
        out["requires_python"] = proj.get("requires-python")
        urls = proj.get("urls") or {}
        out["urls"] = dict(urls)
        out["has_project_urls"] = bool(urls)
    except Exception:                                        # noqa: BLE001 - tomllib 缺失/解析失败走正则
        m = re.search(r'^version\s*=\s*"([^"]+)"', text, re.M)
        out["version"] = m.group(1) if m else None
        m = re.search(r'^requires-python\s*=\s*"([^"]+)"', text, re.M)
        out["requires_python"] = m.group(1) if m else None
        out["has_project_urls"] = "[project.urls]" in text
    return out


def load_readme_version() -> dict:
    """README 顶部版本块：真源声明 + 开发线。"""
    text = read_text(ROOT / "README.md")
    head = "\n".join(text.splitlines()[:40])
    dev = None
    m = re.search(r"当前开发线为\s*\**v?(\d+\.\d+)\.x", head)
    if m:
        dev = m.group(1)
    pinned = None
    m2 = re.search(r"版本\**\s*[:：].*?\bv(\d+\.\d+\.\d+)\b", head)
    if m2:
        pinned = m2.group(1)
    return {"dev_line": dev, "pinned": pinned,
            "truth_source_stated": "__version__" in head and "真源" in head,
            "head": head}


def load_changelog_first() -> dict:
    text = read_text(ROOT / "CHANGELOG.md")
    first_entry = None
    first_line = 0
    for i, line in enumerate(text.splitlines(), 1):
        m = re.match(r"^## (v[0-9]+\.[0-9]+(?:\.[0-9]+|\.x))\b", line)
        if m:
            first_entry, first_line = m.group(1), i
            break
    has_concrete = {}
    for m in re.finditer(r"^## (v[0-9]+\.[0-9]+\.[0-9]+)\b", text, re.M):
        has_concrete.setdefault(m.group(1), text[:m.start()].count("\n") + 1)
    return {"first": first_entry, "first_line": first_line,
            "entries": sorted(has_concrete.keys()), "line_map": has_concrete}


def git_state() -> dict:
    st = {"head": "", "branch": "", "tags_at_head": [], "tag_commits": {},
          "remotes": [], "dirty": {"tracked": 0, "untracked": 0, "total": 0, "sample": []},
          "is_repo": (ROOT / ".git").exists()}
    rc, out, _ = git("rev-parse", "HEAD")
    if rc == 0:
        st["head"] = out.strip()
    rc, out, _ = git("branch", "--show-current")
    if rc == 0:
        st["branch"] = out.strip()
    rc, out, _ = git("tag", "--points-at", "HEAD")
    if rc == 0:
        st["tags_at_head"] = [t for t in out.split() if t]
    rc, out, _ = git("remote", "-v")
    if rc == 0:
        st["remotes"] = [ln for ln in out.splitlines() if ln.strip()]
    rc, out, _ = git("status", "--porcelain")
    if rc == 0:
        lines = [ln for ln in out.splitlines() if ln.strip()]
        tracked = [ln for ln in lines if not ln.startswith("??")]
        untracked = [ln for ln in lines if ln.startswith("??")]
        st["dirty"] = {"tracked": len(tracked), "untracked": len(untracked),
                       "total": len(lines), "sample": lines[:12]}
    return st


def tag_commit(tag: str) -> str:
    rc, out, _ = git("rev-list", "-n1", tag)
    return out.strip() if rc == 0 else ""


# --------------------------------------------------------------------------- #
# 主仓检查
# --------------------------------------------------------------------------- #

def determine_release_version(version_source: str | None, readme: dict,
                              changelog: dict, override: str | None) -> tuple[str, str]:
    """返回 (发布版本, 判定依据说明)。开发线 vX.Y.x 优先（发布时统一升号到 vX.Y.0）。"""
    if override:
        return override.lstrip("v"), "命令行 --release-version 指定"
    dev = readme.get("dev_line")
    if dev:
        return f"{dev}.0", f"README 开发线 v{dev}.x → 发布版本 v{dev}.0（发布时统一升号）"
    if version_source:
        return version_source, "无开发线标注，沿用 __version__"
    first = (changelog.get("first") or "").lstrip("v")
    if re.fullmatch(r"\d+\.\d+\.x", first):
        return f"{first[:-2]}.0", "无 __version__，用 CHANGELOG 开发线"
    return "0.0.0", "无法判定（真源缺失）"


def check_main(version_source: str | None, release_version: str, pyproject: dict,
               readme: dict, changelog: dict, gitst: dict,
               allow_dirty: bool) -> tuple[list[dict], list[dict]]:
    """主仓检查。返回 (checks, blockers)；blockers 为 blocking=True 的子集。"""
    checks: list[dict] = []

    # M-01 版本真源
    checks.append(check(
        "M-01", "主仓·版本", "版本真源可解析（zjnote/__init__.py）",
        STATUS_PASS if version_source else STATUS_FAIL,
        "`zjnote/__init__.py` 的 `__version__` 可解析", f"`{version_source}`",
        "" if version_source else "补 `__version__ = \"X.Y.Z\"`（版本只在这里定义一次）"))

    # M-02 pyproject 与真源同号
    pv = pyproject.get("version")
    checks.append(check(
        "M-02", "主仓·版本", "pyproject.toml version == 版本真源",
        STATUS_PASS if (pv and pv == version_source) else STATUS_FAIL,
        f"`{version_source}`（pip 元数据用这个）", f"`{pv}`（pyproject.toml）",
        "" if pv == version_source else
        f"改 pyproject.toml 的 version 为 `{version_source}`（否则 pip install 出来是旧版本）"))

    # M-03 发布版本是否已统一（本次发布目标 vs 版本真源）
    unified = (version_source == release_version)
    checks.append(check(
        "M-03", "主仓·版本", "版本已统一（发布目标 == 版本真源）",
        STATUS_PASS if unified else STATUS_FAIL,
        f"发布目标 `v{release_version}` == `__version__`",
        f"发布目标 `v{release_version}`，`__version__` = `{version_source}`"
        f"，pyproject = `{pv}`",
        "" if unified else
        f"发布前统一升号：改 `zjnote/__init__.py` 为 `{release_version}`、"
        f"pyproject.toml 同号 → 重跑 `python3 opensource/build_repos.py`"))

    # M-04 README 版本块
    dev = readme.get("dev_line")
    rel_minor = ".".join(release_version.split(".")[:2])
    readme_ok = bool(readme.get("truth_source_stated")) and (dev == rel_minor)
    if not readme_ok and readme.get("pinned"):
        readme_ok = readme["pinned"] == release_version or readme["pinned"] == version_source
    checks.append(check(
        "M-04", "主仓·版本", "README 版本块口径正确（真源声明 + 发布线）",
        STATUS_PASS if readme_ok else STATUS_FAIL,
        f"以 `__version__` 为唯一真源 + 当前开发线 `v{rel_minor}.x`（或直接写 `v{release_version}`）",
        f"真源声明={'有' if readme.get('truth_source_stated') else '无'}，"
        f"开发线=`v{dev}.x`" if dev else f"版本块 pinned=`{readme.get('pinned')}`",
        "" if readme_ok else
        f"改 README 顶部版本块：`当前开发线为 **v{rel_minor}.x**`（发布时统一升号）"))

    # M-05 CHANGELOG 首条
    first = changelog.get("first") or ""
    if first == f"v{release_version}":
        cl_status, cl_fix = STATUS_PASS, ""
    elif first.startswith(f"v{rel_minor}.x"):
        cl_status = STATUS_WARN
        cl_fix = f"发布定稿时把 `## v{rel_minor}.x（开发中）` 改写成 `## v{release_version} — YYYY-MM-DD`"
    else:
        cl_status = STATUS_FAIL
        cl_fix = f"补 `## v{release_version} — YYYY-MM-DD` 条目（首条必须是本次发布版本）"
    checks.append(check(
        "M-05", "主仓·版本", "CHANGELOG 首条 = 本次发布版本",
        cl_status, f"首个 `## v` 条目 = `v{release_version}`（或 `v{rel_minor}.x` 开发占位）",
        f"`{first}`（CHANGELOG.md:{changelog.get('first_line') or '?'}）"
        f"；已列具体版本 {len(changelog.get('entries') or [])} 条", cl_fix))

    # M-06 冻结产物
    freeze_md = ROOT / "docs" / "freeze" / f"v{release_version}-freeze.md"
    freeze_tsv = ROOT / "docs" / "freeze" / f"v{release_version}-manifest.tsv"
    freeze_ok = freeze_md.is_file() and freeze_tsv.is_file()
    checks.append(check(
        "M-06", "主仓·冻结", f"冻结产物存在（docs/freeze/v{release_version}-*）",
        STATUS_PASS if freeze_ok else STATUS_FAIL,
        f"`docs/freeze/v{release_version}-freeze.md` + `-manifest.tsv`",
        f"freeze.md={'有' if freeze_md.is_file() else '缺'}，"
        f"manifest={'有' if freeze_tsv.is_file() else '缺'}",
        "" if freeze_ok else
        f"在发布 commit 上冻结：`python3 scripts/repo_tool.py freeze --tag v{release_version}`"))

    # M-07 工作树
    dirty = gitst["dirty"]
    if dirty["total"] == 0:
        m7 = check("M-07", "主仓·工作树", "工作树干净（可生成干净快照）",
                   STATUS_PASS, "`git status --porcelain` 无输出",
                   "干净（0 项）")
    elif allow_dirty:
        m7 = check("M-07", "主仓·工作树", "工作树干净（可生成干净快照）",
                   STATUS_WARN, "`git status --porcelain` 无输出",
                   f"被跟踪 {dirty['tracked']} 项 / 未跟踪 {dirty['untracked']} 项"
                   f"（--allow-dirty：放行但警告；发布门要求干净）",
                   "提交后重跑：`git add -A && git commit -m 'release: v"
                   f"{release_version}'` → `python3 opensource/build_repos.py`")
    else:
        m7 = check("M-07", "主仓·工作树", "工作树干净（可生成干净快照）",
                   STATUS_FAIL, "`git status --porcelain` 无输出",
                   f"被跟踪 {dirty['tracked']} 项 / 未跟踪 {dirty['untracked']} 项"
                   f"（样例：{dirty['sample'][:3]}）",
                   "发布前统一提交（P7）：`git add -A && git commit -m 'release: v"
                   f"{release_version}'` → 重跑 `python3 opensource/build_repos.py`；"
                   "开发期可加 `--allow-dirty` 只看其余项")
    checks.append(m7)

    # M-08 tag 指向 HEAD
    wanted_tag = f"v{release_version}"
    got_commit = tag_commit(wanted_tag)
    if not got_commit:
        m8 = check("M-08", "主仓·tag", f"发布 tag `{wanted_tag}` 存在且指向 HEAD",
                   STATUS_FAIL, f"`git rev-list -n1 {wanted_tag}` == HEAD",
                   f"tag 不存在；HEAD 现有 tag：{gitst['tags_at_head'] or '无'}"
                   f"（HEAD={short(gitst['head'])}，分支 {gitst['branch'] or '?'}）",
                   f"提交后打 tag：`git tag -a {wanted_tag} -m 'zjnote {wanted_tag}'`")
    elif got_commit != gitst["head"]:
        m8 = check("M-08", "主仓·tag", f"发布 tag `{wanted_tag}` 指向 HEAD",
                   STATUS_FAIL, "tag commit == HEAD",
                   f"tag commit={short(got_commit)} ≠ HEAD={short(gitst['head'])}",
                   f"在新 commit 上重打：`git tag -f -a {wanted_tag} -m 'zjnote {wanted_tag}'`")
    else:
        m8 = check("M-08", "主仓·tag", f"发布 tag `{wanted_tag}` 指向 HEAD", STATUS_PASS,
                   "tag commit == HEAD", f"{wanted_tag} @ {short(got_commit)}")
    checks.append(m8)

    # M-09 remote
    if gitst["remotes"]:
        m9 = check("M-09", "主仓·remote", "主仓有 remote（发布动作存在的第一证据）", STATUS_PASS,
                   "至少一个 remote 指向目标 org 仓库",
                   "；".join(gitst["remotes"][:2]))
    else:
        m9 = check("M-09", "主仓·remote", "主仓有 remote（发布动作存在的第一证据）", STATUS_FAIL,
                   f"`origin` → `https://github.com/{DEFAULT_ORG}/{MAIN_REPO_NAME}.git`",
                   "`git remote -v` 为空（尚无发布远端）",
                   f"`git remote add origin https://github.com/{DEFAULT_ORG}/{MAIN_REPO_NAME}.git`")
    checks.append(m9)

    # M-10 分支名（CI 触发分支是 main）
    if gitst["branch"] == "main":
        m10 = check("M-10", "主仓·分支", "主仓分支名 = main（CI 触发分支）", STATUS_PASS,
                    "`git branch --show-current` = main", "main")
    else:
        m10 = check("M-10", "主仓·分支", "主仓分支名 = main（CI 触发分支）", STATUS_WARN,
                    "`git branch --show-current` = main",
                    f"当前分支 `{gitst['branch'] or '?'}`（CI 的 push 触发写的是 main）",
                    "首推前改名：`git branch -m main`（或同步改 .github/workflows/ci.yml）")
    checks.append(m10)

    blockers = [c for c in checks if c["status"] == STATUS_FAIL]
    return checks, blockers


# --------------------------------------------------------------------------- #
# 子仓检查
# --------------------------------------------------------------------------- #

def load_repos() -> list[dict]:
    """扫 opensource/repos/labs-*/，读 .generated.json / pyproject.toml。"""
    repos: list[dict] = []
    if not REPOS_DIR.is_dir():
        return repos
    for d in sorted(REPOS_DIR.iterdir()):
        if not d.is_dir() or not d.name.startswith(SUBERO_DIR_PREFIX):
            continue
        gen_path = d / ".generated.json"
        gen = {}
        if gen_path.is_file():
            try:
                gen = json.loads(read_text(gen_path) or "{}")
            except json.JSONDecodeError:
                gen = {"_parse_error": True}
        text = read_text(d / "pyproject.toml")
        ver = None
        homepage = None
        requires = None
        try:
            import tomllib
            data = tomllib.loads(text)
            proj = data.get("project", {}) or {}
            ver = proj.get("version")
            requires = proj.get("requires-python")
            homepage = (proj.get("urls") or {}).get("Homepage")
        except Exception:                                    # noqa: BLE001
            m = re.search(r'^version\s*=\s*"([^"]+)"', text, re.M)
            ver = m.group(1) if m else None
            m = re.search(r'^requires-python\s*=\s*"([^"]+)"', text, re.M)
            requires = m.group(1) if m else None
            m = re.search(r'^Homepage\s*=\s*"([^"]+)"', text, re.M)
            homepage = m.group(1) if m else None
        repos.append({"dir": d, "name": d.name, "package": gen.get("package") or "",
                      "version": ver, "homepage": homepage,
                      "requires_python": requires, "generated": gen,
                      "deps": list(gen.get("deps") or []),
                      "actual_deps": list(gen.get("actual_deps") or [])})
    return repos


def check_repo(repo: dict, version_source: str | None, main_requires: str | None,
               head: str, org: str, allow_dirty: bool) -> tuple[list[dict], list[dict]]:
    d = repo["dir"]
    name = repo["name"]
    gen = repo["generated"]
    checks: list[dict] = []
    tag = f"S-{name}"

    # 1) version 与主仓真源同号
    checks.append(check(
        f"{tag}-V", "子仓·元数据", f"{name}: pyproject version == 版本真源",
        STATUS_PASS if repo["version"] and repo["version"] == version_source else STATUS_FAIL,
        f"`{version_source}`", f"`{repo['version']}`",
        "" if repo["version"] == version_source else
        "手改一律丢弃：重跑 `python3 opensource/build_repos.py`"))

    # 2) homepage 指向真实仓库（无 <org> 占位）
    want_home = f"https://github.com/{org}/{MAIN_REPO_NAME}-{name}.git"
    home = repo["homepage"] or ""
    home_ok = (f"github.com/{org}/" in home and "<org>" not in home and "{" not in home)
    checks.append(check(
        f"{tag}-H", "子仓·元数据", f"{name}: Homepage 指向真实仓库",
        STATUS_PASS if home_ok else STATUS_FAIL, f"`{want_home}`（或同址 https 形式）",
        f"`{home or '缺失'}`",
        "" if home_ok else
        f"改 `opensource/repos.yml` 的 `meta.subrepo_homepage`（当前应为 "
        f"`https://github.com/{org}/{MAIN_REPO_NAME}-labs-{{name}}`）后重跑 build_repos.py"))

    # 3) requires-python 与主仓同口径
    rp = repo["requires_python"]
    checks.append(check(
        f"{tag}-P", "子仓·元数据", f"{name}: requires-python 与主仓一致",
        STATUS_PASS if rp == main_requires else STATUS_FAIL,
        f"`{main_requires}`（= 主仓 pyproject）", f"`{rp}`",
        "" if rp == main_requires else
        "统一口径：改 `opensource/repos.yml: meta.python_requires` 后重跑 build_repos.py"))

    # 4) 必备文件
    missing = [f for f in REPO_REQUIRED_FILES if not (d / f).is_file()]
    checks.append(check(
        f"{tag}-F", "子仓·结构", f"{name}: LICENSE/NOTICE/README/契约测试齐备",
        STATUS_PASS if not missing else STATUS_FAIL,
        " / ".join(REPO_REQUIRED_FILES), "缺：" + ", ".join(missing) if missing else "齐备",
        "" if not missing else "重跑 `python3 opensource/build_repos.py`（文件由生成器写）"))

    # 5) .generated.json 可追溯：source_commit == HEAD
    sc = gen.get("source_commit") or ""
    checks.append(check(
        f"{tag}-G1", "子仓·可追溯", f"{name}: source_commit == 当前 HEAD",
        STATUS_PASS if sc and sc == head else STATUS_FAIL,
        f"`{short(head)}`（HEAD）", f"`{short(sc) or '缺失'}`（.generated.json）",
        "" if sc == head else
        "在发布 commit 上重生成：`git add -A && git commit ... && python3 opensource/build_repos.py`"))

    # 6) .generated.json 可追溯：source_dirty == false
    sd = gen.get("source_dirty")
    if sd is False:
        g2 = check(f"{tag}-G2", "子仓·可追溯", f"{name}: 生成时源树干净（source_dirty=false）",
                   STATUS_PASS, "`source_dirty = false`", "false")
    elif allow_dirty:
        g2 = check(f"{tag}-G2", "子仓·可追溯", f"{name}: 生成时源树干净（source_dirty=false）",
                   STATUS_WARN, "`source_dirty = false`",
                   f"`{str(sd).lower()}`（--allow-dirty：放行但警告）",
                   "发布门要求在干净树上重生成（否则外部无法反查生成环境）")
    else:
        g2 = check(f"{tag}-G2", "子仓·可追溯", f"{name}: 生成时源树干净（source_dirty=false）",
                   STATUS_FAIL, "`source_dirty = false`", f"`{str(sd).lower()}`",
                   "先把主仓提交干净再重跑 `python3 opensource/build_repos.py`；"
                   "开发期可加 `--allow-dirty`")
    checks.append(g2)

    # 7) .git 是否存在（缺 → 待 init）
    has_git = (d / ".git").exists()
    checks.append(check(
        f"{tag}-R", "子仓·仓库", f"{name}: 已是独立 git 仓库（可单独 push）",
        STATUS_PASS if has_git else STATUS_FAIL,
        f"`{name}/.git` 存在", "有" if has_git else "无（待 init）",
        "" if has_git else
        f"发布时按计划执行 `git init -b main`（本脚本只打印命令，不执行）"))

    # 8) 生成物清单文件都在盘上（漂移由 build_repos --check 兜底）
    listed = [f.get("dst") for f in (gen.get("files") or []) if f.get("dst")]
    absent = [p for p in listed if not (d / p).is_file()]
    checks.append(check(
        f"{tag}-C", "子仓·结构", f"{name}: .generated.json 列出的文件都在盘上",
        STATUS_PASS if not absent else STATUS_FAIL,
        f"{len(listed)} 个文件都在盘上", "缺：" + ", ".join(absent[:5]) if absent else "齐备",
        "" if not absent else "重跑 `python3 opensource/build_repos.py`"))

    # 9) actual_deps ⊃ deps 时提示"上行引用"（发布顺序无法满足，靠 try/except）
    extra = sorted(set(repo["actual_deps"]) - set(repo["deps"]))
    checks.append(check(
        f"{tag}-U", "子仓·依赖", f"{name}: 实际 import 的跨仓依赖都在声明 deps 里",
        STATUS_WARN if extra else STATUS_PASS,
        "actual_deps ⊆ deps（否则装完跑不起来）",
        f"未声明但实际 import：{extra}（已由 allow_upward 登记，try/except 包裹）"
        if extra else "一致",
        "" if not extra else "仅提示：确有可选增强时保留 allow_upward 并确认 try/except 包裹"))

    blockers = [c for c in checks if c["status"] == STATUS_FAIL]
    return checks, blockers


# --------------------------------------------------------------------------- #
# 拓扑序发布计划
# --------------------------------------------------------------------------- #

def topo_order(repos: list[dict]) -> list[list[dict]]:
    """按声明 deps 分层（同层可并行上推）；返回由内到外的层列表。"""
    by_name: dict[str, dict] = {}
    for r in repos:
        by_name[r["name"]] = r
        # .generated.json 的 deps/actual_deps 是短名（core/llm/...），目录名是 labs-*；两种都认
        by_name.setdefault(r["name"][len(SUBERO_DIR_PREFIX):], r)
    tiers: dict[str, int] = {}

    def tier_of(name: str, seen: set[str]) -> int:
        if name in tiers:
            return tiers[name]
        if name in seen:
            return 0                                          # 环：按最内层处理
        repo = by_name.get(name)
        if repo is None:
            return 0
        seen = seen | {name}
        deps = [d for d in repo["deps"] if d in by_name and by_name[d]["name"] != repo["name"]]
        t = 0 if not deps else 1 + max(tier_of(d, seen) for d in deps)
        tiers[name] = t
        return t

    for r in repos:
        tier_of(r["name"], set())

    layers: list[list[dict]] = []
    for t in sorted(set(tiers.values())):
        layer = sorted([r for r in repos if tiers[r["name"]] == t],
                       key=lambda r: r["name"])
        layers.append(layer)
    return layers


def repo_commands(repo: dict, release_version: str, head: str, org: str) -> list[str]:
    """打印用命令（**不执行**）。已存在 .git 的仓跳过 init/remote add 的前置判断交给发布人。"""
    d = repo["name"]
    has_git = (repo["dir"] / ".git").exists()
    url = f"https://github.com/{org}/{MAIN_REPO_NAME}-{d}.git"
    cmds = [f"cd opensource/repos/{d}"]
    if not has_git:
        cmds.append("git init -b main")
    cmds += [
        "git add -A",
        f"git commit -m \"{d} {release_version} (from zjnote {release_version} @ {short(head)})\"",
        f"git tag v{release_version}",
    ]
    if not has_git:
        cmds.append(f"git remote add origin {url}")
    cmds.append("git push -u origin main --tags")
    return cmds


def main_repo_commands(release_version: str, branch: str, has_remote: bool,
                       org: str) -> list[str]:
    url = f"https://github.com/{org}/{MAIN_REPO_NAME}.git"
    cmds = ["cd <主仓根>", "git add -A",
            f"git commit -m \"release: v{release_version}\""]
    if branch != "main":
        cmds.append("git branch -m main          # CI 的 push 触发分支是 main")
    cmds += [f"git tag -a v{release_version} -m \"zjnote v{release_version}\""]
    if not has_remote:
        cmds.append(f"git remote add origin {url}")
    cmds.append("git push -u origin main --tags")
    return cmds


# --------------------------------------------------------------------------- #
# 三项子进程门（只读）
# --------------------------------------------------------------------------- #

def _py_env() -> dict:
    env = dict(os.environ)
    extra = [str(ROOT / ".pylibs"), str(ROOT)]
    env["PYTHONPATH"] = os.pathsep.join(extra + ([env["PYTHONPATH"]] if env.get("PYTHONPATH") else []))
    env.setdefault("PYTHONIOENCODING", "utf-8")
    return env


def run_subprocess_gates(verbose: bool) -> tuple[list[dict], dict]:
    """跑三项只读门。返回 (checks, raw)。任一 rc≠0 → 阻断（附修复命令）。"""
    checks: list[dict] = []
    raw: dict = {}
    env = _py_env()

    # 1) qa release（发布就绪：密钥 / AGPL / 个人路径 / 超大文件 / 必备件）
    rc, out, err = run([sys.executable, "-m", "zjnote", "qa", "release"], env=env,
                       timeout=SUBPROC_TIMEOUT)
    detail = ""
    try:
        payload = json.loads(out)
        fatal = payload.get("fatal") or {}
        hits = {k: v for k, v in fatal.items() if v}
        detail = "；".join(f"{k}={v[:3]}" for k, v in hits.items()) or "无 fatal"
    except json.JSONDecodeError:
        detail = (out or err).strip().splitlines()[-1][:200] if (out or err).strip() else "无输出"
    raw["qa_release"] = {"rc": rc, "detail": detail,
                         "stdout_tail": (out or err)[-2000:]}
    ok = rc == 0
    checks.append(check(
        "G-1", "子进程门", "`python3 -m zjnote qa release`（发布就绪）",
        STATUS_PASS if ok else STATUS_FAIL,
        "rc=0（无明文密钥 / 无 AGPL 进产品面 / 无个人绝对路径 / 无超大文件）",
        f"rc={rc}；{detail}" if ok else f"rc={rc}；{detail}",
        "" if ok else
        "按输出逐条修（密钥命中：拆字符串或加豁免；AGPL：只允许 pdfsrc 惰性导入）；"
        "本机跑法：`PYTHONPATH=$PWD/.pylibs:$PWD python3 -m zjnote qa release`"))

    # 2) r48_release_audit.py --json --no-write（发布面 64 项）
    rc, out, err = run([sys.executable, "scripts/r48_release_audit.py", "--json", "--no-write"],
                       env=env, timeout=SUBPROC_TIMEOUT)
    fails: list[str] = []
    warns: list[str] = []
    passed = 0
    summary = {}
    try:
        payload = json.loads(out)
        summary = payload.get("summary") or {}
        for c in payload.get("checks") or []:
            if c.get("status") == STATUS_FAIL and c.get("class") == "must_fix":
                fails.append(f"{c.get('id')}:{c.get('title', '')[:40]}")
            elif c.get("status") == STATUS_WARN and c.get("class") == "must_fix":
                warns.append(f"{c.get('id')}")
            elif c.get("status") == STATUS_PASS:
                passed += 1
        detail = (f"PASS {passed} / WARN {len(warns)} / FAIL {len(fails)}"
                  f"（must_fix FAIL：{', '.join(fails[:6])}{'…' if len(fails) > 6 else ''}）")
    except json.JSONDecodeError:
        detail = f"rc={rc}，无法解析 JSON（{ (err or out).strip()[:160] }）"
    raw["r48_release_audit"] = {"rc": rc, "detail": detail, "summary": summary,
                                "must_fix_fail": fails,
                                "stdout_tail": (out or err)[-2000:]}
    ok = rc == 0
    checks.append(check(
        "G-2", "子进程门", "`scripts/r48_release_audit.py`（发布面 64 项审计）",
        STATUS_PASS if ok else STATUS_FAIL,
        "rc=0（无 must_fix FAIL）", f"rc={rc}；{detail}",
        "" if ok else
        "逐条修 FAIL（明细见 `opensource/audit/r48-release-audit.md`）；复查："
        "`python3 scripts/r48_release_audit.py --json --no-write`"))

    # 3) build_repos.py --check（生成物漂移）
    rc, out, err = run([sys.executable, "opensource/build_repos.py", "--check"],
                       env=env, timeout=SUBPROC_TIMEOUT)
    drift = [ln.strip() for ln in (out + err).splitlines()
             if "不一致" in ln and "请重跑" not in ln]
    detail = "；".join(drift[:6]) if drift else ((out or err).strip().splitlines() or ["无输出"])[-1]
    raw["build_repos_check"] = {"rc": rc, "detail": detail,
                                "stdout_tail": (out or err)[-2000:]}
    ok = rc == 0
    checks.append(check(
        "G-3", "子进程门", "`opensource/build_repos.py --check`（子仓生成物漂移）",
        STATUS_PASS if ok else STATUS_FAIL,
        "rc=0（opensource/repos/** 与主仓生成结果逐文件一致）",
        f"rc={rc}；{detail}",
        "" if ok else
        "手改一律丢弃：`python3 opensource/build_repos.py` 重新生成后提交"
        "（CI 用同一命令挡漂移）"))

    if verbose:
        for c in checks:
            print(f"  [subproc] {ICON[c['status']]} {c['title']} → {c['status']}")
    return checks, raw


# --------------------------------------------------------------------------- #
# 渲染
# --------------------------------------------------------------------------- #

def summarize(checks: list[dict], repos: list[dict], blockers: list[dict],
              gitst: dict, release_version: str) -> dict:
    by_status = {k: 0 for k in (STATUS_PASS, STATUS_WARN, STATUS_FAIL)}
    for c in checks:
        by_status[c["status"]] += 1
    return {
        "checks_total": len(checks),
        "pass": by_status[STATUS_PASS],
        "warn": by_status[STATUS_WARN],
        "fail": by_status[STATUS_FAIL],
        "blockers": len(blockers),
        "blocking_ids": [b["id"] for b in blockers],
        "ready": not blockers,
        "release_version": f"v{release_version}",
        "head": short(gitst["head"]),
        "dirty": gitst["dirty"]["total"],
        "repos_total": len(repos),
        "repos_with_git": sum(1 for r in repos if (r["dir"] / ".git").exists()),
        "repos_ready": sum(1 for r in repos if r.get("_ready")),
    }


def render_text(result: dict) -> str:
    lines: list[str] = []
    s = result["summary"]
    ver = result["version"]
    gitst = result["git"]
    lines.append("=" * 78)
    lines.append(f"zjnote 发布 dry-run ｜ 发布目标 v{ver['release_version']} ｜ org={result['org']}")
    lines.append("=" * 78)
    lines.append(f"结论：{'✅ 可发布（无阻断）' if s['ready'] else '❌ 不可发布（有阻断）'}"
                 f" ｜ 检查 {s['checks_total']} 项：PASS {s['pass']} / WARN {s['warn']}"
                 f" / FAIL {s['fail']}")
    lines.append(f"版本真源 __version__ = {ver['version_source']} ｜ pyproject = {ver['pyproject']}"
                 f" ｜ 发布目标 = v{ver['release_version']}（{ver['basis']}）")
    lines.append(f"HEAD = {short(gitst['head'])} ｜ 分支 {gitst['branch'] or '?'}"
                 f" ｜ 工作树 {gitst['dirty']['total']} 项"
                 f"（跟踪 {gitst['dirty']['tracked']} / 未跟踪 {gitst['dirty']['untracked']}）"
                 f" ｜ remote {len(gitst['remotes'])} 个"
                 f" ｜ 子仓有 .git {s['repos_with_git']}/{s['repos_total']}")
    lines.append("")

    if result["blockers"]:
        lines.append(f"## 阻断项（{len(result['blockers'])}）—— 修完才能发")
        for i, b in enumerate(result["blockers"], 1):
            lines.append(f"{i:2d}. [{b['id']}] {b['title']}")
            lines.append(f"    期望：{b['expected']}")
            lines.append(f"    实际：{b['actual']}")
            if b["fix"]:
                lines.append(f"    修复：{b['fix']}")
        lines.append("")
    else:
        lines.append("## 阻断项（0）—— 无阻塞")
        lines.append("")

    warnings = [c for c in result["checks"] if c["status"] == STATUS_WARN]
    if warnings:
        lines.append(f"## 警告（{len(warnings)}）—— 不阻断，发布前应收口")
        for w in warnings:
            lines.append(f"- [{w['id']}] {w['title']}：{w['actual']}")
        lines.append("")

    lines.append("## 主仓检查")
    lines.append(f"{'ID':<6}{'状态':<5}{'检查项':<40}{'实际'}")
    for c in result["checks"]:
        if not c["id"].startswith(("M-", "G-")):
            continue
        lines.append(f"{c['id']:<6}{c['status']:<5}{c['title'][:38]:<40}{c['actual'][:80]}")
    lines.append("")

    lines.append("## 子仓矩阵（9 仓）")
    lines.append(f"{'仓':<18}{'版本':<9}{'git':<5}{'src=HEAD':<9}{'dirty':<7}{'状态'}")
    for r in result["repos"]:
        lines.append(f"{r['name']:<18}{str(r['version']):<9}"
                     f"{'有' if r['has_git'] else '无':<5}"
                     f"{'✓' if r.get('source_commit') == gitst['head'] else '✗':<9}"
                     f"{str(r.get('source_dirty')).lower():<7}"
                     f"{ICON['PASS'] if r['ready'] else ICON['FAIL']}")
    lines.append("")

    lines.append("## 发布计划（拓扑序，仅打印不执行）")
    for i, layer in enumerate(result["plan"]["tiers"], 1):
        names = " / ".join(r["name"] for r in layer)
        lines.append(f"  tier {i}：{names}")
    lines.append("")
    lines.append("### 主仓")
    for c in result["plan"]["main_commands"]:
        lines.append(f"    {c}")
    for repo_plan in result["plan"]["repos"]:
        lines.append(f"\n### {repo_plan['name']}（tier {repo_plan['tier']}）")
        for c in repo_plan["commands"]:
            lines.append(f"    {c}")
    lines.append("")
    lines.append("> 本脚本**未执行**任何 git 写命令，也未联网；`--execute` 永远拒绝（见文件头）。")
    if result["subprocess"]:
        lines.append("")
        lines.append("## 子进程门原始结果")
        for k, v in result["subprocess"].items():
            lines.append(f"- {k}: rc={v['rc']} ｜ {v.get('detail', '')[:160]}")
    lines.append("")
    return "\n".join(lines)


def render_markdown(result: dict) -> str:
    s = result["summary"]
    ver = result["version"]
    gitst = result["git"]
    out: list[str] = []
    out.append(f"# 发布 dry-run 报告（v{ver['release_version']}）")
    out.append("")
    out.append(f"> 由 `opensource/publish_dryrun.py` 生成（**只读 dry-run**，不联网、不执行 git 写命令）。")
    out.append(f"> 生成时间 `{result['generated_at']}`；工作区 `{result['root']}`；"
               f"机读证据 `{JSON_OUT_DEFAULT}`。")
    out.append("")
    out.append("## 结论")
    out.append("")
    out.append(f"- 是否可发布：**{'是' if s['ready'] else '否'}**"
               f"（阻断项 **{s['blockers']}**）")
    out.append(f"- 检查项 {s['checks_total']}：✅ PASS {s['pass']} / ⚠️ WARN {s['warn']}"
               f" / ❌ FAIL {s['fail']}")
    out.append(f"- 发布目标 `v{ver['release_version']}`（{ver['basis']}）；"
               f"版本真源 `{ver['version_source']}`；pyproject `{ver['pyproject']}`")
    out.append(f"- HEAD `{short(gitst['head'])}` ｜ 分支 `{gitst['branch'] or '?'}` ｜ "
               f"工作树 {gitst['dirty']['total']} 项（跟踪 {gitst['dirty']['tracked']} / "
               f"未跟踪 {gitst['dirty']['untracked']}）｜ remote {len(gitst['remotes'])} 个 ｜ "
               f"子仓有 `.git` {s['repos_with_git']}/{s['repos_total']}")
    out.append("")
    out.append(f"## 阻断项（{len(result['blockers'])}）")
    out.append("")
    if result["blockers"]:
        out.append("| # | ID | 检查项 | 期望 | 实际 | 修复 |")
        out.append("|---|---|---|---|---|---|")
        for i, b in enumerate(result["blockers"], 1):
            out.append(f"| {i} | `{b['id']}` | {b['title']} | {b['expected']} | "
                       f"{b['actual']} | {b['fix']} |")
    else:
        out.append("无。")
    out.append("")
    warns = [c for c in result["checks"] if c["status"] == STATUS_WARN]
    out.append(f"## 警告（{len(warns)}）")
    out.append("")
    for w in warns:
        out.append(f"- `{w['id']}` {w['title']}：{w['actual']}")
    out.append("")
    out.append("## 主仓检查明细")
    out.append("")
    out.append("| ID | 分组 | 检查项 | 状态 | 实际 |")
    out.append("|---|---|---|---|---|")
    for c in result["checks"]:
        if not c["id"].startswith(("M-", "G-")):
            continue
        out.append(f"| `{c['id']}` | {c['group']} | {c['title']} | "
                   f"{ICON[c['status']]} {c['status']} | {c['actual'][:120]} |")
    out.append("")
    out.append("## 子仓检查矩阵")
    out.append("")
    out.append("| 子仓 | 版本 | Homepage | .git | source_commit=HEAD | source_dirty | 结论 |")
    out.append("|---|---|---|---|---|---|---|")
    for r in result["repos"]:
        out.append(f"| `{r['name']}` | {r['version']} | {'OK' if r['homepage_ok'] else 'FAIL'} | "
                   f"{'有' if r['has_git'] else '**无（待 init）**'} | "
                   f"{'✓' if r.get('source_commit') == gitst['head'] else '✗'} | "
                   f"{str(r.get('source_dirty')).lower()} | "
                   f"{ICON['PASS'] if r['ready'] else ICON['FAIL']} |")
    out.append("")
    out.append("## 发布计划（拓扑序；命令仅打印，未执行）")
    out.append("")
    for i, layer in enumerate(result["plan"]["tiers"], 1):
        out.append(f"- **tier {i}**：" + " / ".join(f"`{r['name']}`" for r in layer))
    out.append("")
    out.append("### 主仓")
    out.append("")
    out.append("```bash")
    out.extend(result["plan"]["main_commands"])
    out.append("```")
    for rp in result["plan"]["repos"]:
        out.append("")
        out.append(f"### `{rp['name']}`（tier {rp['tier']}）")
        out.append("")
        out.append("```bash")
        out.extend(rp["commands"])
        out.append("```")
    out.append("")
    if result["subprocess"]:
        out.append("## 子进程门")
        out.append("")
        out.append("| 门 | rc | 摘要 |")
        out.append("|---|---|---|")
        for k, v in result["subprocess"].items():
            out.append(f"| `{k}` | {v['rc']} | {str(v.get('detail', ''))[:200]} |")
        out.append("")
    return "\n".join(out)


# --------------------------------------------------------------------------- #
# 主流程
# --------------------------------------------------------------------------- #

def build_result(args) -> dict:
    generated_at = datetime.now().isoformat(timespec="seconds")
    version_source, version_source_note = load_version_source()
    pyproject = load_pyproject()
    readme = load_readme_version()
    changelog = load_changelog_first()
    gitst = git_state()

    release_version, basis = determine_release_version(
        version_source, readme, changelog, args.release_version)

    checks: list[dict] = []
    main_checks, main_blockers = check_main(
        version_source, release_version, pyproject, readme, changelog, gitst, args.allow_dirty)
    checks.extend(main_checks)

    repos = load_repos()
    repo_blockers: list[dict] = []
    repo_checks: list[dict] = []
    for repo in repos:
        rchecks, rblockers = check_repo(
            repo, version_source, pyproject.get("requires_python"), gitst["head"],
            args.org, args.allow_dirty)
        rchecks = [dict(c, id=f"{c['id']}") for c in rchecks]
        repo_checks.extend(rchecks)
        repo_blockers.extend(rblockers)
        repo["has_git"] = (repo["dir"] / ".git").exists()
        repo["homepage_ok"] = not any(c["id"].endswith("-H") and c["status"] != STATUS_PASS
                                      for c in rchecks)
        repo["ready"] = not rblockers
        repo["_ready"] = repo["ready"]
    checks.extend(repo_checks)

    # 发布计划
    layers = topo_order(repos)
    tier_of = {}
    for i, layer in enumerate(layers):
        for r in layer:
            tier_of[r["name"]] = i + 1
    plan_repos = []
    for i, layer in enumerate(layers):
        for r in layer:
            plan_repos.append({
                "name": r["name"], "tier": i + 1,
                "deps": r["deps"],
                "commands": repo_commands(r, release_version, gitst["head"], args.org),
            })
    plan = {
        "tiers": [[{"name": r["name"], "package": r["package"]} for r in layer]
                  for layer in layers],
        "main_commands": main_repo_commands(
            release_version, gitst["branch"], bool(gitst["remotes"]), args.org),
        "repos": plan_repos,
    }

    # 子进程门
    sub_checks: list[dict] = []
    sub_raw: dict = {}
    if not args.skip_subprocess:
        sub_checks, sub_raw = run_subprocess_gates(args.verbose)
        checks.extend(sub_checks)

    blockers = main_blockers + repo_blockers + [c for c in sub_checks
                                                if c["status"] == STATUS_FAIL]
    summary = summarize(checks, repos, blockers, gitst, release_version)

    repo_view = []
    for r in repos:
        g = r["generated"]
        repo_view.append({
            "name": r["name"], "package": r["package"], "version": r["version"],
            "homepage": r["homepage"], "homepage_ok": r["homepage_ok"],
            "requires_python": r["requires_python"], "deps": r["deps"],
            "actual_deps": r["actual_deps"],
            "tier": tier_of.get(r["name"]),
            "has_git": r["has_git"],
            "source_commit": g.get("source_commit"),
            "source_dirty": g.get("source_dirty"),
            "files": len(g.get("files") or []),
            "ready": r["ready"],
            "checks": [c for c in repo_checks if c["id"].startswith(f"S-{r['name']}-")],
        })

    return {
        "schema": SCHEMA,
        "tool": "opensource/publish_dryrun.py",
        "generated_at": generated_at,
        "root": str(ROOT),
        "org": args.org,
        "executed": False,
        "allow_dirty": bool(args.allow_dirty),
        "version": {
            "version_source": version_source,
            "version_source_note": version_source_note,
            "pyproject": pyproject.get("version"),
            "requires_python": pyproject.get("requires_python"),
            "readme_dev_line": readme.get("dev_line"),
            "readme_pinned": readme.get("pinned"),
            "changelog_first": changelog.get("first"),
            "release_version": release_version,
            "basis": basis,
            "unified": version_source == release_version,
        },
        "git": {
            "head": gitst["head"], "branch": gitst["branch"],
            "tags_at_head": gitst["tags_at_head"], "remotes": gitst["remotes"],
            "dirty": gitst["dirty"], "is_repo": gitst["is_repo"],
        },
        "checks": checks,
        "repos": repo_view,
        "subprocess": sub_raw,
        "blockers": blockers,
        "summary": summary,
        "plan": plan,
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description="zjnote 发布 dry-run（只读；不联网；不执行任何 git 写命令）")
    ap.add_argument("--json", action="store_true", help="把机读 JSON 打到 stdout（产物照写）")
    ap.add_argument("--json-out", default=JSON_OUT_DEFAULT, help=f"机读产物路径（默认 {JSON_OUT_DEFAULT}）")
    ap.add_argument("--report", default=REPORT_OUT_DEFAULT, help=f"人读报告路径（默认 {REPORT_OUT_DEFAULT}）")
    ap.add_argument("--no-write", action="store_true", help="不落盘（只打印）")
    ap.add_argument("--allow-dirty", action="store_true",
                    help="开发期：dirty/source_dirty 降级为 WARN（其余阻断仍生效）")
    ap.add_argument("--skip-subprocess", action="store_true",
                    help="跳过三项子进程门（qa release / r48_release_audit / build_repos --check）")
    ap.add_argument("--release-version", default="",
                    help="指定发布目标版本（如 v1.46.0）；默认取 README 开发线，否则取 __version__")
    ap.add_argument("--org", default=DEFAULT_ORG, help=f"GitHub 组织名（默认 {DEFAULT_ORG}）")
    ap.add_argument("--execute", action="store_true",
                    help="[永远拒绝] 本脚本只做 dry-run；git 写操作必须人工逐条执行")
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args(argv)

    # --execute 永远拒绝：dry-run 工具的写操作必须由发布人逐条确认后人工执行。
    if args.execute:
        print("✗ 拒绝执行：`--execute` 在本脚本里永远不生效。", file=sys.stderr)
        print("  原因：发布 dry-run 只负责『判定 + 打印计划』；`git init/add/commit/tag/push`", file=sys.stderr)
        print("        属于不可撤销的远端写操作，必须由发布人逐条人工确认后执行。", file=sys.stderr)
        print("  做法：跑 `python3 opensource/publish_dryrun.py` 看『发布计划』一节，", file=sys.stderr)
        print("        逐条复制命令到终端执行（拓扑序，tier 由内到外）。", file=sys.stderr)
        return 2

    try:
        result = build_result(args)
    except Exception as e:                                   # noqa: BLE001 - 脚本自身错误 → 2
        print(f"✗ 脚本自身错误：{type(e).__name__}: {e}", file=sys.stderr)
        if args.verbose:
            import traceback
            traceback.print_exc()
        return 2

    if not args.no_write:
        json_path = ROOT / args.json_out
        md_path = ROOT / args.report
        try:
            json_path.parent.mkdir(parents=True, exist_ok=True)
            json_path.write_text(json.dumps(result, ensure_ascii=False, indent=1),
                                 encoding="utf-8")
            md_path.parent.mkdir(parents=True, exist_ok=True)
            md_path.write_text(render_markdown(result), encoding="utf-8")
            if not args.json:
                print(f"[写盘] {json_path.relative_to(ROOT)} / {md_path.relative_to(ROOT)}",
                      file=sys.stderr)
        except OSError as e:
            print(f"✗ 产物写盘失败：{e}", file=sys.stderr)
            return 2

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=1))
    else:
        print(render_text(result))

    return 0 if result["summary"]["ready"] else 1


if __name__ == "__main__":
    sys.exit(main())
