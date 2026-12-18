#!/usr/bin/env python3
"""scripts/r48_scripts_audit.py —— scripts/ 隔离面静态门禁（P1-9b / 第四十八轮 · D-11）。

## 它拦什么（三类违规，全部只看 AST/源码，不执行被扫脚本）

| 类 | 判据 | 为什么危险 |
|---|---|---|
| `writable_sqlite` | `sqlite3.connect(<库根>/data/index.sqlite)` 且无 `mode=ro`，也没走 `_guard.sqlite_rw` | 可写连接对真实库就是"一次笔误删一行" |
| `real_loader_write` | 无参 `load_settings()`（→ 真实库）+ 有内容写入证据 + 不用 `_guard` | 默认解析真库 + 默认会写 = 隔离缺口 |
| `default_apply` | ⓐ 有内容写入证据但**没有任何写开关**（默认就写）；ⓑ 有写开关但**没有 `--allow-real`**（一次 `--apply` 即可写真实库） | 用户红线"脚本默认不得写真实库" |

"内容写入证据"= `write_text/write_bytes/atomic_write/save_json/shutil.rmtree/os.remove/...`
的参数里出现内容路径关键词（papers/notes/bib/domains/meta.json/note.md/ref.bib/
translations/figures/data_dir/library_root/ROOT/settings），或 `execute("UPDATE|DELETE|INSERT …")`。
只写 `data/qa` 诊断报告的脚本不算内容写入（`_guard` docstring 的白名单口径）。

## 用法

```bash
python3 scripts/r48_scripts_audit.py                  # 人读表 + 汇总；有违规 exit 1
python3 scripts/r48_scripts_audit.py --json out.json  # 机读 JSON（CI 存档）
python3 scripts/r48_scripts_audit.py --rev HEAD       # 扫 git 修订（改前基线 / 回归对比）
python3 scripts/r48_scripts_audit.py --strict         # 连"遗留待迁移"也判 FAIL（未来 CI 目标）
python3 scripts/r48_scripts_audit.py --changed        # 只看工作区有改动的脚本（pre-commit 用）
```

退出码：`0` = 无违规；`1` = 有违规（或 `--strict` 下有遗留项）；`2` = 扫描本身出错
（语法错误/读不到文件——门禁自己坏了要显式报，不许静默放行）。

## 为什么要有 EXEMPT / LEGACY

`scripts/` 是历史工具仓，逐条重写业务逻辑风险远大于收益，所以本门禁是**棘轮**：
① 本轮已迁移的脚本永久纳入判据；② 明确不在本轮面的脚本登记 `EXEMPT`（带理由）；
③ 尚未迁移的写风险脚本登记 `LEGACY`（带理由 + 任务号），`--strict` 下会让它们变红。
任何**新增**脚本都不会落进 EXEMPT/LEGACY —— 新代码必须一开始就守口径。
"""
from __future__ import annotations

import argparse
import ast
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"

# ---------------------------------------------------------------------------
# 豁免与遗留（每条都要有理由；新增条目请同时更新 .work/r48/analysis/p1-scripts-isolation.md）
# ---------------------------------------------------------------------------

#: 本轮其它任务/既有工具占用，不在 P1-9b 写域（改它们会撞车）
EXEMPT_OTHER_AGENT = {
    "round47_snapshot.py": "task-1（P0-2 快照可复现）写域；且它以沙箱副本为真库，只读真库",
    "bench_round47.py": "round47 性能基线（既有工具，本轮不改）",
    "r53_gate_interactions.py": "v1.51 交互门禁：只写 .work 证据/临时 QA 截图，自起临时库；不写用户内容",
    "v151_ab_bench.py": "v1.51 A/B 基准：只写临时 JSON/临时库副本，不写用户内容",
    "offline_full_chain.py": "v1.53.9 离线包全链路门禁：--worker 在 /tmp 副本库跑；写操作仅临时库/证据目录；包目录只读并由 L5 指纹校验",
}

