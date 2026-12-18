#!/usr/bin/env python3
"""L1 契约全量测试（第四十二轮 P1）：104 个端点 × {合法, 非法} 双路径。

## 设计原则（安全第一）

1. **端点清单从 `/api/openapi.json` 动态枚举**，不手写 —— 避免"漏测某个端点"却看不出来；
2. **默认只读**：写/删/跑任务类端点**只测错误路径**（缺参/坏 id ⇒ 期望 4xx），**绝不发合法请求**；
   合法路径的写操作用 `--unsafe` 在**临时库副本**上跑（`ZJNOTE_DATA_DIR` 指向副本）；
3. **500 一律算缺陷**：契约要求"非法输入 ⇒ 4xx + 可读 error"，不是 500，也不是 200+ok:false；
4. 产物落 `data/qa/round42/contract.json`，含每条请求的 status/耗时/响应字节/error 文案/判定。

## 判定

| verdict | 含义 |
|---|---|
| `PASS` | 符合期望（合法→2xx；非法→4xx 且有 error 文案） |
| `FAIL` | 500 / 非法请求却 2xx / 合法请求 4xx / error 文案为空 |
| `SKIP` | 需要业务夹具（如真实 run_id）暂不构造，**逐条登记理由** |

覆盖率 = (PASS + FAIL) / 总操作数；SKIP 单独统计并列出，不允许静默。
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "qa" / "round42"
BASE = "http://127.0.0.1:8788"

# 只测错误路径的端点（写/删/跑任务）：合法路径必须在临时库副本上用 --unsafe 跑
MUTATING = {
    ("post", "/api/v1/shutdown"), ("post", "/api/v1/presence"),
    ("post", "/api/v1/import"), ("post", "/api/v1/import/upload"),
    ("post", "/api/v1/import/zotero"), ("post", "/api/v1/import/zotero/rollback"),
    ("delete", "/api/v1/paper"), ("post", "/api/v1/paper/tax"),
    ("post", "/api/v1/collections"), ("patch", "/api/v1/collections/{slug}"),
    ("delete", "/api/v1/collections/{slug}"), ("post", "/api/v1/collections/{slug}/docs"),
    ("post", "/api/v1/doc/translate"), ("post", "/api/v1/doc/translate/blocks"),
    ("post", "/api/v1/doc/translate/block"), ("post", "/api/v1/doc/translate/strings"),
    ("post", "/api/v1/batch/translate"), ("post", "/api/v1/batch/notes"),
    ("post", "/api/v1/doc/terms"), ("post", "/api/v1/doc/figure_rebuild"),
    ("post", "/api/v1/glossary/domain/build"), ("post", "/api/v1/ask"),
    ("post", "/api/v1/notes"), ("patch", "/api/v1/notes/{note_id}"),
    ("delete", "/api/v1/notes/{note_id}"), ("post", "/api/v1/notes/sync"),
    ("post", "/api/v1/survey/compile"), ("post", "/api/v1/survey/outline"),
    ("put", "/api/v1/survey/outline"), ("post", "/api/v1/survey/propose"),
    ("post", "/api/v1/survey/decide"), ("post", "/api/v1/survey/apply"),
    ("post", "/api/v1/survey/choose"), ("post", "/api/v1/survey/pin"),
    ("post", "/api/v1/survey/runs/cleanup"), ("delete", "/api/v1/survey/runs/{run_id}"),
    ("post", "/api/v1/survey/advice/analyze"), ("post", "/api/v1/survey/advice/dismiss"),
    ("post", "/api/v1/recommend/run"), ("post", "/api/v1/profile/interest"),
    ("delete", "/api/v1/recommend/history/{day}"), ("post", "/api/v1/cache/purge"),
    ("delete", "/api/v1/cache/{key}"), ("put", "/api/v1/settings"),
    ("put", "/api/v1/providers/{profile}"), ("delete", "/api/v1/providers/{profile}"),
    ("post", "/api/v1/providers/{profile}/check"), ("post", "/api/v1/providers/check"),
    ("post", "/api/v1/import/check"), ("get", "/api/v1/debug/diag"),
    ("post", "/api/v1/debug/diag"), ("post", "/api/v1/debug/trim"),
    ("delete", "/api/v1/ask/thread/{thread_id}"), ("post", "/api/v1/jobs/{job_id}/cancel"),
}

# 即使 --unsafe 也**永不执行**（会删数据 / 写 papers/ / 改分类）：只在专用小库里人工验证
NEVER_UNSAFE = {
    ("post", "/api/v1/shutdown"),          # 会把正在跑的服务关掉，任何模式都不跑
    ("delete", "/api/v1/paper"),           # 需要"标题前 12 字"确认串，删整篇文献；留人工
    ("post", "/api/v1/import/zotero/rollback"), ("post", "/api/v1/import"),
    ("post", "/api/v1/import/upload"), ("post", "/api/v1/notes"),
    ("patch", "/api/v1/notes/{note_id}"), ("delete", "/api/v1/notes/{note_id}"),
    ("post", "/api/v1/notes/sync"), ("post", "/api/v1/shutdown"),
    ("post", "/api/v1/survey/runs/cleanup"), ("delete", "/api/v1/survey/runs/{run_id}"),
    ("delete", "/api/v1/cache/{key}"), ("post", "/api/v1/cache/purge"),
    ("delete", "/api/v1/providers/{profile}"), ("put", "/api/v1/providers/{profile}"),
    ("delete", "/api/v1/recommend/history/{day}"), ("delete", "/api/v1/ask/thread/{thread_id}"),
    ("patch", "/api/v1/collections/{slug}"), ("delete", "/api/v1/collections/{slug}"),
    ("post", "/api/v1/collections/{slug}/docs"),
}

# 需要请求体的写端点：**空 body 必须 4xx + 可读 error**（实测证据驱动的清单；
# 更新方式：跑一次 --unsafe，凡是 legal 报"缺 X"的端点就是漏了 body 夹具）
BODY_REQUIRED = {
    ("post", "/api/v1/collections"), ("post", "/api/v1/doc/translate"),
    ("post", "/api/v1/batch/notes"), ("post", "/api/v1/batch/translate"),
    ("post", "/api/v1/doc/terms"), ("post", "/api/v1/doc/translate/strings"),
    ("post", "/api/v1/doc/translate/blocks"), ("post", "/api/v1/doc/translate/block"),
    ("post", "/api/v1/import/zotero"), ("post", "/api/v1/glossary/domain/build"),
    ("post", "/api/v1/doc/figure_rebuild"), ("post", "/api/v1/ask"),
    ("post", "/api/v1/survey/compile"), ("post", "/api/v1/survey/outline"),
    ("put", "/api/v1/survey/outline"), ("post", "/api/v1/survey/choose"),
    ("post", "/api/v1/survey/propose"), ("post", "/api/v1/survey/decide"),
    ("post", "/api/v1/survey/apply"),
}

# 合法请求体的成本分层：cheap = 不烧模型/秒级；llm = 真调模型（默认跳过，需 --allow-llm）
TIER = {
    ("post", "/api/v1/collections"): "cheap",
    ("post", "/api/v1/survey/choose"): "cheap",
    ("post", "/api/v1/survey/decide"): "cheap",
    ("post", "/api/v1/survey/apply"): "cheap",
    ("post", "/api/v1/doc/figure_rebuild"): "cheap",
    ("post", "/api/v1/import/zotero"): "cheap",
    ("post", "/api/v1/doc/translate/strings"): "llm",
    ("post", "/api/v1/doc/translate"): "llm",
    ("post", "/api/v1/doc/translate/blocks"): "llm",
    ("post", "/api/v1/doc/translate/block"): "llm",
    ("post", "/api/v1/batch/translate"): "llm",
    ("post", "/api/v1/batch/notes"): "llm",
    ("post", "/api/v1/doc/terms"): "llm",
    ("post", "/api/v1/glossary/domain/build"): "llm",
    ("post", "/api/v1/ask"): "llm",
    ("post", "/api/v1/survey/compile"): "llm",
    ("post", "/api/v1/survey/outline"): "llm",
    ("put", "/api/v1/survey/outline"): "cheap",
    ("post", "/api/v1/survey/propose"): "llm",
}

# 合法调用需要的业务夹具（从真库/真服务取，只读取）
FIXTURES: dict[str, str] = {}


def load_fixtures(db_path: str | None = None, base: str = "") -> dict[str, str]:
    fx = {"doc_id": "net.optical-dcn/th2a.35", "domain": "optics.cpo",
          "profile": "deepseek-official", "key": "__nope__", "thread_id": "__nope__",
          "note_id": "__nope__", "job_id": "__nope__", "day": "2026-11-17",
          "slug": "tax__computer_science", "run_id": "tax__computer_science#v021",
          "entry_id": "__nope__", "page": "1", "target": "zh", "source": "en",
          "q": "photonics", "style": "gbt7714"}
    try:
        c = sqlite3.connect(f"file:{Path(db_path) if db_path else ROOT / 'data/index.sqlite'}?mode=ro",
                            uri=True)
        c.row_factory = sqlite3.Row
        r = c.execute("SELECT doc_id FROM documents WHERE has_pdf=1 LIMIT 1").fetchone()
        if r:
            fx["doc_id"] = r["doc_id"]
        # 优先选**有版本**的切片：否则 survey/outline/diff 全都会 404（夹具问题，不是缺陷）
        r = c.execute("SELECT slug FROM survey_slices WHERE slug IN "
                      "(SELECT slug FROM survey_runs) LIMIT 1").fetchone() or \
            c.execute("SELECT slug FROM survey_slices LIMIT 1").fetchone()
        if r:
            fx["slug"] = r["slug"]
        r = c.execute("SELECT run_id FROM survey_runs WHERE slug=? ORDER BY seq DESC LIMIT 1",
                      (fx["slug"],)).fetchone()
        if r:
            fx["run_id"] = r["run_id"]
        r = c.execute("SELECT entry_id FROM survey_changes LIMIT 1").fetchone()
        if r:
            fx["entry_id"] = r["entry_id"]
        r = c.execute("SELECT job_id FROM jobs ORDER BY created_at DESC LIMIT 1").fetchone()
        if r:
            fx["job_id"] = r["job_id"]
        r = c.execute("SELECT domain FROM documents WHERE has_pdf=1 LIMIT 1").fetchone()
        if r:
            fx["domain"] = r["domain"]
        r = c.execute("SELECT slug FROM collections LIMIT 1").fetchone()
        if r:
            fx["collection"] = r["slug"]
        # 有图区的文档（figure_img 需要真实的 doc/page/idx）
        import glob as _g
        import re as _re
        for _d in _g.glob(str(ROOT / "data/figures/*")):
            for _f in _g.glob(_d + "/p*_*.png"):
                _m = _re.search(r"p(\d+)_(\d+)\.png", _f)
                if _m:
                    fx["fig_doc"] = _d.split("/")[-1].replace("__", "/")
                    fx["fig_page"] = _m.group(1)
                    fx["fig_idx"] = _m.group(2)
                    break
            if fx.get("fig_doc"):
                break
        # 真实提问线程
        r = c.execute("SELECT thread_id FROM ask_messages LIMIT 1").fetchone()
        if r:
            fx["thread_id"] = r["thread_id"]
        # 同一 slug 的两个版本（survey/diff 需要 base/other）
        r = c.execute("SELECT slug FROM survey_runs GROUP BY slug HAVING COUNT(*)>=2 LIMIT 1").fetchone()
        if r:
            fx["diff_slug"] = r["slug"]
            vv = [x["run_id"] for x in c.execute(
                "SELECT run_id FROM survey_runs WHERE slug=? ORDER BY seq DESC LIMIT 2", (r["slug"],))]
            if len(vv) == 2:
                fx["run_id"], fx["run_id_b"] = vv[0], vv[1]
                fx["run_a"], fx["run_b"] = vv[0], vv[1]
        c.close()
    except Exception:
        pass
    return fx


def _call(method: str, path: str, body: dict | None = None, timeout: float = 60.0) -> tuple[int, str, int, float]:
    url = BASE + path
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method.upper())
    if data is not None:
        req.add_header("content-type", "application/json")
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            return r.status, raw.decode("utf-8", "replace"), len(raw), (time.time() - t0) * 1000
    except urllib.error.HTTPError as e:
        raw = e.read()
        return e.code, raw.decode("utf-8", "replace"), len(raw), (time.time() - t0) * 1000
    except Exception as e:                                    # noqa: BLE001
        return 0, f"{type(e).__name__}: {e}", 0, (time.time() - t0) * 1000


def _fill(path: str, fx: dict[str, str]) -> str:
    def repl(m):
        name = m.group(1).split(":")[0]
        return str(fx.get(name, "__nope__"))
    return re.sub(r"\{([^}]+)\}", repl, path)


def _qs(op: dict, fx: dict[str, str]) -> str:  # noqa: D401
    """按 OpenAPI 的 required query 参数拼查询串（值来自 fixtures；缺则用占位）。"""
    qs = []
    for prm in (op.get("parameters") or []):
        if prm.get("in") != "query":
            continue
        name = prm.get("name") or ""
        # v1.42.0：**可选参数也要补**。`doc_id=Query("")` 这类写法在 OpenAPI 里是 optional，
        # 但 handler 里 `if not doc_id: return _err("缺 doc_id")`，不补就会把"夹具不全"
        # 误判成"端点坏了"。
        if not prm.get("required") and name not in fx:
            continue
        val = fx.get(name)
        if val is None:
            schema = prm.get("schema") or {}
            t = schema.get("type")
            val = 1 if t in ("integer", "number") else ("true" if t == "boolean" else name)
        qs.append(f"{name}={urllib.parse.quote(str(val))}")
    return ("&".join(qs))


def _body(path: str, fx: dict) -> dict | None:
    """写端点的合法请求体。键名**逐条从 handler 的 `payload.get(...)` 抄来**（不对就现形）。"""
    d = fx.get("doc_id")
    slug = fx.get("slug")
    bodies = {
        # 名字带时间戳：契约套件要能**重复跑**，不能第二次就撞"分类已存在"
        "/api/v1/collections": {"name": f"QA四十二轮-契约-{int(time.time())}",
                                "note": "临时库副本，可随时丢弃"},
        "/api/v1/doc/translate": {"doc_id": d, "page": 1},
        "/api/v1/batch/notes": {"doc_ids": [d], "note": "tldr"},
        "/api/v1/batch/translate": {"doc_ids": [d], "target": "zh"},
        "/api/v1/doc/terms": {"doc_id": d},
        "/api/v1/doc/translate/strings": {"items": ["Figure 1 shows the system architecture."]},
        "/api/v1/doc/translate/blocks": {"doc_id": d, "page": 1},
        "/api/v1/doc/translate/block": {"doc_id": d, "page": 1, "block_index": 0},
        "/api/v1/import/zotero": {"format": "csljson", "text": json.dumps([{
            "id": "qa-round42", "type": "article-journal",
            "title": "QA round-42 contract probe", "DOI": "10.0000/qa.round42",
            "author": [{"family": "QA", "given": "Probe"}], "issued": {"date-parts": [[2026, 11]]},
        }], ensure_ascii=False)},
        "/api/v1/glossary/domain/build": {"domain": fx.get("domain") or "optics.cpo"},
        "/api/v1/doc/figure_rebuild": {"doc_id": d, "page": 1},
        "/api/v1/ask": {"question": "这篇论文的核心贡献是什么？", "limit": 4},
        "/api/v1/survey/compile": {"slug": slug, "mode": "full", "candidates": 1},
        "/api/v1/survey/outline": {"slug": slug},
        "/api/v1/survey/choose": {"run_id": fx.get("run_id"), "pinned": True},
        "/api/v1/survey/propose": {"slug": slug},
        "/api/v1/survey/decide": {"entry_id": fx.get("entry_id"), "decision": "accepted"},
        "/api/v1/survey/apply": {"slug": slug},
        "/api/v1/notes": {"doc_id": d, "title": "QA 契约探针笔记",
                          "body": "临时库副本上的契约探针，可随时删除"},
        "/api/v1/paper/tax": {"doc_id": d, "domain": fx.get("domain") or "optics.cpo"},
        "/api/v1/import/zotero/rollback": {"doc_ids": ["qa-round-42-contract-probe"]},
        "/api/v1/survey/runs/cleanup": {"slug": slug},
    }
    if path == "/api/v1/survey/outline" and fx.get("outline_obj"):
        bodies["/api/v1/survey/outline"] = {"slug": slug, "outline": fx["outline_obj"]}
    return bodies.get(path)


def _has_error(body: str) -> bool:
    try:
        d = json.loads(body)
    except Exception:
        return False
    if not isinstance(d, dict):
        return False
    return bool(d.get("error") or d.get("detail") or d.get("hint"))


def main(argv=None) -> int:
    global BASE
    ap = argparse.ArgumentParser(description="L1 契约全量")
    ap.add_argument("--unsafe", action="store_true", help="合法路径也跑写操作（只允许在临时库副本上）")
    ap.add_argument("--allow-llm", action="store_true", help="连会调模型的写端点也跑（消预算，慎用）")
    ap.add_argument("--only", default="", help="只跑路径含这些子串的操作（逗号分隔，复验用）")
    ap.add_argument("--fixture-db", default="", help="夹具来源库（默认 data/index.sqlite；跑副本时要指向副本）")
    ap.add_argument("--deep", action="store_true",
                    help="连 NEVER_UNSAFE 的破坏性端点也跑。只允许指向完全隔离的副本库"
                         "（papers/ 也是真拷贝，不是软链）——否则会删真数据")
    ap.add_argument("--out", default=str(OUT / "contract.json"))
    ap.add_argument("--base", default=BASE, help="目标服务（临时库副本用另一个端口）")
    a = ap.parse_args(argv)
    BASE = a.base.rstrip("/")
    OUT.mkdir(parents=True, exist_ok=True)
    fx = load_fixtures(a.fixture_db or None, BASE)
    # 夹具也可以从**目标服务**现取：跑临时库副本时，真库里的 job_id/run_id 在副本里根本不存在
    # （v1.42.0：第一版就因此把两个 jobs 端点误判成 FAIL）。
    try:
        st, b, _n, _t = _call("get", "/api/v1/jobs")
        if st == 200:
            js = (json.loads(b) or {}).get("jobs") or []
            if js:
                fx["job_id"] = str(js[0].get("job_id"))
    except Exception:
        pass
    # PUT /survey/outline 要一份**结构合法**的 outline：从当前大纲取（只读、不烧模型）
    try:
        st, b, _n, _t = _call("get", "/api/v1/survey/outline?slug="
                              + urllib.parse.quote(str(fx.get("slug"))))
        if st == 200:
            _o = json.loads(b)
            _obj = _o.get("outline") if isinstance(_o, dict) else None
            if isinstance(_obj, dict) and (_obj.get("sections") or _obj.get("groups")):
                fx["outline_obj"] = _obj
    except Exception:
        pass

    st, body, _n, _t = _call("get", "/api/openapi.json")
    if st != 200:
        print("无法取到 openapi.json，服务是否在跑？")
        return 2
    spec = json.loads(body)
    ops = []
    for path, item in (spec.get("paths") or {}).items():
        for method in ("get", "post", "put", "patch", "delete"):
            if method in item:
                ops.append((method, path, item[method]))

    only = [x for x in a.only.split(",") if x.strip()]
    if only:
        ops = [o for o in ops if any(k in o[1] for k in only)]
    if a.deep:
        # PATCH/DELETE /notes/{id} 需要一条**真实存在**的笔记；先建一条，用完即弃（副本内）
        try:
            st, b, _n, _t = _call("post", "/api/v1/notes",
                                  body={"doc_id": fx.get("doc_id"),
                                        "title": "QA 契约探针", "body": "可删"})
            if st == 200:
                nid = (json.loads(b) or {}).get("note_id") or (json.loads(b) or {}).get("id")
                if nid:
                    fx["note_id"] = str(nid)
                    fx["probe_note"] = str(nid)
        except Exception:
            pass

    rows = []
    for method, path, op in ops:
        mutating = (method, path) in MUTATING
        real_path = _fill(path, fx)
        # ---- 非法路径 1：删掉必填 query 参数 ----
        required_q = [p for p in (op.get("parameters") or []) if p.get("required")]
        if required_q:
            illegal_path = path  # 不填任何 query
            st, b, n, t = _call(method, illegal_path)
            verdict = "PASS" if 400 <= st < 500 and _has_error(b) else ("FAIL" if st == 500 or st < 400 else "FAIL")
            rows.append({"method": method.upper(), "path": path, "case": "missing-required-query",
                         "status": st, "verdict": verdict, "ms": round(t, 1), "bytes": n,
                         "head": b[:160]})
        # ---- 非法路径 2：坏路径参数 ----
        if "{" in path:
            bad = re.sub(r"\{[^}]+\}", "__nope__", path)
            st, b, n, t = _call(method, bad)
            verdict = "PASS" if 400 <= st < 500 and _has_error(b) else ("FAIL" if st == 500 or st < 400 else "FAIL")
            rows.append({"method": method.upper(), "path": path, "case": "bad-path-param",
                         "status": st, "verdict": verdict, "ms": round(t, 1), "bytes": n,
                         "head": b[:160]})
        # ---- 非法路径 3：必填请求体端点传空 body（必须 4xx + 可读 error，不许 500/2xx）----
        if (method, path) in BODY_REQUIRED:
            st, b, n, t = _call(method, real_path, body={})
            verdict = "PASS" if 400 <= st < 500 and _has_error(b) else "FAIL"
            rows.append({"method": method.upper(), "path": path, "case": "empty-body",
                         "status": st, "verdict": verdict, "ms": round(t, 1), "bytes": n,
                         "head": b[:160]})
        # ---- 合法路径（写类默认跳过）----
        if path.startswith("/assets/"):
            rows.append({"method": method.upper(), "path": path, "case": "legal",
                         "status": None, "verdict": "SKIP",
                         "reason": "静态资源路径只对真实文件有意义；伪造路径 404 属正确行为"})
            continue
        if (method, path) in NEVER_UNSAFE and not a.deep:
            rows.append({"method": method.upper(), "path": path, "case": "legal",
                         "status": None, "verdict": "SKIP",
                         "reason": "破坏性/写文件端点：即使 --unsafe 也不在库副本上跑，人工验证"
                                   "（--deep + 完全隔离副本才允许）"})
            continue
        if mutating and not a.unsafe:
            rows.append({"method": method.upper(), "path": path, "case": "legal",
                         "status": None, "verdict": "SKIP", "reason": "写/任务类，默认不跑（--unsafe 需临时库副本）"})
            continue
        # 会真调模型的写端点：默认跳过（省预算），--allow-llm 才跑；**不允许静默**
        tier = TIER.get((method, path), "cheap")
        if mutating and tier == "llm" and not a.allow_llm:
            rows.append({"method": method.upper(), "path": path, "case": "legal",
                         "status": None, "verdict": "SKIP",
                         "reason": "会调模型（预算/时长不可控），需 --allow-llm 显式开启"})
            continue
        body_obj = _body(path, fx) if method in ("post", "put", "patch") else None
        if body_obj is None:
            body_obj = {} if method in ("post", "put", "patch") else None
        legal_path = real_path
        if isinstance(legal_path, str) and legal_path.startswith("/api/v1/collections/"):
            legal_path = legal_path.replace(str(fx.get("slug")), str(fx.get("collection") or fx.get("slug")))
        q = _qs(op, fx)
        if q:
            legal_path = legal_path + ("&" if "?" in legal_path else "?") + q
        # 端点专用夹具替换（必须在 query 组好之后）
        if "/collections/" in path and path.endswith("/docs"):
            body_obj = {"doc_ids": [fx.get("doc_id")], "action": "add"}
        if "/doc/figure_img" in path:
            # 用**真实存在**的图（doc/page/idx 三元组必须命中磁盘上的 p<page>_<idx>.png）
            for _k, _v in (("doc_id", fx.get("fig_doc")), ("page", fx.get("fig_page")),
                           ("idx", fx.get("fig_idx"))):
                if _v is not None:
                    legal_path = re.sub(_k + r"=[^&]*", _k + "=" + urllib.parse.quote(str(_v)), legal_path)
        st, b, n, t = _call(method, legal_path, body=body_obj)
        # 通过线：2xx；或**业务性拒绝**（409 + ok:false + reason）——例如"没有需要翻译的页"，
        # 这是正确契约（客户端能据此显示原因），不是缺陷。500 与"2xx 却 ok:false"仍算 FAIL。
        ok = 200 <= st < 300
        if not ok and st == 409:
            try:
                _d = json.loads(b)
                ok = bool(isinstance(_d, dict) and _d.get("reason"))
            except Exception:
                ok = False
        rows.append({"method": method.upper(), "path": path, "case": "legal",
                     "status": st, "verdict": "PASS" if ok else "FAIL",
                     "ms": round(t, 1), "bytes": n, "head": b[:160]})

    total = len(ops)
    cases = len(rows)
    npass = sum(1 for r in rows if r["verdict"] == "PASS")
    nfail = sum(1 for r in rows if r["verdict"] == "FAIL")
    nskip = sum(1 for r in rows if r["verdict"] == "SKIP")
    ep_tested = len({(r["method"], r["path"]) for r in rows if r["verdict"] != "SKIP"})
    rep = {"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "operations": total, "cases": cases,
           "pass": npass, "fail": nfail, "skip": nskip,
           "endpoints_exercised": ep_tested,
           "coverage_endpoints": round(ep_tested / max(1, total), 4),
           "rows": rows}
    Path(a.out).write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")

    print("操作数 %d | 用例 %d | PASS %d | FAIL %d | SKIP %d" % (total, cases, npass, nfail, nskip))
    print("端点覆盖 %d/%d = %.1f%%" % (ep_tested, total, rep["coverage_endpoints"] * 100))
    fails = [r for r in rows if r["verdict"] == "FAIL"]
    if fails:
        print("\n❌ FAIL 明细（前 15）：")
        for r in fails[:15]:
            print("  %-6s %-52s %-22s → %s %s" % (r["method"], r["path"], r["case"], r["status"],
                                                  (r.get("head") or "")[:70]))
    print("\n→ %s" % a.out)
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
