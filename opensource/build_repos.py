#!/usr/bin/env python3
"""从主仓生成 / 校验可独立安装的子仓快照（单一真源 = 主仓 + opensource/repos.yml）。

用法：
    python3 opensource/build_repos.py                 # 生成 opensource/repos/*
    python3 opensource/build_repos.py --check         # 只读校验（CI 用；漂移即 exit 1）
    python3 opensource/build_repos.py --only core,llm
    python3 opensource/build_repos.py --print-matrix  # 打印依赖矩阵并写 audit/dependency-matrix.md

生成规则（第四十六轮）
----------------------
1. **只读主仓**：本脚本从不修改 zjnote/ 下任何文件；子仓内容全部为派生副本。
2. **导入改写**：把仓内出现的 zjnote-internal import（含相对导入）解析成绝对模块名，
   再按"最长前缀"映射到 labs_* 命名空间，末尾重建为绝对 import 语句。
3. **可证明独立**：生成后对每个仓做三道静态门（任一不过即 fail）：
     · 依赖声明门：仓内实际引用的其它 labs-* 仓必须与 `deps:` 完全一致（不多不少）；
     · 上行引用门：引用了未声明依赖的仓，必须在 `allow_upward:` 里写明理由；
     · 遗留引用门：不得出现 `zjnote` 开头的 import 目标 / 字符串模块名。
4. **数据随包**：`data:` 与 `vendored:` 指定的文件逐字节复制（含 sha256 记录）。

生成清单（`.generated.json` schema 2，第四十八轮）
------------------------------------------------
`files[]` **同一 dst 只有一条最终记录**（后写覆盖先写），每条带显式 `kind`：
  · `source`    主仓源文件（.py 可能被导入改写）
  · `data`      `data:` 随包数据
  · `vendored`  `vendored:` 内置副本
  · `generated` 生成器自己写的文件（包根 `__init__.py` / `__main__.py` 等）
sha 语义单一：`dst_sha256` = 子仓产物的 sha256（唯一权威哈希）；
`src_sha256` = 主仓源文件当次读入内容的 sha256（`generated` 条目没有）。
`sha256` 保留为 `dst_sha256` 的**兼容别名**（旧消费方如 scripts/r48_release_audit.py 的 T-04 仍按它读）。

溯源字段：`source_commit` = 生成时主仓 `git rev-parse HEAD`；`source_dirty` = 主仓
`git status --porcelain` 是否非空。**发布要求干净工作树**（`source_dirty=false`）：否则外部
无法反查"这版子仓对应主仓哪次提交"（P0-5 N-04 / T-01 / T-03）。
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

def _yaml():
    """延迟导入 PyYAML：纯函数（去重/路径归一/清单校验）无需第三方依赖即可被单测 import。"""
    try:
        import yaml                                          # noqa: PLC0415（延迟导入是有意的）
    except Exception:                                        # pragma: no cover
        sys.exit("需要 PyYAML：python3 -m pip install pyyaml")
    return yaml


ROOT = Path(__file__).resolve().parent.parent           # 主仓根
OS_DIR = ROOT / "opensource"
SRC = ROOT / "zjnote"
REPOS_DIR = OS_DIR / "repos"
GEN_NOTE = "由 opensource/build_repos.py 从主仓生成，请勿手改；改主仓或 repos.yml 后重跑。"

# 清单条目的来源类别（schema 2）
KIND_SOURCE = "source"          # 主仓源文件（.py 可能被导入改写）
KIND_DATA = "data"             # data: 随包数据
KIND_VENDORED = "vendored"     # vendored: 内置副本
KIND_GENERATED = "generated"   # 生成器自己写的文件
KINDS = (KIND_SOURCE, KIND_DATA, KIND_VENDORED, KIND_GENERATED)

SCHEMA_VERSION = 2
SHA_SEMANTICS = ("dst_sha256 = 子仓产物哈希（唯一权威，消费方按它复算）；"
                 "src_sha256 = 主仓源文件当次内容哈希（仅 source/data/vendored）；"
                 "sha256 为 dst_sha256 的兼容别名（旧消费方仍可读）。")
PLACEHOLDER_CHARS = "<>"

LICENSE_MIT = """MIT License