#: 只碰派生索引/报告/副本的脚本（不写用户内容），口径见模块 docstring
EXEMPT_OUT_OF_SCOPE = {
    "index_build.py": "只写 ~/.local/share/Library/index/kb.sqlite（派生物，库外）",
    "kb.py": "kb.sqlite 派生物（库外）",
    "search.py": "只读 kb.sqlite",
    "serve.py": "只读 kb.sqlite",
    "dashboard.py": "只写 data/qa 报告 HTML",
    "shots_v1120.py": "只写 data/qa 截图清单 JSON",
    "shots_v1130.py": "只写 data/qa 截图清单 JSON",
    "shots_v1140.py": "只写 data/qa 截图清单 JSON",
    "shots_v1150.py": "只写 data/qa 截图清单 JSON",
    "make_lib_copy.py": "用途就是造库副本：目标由 --dst 显式给出，写的是副本不是真库",
    "gc_profiles.py": "只删 .work/prof-* 临时 profile",
    "gc_storage.py": "只删 data/cache 派生缓存",
}

#: 尚未迁移的写风险脚本（残余风险，`--strict` 下判红）。理由 + 后续任务号必填。
EXEMPT_LEGACY = {
    "fetch_meta.py": "被 import_ 复用的辅助模块（写 meta.json/ref.bib），非独立入口；P2 迁移",
    "extract_ofc_meta.py": "交互式目录抽取工具（写 meta.json），P2 迁移",
    "qa_para_coverage.py": "写译文侧车但仅 --translate 显式开启；P2 统一接 guard",
    "fixture_verify.py": "A/B 夹具校验器（--analyze 才写 page_layout）；P2 迁移",
    "fig_geometry_ab.py": "A/B 比对器（--fresh 才重算）；P2 迁移",
    "drill_rehome.py": "迁移演练工具：只写 data/migrate/drill 沙箱副本（真库读取已改 sqlite_ro）",
}

#: 前缀豁免（本轮新工具 / e2e / perf）
EXEMPT_PREFIX = {
    "r48_": "本轮新工具（r48_isolate_probe / r48_perf_baseline / r48_release_audit）",
    "e2e_": "e2e 端到端夹具（按设计在临时库里跑）",
    "perf_": "性能探针（本轮既有工具）",
}

WRITE_SWITCHES = ("--apply", "--write", "--fix", "--prune", "--commit", "--yes", "--go")
GUARD_FUNCS = {"settings_for_script", "gate_write", "sqlite_ro", "sqlite_rw",
               "add_allow_real", "add_apply"}

#: 写调用（名字末段匹配）
WRITE_CALLS = {
    "write_text", "write_bytes", "atomic_write", "atomic_write_json", "save_json",
    "save_override", "translate_and_save", "write_sidecar", "unlink", "remove",
    "rmtree", "move", "copy", "copy2", "rename", "replace", "dump", "safe_dump",
}

#: 内容路径关键词（写调用参数/写入 SQL 附近出现即视为"内容写入证据"）
CONTENT_HINT = re.compile(
    r"(papers|notes/|notes\"|\bbib\b|domains|meta\.json|note\.md|ref\.bib|"
    r"translations|figures|data_dir|library_root|INDEX_DB|index\.sqlite|"
    r"taxonomy\.yaml|\bsettings\b|\bROOT\b)",
    re.I,
)
SQL_WRITE = re.compile(r"^\s*(INSERT|UPDATE|DELETE|DROP|CREATE|REPLACE)\b", re.I)

#: 诊断/报告类写目标（`data/qa/**`、`data/<name>.json` 等）不算"内容写入"
DIAG_TARGET = re.compile(
    r"(?:(?:data|data_dir)/|\.data_dir\)/)(?:qa|diag|cache|logs|migrate|duplicates|import)/"
    r"|(?:data|data_dir)/[A-Za-z0-9_.:-]+\.(json|jsonl|tsv|md|txt)"
    r"|notes/reports/"
)


# ---------------------------------------------------------------------------
# 单文件扫描
# ---------------------------------------------------------------------------

def _dotted(node: ast.AST) -> str:
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
    return ".".join(reversed(parts))


def _seg(src: str, node: ast.AST | None) -> str:
    if node is None:
        return ""
    try:
        return ast.get_source_segment(src, node) or ""
    except Exception:                                        # pragma: no cover
        return ""


