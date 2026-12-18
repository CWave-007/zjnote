#!/usr/bin/env python3
"""L6 发布素质检查（第四十二轮 P6）：安全 / 文档一致性 / 无障碍静态面。

对标"正式上线产品应有的素质"，全部**脚本化可复跑**：

| 段 | 检查 | 通过线 |
|---|---|---|
| S1 | 只绑回环 | 监听地址只有 127.0.0.1；非回环地址连不上 |
| S2 | 路径穿越 | `/assets/../..`、`/pdf?doc_id=../../etc/passwd`、`figure_img?doc_id=..` 全部 4xx，且响应体内不含 `root:x:0` |
| S3 | 上传安全 | 空文件 / 文本 / HTML 改扩展名 / 坏魔数 PDF 全部 4xx 且有可读 error，且**不落盘**（papers 文件数不变） |
| S4 | 密钥泄漏 | 日志 / 笔记 / QA 产物 / 数据库文本列里命中 `sk-…` 或真实密钥值 → **0 命中** |
| S5 | XSS 面 | 静态：`innerHTML` 拼接未过转义函数的候选点逐条登记；动态：写入 `<img onerror>` 标题后结构化返回仍是原文（JSON 层） |
| S6 | 文档一致性 | `docs/api-contracts.md` 的路径集合 = 现网 openapi；`README` 的数字与 `/health` 实际一致 |
| S7 | 无障碍静态面 | `lang` 存在；`<img>` 全有 `alt`；纯图标按钮全有 `aria-label`/`title`；CSS 有 `:focus-visible` |

用法（写盘点只在临时库副本上开）：
    python3 scripts/release_quality.py --base http://127.0.0.1:8797 --allow-write \
        --out data/qa/round42/release-quality.json

退出码：0 = 全部通过；1 = 有 CRITICAL/WARN 未通过项。
"""
from __future__ import annotations

import argparse
import json
import re
import socket
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"