Copyright (c) {copyright}

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
"""


# ---------------------------------------------------------------------------
# 清单
# ---------------------------------------------------------------------------

AGPL_FILE = OS_DIR / "licenses" / "AGPL-3.0-or-later.txt"


def _license_id(repo: dict[str, Any], meta: dict[str, Any]) -> str:
    """v1.53.0（L1-B）：子仓许可可独立声明（reading=AGPL-3.0-or-later）；其余仍 MIT。"""
    return str(repo.get("license") or meta.get("license", "MIT"))


def read_version() -> str:
    m = re.search(r'__version__\s*=\s*"([^"]+)"', (SRC / "__init__.py").read_text(encoding="utf-8"))
    if not m:
        raise SystemExit("主仓 zjnote/__init__.py 里没找到 __version__")
    return m.group(1)


def load_manifest() -> dict[str, Any]:
    data = _yaml().safe_load((OS_DIR / "repos.yml").read_text(encoding="utf-8"))
    for repo in data["repos"]:
        repo.setdefault("data", {})
        repo.setdefault("vendored", {})
        repo.setdefault("patches", [])
        repo.setdefault("allow_upward", [])
        repo.setdefault("deps", [])
        repo.setdefault("api", [])
        ext = repo.setdefault("external", {})
        ext.setdefault("required", [])
        ext.setdefault("optional", {})
    return data


def norm_rel(*parts: Any) -> str:
    """把若干路径片段拼成**规范相对路径**：单斜杠、无 `./` 前缀、无尾斜杠。

    历史 bug（P0-5 T-06）：`data:` 目录拼接时 `src_rel` 自带尾斜杠，再拼一次 `/` →
    `zjnote/core/migrations//0001_init.sql`；双斜杠版本与单斜杠版本同时入清单，
    同一 dst 出现两条记录。
    """
    raw = "/".join(str(p if p is not None else "") for p in parts)
    while "//" in raw:
        raw = raw.replace("//", "/")
    return "/".join(p for p in raw.split("/") if p not in ("", "."))


def _is_placeholder(url: str) -> bool:
    """`<org>` 之类的占位符判据（G-03/G-04）。"""
    return any(ch in (url or "") for ch in PLACEHOLDER_CHARS) or not (url or "").strip()


def homepage_for(repo: dict[str, Any], meta: dict[str, Any]) -> str:
    """子仓 homepage：repo 级覆盖 > meta.subrepo_homepage 模板 > `<meta.homepage>-labs-<name>`。"""
    own = str(repo.get("homepage") or "").strip()
    if own:
        return own.rstrip("/")
    base = str(meta.get("homepage") or "").strip().rstrip("/")
    tpl = str(meta.get("subrepo_homepage") or "").strip()
    if tpl:
        return tpl.format(name=repo.get("name", ""), pkg=repo.get("pkg", "")).rstrip("/")
    return f"{base}-labs-{repo.get('name', '')}"


def read_main_requires_python() -> str:
    """主仓 pyproject.toml 的 `requires-python`（子仓口径必须与它一致，P0-5 X-01）。"""
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    m = re.search(r'^\s*requires-python\s*=\s*"([^"]+)"', text, re.M)
    return m.group(1).strip() if m else ""


def manifest_problems(manifest: dict[str, Any]) -> list[str]:
    """清单/主仓契约一致性门（生成与 `--check` 都跑）：口径漂移即 fail。"""
    meta = manifest.get("meta") or {}
    out: list[str] = []
    declared = str(meta.get("python_requires") or "").strip()
    main_req = read_main_requires_python()
    if not declared:
        out.append("repos.yml meta.python_requires 缺失")
    elif main_req and declared != main_req:
        out.append(f"repos.yml meta.python_requires={declared!r} 与主仓 pyproject "
                   f"requires-python={main_req!r} 不一致（X-01：子仓与主仓同口径）")
    home = str(meta.get("homepage") or "").strip()
    if _is_placeholder(home):
        out.append(f"repos.yml meta.homepage 缺失或仍是占位：{home!r}")
    for repo in manifest["repos"]:
        name = repo.get("name")
        url = homepage_for(repo, meta)
        if _is_placeholder(url):
            out.append(f"labs-{name} 的 homepage 缺失或仍是占位：{url!r}")
        elif "//" in url.split("://", 1)[-1]:
            out.append(f"labs-{name} 的 homepage 含双斜杠：{url!r}")
        if not str(repo.get("pkg") or "").strip():
            out.append(f"labs-{name} 缺 pkg")
    return out


# ---------------------------------------------------------------------------
# 模块映射
# ---------------------------------------------------------------------------

@dataclass
class Mapping:
    """源模块前缀 → 目标模块前缀（最长前缀优先）+ 目标包 → 仓名。"""
    prefixes: list[tuple[str, str]] = field(default_factory=list)
    owner: dict[str, str] = field(default_factory=dict)          # labs_x -> repo name

    def add(self, src_prefix: str, dst_prefix: str) -> None:
        self.prefixes.append((src_prefix, dst_prefix))

    def finalize(self) -> None:
        self.prefixes.sort(key=lambda kv: len(kv[0]), reverse=True)

    def map(self, mod: str) -> str | None:
        for src, dst in self.prefixes:
            if mod == src or mod.startswith(src + "."):
                return dst + mod[len(src):]
        return None

    def repo_of(self, dst_mod: str) -> str | None:
        best: tuple[str, str] | None = None
        for pkg, name in self.owner.items():
            if dst_mod == pkg or dst_mod.startswith(pkg + "."):
                if best is None or len(pkg) > len(best[0]):
                    best = (pkg, name)
        return best[1] if best else None


def build_mapping(manifest: dict[str, Any]) -> Mapping:
    mp = Mapping()
    for repo in manifest["repos"]:
        pkg = repo["pkg"]
        mp.owner[pkg] = repo["name"]
        for src_path, dst_rel in repo["roots"].items():
            s = src_path.rstrip("/")
            dst_clean = str(dst_rel or "").rstrip("/")
            if src_path.endswith("/"):
                src_mod = s.replace("/", ".")
                dst_mod = f"{pkg}.{dst_clean.replace('/', '.')}" if dst_clean else pkg
            else:
                src_mod = s[: -len(".py")].replace("/", ".")
                base = dst_clean[: -len(".py")] if dst_clean.endswith(".py") else dst_clean
                dst_mod = f"{pkg}.{base.replace('/', '.')}" if base else pkg
            mp.add(src_mod, dst_mod)
        for src_path, dst_rel in (repo.get("vendored") or {}).items():
            src_mod = src_path[: -len(".py")].replace("/", ".") if src_path.endswith(".py") \
                else src_path.rstrip("/").replace("/", ".")
            base = str(dst_rel).rstrip("/")
            if base.endswith(".py"):
                base = base[: -len(".py")]
            mp.add(src_mod, f"{pkg}.{base.replace('/', '.')}")
    mp.finalize()
    return mp


# ---------------------------------------------------------------------------
# 单文件导入改写
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Ref:
    src_mod: str        # 改写前的绝对源模块名
    dst_mod: str        # 改写后的目标模块名
    line: int


def _line_offsets(text: str) -> list[int]:
    """每行起始的 **UTF-8 字节**偏移（AST 的 col_offset 是字节偏移）。"""
    offs = [0]
    for line in text.splitlines(keepends=True):
        offs.append(offs[-1] + len(line.encode("utf-8")))
    return offs


def _resolve_abs(node: ast.ImportFrom, pkg_parts: list[str]) -> str | None:
    if node.level == 0:
        return node.module or None
    base = pkg_parts[: len(pkg_parts) - (node.level - 1)]
    if node.module:
        base = base + node.module.split(".")
    return ".".join(base) if base else None


def rewrite_source(text: str, src_module: str, is_pkg: bool, mp: Mapping,
                   *, root_owner: str) -> tuple[str, list[Ref], list[str]]:
    """返回 (新文本, 引用列表, 问题列表)。"""
    tree = ast.parse(text)
    pkg_parts = src_module.split(".") if is_pkg else src_module.split(".")[:-1]
    offs = _line_offsets(text)
    edits: list[tuple[int, int, str]] = []
    refs: list[Ref] = []
    problems: list[str] = []

    def off(lineno: int, col: int) -> int:
        return offs[lineno - 1] + col

    def indent_at(lineno: int) -> str:
        line = text.splitlines()[lineno - 1]
        return line[: len(line) - len(line.lstrip())]

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            parts, changed = [], False
            for a in node.names:
                m = mp.map(a.name)
                if m:
                    refs.append(Ref(a.name, m, node.lineno))
                    changed = True
                else:
                    m = a.name
                parts.append(m + (f" as {a.asname}" if a.asname else ""))
            if changed:
                edits.append((off(node.lineno, node.col_offset), off(node.end_lineno, node.end_col_offset),
                              "import " + ", ".join(parts)))
        elif isinstance(node, ast.ImportFrom):
            abs_mod = _resolve_abs(node, pkg_parts)
            if not abs_mod or not abs_mod.startswith("zjnote"):
                continue
            groups: dict[str, list[str]] = {}
            order: list[str] = []
            ok = True
            for a in node.names:
                full = abs_mod if a.name == "*" else f"{abs_mod}.{a.name}"
                mapped = mp.map(full)
                if mapped is None and abs_mod == "zjnote" and a.name.startswith("__"):
                    mapped = f"{root_owner}.{a.name}"          # from zjnote import __version__
                if mapped is None:
                    problems.append(f"{src_module}:{node.lineno} 无法映射 {full}")
                    ok = False
                    continue
                parent, _, base = mapped.rpartition(".")
                if not parent:
                    problems.append(f"{src_module}:{node.lineno} 映射结果没有包前缀：{mapped}")
                    ok = False
                    continue
                refs.append(Ref(full, mapped, node.lineno))
                if parent not in groups:
                    groups[parent] = []
                    order.append(parent)
                groups[parent].append(base + (f" as {a.asname}" if a.asname else ""))
            if not ok or not groups:
                continue
            if len(order) == 1:
                new = f"from {order[0]} import " + ", ".join(groups[order[0]])
            else:
                ind = indent_at(node.lineno)
                new = ("\n" + ind).join(f"from {p} import " + ", ".join(groups[p]) for p in order)
            edits.append((off(node.lineno, node.col_offset), off(node.end_lineno, node.end_col_offset), new))

    # __import__("zjnote.x") / importlib.import_module("zjnote.x") 也是真导入
    docstrings: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = getattr(node, "body", None) or []
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) \
                    and isinstance(body[0].value.value, str):
                docstrings.add(id(body[0].value))
    if True:
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                fn = node.func
                is_dyn = (isinstance(fn, ast.Name) and fn.id == "__import__") or \
                         (isinstance(fn, ast.Attribute) and fn.attr == "import_module")
                if not is_dyn or not node.args:
                    continue
                arg = node.args[0]
                if not (isinstance(arg, ast.Constant) and isinstance(arg.value, str)):
                    continue
                mapped = mp.map(arg.value.strip())
                if mapped is None:
                    continue
                refs.append(Ref(arg.value.strip(), mapped, node.lineno))
                raw = raw_text_span(arg, text, offs)
                q = raw[0] if raw and raw[0] in "'\"" else '"'
                edits.append((off(arg.lineno, arg.col_offset), off(arg.end_lineno, arg.end_col_offset),
                              f"{q}{mapped}{q}"))
            elif isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) in docstrings:
                val = node.value
                if "zjnote." not in val:
                    continue
                def _sub(m: re.Match) -> str:
                    tgt = mp.map(m.group(0))
                    return tgt if tgt else m.group(0)
                new_val = re.sub(r"\bzjnote(?:\.[A-Za-z_]\w*)+", _sub, val)
                if new_val != val:
                    edits.append((off(node.lineno, node.col_offset), off(node.end_lineno, node.end_col_offset),
                                  _requote(raw_text_span(node, text, offs), val, new_val)))

    data = text.encode("utf-8")
    for start, end, rep in sorted(edits, key=lambda e: e[0], reverse=True):
        data = data[:start] + rep.encode("utf-8") + data[end:]
    new_text = data.decode("utf-8")

    # 遗留引用门（AST 判定，不看文档示例）
    try:
        ntree = ast.parse(new_text)
        for n in ast.walk(ntree):
            mods: list[str] = []
            if isinstance(n, ast.Import):
                mods = [a.name for a in n.names]
            elif isinstance(n, ast.ImportFrom):
                mods = [n.module or ""]
            elif isinstance(n, ast.Call):
                fn = n.func
                if ((isinstance(fn, ast.Name) and fn.id == "__import__")
                        or (isinstance(fn, ast.Attribute) and fn.attr == "import_module")) and n.args \
                        and isinstance(n.args[0], ast.Constant) and isinstance(n.args[0].value, str):
                    mods = [n.args[0].value]
            for m in mods:
                if m == "zjnote" or m.startswith("zjnote."):
                    problems.append(f"{src_module}:{getattr(n, 'lineno', '?')} 仍有 zjnote 导入残留：{m}")
    except SyntaxError as e:
        problems.append(f"{src_module} 改写后语法错误：{e}")
    return new_text, refs, problems


def raw_text_span(node: ast.AST, text: str, offs: list[int]) -> str:
    data = text.encode("utf-8")
    return data[offs[node.lineno - 1] + node.col_offset:
                offs[node.end_lineno - 1] + node.end_col_offset].decode("utf-8")


def _requote(raw: str, old_val: str, new_val: str) -> str:
    """把 span 里的旧字符串内容换成新内容（保留原有引号与前缀 r/b/f）。"""
    idx = raw.find(old_val)
    if idx < 0:
        return raw
    return raw[:idx] + new_val + raw[idx + len(old_val):]


# ---------------------------------------------------------------------------
# 收集仓内文件
# ---------------------------------------------------------------------------

@dataclass
class FilePlan:
    src: Path
    dst: Path                      # 相对 package_root
    module: str                    # 源模块名（数据/非 py 为空）
    is_pkg: bool = False


def collect_files(repo: dict[str, Any], manifest: dict[str, Any]) -> list[FilePlan]:
    """收集仓内文件计划：**同一 dst 只保留一条**（roots 之间重叠时以先出现者为准）。"""
    plans: dict[str, FilePlan] = {}
    skip_cli = set((manifest.get("excluded") or {}).get("cli_drivers") or [])
    skip_extra = set(repo.get("exclude") or [])
    base = SRC.parent

    def add(plan: FilePlan) -> None:
        key = norm_rel(str(plan.dst))
        plans.setdefault(key, FilePlan(plan.src, Path(key) if key else Path("."),
                                       plan.module, plan.is_pkg))

    for src_rel, dst_rel in repo["roots"].items():
        s = base / src_rel.rstrip("/")
        dst_clean = norm_rel(dst_rel)              # "" = 包根
        dst_root = Path(dst_clean) if dst_clean else Path(".")
        if src_rel.endswith("/"):
            for f in sorted(s.rglob("*")):
                if f.is_dir() or "__pycache__" in f.parts:
                    continue
                rel = f.relative_to(s)
                if str(f.relative_to(base)) in skip_cli or str(f.relative_to(base)) in skip_extra:
                    continue
                if f.suffix != ".py":
                    add(FilePlan(f, dst_root / rel, ""))
                    continue
                if rel.name == "__init__.py" and rel.parent == Path(".") and not dst_clean:
                    continue                       # 包根 __init__ 由生成器统一写（否则同名 dst 两条记录）
                mod_parts = list(rel.with_suffix("").parts)
                if mod_parts[-1] == "__init__":
                    mod_parts = mod_parts[:-1]
                src_mod = ".".join([src_rel.rstrip("/").replace("/", ".")] + mod_parts)
                add(FilePlan(f, dst_root / rel, src_mod, rel.name == "__init__.py"))
        else:
            if src_rel in skip_cli or src_rel in skip_extra:
                continue
            add(FilePlan(s, dst_root, src_rel[: -len(".py")].replace("/", ".")))
    return [plans[k] for k in sorted(plans)]


# ---------------------------------------------------------------------------
# 生成
# ---------------------------------------------------------------------------

def _sha256(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _pyproject(repo: dict[str, Any], meta: dict[str, Any], version: str, data_files: list[str]) -> str:
    ext = repo.get("external") or {}
    req = list(ext.get("required") or [])
    deps = [f"labs-{d}=={version}" for d in repo["deps"]] + req
    dep_lines = "\n".join(f'    "{d}",' for d in deps)
    opt = ext.get("optional") or {}
    opt_txt = ""
    if opt:
        blocks = []
        for name, items in opt.items():
            inner = "\n".join(f'    "{i}",' for i in items)
            blocks.append(f"{name} = [\n{inner}\n]")
        opt_txt = "\n[project.optional-dependencies]\n" + "\n".join(blocks) + "\n"
    pkg = repo["pkg"]
    pkg_data_txt = ""
    if data_files:
        listing = ", ".join(json.dumps(x) for x in data_files)
        pkg_data_txt = f'"{pkg}" = [{listing}]'
    homepage = homepage_for(repo, meta)
    requires_python = str(meta.get("python_requires") or "").strip() or ">=3.11"
    lic = _license_id(repo, meta)
    lic_line = ""
    if str(repo.get("license") or "").strip():
        lic_line = f'license = {{ text = "{lic}" }}\n'
    return f'''# {GEN_NOTE}
[build-system]
requires = ["setuptools>=68"]
build-backend = "setuptools.build_meta"

[project]
name = "labs-{repo["name"]}"
version = "{version}"
description = {json.dumps(repo.get("title", ""), ensure_ascii=False)}
readme = "README.md"
requires-python = "{requires_python}"
{lic_line}authors = [{{name = "zjnote contributors"}}]
classifiers = [
    "Programming Language :: Python :: 3",
    "Operating System :: OS Independent",
    "Topic :: Text Processing",
]
dependencies = [
{dep_lines}
]
{opt_txt}
[project.urls]
Homepage = "{homepage}"

[tool.setuptools]
package-dir = {{"" = "src"}}

[tool.setuptools.packages.find]
where = ["src"]

[tool.setuptools.package-data]
{pkg_data_txt}

[tool.pytest.ini_options]
testpaths = ["tests"]
addopts = "-q"
'''


def _readme(repo: dict[str, Any], meta: dict[str, Any], version: str, files: list[FilePlan]) -> str:
    # 自定义/详版 README（opensource/repos-readme/<name>.md）：有则优先使用，避免生成器把 README 写回简版
    custom = Path(__file__).resolve().parent / "repos-readme" / f"labs-{repo['name']}.md"
    if custom.is_file():
        return custom.read_text(encoding="utf-8").rstrip() + "\n"
    pkg = repo["pkg"]
    deps = repo["deps"]
    install_dep = ""
    if deps:
        install_dep = "\n".join(
            f"pip install -e ../labs-{d}   # 依赖仓（或 pip install labs-{d}）" for d in deps) + "\n"
    msgs = "\n".join(f"- `{x}`" for x in repo.get("api") or [])
    n_py = sum(1 for f in files if f.src.suffix == ".py")
    n_line = sum(len(f.src.read_text(encoding="utf-8", errors="replace").splitlines())
                 for f in files if f.src.suffix == ".py")
    extras = list((repo.get("external") or {}).get("optional") or {})
    extras_line = ""
    if extras:
        extras_line = ('可选增强：`pip install "labs-%s[%s]"`\n' % (repo["name"], ",".join(extras)))
    dep_txt = "、".join("labs-" + d for d in deps) if deps else "无（仅标准库）"
    first_api = (repo.get("api") or ["（见下）"])[0].split(":")[0]
    return f'''# labs-{repo["name"]} — {repo.get("title", pkg)}

{repo.get("summary", "").strip()}

- 版本：`{version}`（与主仓 zjnote 同源）
- 包名：`{pkg}`（{n_py} 个模块 / 约 {n_line} 行）
- 依赖：{dep_txt}
- 许可：{_license_id(repo, meta)}（见 `LICENSE` / `NOTICE`）

## 安装

```bash
# ① 从源码（本仓 + 同级依赖仓）
{install_dep}pip install -e .
# ② 已发布到索引时
pip install labs-{repo["name"]}
```

{extras_line}
## 快速开始

{repo.get("quickstart", "").strip()}

## 公开接口

{msgs}

## 自检（不联网、不动你的知识库）

```bash
python -m {pkg} --selftest      # 内置冒烟自检
python -m pytest tests -q       # 契约测试（用合成 PDF fixture，绝不读你的 papers/）
```

## 来源与维护

本仓是主仓 **zjnote**（本地科研知识库）的**派生快照**：`opensource/build_repos.py` 从
`zjnote/` 的同名模块复制，并把仓内导入改写为绝对 `labs_*` 形式（相对导入 → 绝对导入）。
生成记录见 `.generated.json`（schema 2：源 commit + `source_dirty`、逐文件 `dst_sha256`（产物哈希）
+ 可选 `src_sha256`、来源类别 `kind`、依赖映射、改动点）。
主仓是唯一真源：bug 修在主仓，重跑生成器再发布。
'''


def _main_module(repo: dict[str, Any]) -> str:
    pkg = repo["pkg"]
    # 生成时的 f-string 坑（第四十六轮实测事故）：模板本身是 f-string，
    # 生成物里想保留 `{__version__}` 必须写成 `{{__version__}}`，并且**包名要在生成时插进去**，
    # 否则生成物里留下未定义变量 `pkg` → `python -m labs_x --selftest` 直接 NameError。
    head = 'print(f"' + pkg + ' {__version__} 自检")'
    body = "\n".join(("    " + ln) if ln.strip() else ln
                     for ln in (repo.get("selftest") or "pass").strip().splitlines())
    return f'''"""{pkg} 命令行入口：仅提供 `--selftest`（不联网、不写库）。"""
from __future__ import annotations

import sys

from {pkg} import __version__


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] not in ("--selftest", "-s"):
        print("用法: python -m {pkg} --selftest")
        return 2
    {head}
{body}
    print("OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
'''


def _install_dev(repo: dict[str, Any]) -> str:
    lines = ["#!/bin/sh", "# 源码模式：先装同级目录里的依赖仓（存在才装），再装本仓。", "set -e",
             "cd \"$(dirname \"$0\")\""]
    for d in repo["deps"]:
        lines.append(f'if [ -d "../labs-{d}" ]; then pip install -e "../labs-{d}"; fi')
    lines.append('pip install -e .')
    return "\n".join(lines) + "\n"


def _notice(repo: dict[str, Any], meta: dict[str, Any], version: str) -> str:
    ext = repo.get("external") or {}
    req = ext.get("required") or []
    opt = ext.get("optional") or {}
    lic = _license_id(repo, meta)
    lines = [f"labs-{repo['name']} {version}", "",
             f"本仓许可：**{lic}**（Copyright (c) {meta.get('copyright')}）。", ""]
    if str(repo.get("license") or "").strip():
        lines += [f"本仓代码派生自主仓 zjnote 的 MIT 原创代码；按 L1-B 决策，"
                  f"labs-{repo['name']} 作为 zjnote 阅读器子仓按 {lic} 分发（MIT 允许与 AGPL 组合/再许可）。",
                  f"与 PyMuPDF 一起分发时，组合物按 {lic} 履行义务；完整对应源码见本仓/主仓/离线包。", ""]
    if req:
        lines += ["运行时第三方依赖（各自许可由其项目提供，本仓不内联其代码）：", ""]
        lines += [f"  - {d}" for d in req]
        lines.append("")
    if opt:
        lines += ["可选增强依赖：", ""]
        for name, items in opt.items():
            lines.append(f"  - [{name}] " + ", ".join(items))
        lines.append("")
    if repo.get("vendored"):
        lines += ["内置副本（逐字节复制，仅改变位置，未改写逻辑）：", ""]
        lines += [f"  - {k} → {v}" for k, v in repo["vendored"].items()]
        lines.append("")
    if str(repo.get("license") or "").startswith("AGPL"):
        lines += ["许可边界：本仓按 AGPL-3.0-or-later 分发；PyMuPDF(fitz) 为 AGPL-3.0-or-later"
                  "（或 Artifex 商业许可），是 v1.53.0 L1-B 的**核心依赖**，随本仓/离线包分发。",
                  "AGPL 源码提供：本仓源码 + 主仓 https://github.com/zjnote/zjnote + 离线包内源码；"
                  "网络交互按 AGPL §13 提供对应源码。",
                  "PDFium 由 pypdfium2 提供（Apache-2.0 / BSD-3-Clause），本仓只依赖不内联。", ""]
    else:
        lines += ["许可边界：本仓为 MIT；PyMuPDF（AGPL）不在本仓依赖内、不随本仓分发；"
                  "若与 zjnote 阅读器/离线包组合使用，组合物按 AGPL-3.0-or-later 履行义务。",
                  "PDFium 由 pypdfium2 提供（Apache-2.0 / BSD-3-Clause），本仓只依赖不内联。", ""]
    return "\n".join(lines)


def record_file(records: dict[str, dict[str, Any]], *, dst: str, kind: str, dst_sha256: str,
                src: str | None = None, src_sha256: str | None = None,
                rewritten: bool = False) -> None:
    """写入一条 `files[]` 记录：**同一 dst 只保留一条**（后写覆盖先写），sha 语义单一。

    · `dst_sha256`：子仓产物哈希（唯一权威，消费方按它复算）
    · `src_sha256`：主仓源文件当次读入内容的哈希（可选；`generated` 条目没有）
    · `sha256`：`dst_sha256` 的兼容别名（旧消费方 T-04 仍按它读；下一轮可删）
    """
    if kind not in KINDS:
        raise ValueError(f"未知 kind：{kind!r}（合法值：{KINDS}）")
    rel = norm_rel(dst)
    if not rel:
        raise ValueError("dst 不能为空")
    rec: dict[str, Any] = {"dst": rel, "kind": kind}
    if src is not None:
        rec["src"] = norm_rel(src)
        if src_sha256 is not None:
            rec["src_sha256"] = src_sha256
    rec["dst_sha256"] = dst_sha256
    rec["sha256"] = dst_sha256
    if rewritten:
        rec["rewritten"] = True
    records[rel] = rec


def ordered_records(records: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """按 dst 排序输出（确定性清单，`--check` 双跑才稳定）。"""
    return [records[k] for k in sorted(records)]


def emit_repo(repo: dict[str, Any], manifest: dict[str, Any], mp: Mapping,
              version: str, out_root: Path) -> dict[str, Any]:
    meta = manifest["meta"]
    pkg = repo["pkg"]
    repo_dir = out_root / f"labs-{repo['name']}"
    pkg_dir = repo_dir / "src" / pkg
    if repo_dir.exists():
        shutil.rmtree(repo_dir)
    pkg_dir.mkdir(parents=True)

    files = collect_files(repo, manifest)
    refs: list[Ref] = []
    problems: list[str] = []
    records: dict[str, dict[str, Any]] = {}
    data_files: list[str] = []

    def rec(dst_rel: str, kind: str, *, src_rel: str | None = None,
            rewritten: bool = False) -> None:
        """记录一条产物：dst_sha256 一律取**已落盘的产物**，不与源 sha 混用。"""
        p = repo_dir / norm_rel(dst_rel)
        srcp = (ROOT / norm_rel(src_rel)) if src_rel else None
        record_file(records, dst=dst_rel, kind=kind, dst_sha256=_sha256(p),
                    src=src_rel,
                    src_sha256=_sha256(srcp) if (srcp is not None and srcp.is_file()) else None,
                    rewritten=rewritten)

    # patches：按文件名索引，且必须唯一命中
    patches: dict[str, list[dict]] = {}
    for pt in repo.get("patches") or []:
        patches.setdefault(pt["file"], []).append(pt)
    hits = {k: 0 for k in patches}

    refs_by_file: dict[str, list[Ref]] = {}
    for fp in files:
        dst = pkg_dir / fp.dst
        dst.parent.mkdir(parents=True, exist_ok=True)
        src_rel = str(fp.src.relative_to(ROOT))
        if fp.src.suffix != ".py" or not fp.module:
            shutil.copy2(fp.src, dst)
            rec(str(dst.relative_to(repo_dir)), KIND_SOURCE, src_rel=src_rel)
            continue
        orig = fp.src.read_text(encoding="utf-8")
        text = orig
        for pt in patches.get(fp.src.name, []):
            hits[fp.src.name] += 1
            if pt["find"] not in text:
                problems.append(f"patch 未命中：{fp.src.name} ← {pt['find'][:60]!r}")
                continue
            text = text.replace(pt["find"], pt["replace"], 1)
        new_text, r, p = rewrite_source(text, fp.module, fp.is_pkg, mp, root_owner="labs_core")
        refs += r
        refs_by_file[fp.module] = r
        problems += p
        dst.write_text(new_text, encoding="utf-8")
        rec(str(dst.relative_to(repo_dir)), KIND_SOURCE, src_rel=src_rel,
            rewritten=(new_text != orig))
    for name, n in hits.items():
        if n != 1:
            problems.append(f"patch 目标 {name} 命中 {n} 次（应为 1）")

    # 随包数据
    for src_rel, dst_rel in (repo.get("data") or {}).items():
        s = SRC.parent / src_rel
        d = pkg_dir / dst_rel
        if s.is_dir():
            shutil.copytree(s, d, dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__"))
            for f in sorted(d.rglob("*")):
                if f.is_file():
                    data_files.append(str(f.relative_to(pkg_dir)))
                    # 源路径用 norm_rel 拼（历史 bug：src_rel 自带尾斜杠 → 双斜杠重复记录）
                    rec(str(f.relative_to(repo_dir)), KIND_DATA,
                        src_rel=norm_rel(src_rel, f.relative_to(d)))
        else:
            d.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(s, d)
            data_files.append(str(d.relative_to(pkg_dir)))
            rec(str(d.relative_to(repo_dir)), KIND_DATA, src_rel=norm_rel(src_rel))

    # 内置副本
    for src_rel, dst_rel in (repo.get("vendored") or {}).items():
        s = SRC.parent / src_rel
        d = pkg_dir / dst_rel
        d.parent.mkdir(parents=True, exist_ok=True)
        src_mod = src_rel[: -len(".py")].replace("/", ".")
        orig = s.read_text(encoding="utf-8")
        new_text, r, p = rewrite_source(orig, src_mod, False, mp, root_owner="labs_core")
        refs += r
        refs_by_file[src_mod] = r
        problems += p
        d.write_text(new_text, encoding="utf-8")
        rec(str(d.relative_to(repo_dir)), KIND_VENDORED, src_rel=src_rel,
            rewritten=(new_text != orig))
        init = d.parent / "__init__.py"
        if not init.exists():
            init.write_text(f'"""内置副本（逐字节来自主仓 {src_rel}，仅换位置）。"""\n', encoding="utf-8")
            rec(str(init.relative_to(repo_dir)), KIND_GENERATED)

    # 包根 __init__.py / __main__.py
    init_txt = (f'"""{repo.get("title", pkg)}（{pkg}）。\n\n{repo.get("summary", "").strip()}\n\n'
                f'{GEN_NOTE}\n"""\n__version__ = "{version}"\n')
    (pkg_dir / "__init__.py").write_text(init_txt, encoding="utf-8")
    (pkg_dir / "__main__.py").write_text(_main_module(repo), encoding="utf-8")
    for name in ("__init__.py", "__main__.py"):
        rec(f"src/{pkg}/{name}", KIND_GENERATED)

    # 打包元数据与文档
    (repo_dir / "pyproject.toml").write_text(_pyproject(repo, meta, version, data_files), encoding="utf-8")
    (repo_dir / "README.md").write_text(_readme(repo, meta, version, files), encoding="utf-8")
    if str(repo.get("license") or "").startswith("AGPL"):
        if not AGPL_FILE.is_file():
            raise SystemExit(f"缺 AGPL 文本：{AGPL_FILE}")
        (repo_dir / "LICENSE").write_text(AGPL_FILE.read_text(encoding="utf-8"), encoding="utf-8")
    else:
        (repo_dir / "LICENSE").write_text(
            LICENSE_MIT.format(copyright=meta.get("copyright", "zjnote contributors")), encoding="utf-8")
    (repo_dir / "NOTICE").write_text(_notice(repo, meta, version), encoding="utf-8")
    (repo_dir / "install-dev.sh").write_text(_install_dev(repo), encoding="utf-8")
    (repo_dir / "install-dev.sh").chmod(0o755)

    # 契约测试（手写在 opensource/contracts/）
    tdir = repo_dir / "tests"
    tdir.mkdir()
    for name, dst_name in ((f"{repo['name']}.test.py", "test_contract.py"), ("_fixtures.py", "fixtures.py")):
        srcf = OS_DIR / "contracts" / name
        if srcf.exists():
            shutil.copy2(srcf, tdir / dst_name)
    if not (tdir / "test_contract.py").exists():
        problems.append(f"缺少契约测试 opensource/contracts/{repo['name']}.test.py")

    # ---- 依赖门 ----
    declared = set(repo["deps"])
    allow = repo.get("allow_upward") or []

    def allowed(file_mod: str, ref: Ref) -> bool:
        for a in allow:
            if a.get("from") and not (file_mod == a["from"] or file_mod.startswith(a["from"] + ".")):
                continue
            if a.get("to") and not (ref.src_mod == a["to"] or ref.src_mod.startswith(a["to"] + ".")):
                continue
            return True
        return False

    actual: set[str] = set()          # 所有被引用的其它仓
    required: set[str] = set()        # 其中"必需"的（不是 allow_upward 的可选增强）
    upward: list[str] = []
    for file_mod, fl in refs_by_file.items():
        for ref in fl:
            owner = mp.repo_of(ref.dst_mod)
            if owner is None or owner == repo["name"]:
                continue
            actual.add(owner)
            if allowed(file_mod, ref):
                continue
            required.add(owner)
            if owner not in declared:
                upward.append(f"{file_mod}:{ref.line} {ref.src_mod} → {ref.dst_mod}（仓 {owner}）")
    missing = required - declared
    extra = declared - actual
    if missing:
        problems.append(f"依赖声明缺项：仓内实际用到 {sorted(missing)}，但 deps 里没有")
    if extra:
        problems.append(f"依赖声明多余：deps 写了 {sorted(extra)}，仓内并未引用（虚报依赖）")
    if upward:
        problems.append("未声明的上行引用：" + "; ".join(upward))

    ordered = ordered_records(records)
    dsts = [r["dst"] for r in ordered]
    if len(set(dsts)) != len(dsts):                        # 生成器自检：清单无重复 dst
        dup = sorted({d for d in dsts if dsts.count(d) > 1})
        problems.append(f"清单出现重复 dst（生成器 bug）：{dup[:5]}")

    (repo_dir / ".generated.json").write_text(json.dumps({
        "note": GEN_NOTE,
        "schema_version": SCHEMA_VERSION,
        "sha_semantics": SHA_SEMANTICS,
        "repo": f"labs-{repo['name']}",
        "package": pkg,
        "version": version,
        # **在写任何产物之前**取一次（见 main 里的 _snapshot_source_state）：
        # 否则先写出的仓把工作树弄脏，后写的仓就全被记成 dirty=True（实测踩过）。
        "source_commit": _SOURCE_COMMIT,
        "source_dirty": _SOURCE_DIRTY,
        "deps": repo["deps"],
        "actual_deps": sorted(actual),
        "allow_upward": allow,
        "patches": repo.get("patches") or [],
        "files": ordered,
    }, ensure_ascii=False, indent=1), encoding="utf-8")

    return {"repo": repo["name"], "files": len(ordered), "problems": problems,
            "actual_deps": sorted(actual)}