def scan_source(src: str) -> dict:
    """返回单文件证据字典（不依赖文件系统）。语法错误向上抛。"""
    tree = ast.parse(src)
    ev: dict = {
        "noarg_load": [],
        "connects": [],           # [{line, arg, ro}]
        "content_writes": [],     # [{line, what}]
        "switches": [],           # 写开关字符串
        "write_switches": [],     # argparse 写开关 [{flag,line,dest}]
        "allow_real": False,
        "guard": [],              # 用到的 _guard 函数
        "parse_error": None,
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            d = _dotted(node.func)
            last = d.split(".")[-1]

            if d == "load_settings" or (last == "load_settings" and d.endswith("load_settings")):
                kws = [k.arg for k in node.keywords]
                if not node.args and "root" not in kws:
                    ev["noarg_load"].append(node.lineno)

            if last == "connect" and d.startswith("sqlite3"):
                arg = _seg(src, node.args[0]) if node.args else ""
                call_src = _seg(src, node)
                ev["connects"].append({
                    "line": node.lineno,
                    "arg": " ".join(arg.split()),
                    "ro": ("mode=ro" in call_src) or ("mode=ro" in arg),
                })

            if last in GUARD_FUNCS:
                ev["guard"].append(f"{last}:{node.lineno}")
            if last == "add_allow_real":
                ev["allow_real"] = True          # helper 即声明了 --allow-real
            if last == "add_apply":
                ev["switches"].append("--apply")  # helper 即声明了真写开关
            if last == "add_argument" and node.args:
                a0 = node.args[0]
                if isinstance(a0, ast.Constant) and isinstance(a0.value, str) \
                        and a0.value in ("--apply", "--fix", "--write", "--prune"):
                    dest = a0.value.lstrip("-")
                    kws = [k for k in node.keywords if k.arg == "dest"]
                    if kws and isinstance(kws[0].value, ast.Constant):
                        dest = str(kws[0].value.value)
                    ev["write_switches"].append({"flag": a0.value, "line": node.lineno,
                                                 "dest": dest})

            if last in WRITE_CALLS and not (last == "replace" and d != "os.replace"):
                seg = " ".join(_seg(src, a) for a in node.args)
                seg += " " + " ".join(_seg(src, k.value) for k in node.keywords)
                # 写入目标常是接收者（`mp.write_text(...)` 里 mp = ROOT/"papers"/...），必须一并看
                if isinstance(node.func, ast.Attribute):
                    seg += " " + (_seg(src, node.func.value) or "")
                seg_norm = re.sub(r"[\"'\s]", "", seg)   # 去掉引号/空白：`ROOT/"data"/"x.json"` → `ROOT/data/x.json`
                seg_check = seg_norm.replace("notes/reports/", "")   # 报告目录先剔除再判内容
                is_diag = bool(DIAG_TARGET.search(seg_norm)) and not re.search(
                    r"(papers|notes/|bib/|domains|translations|figures|meta\.json|note\.md|ref\.bib)",
                    seg_check, re.I)
                if CONTENT_HINT.search(seg) and not is_diag:
                    ev["content_writes"].append({"line": node.lineno, "what": last, "node": node})

            if last in ("execute", "executemany", "executescript") and node.args:
                seg = (_seg(src, node.args[0]) or "").strip()
                if SQL_WRITE.search(seg.strip("f\"' \n\t")):
                    ev["content_writes"].append({"line": node.lineno, "what": "SQL", "node": node})

        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            v = node.value.strip()
            if v in WRITE_SWITCHES or v.startswith("--apply") or v.startswith("--write"):
                ev["switches"].append(v)
            if v == "--allow-real":
                ev["allow_real"] = True
    ev["switches"] = sorted(set(ev["switches"]))
    _risk = dry_run_risk(tree, src, ev)
    ev["dry_risk"] = _risk
    ev["dry_ok"] = not _risk
    return ev


def scan_file(path: Path) -> dict:
    src = path.read_text(encoding="utf-8", errors="replace")
    try:
        return scan_source(src)
    except SyntaxError as e:
        return {"parse_error": f"{e.msg} (line {e.lineno})", "noarg_load": [], "connects": [],
                "content_writes": [], "switches": [], "allow_real": False, "guard": []}


# ---------------------------------------------------------------------------
# "dry-run 零写入"静态判定（P1-9b 事故后新增判据）
# ---------------------------------------------------------------------------

def _parents(tree: ast.AST) -> dict:
    par: dict = {}
    for node in ast.walk(tree):
        for ch in ast.iter_child_nodes(node):
            par[ch] = node
    return par


def _apply_vars(tree: ast.AST, src: str) -> set[str]:
    """收集"是否真写"的变量/属性名（如 `args.apply` / `a.fix` / `apply_`）。"""
    names: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Assign):
            continue
        tgt = node.targets[0]
        if isinstance(tgt, ast.Name):
            seg = _seg(src, node.value) or ""
            if "--apply" in seg and "sys.argv" in seg:
                names.add(tgt.id)
            if "--dry-run" in seg and "sys.argv" in seg:
                names.add(tgt.id)                # `dry = "--dry-run" in sys.argv`
            if ".dry_run" in seg:
                names.add(tgt.id)                # `dry = args.dry_run`
            if isinstance(node.value, ast.Call) and _dotted(node.value.func).endswith(".parse_args"):
                names.add(tgt.id + ".")          # 前缀匹配 args.apply / a.fix
    return names


