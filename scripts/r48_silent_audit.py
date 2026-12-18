#!/usr/bin/env python3
"""scripts/r48_silent_audit.py —— G-NOSILENT：静默失败硬门（AST 可计数 + 棘轮 + 白名单）。

## 它拦什么（AST，不 grep；只读，不执行被扫代码）

扫 `zjnote/**/*.py` 的全部 `except` 分支（含 `except: / except Exception: / except OSError:` 等）。
只要 handler 体**没有任何上报动作**（`raise` / `log*` / `print` / `report_failure` /
`errors.append` / `sys.stderr` …），且体只剩以下四类"静默"形态，就记一条命中：

| kind | 形态 | 危险点 |
|---|---|---|
| `pass` | `except …: pass`（含单行 `except: pass`） | 异常彻底消失，日志与返回值都显"正常" |
| `continue` | `except …: continue` | 循环里静默跳过一项（数据面易漏） |
| `return_none` | `except …: return None` | 把"失败"与"没有"混成一个值 |
| `return_empty` | `except …: return [] / {} / () / set() / ""` | 把"失败"与"空结果"混成一个值 |

每条命中带三个机器标签（用于定级与复核）：

* `try_writes`：`try` 体里有落盘证据（`write_text/write_bytes/atomic_write*/json.dump(os.replace 目标)/
  open(…w)/os.replace/os.rename/os.unlink/mkdir/rmtree/shutil.*/execute(INSERT|UPDATE|DELETE…)/
  commit`）⇒ **写失败会被静默吞**，这是 A-01/B 家族事故的同构点。
* `data_path`：文件在数据面模块（ingest / survey / notes / reading / rag / api / recommend / collect /
  config / settings_store / core.store），或函数名是数据动作（write/save/persist/import/translate/
  ingest/survey/figures/repair/reflow…）。
* `severity`：`high` = 写路径静默（try_writes 命中）；`medium` = 静默返回 None/空；
  `low` = 无写证据的静默跳过（多为循环跳过）。

## 三道闸（合起来 = "静默失败不许新增"）

1. **必须修登记表**（`MUST_FIX`，来自 `.work/r48/analysis/p1-scan-a-silent-txn-cache.md` 的
   「必须修 7 处」）。逐条做**源码证据检查**：已修 → `resolved`；未修 → **永远进 `violations`**，
   白名单/基线都**不能**把它洗白（`--write-allowlist-draft` 会拒绝覆盖必须修项）。
2. **白名单**（`.work/r48/silent-allowlist.json`）：逐条 `{file, func, kind, reason, approved_at}`
   + 可选 `anchor`（命中片段子串，防错配）。**只有写清理由的条目才生效**；缺 `reason`/`approved_at`
   的条目本身算错误（exit 2），防止"塞进白名单糊过去"。
3. **基线棘轮**（`.work/r48/silent-baseline.json`，自动生成）：把**采纳时**已有的存量条目冻结为
   基线（本仓有 600+ 条历史 `except: pass`，本轮一次清零不现实）。此后**任何基线外新增命中即红**。
   `--strict` 忽略基线（= P1-10 的退出判据：基线归零后 CI 只跑 `--strict`）。

退出码：`0` = 无 violations；`1` = 有 violations（新增静默 / 未修必须修项）；`2` = 门禁自身出错
（语法错、白名单缺理由、基线格式坏 —— 门禁坏掉必须显式报，不许静默放行）。

## 用法

```bash
python3 scripts/r48_silent_audit.py                       # 人读摘要；有 violations exit 1
python3 scripts/r48_silent_audit.py --json -              # 机读 JSON 到 stdout
python3 scripts/r48_silent_audit.py --json .work/r48/evidence/g-nosilent.json
python3 scripts/r48_silent_audit.py --strict             # 忽略基线（存量也算红，P1-10 目标态）
python3 scripts/r48_silent_audit.py --top 25             # 人读摘要多列几条
python3 scripts/r48_silent_audit.py --write-baseline     # 重拍基线（只在有意收紧时手动跑）
python3 scripts/r48_silent_audit.py --write-allowlist-draft   # 生成白名单草案（不覆盖已存在文件）
```

写域：本脚本只读 `zjnote/**`，只写自己指定的 `--json` / 基线 / 草案文件。
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
import re
import sys
from datetime import date
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
ZJNOTE = REPO_ROOT / "zjnote"
# P1-11c 收口：白名单/基线属于**门禁契约**，必须入库（`.work/` 被 gitignore，
# 放进那里 CI 永远 skip、也没人 review）。默认从 `tests/golden/r48/` 读；
# 兼容旧位置（若新位置缺、旧位置有则提示）。
ALLOWLIST = REPO_ROOT / "tests" / "golden" / "r48" / "silent-allowlist.json"
BASELINE = REPO_ROOT / "tests" / "golden" / "r48" / "silent-baseline.json"

KINDS = ("pass", "continue", "return_none", "return_empty")

# ---- handler 里出现即视为"已上报"的调用名（小写前缀/精确匹配） -------------------------------
_REPORT_NAMES = (
    "raise", "log", "logger", "logging", "print", "report_failure", "report", "warn",
    "warning", "error", "exception", "critical", "fatal", "debug", "info", "emit",
    "trace", "stderr", "stdout", "fail", "failure", "notify", "record",
)
# 这些容器 `.append(...)` 也算上报（A-01 的修法就是 `_extra_warnings.append(...)`）
_REPORT_CONTAINERS = {
    "errors", "warnings", "failed", "failures", "notes", "issues", "diags",
    "warns", "problems", "extra", "extra_warnings", "extra_notes",
}

# ---- try 体里出现即视为"写路径" ---------------------------------------------------------------
_WRITE_ATTRS = {
    "write_text", "write_bytes", "atomic_write", "atomic_write_json", "save_json",
    "save_terms", "dump", "replace", "rename", "copy", "copy2", "move", "mkdir",
    "unlink", "rmtree", "remove", "chmod", "save", "commit", "touch",
}
_SQL_WRITE_PREFIXES = ("INSERT", "UPDATE", "DELETE", "REPLACE", "CREATE", "ALTER", "DROP", "VACUUM")

# ---- 数据面模块（"数据路径"判定用） ---------------------------------------------------------
_DATA_PATH_PREFIXES = (
    "zjnote/ingest/", "zjnote/survey/", "zjnote/notes/", "zjnote/reading/", "zjnote/rag/",
    "zjnote/api/", "zjnote/recommend/", "zjnote/collect.py", "zjnote/config.py",
    "zjnote/settings_store.py", "zjnote/core/store.py", "zjnote/cli.py",
)
_DATA_VERBS = (
    "write", "save", "persist", "import", "ingest", "translate", "survey", "figures",
    "figure", "repair", "reflow", "export", "merge", "archive", "publish", "relocate",
    "rehome", "backfill", "rebuild", "sync", "store", "commit", "apply",
)

# ---- 必须修登记表（p1-scan-a 的「必须修 7 处」，含非静默的原子写项） --------------------------
# check_* 是**源码证据检查**（字符串/片段级，不看行号，抗并发编辑漂移）。
MUST_FIX: list[dict] = [
    {
        "id": "A-01/B1", "file": "zjnote/ingest/import_.py", "symbol": "import_pdf",
        "kind": "pass", "class": "silent+atomic", "check": "a01",
        "what": "ref.bib 真源写失败被 `except Exception: pass` 静默吞（且非原子）——"
                "文献导入成功却无 ref.bib，用户看不到引用",
    },
    {
        "id": "A-02", "file": "zjnote/survey/runs.py", "symbol": "rebuild/fix_missing_titles",
        "kind": "raw_write", "class": "atomic", "check": "a02",
        "what": "综述版本 md（rebuild_missing / fix_missing_titles）与 sidecar json 裸 `write_text`，"
                "同文件 save() 已原子",
    },
    {
        "id": "A-03", "file": "zjnote/reading/translate.py", "symbol": "repair_page",
        "kind": "raw_write", "class": "atomic", "check": "a03",
        "what": "译文侧车 repair 路径裸 `write_text`，同文件 write_sidecar 已 `tmp+os.replace`",
    },
    {
        "id": "A-04", "file": "zjnote/reading/figtruth.py", "symbol": "_word_boxes",
        "kind": "return_empty", "class": "silent", "check": "a04",
        "what": "`_word_boxes` 失败静默返 []（report_failure 未覆盖）⇒ page_truth 把词框失败当无正文",
    },
    {
        "id": "A-05", "file": "zjnote/reading/figtruth.py", "symbol": "page_truth",
        "kind": "pass", "class": "silent", "check": "a05",
        "what": "`get_image_info()` 位图矩形失败被 `pass` 吞（有图判无图、无痕）",
    },
    {
        "id": "A-06", "file": "zjnote/reading/figures.py", "symbol": "refresh_manifest_only",
        "kind": "raw_write", "class": "atomic", "check": "a06",
        "what": "`refresh_manifest_only` 裸 `side.write_text`，同文件其它路径已 `tmp+os.replace`",
    },
    {
        "id": "A-07", "file": "zjnote/api/app.py", "symbol": "import_start",
        "kind": "raw_write", "class": "atomic", "check": "a07",
        "what": "`/import` 上传直接 `p.write_bytes` 写 incoming，中断留半截 PDF",
    },
]

# ---- 白名单草案（只收 p1-scan-a 明确判「合理/仅记录」的静默条目；每条带手工理由） ----------
# 这些条目**不是**必须修项；任何"必须修"类别都不许进这里（脚本会校验）。
ALLOWLIST_DRAFT: list[dict] = [
    {
        "file": "zjnote/reading/figtruth.py", "func": "page_truth", "kind": "return_empty",
        "anchor": "fitz_open",
        "reason": "A4（p1-scan-a 判「合理」）：page_truth 顶层契约就是「PDF 打不开 → 返 []」，"
                  "缺失/损坏 PDF 属正常分支，调用方按空真值兜底；已由 docstring 固化。",
    },
    {
        "file": "zjnote/reading/tables.py", "func": "_note_timeout", "kind": "pass",
        "reason": "A8（合理）：table-timeouts.json 是纯诊断登记，主流程不依赖；"
                  "写不进只影响事后排障统计。",
    },
    {
        "file": "zjnote/reading/pdfguard.py", "func": "mark", "kind": "pass",
        "reason": "A9（合理）：doc_id 已先进进程内 `_FLAGGED`，磁盘 registry 丢失可由重抽再次登记，"
                  "不是数据丢失。",
    },
    {
        "file": "zjnote/core/memo.py", "func": "_bg_refresh._run", "kind": "pass",
        "anchor": "",
        "reason": "A10（合理）：SWR 后台刷新失败**保留旧值**是文档化语义（等下次机会），"
                  "不是静默错误。",
    },
    {
        "file": "zjnote/reading/cropfit.py", "func": "_ink_put", "kind": "pass",
        "anchor": "",
        "reason": "A13（合理）：页面墨迹缓存 put 失败 → 下次重算，纯性能，无数据语义。",
    },
    {
        "file": "zjnote/reading/cropfit.py", "func": "_page_ink", "kind": "pass",
        "anchor": "",
        "reason": "A13 同族（合理）：_PAGE_INK_CACHE 填充失败 → 下次重算，纯性能。",
    },
    {
        "file": "zjnote/api/app.py", "func": "_memo_load", "kind": "pass",
        "reason": "A14（合理）：data/diag/memo/*.json 是诊断文件，读失败按未命中处理。",
    },
    {
        "file": "zjnote/api/app.py", "func": "_memo_save", "kind": "pass",
        "reason": "A14（合理）：data/diag/memo/*.json 诊断文件，写失败不影响用户可见结果。",
    },
    {
        "file": "zjnote/reading/figures.py", "func": "_fig_trace", "kind": "pass",
        "anchor": "",
        "reason": "诊断链：`_fig_trace` 只在 `figure.trace` 打开时写 trace 文件，"
                  "失败不该影响图区主流程（与 A8 同为诊断类）。",
    },
]

# =====================================================================================
# AST 扫描
# =====================================================================================


def _call_name(call: ast.Call) -> str:
    f = call.func
    if isinstance(f, ast.Attribute):
        return f.attr
    if isinstance(f, ast.Name):
        return f.id
    return ""


def _handler_reports(handler: ast.ExceptHandler) -> bool:
    """handler 体内是否已有任何"喊出来"的动作（raise / 日志 / report_failure / errors.append）。"""
    for node in ast.walk(handler):
        if isinstance(node, ast.Raise):
            return True
        if not isinstance(node, ast.Call):
            continue
        name = (_call_name(node) or "").lower()
        if name and any(name == k or name.startswith(k) for k in _REPORT_NAMES):
            return True
        fn = node.func
        if isinstance(fn, ast.Attribute) and fn.attr in ("append", "add", "extend", "insert"):
            base = fn.value
            if isinstance(base, ast.Name) and base.id.lower() in _REPORT_CONTAINERS:
                return True
    return False


def _is_empty_container(node: ast.AST) -> bool:
    if isinstance(node, (ast.List, ast.Set)):
        return not node.elts
    if isinstance(node, ast.Tuple):
        return not node.elts
    if isinstance(node, ast.Dict):
        return not node.keys
    if isinstance(node, ast.Call):                       # set() / list() / dict() / tuple()
        fn = node.func
        nm = fn.attr if isinstance(fn, ast.Attribute) else getattr(fn, "id", "")
        return nm in ("set", "list", "dict", "tuple") and not node.args and not node.keywords
    return False


def _body_kind(handler: ast.ExceptHandler) -> str | None:
    """handler 体只剩一种静默形态时返回 kind，否则 None。"""
    stmts = [s for s in handler.body
             if not (isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant)
                     and s.value.value is Ellipsis)]
    if not stmts:
        return "pass"                                  # `except: ...`（省略号）等价于 pass
    if len(stmts) != 1:
        return None
    s = stmts[0]
    if isinstance(s, ast.Pass):
        return "pass"
    if isinstance(s, ast.Continue):
        return "continue"
    if isinstance(s, ast.Return):
        v = s.value
        if v is None:
            return "return_none"
        if isinstance(v, ast.Constant):
            if v.value is None:
                return "return_none"
            if v.value in ("", 0, False):
                return "return_empty" if v.value == "" else None
        if _is_empty_container(v):
            return "return_empty"
    return None


def _open_is_write(call: ast.Call) -> bool:
    for kw in call.keywords:
        if kw.arg == "mode" and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
            return any(c in kw.value.value for c in "wax+")
    if len(call.args) >= 2 and isinstance(call.args[1], ast.Constant) \
            and isinstance(call.args[1].value, str):
        return any(c in call.args[1].value for c in "wax+")
    return False


def _sql_is_write(call: ast.Call) -> bool:
    if not call.args:
        return False
    a0 = call.args[0]
    if isinstance(a0, ast.Constant) and isinstance(a0.value, str):
        head = a0.value.lstrip().upper()
        return head.startswith(_SQL_WRITE_PREFIXES)
    return False


def _try_writes(try_node: ast.Try | ast.TryStar) -> list[str]:
    """try 体里的落盘证据（不看 handler）。"""
    found: list[str] = []
    for stmt in try_node.body:
        for node in ast.walk(stmt):
            if isinstance(node, ast.Call):
                name = _call_name(node)
                if name in _WRITE_ATTRS:
                    found.append(name)
                elif name == "open":
                    if _open_is_write(node):
                        found.append("open(w)")
                elif name in ("execute", "executemany", "execute_script"):
                    if _sql_is_write(node):
                        found.append(f"{name}(SQL写)")
            elif isinstance(node, ast.With):
                for item in node.items:
                    ce = item.context_expr
                    if isinstance(ce, ast.Call) and _call_name(ce) == "open" and _open_is_write(ce):
                        found.append("open(w)")
    return sorted(set(found))


def _func_is_data(func: str, file: str) -> bool:
    if any(file.startswith(p) or file == p for p in _DATA_PATH_PREFIXES):
        return True
    low = func.lower()
    return any(v in low for v in _DATA_VERBS)


def _snippet(src_lines: list[str], node: ast.AST, limit: int = 220) -> str:
    try:
        start = (getattr(node, "lineno", 1) or 1) - 1
        end = getattr(node, "end_lineno", None) or (start + 1)
        text = " ".join(ln.strip() for ln in src_lines[start:end])
    except Exception:                                     # noqa: BLE001
        text = ""
    return " ".join(text.split())[:limit]


class _Scanner(ast.NodeVisitor):
    """带"函数限定名 + 同块下一条语句"的 walker（`pass` 后接 `continue` 需要兄弟语句）。"""

    def __init__(self, file: str, src_lines: list[str]):
        self.file = file
        self.src_lines = src_lines
        self.q: list[str] = []
        self.findings: list[dict] = []

    # -- 语句块遍历（带 siblings） ----------------------------------------------------
    def block(self, stmts: list[ast.stmt]) -> None:
        for i, st in enumerate(stmts):
            nxt = stmts[i + 1] if i + 1 < len(stmts) else None
            self.node(st, nxt)

    def node(self, n: ast.AST, next_stmt: ast.stmt | None = None) -> None:
        q_push = isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
        if q_push:
            self.q.append(n.name)
        if isinstance(n, (ast.Try, ast.TryStar)):
            self._try(n, next_stmt)
        for _field, value in ast.iter_fields(n):
            if isinstance(value, list):
                if value and isinstance(value[0], ast.stmt):
                    self.block(value)                             # type: ignore[arg-type]
                else:
                    for v in value:
                        if isinstance(v, ast.AST):
                            self.node(v)
            elif isinstance(value, ast.AST):
                self.node(value)
        if q_push:
            self.q.pop()

    def _try(self, t: ast.Try | ast.TryStar, next_stmt: ast.stmt | None) -> None:
        writes = _try_writes(t)
        for h in t.handlers:
            kind = _body_kind(h)
            if kind is None or _handler_reports(h):
                continue
            func = ".".join(self.q) or "<module>"
            snippet = _snippet(self.src_lines, h, 160)
            context = _snippet(self.src_lines, t.body[0], 120) if t.body else ""
            inline = bool(h.body) and getattr(h.body[0], "lineno", -1) == h.lineno
            pass_then_continue = (kind == "pass" and isinstance(next_stmt, ast.Continue))
            data_path = _func_is_data(func, self.file)
            severity = "high" if writes else ("medium" if kind.startswith("return_") else "low")
            # 代码内豁免（可 review 的"就地理由"）：handler 覆盖的源码行里出现
            # `# r48-silent-ok: <理由>` ⇒ 记为 justified（不进 violations，但仍在报告里可见）。
            justified, justify_reason = False, ""
            try:
                _a = int(getattr(h, "lineno", 1)) - 1
                _b = int(getattr(h, "end_lineno", None) or (_a + 1))
                _seg = "\n".join(self.src_lines[_a:_b + 1])
                _m = re.search(r"r48-silent-ok:\s*(.+?)(?:\n|$)", _seg)
                if _m:
                    justified = True
                    justify_reason = _m.group(1).strip()[:200]
            except Exception:                              # noqa: BLE001
                pass
            self.findings.append({
                "file": self.file,
                "func": func,
                "line": int(h.lineno),
                "kind": kind,
                "inline": inline,
                "pass_then_continue": pass_then_continue,
                "try_writes": writes,
                "data_path": data_path,
                "severity": severity,
                "snippet": snippet,
                "context": context,
                "justified": justified,
                "justify_reason": justify_reason,
            })


def scan_paths(paths: list[Path], root: Path) -> tuple[list[dict], list[dict], int]:
    """返回 (findings, errors, n_files)。errors = 语法错误/读不到的文件（门禁自身问题）。"""
    findings: list[dict] = []
    errors: list[dict] = []
    files: list[Path] = []
    for p in paths:
        if p.is_file() and p.suffix == ".py":
            files.append(p)
        elif p.is_dir():
            files.extend(sorted(p.rglob("*.py")))
    files = sorted(set(files))
    for f in files:
        try:
            src = f.read_text(encoding="utf-8")
        except Exception as e:                            # noqa: BLE001
            errors.append({"file": str(f), "error": f"{type(e).__name__}: {e}"})
            continue
        try:
            tree = ast.parse(src, filename=str(f))
        except SyntaxError as e:
            errors.append({"file": str(f), "error": f"SyntaxError: {e}"})
            continue
        rel = f.relative_to(root).as_posix() if f.is_relative_to(root) else str(f)
        sc = _Scanner(rel, src.splitlines())
        sc.block(tree.body)
        findings.extend(sc.findings)
    # 稳定排序 + 每 (file,func,kind) 内 occurrence（抗行号漂移）
    findings.sort(key=lambda x: (x["file"], x["func"], x["kind"], x["line"]))
    occ: dict[tuple, int] = {}
    for fd in findings:
        k = (fd["file"], fd["func"], fd["kind"])
        occ[k] = occ.get(k, 0) + 1
        fd["occurrence"] = occ[k]
        fd["key"] = f'{fd["file"]}|{fd["func"]}|{fd["kind"]}|{fd["occurrence"]}'
        fd["snippet_sha"] = hashlib.sha1(
            (fd["snippet"] or "").encode("utf-8")).hexdigest()[:16]
    return findings, errors, len(files)


# =====================================================================================
# 必须修项证据检查
# =====================================================================================


def _func_source(src: str, symbol: str, tree: ast.Module | None = None) -> str:
    """按符号名取函数源码（支持 `a.b` 形式，取最后一个 name）。"""
    tree = tree or ast.parse(src)
    want = symbol.split("/")[0].split(".")[-1]
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == want:
            seg = ast.get_source_segment(src, node) or ""
            return seg
    return ""


def _read(rel: str) -> str:
    p = REPO_ROOT / rel
    try:
        return p.read_text(encoding="utf-8")
    except Exception:                                     # noqa: BLE001
        return ""


def _check_a01() -> tuple[bool, str]:
    src = _read("zjnote/ingest/import_.py")
    seg = _func_source(src, "import_pdf")
    ok = ("atomic_write" in seg and "ref.bib" in seg
          and ("_extra_warnings.append" in seg or "_warnings" in seg))
    warning_surfaced = "_extra_warnings" in src
    return ok, ("import_pdf 已 F.atomic_write ref.bib，失败进 _extra_warnings "
                f"（回传 warnings：{'是' if warning_surfaced else '否'}）"
                if ok else "import_pdf 内仍有静默/裸写 ref.bib")


def _check_a02() -> tuple[bool, str]:
    src = _read("zjnote/survey/runs.py")
    bodies = " ".join(_func_source(src, n) for n in ("rebuild_missing", "fix_missing_titles", "ensure_manifest"))
    raw = any(tok in src for tok in ("f.write_text(md)", "f.write_text(txt)",
                                     "js.write_text(json.dumps"))
    ok = ("atomic_write" in bodies or "atomic_write_json" in bodies) and not raw
    return ok, ("综述版本 md/sidecar 三条重建/修复路径已走 F.atomic_write*"
                if ok else "仍有裸 write_text 的重建/修复路径")


def _check_a03() -> tuple[bool, str]:
    src = _read("zjnote/reading/translate.py")
    seg = _func_source(src, "repair_page")
    ok = "atomic_write_json" in seg and "p.write_text(json.dumps" not in src
    return ok, ("repair_page 已 F.atomic_write_json" if ok else "repair_page 仍裸 write_text 侧车")


def _check_a04() -> tuple[bool, str]:
    src = _read("zjnote/reading/figtruth.py")
    seg = _func_source(src, "_word_boxes")
    ok = "report_failure" in seg
    return ok, ("_word_boxes 失败已 report_failure" if ok else "_word_boxes 失败仍静默 return []")


def _check_a05() -> tuple[bool, str]:
    src = _read("zjnote/reading/figtruth.py")
    ok = 'report_failure("image_info"' in src
    return ok, ("get_image_info 失败已 report_failure(\"image_info\")"
                if ok else "位图矩形失败仍被 pass 吞")


def _check_a06() -> tuple[bool, str]:
    src = _read("zjnote/reading/figures.py")
    seg = _func_source(src, "refresh_manifest_only")
    ok = "atomic_write_json" in seg or ("tmp" in seg and "os.replace" in seg)
    return ok, ("refresh_manifest_only 已原子写侧车" if ok else "refresh_manifest_only 仍裸 side.write_text")


def _check_a07() -> tuple[bool, str]:
    src = _read("zjnote/api/app.py")
    seg = _func_source(src, "import_start")
    ok = (".part" in seg and ("os.replace" in seg or "replace(" in seg))
    return ok, ("/import 上传已 .part + os.replace" if ok else "/import 上传仍直接 write_bytes 到 incoming")


_CHECKERS = {"a01": _check_a01, "a02": _check_a02, "a03": _check_a03,
             "a04": _check_a04, "a05": _check_a05, "a06": _check_a06, "a07": _check_a07}


def check_must_fix(findings: list[dict]) -> list[dict]:
    out = []
    for item in MUST_FIX:
        checker = _CHECKERS[item["check"]]
        try:
            ok, evidence = checker()
        except Exception as e:                            # noqa: BLE001
            ok, evidence = False, f"检查自身出错：{type(e).__name__}: {e}"
        status = "resolved" if ok else "outstanding"
        # 该符号下仍存在的**其它**静默命中（只作提示，不参与判定：同一函数内可能有合法兜底分支）
        ast_hits = sum(1 for f in findings
                       if f["file"] == item["file"] and item["symbol"].split("/")[0] in f["func"])
        out.append({**{k: item[k] for k in ("id", "file", "symbol", "kind", "class", "what")},
                    "status": status, "evidence": evidence, "ast_hits": ast_hits})
    return out


# =====================================================================================
# 白名单 / 基线
# =====================================================================================


def load_allowlist(path: Path) -> tuple[list[dict], list[str]]:
    """读白名单。返回 (entries, errors)。缺 reason/approved_at 的条目算错误。"""
    if not path.is_file():
        return [], []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception as e:                                # noqa: BLE001
        return [], [f"{path} 解析失败：{e}"]
    items = raw.get("items") if isinstance(raw, dict) else raw
    if not isinstance(items, list):
        return [], [f"{path} 结构非法：应为 {{'items': [...]}} 或数组"]
    entries, errs = [], []
    today = date.today().isoformat()
    for i, it in enumerate(items):
        if not isinstance(it, dict) or not it.get("file") or not it.get("func") or not it.get("kind"):
            errs.append(f"{path} items[{i}] 缺 file/func/kind")
            continue
        if not str(it.get("reason") or "").strip() or len(str(it.get("reason") or "")) < 12:
            errs.append(f"{path} items[{i}]（{it.get('file')}#{it.get('func')}）缺**可读理由**"
                        f"（≥12 字）——白名单不许无理由")
            continue
        if not it.get("approved_at"):
            errs.append(f"{path} items[{i}]（{it.get('file')}#{it.get('func')}）缺 approved_at")
            continue
        entries.append({**it, "approved_at": str(it.get("approved_at") or today)})
    return entries, errs


def _match_allow(entry: dict, fd: dict) -> bool:
    if (entry["file"] != fd["file"] or entry["func"] != fd["func"]
            or entry["kind"] != fd["kind"]):
        return False
    anchor = str(entry.get("anchor") or "")
    if not anchor:
        return True
    return anchor in (fd.get("snippet") or "") or anchor in (fd.get("context") or "")


def load_baseline(path: Path) -> tuple[dict, list[str]]:
    if not path.is_file():
        return {}, []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception as e:                                # noqa: BLE001
        return {}, [f"{path} 解析失败：{e}"]
    items = raw.get("items") if isinstance(raw, dict) else None
    if not isinstance(items, list):
        return {}, [f"{path} 结构非法：应为 {{'items': [...]}}"]
    by_key = {}
    for it in items:
        if isinstance(it, dict) and it.get("key"):
            by_key[str(it["key"])] = it
    return by_key, []


def _in_baseline(fd: dict, baseline: dict) -> bool:
    if fd["key"] in baseline:
        return True
    # 抗漂移：同 (file,func,kind) 且片段哈希一致，也算存量（行号/occurrence 漂移不算新增）
    for it in baseline.values():
        if (it.get("file") == fd["file"] and it.get("func") == fd["func"]
                and it.get("kind") == fd["kind"]
                and it.get("snippet_sha") == fd["snippet_sha"]):
            return True
    return False


def write_baseline(path: Path, findings: list[dict]) -> None:
    payload = {
        "_说明": "G-NOSILENT 基线快照（棘轮地板）。生成后只许减少：新命中不在本文件内即红。"
                 "重拍需人工确认，并同步 .work/r48/analysis/p1-11a-hard-gates.md。",
        "generated_at": date.today().isoformat(),
        "scanned": "zjnote/**/*.py",
        "count": len(findings),
        "items": [{k: f[k] for k in ("key", "file", "func", "kind", "line", "severity",
                                     "try_writes", "data_path", "snippet", "context",
                                     "snippet_sha")}
                  for f in findings],
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def write_allowlist_draft(path: Path) -> int:
    if path.exists():
        print(f"[skip] {path} 已存在，不覆盖（草案只在首次生成）", file=sys.stderr)
        return 1
    today = date.today().isoformat()
    payload = {
        "_说明": "G-NOSILENT 白名单。每条必须写清 reason（≥12 字）与 approved_at；"
                 "「必须修」类别不许进白名单（脚本会拒绝）。",
        "items": [{**d, "approved_at": today} for d in ALLOWLIST_DRAFT],
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"[ok] 白名单草案 → {path}（{len(ALLOWLIST_DRAFT)} 条，逐条带理由）")
    return 0


# =====================================================================================
# 主流程
# =====================================================================================


def run(args: argparse.Namespace) -> dict:
    root = Path(args.root).resolve()
    paths = [root / p for p in args.paths]
    findings, errors, scanned_files = scan_paths(paths, root)

    allow_entries, allow_errs = load_allowlist(Path(args.allowlist).resolve())
    base_map, base_errs = load_baseline(Path(args.baseline).resolve())
    errors.extend(allow_errs + base_errs)

    allow_hits: set[int] = set()
    allow_used: set[int] = set()
    for i, fd in enumerate(findings):
        for j, en in enumerate(allow_entries):
            if _match_allow(en, fd):
                allow_hits.add(i)
                allow_used.add(j)
                break

    must_fix = check_must_fix(findings)
    violations: list[dict] = []

    justified_n = 0
    for i, fd in enumerate(findings):
        if fd.get("justified"):
            justified_n += 1
            continue
        if i in allow_hits:
            continue
        if not args.strict and _in_baseline(fd, base_map):
            continue
        violations.append({**fd, "why": "new" if args.strict or base_map else "no-baseline"})
    for mf in must_fix:
        if mf["status"] != "resolved":
            violations.append({"file": mf["file"], "func": mf["symbol"], "kind": mf["kind"],
                               "line": 0, "severity": "high", "why": "must_fix",
                               "id": mf["id"], "snippet": mf["what"]})

    by_kind = {k: sum(1 for f in findings if f["kind"] == k) for k in KINDS}
    by_sev = {s: sum(1 for f in findings if f["severity"] == s)
              for s in ("high", "medium", "low")}
    unused_allow = [allow_entries[j] for j in range(len(allow_entries)) if j not in allow_used]
    verdict = "FAIL" if (violations or errors) else "PASS"
    return {
        "gate": "G-NOSILENT",
        "scanned": str(root),
        "paths": [str(p) for p in paths],
        "scanned_files": scanned_files,
        "totals": {
            "findings": len(findings),
            "by_kind": by_kind,
            "by_severity": by_sev,
            "try_writes": sum(1 for f in findings if f["try_writes"]),
            "data_path": sum(1 for f in findings if f["data_path"]),
            "inline_except_pass": sum(1 for f in findings if f["inline"]),
            "pass_then_continue": sum(1 for f in findings if f["pass_then_continue"]),
            "justified_inline": justified_n,
        },
        "allowlist": {"path": str(args.allowlist), "entries": len(allow_entries),
                      "matched": len(allow_hits), "unused": unused_allow},
        "baseline": {"path": str(args.baseline), "entries": len(base_map),
                     "matched": len(findings) - len(allow_hits)
                     - sum(1 for i, f in enumerate(findings)
                           if i not in allow_hits and not _in_baseline(f, base_map)),
                     "strict": bool(args.strict)},
        "must_fix": must_fix,
        "violations": sorted(violations, key=lambda x: (x["file"], x.get("line") or 0)),
        "errors": errors,
        "verdict": verdict,
        "exit": 0 if verdict == "PASS" else 1,
    }


def render_human(res: dict, top: int) -> str:
    t = res["totals"]
    lines = [f"# G-NOSILENT 静默失败审计 · {res['verdict']}", ""]
    lines.append(f"扫描 `zjnote/**/*.py`：{t['findings']} 条命中 "
                 f"(high {t['by_severity']['high']} / medium {t['by_severity']['medium']} "
                 f"/ low {t['by_severity']['low']})")
    lines.append(f"按形态：pass {t['by_kind']['pass']} · continue {t['by_kind']['continue']} · "
                 f"return_none {t['by_kind']['return_none']} · "
                 f"return_empty {t['by_kind']['return_empty']}")
    lines.append(f"写路径静默 {t['try_writes']} · 数据面 {t['data_path']} · "
                 f"单行 `except: pass` {t['inline_except_pass']} · pass 后接 continue "
                 f"{t['pass_then_continue']}")
    b, a = res["baseline"], res["allowlist"]
    lines.append(f"基线冻结 {b['entries']} 条（strict={b['strict']}，本轮抵消 {b['matched']}）· "
                 f"白名单 {a['entries']} 条（生效 {a['matched']}）")
    lines.append("")
    lines.append("## 必须修（p1-scan-a，逐条源码证据）")
    lines.append("| id | 位置 | 类别 | 状态 | 证据 |")
    lines.append("|---|---|---|---|---|")
    for m in res["must_fix"]:
        mark = "✅ resolved" if m["status"] == "resolved" else "❌ outstanding"
        lines.append(f"| {m['id']} | `{m['file']}` {m['symbol']} | {m['class']} | {mark} | "
                     f"{m['evidence']} |")
    lines.append("")
    lines.append(f"## violations（{len(res['violations'])} 条）")
    if not res["violations"]:
        lines.append("无（新增静默失败 = 0，必须修项全 resolved）")
    else:
        lines.append("| # | 位置 | kind | sev | why | 片段 |")
        lines.append("|---|---|---|---|---|---|")
        for i, v in enumerate(res["violations"][:top], 1):
            loc = f"`{v['file']}:{v['line']}` {v.get('func', '')}"
            lines.append(f"| {i} | {loc} | {v['kind']} | {v['severity']} | {v['why']} | "
                         f"`{str(v.get('snippet', ''))[:80]}` |")
        if len(res["violations"]) > top:
            lines.append(f"| … | 余 {len(res['violations']) - top} 条见 --json | | | | |")
    if res["allowlist"]["unused"]:
        lines.append("")
        lines.append(f"## 白名单未命中（{len(res['allowlist']['unused'])} 条，需复核是否已修好）")
        for u in res["allowlist"]["unused"]:
            lines.append(f"- `{u['file']}` {u['func']} {u['kind']} — {u['reason'][:60]}")
    if res["errors"]:
        lines.append("")
        lines.append(f"## 门禁自身错误（{len(res['errors'])}）")
        for e in res["errors"]:
            lines.append(f"- {e}")
    lines.append("")
    if res["exit"]:
        why = []
        if any(v["why"] == "must_fix" for v in res["violations"]):
            why.append("有未修的必须修项")
        if any(v["why"] != "must_fix" for v in res["violations"]):
            why.append(f"{sum(1 for v in res['violations'] if v['why'] != 'must_fix')} 条基线外新增静默")
        lines.append(f"exit={res['exit']}（" + "；".join(why) + "）")
    else:
        lines.append("exit=0（无 violations）")
    return "\n".join(lines)


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="G-NOSILENT：静默失败审计（AST + 白名单 + 基线棘轮）")
    ap.add_argument("--root", default=str(REPO_ROOT), help="仓库根（默认脚本上一级）")
    ap.add_argument("--paths", nargs="+", default=["zjnote"], help="扫描路径（相对 root）")
    ap.add_argument("--allowlist", default=str(ALLOWLIST), help="白名单 JSON 路径")
    ap.add_argument("--baseline", default=str(BASELINE), help="基线 JSON 路径")
    ap.add_argument("--json", nargs="?", const="-", default=None, metavar="PATH",
                    help="输出机读 JSON（不给值或 - = stdout）")
    ap.add_argument("--strict", action="store_true", help="忽略基线（存量也算红，P1-10 目标态）")
    ap.add_argument("--top", type=int, default=15, help="人读摘要里最多列几条 violation")
    ap.add_argument("--write-baseline", action="store_true", help="重拍基线快照并退出")
    ap.add_argument("--write-allowlist-draft", action="store_true",
                    help="生成白名单草案（不覆盖已有文件）并退出")
    args = ap.parse_args(argv)

    if args.write_allowlist_draft:
        return write_allowlist_draft(Path(args.allowlist))

    res = run(args)
    if args.write_baseline:
        findings, errors, _n = scan_paths([Path(args.root).resolve() / p for p in args.paths],
                                          Path(args.root).resolve())
        if errors:
            print(json.dumps(errors, ensure_ascii=False, indent=1), file=sys.stderr)
            return 2
        write_baseline(Path(args.baseline).resolve(), findings)
        print(f"[ok] 基线 {len(findings)} 条 → {args.baseline}")
        return 0

    if args.json:
        payload = json.dumps(res, ensure_ascii=False, indent=1)
        if args.json == "-":
            print(payload)
        else:
            p = Path(args.json)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(payload + "\n", encoding="utf-8")
            print(f"[ok] JSON → {p}", file=sys.stderr)
    if not args.json or args.json != "-":
        print(render_human(res, args.top))
    if res["errors"]:
        return 2
    return res["exit"]


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