_SOURCE_COMMIT = ""
_SOURCE_DIRTY = True


def _snapshot_source_state() -> tuple[str, bool]:
    """**写出任何产物之前**快照主仓状态（commit + 是否 dirty）。

    两个细节（实测都踩过）：
    · `source_commit` 取"最后一个**非生成物**提交"——否则提交生成物本身会让 commit 前进，
      下一次生成又与上次不同，永远收敛不到稳定值；
    · `source_dirty` 排除 `opensource/repos/`（生成物自身不算"源不干净"），
      否则生成完一次就永远是 dirty=True。
    """
    commit = _git(["log", "-1", "--format=%H", "--", ".",
                   ":(exclude)opensource/repos"]).strip()
    dirty = bool(_git(["status", "--porcelain", "--", ".",
                       ":(exclude)opensource/repos"]).strip())
    return commit, dirty


def _git(args: list[str]) -> str:
    try:
        return subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True,
                              check=False).stdout
    except Exception:                                    # pragma: no cover
        return ""


# ---------------------------------------------------------------------------
# 校验 / 对比
# ---------------------------------------------------------------------------

def tree_digest(root: Path) -> dict[str, str]:
    """目录指纹。`.generated.json` 里的 `source_commit/source_dirty` **不参与**判定：
    它们每次提交都会变（鸡生蛋），而真正要防漂移的是文件清单/sha256/补丁/依赖声明。"""
    import json as _json
    out = {}
    for f in sorted(root.rglob("*")):
        if not f.is_file() or "__pycache__" in f.parts:
            continue
        rel = str(f.relative_to(root))
        if rel.endswith(".generated.json"):
            d = _json.loads(f.read_text(encoding="utf-8"))
            d.pop("source_commit", None)
            d.pop("source_dirty", None)
            out[rel] = hashlib.sha256(_json.dumps(d, ensure_ascii=False, sort_keys=True)
                                      .encode("utf-8")).hexdigest()
            continue
        out[rel] = _sha256(f)
    return out