def _test_mentions(test: ast.AST, src: str, names: set[str]) -> bool:
    seg = _seg(src, test) or ""
    if any(n in seg for n in names):
        return True
    return "apply" in seg or ".fix" in seg


def _enclosing_func(node: ast.AST, par: dict):
    n = node
    while n in par:
        n = par[n]
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            return n
    return None


def _guarded_by_apply(node: ast.AST, par: dict, src: str, names: set[str],
                      call_sites: dict) -> bool:
    """写入是否被 apply 开关挡住：①外层 if 测试 ②函数入口 `if not apply: return` ③调用点受挡。"""
    n = node
    while n in par:
        p = par[n]
        if isinstance(p, (ast.If, ast.IfExp)) and _test_mentions(p.test, src, names):
            return True
        n = p
    fn = _enclosing_func(node, par)
    if fn is not None:
        # ② 函数体内 `if not <apply>: ... return`（可在 try/for 里）或 `if dry_run: return`
        for stmt in ast.walk(fn):
            if not isinstance(stmt, ast.If) or stmt.lineno >= node.lineno:
                continue
            seg = _seg(src, stmt.test) or ""
            if not any(n in seg for n in names):
                continue
            early = ("not " in seg) or ("dry" in seg)
            if not early:
                continue
            if any(isinstance(x, (ast.Return, ast.Continue, ast.Break)) for x in ast.walk(stmt)):
                return True
        # ③ 该函数的所有调用点都受 apply 挡（如 apply_orphans() 只在 if a.apply: 里调）
        sites = [c for c in call_sites.get(fn.name, []) if c is not None]
        if sites:
            return all(_guarded_by_apply(c, par, src, names, {}) for c in sites)
    return False


def dry_run_risk(tree: ast.AST, src: str, ev: dict) -> list[dict]:
    """返回"dry-run 时仍会内容写入"的写点；空列表 = 通过。"""
    if not ev.get("write_switches") and not ev.get("switches"):
        return []                                # 没有 dry-run 概念（靠 class 3 管）
    names = _apply_vars(tree, src)
    if not names:
        return ev["content_writes"]              # 声明了开关但认不出变量 → 当作风险
    par = _parents(tree)
    # 预先收集函数调用点（用于 ③）
    call_sites: dict[str, list] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            f = node.func
            fname = f.id if isinstance(f, ast.Name) else (f.attr if isinstance(f, ast.Attribute) else "")
            if fname:
                call_sites.setdefault(fname, []).append(node)
    risks = []
    for w in ev["content_writes"]:
        node = w.get("node")
        if node is None:
            risks.append(w); continue
        if not _guarded_by_apply(node, par, src, names, call_sites):
            risks.append({k: v for k, v in w.items() if k != "node"})
    return risks


# ---------------------------------------------------------------------------
# 判据
# ---------------------------------------------------------------------------

