#!/usr/bin/env python3
"""离线包全链路发布门禁（v1.53.9 · offline_full_chain）。

背景
----
v1.53.7 的发布自检（`win-verify.ps1` / `probe-full.py`）只验证了「后端能跑 + 合成 dry 大纲」：
LLM 段默认 SKIP、综述只测 dry 切片、包内 `survey_slices=0`（3 篇 demo 低于 tax 切片阈值）、
无浏览器 E2E / 故障注入 / 重启持久化 / 包目录污染检查。用户要求：**对交付版 offline.zip
做全量复核，保证用户侧全功能全链条完全可用；LLM 段不得 SKIP 冒充通过**。

本脚本就是这道门：对**解压后的包根**（`--root`）逐层验收，输出 PASS/FAIL/SKIP + 证据 + 耗时，
`--strict` 下 LLM 项未执行 / SKIP / FAIL 一律非零退出，`--json-out` / `--md-out` 落机读与
人读报告。

层级
----
L0 包完整性     VERSION / MANIFEST sha256 / 法务件 / 无密钥 / demo 种子（3 篇 + 127 页译文）/
                种子分类 seed-collections.json / 发布脚本（win-verify -WithLlm、probe-full、本脚本）
L1 无 Key 全视图 首次启动（临时库副本）→ health / papers / search / **127 页 layout 全量** /
                渲染 / 图内 hover 数据 / 表格·公式卡数据 / notes 增查 / ask 无 Key 优雅降级 /
                综述空场→col--demo 可见 + outline GET 可用 / settings / 模板 PDF 导入 /
                坏 PDF 拒绝 / 重启持久化
L2 有 Key 全链路 translate / figure OCR / ask / notes / 综述：大纲→保存编辑→成文→版本→
                diff→候选→提案/应用→回滚/删除（col--demo，3 篇起、+1 篇增量；API + 浏览器分工）
L3 故障注入     坏 Key(401) / 空正文 / 上游 500（含熔断快速失败）/ 连接中断；要求不落假版本、
                错误可读、可恢复（换回真 Key 后重新成文成功）
L4 浏览器 E2E   r53_browser（Playwright）：无 Key 阅读器（表格/公式/图内 hover/译文）+ 有 Key
                综述 UI（生成大纲→编辑保存→按大纲成文→候选→版本/对比→提案→应用）
L5 包未被污染   运行前后包目录内容 sha256 指纹对比（库在 /tmp 副本上跑；`PYTHONDONTWRITEBYTECODE=1`）
L6 证据         汇总 JSON（schema zjnote-offline-full-chain/1）+ Markdown 报告

用法
----
    # Linux（仓库代码 + 解压包根；PYTHONPATH 自动带上 .pylibs）
    python3 scripts/offline_full_chain.py --root /tmp/pkg --with-llm --strict \\
        --json-out .work/v153/releases/v1.53.9/report.json \\
        --md-out   .work/v153/releases/v1.53.9/report.md

    # Windows（包内 runtime）
    runtime\\python.exe -X utf8 scripts\\offline_full_chain.py --root . --with-llm --strict

Key 来源（任一）：`--key`、`--key-file secrets.json`（如 `<repo>/secrets.json`）、
`--real-config`（读 `<repo>/{zjnote.json,secrets.json}`）、`ZJNOTE_LLM_KEY` 环境变量、
包内 `library/secrets.json`。生成配置默认写 `nanhuinfer / DeepSeek-V4.1-Flash`（思考 off，
与 v1.53.7「新库默认 off」口径一致）；`--real-config` / `--config` 可改用真机配置（含 high）。

退出码：0 = 全 PASS（strict 下无 SKIP）；1 = 有 FAIL / strict 下 SKIP；2 = 参数/环境错误。
"""
from __future__ import annotations

import sys as _sys
_sys.dont_write_bytecode = True   # v1.54.0：门禁自身不得在包内写 __pycache__（否则 L0.no-secrets 误伤）

import argparse
import base64
import hashlib
import importlib.util
import json
import os
import platform
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

SCHEMA = "zjnote-offline-full-chain/1"
HERE = Path(__file__).resolve()
DEFAULT_BROWSER_HELPER = "<repo>/scripts/r53_browser.py"
DEFAULT_LLM_PROFILE = "nanhuinfer"
DEFAULT_LLM_MODEL = "DeepSeek-V4.1-Flash"
DEFAULT_LLM_BASE_URL = "https://api.deepseek.com/v1"
DEFAULT_DEMO_DOCS = (
    ("ml.attention/1706.03762", 15, "Attention Is All You Need"),
    ("ml.agent/2309.16609", 59, "Qwen Technical Report"),
    ("machine_learning/2412.19437", 53, "DeepSeek-V3 Technical Report"),
)
PASS, FAIL, SKIP = "PASS", "FAIL", "SKIP"
LEVELS = ("L0", "L1", "L2", "L3", "L4", "L5", "L6")
KEY_ENV_VARS = ("DEEPSEEK_API_KEY", "KB_GATEWAY_KEY", "ZJNOTE_LLM_KEY",
                "OPENAI_API_KEY", "ANTHROPIC_API_KEY")


# ---------------------------------------------------------------------------
# 通用小工具
# ---------------------------------------------------------------------------

def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def free_port() -> int:
    s = socket.socket()
    try:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])
    finally:
        s.close()


def _tail(text: str, n: int = 400) -> str:
    text = (text or "").strip()
    return text[-n:] if len(text) > n else text


def _brief(obj, n: int = 300) -> str:
    try:
        s = json.dumps(obj, ensure_ascii=False)
    except Exception:                                          # noqa: BLE001
        s = str(obj)
    return s[:n]


class Gate:
    """收集层级检查项；每项 PASS/FAIL/SKIP + 证据 + 耗时。"""

    def __init__(self) -> None:
        self.items: list[dict] = []

    def add(self, iid: str, level: str, status: str, detail: str = "",
            ms: int | None = None, evidence: dict | None = None) -> None:
        it = {"id": iid, "level": level, "status": status,
              "detail": str(detail)[:1200], "ms": int(ms or 0)}
        if evidence:
            it["evidence"] = evidence
        self.items.append(it)
        tag = {PASS: "[PASS]", FAIL: "[FAIL]", SKIP: "[SKIP]"}.get(status, f"[{status}]")
        print(f"{tag} {iid}: {it['detail']}", flush=True)

    def check(self, iid: str, level: str, fn, *, timeout: str = "") -> None:
        t0 = time.time()
        try:
            res = fn()
            if isinstance(res, tuple):
                status, detail = res[0], res[1]
                ev = res[2] if len(res) > 2 and isinstance(res[2], dict) else None
            else:
                status, detail, ev = PASS, str(res), None
        except _Skip as e:
            status, detail, ev = SKIP, str(e), None
        except Exception as e:                                 # noqa: BLE001
            status, detail, ev = FAIL, f"{type(e).__name__}: {str(e)[:600]}", None
        self.add(iid, level, status, detail, ms=int((time.time() - t0) * 1000), evidence=ev)

    def summary(self, *, strict: bool, require_browser: bool = False) -> dict:
        """口径：--strict 下（1）任何 FAIL 即失败；（2）L2/L3 的 LLM 项未 PASS（含 SKIP）=失败；
        （3）L0/L1/L4/L5/L6 的 SKIP 也失败——**但 L4 浏览器在无 Playwright/助手时允许 SKIP**
        （发布要求 LLM 项不得 SKIP；浏览器在无图形环境显式点名，除非 --require-browser）。
        """
        by = {lv: {"pass": 0, "fail": 0, "skip": 0} for lv in LEVELS}
        for it in self.items:
            lv = it.get("level") if it.get("level") in by else "L6"
            by[lv][it["status"].lower()] = by[lv].get(it["status"].lower(), 0) + 1
        n_pass = sum(1 for it in self.items if it["status"] == PASS)
        n_fail = sum(1 for it in self.items if it["status"] == FAIL)
        n_skip = sum(1 for it in self.items if it["status"] == SKIP)
        llm_items = [it for it in self.items if it["id"].startswith("L2.") or it["id"].startswith("L3.")]
        llm_unrun = [it["id"] for it in llm_items if it["status"] != PASS]
        hard_skip = [it["id"] for it in self.items
                     if it["status"] == SKIP and not it["id"].startswith("L4.")]
        browser_skip = [it["id"] for it in self.items
                        if it["status"] == SKIP and it["id"].startswith("L4.")]
        ok = n_fail == 0
        if strict:
            ok = ok and not llm_unrun and not hard_skip
            if require_browser:
                ok = ok and not browser_skip
        return {"total": len(self.items), "pass": n_pass, "fail": n_fail, "skip": n_skip,
                "llm_items": len(llm_items), "llm_not_passed": llm_unrun,
                "hard_skips": hard_skip, "browser_skips": browser_skip,
                "require_browser": bool(require_browser),
                "ok": bool(ok), "by_level": by}


class _Skip(Exception):
    pass


# ---------------------------------------------------------------------------
# HTTP / 服务 / 子进程
# ---------------------------------------------------------------------------

def _http(base: str, path: str, payload: dict | None = None, *, method: str | None = None,
          timeout: float = 60.0, raw: bool = False):
    """返回 (status, obj_or_bytes, err)。status=0 表示连接层失败；`raw=True` 时返回原始字节。"""
    url = base.rstrip("/") + path
    data = None
    headers = {"Accept": "*/*" if raw else "application/json"}
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers,
                                 method=method or ("POST" if payload is not None else "GET"))
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read()
            if raw:
                return r.status, body, ""
            ctype = str(r.headers.get("Content-Type") or "")
            if "json" in ctype or path.startswith("/api/"):
                try:
                    return r.status, json.loads(body.decode("utf-8", "replace")), ""
                except Exception:                              # noqa: BLE001
                    return r.status, {"_raw": body[:2000].decode("utf-8", "replace")}, ""
            return r.status, body, ""
    except urllib.error.HTTPError as e:
        body = e.read()
        if raw:
            return e.code, body, ""
        try:
            return e.code, json.loads(body.decode("utf-8", "replace")), ""
        except Exception:                                      # noqa: BLE001
            return e.code, {"_raw": body[:2000].decode("utf-8", "replace")}, ""
    except Exception as e:                                     # noqa: BLE001
        return 0, {"_error": f"{type(e).__name__}: {e}"}, f"{type(e).__name__}: {e}"


def _wait_job(base: str, job_id: str, timeout: float, *, poll: float = 1.0) -> tuple[dict, float]:
    t0 = time.time()
    last: dict = {}
    while time.time() - t0 < timeout:
        st, j, err = _http(base, f"/api/v1/jobs/{urllib.parse.quote(str(job_id))}", timeout=30)
        if st != 200 or not isinstance(j, dict):
            return {"_poll_status": st, "_poll_error": err or j, "status": "client_error"}, time.time() - t0
        last = j
        if j.get("status") in ("done", "error", "timeout", "interrupted", "cancelled",
                               "paused", "pausing"):
            return j, time.time() - t0
        time.sleep(poll)
    return {"_timed_out": True, "status": "client_timeout", "last": last}, time.time() - t0


def _job_error(j: dict) -> str:
    res = j.get("result") if isinstance(j.get("result"), dict) else {}
    parts = [str(j.get("error") or ""), str(res.get("error") or "")]
    if j.get("status") in ("timeout", "interrupted", "cancelled", "client_timeout"):
        parts.append(f"status={j.get('status')}")
    if j.get("_timed_out"):
        parts.append("客户端等待超时")
    return " | ".join(p for p in parts if p).strip()


def _wait_health(base: str, timeout: float = 90.0) -> dict:
    t0 = time.time()
    last: dict = {}
    while time.time() - t0 < timeout:
        st, obj, _ = _http(base, "/api/v1/health", timeout=5)
        if st == 200 and isinstance(obj, dict) and obj.get("ok"):
            return obj
        last = obj if isinstance(obj, dict) else {}
        time.sleep(0.5)
    raise RuntimeError(f"服务未在 {timeout:.0f}s 内就绪（最后：{_brief(last, 200)}）")


def _base_env(root: Path, home: Path, *, strip_keys: bool = False,
              extra: dict | None = None) -> dict:
    env = dict(os.environ)
    paths = [str(root), str(root / ".pylibs"), str(root / "deps")]
    for c in (os.environ.get("ZJNOTE_PYLIBS") or "", "<repo>/.pylibs"):
        if c and Path(c).is_dir():
            paths.append(c)
    old = env.get("PYTHONPATH") or ""
    if old:
        paths.append(old)
    env["PYTHONPATH"] = os.pathsep.join(dict.fromkeys(p for p in paths if p))
    env["ZJNOTE_HOME"] = str(home)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["ZJNOTE_NO_BROWSER"] = "1"
    env.pop("ZJNOTE_DATA_DIR", None)
    if strip_keys:
        for k in KEY_ENV_VARS:
            env.pop(k, None)
    if extra:
        env.update({k: str(v) for k, v in extra.items()})
    return env


def _pick_python(root: Path, explicit: str = "") -> str:
    if explicit:
        return explicit
    if os.name == "nt" and (root / "runtime" / "python.exe").is_file():
        return str(root / "runtime" / "python.exe")
    return sys.executable


class Server:
    def __init__(self, root: Path, home: Path, port: int, log_path: Path, *,
                 strip_keys: bool = False, extra_env: dict | None = None,
                 python: str = "") -> None:
        self.root, self.home, self.port, self.log_path = root, home, port, log_path
        self.env = _base_env(root, home, strip_keys=strip_keys, extra=extra_env)
        self.python = _pick_python(root, python)
        self.proc: subprocess.Popen | None = None
        self._log = None

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def start(self, timeout: float = 90.0) -> dict:
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self._log = open(self.log_path, "wb")
        self.proc = subprocess.Popen(
            [self.python, "-m", "zjnote", "serve", "--port", str(self.port)],
            cwd=str(self.root), env=self.env, stdout=self._log, stderr=subprocess.STDOUT)
        return _wait_health(self.base, timeout=timeout)

    def log_tail(self, n: int = 1500) -> str:
        try:
            return _tail(self.log_path.read_text(encoding="utf-8", errors="replace"), n)
        except OSError:
            return ""

    def stop(self) -> None:
        if self.proc is not None:
            try:
                self.proc.terminate()
                try:
                    self.proc.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
                    self.proc.wait(timeout=10)
            except Exception:                                  # noqa: BLE001
                pass
            self.proc = None
        if self._log is not None:
            try:
                self._log.close()
            except Exception:                                  # noqa: BLE001
                pass
            self._log = None

    def __enter__(self) -> "Server":
        self.start()
        return self

    def __exit__(self, *exc) -> None:
        self.stop()


def _run_worker(root: Path, home: Path, task: str, wargs: dict, *, timeout: float = 300,
                strip_keys: bool = False, python: str = "") -> tuple[dict, str]:
    env = _base_env(root, home, strip_keys=strip_keys)
    cmd = [_pick_python(root, python), "-X", "utf8", str(HERE),
           "--worker", task, "--worker-args", json.dumps(wargs, ensure_ascii=False)]
    try:
        r = subprocess.run(cmd, cwd=str(root), env=env, capture_output=True, text=True,
                           timeout=timeout)
    except subprocess.TimeoutExpired:
        return {"_error": f"worker {task} 超时（>{timeout:.0f}s）"}, "timeout"
    out = (r.stdout or "").strip()
    err = (r.stderr or "").strip()
    for line in reversed(out.splitlines()):
        line = line.strip()
        if line.startswith("WJSON:"):
            try:
                return json.loads(line[len("WJSON:"):]), err
            except json.JSONDecodeError:
                break
        if line.startswith("{"):
            try:
                return json.loads(line), err
            except json.JSONDecodeError:
                break
    return {"_error": f"worker {task} 无 JSON 输出（rc={r.returncode}）: {_tail(err or out, 600)}"}, err


# ---------------------------------------------------------------------------
# 模板 PDF（1 页最小合法 PDF；带 /Info /Title 以触发占位标题判据）
# ---------------------------------------------------------------------------

def make_pdf(lines: list[str], *, title: str = "") -> bytes:
    def esc(t: str) -> str:
        return str(t).replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")

    content = "BT\n/F1 10 Tf\n" + "".join(
        f"1 0 0 1 72 {760 - i * 14} Tm ({esc(line)}) Tj\n" for i, line in enumerate(lines)
    ) + "ET"
    objs = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        "/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        f"<< /Length {len(content.encode('latin-1'))} >>\nstream\n{content}\nendstream",
    ]
    if title:
        objs.append(f"<< /Title ({esc(title)}) /Author (zjnote full-chain) >>")
    out = b"%PDF-1.4\n"
    offs = []
    for i, o in enumerate(objs, 1):
        offs.append(len(out))
        out += f"{i} 0 obj\n{o}\nendobj\n".encode("latin-1")
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode("latin-1")
    for off in offs:
        out += f"{off:010d} 00000 n \n".encode("latin-1")
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R".encode("latin-1")
    if title:
        out += f" /Info {len(objs)} 0 R".encode("latin-1")
    out += b" >>\nstartxref\n" + str(xref).encode() + b"\n%%EOF\n"
    return out