def compare(a: Path, b: Path) -> list[str]:
    ta, tb = tree_digest(a), tree_digest(b)
    diffs: list[str] = []
    for k in sorted(set(ta) - set(tb)):
        diffs.append(f"多出：{k}")
    for k in sorted(set(tb) - set(ta)):
        diffs.append(f"缺少：{k}")
    for k in sorted(set(ta) & set(tb)):
        if ta[k] != tb[k]:
            diffs.append(f"不一致：{k}")
    return diffs


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="只读校验已提交的 repos/ 是否与生成结果一致")
    ap.add_argument("--only", default="", help="只处理这些仓（逗号分隔）")
    ap.add_argument("--out", default="", help="输出目录（默认 opensource/repos）")
    ap.add_argument("--print-matrix", action="store_true", help="打印依赖矩阵并写 audit/dependency-matrix.md")
    args = ap.parse_args(argv)

    global _SOURCE_COMMIT, _SOURCE_DIRTY
    _SOURCE_COMMIT, _SOURCE_DIRTY = _snapshot_source_state()

    manifest = load_manifest()
    mp = build_mapping(manifest)
    version = read_version()

    # 清单/主仓契约一致性门（X-01 python_requires 同口径、G-03/G-04 homepage 无占位）
    contract = manifest_problems(manifest)
    if contract:
        print(f"✗ repos.yml / 主仓契约不一致（{len(contract)} 处）")
        for p in contract:
            print(f"    - {p}")
        return 1

    repos = manifest["repos"]
    if args.only:
        want = {x.strip() for x in args.only.split(",") if x.strip()}
        repos = [r for r in repos if r["name"] in want]

    out_root = Path(args.out) if args.out else REPOS_DIR
    tmp: Path | None = None
    if args.check:
        tmp = Path(tempfile.mkdtemp(prefix="labs-check-"))
        out_root = tmp
    out_root.mkdir(parents=True, exist_ok=True)

    results, failed = [], False
    for repo in repos:
        res = emit_repo(repo, manifest, mp, version, out_root)
        results.append(res)
        if res["problems"]:
            failed = True
            print(f"✗ labs-{res['repo']}: {len(res['problems'])} 个问题")
            for p in res["problems"]:
                print(f"    - {p}")
        else:
            print(f"✓ labs-{res['repo']}: {res['files']} 个文件，实际依赖 {res['actual_deps'] or '无'}")

    matrix = ["# 子仓依赖矩阵（自动生成，勿手改）", "", f"- 主仓版本：`{version}`",
              "- 生成：`python3 opensource/build_repos.py`；校验：`--check`",
              f"- 源 commit：`{_git(['rev-parse', 'HEAD']).strip()[:12]}`", "",
              "| 子仓 | 包名 | 实际依赖（由 import 实测） | 声明 deps | 允许的上行引用（可选增强） |",
              "|---|---|---|---|---|"]
    for res in results:
        repo = next(x for x in manifest["repos"] if x["name"] == res["repo"])
        up = "; ".join(f"`{a['from']}`→`{a['to']}`（{a['why']}）" for a in repo.get("allow_upward") or []) or "—"
        matrix.append(f"| labs-{res['repo']} | `{repo['pkg']}` | {', '.join(res['actual_deps']) or '—'} | "
                      f"{', '.join(repo['deps']) or '—'} | {up} |")
    if args.print_matrix:
        print("\n".join(matrix))
        if not args.check:
            (OS_DIR / "audit").mkdir(exist_ok=True)
            (OS_DIR / "audit" / "dependency-matrix.md").write_text("\n".join(matrix) + "\n", encoding="utf-8")

    if args.check:
        assert tmp is not None
        diffs = compare(REPOS_DIR, tmp)
        shutil.rmtree(tmp, ignore_errors=True)
        if diffs:
            print(f"✗ repos/ 与生成结果不一致（{len(diffs)} 处），请重跑 build_repos.py")
            for d in diffs[:40]:
                print("    -", d)
            return 1
        print(f"✓ repos/ 与生成结果一致（{len(repos)} 个仓）")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