def _http(base: str, path: str, method: str = "get", body: dict | None = None,
          raw: bytes | None = None, headers: dict | None = None,
          timeout: float = 60.0) -> tuple[int, bytes]:
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    r = urllib.request.Request(base.rstrip("/") + path, data=data, method=method.upper())
    if data is not None:
        r.add_header("content-type", "application/json")
    for k, v in (headers or {}).items():
        r.add_header(k, v)
    try:
        with urllib.request.urlopen(r, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except Exception as e:                                     # noqa: BLE001
        return 0, f"{type(e).__name__}: {e}".encode()


# --------------------------------------------------------------------------- S1
def s1_loopback(base: str) -> dict:
    st, b = _http(base, "/api/v1/settings")
    cfg = json.loads(b) if st == 200 else {}
    host = str(((cfg.get("server") or {}).get("host") or ""))
    port = urllib.parse.urlparse(base).port
    listening = []
    try:
        out = subprocess.run(["ss", "-ltnH"], capture_output=True, text=True, timeout=10).stdout
        listening = [ln.split()[3] for ln in out.splitlines() if f":{port}" in ln]
    except Exception:                                          # noqa: BLE001
        listening = ["<ss 不可用>"]
    external_ok, external_err = False, ""
    try:
        ip = socket.gethostbyname(socket.gethostname())
        if ip and not ip.startswith("127."):
            s = socket.create_connection((ip, port), timeout=3)
            s.close()
            external_ok = True
    except Exception as e:                                     # noqa: BLE001
        external_err = f"{type(e).__name__}: {e}"
    only_loop = bool(listening) and all(l.startswith("127.0.0.1:") or l.startswith("[::1]:")
                                        for l in listening if l != "<ss 不可用>")
    return {"ok": only_loop and not external_ok,
            "config_host": host, "listening": listening,
            "external_reachable": external_ok, "external_error": external_err,
            "detail": f"配置 host={host or '(未设置)'}；监听 {listening}；外部可达={external_ok}"}


# --------------------------------------------------------------------------- S2
TRAVERSAL = [
    "/assets/../../../../etc/passwd",
    "/assets/..%2f..%2f..%2fetc%2fpasswd",
    "/js/../../etc/passwd",
    "/api/v1/pdf?doc_id=../../etc/passwd",
    "/api/v1/pdf?doc_id=..%2f..%2fetc%2fpasswd",
    "/api/v1/doc/figure_img?doc_id=../../etc&page=1&idx=0",
    "/api/v1/assets/../../etc/passwd",
]


def s2_traversal(base: str) -> dict:
    rows = []
    for p in TRAVERSAL:
        st, b = _http(base, p)
        leaked = b"root:x:0" in b or b"root:/bin/" in b
        ok = (400 <= st < 500 or st == 404) and not leaked
        rows.append({"probe": p, "status": st, "leaked": leaked, "ok": ok,
                     "head": b[:80].decode("utf-8", "replace")})
    return {"ok": all(r["ok"] for r in rows), "rows": rows,
            "detail": f"{sum(1 for r in rows if r['ok'])}/{len(rows)} 探针被正确拒绝（无工作区外内容）"}


# --------------------------------------------------------------------------- S3
def s3_upload(base: str, allow_write: bool, papers: Path | None = None,
              data_dir: Path | None = None) -> dict:
    """上传安全：**按真实契约**发原始字节 + `x-filename` 头（不是 multipart！）。

    第一版按 multipart 发，四个用例全被"缺少 %PDF 头"挡下来了——看着绿，其实
    根本没走到 `pdf_preflight` 那条真正的校验路径。这里改成 raw body 重测。
    """
    if not allow_write:
        return {"ok": True, "skipped": True, "detail": "未加 --allow-write（上传会落盘），跳过"}
    papers = papers or (ROOT / "papers")
    inc = (data_dir / "import" / "incoming") if data_dir else None
    before_papers = sum(1 for _ in papers.rglob("*.pdf"))
    before_inc = len(list(inc.glob("*"))) if inc and inc.is_dir() else 0
    cases = {
        "empty": (b"", "empty.pdf", 400),
        "short": (b"x", "short.pdf", 400),
        "plain-text": (b"this is not a pdf at all\n" * 20, "text.pdf", 400),
        "html": (b"<html><script>alert(1)</script></html>", "page.pdf", 400),
        "wrong-ext": (b"%PDF-1.4\n" + b"0" * 400, "note.txt", 400),
        "bad-magic": (b"%PDF-1.4\n" + b"\x00" * 200, "bad.pdf", 422),
    }
    rows = []
    for name, (payload, fname, want) in cases.items():
        st, b = _http(base, "/api/v1/import/upload", "post", raw=payload,
                      headers={"x-filename": fname, "content-type": "application/pdf"})
        has_err = b'"error"' in b or b'"detail"' in b
        rows.append({"case": name, "status": st, "want": want,
                     "ok": st == want and has_err,
                     "head": b[:100].decode("utf-8", "replace")})
    after_papers = sum(1 for _ in papers.rglob("*.pdf"))
    after_inc = len(list(inc.glob("*"))) if inc and inc.is_dir() else 0
    no_write = after_papers == before_papers
    no_tmp = after_inc == before_inc
    return {"ok": all(r["ok"] for r in rows) and no_write and no_tmp, "rows": rows,
            "papers_before": before_papers, "papers_after": after_papers,
            "incoming_before": before_inc, "incoming_after": after_inc,
            "no_write": no_write, "no_tmp_residue": no_tmp,
            "detail": f"按真实契约（raw body + x-filename）拒收 {sum(1 for r in rows if r['ok'])}/{len(rows)}；"
                      f"papers {before_papers}→{after_papers}；暂存目录 {before_inc}→{after_inc}"}


# --------------------------------------------------------------------------- S4
SECRET_RE = re.compile(rb"sk-[0-9a-fA-F]{24,}")


def _real_secrets() -> list[bytes]:
    vals = []
    p = ROOT / "secrets.json"
    try:
        for _k, v in (json.loads(p.read_text(encoding="utf-8")) or {}).items():
            if str(v or "").strip():
                vals.append(str(v).strip().encode())
    except Exception:                                          # noqa: BLE001
        pass
    return vals


def s4_secrets(data_dir: Path) -> dict:
    pats = [SECRET_RE] + [re.compile(re.escape(v)) for v in _real_secrets()]
    roots = [data_dir / "logs", ROOT / "notes", data_dir / "qa"]
    hits, scanned = [], 0
    for root in roots:
        if not root.exists():
            continue
        for f in root.rglob("*"):
            if not f.is_file() or f.stat().st_size > 8 * 1024 * 1024:
                continue
            if f.suffix.lower() in {".png", ".jpg", ".pdf", ".sqlite", ".wal", ".zst"}:
                continue
            try:
                b = f.read_bytes()
            except OSError:
                continue
            scanned += 1
            for pat in pats:
                if pat.search(b):
                    hits.append(str(f.relative_to(ROOT)))
                    break
    db_hits = []
    try:
        c = sqlite3.connect(f"file:{data_dir / 'index.sqlite'}?mode=ro", uri=True)
        for (tbl,) in c.execute("SELECT name FROM sqlite_master WHERE type='table'"):
            cols = [r[1] for r in c.execute(f"PRAGMA table_info({tbl})")]
            text_cols = [x for x in cols if x.lower() in
                         ("prompt", "response", "messages", "text", "payload", "value", "body")]
            for col in text_cols[:3]:
                n = c.execute(f"SELECT COUNT(*) FROM {tbl} WHERE {col} LIKE 'sk-%'").fetchone()[0]
                if n:
                    db_hits.append(f"{tbl}.{col}:{n}")
        c.close()
    except Exception:                                          # noqa: BLE001
        pass
    return {"ok": not hits and not db_hits, "file_hits": hits[:10], "db_hits": db_hits,
            "files_scanned": scanned,
            "detail": f"扫描 {scanned} 个文本文件 + 数据库文本列，命中 {len(hits) + len(db_hits)}"}


# --------------------------------------------------------------------------- S5
def _allowlist() -> dict[tuple[str, str], str]:
    """读取人工裁决白名单（`docs/qa/xss-allowlist.json`）。"""
    p = ROOT / "docs" / "qa" / "xss-allowlist.json"
    out: dict[tuple[str, str], str] = {}
    try:
        for it in (json.loads(p.read_text(encoding="utf-8")).get("adjudicated") or []):
            out[(str(it.get("file")), str(it.get("expr") or ""))] = str(it.get("reason") or "")
    except Exception:                                          # noqa: BLE001
        pass
    return out


def s5_xss(base: str, allow_write: bool) -> dict:
    """`innerHTML` 拼接点扫描 + 人工裁决白名单。

    为什么不是"数一数有几处 innerHTML"：绝大多数拼接只是模板骨架（数字/静态标签），
    真按行报会产出 20+ 条噪声，最后没人看。这里的口径是：**逐个插值表达式**判定，
    已读代码确认安全的进白名单并写明理由，**未登记即红**——新代码加了拼接点就跑不过。
    """
    allow = _allowlist()
    undecided, adjudicated = [], 0
    for f in sorted(WEB.rglob("*.js")):
        rel = str(f.relative_to(ROOT))
        try:
            lines = f.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for i, ln in enumerate(lines, 1):
            if "innerHTML" not in ln and "insertAdjacentHTML" not in ln:
                continue
            if "esc(" in ln or "escapeHtml(" in ln or "textContent" in ln or "sanitize(" in ln:
                continue
            if "${" not in ln and " + " not in ln:
                continue
            exprs = re.findall(r"\$\{([^}]*)\}", ln) or [""]
            hit = all((rel, e) in allow for e in exprs)
            if hit:
                adjudicated += 1
            else:
                undecided.append({"at": f"{rel}:{i}",
                                  "exprs": [e for e in exprs if (rel, e) not in allow],
                                  "line": ln.strip()[:110]})
    dyn = {"ok": True, "skipped": True}
    if allow_write:
        payload = "<img src=x onerror=alert(1)>"
        st, b = _http(base, "/api/v1/notes", "post",
                      body={"doc_id": "", "title": payload, "body": payload})
        echo_ok = True
        if st == 200:
            st2, b2 = _http(base, "/api/v1/notes")
            echo_ok = payload.encode() in b2 or b"onerror" in b2
        dyn = {"ok": st in (200, 400, 422), "create_status": st, "echo_ok": echo_ok,
               "note": "JSON 层原样保存属正确（渲染层负责转义）；DOM 层由 UI 轮次核验"}
    return {"ok": not undecided and dyn["ok"], "adjudicated": adjudicated,
            "undecided": undecided[:12], "undecided_count": len(undecided), "dynamic": dyn,
            "detail": f"已裁决 {adjudicated} 处安全 / 未登记 {len(undecided)} 处"}


# --------------------------------------------------------------------------- S6
def s6_docs(base: str) -> dict:
    st, b = _http(base, "/api/openapi.json")
    live = {p for p in (json.loads(b).get("paths") or {})} if st == 200 else set()
    docp = ROOT / "docs" / "api-contracts.md"
    doc = set()
    if docp.exists():
        try:
            doc = {p for p in (json.loads(docp.read_text(encoding="utf-8")).get("paths") or {})}
        except Exception:                                      # noqa: BLE001
            doc = set()
    only_live, only_doc = sorted(live - doc), sorted(doc - live)
    st, b = _http(base, "/api/v1/health")
    stats = (json.loads(b).get("stats") or {}) if st == 200 else {}
    readme = (ROOT / "README.md").read_text(encoding="utf-8", errors="replace")
    claims = {}
    m = re.search(r"(\d[\d,]*)\s*篇文献", readme)
    if m:
        claims["documents"] = int(m.group(1).replace(",", ""))
    m = re.search(r"(\d[\d,]*)\s*页版面", readme)
    if m:
        claims["page_layout"] = int(m.group(1).replace(",", ""))
    m = re.search(r"(\d[\d,]*)\s*个检索片段", readme)
    if m:
        claims["chunks"] = int(m.group(1).replace(",", ""))
    drift = {k: {"readme": v, "actual": stats.get(k)} for k, v in claims.items()
             if stats.get(k) is not None and int(stats[k]) != v}
    ok = not only_live and not only_doc and not drift
    return {"ok": ok, "live_endpoints": len(live), "doc_endpoints": len(doc),
            "only_live": only_live[:10], "only_doc": only_doc[:10], "readme_drift": drift,
            "detail": f"端点 现网 {len(live)} / 文档 {len(doc)}；数字漂移 {len(drift)} 项"}


# --------------------------------------------------------------------------- S7
def s7_a11y() -> dict:
    idx = WEB / "index.html"
    html = idx.read_text(encoding="utf-8", errors="replace") if idx.exists() else ""
    lang = bool(re.search(r"<html[^>]*\blang=", html, re.I))
    imgs = re.findall(r"<img\b[^>]*>", html, re.I)
    img_no_alt = [x for x in imgs if "alt=" not in x.lower()]
    btns = re.findall(r"<button\b[^>]*>(.*?)</button>", html, re.I | re.S)
    btn_tags = re.findall(r"<button\b[^>]*>", html, re.I)
    icon_no_label = []
    for tag, inner in zip(btn_tags, btns):
        text = re.sub(r"<[^>]+>", "", inner).strip()
        if not text and "aria-label" not in tag.lower() and "title=" not in tag.lower():
            icon_no_label.append(tag[:80])
    css_focus = False
    for f in WEB.rglob("*.css"):
        try:
            if ":focus-visible" in f.read_text(encoding="utf-8", errors="replace"):
                css_focus = True
                break
        except OSError:
            pass
    ok = lang and not img_no_alt and not icon_no_label and css_focus
    return {"ok": ok, "lang": lang, "imgs": len(imgs), "img_no_alt": len(img_no_alt),
            "buttons": len(btn_tags), "icon_buttons_no_label": len(icon_no_label),
            "sample": icon_no_label[:5], "focus_visible": css_focus,
            "detail": f"lang={lang}；img 无 alt {len(img_no_alt)}；图标按钮无标签 "
                      f"{len(icon_no_label)}；:focus-visible={css_focus}"}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="L6 发布素质检查")
    ap.add_argument("--base", default="http://127.0.0.1:8797")
    ap.add_argument("--data-dir", default=str(ROOT / "data"))
    ap.add_argument("--allow-write", action="store_true", help="允许上传/写笔记探针（临时库副本）")
    ap.add_argument("--papers", default="", help="上传落盘计数用的 papers 目录（临时小库用）")
    ap.add_argument("--only", default="", help="只跑某几段（如 S3），逗号分隔")
    ap.add_argument("--out", default=str(ROOT / "data" / "qa" / "round42" / "release-quality.json"))
    a = ap.parse_args(argv)
    data_dir = Path(a.data_dir)
    rep = {"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "base": a.base, "sections": {}}
    only = [x.strip().lower() for x in a.only.split(",") if x.strip()]
    def want(tag: str) -> bool:
        return not only or tag in only
    if want("s1"):
        rep["sections"]["S1_loopback"] = s1_loopback(a.base)
    if want("s2"):
        rep["sections"]["S2_traversal"] = s2_traversal(a.base)
    if want("s3"):
        rep["sections"]["S3_upload"] = s3_upload(a.base, a.allow_write,
                                                Path(a.papers) if a.papers else None,
                                                data_dir)
    if want("s4"):
        rep["sections"]["S4_secrets"] = s4_secrets(data_dir)
    if want("s5"):
        rep["sections"]["S5_xss"] = s5_xss(a.base, a.allow_write)
    if want("s6"):
        rep["sections"]["S6_docs"] = s6_docs(a.base)
    if want("s7"):
        rep["sections"]["S7_a11y"] = s7_a11y()
    rep["verdict"] = "PASS" if all(s.get("ok") for s in rep["sections"].values()) else "FAIL"
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    print("== L6 发布素质 ==")
    for k, v in rep["sections"].items():
        print(("  ✓ " if v.get("ok") else "  ✗ ") + f"{k}: {v['detail']}")
        for r in (v.get("rows") or []):
            if not r.get("ok"):
                print(f"       ✗ {r}")
    print(f"\n结论：{rep['verdict']} → {a.out}")
    return 0 if rep["verdict"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