def classify(name: str, ev: dict) -> list[dict]:
    """返回该文件的违规列表（不含豁免判定）。"""
    out: list[dict] = []
    guard_names = {g.split(":")[0] for g in ev["guard"]}
    has_ro_guard = bool({"sqlite_ro", "sqlite_rw"} & guard_names)
    has_write_guard = bool({"gate_write", "settings_for_script", "sqlite_rw"} & guard_names)
    writes = ev["content_writes"]

    # 类 1：可写 sqlite（真实库 index.sqlite）
    for c in ev["connects"]:
        if "index.sqlite" not in c["arg"]:
            continue
        if c["ro"] or has_ro_guard:
            continue
        out.append({"kind": "writable_sqlite", "file": name, "line": c["line"],
                    "evidence": c["arg"]})

    # 类 2：无参 load_settings（→真库）+ 内容写入 + 无 guard
    if ev["noarg_load"] and writes and not has_write_guard:
        out.append({"kind": "real_loader_write", "file": name,
                    "line": ev["noarg_load"][0],
                    "evidence": f"load_settings()@{ev['noarg_load'][0]} + "
                                f"{len(writes)} 处内容写入证据，无 _guard"})

    # 类 3：默认 apply / 写开关不受授权门禁
    if writes or ev.get("write_switches"):
        if not ev["switches"] and not ev.get("write_switches"):
            if writes:
                out.append({"kind": "default_apply", "file": name, "line": writes[0]["line"],
                            "evidence": f"无写开关即内容写（{writes[0]['what']}@{writes[0]['line']}）"})
        elif not ev["allow_real"]:
            line = (writes[0]["line"] if writes else (ev.get("write_switches") or [{}])[0].get("line", 0))
            out.append({"kind": "default_apply", "file": name, "line": line,
                        "evidence": f"有写开关 {ev['switches'] or [w['flag'] for w in ev['write_switches']]}"
                                    f" 但无 --allow-real"})

    # 类 4：dry-run 仍有内容写入（"dry-run 零写入"判据，P1-9b 事故后新增）
    if writes and ev.get("write_switches") and not ev.get("dry_ok", True):
        bad = ev.get("dry_risk") or []
        out.append({"kind": "dry_run_content_write", "file": name,
                    "line": bad[0]["line"] if bad else writes[0]["line"],
                    "evidence": f"内容写入不在 apply 分支内：{[b['what'] + '@' + str(b['line']) for b in bad][:4]}"})
    return out


def _exempt_reason(name: str) -> str | None:
    if name in EXEMPT_OTHER_AGENT:
        return f"other-agent: {EXEMPT_OTHER_AGENT[name]}"
    if name in EXEMPT_OUT_OF_SCOPE:
        return f"out-of-scope: {EXEMPT_OUT_OF_SCOPE[name]}"
    for pre, why in EXEMPT_PREFIX.items():
        if name.startswith(pre):
            return f"prefix: {why}"
    if name in EXEMPT_LEGACY:
        return f"legacy: {EXEMPT_LEGACY[name]}"
    return None


# ---------------------------------------------------------------------------
# 采集
# ---------------------------------------------------------------------------

def iter_py(names_only: bool = False):
    for p in sorted(SCRIPTS.glob("*.py")):
        if p.name in ("_guard.py", "r48_scripts_audit.py"):
            continue
        yield p.name


def sources_from_rev(rev: str) -> dict[str, str]:
    """从 git 修订读取 scripts/*.py 全文（改前基线）。"""
    listing = subprocess.run(
        ["git", "-C", str(ROOT), "ls-tree", "-r", "--name-only", rev, "--", "scripts"],
        capture_output=True, text=True, check=True).stdout.splitlines()
    out: dict[str, str] = {}
    for rel in listing:
        if not rel.endswith(".py") or rel.count("/") != 1:
            continue
        name = Path(rel).name
        src = subprocess.run(
            ["git", "-C", str(ROOT), "show", f"{rev}:{rel}"],
            capture_output=True, text=True, check=True).stdout
        out[name] = src
    return out


def changed_names() -> set[str]:
    r = subprocess.run(["git", "-C", str(ROOT), "status", "--porcelain", "--", "scripts"],
                       capture_output=True, text=True)
    names = set()
    for line in r.stdout.splitlines():
        p = line[3:].strip()
        if p.endswith(".py"):
            names.add(Path(p).name)
    return names