def template_pdf() -> bytes:
    """OFC 风格模板 PDF：/Title 是模板占位串（用于验证占位判据 + 文件名/正文兜底）。"""
    return make_pdf(
        ["Conference title, upper and lower case, bolded, 18 point type, centered",
         "A Template Paper for Offline Import Verification",
         "Alice Zhang, Bob Li",
         "Abstract",
         "This template verifies the offline PDF import path."],
        title="Conference title, upper and lower case, bolded, 18 point type, centered")


def incremental_pdf() -> bytes:
    """增量提案用第 4 篇（合成测试论文；非真实论文，不带 DOI/arXiv）。"""
    return make_pdf(
        ["Incremental Demo Paper: Efficient Attention Kernels",
         "Demo Author, Test Writer",
         "Abstract",
         "We present a synthetic paper used to verify incremental survey proposals.",
         "1 Introduction",
         "Efficient attention kernels reduce memory traffic for long sequences."])


# ---------------------------------------------------------------------------
# Worker 模式（在同一包根 env 下跑产品代码；避免门禁进程 import 产品代码）
# ---------------------------------------------------------------------------

def worker_main(task: str, wargs: dict) -> int:
    out: dict
    try:
        from zjnote.config import load_settings
        s = load_settings()
        if task == "layout-all":
            from zjnote.reading import layout
            t0 = time.time()
            total = ok = empty = 0
            roles: dict[str, int] = {}
            table_pages: dict[str, list[int]] = {}
            table_card_pages: dict[str, list[int]] = {}
            formula_pages: dict[str, list[int]] = {}
            per_doc: list[dict] = []
            for item in wargs.get("docs") or []:
                doc, pages = str(item.get("doc_id")), int(item.get("pages") or 0)
                t_doc = time.time()
                d_ok = d_empty = 0
                for p in range(1, pages + 1):
                    pb = layout.page_blocks(s, doc, p)
                    blocks = pb.get("blocks") or []
                    total += 1
                    if blocks:
                        ok += 1
                        d_ok += 1
                    else:
                        empty += 1
                        d_empty += 1
                    page_roles = {str(b.get("role") or "?") for b in blocks}
                    for r in page_roles:
                        roles[r] = roles.get(r, 0) + 1
                    if "table" in page_roles:
                        table_pages.setdefault(doc, []).append(p)
                        _has_card = False
                        for _b in blocks:
                            if str(_b.get("role") or "") == "table":
                                _tb = _b.get("tbl") or {}
                                _body = str(_b.get("raw") or _b.get("text") or "").replace(" ", "")
                                if (_tb and not _tb.get("noTable")
                                        and len(_tb.get("rows") or []) >= 2 and len(_body) >= 8):
                                    _has_card = True
                        if _has_card:
                            table_card_pages.setdefault(doc, []).append(p)
                    if "formula" in page_roles:
                        formula_pages.setdefault(doc, []).append(p)
                per_doc.append({"doc_id": doc, "pages": pages, "ok": d_ok,
                                "empty": d_empty, "ms": int((time.time() - t_doc) * 1000)})
            out = {"pages": total, "ok": ok, "empty": empty,
                   "ms": int((time.time() - t0) * 1000), "roles": roles,
                   "table_pages": table_pages, "table_card_pages": table_card_pages,
                   "formula_pages": formula_pages, "per_doc": per_doc}
        elif task == "translate-one":
            from zjnote.llm.client import LazyLLM
            from zjnote.reading import translate
            doc, page = str(wargs["doc_id"]), int(wargs.get("page") or 1)
            t0 = time.time()
            llm = LazyLLM(s)
            try:
                res = translate.translate_page(s, llm, doc, page)
            finally:
                try:
                    llm.close()
                except Exception:                              # noqa: BLE001
                    pass
            blocks = res.get("blocks") or []
            done = [b for b in blocks if str(b.get("target") or "").strip()
                    or any(str(x.get("target") or "").strip() for x in (b.get("sentences") or []))]
            sk = s.data_dir / "translations" / doc.replace("/", "__") / f"p{page}.json"
            sidecar_ok = False
            try:
                if sk.is_file():
                    obj = json.loads(sk.read_text(encoding="utf-8", errors="replace"))
                    sidecar_ok = obj.get("complete") is True and bool(obj.get("blocks"))
            except Exception:                                  # noqa: BLE001
                sidecar_ok = False
            out = {"doc_id": doc, "page": page, "blocks": len(blocks), "done": len(done),
                   "sample": str((done[0].get("target") if done else "") or "")[:60],
                   "sidecar": str(sk), "sidecar_exists": sk.is_file(),
                   "sidecar_ok": sidecar_ok,
                   "ms": int((time.time() - t0) * 1000)}
        elif task == "figure-ocr-one":
            # 图内文字真实 OCR：走产品同一条 vision 路由/提示词（`figure_ocr` + FIGURE_OCR）。
            # 为什么不跑整页 `analyze_page(translate=True)`：demo 图卡页有 31 条文字，
            # 逐条翻译要 2–4 分钟，门禁时间不可控；OCR 能力本身一次 vision 调用即可验证，
            # 整页侧车/热区另由 L1 `/doc/figures` 与 L4 浏览器 hover 验证。
            from zjnote.llm import prompts
            from zjnote.llm.client import LazyLLM
            from zjnote.reading import render
            doc, page = str(wargs["doc_id"]), int(wargs.get("page") or 1)
            t0 = time.time()
            llm = LazyLLM(s)
            try:
                png = render.page_png(s, doc, page)
                data, vres = llm.vision_json(
                    "figure_ocr", prompts.get("FIGURE_OCR"), [png],
                    prompt_version=prompts.version_of("FIGURE_OCR") + "|fullchain",
                    cache_meta={"probe": "fullchain_figure_ocr"})
            finally:
                try:
                    llm.close()
                except Exception:                              # noqa: BLE001
                    pass
            items = data if isinstance(data, list) else (
                (data or {}).get("texts") if isinstance(data, dict) else [])
            items = [x for x in (items or []) if isinstance(x, dict)
                     and str(x.get("text") or "").strip()]
            targets = [str(x.get("text")) for x in items]
            out = {"doc_id": doc, "page": page, "mode": "vision_direct",
                   "regions": 1, "texts": len(items),
                   "sample": (targets[0] if targets else "")[:60],
                   "tokens_in": int(getattr(vres, "tokens_in", 0) or 0),
                   "ms": int((time.time() - t0) * 1000)}
        elif task == "ask-one":
            from zjnote.llm.client import LazyLLM
            from zjnote.rag import answer as answer_mod
            q = str(wargs["question"])
            t0 = time.time()
            llm = LazyLLM(s)
            try:
                ans = answer_mod.ask(s, q, limit=5, llm=llm)
            finally:
                try:
                    llm.close()
                except Exception:                              # noqa: BLE001
                    pass
            text = (answer_mod.answer_text(ans) or "").strip()
            out = {"question": q, "chars": len(text), "refused": bool(getattr(ans, "refused", False)),
                   "evidence": len(getattr(ans, "evidence", []) or []),
                   "sample": text[:120], "ms": int((time.time() - t0) * 1000)}
        elif task == "notes-one":
            from zjnote.ingest import notes_gen
            doc = str(wargs["doc_id"])
            t0 = time.time()
            r = notes_gen.generate_note(s, doc, force=True)
            out = {"doc_id": doc, "status": str(r.get("status") or ""),
                   "chars": int(r.get("chars") or 0), "path": str(r.get("path") or ""),
                   "ms": int((time.time() - t0) * 1000)}
        else:
            out = {"_error": f"未知 worker：{task}"}
    except Exception as e:                                     # noqa: BLE001
        import traceback
        out = {"_error": f"{type(e).__name__}: {e}", "trace": _tail(traceback.format_exc(), 1200)}
    print("WJSON:" + json.dumps(out, ensure_ascii=False), flush=True)
    return 0


# ---------------------------------------------------------------------------
# L0 包完整性
# ---------------------------------------------------------------------------

REQUIRED_FILES = (
    "VERSION", "MANIFEST.md", "README.md", "README-安装向导.txt", "requirements-offline.txt",
    "run.bat", "停止系统.bat", "runtime/python.exe", "zjnote/__init__.py",
    "zjnote/data/taxonomy.yaml", "web/index.html", "library/zjnote.json",
    "library/seed-collections.json", "library/translation-manifest.json",
    "library/sidecar-manifest.json", "library/PAPERS-NOTICE.md",
    "LICENSE", "LICENSE-AGPL-3.0-or-later.txt", "NOTICE", "SOURCE-OFFER.md",
    "THIRD-PARTY-NOTICES.md", "scripts/win-verify.ps1", "scripts/probe-full.py",
    "scripts/offline_full_chain.py",
)
LEGAL_FILES = ("LICENSE", "LICENSE-AGPL-3.0-or-later.txt", "NOTICE", "SOURCE-OFFER.md",
               "THIRD-PARTY-NOTICES.md")
HYGIENE_NAME = re.compile(
    r"(?:\.bak(?:$|[-._])|\.orig$|\.rej$|\.tmp$|\.temp$|~$|\.pyc$|\.pyo$|\.swp$|\.swo$"
    r"|^\.env(?:$|\.)|^secrets\.json$|\.sqlite3?$|\.db$|\.pem$|\.key$|\.p12$|\.pfx$)", re.I)


def _version_of_pkg(root: Path) -> tuple[str, str]:
    vtext = (root / "VERSION").read_text(encoding="utf-8", errors="replace") if (root / "VERSION").is_file() else ""
    pkg_ver = ""
    if vtext.strip():
        m = re.search(r"v?(\d+\.\d+\.\d+)", vtext.splitlines()[0])
        pkg_ver = m.group(1) if m else ""
    init = (root / "zjnote" / "__init__.py").read_text(encoding="utf-8", errors="replace") \
        if (root / "zjnote" / "__init__.py").is_file() else ""
    m2 = re.search(r"""__version__\s*=\s*["']([^"']+)["']""", init)
    return pkg_ver, (m2.group(1) if m2 else "")


def check_l0(gate: Gate, root: Path) -> dict:
    """L0：结构 / MANIFEST / 法务 / 无密钥 / 种子 / 发布脚本。"""
    info: dict = {}

    def _files() -> tuple[str, str]:
        probs = [f"缺 {n}" for n in REQUIRED_FILES if not (root / n).exists()]
        if probs:
            raise AssertionError("；".join(probs[:10]))
        return PASS, f"{len(REQUIRED_FILES)} 个必备文件齐全"
    gate.check("L0.files", "L0", _files)

    def _manifest() -> tuple[str, str]:
        man = (root / "MANIFEST.md").read_text(encoding="utf-8", errors="replace")
        rows = re.findall(r"^\| ([^|]+) \| (\d+) \| ([0-9a-f]{64}) \|$", man, flags=re.M)
        if not rows:
            raise AssertionError("MANIFEST.md 无可解析文件行")
        bad = []
        for rel, size, digest in rows:
            f = root / rel
            if not f.is_file():
                bad.append(f"缺 {rel}")
            elif f.stat().st_size != int(size) or sha256_file(f) != digest:
                bad.append(f"不一致 {rel}")
        if bad:
            raise AssertionError(f"MANIFEST 不一致 {len(bad)} 处：{bad[:6]}")
        info["manifest_files"] = len(rows)
        return PASS, f"{len(rows)} 个文件逐一 sha256 一致"
    gate.check("L0.manifest", "L0", _manifest)

    def _version() -> tuple[str, str]:
        pkg_ver, init_ver = _version_of_pkg(root)
        info["version"] = pkg_ver
        if not pkg_ver or not init_ver:
            raise AssertionError(f"VERSION={pkg_ver!r} / __version__={init_ver!r} 读不到")
        if pkg_ver != init_ver:
            raise AssertionError(f"VERSION={pkg_ver} != 包内 __init__={init_ver}")
        return PASS, f"VERSION v{pkg_ver} == zjnote/__init__.py {init_ver}"
    gate.check("L0.version", "L0", _version)

    def _legal() -> tuple[str, str]:
        probs = [n for n in LEGAL_FILES if not (root / n).is_file()
                 or (root / n).stat().st_size < 100]
        if probs:
            raise AssertionError("法务件缺失/为空：" + "、".join(probs))
        notice = (root / "THIRD-PARTY-NOTICES.md").read_text(encoding="utf-8", errors="replace")
        if "许可" not in notice and "License" not in notice:
            raise AssertionError("THIRD-PARTY-NOTICES.md 未见许可信息")
        licenses_n = len(list((root / "licenses").glob("*"))) if (root / "licenses").is_dir() else 0
        if licenses_n < 5:
            raise AssertionError(f"licenses/ 仅 {licenses_n} 个组件目录")
        return PASS, f"法务件 {len(LEGAL_FILES)} 件齐全；licenses/ {licenses_n} 个组件"
    gate.check("L0.legal", "L0", _legal)

    def _clean() -> tuple[str, str]:
        bad: list[str] = []
        for f in root.rglob("*"):
            if not f.is_file():
                continue
            rel = f.relative_to(root).as_posix()
            # deps/ 是 Windows 首次运行 run.bat 引导出的依赖目录（certifi 的 cacert.pem 等
            # 会被 HYGIENE_NAME 误当密钥/证书）；它不是种子数据，包完整性由 MANIFEST/构建器
            # 另行保证，审计时不把它算作包内文件。
            if rel.startswith(("runtime/", "wheels/", "licenses/", "deps/")):
                continue
            if HYGIENE_NAME.search(f.name):
                bad.append(rel)
        demo_sec = root / "library" / "secrets.json"
        if demo_sec.is_file():
            bad.append("library/secrets.json")
        if bad:
            raise AssertionError("包内有密钥/备份/本地库类文件：" + "、".join(bad[:8]))
        # 明文 sk- 扫描（配置/文档/脚本；不扫二进制）
        hits: list[str] = []
        pat = re.compile(r"\bsk-[A-Za-z0-9_\-]{20,}")
        for rel in ("library/zjnote.json", "scripts/probe-full.py", "scripts/offline_full_chain.py",
                    "scripts/win-verify.ps1", "VERSION", "README.md", "README-安装向导.txt"):
            p = root / rel
            if p.is_file() and p.stat().st_size < 2_000_000:
                for m in pat.finditer(p.read_text(encoding="utf-8", errors="replace")):
                    val = m.group(0)
                    if not val.startswith("sk-test-"):
                        hits.append(f"{rel}: {val[:10]}…")
        if hits:
            raise AssertionError("明文密钥特征命中：" + "；".join(hits[:5]))
        return PASS, "无 .env/secrets.json/*.sqlite/备份/明文 sk- 密钥"
    gate.check("L0.no-secrets", "L0", _clean)

    def _seeds() -> tuple[str, str, dict]:
        lib = root / "library"
        cfg = json.loads((lib / "zjnote.json").read_text(encoding="utf-8"))
        if cfg.get("demo") is not True:
            raise AssertionError("library/zjnote.json 未声明 demo:true")
        paths = sorted((lib / "papers").glob("*/*/paper.pdf"))
        if len(paths) != 3:
            raise AssertionError(f"library/papers 下 paper.pdf 数量={len(paths)}（期望 3）")
        tr_n = len(list((lib / "data" / "translations").glob("*/p*.json")))
        if tr_n != 127:
            raise AssertionError(f"demo 译文 sidecar 数量={tr_n}（期望 127）")
        seed_p = lib / "seed-collections.json"
        seed = json.loads(seed_p.read_text(encoding="utf-8"))
        if seed.get("schema") != "zjnote-seed-collections/1":
            raise AssertionError(f"seed-collections schema 非法：{seed.get('schema')!r}")
        cols = seed.get("collections") or []
        if not cols:
            raise AssertionError("seed-collections.collections 为空")
        known = {f"{p.parent.parent.name}/{p.parent.name}" for p in paths}
        for c in cols:
            dids = [str(d) for d in (c.get("doc_ids") or [])]
            miss = [d for d in dids if d not in known]
            if miss:
                raise AssertionError(f"种子分类 {c.get('slug')} 引用不存在的论文：{miss}")
            if not str(c.get("name") or "").strip():
                raise AssertionError("种子分类缺 name")
        slugs = [str(c.get("slug")) for c in cols]
        if "demo" not in slugs:
            raise AssertionError(f"种子分类缺 demo（实际 {slugs}）")
        ev = {"papers": len(paths), "translation_pages": tr_n,
              "seed_collections": [{c.get("slug"): len(c.get("doc_ids") or [])} for c in cols]}
        return PASS, f"demo 3 篇 + 127 页译文 + 种子分类 {slugs}（col--demo 3 篇）", ev
    gate.check("L0.seeds", "L0", _seeds)

    def _release_scripts() -> tuple[str, str]:
        p = root / "scripts" / "win-verify.ps1"
        txt = p.read_text(encoding="utf-8-sig", errors="replace") if p.is_file() else ""
        if "-WithLlm" not in txt:
            raise AssertionError("win-verify.ps1 不支持 -WithLlm（发布门禁未接入 LLM 段）")
        if "offline_full_chain.py" not in txt:
            raise AssertionError("win-verify.ps1 未调用 offline_full_chain.py")
        if not (root / "scripts" / "win-full-chain.bat").is_file():
            raise AssertionError("缺 scripts/win-full-chain.bat")
        probe = (root / "scripts" / "probe-full.py").read_text(encoding="utf-8", errors="replace")
        for need in ("llm.survey-chain", "--with-llm", "--strict"):
            if need not in probe:
                raise AssertionError(f"probe-full.py 缺 {need}")
        return PASS, "win-verify.ps1(-WithLlm)/win-full-chain.bat/probe-full(llm.survey-chain) 齐备"
    gate.check("L0.release-scripts", "L0", _release_scripts)
    return info


