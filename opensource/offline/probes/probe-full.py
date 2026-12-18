#!/usr/bin/env python3
"""离线包「全功能复现」探针（R48-P5 · probe-full）。

和 `probe-smoke.py` / `win-verify.ps1` 的分工
--------------------------------------------
· `probe-smoke.py`：开发期冒烟，只验"能不能跑起来"（构建方回归用）；
· `win-verify.ps1`：**用户**自检，落到 `data/diag-offline-*.txt`，人读为主；
· 本文件：**发布验收**用的全功能复现，逐项 PASS/FAIL/SKIP + **机读 JSON**
  （`data/diag-offline-<ts>.json`），给 `--strict` 就是发布门。

两段式
------
1. **无 Key 段（默认，完全离线）**：12 个关键依赖、`zjnote version`、建索引、检索、
   版面、渲染、内置 OCR、HTTP health、文献池、首页；以及**降级提示存在性**——
   没有模型 Key 时 AI 功能必须给出"缺少密钥/未配置"的明确提示，而不是崩溃（发布验收项，
   不是"异常也算正常"）。这一段在任何干净机器上都必须全绿。
2. **有 Key 段（`--with-llm`，真 LLM、会花钱/联网）**：翻译 1 页、图内文字 1 页、
   ask 1 问、notes 1 篇、综述大纲 1 次。Key 来源（任一即可）：
   · 包内「设置」页已配（`library/zjnote.json` + `secrets.json`）；
   · 环境变量 `ZJNOTE_LLM_KEY`（探针桥接到产品读取的 provider key 环境变量）；
   · 产品自己的 `api_key_ref`（如 `env:DEEPSEEK_API_KEY`）已解析到值。
   没有 Key 时整段 SKIP；`--strict` 下 SKIP 也算失败（发布必须两段都跑）。

用法（解压后的包根；Windows）
----------------------------
    runtime\\python.exe -X utf8 scripts\\probe-full.py                     # 无 Key 段
    runtime\\python.exe -X utf8 scripts\\probe-full.py --with-llm          # 加真 LLM 段
    runtime\\python.exe -X utf8 scripts\\probe-full.py --with-llm --strict # 发布门
    runtime\\python.exe -X utf8 scripts\\probe-full.py --check-report data\\diag-offline-*.json

参数
----
    --with-llm         跑真 LLM 段（联网、花钱）
    --strict           SKIP 也算失败（发布用）
    --out DIR          报告目录（默认 `<包根>/data`）
    --report PATH      指定报告文件名（默认 `diag-offline-<时间戳>.json`）
    --timeout SEC      单项超时（默认 180s；LLM 项建议 ≥240）
    --no-serve         不启服务（只跑不需要 HTTP 的项）
    --check-report P   只校验一份既有报告的 schema，然后退出

退出码：0 = 通过；1 = 有 FAIL（或 --strict 下有 SKIP）；2 = 参数/报告 schema 错误。

⚠️ 探针会写**包内** `library/`（索引、LLM 缓存、笔记）与 `data/`（报告）；
   要保留干净种子库的话，在包的一份**副本**上跑，或先备份 `library/`。
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.error
import urllib.request
from pathlib import Path

SCHEMA = "zjnote-offline-probe/1"
PASS, FAIL, SKIP = "PASS", "FAIL", "SKIP"
GROUPS = ("env", "deps", "core", "meta", "index", "rag", "read", "ocr", "http", "degrade", "llm")

# 无 Key 段必须能 import 的 12 个关键依赖（= win-verify.ps1 的清单，发布验收口径）
REQUIRED_MODULES = (
    "fastapi", "uvicorn", "pdfplumber", "pypdfium2", "pypdf", "numpy",
    "PIL", "cv2", "yaml", "requests", "onnxruntime", "rapidocr_onnxruntime",
)

# 降级提示必须包含的字样（产品实测文案：`provider … 缺少密钥：api_key_ref=… 未解析到值`）
DEGRADE_MARKERS = ("缺少密钥", "未配置", "API Key", "Key")

# 前端静态降级文案（键=包内相对路径，值=必须同时出现的片段）
UI_DEGRADE_TEXTS = {
    # v1.52.0：来源徽标改为「密钥：未配置」；保留“未配置”作为可读降级文案判据。
    "web/js/settings.js": ("未配置",),
    "web/js/ask.js": ("鉴权失败", "未配置"),
}

ROOT = Path(__file__).resolve().parent.parent          # 包根（scripts/ 的上一级）


class SkipCheck(Exception):
    """check 内部用来把一项标记为 SKIP（环境不满足，如种子页没有图区）。"""


def bootstrap_path() -> None:
    """让"单独跑"也能 import 包内代码与 deps（run.bat 里本来就设了这些路径）。"""
    for p in (ROOT / "deps", ROOT):
        if p.is_dir() and str(p) not in sys.path:
            sys.path.insert(0, str(p))
    os.environ.setdefault("ZJNOTE_HOME", str(ROOT / "library"))
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")


# ---------------------------------------------------------------------------
# 报告结构（纯函数：单测与 --check-report 共用）
# ---------------------------------------------------------------------------

def new_item(item_id: str, group: str, status: str, detail: str = "", ms: int | None = None) -> dict:
    return {"id": str(item_id), "group": str(group), "status": str(status),
            "detail": str(detail)[:600], "ms": int(ms) if ms is not None else 0}


def summarize(items: list[dict], *, strict: bool = False) -> dict:
    """汇总；`strict=True` 时 SKIP 视为不通过（发布门口径）。"""
    n_pass = sum(1 for i in items if i.get("status") == PASS)
    n_fail = sum(1 for i in items if i.get("status") == FAIL)
    n_skip = sum(1 for i in items if i.get("status") == SKIP)
    ok = n_fail == 0 and (n_skip == 0 or not strict)
    return {"total": len(items), "pass": n_pass, "fail": n_fail, "skip": n_skip, "ok": bool(ok)}


def package_meta(root: Path) -> dict:
    version = ""
    try:
        version = (root / "VERSION").read_text(encoding="utf-8").splitlines()[0].strip()
    except (OSError, IndexError):
        pass
    return {"root": str(root), "version": version,
            "python": platform.python_version(), "platform": platform.platform()}


def build_report(items: list[dict], *, package: dict, with_llm: bool, strict: bool) -> dict:
    return {
        "schema": SCHEMA,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "package": package,
        "mode": {"with_llm": bool(with_llm), "strict": bool(strict)},
        "summary": summarize(items, strict=strict),
        "items": list(items),
    }


def validate_report(obj: object) -> list[str]:
    """报告 schema 自检 → 错误清单（空 = 合法）。单测与 `--check-report` 共用。"""
    errs: list[str] = []
    if not isinstance(obj, dict):
        return ["报告不是 JSON 对象"]
    if obj.get("schema") != SCHEMA:
        errs.append(f"schema 必须等于 {SCHEMA!r}")
    if not isinstance(obj.get("generated_at"), str) or not obj.get("generated_at"):
        errs.append("generated_at 缺失或不是字符串")
    pkg = obj.get("package")
    if not isinstance(pkg, dict):
        errs.append("package 缺失或不是对象")
    else:
        for k in ("root", "version", "python", "platform"):
            if not isinstance(pkg.get(k), str):
                errs.append(f"package.{k} 缺失或不是字符串")
    mode = obj.get("mode")
    if not isinstance(mode, dict) or not isinstance(mode.get("with_llm"), bool) \
            or not isinstance(mode.get("strict"), bool):
        errs.append("mode 必须是 {with_llm: bool, strict: bool}")
    items = obj.get("items")
    if not isinstance(items, list):
        errs.append("items 不是数组")
        return errs
    seen: set[str] = set()
    for idx, it in enumerate(items):
        where = f"items[{idx}]"
        if not isinstance(it, dict):
            errs.append(f"{where} 不是对象")
            continue
        if not isinstance(it.get("id"), str) or not it.get("id"):
            errs.append(f"{where}.id 缺失")
        elif it["id"] in seen:
            errs.append(f"{where}.id 重复：{it['id']}")
        else:
            seen.add(it["id"])
        if it.get("group") not in GROUPS:
            errs.append(f"{where}.group 非法：{it.get('group')!r}")
        if it.get("status") not in (PASS, FAIL, SKIP):
            errs.append(f"{where}.status 非法：{it.get('status')!r}")
        if not isinstance(it.get("detail"), str):
            errs.append(f"{where}.detail 不是字符串")
        if not isinstance(it.get("ms"), int) or it["ms"] < 0:
            errs.append(f"{where}.ms 不是非负整数")
    summary = obj.get("summary")
    if not isinstance(summary, dict):
        errs.append("summary 缺失或不是对象")
    else:
        for k in ("total", "pass", "fail", "skip"):
            if not isinstance(summary.get(k), int) or summary[k] < 0:
                errs.append(f"summary.{k} 不是非负整数")
        if not isinstance(summary.get("ok"), bool):
            errs.append("summary.ok 不是布尔")
        elif all(isinstance(summary.get(k), int) for k in ("total", "pass", "fail", "skip")):
            if summary["total"] != len(items):
                errs.append(f"summary.total={summary['total']} 与 items 数量 {len(items)} 不一致")
            if summary["pass"] + summary["fail"] + summary["skip"] != summary["total"]:
                errs.append("summary 的 pass+fail+skip 不等于 total")
    return errs


def write_report(report: dict, out_dir: Path, *, filename: str = "") -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    name = filename or f"diag-offline-{time.strftime('%Y%m%d-%H%M%S')}.json"
    path = out_dir / name
    path.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    return path


def read_json_report(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8-sig"))


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------

def run_with_timeout(fn, timeout: float):
    """在守护线程里跑 fn，超时抛 TimeoutError（Windows 没有 signal.alarm）。"""
    box: dict[str, object] = {}

    def _target() -> None:
        try:
            box["value"] = fn()
        except BaseException as e:                       # noqa: BLE001 - 原样上抛
            box["error"] = e

    t = threading.Thread(target=_target, daemon=True)
    t.start()
    t.join(timeout)
    if t.is_alive():
        raise TimeoutError(f"超过 {timeout:.0f}s 未返回")
    if "error" in box:
        raise box["error"]                             # type: ignore[misc]
    return box.get("value")


def _need(cond: bool, fail_msg: str, ok_msg: str = "") -> str:
    """断言；PASS 时返回 `ok_msg`。

    报告里的 `detail` 是**发布证据**的一部分，PASS 也必须写"实测到多少"
    （别只写 ok），所以几乎每个用例都显式给 ok_msg。
    """
    if not cond:
        raise AssertionError(fail_msg)
    return ok_msg or "ok"


def http_json(url: str, *, payload: dict | None = None, timeout: float = 30.0,
              method: str = ""):
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(url, data=data,
                                 method=method or ("POST" if data is not None else "GET"))
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", "replace")
            try:
                return resp.status, json.loads(body)
            except json.JSONDecodeError:
                return resp.status, body
    except urllib.error.HTTPError as e:
        # v1.52.0：无 Key 的 AI 入口现在返回 409（不建 job）；探针需要拿到状态与 JSON 体做断言。
        try:
            body = e.read().decode("utf-8", "replace")
        except Exception:
            body = ""
        try:
            return int(e.code), json.loads(body)
        except Exception:
            return int(e.code), body


def ui_degrade_problems(root: Path) -> list[str]:
    """前端降级文案存在性（无 Key 时 UI 必须说"未配置密钥"而不是白屏/崩溃）。"""
    problems: list[str] = []
    for rel, needles in UI_DEGRADE_TEXTS.items():
        p = root / rel
        if not p.is_file():
            problems.append(f"缺前端文件 {rel}")
            continue
        text = p.read_text(encoding="utf-8", errors="replace")
        for needle in needles:
            if needle not in text:
                problems.append(f"{rel} 缺降级文案片段：{needle!r}")
    return problems


def pick_doc_id(root: Path) -> str:
    """从种子库里挑第一篇（`<domain>/<paper_id>`）当探针样本。"""
    papers = root / "library" / "papers"
    metas = sorted(papers.glob("*/*/meta.json")) if papers.is_dir() else []
    if not metas:
        raise SkipCheck("种子库为空（library/papers/*/*/meta.json 不存在）")
    meta = metas[0]
    pid = meta.parent.name
    domain = meta.parent.parent.name
    return f"{domain}/{pid}"


def free_port() -> int:
    s = socket.socket()
    try:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])
    finally:
        s.close()


def wait_health(port: int, *, timeout: float = 90.0) -> dict:
    url = f"http://127.0.0.1:{port}/api/v1/health"
    t0 = time.time()
    last = ""
    while time.time() - t0 < timeout:
        try:
            status, body = http_json(url, timeout=3.0)
            if status == 200 and isinstance(body, dict):
                return body
            last = f"HTTP {status}"
        except Exception as e:                          # noqa: BLE001 - 服务还没起
            last = f"{type(e).__name__}: {e}"
        time.sleep(0.5)
    raise TimeoutError(f"等待 {timeout:.0f}s 仍未就绪：{last}")


# ---------------------------------------------------------------------------
# 探针主体
# ---------------------------------------------------------------------------

class Probe:
    def __init__(self, *, timeout: float = 180.0):
        self.timeout = timeout
        self.items: list[dict] = []

    def add(self, item_id: str, group: str, status: str, detail: str = "", ms: int | None = None) -> None:
        item = new_item(item_id, group, status, detail, ms)
        self.items.append(item)
        tag = {PASS: "[PASS]", FAIL: "[FAIL]", SKIP: "[SKIP]"}.get(status, f"[{status}]")
        print(f"{tag} {item_id}" + (f" : {detail}" if detail else ""), flush=True)

    def check(self, item_id: str, group: str, fn, *, timeout: float | None = None) -> None:
        t0 = time.time()
        try:
            detail = run_with_timeout(fn, timeout or self.timeout)
            status = PASS
        except SkipCheck as e:
            status, detail = SKIP, str(e)
        except Exception as e:                          # noqa: BLE001 - 探针的职责就是分类
            status, detail = FAIL, f"{type(e).__name__}: {e}"
        self.add(item_id, group, status, detail or "ok", ms=(time.time() - t0) * 1000)

    def skip(self, item_id: str, group: str, detail: str) -> None:
        self.add(item_id, group, SKIP, detail)


def probe_env(probe: Probe) -> None:
    probe.check("env.python", "env", lambda: _need(
        sys.version_info[:2] == (3, 12),
        f"需要嵌入式 CPython 3.12，实际 {sys.version.split()[0]}（{sys.executable}）",
        f"CPython {sys.version.split()[0]}（{sys.executable}）"))
    probe.check("env.package-root", "env", lambda: _need(
        (ROOT / "VERSION").is_file() and (ROOT / "zjnote" / "__init__.py").is_file(),
        "包根缺 VERSION 或 zjnote/（解压不完整？）",
        f"包根 {ROOT} 结构完整"))

    def _library_root() -> str:
        from zjnote.config import load_settings
        s = load_settings()
        expected = ROOT / "library"
        ok = Path(s.library_root).resolve() == expected.resolve() or os.environ.get("ZJNOTE_HOME")
        return _need(ok, f"库根={s.library_root}（期望包内 {expected} 或显式 ZJNOTE_HOME）",
                     f"库根={s.library_root}")
    probe.check("env.library-root", "env", _library_root)


def probe_deps(probe: Probe) -> None:
    for mod in REQUIRED_MODULES:
        def _imp(m: str = mod) -> str:
            __import__(m)
            return f"import {m} ok"
        probe.check(f"deps.import.{mod}", "deps", _imp)


def probe_core(probe: Probe) -> None:
    def _import() -> str:
        import zjnote
        return f"zjnote {zjnote.__version__}（{Path(zjnote.__file__).resolve()}）"
    probe.check("core.import", "core", _import)

    def _version_consistent() -> str:
        import zjnote
        first = (ROOT / "VERSION").read_text(encoding="utf-8").splitlines()[0].strip().lstrip("v")
        return _need(zjnote.__version__ == first,
                     f"包内 __version__={zjnote.__version__} != VERSION {first}",
                     f"包内 __version__ 与 VERSION 均为 {first}")
    probe.check("core.version-consistency", "core", _version_consistent)

    def _cli_version() -> str:
        r = subprocess.run([sys.executable, "-m", "zjnote", "version"], text=True,
                           capture_output=True, timeout=120)
        out = ((r.stdout or "") + (r.stderr or "")).strip()
        return _need(r.returncode == 0, f"rc={r.returncode} {out[-200:]}",
                     f"rc=0：{out.splitlines()[0] if out else ''}")
    probe.check("core.cli-version", "core", _cli_version)


def probe_index_and_rag(probe: Probe) -> None:
    def _build() -> str:
        r = subprocess.run([sys.executable, "-m", "zjnote", "index", "build"], text=True,
                           capture_output=True, timeout=600)
        tail = ((r.stdout or "") + (r.stderr or "")).strip().splitlines()[-3:]
        return _need(r.returncode == 0, f"rc={r.returncode} {' / '.join(tail)}",
                     f"rc=0：{' / '.join(tail)}")
    probe.check("index.build", "index", _build, timeout=660)

    def _stats() -> str:
        from zjnote.config import load_settings
        from zjnote.core import store
        s = load_settings()
        c = store.connect(s)
        ndocs = c.execute("select count(*) from documents").fetchone()[0]
        nchunks = c.execute("select count(*) from chunks").fetchone()[0]
        return _need(ndocs >= 3 and nchunks > 0,
                     f"documents={ndocs} chunks={nchunks}（期望 ≥3 篇、chunks>0）",
                     f"documents={ndocs} chunks={nchunks}")
    probe.check("index.stats", "index", _stats)

    def _search() -> str:
        from zjnote.config import load_settings
        from zjnote.rag import retrieve
        s = load_settings()
        hits = retrieve.search(s, "paged attention kv cache", limit=3)
        return _need(bool(hits), "命中 0 条（空 = 索引/检索坏了）", f"命中 {len(hits)} 条")
    probe.check("rag.search", "rag", _search)


def probe_reading(probe: Probe) -> None:
    def _layout() -> str:
        from zjnote.config import load_settings
        from zjnote.reading import layout
        s = load_settings()
        doc = pick_doc_id(ROOT)
        pb = layout.page_blocks(s, doc, 1)
        n = len(pb.get("blocks") or [])
        return _need(bool(n), f"{doc} p1 版面块为空", f"{doc} p1 版面块 {n}")
    probe.check("read.layout", "read", _layout)

    def _render() -> str:
        from zjnote.config import load_settings
        from zjnote.reading import render
        s = load_settings()
        doc = pick_doc_id(ROOT)
        png = render.page_png(s, doc, 1)
        return _need(png[:8] == b"\x89PNG\r\n\x1a\n",
                     f"渲染结果不是 PNG（{len(png)} 字节）", f"PNG {len(png)} 字节")
    probe.check("read.render", "read", _render)

    def _ocr_available() -> str:
        from zjnote.reading import labels
        return _need(bool(labels.ocr_available()),
                     "内置 OCR 不可用（onnxruntime/rapidocr 或 VC++ 运行库缺失）",
                     "内置 OCR 可用")
    probe.check("ocr.available", "ocr", _ocr_available)

    def _ocr_run() -> str:
        from zjnote.config import load_settings
        from zjnote.reading import labels, render
        s = load_settings()
        doc = pick_doc_id(ROOT)
        png = render.page_png(s, doc, 1)
        boxes = labels.ocr_boxes(png, min_h=0)
        return _need(bool(boxes), "识别框 0 个（OCR 真的坏了）", f"识别框 {len(boxes)} 个")
    probe.check("ocr.recognize", "ocr", _ocr_run)


# ---------------------------------------------------------------- HTTP 段 --

def _server_env() -> dict:
    env = dict(os.environ)
    paths = [str(ROOT)]
    if (ROOT / "deps").is_dir():
        paths.append(str(ROOT / "deps"))
    old = env.get("PYTHONPATH") or ""
    env["PYTHONPATH"] = os.pathsep.join([p for p in paths if p] + ([old] if old else []))
    env.setdefault("ZJNOTE_HOME", str(ROOT / "library"))
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def start_server(port: int) -> subprocess.Popen:
    return subprocess.Popen(
        [sys.executable, "-m", "zjnote", "serve", "--port", str(port)],
        cwd=str(ROOT), env=_server_env(), stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT, text=True)


def stop_server(proc: subprocess.Popen) -> str:
    try:
        proc.terminate()
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=10)
    except Exception:                                   # noqa: BLE001 - 清理尽力而为
        pass
    tail = ""
    try:
        out = proc.stdout.read() if proc.stdout else ""
        tail = (out or "").strip().splitlines()[-3:][-1] if (out or "").strip() else ""
    except Exception:                                   # noqa: BLE001
        pass
    return tail


KEY_ENV_VARS = ("DEEPSEEK_API_KEY", "KB_GATEWAY_KEY", "ZJNOTE_LLM_KEY", "ZJNOTE_DATA_DIR")


def _no_key_env() -> dict:
    """起"无 Key"隔离服务的环境：剥掉所有密钥类变量（含全局 ZJNOTE_DATA_DIR，防止写到真库）。"""
    env = _server_env()
    for k in KEY_ENV_VARS:
        env.pop(k, None)
    return env


def make_no_key_home(root: Path) -> tuple[Path, str]:
    """造一个**无 Key 的隔离种子库**：硬链接 1 篇论文 + 空 providers/routes 的 zjnote.json。

    为什么要它：`--strict --with-llm` 是发布门，但"有 Key 环境"下没法在同一进程里
    复现"未配置 Key 时的降级提示"。于是单独起一个剥掉密钥的服务，把这两个用例
    真正跑到（硬链接同一分区几乎零成本，失败才退回复制）。
    """
    doc = pick_doc_id(root)
    domain, pid = doc.split("/", 1)
    src = root / "library" / "papers" / domain / pid
    home = root / "data" / f"probe-nokey-{os.getpid()}-{int(time.time())}"
    dst = home / "papers" / domain / pid
    dst.mkdir(parents=True, exist_ok=True)
    for f in src.iterdir():
        if not f.is_file():
            continue
        target = dst / f.name
        try:
            os.link(f, target)                       # NTFS 同分区硬链接：零拷贝
        except OSError:
            shutil.copy2(f, target)
    (home / "zjnote.json").write_text(
        json.dumps({"version": 1, "providers": {}, "routes": {}}, ensure_ascii=False),
        encoding="utf-8")
    return home, doc


def _run_degrade_checks(probe: Probe, *, port: int, doc_id: str) -> None:
    """无 Key 降级三连：翻译接口逐块报"缺少密钥"、ask 任务 refused、服务不崩。"""

    def _job_count() -> int:
        st, jd = http_json(f"http://127.0.0.1:{port}/api/v1/jobs", timeout=15)
        return len((jd or {}).get("jobs") or []) if st == 200 and isinstance(jd, dict) else -1

    def _degrade_translate() -> str:
        # v1.52.0：无 Key 的 AI 任务在入口 409 拒绝、不建 job（不再"200 空跑逐块失败"）。
        before = _job_count()
        status, data = http_json(
            f"http://127.0.0.1:{port}/api/v1/doc/translate/blocks",
            payload={"doc_id": doc_id, "page": 1}, timeout=60)
        after = _job_count()
        if status != 409 or not isinstance(data, dict):
            return _need(False, f"HTTP {status}：无 Key 应在入口 409 拒绝（不建 job），而不是 200/5xx")
        text = " ".join(str(data.get(k) or "") for k in ("code", "error", "hint"))
        hit = [m for m in DEGRADE_MARKERS if m in text]
        return _need(bool(hit) and before == after,
                     f"HTTP {status} 但文案/任务断言不符：jobs {before}->{after} "
                     f"text={text[:160]!r}",
                     f"HTTP 409，未建 job（{before}->{after}），文案命中 {'/'.join(hit)}")
    probe.check("degrade.translate", "degrade", _degrade_translate, timeout=120)

    def _degrade_ask() -> str:
        before = _job_count()
        status, data = http_json(f"http://127.0.0.1:{port}/api/v1/ask",
                                 payload={"question": "什么是 PagedAttention？"}, timeout=60)
        after = _job_count()
        if status != 409 or not isinstance(data, dict):
            return _need(False, f"HTTP {status}：无 Key 的 ask 应在入口 409 拒绝（不建 job）")
        text = " ".join(str(data.get(k) or "") for k in ("code", "error", "hint"))
        hit = [m for m in DEGRADE_MARKERS if m in text]
        return _need(bool(hit) and before == after,
                     f"HTTP {status} 但文案/任务断言不符：jobs {before}->{after} text={text[:160]!r}",
                     f"HTTP 409，未建 job（{before}->{after}），文案命中 {'/'.join(hit)}")
    probe.check("degrade.ask", "degrade", _degrade_ask, timeout=120)

    def _alive() -> str:
        status, _ = http_json(f"http://127.0.0.1:{port}/api/v1/health", timeout=15)
        return _need(status == 200, "降级用例后服务不健康（进程崩了？）",
                     "降级用例后服务仍存活（HTTP 200）")
    probe.check("degrade.alive", "degrade", _alive)


def probe_degrade_isolated(probe: Probe) -> None:
    """有 Key 的机器上，用**剥掉密钥的隔离服务**把无 Key 降级用例真跑一遍。"""
    home: Path | None = None
    proc: subprocess.Popen | None = None
    try:
        home, doc = make_no_key_home(ROOT)
        env = _no_key_env()
        env["ZJNOTE_HOME"] = str(home)
        r = subprocess.run([sys.executable, "-m", "zjnote", "index", "build"],
                           cwd=str(ROOT), env=env, text=True, capture_output=True, timeout=300)
        if r.returncode != 0:
            raise RuntimeError(f"隔离库建索引失败：{((r.stdout or '') + (r.stderr or ''))[-300:]}")
        port = free_port()
        proc = subprocess.Popen([sys.executable, "-m", "zjnote", "serve", "--port", str(port)],
                                cwd=str(ROOT), env=env, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True)
        wait_health(port, timeout=90)
        _run_degrade_checks(probe, port=port, doc_id=doc)
    except Exception as e:                              # noqa: BLE001 - 隔离环境起不来要报清楚
        for item_id in ("degrade.translate", "degrade.ask", "degrade.alive"):
            probe.add(item_id, "degrade", FAIL, f"无 Key 隔离环境没起来：{type(e).__name__}: {e}")
    finally:
        if proc is not None:
            stop_server(proc)
        if home is not None:
            shutil.rmtree(home, ignore_errors=True)


def probe_http(probe: Probe, *, llm_key_ready: bool, timeout: float) -> None:
    """起一次服务，跑 health/文献池/首页 + 无 Key 降级用例。"""
    port = free_port()
    proc = start_server(port)
    try:
        body = wait_health(port)
        version = str(body.get("version") or "")

        def _health() -> str:
            import zjnote
            return _need(version == zjnote.__version__,
                         f"health.version={version} / 包内={zjnote.__version__}",
                         f"health.version={version}")
        probe.check("http.health", "http", _health)

        def _papers() -> str:
            status, data = http_json(f"http://127.0.0.1:{port}/api/v1/papers", timeout=30)
            items = (data.get("items") or data.get("papers") or []) if isinstance(data, dict) else []
            return _need(status == 200 and bool(items), f"HTTP {status}，{len(items)} 条",
                         f"HTTP {status}，{len(items)} 篇")
        probe.check("http.papers", "http", _papers)

        def _home() -> str:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=30) as resp:
                html = resp.read().decode("utf-8", "replace")
            return _need("<html" in html.lower(), f"首页不是 HTML（{len(html)} 字节）",
                         f"{len(html)} 字节 HTML")
        probe.check("http.home", "http", _home)

        # ---- 降级提示存在性（无 Key 时 AI 必须"报清楚"，不能崩）----
        if llm_key_ready:
            # 本进程/主服务有 Key：改用**剥掉密钥的隔离服务**真跑无 Key 用例
            probe_degrade_isolated(probe)
        else:
            _run_degrade_checks(probe, port=port, doc_id=pick_doc_id(ROOT))
    finally:
        tail = stop_server(proc)
        if tail:
            print(f"[info] 服务日志尾：{tail}", flush=True)


def probe_ui_texts(probe: Probe) -> None:
    def _ui() -> str:
        problems = ui_degrade_problems(ROOT)
        return _need(not problems, "; ".join(problems[:4]),
                     f"{len(UI_DEGRADE_TEXTS)} 个前端文件的降级文案齐全")
    probe.check("degrade.ui-text", "degrade", _ui)


# ------------------------------------------------------------------ LLM 段 --

def llm_key_ready() -> bool:
    """产品侧是否解析得到模型 Key（设置页已配 / 环境变量指向 / 探针专用 env）。"""
    try:
        from zjnote.config import load_settings
        from zjnote.llm import providers
        s = load_settings()
        if any(p.get("has_key") for p in providers.list_profiles(s)):
            return True
    except Exception:                                   # noqa: BLE001 - 配没配都不该让探针崩
        pass
    key = (os.environ.get("ZJNOTE_LLM_KEY") or "").strip()
    if key:
        # 探针桥接：产品按 provider 的 `api_key_ref`（默认 `env:DEEPSEEK_API_KEY`）解析密钥。
        os.environ.setdefault("DEEPSEEK_API_KEY", key)
        return True
    return False


def _template_pdf_bytes() -> bytes:
    """v1.53.9：合成一个等价 OFC 模板 PDF（/Title 是模板占位串），用于验证占位标题判据。

    包内种子没有 OFC 模板 PDF 时不再 SKIP：同一导入链路起真实作用的是"模板占位串被清洗 +
    作者从首页 byline 兜底"，所以现场合成一个 1 页模板即可覆盖（不伪造真实论文）。
    """
    def esc(t: str) -> str:
        return str(t).replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")

    lines = [
        "Conference title, upper and lower case, bolded, 18 point type, centered",
        "A Template Paper for Offline Probe Verification",
        "Alice Zhang, Bob Li",
        "Abstract",
        "This template verifies the offline PDF import path.",
    ]
    content = "BT\n/F1 10 Tf\n" + "".join(
        f"1 0 0 1 72 {760 - i * 14} Tm ({esc(ln)}) Tj\n" for i, ln in enumerate(lines)) + "ET"
    title = lines[0]
    objs = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        "/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        f"<< /Length {len(content.encode('latin-1'))} >>\nstream\n{content}\nendstream",
        f"<< /Title ({esc(title)}) /Author (probe) >>",
    ]
    out = b"%PDF-1.4\n"
    offs = []
    for i, o in enumerate(objs, 1):
        offs.append(len(out))
        out += f"{i} 0 obj\n{o}\nendobj\n".encode("latin-1")
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode("latin-1")
    for off in offs:
        out += f"{off:010d} 00000 n \n".encode("latin-1")
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R /Info {len(objs)} 0 R >>\n".encode("latin-1")
    out += b"startxref\n" + str(xref).encode() + b"\n%%EOF\n"
    return out


def probe_meta(probe: Probe) -> None:
    """R52：入库元数据兜底机制（占位判据 + 文件名兜底 + 首页作者）在**包内**生效。"""
    def _judge() -> str:
        from zjnote.ingest import titlefix as T
        tpl = "Conference title, upper and lower case, bolded, 18 point type, centered"
        if not T.is_placeholder(tpl):
            raise AssertionError(f"占位串未被识别：{tpl!r}")
        if T.sane_meta_title(tpl):
            raise AssertionError("sane_meta_title 仍接受模板占位串")
        if T.filename_title("Tu2D.2_3D Hybrid Bonded EIC-PIC Integration.pdf") != \
                "3D Hybrid Bonded EIC-PIC Integration":
            raise AssertionError("文件名兜底未生效")
        return "占位判据/文件名兜底/元数据拒收 ok"
    probe.check("meta.placeholder", "meta", _judge)

    def _real_pdf() -> str:
        import glob
        import json as _json
        import tempfile
        from pathlib import Path as _P
        lib = _P(os.environ.get("ZJNOTE_HOME") or (ROOT / "library"))
        cands = sorted(glob.glob(str(lib / "papers" / "*" / "*" / "paper.pdf")))
        pick = None
        try:
            import pdfplumber
            for p in cands[:80]:
                try:
                    with pdfplumber.open(p) as doc:
                        if "conference title" in str((doc.metadata or {}).get("Title") or "").lower():
                            pick = p
                            break
                except Exception:                                # noqa: BLE001
                    continue
        except Exception:                                        # noqa: BLE001
            pick = None
        if not pick:
            # v1.53.9：种子库没有 OFC 模板 PDF → 现场合成等价模板（不再 SKIP，避免"模板导入"永远测不到）
            tpl_dir = _P(tempfile.mkdtemp(prefix="zjtpl-"))
            tpl = tpl_dir / "ofc-template.pdf"
            tpl.write_bytes(_template_pdf_bytes())
            pick = str(tpl)
        tmp = tempfile.mkdtemp(prefix="zjmeta-")
        (_P(tmp) / "zjnote.json").write_text(_json.dumps({"ingest": {"verify": False}}), encoding="utf-8")
        _old_home = os.environ.get("ZJNOTE_HOME")
        os.environ["ZJNOTE_HOME"] = tmp
        try:
            from zjnote.config import load_settings
            from zjnote.core import store
            from zjnote.ingest import import_ as I
            s = load_settings(tmp, ignore_env=True)
            c = store.connect(s)
            store.migrate(s, c)
            c.close()
            r = I.import_pdf(s, _P(pick), domain="unclassified", note="none", translate=False)
            metas = list((_P(tmp) / "papers").glob("*/*/meta.json"))
            if not metas:
                raise AssertionError("临时库未生成 meta.json")
            m = _json.loads(metas[0].read_text(encoding="utf-8"))
            if "conference title" in str(m.get("title") or "").lower():
                raise AssertionError("标题仍是模板占位串")
            if not (m.get("authors") or []):
                raise AssertionError("作者仍为空（首页 byline 未落盘）")
            return f"导入模板 PDF → 标题正确、作者 {len(m.get('authors') or [])} 位"
        finally:
            if _old_home is None:
                os.environ.pop("ZJNOTE_HOME", None)
            else:
                os.environ["ZJNOTE_HOME"] = _old_home
    probe.check("meta.import-template-pdf", "meta", _real_pdf)


def _wait_job_http(port: int, job_id: str, *, timeout: float = 240.0, poll: float = 1.0) -> dict:
    """轮询 `/api/v1/jobs/{id}` 直到终态；返回 job dict（含 status/result/error）。"""
    base = f"http://127.0.0.1:{port}"
    t0 = time.time()
    last: dict = {}
    while time.time() - t0 < timeout:
        st, j = http_json(f"{base}/api/v1/jobs/{job_id}", timeout=20)
        if st != 200 or not isinstance(j, dict):
            return {"status": "poll_error", "error": f"HTTP {st}: {j}"}
        last = j
        if j.get("status") in ("done", "error", "timeout", "interrupted", "cancelled",
                               "paused", "pausing"):
            return j
        time.sleep(poll)
    return {"status": "client_timeout", "error": f"等待 {timeout:.0f}s 未结束", "last": last}


def _job_err(j: dict) -> str:
    res = j.get("result") if isinstance(j.get("result"), dict) else {}
    return " | ".join(str(x) for x in (j.get("error"), res.get("error"), j.get("status"))
                      if x)


def _probe_survey_chain(probe: Probe, *, timeout: float) -> None:
    """v1.53.9：综述真实 API 全链路（不再用合成 dry 切片）。

    覆盖：临时库（复制 package library，不污染包）→ 启动 → 种子分类导入 col--demo →
    `POST /survey/outline`（真实 LLM、落盘）→ `GET outline` 校验 → `PUT` 编辑保存 →
    `POST /survey/compile`（按大纲成文）→ 版本列表 + 正文/指标校验。
    产出两个兼容/新增项：
      · `llm.survey-outline`（旧项升级：真实切片 + 落盘，不再是 dry 切片）
      · `llm.survey-chain`（新：编辑保存 + 成文 + 版本）
    """
    import shutil as _sh
    import tempfile as _tf
    from pathlib import Path as _P
    home = _P(_tf.mkdtemp(prefix="zjprobe-survey-"))
    proc = None
    try:
        lib_src = _P(os.environ.get("ZJNOTE_HOME") or (ROOT / "library"))
        lib = home / "library"
        _sh.copytree(lib_src, lib)
        for name in ("secrets.json", ".env"):
            if (lib_src / name).is_file():
                _sh.copy2(lib_src / name, lib / name)
        for f in (lib / "data").glob("index.sqlite*") if (lib / "data").is_dir() else []:
            f.unlink(missing_ok=True)
        old_home = os.environ.get("ZJNOTE_HOME")
        os.environ["ZJNOTE_HOME"] = str(lib)
        port = free_port()
        try:
            proc = start_server(port)
        finally:
            if old_home is None:
                os.environ.pop("ZJNOTE_HOME", None)
            else:
                os.environ["ZJNOTE_HOME"] = old_home
        base = f"http://127.0.0.1:{port}"
        wait_health(port, timeout=90)

        # ① 等 boot slices refresh 把种子分类 col--demo 刷出来
        t0 = time.time()
        slices: list[dict] = []
        while time.time() - t0 < 45:
            st, d = http_json(f"{base}/api/v1/surveys", timeout=15)
            slices = (d or {}).get("slices") or [] if isinstance(d, dict) else []
            if any(x.get("slug") == "col--demo" for x in slices):
                break
            time.sleep(1.0)
        hit = next((x for x in slices if x.get("slug") == "col--demo"), None)
        if not hit:
            raise AssertionError(f"包内无 col--demo 切片（survey_slices={[x.get('slug') for x in slices]}）")

        # ② 生成大纲（真实 API；落盘）
        t0 = time.time()
        st, d = http_json(f"{base}/api/v1/survey/outline",
                          payload={"slug": "col--demo", "use_llm": True}, timeout=90)
        if st != 200 or not isinstance(d, dict) or not d.get("job_id"):
            raise AssertionError(f"POST /survey/outline 失败：HTTP {st} {d}")
        j = _wait_job_http(port, str(d["job_id"]), timeout=max(timeout, 240))
        res = j.get("result") if isinstance(j.get("result"), dict) else {}
        if j.get("status") != "done" or res.get("error"):
            raise AssertionError(f"大纲任务失败：{_job_err(j)}")
        if not res.get("valid"):
            raise AssertionError(f"大纲校验未通过：{res.get('problems')}")
        st, o = http_json(f"{base}/api/v1/survey/outline?slug=col--demo", timeout=30)
        outl = (o or {}).get("outline") if isinstance(o, dict) else None
        if st != 200 or not outl:
            raise AssertionError(f"大纲未落盘（GET outline HTTP {st}）：{o}")
        groups = outl.get("groups") or []
        out_ms = int((time.time() - t0) * 1000)
        probe.add("llm.survey-outline", "llm", PASS,
                  f"真实切片 col--demo（{hit.get('papers_cnt')} 篇）：大纲已落盘，"
                  f"{len(groups)} 个子主题，valid=True（{out_ms} ms，source={o.get('source') or outl.get('source')}）",
                  ms=out_ms)

        # ③ 编辑保存（PUT）
        t0 = time.time()
        edited = json.loads(json.dumps(outl))
        marker = "（probe 编辑标记：保存应持久化）"
        edited["narrative"] = (str(edited.get("narrative") or "") + "\n\n" + marker).strip()
        st, r = http_json(f"{base}/api/v1/survey/outline",
                          payload={"slug": "col--demo", "outline": edited}, timeout=60, method="PUT")
        if st != 200 or not isinstance(r, dict) or not r.get("valid"):
            raise AssertionError(f"PUT outline 保存失败：HTTP {st} {r}")
        st, o2 = http_json(f"{base}/api/v1/survey/outline?slug=col--demo", timeout=30)
        if marker not in str(((o2 or {}).get("outline") or {}).get("narrative") or ""):
            raise AssertionError("编辑后大纲未持久化")
        edit_ms = int((time.time() - t0) * 1000)

        # ④ 按大纲成文（真实 API）→ 版本 + 正文 + 引用校验
        t0 = time.time()
        st, d2 = http_json(f"{base}/api/v1/survey/compile",
                           payload={"slug": "col--demo", "mode": "full", "use_llm": True,
                                    "outline": (o2 or {}).get("outline")}, timeout=90)
        if st != 200 or not isinstance(d2, dict) or not d2.get("job_id"):
            raise AssertionError(f"POST /survey/compile 失败：HTTP {st} {d2}")
        j2 = _wait_job_http(port, str(d2["job_id"]), timeout=max(timeout, 360))
        res2 = j2.get("result") if isinstance(j2.get("result"), dict) else {}
        if j2.get("status") != "done" or res2.get("error"):
            raise AssertionError(f"成文任务失败：{_job_err(j2)}")
        run = res2.get("run") or {}
        run_id = str(run.get("run_id") or "")
        if not run_id:
            raise AssertionError(f"成文未返回版本：{res2}")
        st, open_ = http_json(f"{base}/api/v1/survey?slug=col--demo", timeout=30)
        md = str((open_ or {}).get("markdown") or "") if isinstance(open_, dict) else ""
        if st != 200 or len(md) < 300:
            raise AssertionError(f"成文后正文过短/取不到：HTTP {st} {len(md)} 字")
        st, runsd = http_json(f"{base}/api/v1/survey/runs?slug=col--demo", timeout=30)
        runs = (runsd or {}).get("runs") or [] if isinstance(runsd, dict) else []
        if not any(str(r.get("run_id")) == run_id for r in runs):
            raise AssertionError(f"版本未进版本库：{run_id} / {[r.get('run_id') for r in runs]}")
        m = (res2.get("metrics") or {})
        if int(m.get("out_of_whitelist") or 0) != 0:
            raise AssertionError(f"成文引用越界 {m.get('out_of_whitelist')} 处")
        comp_ms = int((time.time() - t0) * 1000)
        probe.add("llm.survey-chain", "llm", PASS,
                  f"编辑保存({edit_ms} ms) + 按大纲成文({comp_ms} ms) → 版本 {run_id}，"
                  f"正文 {len(md)} 字，引用 {m.get('citations')} 条/越界 0，score={m.get('score')}，"
                  f"版本库 {len(runs)} 版", ms=edit_ms + comp_ms)
    except SkipCheck as e:
        probe.add("llm.survey-outline", "llm", SKIP, str(e), ms=0)
        probe.add("llm.survey-chain", "llm", SKIP, str(e), ms=0)
    except Exception as e:                                      # noqa: BLE001
        msg = f"{type(e).__name__}: {str(e)[:400]}"
        probe.add("llm.survey-outline", "llm", FAIL, msg, ms=0)
        probe.add("llm.survey-chain", "llm", FAIL, msg, ms=0)
    finally:
        if proc is not None:
            stop_server(proc)
        _sh.rmtree(home, ignore_errors=True)


def probe_llm(probe: Probe, *, timeout: float) -> None:
    if not llm_key_ready():
        for item_id in ("llm.translate", "llm.figure-ocr", "llm.ask", "llm.notes",
                        "llm.survey-outline", "llm.survey-chain"):
            probe.skip(item_id, "llm", "未配置模型 Key（--with-llm 段需要 provider key；"
                                      "设置页配置或设 ZJNOTE_LLM_KEY）")
        return

    from zjnote.config import load_settings
    from zjnote.llm.client import LazyLLM
    from zjnote.reading import figures, translate
    from zjnote.rag import answer as answer_mod

    s = load_settings()
    doc = pick_doc_id(ROOT)
    llm = LazyLLM(s)
    try:
        def _translate() -> str:
            res = translate.translate_page(s, llm, doc, 1)
            blocks = res.get("blocks") or []
            done = [b for b in blocks if str(b.get("target") or "").strip()]
            errs = " ".join(str(b.get("error") or "") for b in blocks)[:200]
            sample = str((done[0].get("target") if done else "") or "")[:40]
            return _need(bool(done), f"0/{len(blocks)} 块有译文，err={errs!r}",
                         f"{len(done)}/{len(blocks)} 块有译文（样例：{sample}）")
        probe.check("llm.translate", "llm", _translate, timeout=timeout)

        def _figure_ocr() -> str:
            # ① 产品整页图译链路（真机库有图卡就走这条：识别 → 翻译 → 侧车）
            regions = figures.analyze_page(s, llm, doc, 1, translate=True, persist=False)
            if isinstance(regions, list) and regions:
                targets = [t for r in regions for t in (r.get("texts") or [])
                           if str(t.get("target") or "").strip()]
                return _need(bool(targets), f"{len(regions)} 个图区但 0 条图内译文",
                             f"图区路线：{len(regions)} 个图区，{len(targets)} 条图内译文")
            # ② 种子语料是合成文字页，没有真实图卡 → 用**产品同一条 vision 路由**
            #    （同 provider/model/prompt）直调一次，验证"图内文字识别"这条路在包内真的通。
            from zjnote.llm import prompts
            from zjnote.reading import render
            png = render.page_png(s, doc, 1)
            data, res = llm.vision_json(
                "figure_ocr", prompts.get("FIGURE_OCR"), [png],
                prompt_version=prompts.version_of("FIGURE_OCR") + "|probe",
                cache_meta={"probe": "figure_ocr"})
            items = data if isinstance(data, list) else (
                (data or {}).get("texts") if isinstance(data, dict) else [])
            items = [x for x in (items or []) if isinstance(x, dict) and str(x.get("text") or "").strip()]
            return _need(bool(items), "vision 直调返回 0 条图内文字（视觉链路坏了）",
                         f"vision 直调（种子页无图卡，同一 figure_ocr 路由）识别 {len(items)} 条，"
                         f"tokens_in={getattr(res, 'tokens_in', '?')}")
        probe.check("llm.figure-ocr", "llm", _figure_ocr, timeout=timeout)

        def _ask() -> str:
            ans = answer_mod.ask(s, "PagedAttention 的核心思想是什么？", limit=5, llm=llm)
            text = (answer_mod.answer_text(ans) or "").strip()
            return _need(bool(text) and not getattr(ans, "refused", False),
                         f"{len(text)} 字，refused={getattr(ans, 'refused', None)}",
                         f"{len(text)} 字，refused=False，"
                         f"证据 {len(getattr(ans, 'evidence', []) or [])} 条")
        probe.check("llm.ask", "llm", _ask, timeout=timeout)

        def _notes() -> str:
            from zjnote.ingest import notes_gen
            r = notes_gen.generate_note(s, doc, force=True)
            status = str(r.get("status") or "")
            return _need(status == "written", f"status={status} path={r.get('path')}",
                         f"status=written，{r.get('chars')} 字 → {r.get('path')}")
        probe.check("llm.notes", "llm", _notes, timeout=timeout)

        # v1.53.9：综述真实 API 全链路（真实切片 col--demo / 落盘 / 编辑 / 成文 / 版本）
        _probe_survey_chain(probe, timeout=timeout)
    finally:
        try:
            llm.close()
        except Exception:                               # noqa: BLE001
            pass


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------

def run_probe(*, with_llm: bool, strict: bool, timeout: float, serve: bool) -> dict:
    probe = Probe(timeout=timeout)
    print(f"== zjnote 离线包全功能探针（{SCHEMA}）==", flush=True)
    print(f"包根：{ROOT}｜python {platform.python_version()}｜平台 {platform.platform()}", flush=True)
    # v1.54.0：探针默认在**临时 library 副本**上跑（不写包内 data/index.sqlite / library/data）。
    # 若外层（win-verify）已给 ZJNOTE_HOME 临时副本，则沿用；否则复制一份。
    import shutil as _shp
    import tempfile as _tfp
    from pathlib import Path as _Pp
    _old_home = os.environ.get("ZJNOTE_HOME")
    _tmp_home = None
    try:
        _cur = _Pp(os.environ.get("ZJNOTE_HOME") or (ROOT / "library")).resolve()
        if _cur == (ROOT / "library").resolve():
            _tmp_home = _Pp(_tfp.mkdtemp(prefix="zjprobe-home-")) / "library"
            _shp.copytree(_cur, _tmp_home)
            os.environ["ZJNOTE_HOME"] = str(_tmp_home)
    except Exception:                                      # noqa: BLE001 - 沙箱失败不阻塞探针，但会记录
        _tmp_home = None
    try:
        probe_env(probe)
        probe_deps(probe)
        probe_core(probe)
        probe_index_and_rag(probe)
        probe_reading(probe)
        probe_meta(probe)
        if serve:
            key_ready = llm_key_ready()
            probe_http(probe, llm_key_ready=key_ready, timeout=timeout)
            probe_ui_texts(probe)
        else:
            probe.skip("http.health", "http", "--no-serve：跳过 HTTP 段")
        if with_llm:
            probe_llm(probe, timeout=timeout)
        else:
            for item_id in ("llm.translate", "llm.figure-ocr", "llm.ask", "llm.notes",
                            "llm.survey-outline", "llm.survey-chain"):
                probe.skip(item_id, "llm", "未加 --with-llm（无 Key 段不测真 LLM）")
    except Exception as e:                              # noqa: BLE001 - 保证报告一定落盘
        probe.add("probe.crash", "env", FAIL, f"{type(e).__name__}: {e}", ms=0)
    finally:
        if _old_home is None:
            os.environ.pop("ZJNOTE_HOME", None)
        else:
            os.environ["ZJNOTE_HOME"] = _old_home
        if _tmp_home is not None:
            _shp.rmtree(_tmp_home.parent, ignore_errors=True)
    return build_report(probe.items, package=package_meta(ROOT),
                        with_llm=with_llm, strict=strict)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="zjnote 离线包全功能复现探针（无 Key 段 + 真 LLM 段）")
    ap.add_argument("--with-llm", action="store_true", help="跑真 LLM 段（联网、花钱）")
    ap.add_argument("--strict", action="store_true", help="SKIP 也算失败（发布门）")
    ap.add_argument("--out", default="", help="报告目录（默认 <包根>/data）")
    ap.add_argument("--report", default="", help="报告文件名（默认 diag-offline-<时间戳>.json）")
    ap.add_argument("--timeout", type=float, default=180.0, help="单项超时秒数（默认 180）")
    ap.add_argument("--no-serve", action="store_true", help="不启服务（跳过 HTTP 段）")
    ap.add_argument("--check-report", default="", metavar="PATH",
                    help="只校验既有报告的 schema，然后退出")
    args = ap.parse_args(argv)

    bootstrap_path()

    if args.check_report:
        path = Path(args.check_report)
        try:
            errs = validate_report(read_json_report(path))
        except (OSError, json.JSONDecodeError) as e:
            print(f"✗ 读不了报告 {path}：{type(e).__name__}: {e}")
            return 2
        if errs:
            print(f"✗ 报告 schema 不合法（{len(errs)} 项）：")
            for e in errs:
                print("   -", e)
            return 2
        print(f"✓ 报告 schema 合法：{path}")
        return 0

    report = run_probe(with_llm=args.with_llm, strict=args.strict,
                       timeout=args.timeout, serve=not args.no_serve)
    out_dir = Path(args.out) if args.out else (ROOT / "data")
    try:
        path = write_report(report, out_dir, filename=args.report)
    except OSError as e:
        print(f"\n✗ 报告写入失败（{out_dir}）：{e}", flush=True)
        path = None

    summ = report["summary"]
    print("", flush=True)
    print(f"结论：通过 {summ['pass']} / 失败 {summ['fail']} / 跳过 {summ['skip']}"
          f" → {'PASS' if summ['ok'] else 'FAIL'}"
          + ("（--strict：SKIP 计失败）" if args.strict and not summ["ok"] else ""), flush=True)
    if path is not None:
        print(f"报告：{path}", flush=True)
        errs = validate_report(json.loads(path.read_text(encoding="utf-8")))
        if errs:                                        # 自己写的报告自己先过 schema
            print(f"✗ 报告 schema 自检失败：{errs[:3]}", flush=True)
            return 2
    return 0 if summ["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