def run(rev: str | None = None, changed: bool = False) -> dict:
    if rev:
        srcs = sources_from_rev(rev)
        names = sorted(srcs)
    else:
        names = list(iter_py())
        srcs = {n: (SCRIPTS / n).read_text(encoding="utf-8", errors="replace") for n in names}
    if changed:
        keep = changed_names()
        names = [n for n in names if n in keep]

    violations: list[dict] = []
    legacy: list[dict] = []
    parsed_errors: list[dict] = []
    for n in names:
        reason = _exempt_reason(n)
        try:
            ev = scan_source(srcs[n])
        except SyntaxError as e:
            parsed_errors.append({"file": n, "error": f"{e.msg} line {e.lineno}"})
            continue
        v = classify(n, ev)
        if not v:
            continue
        for item in v:
            item["exempt"] = reason
        if reason:
            legacy.extend(v)
        else:
            violations.extend(v)
    counts = {
        "files_scanned": len(names),
        "violations": len(violations),
        "exempt_warn": len(legacy),
        "parse_errors": len(parsed_errors),
        "by_kind": {},
    }
    for item in violations + legacy:
        counts["by_kind"][item["kind"]] = counts["by_kind"].get(item["kind"], 0) + 1
    return {"rev": rev or "WORKTREE", "counts": counts, "violations": violations,
            "exempt_warn": legacy, "parse_errors": parsed_errors}


# ---------------------------------------------------------------------------
# dry-run 零写入 · 运行时探针（`--dryrun-probe`）
#
# 事故背景（2026-12-07）：HEAD 旧版 `rehome_finish.py` / `fix_published_falsepos.py`
# 没有 dry-run 概念，`--help` 都被忽略后**直接写**了 52 个 `papers/**/meta.json`。
# 静态判据只能看代码形状；这里再做一次**运行时**验证：在 `/tmp` 副本库上以默认参数跑
# 已迁移脚本，前后对内容路径做指纹比对 —— 任何内容差异 = FAIL。
#
# 副本口径（不拷 2.5 GB papers）：index.sqlite（sqlite backup）、zjnote.json、notes/、
# 少量 papers 样本（只拷 meta.json/note.md/ref.bib）。data/qa 等诊断输出单独统计，不算内容写入。
# ---------------------------------------------------------------------------

PROBE_SCRIPTS = [
    # (脚本, 默认参数) —— 默认（不带 --apply）必须是 dry-run
    ("rehome_finish.py", []),
    ("cleanup_after_rehome.py", []),
    ("fix_published_falsepos.py", []),
    ("sync_index_from_meta.py", []),
    ("survey_recount.py", []),
    ("survey_integrity.py", []),
    ("fix_venue_junk.py", []),
    ("fix_paths_after_rehome.py", []),
    ("fix_titles.py", []),
    ("backfill_authors.py", ["--limit", "3"]),
    ("blocks_prewarm.py", ["--limit", "2"]),
    ("library_sweep.py", []),
    ("repair_moved_docs.py", []),
    ("fig_cardsheet.py", []),
    ("caption_audit.py", []),
    ("audit_figcov.py", ["--n", "2"]),
]

#: 内容路径（写入即 FAIL）；`notes/reports/**` 是诊断报告，不算用户内容
CONTENT_GLOBS = ("papers", "notes", "data/translations", "data/figures", "bib", "domains")
DIAG_PREFIXES = ("notes/reports/",)
#: 诊断输出（单独统计，不算内容写入）
DIAG_GLOBS = ("data/qa", "data/diag", "data/cache", "data/logs")


def _probe_copy_sqlite(src: Path, dst: Path) -> None:
    import sqlite3
    dst.parent.mkdir(parents=True, exist_ok=True)
    s_con = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
    d_con = sqlite3.connect(str(dst))
    try:
        s_con.backup(d_con)
    finally:
        d_con.close()
        s_con.close()


def _probe_pick_samples(limit: int = 8) -> list[Path]:
    """挑最小的几篇（只拷 meta.json/note.md/ref.bib，不拷 PDF）。"""
    papers = ROOT / "papers"
    if not papers.is_dir():
        return []
    cand = []
    for mp in papers.glob("*/*/meta.json"):
        try:
            sz = sum(f.stat().st_size for f in mp.parent.iterdir() if f.is_file())
        except OSError:
            continue
        cand.append((sz, mp.parent))
    cand.sort()
    return [d for _, d in cand[:limit]]