# ---------------------------------------------------------------------------
# L1 无 Key 全视图
# ---------------------------------------------------------------------------

def _import_pdf_via_api(base: str, name: str, pdf_bytes: bytes, *, timeout: float = 180) -> dict:
    """POST /api/v1/import（b64 文件）并等任务结束，返回 {job, doc_ids, ok, error}。"""
    payload = {"files": [{"name": name, "b64": base64.b64encode(pdf_bytes).decode()}],
               "domain": "unclassified", "note": "none", "translate": False}
    st, d, err = _http(base, "/api/v1/import", payload, timeout=90)
    if st != 200 or not isinstance(d, dict) or not d.get("job_id"):
        return {"ok": False, "error": f"POST /import HTTP {st}: {err or _brief(d)}", "job": d}
    j, dt = _wait_job(base, str(d["job_id"]), timeout=timeout)
    res = j.get("result") if isinstance(j.get("result"), dict) else {}
    items = res.get("items") or []
    doc_ids = [str(x.get("doc_id")) for x in items if x.get("doc_id")]
    return {"ok": j.get("status") == "done", "job": j, "doc_ids": doc_ids,
            "items": items, "error": _job_error(j), "ms": int(dt * 1000),
            "status": j.get("status")}


def _index_build(root: Path, lib: Path, python: str = "", *, timeout: float = 300) -> tuple[bool, str]:
    """在临时库副本上跑 `zjnote index build --workers 4`（建 page_layout + FTS；~11 s）。"""
    env = _base_env(root, lib, strip_keys=True)
    try:
        r = subprocess.run([_pick_python(root, python), "-m", "zjnote", "index", "build",
                            "--workers", "4"], cwd=str(root), env=env,
                           capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return False, f"index build 超时（>{timeout:.0f}s）"
    if r.returncode != 0:
        return False, f"index build rc={r.returncode}: {_tail((r.stderr or '') + (r.stdout or ''), 400)}"
    return True, _tail(r.stdout, 300)


def run_l1(gate: Gate, root: Path, lib_src: Path, work: Path, *, python: str = "",
           timeout: float = 300, compile_timeout: float = 420) -> dict:
    """L1：临时库副本（无 Key）→ 启动 → 全视图检查 → 重启持久化。返回供 L4 复用的 server。"""
    out: dict = {}
    lib = work / "library-l1"
    if lib.exists():
        shutil.rmtree(lib)
    shutil.copytree(lib_src, lib)
    seed_p = lib / "seed-collections.json"
    demo_seed = Path(__file__).resolve().parent.parent / "opensource" / "offline" / "demo" / "seed-collections.json"
    if not seed_p.is_file() and demo_seed.is_file():
        shutil.copy2(demo_seed, seed_p)
    for stale in ("secrets.json", ".env"):
        (lib / stale).unlink(missing_ok=True)
    for f in (lib / "data").glob("index.sqlite*") if (lib / "data").is_dir() else []:
        f.unlink(missing_ok=True)

    # ---- 建索引（page_layout + FTS；127 页；~11 s）----
    idx_ok, idx_msg = _index_build(root, lib, python, timeout=300)
    out["index_build"] = {"ok": idx_ok, "msg": idx_msg}
    if not idx_ok:
        gate.add("L1.index-build", "L1", FAIL, f"index build 失败：{idx_msg}")
    else:
        gate.add("L1.index-build", "L1", PASS, f"index build 完成（127 页版面 + FTS；{idx_msg[-120:]}）")

    # ---- 127 页 layout 全量（产品同一条 page_blocks；在本地 /tmp 副本上）----
    docs = []
    man_p = lib / "translation-manifest.json"
    if man_p.is_file():
        try:
            man = json.loads(man_p.read_text(encoding="utf-8"))
            for e in man.get("papers") or []:
                docs.append({"doc_id": str(e.get("doc_id")), "pages": int(e.get("pages") or 0)})
        except Exception:                                      # noqa: BLE001
            docs = []
    if not docs:
        docs = [{"doc_id": d, "pages": n} for d, n, _t in DEFAULT_DEMO_DOCS]
    out["docs"] = docs

    def _layout_all():
        t0 = time.time()
        r, err = _run_worker(root, lib, "layout-all", {"docs": docs}, timeout=600,
                             strip_keys=True, python=python)
        if r.get("_error"):
            raise AssertionError(f"layout worker 失败：{r['_error']} {_tail(err, 300)}")
        if int(r.get("pages") or 0) != sum(int(d["pages"]) for d in docs):
            raise AssertionError(f"页数不符：{r.get('pages')} != {sum(d['pages'] for d in docs)}")
        if int(r.get("empty") or 0) != 0:
            raise AssertionError(f"{r.get('empty')} 页 layout 为空（期望 127 页全部有块）")
        if not r.get("table_pages"):
            raise AssertionError("全库未发现 table 角色块（表格卡数据源缺失）")
        if not r.get("formula_pages"):
            raise AssertionError("全库未发现 formula 角色块（公式卡数据源缺失）")
        out["layout"] = r
        return PASS, (f"{r['pages']} 页 layout 全量有块（{r.get('ms')} ms）；"
                      f"table 页 {sum(len(v) for v in r['table_pages'].values())}、"
                      f"formula 页 {sum(len(v) for v in r['formula_pages'].values())}；"
                      f"roles={ {k: v for k, v in (r.get('roles') or {}).items() if k in ('table', 'formula', 'figure')} }")
    gate.check("L1.layout-127", "L1", _layout_all)

    # 选演示页面（来自 layout 结果）
    lay = out.get("layout") or {}
    _cards = lay.get("table_card_pages") or {}
    t_doc = next((d for d, ps in _cards.items() if ps), "")
    t_page = (_cards.get(t_doc) or [0])[0] if t_doc else 0
    if not t_doc:
        t_doc = next((d for d, ps in (lay.get("table_pages") or {}).items() if ps), "ml.attention/1706.03762")
        t_page = ((lay.get("table_pages") or {}).get(t_doc) or [6])[0]
    f_doc = next((d for d, ps in (lay.get("formula_pages") or {}).items() if ps), "ml.agent/2309.16609")
    f_page = ((lay.get("formula_pages") or {}).get(f_doc) or [49])[0]
    fig_page = 3
    out.update({"table": (t_doc, t_page), "table_card": (t_doc, t_page),
                "formula": (f_doc, f_page), "fig_page": fig_page})

    port = free_port()
    srv = Server(root, lib, port, work / "logs" / "l1-server.log", strip_keys=True, python=python)
    out["server"] = srv
    out["port"] = port
    try:
        health = srv.start(timeout=120)
        base = srv.base
        out["base"] = base
        pkg_ver, _ = _version_of_pkg(root)

        def _health():
            if not health.get("ok"):
                raise AssertionError(f"health.ok={health.get('ok')}")
            ver = str(health.get("version") or "")
            if pkg_ver and ver != pkg_ver:
                raise AssertionError(f"health.version={ver} != 包 VERSION={pkg_ver}")
            if str(health.get("library")) != str(lib):
                raise AssertionError(f"health.library={health.get('library')} 不是 /tmp 副本 {lib}")
            if health.get("migrations") not in ("ok", None):
                raise AssertionError(f"migrations={health.get('migrations')}")
            lk = health.get("llm_key") or {}
            if lk.get("has_key") or lk.get("tail4"):
                raise AssertionError(f"无 Key 启动却解析到 Key：{lk}")
            return PASS, f"health ok，version={ver}，library=临时副本，migrations={health.get('migrations')}，无 Key"
        gate.check("L1.health", "L1", _health)

        def _papers():
            st, d, err = _http(base, "/api/v1/papers?per=50", timeout=30)
            items = (d or {}).get("items") or [] if isinstance(d, dict) else []
            if st != 200 or len(items) != 3:
                raise AssertionError(f"HTTP {st}，papers={len(items)}（期望 3）：{err or _brief(d)}")
            titles = " ".join(str(x.get("title") or "") for x in items)
            for need in ("Attention", "Qwen", "DeepSeek-V3"):
                if need not in titles:
                    raise AssertionError(f"文献池缺 {need}：{titles[:200]}")
            return PASS, f"3 篇 demo 齐全：{titles[:120]}"
        gate.check("L1.papers", "L1", _papers)

        def _search():
            st, d, err = _http(base, "/api/v1/search?q=attention&limit=5", timeout=60)
            if st != 200 or not isinstance(d, dict):
                raise AssertionError(f"HTTP {st}：{err or _brief(d)}")
            res = d.get("results") or []
            if not res:
                raise AssertionError(f"检索 0 条（degraded={d.get('degraded')} {d.get('degraded_reason')}）")
            return PASS, f"检索 attention → {len(res)} 条（{d.get('search_ms')} ms）"
        gate.check("L1.search", "L1", _search)

        def _layout_sample():
            for doc, page, need_role, label in ((t_doc, t_page, "table", "表格"),
                                                (f_doc, f_page, "formula", "公式")):
                st, d, err = _http(base, f"/api/v1/doc/layout?doc_id={urllib.parse.quote(doc)}&page={page}", timeout=120)
                blocks = (d or {}).get("blocks") or [] if isinstance(d, dict) else []
                roles = {str(b.get("role") or "") for b in blocks}
                if st != 200 or not blocks or need_role not in roles:
                    raise AssertionError(f"{label}页 {doc} p{page}: HTTP {st}，blocks={len(blocks)}，roles={sorted(roles)}，{err}")
            return PASS, f"表格页 {t_doc} p{t_page}（role=table）与公式页 {f_doc} p{f_page}（role=formula）经 API 可读"
        gate.check("L1.layout-sample", "L1", _layout_sample)

        def _render():
            doc, page = t_doc, t_page
            st, body, err = _http(base, f"/api/v1/doc/page.png?doc_id={urllib.parse.quote(doc)}&page={page}&dpi=130", timeout=120, raw=True)
            if st != 200 or not isinstance(body, (bytes, bytearray)) or not bytes(body).startswith(b"\x89PNG"):
                raise AssertionError(f"page.png HTTP {st} bytes={len(body) if isinstance(body, (bytes, bytearray)) else '?'} {err}")
            return PASS, f"渲染 {doc} p{page} → PNG {len(body)} 字节"
        gate.check("L1.render", "L1", _render)

        def _figures():
            doc, page = "ml.attention/1706.03762", fig_page
            st, d, err = _http(base, f"/api/v1/doc/figures?doc_id={urllib.parse.quote(doc)}&page={page}", timeout=180)
            if st != 200 or not isinstance(d, dict):
                raise AssertionError(f"HTTP {st}：{err or _brief(d)}")
            regions = d.get("regions") or []
            targets = [t for r in regions for t in (r.get("texts") or [])
                       if str(t.get("target") or "").strip()]
            if not regions or not targets:
                raise AssertionError(f"图内 hover 数据为空：regions={len(regions)} targets={len(targets)}")
            sample = str((targets[0] or {}).get("target") or "")[:40]
            return PASS, f"图内文字 {doc} p{page}：{len(regions)} 图区 / {len(targets)} 条译文（hover 数据，样例：{sample}）"
        gate.check("L1.figures", "L1", _figures)

        note_marker = {"content": "全链路门禁用笔记：验证 notes 增查与重启持久化。", "doc_id": "ml.attention/1706.03762"}

        def _notes():
            st, d, err = _http(base, "/api/v1/notes", timeout=30)
            if st != 200 or not isinstance(d, dict):
                raise AssertionError(f"GET /notes HTTP {st}：{err or _brief(d)}")
            st2, n, err2 = _http(base, "/api/v1/notes", {"doc_id": note_marker["doc_id"],
                                                          "content": note_marker["content"],
                                                          "kind": "note"}, timeout=30)
            if st2 != 200 or not isinstance(n, dict) or not n.get("note_id"):
                raise AssertionError(f"POST /notes HTTP {st2}：{err2 or _brief(n)}")
            note_marker["note_id"] = n["note_id"]
            st3, d3, _ = _http(base, "/api/v1/notes", timeout=30)
            ids = [str(x.get("note_id")) for x in ((d3 or {}).get("items") or [])]
            if n["note_id"] not in ids:
                raise AssertionError("新建笔记未出现在 GET /notes")
            return PASS, f"notes：建 1 条（{n['note_id'][:12]}…）并回读命中"
        gate.check("L1.notes", "L1", _notes)

        def _ask_nokey():
            st0, j0, _ = _http(base, "/api/v1/jobs", timeout=20)
            before = len((j0 or {}).get("jobs") or []) if st0 == 200 and isinstance(j0, dict) else -1
            st, d, err = _http(base, "/api/v1/ask", {"question": "Attention Is All You Need 的核心贡献是什么？"}, timeout=40)
            st1, j1, _ = _http(base, "/api/v1/jobs", timeout=20)
            after = len((j1 or {}).get("jobs") or []) if st1 == 200 and isinstance(j1, dict) else -1
            text = " ".join(str((d or {}).get(k) or "") for k in ("code", "error", "hint")) if isinstance(d, dict) else ""
            if st != 409 or not any(w in text for w in ("Key", "密钥", "llm_key_missing", "未配置")):
                raise AssertionError(f"无 Key ask 应 409+可读提示，实际 HTTP {st}：{err or _brief(d)}")
            if before != after:
                raise AssertionError(f"无 Key ask 却创建了任务：jobs {before}→{after}")
            return PASS, f"无 Key ask → HTTP 409，未建 job（{before}→{after}），文案：{text[:90]}"
        gate.check("L1.ask-no-key", "L1", _ask_nokey)

        def _survey():
            # 后台 boot slices refresh：轮询直到 col--demo 出现
            t0 = time.time()
            slugs: list[dict] = []
            while time.time() - t0 < 40:
                st, d, _ = _http(base, "/api/v1/surveys", timeout=20)
                slugs = (d or {}).get("slices") or [] if isinstance(d, dict) else []
                if any(x.get("slug") == "col--demo" for x in slugs):
                    break
                time.sleep(1.0)
            hit = next((x for x in slugs if x.get("slug") == "col--demo"), None)
            if not hit:
                raise AssertionError(f"survey_slices 未出现 col--demo（实际：{[x.get('slug') for x in slugs]}）")
            if int(hit.get("papers_cnt") or 0) != 3:
                raise AssertionError(f"col--demo papers_cnt={hit.get('papers_cnt')}（期望 3）")
            st, o, err = _http(base, "/api/v1/survey/outline?slug=col--demo", timeout=20)
            if st != 200 or not isinstance(o, dict) or "outline" not in o:
                raise AssertionError(f"GET outline HTTP {st}：{err or _brief(o)}")
            st2, ctx, err2 = _http(base, "/api/v1/survey/outline/context?slug=col--demo", timeout=60)
            if st2 != 200 or not isinstance(ctx, dict) or int(ctx.get("count") or 0) != 3:
                raise AssertionError(f"outline/context HTTP {st2} count={ctx.get('count') if isinstance(ctx, dict) else '?'}：{err2}")
            st3, cur, _ = _http(base, "/api/v1/survey?slug=col--demo", timeout=20)
            if st3 != 404:
                raise AssertionError(f"无版本时 GET /survey 应 404（明确空态），实际 {st3}")
            return PASS, (f"col--demo 切片出现（3 篇，{hit.get('title')}）；GET outline=200（outline=None 可生成）；"
                          f"context=3 篇；无版本时 /survey=404 文案可读")
        gate.check("L1.survey-demo", "L1", _survey)

        def _settings():
            st, d, err = _http(base, "/api/v1/settings", timeout=30)
            if st != 200 or not isinstance(d, dict) or "providers" not in d or "routes" not in d:
                raise AssertionError(f"HTTP {st}：{err or _brief(d)}")
            return PASS, f"settings 可读（providers={len(d.get('providers') or {})}，routes={len(d.get('routes') or {})}）"
        gate.check("L1.settings", "L1", _settings)

        def _import():
            st0, p0, _ = _http(base, "/api/v1/papers?per=50", timeout=30)
            n0 = len(((p0 or {}).get("items") or [])) if isinstance(p0, dict) else 0
            r = _import_pdf_via_api(base, "template-demo.pdf", template_pdf(), timeout=180)
            if not r.get("ok"):
                raise AssertionError(f"模板 PDF 导入任务未成功：status={r.get('status')} err={r.get('error')}")
            items = r.get("items") or []
            first = items[0] if items else {}
            if not first.get("ok") or not first.get("doc_id"):
                raise AssertionError(f"导入项失败：{_brief(first)}")
            title = str(first.get("title") or "")
            if "conference title" in title.lower():
                raise AssertionError(f"模板占位标题未被清洗：{title!r}")
            if not first.get("doc_id"):
                raise AssertionError("导入未产出 doc_id")
            st, p1, _ = _http(base, "/api/v1/papers?per=50", timeout=30)
            items1 = (p1 or {}).get("items") or [] if isinstance(p1, dict) else []
            if len(items1) != n0 + 1:
                raise AssertionError(f"导入后文献池 {len(items1)} != {n0}+1")
            out["imported_doc"] = first["doc_id"]
            out["imported_title"] = title
            # 坏 PDF：必须被拒、文案可读、不增文献
            bad = _import_pdf_via_api(base, "bad.pdf", b"this is not a pdf at all", timeout=90)
            err = bad.get("error") or ""
            bad_items = bad.get("items") or []
            bad_ok = any(x.get("rejected") for x in bad_items)
            if bad.get("ok") or not (bad_ok or "PDF" in err):
                raise AssertionError(f"坏 PDF 未被明确拒绝：status={bad.get('status')} err={err[:200]}")
            if not any(w in (err + " " + _brief(bad_items)) for w in ("PDF", "解析", "坏", "损坏")):
                raise AssertionError(f"坏 PDF 错误文案不可读：{err[:200]}")
            st2, p2, _ = _http(base, "/api/v1/papers?per=50", timeout=30)
            n2 = len(((p2 or {}).get("items") or [])) if isinstance(p2, dict) else -1
            if n2 != len(items1):
                raise AssertionError(f"坏 PDF 后文献池变化：{len(items1)}→{n2}")
            return PASS, (f"模板 PDF 导入成功（{first['doc_id'][:48]}…，标题已去占位：{title[:48]}）；"
                          f"坏 PDF 被拒（含 rejected/可读错误，文献池仍 {n2} 篇）")
        gate.check("L1.import", "L1", _import)

        # ---- 重启持久化 ----
        def _restart():
            srv.stop()
            health2 = srv.start(timeout=120)
            if not health2.get("ok"):
                raise AssertionError("重启后 health 失败")
            st, d, _ = _http(base, "/api/v1/papers?per=50", timeout=30)
            n = len(((d or {}).get("items") or [])) if isinstance(d, dict) else -1
            if n != 4:
                raise AssertionError(f"重启后文献池={n}（期望 4：3 demo + 1 模板导入）")
            st, nt, _ = _http(base, "/api/v1/notes", timeout=30)
            ids = [str(x.get("note_id")) for x in ((nt or {}).get("items") or [])]
            if note_marker.get("note_id") not in ids:
                raise AssertionError("重启后笔记丢失")
            # 切片持久化 + 种子分类幂等（不重复）
            t0 = time.time()
            while time.time() - t0 < 30:
                st, sv, _ = _http(base, "/api/v1/surveys", timeout=20)
                if any(x.get("slug") == "col--demo" for x in ((sv or {}).get("slices") or [])):
                    break
                time.sleep(1.0)
            st, cols, _ = _http(base, "/api/v1/collections?with_docs=true", timeout=20)
            cl = (cols or {}).get("items") or [] if isinstance(cols, dict) else []
            if len(cl) != 1 or len((cl[0].get("doc_ids") or [])) != 3:
                raise AssertionError(f"重启后种子分类幂等失败：{[(c.get('slug'), len(c.get('doc_ids') or [])) for c in cl]}")
            st, se, _ = _http(base, "/api/v1/search?q=kernels&limit=3", timeout=60)
            # 导入的论文不一定入库 FTS（two_phase），只要求检索接口不崩
            if st != 200:
                raise AssertionError(f"重启后 search HTTP {st}")
            return PASS, f"重启后：文献 4 篇、笔记保留、col--demo 仍在、种子分类仍 1 个（3 篇，未重复导入）"
        gate.check("L1.restart-persist", "L1", _restart)
    except Exception as e:                                     # noqa: BLE001
        gate.add("L1.server", "L1", FAIL, f"L1 阶段异常：{type(e).__name__}: {e}")
    return out


# ---------------------------------------------------------------------------
# L4 浏览器 E2E（r53_browser）
# ---------------------------------------------------------------------------

def _load_browser_helper(path: str):
    p = Path(path)
    if not p.is_file():
        return None, f"缺浏览器助手 {p}"
    try:
        spec = importlib.util.spec_from_file_location("fc_r53_browser", str(p))
        mod = importlib.util.module_from_spec(spec)
        sys.modules["fc_r53_browser"] = mod
        spec.loader.exec_module(mod)
        return mod, ""
    except Exception as e:                                     # noqa: BLE001
        return None, f"加载 {p} 失败：{type(e).__name__}: {e}"


def _js(page, expr: str, arg=None):
    try:
        return page.evaluate(expr, arg) if arg is not None else page.evaluate(expr)
    except Exception as e:                                     # noqa: BLE001
        return {"_eval_error": f"{type(e).__name__}: {e}"}


def _wait_js(page, expr: str, *, timeout: float, poll: int = 600, arg=None):
    t0 = time.time()
    last = None
    while time.time() - t0 < timeout:
        last = _js(page, expr, arg)
        if last:
            return last
        page.wait_for_timeout(poll)
    return last


def run_l4_nokey(gate: Gate, port: int, helper: str, out_dir: Path,
                 table: tuple[str, int] = ("ml.agent/2309.16609", 7),
                 formula: tuple[str, int] = ("ml.agent/2309.16609", 49)) -> None:
    """L4a：无 Key 阅读器（论文池/127 页抽查/表格/公式/图内 hover/译文/笔记页）。"""
    mod, why = _load_browser_helper(helper)
    if mod is None:
        gate.add("L4.browser-nokey", "L4", SKIP, why)
        return
    shots = out_dir / "screens"
    shots.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    try:
        with mod.Browser(port=port) as b:
            page = b.page
            # ① 文献池
            b.goto("papers", wait_ms=2600)
            r = b.wait_for_view("papers", timeout=25)
            if not r.get("ok"):
                raise AssertionError(f"papers 视图未就绪：{r.get('state')} {r.get('reason')}")
            txt = _js(page, "() => (document.querySelector('#view-papers')?.innerText || '')") or ""
            if not all(k in txt for k in ("Attention Is All You Need", "Qwen", "DeepSeek-V3")):
                raise AssertionError("文献池未显示 3 篇 demo 论文")
            b.shot(str(shots / "papers.png"))
            # ② 阅读器多页抽查：首/尾页 + 表格页 + 公式页 + 图内文字页
            cases = [
                ("ml.attention/1706.03762", 1, "first", None),
                (str(table[0]), int(table[1]), "table", "table"),
                ("ml.attention/1706.03762", 3, "figure", "figure"),
                (str(formula[0]), int(formula[1]), "formula", "formula"),
                ("ml.agent/2309.16609", 59, "last", None),
                ("machine_learning/2412.19437", 53, "last", None),
            ]
            page_res: dict[str, dict] = {}
            for _ci, (doc, pg, tag, need) in enumerate(cases):
                # 同一文档不同页走 hash 路由不会触发整页重载 → 用 query 强制新文档导航
                page.goto(f"{b.base}/?t={_ci}#reader?doc={urllib.parse.quote(doc)}&page={pg}",
                          wait_until="domcontentloaded")
                wr = b.wait_for_view("reader", timeout=45, settle_ms=500)
                if not wr.get("ok"):
                    raise AssertionError(f"reader {tag} {doc} p{pg} 未就绪：{wr.get('state')} {wr.get('reason')}")
                # 等卡片渲染
                info = _wait_js(page, """() => {
                    const rail = document.querySelector('#r-rail');
                    const pars = rail ? rail.querySelectorAll('.par').length : 0;
                    if (pars < 1) return null;
                    const tp = (typeof window.__transProbe === 'function') ? window.__transProbe() : null;
                    return {pars, tables: rail.querySelectorAll('table.tbl-card').length,
                            formals: rail.querySelectorAll('.notr[data-role="formula"]').length,
                            figs: rail.querySelectorAll('.figbox').length,
                            trans_blocks: tp ? tp.translated_blocks : null,
                            trans_missing: tp ? tp.missing_n : null,
                            trans_error: tp && tp.error || ''};
                }""", timeout=30, poll=700)
                if not isinstance(info, dict) or info.get("pars", 0) < 1:
                    raise AssertionError(f"reader {tag} {doc} p{pg} 无卡片：{_brief(info)}")
                page_res[f"{doc}:p{pg}"] = info
                if need == "table" and info.get("tables", 0) < 1:
                    raise AssertionError(f"表格页 {doc} p{pg} 未渲染 table.tbl-card（info={_brief(info)}）")
                if need == "formula" and info.get("formals", 0) < 1:
                    raise AssertionError(f"公式页 {doc} p{pg} 未渲染公式卡（info={_brief(info)}）")
                if need == "figure" and info.get("figs", 0) < 1:
                    raise AssertionError(f"图卡页 {doc} p{pg} 未渲染 .figbox（info={_brief(info)}）")
                # 译文存在性（表格/公式页跳过译文断言）
                if need not in ("table", "formula") and (info.get("trans_blocks") or 0) < 1:
                    raise AssertionError(f"阅读器 {doc} p{pg} 译文未加载：{_brief(info)}")
                if need == "table":
                    b.shot(str(shots / "reader-table.png"))
                if need == "formula":
                    b.shot(str(shots / "reader-formula.png"))
            # ③ 图内文字 hover 热区（点击图卡「图内文字」→ 热区出现）
            page.goto(f"{b.base}/?t=fig#reader?doc={urllib.parse.quote('ml.attention/1706.03762')}&page=3",
                      wait_until="domcontentloaded")
            b.wait_for_view("reader", timeout=45, settle_ms=500)
            _wait_js(page, "() => (document.querySelectorAll('#r-rail .figbox').length || 0) > 0", timeout=25)
            fp = _js(page, "async () => (typeof window.__figTextProbe === 'function') ? await window.__figTextProbe(12000) : {error: '缺 __figTextProbe'}")
            hp = _js(page, "() => (typeof window.__hoverProbe === 'function') ? window.__hoverProbe() : {error: '缺 __hoverProbe'}")
            hot = int((fp or {}).get("hot") or 0) if isinstance(fp, dict) else 0
            if hot < 1:
                raise AssertionError(f"图内文字热区未出现：{_brief(fp)}")
            if not isinstance(hp, dict) or hp.get("error") or not hp.get("acts_inside"):
                raise AssertionError(f"卡片按钮/悬停探针异常：{_brief(hp)}")
            b.shot(str(shots / "reader-figure-hover.png"))
            console_errs = list(b.console_errors or [])
            if console_errs:
                raise AssertionError(f"浏览器控制台错误 {len(console_errs)} 条：{console_errs[:3]}")
            gate.add("L4.browser-nokey", "L4", PASS,
                     f"阅读器抽查 6 页（首/尾/表格/公式/图卡）全部渲染；table.tbl-card 有卡、"
                     f"公式卡有卡；图内 hot={hot}；卡片按钮内聚={hp.get('acts_inside')} "
                     f"gap={hp.get('gap_px')}px；控制台 0 error（{int((time.time() - t0) * 1000)} ms）",
                     ms=int((time.time() - t0) * 1000),
                     evidence={"pages": page_res, "fig": fp, "hover": hp})
            return
    except RuntimeError as e:
        if "BROWSER_SKIPPED" in str(e):
            gate.add("L4.browser-nokey", "L4", SKIP, str(e)[:300])
        else:
            gate.add("L4.browser-nokey", "L4", FAIL, f"{type(e).__name__}: {str(e)[:400]}")
    except Exception as e:                                     # noqa: BLE001
        gate.add("L4.browser-nokey", "L4", FAIL, f"{type(e).__name__}: {str(e)[:500]}")


def _browser_survey_phase1(gate: Gate, port: int, base: str, helper: str,
                           out_dir: Path, timeout: float, compile_timeout: float) -> dict:
    """L4b 上半：综述 UI 生成大纲 → 编辑保存 → 按大纲成文 → 候选 → 版本/对比。"""
    mod, why = _load_browser_helper(helper)
    res: dict = {}
    if mod is None:
        raise _Skip(why)
    shots = out_dir / "screens"
    shots.mkdir(parents=True, exist_ok=True)
    with mod.Browser(port=port) as b:
        page = b.page
        b.goto("survey", wait_ms=3000)
        wr = b.wait_for_view("survey", timeout=30)
        if not wr.get("ok"):
            raise AssertionError(f"survey 视图未就绪：{wr.get('state')} {wr.get('reason')}")
        sl = _wait_js(page, """() => {
            const el = document.querySelector('.slice[data-slug="col--demo"]');
            return el ? {text: el.innerText.trim().slice(0, 80)} : null;
        }""", timeout=30)
        if not sl:
            raise AssertionError("综述页切片列表未见 col--demo")
        page.click('.slice[data-slug="col--demo"]')
        page.wait_for_timeout(2500)
        if _js(page, "() => !!(document.querySelector('#s-outline') || {}).disabled"):
            page.wait_for_timeout(1200)
        # ① 生成大纲
        page.click("#s-outline")
        t0 = time.time()
        ready = _wait_js(page, """() => {
            const box = document.getElementById('s-outline-box');
            if (!box || box.hidden) return null;
            if (box.querySelector('.empty.is-error')) return {error: box.innerText.trim().slice(0, 200)};
            const go = document.getElementById('ob-go');
            if (go && !go.disabled && document.getElementById('ob-narr')) return {ok: true};
            return null;
        }""", timeout=timeout)
        if not isinstance(ready, dict) or not ready.get("ok"):
            raise AssertionError(f"生成大纲失败/超时：{_brief(ready)}")
        res["outline_ms"] = int((time.time() - t0) * 1000)
        # ② 编辑叙事并保存
        marker = "\n\n（全链路 UI 编辑标记：保存应持久化）"
        page.evaluate("""(marker) => {
            const el = document.getElementById('ob-narr');
            el.value = (el.value || '') + marker;
            el.dispatchEvent(new Event('input', {bubbles: true}));
        }""", marker)
        page.click("#ob-save")
        page.wait_for_timeout(2000)
        st, o, _ = _http(base, "/api/v1/survey/outline?slug=col--demo", timeout=30)
        saved = (o or {}).get("outline") or {} if isinstance(o, dict) else {}
        if marker.strip() not in str(saved.get("narrative") or ""):
            raise AssertionError(f"UI 保存编辑未落盘（source={(o or {}).get('source')}）")
        res["outline_saved"] = True
        # ③ 按此大纲成文
        page.click("#ob-go")
        t0 = time.time()
        v_after = _wait_js(page, """() => {
            const meta = (document.getElementById('s-meta')?.innerText || '');
            if (meta.includes('成文失败')) return {error: meta.slice(0, 260)};
            const body = document.getElementById('s-body');
            const txt = body ? body.innerText.trim() : '';
            const cur = (document.querySelector('#s-runs .vpick-cur')?.innerText || '');
            if (txt.length > 400 && /第\\s*\\d+\\s*版/.test(cur) && !document.querySelector('#s-meta .spinner')) {
                return {ok: true, cur: cur.trim(), chars: txt.length};
            }
            return null;
        }""", timeout=compile_timeout)
        if not isinstance(v_after, dict) or not v_after.get("ok"):
            _meta_now = _js(page, "() => document.getElementById('s-meta')?.innerText || ''")
            raise AssertionError(f"按大纲成文失败/超时：{_brief(v_after)} | meta={_brief(_meta_now)}")
        res["compile_ms"] = int((time.time() - t0) * 1000)
        res["version_label"] = v_after.get("cur")
        b.shot(str(shots / "survey-outline-version.png"))
        # ④ 候选
        page.click("#s-more")
        page.wait_for_timeout(400)
        page.click("#s-cand")
        t0 = time.time()
        cand = _wait_js(page, """() => {
            const picks = [...document.querySelectorAll('#s-diff [data-pick]')];
            return picks.length ? {n: picks.length} : null;
        }""", timeout=2 * compile_timeout, poll=1000)
        if not isinstance(cand, dict) or int(cand.get("n") or 0) < 1:
            _meta_now = _js(page, "() => document.getElementById('s-meta')?.innerText || ''")
            raise AssertionError(f"候选生成失败/超时：{_brief(cand)} meta={_brief(_meta_now)}")
        res["candidates"] = int(cand["n"])
        res["candidate_ms"] = int((time.time() - t0) * 1000)
        page.click("#s-diff [data-pick]")
        page.wait_for_timeout(3500)
        # ⑤ 版本列表 + 对比
        page.click("#s-runs")
        page.wait_for_timeout(800)
        vr = _js(page, """() => ({
            rows: [...document.querySelectorAll('#s-runs-menu .vpick-row')].length,
            cur: (document.querySelector('#s-runs .vpick-cur')?.innerText || '').trim(),
        })""")
        res["versions"] = int((vr or {}).get("rows") or 0) if isinstance(vr, dict) else 0
        if res["versions"] < 2:
            raise AssertionError(f"版本列表不足 2 版：{_brief(vr)}")
        page.click("#vp-compare")
        page.wait_for_timeout(2500)
        diff = _js(page, """() => {
            const d = document.getElementById('s-diff');
            return {hidden: d ? d.hidden : null, text: d ? d.innerText.trim().slice(0, 200) : '', len: d ? d.innerText.length : 0};
        }""")
        if not isinstance(diff, dict) or diff.get("hidden") or int(diff.get("len") or 0) < 10:
            raise AssertionError(f"版本对比未展示：{_brief(diff)}")
        res["diff_len"] = int(diff["len"])
        b.shot(str(shots / "survey-versions-diff.png"))
        console_errs = list(b.console_errors or [])
        if console_errs:
            raise AssertionError(f"浏览器控制台错误：{console_errs[:3]}")
        res["console_errors"] = 0
    return res


def _browser_survey_phase2(gate: Gate, port: int, base: str, helper: str,
                           out_dir: Path, timeout: float, compile_timeout: float,
                           runs_before: int) -> dict:
    """L4b 下半：增量提案 → 接受 → 应用（UI 点击）。"""
    mod, why = _load_browser_helper(helper)
    res: dict = {}
    if mod is None:
        raise _Skip(why)
    shots = out_dir / "screens"
    shots.mkdir(parents=True, exist_ok=True)
    with mod.Browser(port=port) as b:
        page = b.page
        b.goto("survey", wait_ms=3000)
        wr = b.wait_for_view("survey", timeout=30)
        if not wr.get("ok"):
            raise AssertionError(f"survey 视图未就绪：{wr.get('state')} {wr.get('reason')}")
        _wait_js(page, """() => !!document.querySelector('.slice[data-slug="col--demo"]')""", timeout=30)
        page.click('.slice[data-slug="col--demo"]')
        page.wait_for_timeout(2500)
        # 打开「更多」→ 增量提案
        page.click("#s-more")
        page.wait_for_timeout(400)
        page.click("#s-propose")
        t0 = time.time()
        pr = _wait_js(page, """() => {
            const props = [...document.querySelectorAll('#s-proposals .prop')];
            const err = document.querySelector('#s-proposals .empty.is-error');
            if (err) return {error: err.innerText.trim().slice(0, 200)};
            if (props.length) return {n: props.length};
            const toast = (document.getElementById('toast')?.innerText || '');
            if (/超时|失败|错误|不可用/.test(toast)) return {error: toast.trim().slice(0, 200)};
            return null;
        }""", timeout=timeout, poll=1000)
        if not isinstance(pr, dict) or int(pr.get("n") or 0) < 1:
            _toast_now = _js(page, "() => document.getElementById('toast')?.innerText || ''")
            raise AssertionError(f"增量提案未出现/超时：{_brief(pr)} toast={_brief(_toast_now)}")
        res["proposals"] = int(pr["n"])
        res["propose_ms"] = int((time.time() - t0) * 1000)
        # 接受所有 fresh 提案
        acc = _js(page, "() => document.querySelectorAll('#s-proposals [data-acc]').length") or 0
        for _ in range(int(acc)):
            btns = page.query_selector_all("#s-proposals [data-acc]")
            if not btns:
                break
            btns[0].click()
            page.wait_for_timeout(1200)
        # 应用
        enabled = _wait_js(page, "() => { const b = document.getElementById('s-apply'); return !!(b && !b.disabled); }", timeout=15)
        if not enabled:
            raise AssertionError("接受提案后「应用已接受的提案」按钮仍禁用")
        page.click("#s-apply")
        t0 = time.time()
        applied = None
        while time.time() - t0 < compile_timeout:
            st, d, _ = _http(base, "/api/v1/survey/runs?slug=col--demo", timeout=20)
            runs = (d or {}).get("runs") or [] if isinstance(d, dict) else []
            if len(runs) > runs_before:
                applied = runs
                break
            page.wait_for_timeout(1500)
        if not applied:
            raise AssertionError(f"应用提案未生成新版本（runs 仍 {runs_before}）")
        res["apply_ms"] = int((time.time() - t0) * 1000)
        res["runs_after"] = len(applied)
        page.wait_for_timeout(2500)
        b.shot(str(shots / "survey-proposals-applied.png"))
        errs = list(b.console_errors or [])
        if errs:
            raise AssertionError(f"浏览器控制台错误：{errs[:3]}")
    return res


# ---------------------------------------------------------------------------
# L2 有 Key：配置 / 任务 LLM / 综述全链路（API + L4 UI 分工）
# ---------------------------------------------------------------------------

class _FaultProvider:
    """进程内 OpenAI 兼容假来源：探活请求永远 OK；业务请求按 mode 注入故障。"""

    def __init__(self) -> None:
        self.mode = "ok"
        self.delay = 0.0
        self.calls = 0
        self.lock = threading.Lock()
        self.server: ThreadingHTTPServer | None = None
        self.thread: threading.Thread | None = None
        self.port = 0

    def start(self) -> "FaultProvider":
        outer = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):                          # noqa: D401
                pass

            def _send(self, code: int, obj: dict) -> None:
                b = json.dumps(obj, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)

            def do_GET(self):                                   # noqa: N802
                if self.path.rstrip("/").endswith("/models"):
                    self._send(200, {"data": [{"id": "fake-model"}]})
                else:
                    self._send(404, {"error": {"message": "not found"}})

            def do_POST(self):                                  # noqa: N802
                ln = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(ln) if ln else b"{}"
                try:
                    req = json.loads(raw.decode("utf-8", "replace"))
                except Exception:                               # noqa: BLE001
                    req = {}
                prompt = ""
                for m in (req.get("messages") or []):
                    c = m.get("content")
                    prompt += str(c if isinstance(c, str) else json.dumps(c, ensure_ascii=False))
                is_probe = "仅做连通性检查" in prompt
                with outer.lock:
                    outer.calls += 1
                    mode = outer.mode
                    delay = outer.delay
                if mode == "badkey":
                    self._send(401, {"error": {"message": "invalid api key (injected 401)",
                                               "type": "authentication_error"}})
                    return
                if is_probe:
                    self._send(200, {
                        "id": "fake-probe", "model": "fake-model",
                        "choices": [{"index": 0, "message": {"role": "assistant", "content": "OK"},
                                     "finish_reason": "stop"}],
                        "usage": {"prompt_tokens": 8, "completion_tokens": 1, "total_tokens": 9}})
                    return
                if mode == "empty":
                    self._send(200, {
                        "id": "fake-empty", "model": "fake-model",
                        "choices": [{"index": 0, "message": {"role": "assistant", "content": ""},
                                     "finish_reason": "length"}],
                        "usage": {"prompt_tokens": 20, "completion_tokens": 0, "total_tokens": 20}})
                    return
                if mode == "500":
                    self._send(500, {"error": {"message": "injected upstream 500",
                                               "type": "server_error"}})
                    return
                if mode == "drop":
                    try:
                        self.connection.close()
                    except Exception:                           # noqa: BLE001
                        pass
                    return
                # mode == "ok"
                if delay > 0:
                    time.sleep(delay)
                content = "OK"
                if "大纲" in prompt or "groups" in prompt or "JSON" in prompt:
                    content = json.dumps({"narrative": "fake narrative", "groups": []}, ensure_ascii=False)
                self._send(200, {
                    "id": "fake-ok", "model": "fake-model",
                    "choices": [{"index": 0, "message": {"role": "assistant", "content": content},
                                 "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 20, "completion_tokens": 5, "total_tokens": 25}})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = int(self.server.server_address[1])
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        return self

    def stop(self) -> None:
        if self.server is not None:
            try:
                self.server.shutdown()
                self.server.server_close()
            except Exception:                                  # noqa: BLE001
                pass
            self.server = None


def _write_llm_config(lib: Path, *, profile: str, model: str, base_url: str, key: str,
                      thinking: str = "off") -> dict:
    """在临时库写生成配置：保留 demo 种子，追加 provider + 全任务路由 + secrets.json。"""
    cfg_p = lib / "zjnote.json"
    try:
        cfg = json.loads(cfg_p.read_text(encoding="utf-8"))
    except Exception:                                          # noqa: BLE001
        cfg = {"version": 1, "demo": True}
    cfg.setdefault("providers", {})[profile] = {
        "label": "南湖 MaaS" if profile == "nanhuinfer" else "全链路门禁来源",
        "base_url": base_url,
        "models": [model],
        "enabled": True,
    }
    base = {"profile": profile, "model": model}
    cfg["routes"] = {
        "translate": {**base, "thinking": thinking, "max_tokens": 20000, "temperature": 0.2},
        "figure_ocr": {**base, "thinking": thinking, "max_tokens": 10000, "vision": True},
        "ask": {**base, "thinking": "low" if thinking != "high" else "high", "max_tokens": 8000},
        "query_rewrite": {**base, "thinking": thinking, "max_tokens": 1024},
        "rerank": {**base, "thinking": thinking, "max_tokens": 1600},
        "verify_claim": {**base, "thinking": thinking, "max_tokens": 1600},
        "survey_compile": {**base, "thinking": thinking, "max_tokens": 16000},
        "notes_gen": {**base, "thinking": thinking, "max_tokens": 6000},
        "tldr": {**base, "thinking": thinking, "max_tokens": 1200},
        "recommend": {**base, "thinking": thinking, "max_tokens": 4000},
        "qa_judge": {**base, "thinking": thinking, "max_tokens": 3000, "temperature": 0.0,
                     "json": True},
    }
    cfg_p.write_text(json.dumps(cfg, ensure_ascii=False, indent=1), encoding="utf-8")
    (lib / "secrets.json").write_text(json.dumps({profile: key}, ensure_ascii=False),
                                      encoding="utf-8")
    return cfg


def _resolve_llm(args, root: Path) -> dict:
    """解析 L2 的 Key/配置来源；返回 {ok, key, config, secrets, profile, model, base_url, why}。"""
    out = {"ok": False, "key": "", "config": "", "secrets": "", "profile": args.llm_profile,
           "model": args.llm_model, "base_url": args.llm_base_url, "why": ""}
    if args.real_config:
        cfg = Path(args.config) if args.config else Path("<repo>/zjnote.json")
        sec = Path(args.key_file) if args.key_file else Path("<repo>/secrets.json")
        if not cfg.is_file() or not sec.is_file():
            out["why"] = f"--real-config 缺文件：{cfg} / {sec}"
            return out
        out.update(ok=True, key="(from real config)", config=str(cfg), secrets=str(sec))
        return out
    key = args.key or os.environ.get("ZJNOTE_LLM_KEY") or ""
    sec_path = args.key_file or os.environ.get("ZJNOTE_SECRETS") or ""
    if not key and sec_path and Path(sec_path).is_file():
        try:
            sec = json.loads(Path(sec_path).read_text(encoding="utf-8"))
            key = str(sec.get(args.llm_profile) or sec.get("nanhuinfer") or "")
        except Exception as e:                                 # noqa: BLE001
            out["why"] = f"读 {sec_path} 失败：{e}"
            return out
    if not key:
        pkg_sec = root / "library" / "secrets.json"
        if pkg_sec.is_file():
            try:
                sec = json.loads(pkg_sec.read_text(encoding="utf-8"))
                key = str(sec.get(args.llm_profile) or sec.get("nanhuinfer") or "")
                if key:
                    out["secrets"] = str(pkg_sec)
            except Exception:                                  # noqa: BLE001
                pass
    if args.config and Path(args.config).is_file():
        out["config"] = str(args.config)
        if not key and args.key_file and Path(args.key_file).is_file():
            try:
                sec = json.loads(Path(args.key_file).read_text(encoding="utf-8"))
                key = str(sec.get(args.llm_profile) or "")
            except Exception:                                  # noqa: BLE001
                pass
    if not key:
        out["why"] = ("未配置 LLM Key（--key / --key-file / --real-config / ZJNOTE_LLM_KEY / "
                      "包内 library/secrets.json 均不可用）")
        return out
    out.update(ok=True, key=key)
    return out


def run_l2(gate: Gate, root: Path, lib_src: Path, work: Path, args, out_dir: Path) -> dict:
    """L2 有 Key：translate / figure-ocr / ask / notes + 综述全链路（API + UI）。"""
    res: dict = {}
    if not args.with_llm:
        for iid in ("L2.config", "L2.translate", "L2.figure-ocr", "L2.ask", "L2.notes",
                    "L2.survey-outline-save", "L2.survey-compile-version",
                    "L2.survey-candidate-diff", "L2.survey-propose-apply",
                    "L2.survey-rollback-delete"):
            gate.add(iid, "L2", FAIL if args.strict else SKIP,
                     "未加 --with-llm：LLM 段未执行（发布门必须跑 --with-llm）")
        return res

    resolved = _resolve_llm(args, root)
    if not resolved["ok"]:
        for iid in ("L2.config", "L2.translate", "L2.figure-ocr", "L2.ask", "L2.notes",
                    "L2.survey-outline-save", "L2.survey-compile-version",
                    "L2.survey-candidate-diff", "L2.survey-propose-apply",
                    "L2.survey-rollback-delete"):
            gate.add(iid, "L2", FAIL, f"LLM Key 未配置（不得 SKIP 冒充通过）：{resolved['why']}")
        return res

    lib = work / "library-l2"
    if lib.exists():
        shutil.rmtree(lib)
    shutil.copytree(lib_src, lib)
    for stale in ("secrets.json", ".env"):
        (lib / stale).unlink(missing_ok=True)
    demo_seed = Path(__file__).resolve().parent.parent / "opensource" / "offline" / "demo" / "seed-collections.json"
    if not (lib / "seed-collections.json").is_file() and demo_seed.is_file():
        shutil.copy2(demo_seed, lib / "seed-collections.json")
    profile, model = args.llm_profile, args.llm_model
    base_url = args.llm_base_url
    if resolved["config"]:
        # 真机/指定配置：拷入临时库（保留其 providers/routes/secrets）
        shutil.copy2(resolved["config"], lib / "zjnote.json")
        sec_p = resolved["secrets"] or (args.key_file or "")
        if sec_p and Path(sec_p).is_file():
            shutil.copy2(sec_p, lib / "secrets.json")
        elif resolved["key"] and resolved["key"] != "(from real config)":
            (lib / "secrets.json").write_text(json.dumps({profile: resolved["key"]}),
                                              encoding="utf-8")
        try:
            cfg_real = json.loads((lib / "zjnote.json").read_text(encoding="utf-8"))
            rt = (cfg_real.get("routes") or {}).get("survey_compile") or {}
            profile = str(rt.get("profile") or profile)
            model = str(rt.get("model") or model)
        except Exception:                                      # noqa: BLE001
            pass
    else:
        _write_llm_config(lib, profile=profile, model=model, base_url=base_url,
                          key=resolved["key"], thinking=args.thinking)

    # 建索引（ask 需要 FTS / 版面；~11 s）
    idx_ok, idx_msg = _index_build(root, lib, args.python, timeout=300)
    res["index_build"] = {"ok": idx_ok, "msg": idx_msg}

    # 为真实 LLM 调用清掉 1 页译文 + 1 页图内文字 sidecar（否则命中缓存不算真调用）
    tr_doc, tr_page = "ml.attention/1706.03762", 2
    (lib / "data" / "translations" / tr_doc.replace("/", "__") / f"p{tr_page}.json").unlink(missing_ok=True)
    fig_doc, fig_page = "ml.attention/1706.03762", 3
    # 图内文字走直接 vision OCR（不删侧车；避免服务端启动期"侧车丢失自动修复"额外跑整页翻译）

    port = free_port()
    srv = Server(root, lib, port, work / "logs" / "l2-server.log", python=args.python)
    res["server"] = srv
    res["base"] = srv.base
    res["port"] = port
    res["lib"] = lib
    res["profile"], res["model"] = profile, model
    res["doc_ids"] = [{"doc_id": d, "pages": n} for d, n, _ in DEFAULT_DEMO_DOCS]
    try:
        health = srv.start(timeout=120)
        base = srv.base

        def _config():
            lk = health.get("llm_key") or {}
            if not lk.get("has_key") and not lk.get("tail4"):
                raise AssertionError(f"health.llm_key 未解析到 Key：{lk}")
            st, s, _ = _http(base, "/api/v1/settings", timeout=30)
            routes = (s or {}).get("routes") or {} if isinstance(s, dict) else {}
            sc = routes.get("survey_compile") or {}
            if str(sc.get("profile")) != profile or str(sc.get("model")) != model:
                # real-config 时按实际配置记录，不硬判失败（除非 profile/model 明确不一致）
                if not args.real_config:
                    raise AssertionError(f"survey_compile 路由={sc.get('profile')}/{sc.get('model')}，期望 {profile}/{model}")
            return PASS, (f"Key 已解析（{lk.get('profile')} …{lk.get('tail4')}，source={lk.get('source')}）；"
                          f"survey_compile={sc.get('profile')}/{sc.get('model')}（thinking={sc.get('thinking')}）")
        gate.check("L2.config", "L2", _config)

        def _translate():
            r, err = _run_worker(root, lib, "translate-one", {"doc_id": tr_doc, "page": tr_page},
                                 timeout=args.timeout)
            if r.get("_error") or int(r.get("done") or 0) < 1:
                raise AssertionError(f"翻译失败：{_brief(r)} {_tail(err, 200)}")
            res["translate"] = r
            _sc = "侧车已落盘" if r.get("sidecar_ok") else "（translate_page 只返回块；侧车落盘走 /doc/translate/导入）"
            if r.get("sidecar_exists") and not r.get("sidecar_ok"):
                _sc = "侧车存在但 complete!=true"
            return PASS, (f"translate {tr_doc} p{tr_page}: {r.get('done')}/{r.get('blocks')} 块有译文"
                          f"（{r.get('ms')} ms，样例：{r.get('sample')}）；{_sc}")
        gate.check("L2.translate", "L2", _translate)

        def _figure():
            r, err = _run_worker(root, lib, "figure-ocr-one",
                                 {"doc_id": fig_doc, "page": fig_page}, timeout=args.timeout)
            if r.get("_error") or int(r.get("texts") or 0) < 1:
                raise AssertionError(f"图内文字失败：{_brief(r)} {_tail(err, 200)}")
            res["figure"] = r
            return PASS, (f"figure OCR {fig_doc} p{fig_page}: 产品同一 vision 路由/提示词（figure_ocr）"
                          f"识别 {r.get('texts')} 条图内文字（{r.get('ms')} ms，tokens_in={r.get('tokens_in')}，"
                          f"样例：{r.get('sample')}）；整页侧车/热区由 L1/L4 验证")
        gate.check("L2.figure-ocr", "L2", _figure)

        def _ask():
            r, err = _run_worker(root, lib, "ask-one",
                                 {"question": "Attention Is All You Need 的核心贡献是什么？"},
                                 timeout=args.timeout)
            if r.get("_error") or int(r.get("chars") or 0) < 20 or r.get("refused"):
                raise AssertionError(f"ask 失败：{_brief(r)} {_tail(err, 200)}")
            res["ask"] = r
            return PASS, f"ask：{r.get('chars')} 字，证据 {r.get('evidence')} 条（{r.get('ms')} ms，样例：{r.get('sample')}）"
        gate.check("L2.ask", "L2", _ask)

        def _notes():
            r, err = _run_worker(root, lib, "notes-one", {"doc_id": "ml.attention/1706.03762"},
                                 timeout=args.timeout)
            if r.get("_error") or str(r.get("status")) != "written":
                raise AssertionError(f"notes 失败：{_brief(r)} {_tail(err, 200)}")
            res["notes"] = r
            return PASS, f"notes：status=written，{r.get('chars')} 字 → {r.get('path')}（{r.get('ms')} ms）"
        gate.check("L2.notes", "L2", _notes)

        # ---- 浏览器 UI 第一阶段：生成大纲 → 编辑保存 → 成文 → 候选 → 版本/对比 ----
        browser_ok = True
        try:
            ui1 = _browser_survey_phase1(gate, port, base, args.browser_helper, out_dir,
                                         args.timeout, args.compile_timeout)
            res["ui1"] = ui1
        except _Skip as e:
            gate.add("L4.browser-survey-ui", "L4", SKIP, str(e)[:300])
            browser_ok = False
        except Exception as e:                                 # noqa: BLE001
            gate.add("L4.browser-survey-ui", "L4", FAIL, f"{type(e).__name__}: {str(e)[:600]}")
            browser_ok = False

        # ---- API 校验大纲保存/编辑 + 版本/对比（UI 生成或 API 兜底）----
        def _outline_save():
            nonlocal browser_ok
            st, o, err = _http(base, "/api/v1/survey/outline?slug=col--demo", timeout=30)
            o = o if isinstance(o, dict) else {}
            outl = o.get("outline")
            if st != 200 or not outl:
                if not browser_ok:
                    # 浏览器未跑通：API 兜底生成大纲（确保后续链路仍被验证）
                    _outline_via_api(base, args)
                    st, o, err = _http(base, "/api/v1/survey/outline?slug=col--demo", timeout=30)
                    o = o if isinstance(o, dict) else {}
                    outl = o.get("outline")
                if st != 200 or not outl:
                    raise AssertionError(f"GET outline 无已存大纲（HTTP {st}）：{err or _brief(o)}")
            if not o.get("valid"):
                raise AssertionError(f"大纲未通过校验：{o.get('problems')}")
            if str(outl.get("source") or o.get("source") or "") not in ("llm", "user"):
                # build_outline 把 source 放在 outline 内；outline_store 顶层 source 也是 llm
                pass
            res["outline"] = {"valid": o.get("valid"), "source": o.get("source"),
                              "groups": len(outl.get("groups") or []),
                              "papers": outl.get("papers")}
            # 第二次编辑：PUT 修改叙事（验证 API 保存/编辑幂等且落盘）
            edited = json.loads(json.dumps(outl))
            marker = "（API 二次编辑标记：保存应持久化）"
            edited["narrative"] = (str(edited.get("narrative") or "") + "\n\n" + marker).strip()
            st2, r2, err2 = _http(base, "/api/v1/survey/outline",
                                  {"slug": "col--demo", "outline": edited}, method="PUT", timeout=60)
            if st2 != 200 or not isinstance(r2, dict) or not r2.get("valid"):
                raise AssertionError(f"PUT outline 失败 HTTP {st2}：{err2 or _brief(r2)}")
            st3, o3, _ = _http(base, "/api/v1/survey/outline?slug=col--demo", timeout=30)
            if marker not in str(((o3 or {}).get("outline") or {}).get("narrative") or ""):
                raise AssertionError("PUT 编辑未落盘")
            if str((o3 or {}).get("source") or "") != "user":
                raise AssertionError(f"PUT 后 source 应为 user，实际 {(o3 or {}).get('source')!r}")
            # 若浏览器未跑通，用 API 成文兜底；两者都失败则本项 FAIL
            if not browser_ok:
                _compile_via_api(base, args)
            return PASS, (f"大纲已落盘（valid=True，{res['outline']['groups']} 个子主题，{res['outline']['papers']} 篇）；"
                          f"PUT 二次编辑落盘且 source=user；成文来源={'UI' if browser_ok else 'API 兜底'}")
        gate.check("L2.survey-outline-save", "L2", _outline_save)

        def _compile_version():
            st, d, err = _http(base, "/api/v1/survey/runs?slug=col--demo", timeout=30)
            runs = (d or {}).get("runs") or [] if isinstance(d, dict) else []
            if len(runs) < 1:
                raise AssertionError(f"无版本：{err or _brief(d)}")
            cur = _current_run(base)
            st2, sv, err2 = _http(base, "/api/v1/survey?slug=col--demo", timeout=30)
            md = str((sv or {}).get("markdown") or "") if isinstance(sv, dict) else ""
            if st2 != 200 or len(md) < 300:
                raise AssertionError(f"综述正文过短/取不到（HTTP {st2}，{len(md)} 字）：{err2 or _brief(sv)}")
            m = (cur or {}).get("metrics") or {}
            if int(m.get("out_of_whitelist") or 0) != 0:
                raise AssertionError(f"成文引用越界 {m.get('out_of_whitelist')} 处：{m.get('out_of_whitelist_keys')}")
            res["runs_count"] = len(runs)
            res["current_run"] = (cur or {}).get("run_id")
            res["version_md_chars"] = len(md)
            res["metrics"] = {k: m.get(k) for k in ("chars", "citations", "unique_citations",
                                                    "out_of_whitelist", "score", "hard_failures")}
            return PASS, (f"成文落版本 {res['current_run']}（{len(md)} 字；引用 {m.get('citations')}，"
                          f"越界 {m.get('out_of_whitelist')}，score={m.get('score')}；共 {len(runs)} 版）")
        gate.check("L2.survey-compile-version", "L2", _compile_version)

        def _candidate_diff():
            runs = ((_http(base, "/api/v1/survey/runs?slug=col--demo", timeout=30)[1] or {}).get("runs") or [])
            # 若浏览器候选未跑通，用 API 生成候选兜底（并选用第一个候选当当前版）
            if len(runs) < 2:
                rr = _candidates_via_api(base, args)
                cands = rr.get("candidates") or []
                if cands:
                    _http(base, "/api/v1/survey/choose",
                          {"run_id": cands[0].get("run_id")}, timeout=30)
                runs = ((_http(base, "/api/v1/survey/runs?slug=col--demo", timeout=30)[1] or {}).get("runs") or [])
            if len(runs) < 2:
                raise AssertionError(f"候选后版本仍 {len(runs)} 个（期望 ≥2）")
            cur = _current_run(base) or {}
            v1 = sorted(runs, key=lambda r: int(r.get("seq") or 0))[0].get("run_id")
            cur_id = str(cur.get("run_id") or "")
            res["rollback_target"] = cur_id
            if not cur_id:
                raise AssertionError("当前版本缺失")
            st, d, err = _http(base, f"/api/v1/survey/diff?run_a={urllib.parse.quote(str(v1))}&run_b={urllib.parse.quote(cur_id)}", timeout=60)
            if st != 200 or not isinstance(d, dict) or "diff" not in d or "metrics_a" not in d:
                raise AssertionError(f"diff 失败 HTTP {st}：{err or _brief(d)}")
            res["diff"] = {"a": v1, "b": cur_id,
                           "keys": list(d.keys()),
                           "diff_len": len(str(d.get("diff") or ""))}
            res["candidate_versions"] = [(r.get("run_id"), r.get("mode")) for r in runs]
            modes = {str(r.get("mode")) for r in runs}
            if "candidate" not in modes and not args.real_config:
                raise AssertionError(f"版本列表未见候选版本（modes={modes}）")
            return PASS, (f"候选/多版本：{len(runs)} 版（{res['candidate_versions']}）；diff {v1}→{cur_id} "
                          f"OK（diff 文本 {res['diff']['diff_len']} 字符）")
        gate.check("L2.survey-candidate-diff", "L2", _candidate_diff)

        # ---- 增量：导入第 4 篇 → 加入 col--demo → 浏览器 UI 提案/接受/应用 ----
        inc: dict = {}

        def _add_incremental():
            doc_before = _paper_ids(base)
            r = _import_pdf_via_api(base, "incremental-paper.pdf", incremental_pdf(), timeout=180)
            if not r.get("ok"):
                raise AssertionError(f"第 4 篇导入失败：status={r.get('status')} err={r.get('error')}")
            items = r.get("items") or []
            did = str((items[0] if items else {}).get("doc_id") or "")
            if not did:
                raise AssertionError(f"导入未产出 doc_id：{_brief(items)}")
            inc["doc_id"] = did
            inc["title"] = str(items[0].get("title") or "")
            inc["doc_before"] = sorted(doc_before)
            st, d, err = _http(base, "/api/v1/collections/demo/docs",
                               {"doc_ids": [did], "action": "add"}, timeout=120)
            if st != 200 or not isinstance(d, dict) or not d.get("ok"):
                raise AssertionError(f"加入分类失败 HTTP {st}：{err or _brief(d)}")
            # 等切片篇数刷新到 4（_refresh_slices 可能后台）
            t0 = time.time()
            cnt = 0
            while time.time() - t0 < 90:
                st2, sv, _ = _http(base, "/api/v1/surveys", timeout=20)
                hit = next((x for x in ((sv or {}).get("slices") or []) if x.get("slug") == "col--demo"), {})
                cnt = int(hit.get("papers_cnt") or 0)
                if cnt == 4:
                    break
                time.sleep(1.5)
            inc["slice_papers"] = cnt
            if cnt != 4:
                raise AssertionError(f"col--demo 篇数刷新失败：{cnt}（期望 4）")
            return PASS, f"导入第 4 篇 {did[:52]}… → 加入 col--demo → 切片 4 篇（增量提案输入就绪）"
        gate.check("L2.survey-incremental-input", "L2", _add_incremental)

        # 浏览器 UI 第二阶段：增量提案 → 接受 → 应用
        ui2: dict = {}
        try:
            runs_before = len(((_http(base, "/api/v1/survey/runs?slug=col--demo", timeout=30)[1] or {}).get("runs") or []))
            ui2 = _browser_survey_phase2(gate, port, base, args.browser_helper, out_dir,
                                         args.timeout, args.compile_timeout, runs_before)
            res["ui2"] = ui2
            res["runs_before_propose"] = runs_before
        except _Skip as e:
            gate.add("L4.browser-survey-propose", "L4", SKIP, str(e)[:300])
        except Exception as e:                                 # noqa: BLE001
            gate.add("L4.browser-survey-propose", "L4", FAIL, f"{type(e).__name__}: {str(e)[:600]}")

        def _propose_apply():
            st, d, err = _http(base, "/api/v1/survey/runs?slug=col--demo", timeout=30)
            runs = (d or {}).get("runs") or [] if isinstance(d, dict) else []
            # v1.53.10：Windows/--no-browser 时浏览器提案段没跑 → `runs_before_propose` 为空，
            # 旧实现退回更早的 `runs_count`（候选之前），会把候选稿误当「应用后的新版本」并
            # 报「应用后当前版本=v002，期望 v003」。无浏览器时以**当前版本数**为基线走 API 兜底。
            _before_raw = res.get("runs_before_propose")
            before = int(_before_raw) if _before_raw else len(runs)
            applied = None
            if _before_raw and len(runs) > before:
                applied = sorted(runs, key=lambda r: int(r.get("seq") or 0))[-1]
            if applied is None:
                # 浏览器提案未跑通 → API 兜底：propose + accept + apply
                st2, r2, err2 = _http(base, "/api/v1/survey/propose", {"slug": "col--demo"}, timeout=30)
                if st2 != 200 or not isinstance(r2, dict) or not r2.get("job_id"):
                    raise AssertionError(f"propose 提交失败 HTTP {st2}：{err2 or _brief(r2)}")
                j, _dt = _wait_job(base, str(r2["job_id"]), args.timeout)
                if j.get("status") != "done":
                    raise AssertionError(f"propose 任务失败：{_job_error(j)}")
                st3, pr, _ = _http(base, "/api/v1/survey/proposals?slug=col--demo", timeout=30)
                props = (pr or {}).get("proposals") or [] if isinstance(pr, dict) else []
                pending = [p for p in props if p.get("decision") == "pending" and not p.get("stale")]
                if not pending:
                    raise AssertionError(f"无待裁决增量提案：{_brief(pr)}")
                for p in pending:
                    st4, dd, err4 = _http(base, "/api/v1/survey/decide",
                                          {"entry_id": p["entry_id"], "decision": "accepted"}, timeout=30)
                    if st4 != 200:
                        raise AssertionError(f"decide 失败 HTTP {st4}：{err4 or _brief(dd)}")
                st5, ap, err5 = _http(base, "/api/v1/survey/apply", {"slug": "col--demo"}, timeout=30)
                if st5 != 200 or not isinstance(ap, dict) or not ap.get("job_id"):
                    raise AssertionError(f"apply 提交失败 HTTP {st5}：{err5 or _brief(ap)}")
                j2, _dt2 = _wait_job(base, str(ap["job_id"]), args.compile_timeout)
                if j2.get("status") != "done":
                    raise AssertionError(f"apply 任务失败：{_job_error(j2)}")
                runs = ((_http(base, "/api/v1/survey/runs?slug=col--demo", timeout=30)[1] or {}).get("runs") or [])
                if len(runs) <= before:
                    raise AssertionError(f"apply 后版本数未增：{len(runs)} <= {before}")
                applied = sorted(runs, key=lambda r: int(r.get("seq") or 0))[-1]
            res["applied_run"] = str(applied.get("run_id") or "")
            res["applied_mode"] = str(applied.get("mode") or "")
            res["runs_after_apply"] = len(runs)
            if not res["applied_run"]:
                raise AssertionError("应用后新版本缺 run_id")
            cur = _current_run(base) or {}
            if str(cur.get("run_id") or "") != res["applied_run"]:
                raise AssertionError(f"应用后当前版本={cur.get('run_id')}，期望 {res['applied_run']}")
            st6, sv, err6 = _http(base, "/api/v1/survey?slug=col--demo", timeout=30)
            md = str((sv or {}).get("markdown") or "") if isinstance(sv, dict) else ""
            if st6 != 200 or len(md) < 300:
                raise AssertionError(f"应用后正文取不到/过短：HTTP {st6} {len(md)} 字 {err6}")
            return PASS, (f"提案/应用全链路 OK：{res['applied_run']}（mode={res['applied_mode']}，"
                          f"共 {len(runs)} 版；当前版本已切到新版本，正文 {len(md)} 字）")
        gate.check("L2.survey-propose-apply", "L2", _propose_apply)

        def _rollback_delete():
            old = str(res.get("rollback_target") or res.get("current_run") or "")
            applied = str(res.get("applied_run") or "")
            runs = ((_http(base, "/api/v1/survey/runs?slug=col--demo", timeout=30)[1] or {}).get("runs") or [])
            if not old or not applied or old == applied:
                raise AssertionError(f"缺回滚目标：old={old} applied={applied}")
            # 回滚：把旧版本重新设为当前
            st, d, err = _http(base, "/api/v1/survey/choose", {"run_id": old}, timeout=30)
            if st != 200 or not isinstance(d, dict) or not d.get("chosen"):
                raise AssertionError(f"回滚 choose 失败 HTTP {st}：{err or _brief(d)}")
            cur = _current_run(base) or {}
            if str(cur.get("run_id") or "") != old:
                raise AssertionError(f"回滚后当前版本={cur.get('run_id')}，期望 {old}")
            # 删除：删掉刚回滚掉的合并版本
            st2, dd, err2 = _http(base, f"/api/v1/survey/runs/{urllib.parse.quote(applied)}",
                                  method="DELETE", timeout=60)
            if st2 != 200 or not isinstance(dd, dict) or dd.get("error"):
                raise AssertionError(f"删除版本失败 HTTP {st2}：{err2 or _brief(dd)}")
            runs2 = ((_http(base, "/api/v1/survey/runs?slug=col--demo", timeout=30)[1] or {}).get("runs") or [])
            ids = {str(r.get("run_id")) for r in runs2}
            if applied in ids:
                raise AssertionError(f"删除后版本仍在：{applied}")
            if old not in ids:
                raise AssertionError(f"删除误伤回滚目标版本：{old}")
            st3, sv, _ = _http(base, "/api/v1/survey?slug=col--demo", timeout=30)
            md = str((sv or {}).get("markdown") or "") if isinstance(sv, dict) else ""
            if st3 != 200 or len(md) < 300:
                raise AssertionError(f"回滚后当前版本正文不可读：HTTP {st3} {len(md)} 字")
            res["rollback_ok"] = True
            res["delete_ok"] = True
            return PASS, (f"回滚 choose→{old} 成功（当前版本已切回）；删除 {applied} 成功（剩余 {len(runs2)} 版）；"
                          f"回滚后正文 {len(md)} 字可读")
        gate.check("L2.survey-rollback-delete", "L2", _rollback_delete)

        if browser_ok:
            gate.add("L4.browser-survey-ui", "L4", PASS,
                     f"综述 UI：生成大纲({res.get('ui1', {}).get('outline_ms')} ms)→编辑保存→成文"
                     f"({res.get('ui1', {}).get('compile_ms')} ms)→候选 {res.get('ui1', {}).get('candidates')} 个"
                     f"→版本 {res.get('ui1', {}).get('versions')} 版→对比(diff {res.get('ui1', {}).get('diff_len')} 字符)")
        if ui2:
            gate.add("L4.browser-survey-propose", "L4", PASS,
                     f"综述 UI：增量提案 {ui2.get('proposals')} 条（{ui2.get('propose_ms')} ms）→接受→应用"
                     f"（{ui2.get('apply_ms')} ms，版本数 {ui2.get('runs_after')}）")
    except Exception as e:                                     # noqa: BLE001
        gate.add("L2.stage", "L2", FAIL, f"L2 阶段异常：{type(e).__name__}: {e}")
    return res


def _paper_ids(base: str) -> set[str]:
    st, d, _ = _http(base, "/api/v1/papers?per=200", timeout=30)
    return {str(x.get("doc_id")) for x in ((d or {}).get("items") or [])} if isinstance(d, dict) else set()


def _current_run(base: str) -> dict:
    st, d, _ = _http(base, "/api/v1/survey?slug=col--demo", timeout=30)
    return (d or {}).get("run") or {} if isinstance(d, dict) else {}


def _outline_via_api(base: str, args) -> dict:
    st, d, err = _http(base, "/api/v1/survey/outline", {"slug": "col--demo", "use_llm": True},
                       timeout=90)
    if st != 200 or not isinstance(d, dict) or not d.get("job_id"):
        raise AssertionError(f"API outline 提交失败 HTTP {st}：{err or _brief(d)}")
    j, _dt = _wait_job(base, str(d["job_id"]), args.timeout)
    if j.get("status") != "done":
        raise AssertionError(f"API outline 任务失败：{_job_error(j)}")
    res = j.get("result") or {}
    if res.get("error"):
        raise AssertionError(f"API outline 返回错误：{res.get('error')}")
    return res.get("outline") or {}


def _compile_via_api(base: str, args) -> dict:
    st, o, _ = _http(base, "/api/v1/survey/outline?slug=col--demo", timeout=30)
    outline = (o or {}).get("outline") if isinstance(o, dict) else None
    payload = {"slug": "col--demo", "mode": "full", "use_llm": True}
    if outline:
        payload["outline"] = outline
    st, d, err = _http(base, "/api/v1/survey/compile", payload, timeout=60)
    if st != 200 or not isinstance(d, dict) or not d.get("job_id"):
        raise AssertionError(f"API compile 提交失败 HTTP {st}：{err or _brief(d)}")
    j, _dt = _wait_job(base, str(d["job_id"]), args.compile_timeout)
    if j.get("status") != "done":
        raise AssertionError(f"API compile 任务失败：{_job_error(j)}")
    return j.get("result") or {}


def _candidates_via_api(base: str, args) -> dict:
    st, d, err = _http(base, "/api/v1/survey/compile",
                       {"slug": "col--demo", "mode": "candidate", "candidates": 2,
                        "use_llm": True}, timeout=60)
    if st != 200 or not isinstance(d, dict) or not d.get("job_id"):
        raise AssertionError(f"API candidate 提交失败 HTTP {st}：{err or _brief(d)}")
    j, _dt = _wait_job(base, str(d["job_id"]), 2 * args.compile_timeout)
    if j.get("status") != "done":
        raise AssertionError(f"API candidate 任务失败：{_job_error(j)}")
    return j.get("result") or {}


# ---------------------------------------------------------------------------
# L3 故障注入
# ---------------------------------------------------------------------------

def run_l3(gate: Gate, root: Path, lib_src: Path, work: Path, args, out_dir: Path) -> dict:
    """L3：坏 Key / 空正文 / 上游 500（含熔断）/ 连接中断 → 不落假版本、错误可读、可恢复。"""
    res: dict = {}
    if not args.with_llm:
        for iid in ("L3.bad-key", "L3.empty-body", "L3.upstream-500", "L3.conn-drop",
                    "L3.recovery"):
            gate.add(iid, "L3", FAIL if args.strict else SKIP,
                     "未加 --with-llm：故障注入未执行（发布门必须跑）")
        return res
    resolved = _resolve_llm(args, root)
    if not resolved["ok"]:
        for iid in ("L3.bad-key", "L3.empty-body", "L3.upstream-500", "L3.conn-drop",
                    "L3.recovery"):
            gate.add(iid, "L3", FAIL, f"LLM Key 未配置（故障注入的恢复段需要真 Key）：{resolved['why']}")
        return res

    lib = work / "library-l3"
    if lib.exists():
        shutil.rmtree(lib)
    shutil.copytree(lib_src, lib)
    for stale in ("secrets.json", ".env"):
        (lib / stale).unlink(missing_ok=True)
    demo_seed = Path(__file__).resolve().parent.parent / "opensource" / "offline" / "demo" / "seed-collections.json"
    if not (lib / "seed-collections.json").is_file() and demo_seed.is_file():
        shutil.copy2(demo_seed, lib / "seed-collections.json")

    fake = _FaultProvider().start()
    res["fault_port"] = fake.port
    try:
        # 故障库配置：fake 来源 + 短 timeout_s（探活/短任务可用；survey 编译硬超时 180s 不等待）
        _write_llm_config(lib, profile="fault", model="fake-model",
                          base_url=f"http://127.0.0.1:{fake.port}/v1",
                          key="fake-key-fault-injection", thinking="off")
        # 补：让探活/短任务快速失败（survey 编译内部硬编码 180s，故用断连而非等待超时）
        cfg = json.loads((lib / "zjnote.json").read_text(encoding="utf-8"))
        for r in cfg.get("routes", {}).values():
            r["timeout_s"] = 6
        (lib / "zjnote.json").write_text(json.dumps(cfg, ensure_ascii=False, indent=1),
                                         encoding="utf-8")

        port = free_port()
        srv = Server(root, lib, port, work / "logs" / "l3-server.log", python=args.python)
        res["server"] = srv
        try:
            srv.start(timeout=120)
            base = srv.base

            def _runs() -> list[dict]:
                st, d, _ = _http(base, "/api/v1/survey/runs?slug=col--demo", timeout=20)
                return (d or {}).get("runs") or [] if isinstance(d, dict) else []

            def _outline_exists() -> bool:
                st, o, _ = _http(base, "/api/v1/survey/outline?slug=col--demo", timeout=20)
                return bool(isinstance(o, dict) and o.get("outline"))

            def _fair(n: int = 260) -> str:
                """等 boot refresh 完成（surveys 出现 col--demo），再跑故障用例。"""
                t0 = time.time()
                while time.time() - t0 < 40:
                    st, d, _ = _http(base, "/api/v1/surveys", timeout=15)
                    if any(x.get("slug") == "col--demo" for x in ((d or {}).get("slices") or [])):
                        return ""
                    time.sleep(1.0)
                return "col--demo 切片未出现"

            def _post_outline() -> tuple[dict, float]:
                st, d, err = _http(base, "/api/v1/survey/outline",
                                   {"slug": "col--demo", "use_llm": True}, timeout=60)
                if st != 200 or not isinstance(d, dict) or not d.get("job_id"):
                    return {"error": f"HTTP {st}: {err or _brief(d)}", "status": str(st)}, 0.0
                j, dt = _wait_job(base, str(d["job_id"]), args.timeout)
                return j, dt

            def _post_compile() -> tuple[dict, float]:
                st, d, err = _http(base, "/api/v1/survey/compile",
                                   {"slug": "col--demo", "mode": "full", "use_llm": True},
                                   timeout=60)
                if st != 200 or not isinstance(d, dict) or not d.get("job_id"):
                    return {"error": f"HTTP {st}: {err or _brief(d)}", "status": str(st)}, 0.0
                j, dt = _wait_job(base, str(d["job_id"]), args.compile_timeout)
                return j, dt

            def _fault_run(mode: str, kind: str, *, twice: bool = False):
                fake.mode = mode
                before_runs = len(_runs())
                before_outl = _outline_exists()
                t0 = time.time()
                if kind == "outline":
                    j, dt = _post_outline()
                else:
                    j, dt = _post_compile()
                err = _job_error(j) if not (j.get("status") == "done" and (j.get("result") or {}).get("error")) else _job_error(j)
                res = j.get("result") if isinstance(j.get("result"), dict) else {}
                if res.get("error") and not err:
                    err = str(res["error"])
                runs_after = _runs()
                outl_after = _outline_exists()
                if len(runs_after) != before_runs:
                    raise AssertionError(f"{mode} 故障后落下了版本：runs {before_runs}→{len(runs_after)}（假版本）")
                if kind == "outline" and outl_after and not before_outl:
                    raise AssertionError(f"{mode} 故障后仍保存了大纲（假大纲）")
                if not err:
                    raise AssertionError(f"{mode} 故障未产生可读错误（job status={j.get('status')} result={_brief(res)}）")
                return {"mode": mode, "kind": kind, "ms": int(dt * 1000), "error": err[:400],
                        "runs": len(runs_after), "status": j.get("status")}

            gap = _fair()
            if gap:
                raise AssertionError(gap)

            def _bad_key():
                r = _fault_run("badkey", "outline")
                res["bad_key"] = r
                if not re.search(r"401|key|Key|密钥|鉴权|模型不可用|unauthorized", r["error"]):
                    raise AssertionError(f"坏 Key 错误不可读：{r['error']}")
                return PASS, f"坏 Key → 拒绝且不落大纲/版本（{r['ms']} ms）：{r['error'][:130]}"
            gate.check("L3.bad-key", "L3", _bad_key)
            # 探活失败会进 capability 的 10s 失败缓存（避免刚改配置仍被旧失败挡住）；
            # 故障注入切到 empty 前等过缓存窗口，否则会拿到上一条 401 而不是空正文。
            time.sleep(11.0)

            def _empty_body():
                r = _fault_run("empty", "compile")
                res["empty"] = r
                if not re.search(r"空正文|没有可用输出|degrad|模型不可用|未产出|空|empty|没有任何", r["error"], re.I):
                    raise AssertionError(f"空正文错误不可读：{r['error']}")
                return PASS, f"空正文 → 不落假版本（runs={r['runs']}，{r['ms']} ms）：{r['error'][:140]}"
            gate.check("L3.empty-body", "L3", _empty_body)

            def _upstream_500():
                r = _fault_run("500", "compile")
                res["upstream_500"] = r
                if not re.search(r"500|server|模型不可用|HTTP|error", r["error"], re.I):
                    raise AssertionError(f"上游 500 错误不可读：{r['error']}")
                # 第二次应立即被熔断/探活挡住（快速失败），且仍不落版本
                fake.mode = "500"
                t0 = time.time()
                j2, dt2 = _post_compile()
                err2 = _job_error(j2)
                runs2 = _runs()
                if len(runs2) != 0:
                    raise AssertionError(f"500 连击后落下版本：{len(runs2)}")
                if dt2 > 30:
                    raise AssertionError(f"熔断后第二次仍耗时 {dt2:.1f}s（期望 <30s 快速失败）")
                res["breaker"] = {"ms": int(dt2 * 1000), "error": err2[:300]}
                if not err2:
                    raise AssertionError("熔断场景无错误信息")
                return PASS, (f"上游 500 → 不落版本（{r['ms']} ms）：{r['error'][:100]}；"
                              f"紧接第二次 {int(dt2 * 1000)} ms 快速失败（熔断/探活拦截）：{err2[:100]}")
            gate.check("L3.upstream-500", "L3", _upstream_500)

            def _conn_drop():
                # 清熔断影响：换一个 model 名，避免上一轮 breaker 命中（同 profile/model/task 600s）
                fake.mode = "drop"
                fake.model_tag = "drop"  # 仅记录
                cfg2 = json.loads((lib / "zjnote.json").read_text(encoding="utf-8"))
                for task, r in (cfg2.get("routes") or {}).items():
                    r["model"] = "fake-drop-model"
                cfg2["providers"]["fault"]["models"] = ["fake-model", "fake-drop-model"]
                (lib / "zjnote.json").write_text(json.dumps(cfg2, ensure_ascii=False, indent=1),
                                                 encoding="utf-8")
                # 重启以加载新配置（同库；无版本落盘）
                srv.stop()
                srv.start(timeout=120)
                base = srv.base
                gap2 = _fair()
                if gap2:
                    raise AssertionError(gap2)
                r = _fault_run("drop", "compile")
                res["drop"] = r
                if not re.search(r"HTTP 0|RemoteDisconnected|Connection|timed out|超时|error|模型不可用|不可达", r["error"], re.I):
                    raise AssertionError(f"连接中断错误不可读：{r['error']}")
                return PASS, (f"上游连接中断 → 不落版本（runs={r['runs']}，{r['ms']} ms）："
                              f"{r['error'][:140]}")
            gate.check("L3.conn-drop", "L3", _conn_drop)

            def _recovery():
                # 换回真 Key 配置（同库，重启）→ 大纲 + 成文必须成功
                srv.stop()
                if resolved["config"]:
                    shutil.copy2(resolved["config"], lib / "zjnote.json")
                    sec_p = resolved["secrets"] or (args.key_file or "")
                    if sec_p and Path(sec_p).is_file():
                        shutil.copy2(sec_p, lib / "secrets.json")
                    else:
                        (lib / "secrets.json").write_text(
                            json.dumps({args.llm_profile: resolved["key"]}), encoding="utf-8")
                else:
                    _write_llm_config(lib, profile=args.llm_profile, model=args.llm_model,
                                      base_url=args.llm_base_url, key=resolved["key"],
                                      thinking=args.thinking)
                srv.start(timeout=120)
                base = srv.base
                gap3 = _fair()
                if gap3:
                    raise AssertionError(gap3)
                runs0 = len(_runs())
                # 大纲：若库内已有（不应有）则跳过生成
                if not _outline_exists():
                    jo, dto = _post_outline()
                    if jo.get("status") != "done" or (jo.get("result") or {}).get("error"):
                        raise AssertionError(f"恢复后生成大纲失败（{dto:.1f}s）：{_job_error(jo)}")
                jc, dtc = _post_compile()
                if jc.get("status") != "done" or (jc.get("result") or {}).get("error"):
                    raise AssertionError(f"恢复后成文失败（{dtc:.1f}s）：{_job_error(jc)}")
                runs1 = _runs()
                if len(runs1) <= runs0:
                    raise AssertionError(f"恢复后成文未落版本：{runs0}→{len(runs1)}")
                res["recovery"] = {"ms": int(dtc * 1000), "runs": len(runs1),
                                   "run": (jc.get("result") or {}).get("run", {}).get("run_id")}
                return PASS, (f"切回真 Key 后恢复成功：成文 {dtc:.1f}s，新版本 {res['recovery']['run']}（共 {len(runs1)} 版）")
            gate.check("L3.recovery", "L3", _recovery)
        finally:
            srv.stop()
    except Exception as e:                                     # noqa: BLE001
        gate.add("L3.stage", "L3", FAIL, f"L3 阶段异常：{type(e).__name__}: {e}")
    finally:
        fake.stop()
    return res


# ---------------------------------------------------------------------------
# L5 包未被污染
# ---------------------------------------------------------------------------

def pkg_fingerprint(root: Path) -> dict:
    """包目录指纹：除 runtime/wheels/licenses 外全部文件 (rel, size, sha256) + 排除区计数。"""
    files: list[str] = []
    n_other = 0
    for f in sorted(root.rglob("*")):
        if not f.is_file():
            continue
        rel = f.relative_to(root).as_posix()
        # deps/ 是 Windows 首次运行 run.bat 引导出的依赖目录（运行期会写 __pycache__）；
        # 它是运行期产物、不是包内容，不计入 L5 指纹（L0 已同样跳过）。
        if rel.startswith(("runtime/", "wheels/", "licenses/", "deps/")):
            n_other += 1
            continue
        if f.name == "MANIFEST.md":
            continue
        # 运行期字节码（__pycache__/*.pyc）不是包内容：Windows 下 worker 若未禁写字节码会新增 1 个
        # .pyc 让 L5 误报 892→893；L5 只比较包内**源码/资产**，L0 的洁净检查仍会在运行前抓出脏包。
        if "__pycache__" in rel.split("/") or f.suffix in (".pyc", ".pyo"):
            n_other += 1
            continue
        files.append(f"{rel}|{f.stat().st_size}|{sha256_file(f)}")
    h = hashlib.sha256("\n".join(files).encode("utf-8")).hexdigest()
    return {"sha256": h, "files": len(files), "excluded_files": n_other}


def check_l5(gate: Gate, root: Path, before: dict, after: dict | None = None) -> dict:
    def _l5():
        b = before
        a = after or pkg_fingerprint(root)
        if b.get("files") != a.get("files") or b.get("sha256") != a.get("sha256"):
            raise AssertionError(f"包目录被运行污染：files {b.get('files')}→{a.get('files')}，"
                                 f"sha {b.get('sha256', '')[:12]}→{a.get('sha256', '')[:12]}")
        return PASS, (f"运行前后包目录内容指纹一致（{a['files']} 个文件，sha256={a['sha256'][:16]}…；"
                      f"库/索引/侧车均在 /tmp 副本）")
    gate.check("L5.package-unmodified", "L5", _l5)
    return {"before": before, "after": after or pkg_fingerprint(root)}


# ---------------------------------------------------------------------------
# 报告
# ---------------------------------------------------------------------------

def write_reports(gate: Gate, *, args, info: dict, out_dir: Path,
                  json_out: Path | None, md_out: Path | None) -> tuple[Path, Path]:
    summ = gate.summary(strict=args.strict, require_browser=args.require_browser)
    report = {
        "schema": SCHEMA,
        "generated_at": _now_iso(),
        "package": {"root": str(args.root), "version": info.get("version", ""),
                    "python": platform.python_version(), "platform": platform.platform()},
        "mode": {"with_llm": bool(args.with_llm), "strict": bool(args.strict),
                 "no_key": bool(args.no_key), "llm_profile": args.llm_profile,
                 "llm_model": args.llm_model, "browser_helper": args.browser_helper},
        "summary": summ,
        "items": gate.items,
        "evidence": info,
    }
    jp = json_out or (out_dir / "report.json")
    jp.parent.mkdir(parents=True, exist_ok=True)
    jp.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")

    mp = md_out or (out_dir / "report.md")
    mp.parent.mkdir(parents=True, exist_ok=True)
    lines = [f"# zjnote 离线包全链路验收报告（{SCHEMA}）", "",
             f"- 生成时间：{report['generated_at']}",
             f"- 包根：`{args.root}`　版本：`{report['package']['version']}`",
             f"- 模式：with_llm={args.with_llm} / strict={args.strict} / "
             f"LLM={args.llm_profile}/{args.llm_model}",
             f"- 结论：**{'PASS' if summ['ok'] else 'FAIL'}**　"
             f"通过 {summ['pass']} / 失败 {summ['fail']} / 跳过 {summ['skip']}"
             f"（共 {summ['total']} 项；LLM 项 {summ['llm_items']} 个，未通过 {len(summ['llm_not_passed'])} 个）",
             "", "## 分层面板", "", "| 层 | PASS | FAIL | SKIP |", "|---|---|---|---|"]
    for lv in LEVELS:
        c = summ["by_level"].get(lv) or {}
        lines.append(f"| {lv} | {c.get('pass', 0)} | {c.get('fail', 0)} | {c.get('skip', 0)} |")
    lines += ["", "## 逐项结果", "", "| 项 | 层 | 结果 | 耗时(ms) | 证据/说明 |", "|---|---|---|---|---|"]
    for it in gate.items:
        d = str(it.get("detail") or "").replace("|", "\\|").replace("\n", " ")
        lines.append(f"| `{it['id']}` | {it['level']} | {it['status']} | {it['ms']} | {d[:300]} |")
    if summ["llm_not_passed"]:
        lines += ["", "## LLM 项未通过（`--strict` 下即失败）", ""]
        lines += [f"- `{x}`" for x in summ["llm_not_passed"]]
    if summ.get("hard_skips"):
        lines += ["", "## 非浏览器 SKIP（`--strict` 下即失败）", ""]
        lines += [f"- `{x}`" for x in summ["hard_skips"]]
    if summ.get("browser_skips"):
        lines += ["", "## 浏览器 SKIP（无 Playwright/助手时点名；`--require-browser` 下即失败）", ""]
        lines += [f"- `{x}`" for x in summ["browser_skips"]]
    ev = {k: v for k, v in info.items()
          if k in ("layout", "outline", "metrics", "diff", "revision", "rollback_ok", "delete_ok",
                   "imported_doc", "imported_title", "table", "formula", "fig_page")}
    if ev:
        lines += ["", "## 关键证据摘要", "", "```json",
                  json.dumps(ev, ensure_ascii=False, indent=1)[:6000], "```"]
    lines += ["", "> 说明：L2/L3 的 LLM 项在 `--strict` 下未执行或失败均计 FAIL（不得 SKIP 冒充通过）；"
              "L4 浏览器在无 r53_browser/Playwright 的环境下显式 SKIP 并点名。"]
    mp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return jp, mp


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="zjnote 离线包全链路发布门禁（L0–L6）")
    ap.add_argument("--root", default=str(Path.cwd()), help="解压后的离线包根（含 VERSION/zjnote/library）")
    ap.add_argument("--with-llm", action="store_true", help="跑真 LLM 段（L2/L3；需要 Key）")
    ap.add_argument("--strict", action="store_true", help="SKIP 也算失败；LLM 项未执行=FAIL")
    ap.add_argument("--no-key", action="store_true", help="强制无 Key（忽略环境 Key；与 --with-llm 冲突时以 no-key 为准）")
    ap.add_argument("--key", default="", help="LLM API Key（默认从 --key-file/--real-config/ZJNOTE_LLM_KEY 等解析）")
    ap.add_argument("--key-file", default="", help="secrets.json 路径（如 <repo>/secrets.json）")
    ap.add_argument("--config", default="", help="zjnote.json 路径（与 --key-file 或 --key 搭配；覆盖生成配置）")
    ap.add_argument("--real-config", action="store_true",
                    help="直接使用 <repo>/{zjnote.json,secrets.json}（真机配置；含 high 思考）")
    ap.add_argument("--library", default="", help="指定 library 源目录（默认 <root>/library；仍复制到 /tmp）")
    ap.add_argument("--port", type=int, default=0, help="服务端口（默认自动选空闲端口）")
    ap.add_argument("--python", default="", help="Python 解释器（默认包内 runtime/python.exe 或当前解释器）")
    ap.add_argument("--json-out", default="", help="机读报告路径（.json）")
    ap.add_argument("--md-out", default="", help="人读报告路径（.md）")
    ap.add_argument("--out-dir", default="", help="证据目录（默认 .work/v153/releases/v1.53.9/full-chain）")
    ap.add_argument("--browser-helper", default=os.environ.get("ZJNOTE_BROWSER_HELPER", DEFAULT_BROWSER_HELPER),
                    help="r53_browser.py 路径（L4 浏览器 E2E；不可用则 SKIP 并点名）")
    ap.add_argument("--no-browser", action="store_true", help="跳过 L4 浏览器（仍会记 SKIP）")
    ap.add_argument("--require-browser", action="store_true", help="L4 浏览器不可用视为 FAIL")
    ap.add_argument("--llm-profile", default=DEFAULT_LLM_PROFILE)
    ap.add_argument("--llm-model", default=DEFAULT_LLM_MODEL)
    ap.add_argument("--llm-base-url", default=os.environ.get("ZJNOTE_LLM_BASE_URL", DEFAULT_LLM_BASE_URL))
    ap.add_argument("--thinking", default="off", choices=("off", "low", "high"),
                    help="生成配置里 LLM 任务的 thinking 档（默认 off，与 v1.53.7 新库口径一致）")
    ap.add_argument("--timeout", type=float, default=300.0, help="单个 LLM 任务等待秒数（默认 300）")
    ap.add_argument("--compile-timeout", type=float, default=600.0, help="成文/候选等待秒数（默认 600；保留 high 首轮 180s + off 回退，慢网/多段需更长）")
    ap.add_argument("--keep-temp", action="store_true", help="保留 /tmp 临时库/日志（排障）")
    ap.add_argument("--skip-l0", action="store_true", help="跳过 L0（仅排障；发布门不要用）")
    ap.add_argument("--worker", default="", help=argparse.SUPPRESS)
    ap.add_argument("--worker-args", default="{}", help=argparse.SUPPRESS)
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.worker:
        try:
            wargs = json.loads(args.worker_args or "{}")
        except json.JSONDecodeError:
            wargs = {}
        return worker_main(args.worker, wargs)

    root = Path(args.root).resolve()
    if not root.is_dir():
        print(f"✗ --root 不存在：{root}", file=sys.stderr)
        return 2
    if not (root / "VERSION").is_file():
        print(f"✗ --root 不像离线包根（缺 VERSION）：{root}", file=sys.stderr)
        return 2
    if args.no_key:
        args.with_llm = False
    lib_src = Path(args.library).resolve() if args.library else (root / "library")
    if not lib_src.is_dir():
        print(f"✗ library 不存在：{lib_src}", file=sys.stderr)
        return 2
    out_dir = Path(args.out_dir) if args.out_dir else (
        Path.cwd() / ".work" / "v153" / "releases" / "v1.53.9" / "full-chain")
    out_dir.mkdir(parents=True, exist_ok=True)

    gate = Gate()
    info: dict = {"root": str(root), "started_at": _now_iso(), "out_dir": str(out_dir)}
    work = Path(tempfile.mkdtemp(prefix="zjnote-fullchain-"))
    info["work_dir"] = str(work)
    print(f"== zjnote 离线包全链路门禁（{SCHEMA}）==", flush=True)
    print(f"包根：{root}｜library 源：{lib_src}｜临时工作区：{work}｜证据：{out_dir}", flush=True)
    print(f"with_llm={args.with_llm} strict={args.strict} no_key={args.no_key} "
          f"LLM={args.llm_profile}/{args.llm_model}", flush=True)

    fp_before = pkg_fingerprint(root)
    info["pkg_fp_before"] = fp_before
    l1: dict = {}
    l2: dict = {}
    l3: dict = {}
    try:
        # ---- L0 ----
        if args.skip_l0:
            gate.add("L0.skipped", "L0", SKIP, "--skip-l0：仅排障模式，发布门禁止跳过 L0")
        else:
            try:
                info.update(check_l0(gate, root))
            except Exception as e:                             # noqa: BLE001
                gate.add("L0.stage", "L0", FAIL, f"L0 阶段异常：{type(e).__name__}: {e}")

        # ---- L1 ----
        l1 = run_l1(gate, root, lib_src, work, python=args.python,
                    timeout=args.timeout, compile_timeout=args.compile_timeout)
        srv1: Server | None = l1.get("server")
        base1 = l1.get("base", "")

        # ---- L4a（无 Key 浏览器；L1 server 重启后仍在跑）----
        if args.no_browser:
            gate.add("L4.browser-nokey", "L4", SKIP, "--no-browser：跳过无 Key 浏览器 E2E")
        elif srv1 is not None and base1:
            try:
                run_l4_nokey(gate, int(l1["port"]), args.browser_helper, out_dir,
                             table=l1.get("table_card") or l1.get("table") or ("ml.agent/2309.16609", 7),
                             formula=l1.get("formula") or ("ml.agent/2309.16609", 49))
            except _Skip as e:
                gate.add("L4.browser-nokey", "L4", SKIP, str(e)[:300])
        else:
            gate.add("L4.browser-nokey", "L4", SKIP, "L1 服务未起来：无法做浏览器 E2E")
        if srv1 is not None:
            srv1.stop()

        # ---- L2 + L4b（真 Key）----
        l2 = run_l2(gate, root, lib_src, work, args, out_dir)
        srv2: Server | None = l2.get("server")
        if srv2 is not None:
            srv2.stop()

        # ---- L3 故障注入 ----
        l3 = run_l3(gate, root, lib_src, work, args, out_dir)

        # ---- L5 ----
        fp_after = pkg_fingerprint(root)
        info["pkg_fp_after"] = fp_after
        check_l5(gate, root, fp_before, fp_after)

        # ---- L6 报告 ----
        info.update({
            "l1": {k: v for k, v in l1.items() if k not in ("server",)},
            "l2": {k: v for k, v in l2.items() if k not in ("server", "lib")},
            "l3": {k: v for k, v in l3.items() if k != "server"},
            "browser": {"helper": args.browser_helper, "helper_exists": Path(args.browser_helper).is_file()},
        })
        jp, mp = write_reports(gate, args=args, info=info, out_dir=out_dir,
                               json_out=Path(args.json_out) if args.json_out else None,
                               md_out=Path(args.md_out) if args.md_out else None)
        summ = gate.summary(strict=args.strict, require_browser=args.require_browser)
        gate.add("L6.report", "L6", PASS,
                 f"JSON {jp}、Markdown {mp} 已写入；结论 {'PASS' if summ['ok'] else 'FAIL'}")
        # 报告写完后补写最终统计（把 L6.report 也纳入）
        summ = gate.summary(strict=args.strict, require_browser=args.require_browser)
        write_reports(gate, args=args, info=info, out_dir=out_dir,
                      json_out=Path(args.json_out) if args.json_out else None,
                      md_out=Path(args.md_out) if args.md_out else None)
        print("", flush=True)
        print(f"结论：通过 {summ['pass']} / 失败 {summ['fail']} / 跳过 {summ['skip']}"
              f"（共 {summ['total']} 项）→ {'PASS' if summ['ok'] else 'FAIL'}"
              + ("（--strict：SKIP 计失败，LLM 项必须全部 PASS）" if args.strict and not summ["ok"] else ""),
              flush=True)
        print(f"报告：{jp} / {mp}", flush=True)
        return 0 if summ["ok"] else 1
    finally:
        if args.keep_temp:
            print(f"[keep-temp] 临时工作区保留：{work}", flush=True)
        else:
            shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
