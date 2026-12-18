#!/usr/bin/env python3
"""L1 全链路验收：走**正常导入链路**（upload → import → job → 验证）。

v1.39.0（第三十九轮 需求⑥①）。语料 = 用户指定目录
`new/ResearchSpace/daily_paper_tracker/workspace/*/02_pdfs/`（112 篇 arXiv PDF，
其中 63 篇已在库 → 天然可验证重复入库检测）。

用法：
  python3 scripts/e2e_import_round39.py --dups 2 --news 2 [--note tldr] [--keep]
说明：默认**保留入库结果**（用户口径），不加 --delete。
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASE = "http://127.0.0.1:8788"
CORPUS = "new/ResearchSpace/daily_paper_tracker/workspace/*/02_pdfs/*.pdf"


def _req(path: str, *, data: bytes | None = None, headers: dict | None = None,
         method: str | None = None, timeout: float = 300.0):
    url = BASE + path
    req = urllib.request.Request(url, data=data, method=method,
                                 headers=headers or ({"content-type": "application/json"} if data else {}))
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read()
            return r.status, json.loads(body.decode() or "{}") if body else {}, time.time() - t0
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode() or "{}"), time.time() - t0
        except Exception:
            return e.code, {"_err": "non-json"}, time.time() - t0
    except Exception as e:                                     # noqa: BLE001
        return 0, {"_err": f"{type(e).__name__}: {e}"}, time.time() - t0


def _get(path: str, timeout: float = 300.0):
    return _req(path, method="GET", timeout=timeout)


def upload(pdf: Path) -> tuple[str, dict]:
    """走真实上传端点（octet-stream + X-Filename），与前端 `api.uploadPdf` 同一条。"""
    name = pdf.name
    st, body, dt = _req("/api/v1/import/upload", data=pdf.read_bytes(), method="POST",
                        headers={"content-type": "application/octet-stream",
                                 "X-Filename": name}, timeout=300)
    return name, {"http": st, "body": body, "s": round(dt, 2)}


def wait_job(jid: str, limit_s: float = 1800) -> dict:
    t0 = time.time()
    last = ""
    while time.time() - t0 < limit_s:
        st, d, _dt = _get(f"/api/v1/jobs/{jid}")
        if st != 200:
            time.sleep(3)
            continue
        stt = d.get("status")
        msg = f"{stt} {d.get('progress_done')}/{d.get('progress_total')} {d.get('progress_msg') or ''}"
        if msg != last:
            print(f"    [{int(time.time()-t0):4d}s] {msg}", flush=True)
            last = msg
        if stt in ("done", "error", "cancelled", "timeout", "interrupted"):
            return d
        time.sleep(4)
    return {"status": "local-timeout"}


def verify(doc_id: str) -> dict:
    """导入后验证：文献池可见性 / 版面块数 / 笔记 / TL;DR / 分类。"""
    out: dict = {"doc_id": doc_id}
    st, d, _t = _get(f"/api/v1/paper?doc_id={urllib.request.quote(doc_id, safe='/')}")
    out["paper_http"] = st
    if st == 200:
        p = d.get("paper") or d
        out["title"] = (p.get("title") or "")[:80]
        out["year"] = p.get("year")
        out["venue"] = (p.get("venue") or "")[:40]
        out["authors_n"] = len(p.get("authors") or [])
        out["tax"] = ((p.get("tax") or {}) or {}).get("topic")
        out["bib"] = bool(p.get("bibkey"))
    st2, lay, _t2 = _get(f"/api/v1/doc/layout?doc_id={urllib.request.quote(doc_id, safe='/')}&page=1")
    if st2 == 200:
        out["blocks_p1"] = len(lay.get("blocks") or [])
        out["pages"] = lay.get("pages")
        out["width"] = lay.get("width")
        out["roles"] = sorted({b.get("role") for b in (lay.get("blocks") or [])})
    st3, n, _t3 = _get(f"/api/v1/notes?doc_id={urllib.request.quote(doc_id, safe='/')}")
    if st3 == 200:
        items = n.get("items") or n.get("notes") or []
        out["notes_n"] = len(items)
        txt = ""
        for it in items[:3]:
            txt += (it.get("text") or it.get("body") or it.get("content") or "") + "\n"
        out["note_has_cjk"] = any("\u4e00" <= c <= "\u9fff" for c in txt)
        out["note_head"] = txt.strip().replace("\n", " ")[:120]
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dups", type=int, default=2, help="已在库的篇数（验重复检测）")
    ap.add_argument("--news", type=int, default=2, help="未入库的篇数（验完整链路）")
    ap.add_argument("--note", default="tldr")
    ap.add_argument("--out", default="data/qa/round39/e2e_import.json")
    a = ap.parse_args(argv)

    import sqlite3
    conn = sqlite3.connect(f"file:{ROOT/'data/index.sqlite'}?mode=ro", uri=True)
    have = {r[0] for r in conn.execute(
        "SELECT arxiv FROM documents WHERE arxiv IS NOT NULL AND arxiv != ''")}
    conn.close()

    pdfs = sorted(glob.glob(str(ROOT / CORPUS)))
    by_ax = {Path(p).stem: Path(p) for p in pdfs}
    # 语料体检：实测 112 篇里 **27 篇是坏的**（下载被截断 / 存成了 HTML 错误页），
    # 直接拿去导入只会得到 "PDF 无法解析"。先用 pypdf 快速筛掉，保证测的是"导入链路"
    # 而不是"坏文件处理"（坏文件的正确处理另有断言，见 --probe-bad）。
    good, bad = {}, []
    try:
        import pypdf
        for ax, p in by_ax.items():
            try:
                if len(pypdf.PdfReader(str(p)).pages) > 0:
                    good[ax] = p
                else:
                    bad.append((ax, "zero-pages"))
            except Exception as e:                             # noqa: BLE001
                bad.append((ax, type(e).__name__))
    except Exception:
        good = by_ax
    print(f"语料体检：{len(by_ax)} 篇，可解析 {len(good)}，坏件 {len(bad)}", flush=True)
    if bad:
        print("  坏件示例：" + ", ".join(f"{a}({w})" for a, w in bad[:6]), flush=True)
    dups = [ax for ax in sorted(good) if ax in have][: a.dups]
    news = [ax for ax in sorted(good) if ax not in have][: a.news]
    picked = [("dup", ax, good[ax]) for ax in dups] + [("new", ax, good[ax]) for ax in news]
    print(f"语料 {len(pdfs)} 篇；本次选 {len(picked)} 篇：", flush=True)
    for kind, ax, p in picked:
        print(f"  [{kind}] {ax}  {p.stat().st_size//1024} KB", flush=True)
    report_bad = bad

    report: dict = {"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "corpus": {"total": len(by_ax), "good": len(good), "bad": bad},
                    "picked": [
        {"kind": k, "arxiv": ax, "path": str(p)} for k, ax, p in picked], "files": []}

    staged: list[str] = []
    ups: list[dict] = []
    for kind, ax, p in picked:
        name, r = upload(p)
        # ⚠ 服务端会把文件改名成 `stem-sha8.pdf`（防同名覆盖），staged 名单必须用
        # **响应里返回的 name**；用原文件名会被 `/import` 判成"文件不存在"。
        real = (r.get("body") or {}).get("name") or name
        print(f"  upload {name} → {real}: http={r['http']} {r['s']}s", flush=True)
        ups.append({"name": name, "staged": real, **r})
        if r["http"] == 200:
            staged.append(real)
    report["uploads"] = ups

    t0 = time.time()
    st, body, dt = _req("/api/v1/import",
                        data=json.dumps({"staged": staged, "domain": "auto",
                                         "note": a.note}).encode(), method="POST")
    print(f"import → http={st} {dt:.1f}s job={body.get('job_id')} deduped={body.get('deduped')}",
          flush=True)
    report["import_start"] = {"http": st, "body": body}
    jid = body.get("job_id")
    if not jid:
        print("!! 没拿到 job_id", body)
        return 2
    job = wait_job(jid)
    report["job"] = {k: job.get(k) for k in
                     ("job_id", "status", "error", "progress_done", "progress_total")}
    res = job.get("result") or {}
    report["job_result"] = res
    print(f"job 终态 = {job.get('status')}  ({time.time()-t0:.0f}s)", flush=True)

    items = (res.get("items") if isinstance(res, dict) else None) or []
    if not items and isinstance(res, dict):
        items = res.get("results") or []
    print(f"结果条目 {len(items)}", flush=True)
    for it in items:
        if not isinstance(it, dict):
            continue
        doc = it.get("doc_id") or ""
        print(f"  · ok={it.get('ok')} partial={it.get('partial')} dup={it.get('duplicate')} "
              f"doc={doc} title={(it.get('title') or '')[:50]} chunks={it.get('chunks')} "
              f"warn={(it.get('warnings') or [])[:2]} err={it.get('error')}", flush=True)
        rep = {"result": it}
        if doc:
            rep["verify"] = verify(doc)
        report["files"].append(rep)

    p = ROOT / a.out
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\n报告 → {p}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