def build_probe_home(home: Path) -> None:
    """造 `/tmp` 副本库（幂等：已存在就复用）。"""
    import shutil

    home.mkdir(parents=True, exist_ok=True)
    for sub in ("data/translations", "data/figures", "data/qa", "notes", "papers", "bib", "domains"):
        (home / sub).mkdir(parents=True, exist_ok=True)
    cfg = ROOT / "zjnote.json"
    if cfg.is_file() and not (home / "zjnote.json").is_file():
        shutil.copy2(cfg, home / "zjnote.json")
    db_src = ROOT / "data" / "index.sqlite"
    db_dst = home / "data" / "index.sqlite"
    if db_src.is_file() and not db_dst.is_file():
        print(f"  造副本：sqlite backup {db_src} → {db_dst}", flush=True)
        _probe_copy_sqlite(db_src, db_dst)
    for pdir in _probe_pick_samples():
        dst = home / "papers" / pdir.parent.name / pdir.name
        dst.mkdir(parents=True, exist_ok=True)
        for name in ("meta.json", "note.md", "ref.bib"):
            f = pdir / name
            if f.is_file() and not (dst / name).is_file():
                shutil.copy2(f, dst / name)


def _fingerprint(home: Path, globs: tuple[str, ...]) -> dict:
    import hashlib
    import os

    out: dict[str, str] = {}
    for g in globs:
        base = home / g
        if not base.is_dir():
            continue
        for f in sorted(base.rglob("*")):
            if not f.is_file():
                continue
            rel = str(f.relative_to(home)).replace(os.sep, "/")
            if any(rel.startswith(pre) for pre in DIAG_PREFIXES):
                continue                     # 诊断报告（notes/reports/**）
            try:
                out[rel] = hashlib.sha256(f.read_bytes()).hexdigest()[:16]
            except OSError:
                continue
    return out


def _db_fingerprint(db: Path) -> dict:
    import sqlite3

    if not db.is_file():
        return {}
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    out = {}
    try:
        for t in ("documents", "chunks", "page_layout", "page_tables", "notes",
                  "survey_runs", "survey_slices", "jobs", "doc_tax"):
            try:
                row = con.execute(f"SELECT COUNT(*), COALESCE(MAX(rowid),0) FROM {t}").fetchone()
                out[t] = list(row)
            except sqlite3.Error:
                out[t] = "absent"
    finally:
        con.close()
    return out


def run_dryrun_probe(home: Path, scripts=None, timeout: int = 180) -> dict:
    """在副本库上逐个以默认参数跑 dry-run，返回结果（内容变化即 FAIL）。"""
    import os
    import subprocess as sp

    build_probe_home(home)
    env = dict(os.environ)
    env["ZJNOTE_HOME"] = str(home)
    env["PYTHONPATH"] = f"{ROOT}:{ROOT / '.pylibs'}"
    env.pop("ZJNOTE_ALLOW_REAL_WRITES", None)

    todo = [(n, a) for (n, a) in PROBE_SCRIPTS if (not scripts or n in scripts)]
    rows = []
    for name, args in todo:
        script = SCRIPTS / name
        if not script.is_file():
            rows.append({"script": name, "rc": None, "error": "missing"})
            continue
        before = _fingerprint(home, CONTENT_GLOBS)
        db_before = _db_fingerprint(home / "data" / "index.sqlite")
        before_diag = _fingerprint(home, DIAG_GLOBS)
        try:
            r = sp.run([sys.executable, str(script), *args], capture_output=True, text=True,
                       cwd=str(ROOT), env=env, timeout=timeout)
            rc, err = r.returncode, (r.stderr or "")[-300:]
        except sp.TimeoutExpired:
            rc, err = "timeout", ""
        after = _fingerprint(home, CONTENT_GLOBS)
        db_after = _db_fingerprint(home / "data" / "index.sqlite")
        after_diag = _fingerprint(home, DIAG_GLOBS)
        changed = sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))
        db_changed = sorted(k for k in set(db_before) | set(db_after) if db_before.get(k) != db_after.get(k))
        diag_changed = sorted(k for k in set(before_diag) | set(after_diag)
                              if before_diag.get(k) != after_diag.get(k))
        rows.append({"script": name, "args": args, "rc": rc,
                     "content_changed": changed, "db_changed": db_changed,
                     "diag_changed": diag_changed[:10], "stderr_tail": err})
    fails = [r for r in rows if r.get("content_changed") or r.get("db_changed")]
    return {"probe_home": str(home), "scripts": len(rows), "fail": len(fails), "rows": rows}


