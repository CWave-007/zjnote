#!/usr/bin/env python3
"""serve.py —— Library 本地 Web GUI（仅 Python 标准库，零第三方依赖）。

功能：
  - 论文列表浏览（标题搜索 + 领域/状态/有无 PDF/有无笔记过滤，客户端完成）
  - 论文详情（meta 全字段 + note.md + GB/T 7714 / BibTeX 引用一键复制）
  - 全文检索（复用 search.py 的 n-gram 检索，含页级出处）
  - AI 问答（复用 ask.py 的 RAG，走本地网关；网关不可用时给出可读错误）
  - PDF 流式打开（浏览器内直接阅读）
  - /api/reload 重新扫描（配合 ingest_daily.py 之后免重启刷新）

用法：
  python3 serve.py [--port 8787] [--host 127.0.0.1] [--open]

规范真源：docs/2026-10-14-知识库架构规范.md §4、§8、§11。v1.0 冻结。
"""
from __future__ import annotations

import argparse
import ast
import json
import mimetypes
import re
import sqlite3
import sys
import threading
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

import ask as ask_mod
import cite as cite_mod
import common
import search as search_mod

WEBAPP_HTML = Path(__file__).resolve().parent / "webapp.html"


# ---------------------------------------------------------------------------
# 数据层：一次性扫描 papers/，内存缓存；reload 后可重扫
# ---------------------------------------------------------------------------

def _loose_list(v) -> list[str]:
    """宽松解析 list 字符串：优先 json.loads，再 ast.literal_eval，最后当单元素。"""
    if isinstance(v, list):
        return [str(x) for x in v if str(x).strip()]
    if v is None:
        return []
    s = str(v).strip()
    if not s:
        return []
    if s.startswith("["):
        for parser in (json.loads, ast.literal_eval):
            try:
                out = parser(s)
                if isinstance(out, list):
                    return [str(x) for x in out if str(x).strip()]
            except Exception:
                continue
    return [s]


def collect_papers() -> list[dict]:
    """扫描 papers/ 下所有 meta.json，补充 has_pdf / has_note / rel_path。"""
    rows = []
    for domain, pdir, meta in common.iter_papers():
        pdf_name = (meta.get("pdf") or "").strip() or "paper.pdf"
        has_pdf = (pdir / pdf_name).exists() or any(pdir.glob("*.pdf"))
        rows.append({
            "id": meta.get("id", pdir.name),
            "domain": domain,
            "title": meta.get("title", ""),
            "year": str(meta.get("year", "") or ""),
            "venue": meta.get("venue", "") or "",
            "status": meta.get("status", "") or "unread",
            "rating": str(meta.get("rating", "0") or "0"),
            "tags": _loose_list(meta.get("tags")),
            "bibkey": meta.get("bibkey", "") or "",
            "added": meta.get("added", "") or "",
            "has_pdf": bool(has_pdf),
            "has_note": (pdir / "note.md").exists(),
            "rel_path": str(pdir.relative_to(common.ROOT)),
        })
    return rows


class PaperStore:
    """线程安全的论文缓存。reload() 重新扫描文件系统。"""

    def __init__(self):
        self._lock = threading.Lock()
        self.papers: list[dict] = []
        self.by_key: dict[tuple[str, str], dict] = {}
        self.loaded_at = ""
        self.reload()

    def reload(self):
        rows = collect_papers()
        by_key = {(r["domain"], r["id"]): r for r in rows}
        with self._lock:
            self.papers = rows
            self.by_key = by_key
            self.loaded_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    def get(self, domain: str, pid: str) -> dict | None:
        return self.by_key.get((domain, pid))


STORE = PaperStore()


def _paper_dir(domain: str, pid: str) -> Path | None:
    """校验 (domain, pid) 属于已注册论文后返回其目录（防路径穿越）。"""
    row = STORE.get(domain, pid)
    if row is None:
        return None
    pdir = common.PAPERS_DIR / domain / pid
    try:
        if not str(pdir.resolve()).startswith(str(common.PAPERS_DIR.resolve())):
            return None
    except Exception:
        return None
    return pdir if pdir.is_dir() else None


# ---------------------------------------------------------------------------
# HTTP 层
# ---------------------------------------------------------------------------