def print_probe(res: dict) -> None:
    print(f"# dry-run 零写入探针（副本库 {res['probe_home']}）")
    print(f"{'脚本':30s} {'rc':>6s} {'内容写入':>8s} {'DB变化':>7s} 诊断/备注")
    for r in res["rows"]:
        if r.get("error"):
            print(f"{r['script']:30s} {'--':>6s} {'--':>8s} {'--':>7s} {r['error']}")
            continue
        content = "FAIL" if r["content_changed"] else "0"
        db = "FAIL" if r["db_changed"] else "0"
        extra = ""
        if r["content_changed"]:
            extra = str(r["content_changed"][:4])
        elif r.get("stderr_tail"):
            extra = r["stderr_tail"].splitlines()[-1][:90] if r["stderr_tail"].splitlines() else ""
        print(f"{r['script']:30s} {str(r['rc']):>6s} {content:>8s} {db:>7s} {extra}")
    print(f"\n结论：{res['scripts']} 个脚本，{res['fail']} 个在 dry-run 下改写了内容 "
          f"({'FAIL' if res['fail'] else 'PASS'}）")


# ---------------------------------------------------------------------------
# 输出
# ---------------------------------------------------------------------------

KIND_CN = {
    "writable_sqlite": "可写 sqlite",
    "real_loader_write": "无参 load_settings+写",
    "default_apply": "默认 apply",
}


def print_report(res: dict) -> None:
    c = res["counts"]
    print(f"# scripts 隔离面审计（{res['rev']}）")
    print(f"扫描 {c['files_scanned']} 个脚本 · 违规 {c['violations']} · "
          f"豁免/遗留 {c['exempt_warn']} · 解析失败 {c['parse_errors']}")
    if c["by_kind"]:
        print("分类：" + "，".join(f"{KIND_CN.get(k, k)}={v}" for k, v in sorted(c["by_kind"].items())))
    if res["violations"]:
        print("\n## FAIL 违规")
        print(f"{'文件':32s} {'类':18s} {'行':>5s}  证据")
        for v in res["violations"]:
            print(f"{v['file']:32s} {KIND_CN.get(v['kind'], v['kind']):18s} "
                  f"{v['line']:5d}  {v['evidence'][:90]}")
    if res["exempt_warn"]:
        print("\n## WARN 豁免/遗留（不计 FAIL）")
        seen = set()
        for v in res["exempt_warn"]:
            key = (v["file"], v["exempt"])
            if key in seen:
                continue
            seen.add(key)
            print(f"  · {v['file']:32s} {KIND_CN.get(v['kind'], v['kind']):18s} {v['exempt']}")
    if res["parse_errors"]:
        print("\n## ERROR 解析失败")
        for e in res["parse_errors"]:
            print(f"  · {e['file']}: {e['error']}")
    if not res["violations"] and not res["parse_errors"]:
        print("\n✅ 无违规")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="scripts/ 隔离面静态门禁（P1-9b · D-11）")
    ap.add_argument("--rev", default=None, help="扫 git 修订（如 HEAD），用于改前基线")
    ap.add_argument("--json", default=None, help="把机读结果写到该路径")
    ap.add_argument("--strict", action="store_true", help="豁免/遗留项也判 FAIL（未来 CI 目标）")
    ap.add_argument("--changed", action="store_true", help="只扫工作区有改动的脚本")
    ap.add_argument("--dryrun-probe", action="store_true",
                    help="运行时探针：在 /tmp 副本库上以默认参数跑已迁移脚本，dry-run 内容零写入")
    ap.add_argument("--probe-home", default="/tmp/r48-scriptcopy",
                    help="探针副本库路径（默认 /tmp/r48-scriptcopy，可复用）")
    a = ap.parse_args(argv)

    if a.dryrun_probe:
        pres = run_dryrun_probe(Path(a.probe_home))
        print_probe(pres)
        if a.json:
            p = Path(a.json)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps(pres, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
            print(f"JSON → {p}")
        return 1 if pres["fail"] else 0

    res = run(rev=a.rev, changed=a.changed)
    print_report(res)
    if a.json:
        p = Path(a.json)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(res, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        print(f"\nJSON → {p}")

    if res["parse_errors"]:
        return 2
    if res["violations"]:
        return 1
    if a.strict and res["exempt_warn"]:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