class Handler(BaseHTTPRequestHandler):
    server_version = "kb-gui/1.0"

    # 静音请求日志到 stdout 单行（保留可观测性）
    def log_message(self, fmt, *args):
        sys.stdout.write("[kb-gui] %s %s\n" % (self.address_string(), fmt % args))

    # -- 基础应答工具 ------------------------------------------------------
    def _send(self, code: int, body: bytes, ctype: str):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, obj, code: int = 200):
        self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8")

    def _text(self, code: int, text: str, ctype="text/html; charset=utf-8"):
        self._send(code, text.encode("utf-8"), ctype)

    # -- 路由 -------------------------------------------------------------
    def do_GET(self):
        u = urlparse(self.path)
        path = u.path
        qs = parse_qs(u.query)

        if path in ("/", "/index.html"):
            return self._route_index()
        if path == "/api/meta":
            return self._route_meta()
        if path == "/api/papers":
            return self._json({"papers": STORE.papers, "loaded_at": STORE.loaded_at})
        if path == "/api/reload":
            STORE.reload()
            return self._json({"ok": True, "papers": len(STORE.papers),
                               "loaded_at": STORE.loaded_at})
        if path == "/api/search":
            return self._route_search(qs)
        if path == "/api/ask":
            return self._route_ask(qs)
        if path == "/api/surveys":
            return self._route_surveys()
        if path.startswith("/survey/") and path.endswith(".md"):
            return self._route_survey_md(u.path)
        if path.startswith("/api/paper/"):
            return self._route_paper_detail(u.path)
        if path.startswith("/pdf/"):
            return self._route_pdf(u.path)
        if path.startswith("/note/"):
            return self._route_note(u.path)
        self._json({"error": f"未知路径: {path}"}, 404)

    # -- 各路由实现 --------------------------------------------------------
    def _route_index(self):
        if WEBAPP_HTML.exists():
            self._send(200, WEBAPP_HTML.read_bytes(), "text/html; charset=utf-8")
        else:
            self._text(500, "<h1>webapp.html 缺失</h1>"
                            f"<p>期望位置：<code>{WEBAPP_HTML}</code></p>")

    def _route_meta(self):
        papers = STORE.papers
        domains: dict[str, int] = {}
        statuses: dict[str, int] = {}
        for r in papers:
            domains[r["domain"]] = domains.get(r["domain"], 0) + 1
            statuses[r["status"]] = statuses.get(r["status"], 0) + 1
        chunks = notes = None
        if common.INDEX_DB.exists():
            try:
                conn = sqlite3.connect(str(common.INDEX_DB))
                chunks = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
                notes = conn.execute(
                    "SELECT COUNT(*) FROM chunks WHERE kind IN ('note','notes')"
                ).fetchone()[0]
                conn.close()
            except Exception:
                pass
        self._json({
            "papers": len(papers),
            "with_pdf": sum(1 for r in papers if r["has_pdf"]),
            "with_note": sum(1 for r in papers if r["has_note"]),
            "domains": [{"slug": d, "count": n} for d, n in
                        sorted(domains.items(), key=lambda x: -x[1])],
            "statuses": [{"state": s, "count": n} for s, n in
                         sorted(statuses.items(), key=lambda x: -x[1])],
            "chunks": chunks,
            "note_chunks": notes,
            "loaded_at": STORE.loaded_at,
            "generated": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        })

    def _route_search(self, qs):
        q = (qs.get("q", [""])[0] or "").strip()
        if not q:
            return self._json({"query": q, "results": []})
        limit = min(int(qs.get("limit", ["12"])[0] or 12), 50)
        try:
            results = search_mod.search(q, limit)
        except Exception as e:
            return self._json({"error": f"检索失败: {e}"}, 500)
        self._json({"query": q, "results": results})

    def _route_ask(self, qs):
        q = (qs.get("q", [""])[0] or "").strip()
        if not q:
            return self._json({"error": "问题为空"}, 400)
        limit = min(int(qs.get("limit", ["5"])[0] or 5), 20)
        try:
            result = ask_mod.answer(q, limit)
        except Exception as e:
            return self._json({
                "error": "AI 问答调用网关失败。请确认本地网关 "
                         "(KB_GATEWAY_BASE / scripts/config.json) 可用。"
                         f"原始错误: {e}"
            }, 502)
        self._json({"query": q, "answer": result["answer"],
                    "chunks": result["chunks"], "refused": result["refused"]})

    def _route_paper_detail(self, path: str):
        parts = [unquote(p) for p in path[len("/api/paper/"):].split("/")]
        if len(parts) != 2:
            return self._json({"error": "路径格式 /api/paper/<domain>/<id>"}, 400)
        domain, pid = parts
        pdir = _paper_dir(domain, pid)
        if pdir is None:
            return self._json({"error": f"论文不存在: {domain}/{pid}"}, 404)
        meta = common.load_json(pdir / "meta.json", {}) or {}
        detail = dict(meta)
        detail["tags"] = _loose_list(meta.get("tags"))
        detail["authors"] = _loose_list(meta.get("authors"))

        note_md = ""
        nf = pdir / "note.md"
        if nf.exists():
            note_md = nf.read_text(encoding="utf-8", errors="replace")

        key = meta.get("bibkey") or pid
        try:
            bibtex = "\n".join(cite_mod.cite([key], "bibtex"))
            gbt = "\n".join(cite_mod.cite([key], "gbt7714"))
            ieee = "\n".join(cite_mod.cite([key], "ieee"))
        except Exception as e:
            bibtex = gbt = ieee = f"[引用渲染失败: {e}]"

        self._json({
            "meta": detail,
            "domain": domain,
            "id": pid,
            "note_md": note_md,
            "bibtex": bibtex,
            "gbt7714": gbt,
            "ieee": ieee,
            "has_pdf": bool((STORE.get(domain, pid) or {}).get("has_pdf", False)),
            "rel_path": str(pdir.relative_to(common.ROOT)),
        })

    def _route_pdf(self, path: str):
        parts = [unquote(p) for p in path[len("/pdf/"):].split("/")]
        if len(parts) != 2:
            return self._json({"error": "路径格式 /pdf/<domain>/<id>"}, 400)
        domain, pid = parts
        pdir = _paper_dir(domain, pid)
        if pdir is None:
            return self._json({"error": f"论文不存在: {domain}/{pid}"}, 404)
        meta = common.load_json(pdir / "meta.json", {}) or {}
        pdf_name = (meta.get("pdf") or "").strip() or "paper.pdf"
        pdf = pdir / pdf_name
        if not pdf.exists():
            cands = sorted(pdir.glob("*.pdf"))
            pdf = cands[0] if cands else pdf
        if not pdf.exists():
            return self._json({"error": "该论文暂无 PDF 文件（可能源缺失）"}, 404)
        self.send_response(200)
        self.send_header("Content-Type", "application/pdf")
        self.send_header("Content-Length", str(pdf.stat().st_size))
        self.send_header("Content-Disposition",
                         f'inline; filename="{pdf.name}"')
        self.end_headers()
        with pdf.open("rb") as f:
            while True:
                buf = f.read(1 << 20)
                if not buf:
                    break
                try:
                    self.wfile.write(buf)
                except (BrokenPipeError, ConnectionResetError):
                    break

    def _route_note(self, path: str):
        parts = [unquote(p) for p in path[len("/note/"):].split("/")]
        if len(parts) != 2:
            return self._json({"error": "路径格式 /note/<domain>/<id>"}, 400)
        domain, pid = parts
        pdir = _paper_dir(domain, pid)
        if pdir is None:
            return self._json({"error": f"论文不存在: {domain}/{pid}"}, 404)
        nf = pdir / "note.md"
        if not nf.exists():
            return self._json({"error": "该论文暂无笔记"}, 404)
        self._send(200, nf.read_bytes(), "text/markdown; charset=utf-8")

    # -- 综述（notes/surveys/，由 survey_build.py 生成） --------------------
    def _route_surveys(self):
        idx = common.ROOT / "notes" / "surveys" / "index.json"
        if not idx.exists():
            return self._json({
                "surveys": [], "generated": None, "count": 0,
                "hint": "尚未生成综述——先跑：python3 scripts/survey_build.py --all"
                           "（或 python3 scripts/kb.py survey --all 待接线后）",
            })
        try:
            data = json.loads(idx.read_text(encoding="utf-8"))
        except Exception as e:
            return self._json({"error": f"index.json 解析失败: {e}"}, 500)
        self._json(data)

    def _route_survey_md(self, path: str):
        slug = unquote(path[len("/survey/"):-len(".md")])
        # slug 允许 ASCII + 中文（survey_build 生成的子主题切片名含"待分类"等中文标签）
        if not re.fullmatch(r"[\w][\w.\-]*", slug or "", flags=re.UNICODE):
            return self._json({"error": "非法综述名"}, 400)
        f = common.ROOT / "notes" / "surveys" / f"{slug}.md"
        if not f.exists():
            return self._json({"error": f"综述不存在: {slug}（可先跑 survey_build.py 生成）"}, 404)
        self._send(200, f.read_bytes(), "text/markdown; charset=utf-8")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="Library 本地 Web GUI")
    p.add_argument("--port", type=int, default=8787)
    p.add_argument("--host", default="127.0.0.1",
                   help="默认仅本机；局域网访问用 0.0.0.0（自行评估风险）")
    p.add_argument("--open", action="store_true", help="启动后自动打开浏览器")
    args = p.parse_args(argv)

    url = f"http://{args.host}:{args.port}/"
    if args.host == "0.0.0.0":
        url = f"http://127.0.0.1:{args.port}/"
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    server.daemon_threads = True

    print(f"Library Web GUI 已启动: {url}")
    print(f"论文: {len(STORE.papers)} 篇 (加载于 {STORE.loaded_at})")
    print("按 Ctrl+C 停止。")
    if args.open:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止。")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
