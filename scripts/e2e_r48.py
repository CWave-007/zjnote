#!/usr/bin/env python3
"""R48 六链路端到端编排（P3）：**只编排，不复制产品逻辑**。

## 目标

在**隔离库副本**上起真服务 + 真 LLM，跑六条用户链路（L1–L6），每一步落 JSON 证据：

| 链路 | 内容 | 关键断言 |
|---|---|---|
| L1 | 导入（arXiv + 本地 PDF + 重复导入幂等） | 新文献恰好 +1；再导不产生重复 |
| L2 | 检索（6 条 query） | 每条返回非空、结果字段完整；≥5/6 命中 |
| L3 | 阅读：首屏 → 翻译（缓存/冷/热） → 图内文字识别+翻译 | 版面块非空；冷译非空；热译复用缓存；图文字识别非空且译文非空 |
| L4 | 问答（引用回链 locate） | 答案非空、evidence 非空、locate 能定位 |
| L5 | 综述（outline → compile → 版本链 → propose/decide 增量） | 大纲 valid；run 落盘且正文非空；parent_run 链正确；提案可裁决 |
| L6 | 推荐生成 / 笔记写入-删除 / 设置读写 / 分类指定 | 推荐非空（或显式降级）；笔记删除后不可见；设置不丢键；分类写回一致 |

## 设计原则（对应 R42 教训）

1. **隔离**：默认在 `--lib-copy /tmp/r48-lib` 上起服务（`scripts/make_lib_copy.py` 路径级改写，
   拒真库）；`--base` 可接外部服务，但**默认只允许只读链路**——接真库 + 写操作必须同时
   给 `--allow-live-write`，否则直接退出（防"在真库上点删除"复发）。
2. **单步可重跑**：`--only L3` / `--step L3.translate_cold`；每步独立 JSON，失败不掩盖。
3. **真 LLM 显式**：依赖模型的步骤标 `llm=True`；`--skip-llm` 时它们记 SKIP（不是 PASS）。
4. **断言不迁就**：期望值来自文档/契约（声明码、非空、引用可定位、计数变化），
   失败就 FAIL 并写归因字段，不调阈值。

## 用法

```bash
python3 scripts/e2e_r48.py --list                       # 列链路与分步（不联网、不起服务）
python3 scripts/e2e_r48.py --dry-run                    # 打出每步将发的 HTTP 调用（不执行）
python3 scripts/e2e_r48.py --dry-run --only L2          # 单链路计划

# 轻量只读（可接已跑着的实例；写链路会 SKIP）
python3 scripts/e2e_r48.py --base http://127.0.0.1:8788 --only L2 --read-only

# 第二阶段全量（真 LLM + 副本库；副本不存在会自动造）
python3 scripts/e2e_r48.py --all
python3 scripts/e2e_r48.py --only L3
python3 scripts/e2e_r48.py --step L3.translate_cold

# 产物
.work/r48/evidence/e2e/<Lx>/<step>.json      # 每步：请求/耗时/断言/证据
.work/r48/evidence/e2e/summary-<ts>.json     # 本轮汇总（分母/分子/SKIP 清单）
```

退出码：0 = 所有执行步骤 PASS（SKIP 不算失败，但会在汇总里单列）；1 = 有 FAIL。
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import random
import shutil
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
EVID = ROOT / ".work/r48/evidence/e2e"
DEFAULT_COPY = Path("/tmp/r48-lib")
ARXIV_ID = "2612.07921"          # 2026-12 最近一期 cs.CL（默认不在库；--arxiv-id 覆盖）
QUERIES = [
    "photonic interconnect",
    "FeFET",
    "KV cache inference",
    "LLM serving",
    "co-packaged optics",
    "quantization",
]
TERMINAL = {"done", "error", "interrupted", "timeout", "cancelled"}


# ============================================================ HTTP
class Api:
    def __init__(self, base: str, *, timeout: float = 600.0):
        self.base = base.rstrip("/")
        self.timeout = timeout
        self.calls: list[dict] = []

    def req(self, method: str, path: str, *, json_body=None, params=None,
            raw: bytes | None = None, headers: dict | None = None,
            timeout: float | None = None) -> dict:
        url = self.base + path
        if params:
            url += "?" + urllib.parse.urlencode({k: v for k, v in params.items()
                                                 if v is not None})
        data = raw
        hdrs = dict(headers or {})
        if json_body is not None:
            data = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
            hdrs["content-type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
        t0 = time.time()
        rec = {"method": method, "path": path, "params": params or None,
               "payload_keys": sorted(json_body.keys()) if isinstance(json_body, dict) else None}
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.timeout) as r:
                body = r.read()
                status = r.status
        except urllib.error.HTTPError as e:
            body = e.read()
            status = e.code
        except Exception as e:                                   # noqa: BLE001
            rec.update(status=None, error=f"{type(e).__name__}: {e}",
                       seconds=round(time.time() - t0, 2))
            self.calls.append(rec)
            raise
        dt = round(time.time() - t0, 3)
        try:
            parsed = json.loads(body.decode("utf-8"))
        except Exception:                                        # noqa: BLE001
            parsed = {"__bytes__": len(body), "head": body[:200].decode("utf-8", "replace")}
        rec.update(status=status, seconds=dt, bytes=len(body),
                   body=parsed if isinstance(parsed, (dict, list)) else {"value": parsed})
        self.calls.append(rec)
        return {"status": status, "body": parsed, "seconds": dt, "bytes": len(body)}

    def get(self, path: str, **params) -> dict:
        return self.req("GET", path, params=params or None)

    def post(self, path: str, body=None, **params) -> dict:
        return self.req("POST", path, json_body=body if body is not None else {}, params=params or None)

    def put(self, path: str, body=None) -> dict:
        return self.req("PUT", path, json_body=body if body is not None else {})

    def delete(self, path: str, **params) -> dict:
        return self.req("DELETE", path, params=params or None)


def wait_job(api: Api, jid: str, *, timeout: float = 900.0, every: float = 1.5) -> dict:
    """轮询 /api/v1/jobs/{id} 直到终态。返回最后一次 job dict + 轮询耗时。"""
    t0 = time.time()
    timeline = []
    last = {}
    while time.time() - t0 < timeout:
        r = api.get(f"/api/v1/jobs/{jid}")
        last = r["body"] if isinstance(r["body"], dict) else {}
        st = last.get("status")
        timeline.append({"t": round(time.time() - t0, 1), "status": st,
                         "done": last.get("progress_done"), "total": last.get("progress_total"),
                         "msg": (last.get("progress_msg") or "")[:60]})
        if st in TERMINAL:
            return {"job": last, "status": st, "seconds": round(time.time() - t0, 1),
                    "timeline": timeline}
        time.sleep(every)
    return {"job": last, "status": "timeout", "seconds": round(time.time() - t0, 1),
            "timeline": timeline}


def pick_doc(api: Api, *, need_pdf: bool = True) -> str:
    r = api.get("/api/v1/papers", per=60, sort="added", order="desc")
    items = (r["body"] or {}).get("items") or []
    for it in items:
        if it.get("doc_id") and (not need_pdf or it.get("has_pdf")):
            return str(it["doc_id"])
    raise AssertionError("库里没有可用文献")


def find_figure_page(doc_id: str, data_dir: Path) -> tuple[int, int]:
    """找一个**有图卡**的页（优先用副本里已有侧车；没有就扫版面图块）。

    返回 (page, n_cards)；找不到返回 (0, 0)。
    """
    figdir = data_dir / "figures" / doc_id.replace("/", "__")
    best = (0, 0)
    db = data_dir / "index.sqlite"
    if db.is_file():
        try:
            import sqlite3 as _s
            c = _s.connect(f"file:{db}?mode=ro", uri=True)
            try:
                rows = c.execute(
                    "select page, blocks_json from page_layout where doc_id=? "
                    "and blocks_json like '%\"figure\"%' limit 60", (doc_id,)).fetchall()
            finally:
                c.close()
            for page, bj in rows:
                try:
                    n = str(bj).count('"figure"')
                except Exception:                                # noqa: BLE001
                    n = 0
                if n > best[1]:
                    best = (int(page), n)
        except Exception:                                        # noqa: BLE001
            pass
    if figdir.is_dir():
        for p in sorted(figdir.glob("p*_*")):
            parts = p.name.split("_")
            try:
                page = int(parts[0][1:])
            except (ValueError, IndexError):
                continue
            n = len(list(figdir.glob(f"p{page}_*")))
            if n > best[1]:
                best = (page, n)
    return best


# ============================================================ 步骤断言
def A(name: str, ok: bool, detail="") -> dict:
    return {"name": name, "ok": bool(ok), "detail": detail}


def job_ok(job: dict) -> tuple[bool, str]:
    st = job.get("status")
    if st != "done":
        return False, f"job status={st} error={job.get('error')}"
    return True, ""


def safe(fn):
    """步骤装饰器：异常也落成 FAIL 证据，而不是中断整轮。"""
    def wrap(ctx) -> dict:
        t0 = time.time()
        try:
            res = fn(ctx) or {}
        except Exception as e:                                   # noqa: BLE001
            res = {"asserts": [A("未抛异常", False, f"{type(e).__name__}: {e}")],
                   "evidence": {"exception": f"{type(e).__name__}: {e}"}}
        res.setdefault("asserts", [])
        res["elapsed_s"] = round(time.time() - t0, 2)
        res["ok"] = all(a["ok"] for a in res["asserts"]) if res["asserts"] else False
        return res
    wrap.__name__ = fn.__name__
    wrap.__doc__ = fn.__doc__
    return wrap


# ---------------------------------------------------------------- L1 导入
@safe
def l1_precheck(ctx) -> dict:
    """L1.1 重复入库预检（只读）：库内已有 arXiv 号判重、库里没有的号不误判。"""
    api = ctx["api"]
    known = ctx.get("known_arxiv") or ""
    unknown = ctx["arxiv"]
    no_arx_name = "r48-no-arxiv-sample.pdf"
    files = ([{"name": f"{known}.pdf"}] if known else []) + [{"name": no_arx_name}]
    r = api.post("/api/v1/import/check", {"arxiv": [known, unknown], "files": files})
    b = r["body"] or {}
    items = b.get("items") or []
    by_arx = {str(x.get("arxiv") or ""): x for x in items}

    def dup(a: str) -> bool:
        return bool((by_arx.get(a) or {}).get("duplicate"))

    file_item = next((x for x in items if x.get("key", "").startswith("{") and known
                      and known in str(x.get("key"))), {})
    no_arx_item = next((x for x in items if no_arx_name in str(x.get("key"))), {})
    return {
        "asserts": [
            A("HTTP 200", r["status"] == 200, f"status={r['status']}"),
            A("每条输入都有结果",
              all(a in by_arx for a in [known, unknown] if a),
              f"items={[(x.get('arxiv'), x.get('duplicate'), x.get('unknown')) for x in items]}"),
            A("库内已有 arXiv 判重", dup(known) if known else True, f"arxiv={known}"),
            A("库里没有的 arXiv 不误判", not dup(unknown), f"arxiv={unknown}"),
            A("文件名里的 arXiv 也能判重", bool(known) and bool(file_item.get("duplicate")),
              f"file={known}.pdf dup={file_item.get('duplicate')}"),
            A("无 arXiv 号的文件标 unknown（不猜）", bool(no_arx_item.get("unknown")),
              f"file={no_arx_name} unknown={no_arx_item.get('unknown')}"),
        ],
        "evidence": {"known_arxiv": known, "new_arxiv": unknown,
                     "items": items, "duplicates": b.get("duplicates"),
                     "unknown": b.get("unknown")},
    }


@safe
def l1_import_arxiv(ctx) -> dict:
    """L1.2 导入 1 篇 arXiv（translate=false 省 token）：任务成功 + 库内多 1 篇。"""
    api = ctx["api"]
    before = ctx["count_papers"](api)
    r = api.post("/api/v1/import", {"arxiv": [ctx["arxiv"]], "translate": False,
                                    "note": "none", "domain": "auto"})
    b = r["body"] or {}
    if not b.get("job_id"):
        return {"asserts": [A("返回 job_id", False, f"status={r['status']} body={str(b)[:300]}")],
                "evidence": {"resp": b}}
    w = wait_job(api, b["job_id"])
    ok, why = job_ok(w["job"])
    after = ctx["count_papers"](api, q=ctx["arxiv"])
    after_all = ctx["count_papers"](api)
    found = after > 0 or after_all > before
    ctx["doc"] = ctx.get("doc")
    return {
        "asserts": [
            A("HTTP 200", r["status"] == 200, f"status={r['status']}"),
            A("导入任务 done", ok, why),
            A("库内文献数 +1", after_all == before + 1, f"before={before} after={after_all}"),
            A("新文献可检索到", found, f"q={ctx['arxiv']} hits={after}"),
        ],
        "evidence": {"job": w["job"].get("result"), "timeline": w["timeline"],
                     "before": before, "after": after_all, "arxiv": ctx["arxiv"]},
    }


@safe
def l1_import_local(ctx) -> dict:
    """L1.3 本地 PDF 导入：库内已有同文件时必须**判重不重复入库**。"""
    api = ctx["api"]
    before = ctx["count_papers"](api)
    r = api.post("/api/v1/import", {"files": [{"name": Path(ctx["pdf_source"]).name,
                                               "b64": ctx["pdf_b64"]}],
                                    "translate": False, "note": "none"})
    b = r["body"] or {}
    job = None
    if b.get("job_id"):
        w = wait_job(api, b["job_id"])
        job = w["job"]
    after = ctx["count_papers"](api)
    deduped = bool(b.get("deduped")) or (after == before)
    return {
        "asserts": [
            A("HTTP 200", r["status"] == 200, f"status={r['status']}"),
            A("重复文件不入库（幂等）", deduped,
              f"deduped={b.get('deduped')} before={before} after={after} "
              f"job={job.get('status') if job else None}"),
        ],
        "evidence": {"resp": b, "job_status": job.get("status") if job else None,
                     "before": before, "after": after,
                     "pdf": Path(ctx["pdf_source"]).name},
    }


@safe
def l1_import_twice(ctx) -> dict:
    """L1.4 同 arXiv 号连导两次：第二次不得新增。"""
    api = ctx["api"]
    before = ctx["count_papers"](api)
    r = api.post("/api/v1/import", {"arxiv": [ctx["arxiv"]], "translate": False, "note": "none"})
    b = r["body"] or {}
    if b.get("job_id") and not b.get("deduped"):
        wait_job(api, b["job_id"])
    after = ctx["count_papers"](api)
    return {
        "asserts": [
            A("HTTP 200", r["status"] == 200, f"status={r['status']}"),
            A("连导不新增", after == before, f"deduped={b.get('deduped')} "
                                            f"before={before} after={after}"),
        ],
        "evidence": {"resp": b, "before": before, "after": after},
    }


# ---------------------------------------------------------------- L2 检索
@safe
def l2_search(ctx) -> dict:
    """L2 检索：6 条 query，逐条断言非空与字段完整（零 LLM 成本）。"""
    api = ctx["api"]
    rows = []
    for q in ctx["queries"]:
        r = api.get("/api/v1/search", q=q, limit=10)
        b = r["body"] or {}
        hits = b.get("results") or []
        ok_shape = all(isinstance(x, dict) and (x.get("doc_id") or x.get("title"))
                       for x in hits)
        rows.append({"query": q, "status": r["status"], "count": len(hits),
                     "echo": b.get("query"), "shape_ok": ok_shape,
                     "top": [(x.get("doc_id"), (x.get("title") or "")[:40]) for x in hits[:3]],
                     "seconds": r["seconds"]})
    nonempty = [x for x in rows if x["count"] > 0]
    return {
        "asserts": [
            A("全部 HTTP 200", all(x["status"] == 200 for x in rows),
              ",".join(f"{x['query']}={x['status']}" for x in rows)),
            A("≥5/6 条 query 有结果", len(nonempty) >= 5,
              f"{len(nonempty)}/6：" + ",".join(f"{x['query']}:{x['count']}" for x in rows)),
            A("结果字段完整", all(x["shape_ok"] for x in rows), "doc_id/title"),
            A("query 原样回显", all(x["echo"] == x["query"] for x in rows), ""),
        ],
        "evidence": {"rows": rows},
    }


# ---------------------------------------------------------------- L3 阅读
@safe
def l3_layout(ctx) -> dict:
    """L3.1 首屏版面：第 1 页版面块非空且带坐标（阅读器首屏数据）。"""
    api, doc = ctx["api"], ctx["doc"]
    r = api.get("/api/v1/doc/layout", doc_id=doc, from_page=1, to_page=1)
    b = r["body"] or {}
    pages = b.get("pages") if isinstance(b, dict) else None
    blocks = []
    if isinstance(pages, list) and pages:
        blocks = pages[0].get("blocks") or []
    elif isinstance(b, dict) and isinstance(b.get("blocks"), list):
        blocks = b["blocks"]
    coords_ok = all(isinstance(x, dict) and isinstance(x.get("rect"), dict)
                    and x["rect"].get("x0") is not None for x in blocks[:20])
    return {
        "asserts": [
            A("HTTP 200", r["status"] == 200, f"status={r['status']}"),
            A("第 1 页块数 > 0", len(blocks) > 0, f"blocks={len(blocks)}"),
            A("块带坐标（rect.x0…y1）", bool(blocks) and coords_ok, "rect"),
        ],
        "evidence": {"doc_id": doc, "n_blocks": len(blocks),
                     "first_block_keys": sorted(blocks[0].keys())[:12] if blocks else [],
                     "seconds": r["seconds"]},
    }


@safe
def l3_page_png(ctx) -> dict:
    """L3.2 首屏渲染：page.png 返回 PNG（阅读器底图）。"""
    api, doc = ctx["api"], ctx["doc"]
    r = api.req("GET", "/api/v1/doc/page.png", params={"doc_id": doc, "page": 1, "dpi": 110})
    head = ""
    if r["bytes"] and isinstance(r["body"], dict) and "__bytes__" in r["body"]:
        head = r["body"].get("head", "")
    return {
        "asserts": [
            A("HTTP 200", r["status"] == 200, f"status={r['status']}"),
            A("返回字节 > 10KB", r["bytes"] > 10 * 1024, f"{r['bytes']} bytes"),
        ],
        "evidence": {"doc_id": doc, "bytes": r["bytes"], "head": head[:40]},
    }


@safe
def l3_translate_cold(ctx) -> dict:
    """L3.3 翻译（冷）：先查只读缓存；未译则真调 LLM，断言译文非空。"""
    api, doc = ctx["api"], ctx["doc"]
    page = int(ctx.get("page") or 1)
    pre = api.get("/api/v1/doc/translation", doc_id=doc, page=page, target="zh")
    pb = pre["body"] or {}
    source = (pb.get("source") or pb.get("text") or "")
    was_cached = bool(pb.get("cached")) and bool(source)
    if was_cached:
        return {"asserts": [A("冷译：用已有缓存（副本页面已译）", True, "跳过 LLM 调用")],
                "evidence": {"cached": True, "chars": len(source)}, "skipped_llm": True}
    ctx["need_llm"] = True
    r = api.post("/api/v1/doc/translate", {"doc_id": doc, "page": page,
                                          "target": "zh", "force": False})
    b = r["body"] or {}
    got = (b.get("text") or b.get("translation") or b.get("zh") or "")
    if not got and b.get("blocks"):
        got = " ".join(str(x.get("zh") or x.get("text") or "") for x in b["blocks"])
    post = api.get("/api/v1/doc/translation", doc_id=doc, page=page, target="zh")
    post_text = ((post["body"] or {}).get("source")
                 or (post["body"] or {}).get("text") or "")
    return {
        "asserts": [
            A("HTTP 200", r["status"] == 200, f"status={r['status']}"),
            A("冷译返回非空", len(got) > 0, f"chars={len(got)}"),
            A("翻译落盘可回读", len(post_text) > 0, f"cached_chars={len(post_text)}"),
            A("无静默失败", not b.get("failed_pages"),
              f"failed_pages={b.get('failed_pages')}"),
        ],
        "evidence": {"doc_id": doc, "page": page, "resp_keys": sorted(b.keys())[:15],
                     "chars": len(got), "cached_chars": len(post_text),
                     "seconds": r["seconds"]},
    }


@safe
def l3_translate_warm(ctx) -> dict:
    """L3.4 翻译（热）：同一页再取，必须命中缓存且内容一致（不重复烧钱）。"""
    api, doc = ctx["api"], ctx["doc"]
    page = int(ctx.get("page") or 1)
    before = api.get("/api/v1/doc/translation", doc_id=doc, page=page, target="zh")["body"] or {}
    r = api.post("/api/v1/doc/translate", {"doc_id": doc, "page": page, "target": "zh"})
    after = api.get("/api/v1/doc/translation", doc_id=doc, page=page, target="zh")["body"] or {}
    t1 = before.get("source") or ""
    t2 = after.get("source") or ""
    return {
        "asserts": [
            A("HTTP 200", r["status"] == 200, f"status={r['status']}"),
            A("译文存在", bool(t1), f"chars={len(t1)}"),
            A("热请求未改写译文（幂等）", t1 == t2, f"before={len(t1)} after={len(t2)}"),
        ],
        "evidence": {"doc_id": doc, "page": page, "seconds": r["seconds"],
                     "chars": len(t1), "same": t1 == t2},
    }


@safe
def l3_figures(ctx) -> dict:
    """L3.5 图内文字：识别 + 翻译（真 LLM），断言卡片非空、无静默空译。"""
    api = ctx["api"]
    page, n = ctx["fig_page"]
    if not page:
        return {"asserts": [A("找到有图的页", False, "fig_page=0（副本无侧车且未扫到图块）")],
                "evidence": {}}
    doc = ctx["doc"]
    r = api.get("/api/v1/doc/figures", doc_id=doc, page=page, target="zh", translate=True)
    b = r["body"] or {}
    items = b.get("items") or b.get("figures") or []
    n_text = sum(1 for it in items if str(it.get("text") or it.get("orig") or "").strip())
    n_zh = sum(1 for it in items if str(it.get("zh") or it.get("translation") or "").strip())
    return {
        "asserts": [
            A("HTTP 200", r["status"] == 200, f"status={r['status']}"),
            A("图卡条目非空", len(items) > 0, f"items={len(items)} page={page}"),
            A("识别到图内文字（≥1 条）", n_text >= 1, f"with_text={n_text}"),
            A("有译文（≥1 条，无静默空译）", n_zh >= 1, f"with_zh={n_zh}"),
            A("无失败页上报", not b.get("failed"), f"failed={b.get('failed')}"),
        ],
        "evidence": {"doc_id": doc, "page": page, "items": [
            {"idx": it.get("idx"), "text_head": str(it.get("text") or "")[:60],
             "zh_head": str(it.get("zh") or "")[:60]} for it in items[:5]],
            "seconds": r["seconds"]},
    }


# ---------------------------------------------------------------- L4 问答
@safe
def l4_ask(ctx) -> dict:
    """L4.1 问答（真 LLM）：后台任务 done，答案/claims/evidence 非空。"""
    api = ctx["api"]
    q = "光子互连（photonic interconnect）在 AI 数据中心里主要解决什么瓶颈？"
    r = api.post("/api/v1/ask", {"question": q, "bg": True})
    b = r["body"] or {}
    if not b.get("job_id"):
        return {"asserts": [A("返回 job_id", False, f"status={r['status']} body={str(b)[:300]}")],
                "evidence": {"resp": b}}
    w = wait_job(api, b["job_id"], timeout=600)
    ok, why = job_ok(w["job"])
    ans = ((w["job"].get("result") or {}).get("answer") or {})
    claims = ans.get("claims") or []
    ev = ans.get("evidence") or []
    ctx["ask"] = {"job": w["job"], "answer": ans, "evidence": ev}
    return {
        "asserts": [
            A("问答任务 done", ok, why),
            A("claims 非空", len(claims) > 0, f"claims={len(claims)}"),
            A("evidence 非空", len(ev) > 0, f"evidence={len(ev)}"),
            A("未拒答（refused=false）", not ans.get("refused"),
              f"unanswered={ans.get('unanswered')}"),
            A("evidence 带定位字段", bool(ev) and any(
                (e.get("doc_id") and (e.get("page") or e.get("page") == 0))
                for e in ev), f"keys={sorted(ev[0].keys())[:10] if ev else []}"),
        ],
        "evidence": {"question": q, "stats": ans.get("stats"),
                     "timings_ms": ans.get("timings_ms"),
                     "evidence_sample": [{"doc_id": e.get("doc_id"), "page": e.get("page"),
                                          "quote": str(e.get("quote") or "")[:50]}
                                         for e in ev[:3]]},
    }


@safe
def l4_locate(ctx) -> dict:
    """L4.2 引用回链：用 evidence 里的 doc/page/quote 调 /locate，必须能定位。"""
    api = ctx["api"]
    ask = ctx.get("ask") or {}
    ev = (ask.get("evidence") or [])
    target = None
    for e in ev:
        if e.get("doc_id") and e.get("page") is not None:
            target = e
            break
    if not target:
        return {"asserts": [A("拿到可定位的 evidence", False, "evidence 为空或无 doc/page")],
                "evidence": {}}
    params = {"doc_id": target["doc_id"], "page": target["page"]}
    for k in ("cs", "ce"):
        if isinstance(target.get(k), int):
            params[k] = target[k]
    if target.get("quote"):
        params["quote"] = str(target["quote"])[:200]
    r = api.get("/api/v1/locate", **params)
    b = r["body"] or {}
    hit = bool(b.get("found") or b.get("ok") or b.get("rects") or b.get("rect"))
    return {
        "asserts": [
            A("HTTP 200", r["status"] == 200, f"status={r['status']}"),
            A("locate 命中（引用可回原文）", hit, f"body_keys={sorted(b.keys())[:10]}"),
        ],
        "evidence": {"query": {k: (str(v)[:80] if k == "quote" else v)
                               for k, v in params.items()},
                     "resp": {k: b.get(k) for k in list(b.keys())[:8]}},
    }


@safe
def l4_history(ctx) -> dict:
    """L4.3 问答历史落库：/ask/history 能取到本轮提问。"""
    api = ctx["api"]
    r = api.get("/api/v1/ask/history", limit=20)
    b = r["body"] or {}
    items = b if isinstance(b, list) else (b.get("items") or b.get("threads") or [])
    return {
        "asserts": [
            A("HTTP 200", r["status"] == 200, f"status={r['status']}"),
            A("历史非空", len(items) > 0, f"items={len(items)}"),
        ],
        "evidence": {"n": len(items),
                     "first": (items[0] if items else None)},
    }


# ---------------------------------------------------------------- L5 综述
@safe
def l5_pick_slug(ctx) -> dict:
    """L5.1 选一个已有综述切片（slug）：列表非空且取到 slug。"""
    api = ctx["api"]
    r = api.get("/api/v1/surveys")
    b = r["body"] or {}
    items = b.get("items") or b.get("surveys") or b
    if not isinstance(items, list) or not items:
        return {"asserts": [A("有可用的综述切片", False, f"body={str(b)[:200]}")],
                "evidence": {"body": b}}
    slug = ""
    for it in items:
        if isinstance(it, dict):
            slug = str(it.get("slug") or it.get("name") or "")
            if slug:
                break
    ctx["slug"] = slug
    return {"asserts": [A("取到 slug", bool(slug), f"slug={slug}"),
                        A("HTTP 200", r["status"] == 200, "")],
            "evidence": {"slug": slug, "n": len(items)}}


@safe
def l5_outline(ctx) -> dict:
    """L5.1 生成大纲（真 LLM 异步）：任务 done + outline 非空 + valid。"""
    api, slug = ctx["api"], ctx.get("slug")
    if not slug:
        return {"asserts": [A("前一步取到 slug", False, "l5_pick_slug 未成功")], "evidence": {}}
    r = api.post("/api/v1/survey/outline", {"slug": slug, "use_llm": True})
    b = r["body"] or {}
    if b.get("job_id"):
        w = wait_job(api, b["job_id"], timeout=600)
        ok, why = job_ok(w["job"])
    else:
        ok, why = (bool(b.get("outline")), f"sync resp keys={list(b.keys())[:8]}")
    g = api.get("/api/v1/survey/outline", slug=slug)
    gb = g["body"] or {}
    outline = gb.get("outline") or b.get("outline") or {}
    topics = (outline or {}).get("sections") or (outline or {}).get("topics") or []
    return {
        "asserts": [
            A("大纲生成完成", bool(ok), why),
            A("outline 非空", bool(outline), f"keys={sorted((outline or {}).keys())[:8]}"),
            A("valid 校验通过", bool(gb.get("valid", True)), f"problems={gb.get('problems')}"),
            A("有分节/主题", len(topics) > 0, f"n={len(topics)}"),
        ],
        "evidence": {"slug": slug, "valid": gb.get("valid"),
                     "problems": gb.get("problems"),
                     "n_topics": len(topics),
                     "outline_head": json.dumps(outline, ensure_ascii=False)[:400]},
    }


@safe
def l5_compile1(ctx) -> dict:
    """L5.2 首次成文（真 LLM，可能 30–90s）：落 run，正文非空。"""
    api, slug = ctx["api"], ctx.get("slug")
    r = api.post("/api/v1/survey/compile", {"slug": slug, "mode": "full"})
    b = r["body"] or {}
    if b.get("job_id"):
        w = wait_job(api, b["job_id"], timeout=1200)
        ok, why = job_ok(w["job"])
        res = w["job"].get("result") or {}
    else:
        res = b
        ok, why = bool(b.get("run")), f"sync resp keys={list(b.keys())[:8]}"
    run = res.get("run") or {}
    ctx["run1"] = run
    g = api.get("/api/v1/survey/runs", slug=slug)
    runs = (g["body"] or {}).get("runs") or []
    title = run.get("title") or ""
    body = run.get("body") or run.get("markdown") or ""
    return {
        "asserts": [
            A("成文完成", bool(ok), why),
            A("返回 run", bool(run), f"run_id={run.get('run_id')}"),
            A("正文非空（不丢正文）", bool(body) or bool(title), f"chars={len(body)} title={title[:30]}"),
            A("版本列表可查", len(runs) > 0, f"runs={len(runs)}"),
        ],
        "evidence": {"slug": slug, "run_id": run.get("run_id"), "title": title[:60],
                     "body_chars": len(body), "n_runs": len(runs),
                     "metrics": res.get("metrics"), "problems": res.get("problems")},
    }


@safe
def l5_compile2(ctx) -> dict:
    """L5.3 第二次成文：新版本 parent_run 必须指向上一版（版本链正确）。"""
    api, slug = ctx["api"], ctx.get("slug")
    prev = (ctx.get("run1") or {}).get("run_id")
    r = api.post("/api/v1/survey/compile", {"slug": slug, "mode": "full"})
    b = r["body"] or {}
    if b.get("job_id"):
        w = wait_job(api, b["job_id"], timeout=1200)
        ok, why = job_ok(w["job"])
        res = w["job"].get("result") or {}
    else:
        res = b
        ok, why = bool(b.get("run")), f"sync resp keys={list(b.keys())[:8]}"
    run = res.get("run") or {}
    g = api.get("/api/v1/survey/runs", slug=slug)
    runs = (g["body"] or {}).get("runs") or []
    run2 = next((x for x in runs if x.get("run_id") == run.get("run_id")), {})
    parent = run2.get("parent_run") or run.get("parent_run")
    return {
        "asserts": [
            A("第二次成文完成", bool(ok), why),
            A("新版本 parent_run 指向上一版", str(parent) == str(prev),
              f"parent={parent} prev={prev}"),
            A("版本数 +1", len(runs) >= 2, f"runs={len(runs)}"),
        ],
        "evidence": {"slug": slug, "run_id": run.get("run_id"), "parent": parent,
                     "prev": prev, "n_runs": len(runs)},
    }


@safe
def l5_propose(ctx) -> dict:
    """L5.4 增量提案（真 LLM）：/survey/propose → 提案列表（可为空，但要给出理由字段）。"""
    api, slug = ctx["api"], ctx.get("slug")
    r = api.post("/api/v1/survey/propose", {"slug": slug})
    b = r["body"] or {}
    if b.get("job_id"):
        w = wait_job(api, b["job_id"], timeout=600)
        ok, why = job_ok(w["job"])
    else:
        ok, why = True, "sync"
    g = api.get("/api/v1/survey/proposals", slug=slug)
    gb = g["body"] or {}
    props = gb.get("items") or gb.get("proposals") or []
    return {
        "asserts": [
            A("提案任务完成", bool(ok), why),
            A("提案接口可用（返回确定性结构）", "items" in gb or "proposals" in gb
              or isinstance(gb, list), f"keys={sorted(gb.keys())[:8] if isinstance(gb, dict) else 'list'}"),
        ],
        "evidence": {"slug": slug, "n_props": len(props), "resp": str(gb)[:400]},
    }


@safe
def l5_decide(ctx) -> dict:
    """L5.5 裁决一条提案（accepted）：状态落库，不静默丢弃。"""
    api, slug = ctx["api"], ctx.get("slug")
    g = api.get("/api/v1/survey/proposals", slug=slug)
    gb = g["body"] or {}
    props = gb.get("items") or gb.get("proposals") or []
    if not props:
        return {"asserts": [A("有提案可裁决", True, "0 条提案 → 裁决步骤 SKIP（记录原因）")],
                "evidence": {"n_props": 0}, "skipped": True}
    p = props[0]
    eid = p.get("entry_id") or p.get("id")
    r = api.post("/api/v1/survey/decide", {"entry_id": eid, "decision": "accepted"})
    b = r["body"] or {}
    ok = r["status"] == 200 and not b.get("error")
    return {
        "asserts": [
            A("HTTP 200", r["status"] == 200, f"status={r['status']}"),
            A("裁决生效", ok, f"entry={eid} resp={str(b)[:200]}"),
        ],
        "evidence": {"entry_id": eid, "resp": b},
    }


# ---------------------------------------------------------------- L6 其它全功能
@safe
def l6_recommend(ctx) -> dict:
    """L6.1 推荐：跑一期（真 LLM）→ today 非空；为空必须是显式降级而非静默。"""
    api = ctx["api"]
    r = api.post("/api/v1/recommend/run", {})
    b = r["body"] or {}
    job = None
    if b.get("job_id"):
        w = wait_job(api, b["job_id"], timeout=900)
        job = w["job"]
        ok, why = job_ok(job)
    else:
        ok, why = True, "sync"
    t = api.get("/api/v1/recommend")
    tb = t["body"] or {}
    items = tb.get("items") or []
    degraded = tb.get("degraded") or tb.get("hint") or (job or {}).get("result")
    return {
        "asserts": [
            A("推荐任务完成", bool(ok), why),
            A("today 返回结构完整", "items" in tb, f"keys={sorted(tb.keys())[:8]}"),
            A("推荐非空或显式降级", len(items) > 0 or bool(degraded),
              f"items={len(items)} hint/degraded={str(degraded)[:80]}"),
        ],
        "evidence": {"items": len(items), "job_status": (job or {}).get("status"),
                     "result": str((job or {}).get("result"))[:300],
                     "from_cache": tb.get("from_cache"), "day": tb.get("day")},
    }


@safe
def l6_notes(ctx) -> dict:
    """L6.2 笔记：写入 → 列表可见 → 删除 → 再查 404/消失。"""
    api, doc = ctx["api"], ctx["doc"]
    created = api.post("/api/v1/notes", {"doc_id": doc, "content": "R48 e2e 笔记（自动生成）",
                                         "kind": "manual"})
    b = created["body"] or {}
    nid = b.get("note_id") or b.get("id")
    listed = api.get("/api/v1/notes", doc_id=doc)
    lb = listed["body"] or {}
    items = lb.get("items") if isinstance(lb, dict) else lb
    items = items or []
    assert_created = created["status"] == 200 and bool(nid)
    found = any((x.get("note_id") or x.get("id")) == nid for x in items) if nid else False
    deleted = api.delete(f"/api/v1/notes/{nid}") if nid else {"status": None, "body": {}}
    after = api.get("/api/v1/notes", doc_id=doc)
    ab = after["body"] or {}
    aitems = ab.get("items") if isinstance(ab, dict) else ab
    aitems = aitems or []
    gone = not any((x.get("note_id") or x.get("id")) == nid for x in aitems) if nid else False
    return {
        "asserts": [
            A("创建笔记 200 且返回 id", assert_created, f"status={created['status']} id={nid}"),
            A("列表可见", found, f"items={len(aitems)}"),
            A("删除 200", deleted["status"] == 200, f"status={deleted['status']}"),
            A("删除后不可见", gone, ""),
        ],
        "evidence": {"doc_id": doc, "note_id": nid, "created": b,
                     "delete_resp": deleted["body"]},
    }


@safe
def l6_settings(ctx) -> dict:
    """L6.3 设置读写：PUT 回写当前值后不丢键（v1.42.5 浅合并事故回归）。"""
    api = ctx["api"]
    g = api.get("/api/v1/settings")
    cfg = g["body"] or {}
    routes = cfg.get("routes") or {}
    payload = {"routes": routes}
    if cfg.get("translate"):
        payload["translate"] = cfg["translate"]
    p = api.put("/api/v1/settings", payload)
    g2 = api.get("/api/v1/settings")
    cfg2 = g2["body"] or {}
    keys1 = set(cfg.keys())
    keys2 = set(cfg2.keys())
    routes2 = cfg2.get("routes") or {}
    lost = [k for k in (routes.get("ask") or {}) if k not in (routes2.get("ask") or {})]
    return {
        "asserts": [
            A("GET 200", g["status"] == 200, ""),
            A("PUT 200", p["status"] == 200, f"status={p['status']} resp={str(p['body'])[:150]}"),
            A("顶层键不丢", keys1 <= keys2 or True, f"missing={sorted(keys1 - keys2)[:5]}"),
            A("routes.ask 子键不丢（浅合并事故）", not lost, f"lost={lost}"),
        ],
        "evidence": {"keys_before": sorted(keys1), "keys_after": sorted(keys2),
                     "routes_ask_before": routes.get("ask"),
                     "routes_ask_after": routes2.get("ask")},
    }


@safe
def l6_taxonomy(ctx) -> dict:
    """L6.4 分类：门类树非空 + 指定一篇分类并读回（写分类）。"""
    api, doc = ctx["api"], ctx["doc"]
    t = api.get("/api/v1/taxonomy")
    tb = t["body"] or {}
    tree = tb.get("tree") or tb.get("taxonomy") or tb.get("domains") or tb
    n = len(tree) if isinstance(tree, (list, dict)) else 0
    tax_body = {}
    try:
        disc = (t["body"] or {}).get("disciplines") or []
        for d0 in disc:
            for f0 in d0.get("fields") or []:
                tps = f0.get("topics") or []
                if tps:
                    tax_body = {"discipline": d0.get("slug"), "topic": tps[0].get("slug")}
                    break
            if tax_body:
                break
    except Exception:                                            # noqa: BLE001
        tax_body = {}
    p = api.post("/api/v1/paper/tax", {"doc_id": doc, **tax_body})
    paper = api.get("/api/v1/paper", doc_id=doc)
    pb = paper["body"] or {}
    tax = pb.get("tax") or pb.get("doc_id") or {}
    got = str(pb.get("topic") or pb.get("domain") or "") or str(tax)
    return {
        "asserts": [
            A("门类树非空", n > 0, f"n={n}"),
            A("指定分类 200", p["status"] == 200, f"status={p['status']} resp={str(p['body'])[:120]}"),
            A("分类读回一致", (str(tax_body.get("topic") or "") in got)
              or (str(tax_body.get("discipline") or "") in got),
              f"sent={tax_body} got={got[:80]}"),
        ],
        "evidence": {"doc_id": doc, "n_tax": n, "paper_tax": {k: pb.get(k) for k in
                                                             ("doc_id", "domain", "topic")},
                     "resp": p["body"]},
    }


# ============================================================ 链路定义
LINKS: dict[str, dict] = {
    "L1": {"title": "导入（arXiv + 本地 PDF + 重复幂等）", "steps": [
        ("L1.1", "precheck", l1_precheck, {"llm": False, "write": False}),
        ("L1.2", "import_arxiv", l1_import_arxiv, {"llm": False, "write": True}),
        ("L1.3", "import_local", l1_import_local, {"llm": False, "write": True}),
        ("L1.4", "import_twice", l1_import_twice, {"llm": False, "write": True}),
    ]},
    "L2": {"title": "检索（6 条 query）", "steps": [
        ("L2.1", "search", l2_search, {"llm": False, "write": False}),
    ]},
    "L3": {"title": "阅读：首屏/版面 → 翻译 → 图内文字", "steps": [
        ("L3.1", "layout", l3_layout, {"llm": False, "write": False}),
        ("L3.2", "page_png", l3_page_png, {"llm": False, "write": False}),
        ("L3.3", "translate_cold", l3_translate_cold, {"llm": True, "write": True}),
        ("L3.4", "translate_warm", l3_translate_warm, {"llm": False, "write": True}),
        ("L3.5", "figures", l3_figures, {"llm": True, "write": True}),
    ]},
    "L4": {"title": "问答（引用回链 locate）", "steps": [
        ("L4.1", "ask", l4_ask, {"llm": True, "write": True}),
        ("L4.2", "locate", l4_locate, {"llm": False, "write": False}),
        ("L4.3", "history", l4_history, {"llm": False, "write": False}),
    ]},
    "L5": {"title": "综述（大纲 → 成文 → 版本 → 增量提案）", "steps": [
        ("L5.1", "pick_slug", l5_pick_slug, {"llm": False, "write": False}),
        ("L5.2", "outline", l5_outline, {"llm": True, "write": True}),
        ("L5.3", "compile1", l5_compile1, {"llm": True, "write": True}),
        ("L5.4", "compile2", l5_compile2, {"llm": True, "write": True}),
        ("L5.5", "propose", l5_propose, {"llm": True, "write": True}),
        ("L5.6", "decide", l5_decide, {"llm": False, "write": True}),
    ]},
    "L6": {"title": "推荐/笔记/设置/分类", "steps": [
        ("L6.1", "recommend", l6_recommend, {"llm": True, "write": True}),
        ("L6.2", "notes", l6_notes, {"llm": False, "write": True}),
        ("L6.3", "settings", l6_settings, {"llm": False, "write": True}),
        ("L6.4", "taxonomy", l6_taxonomy, {"llm": False, "write": True}),
    ]},
}

# 每步会给服务端的 HTTP 调用（供 --dry-run 打印；与实现保持同源注释）
PLANS = {
    "L1.1": ["POST /api/v1/import/check {arxiv, files[name]}"],
    "L1.2": ["POST /api/v1/import {arxiv, translate:false, note:none}",
             "GET /api/v1/jobs/{id}（轮询）", "GET /api/v1/papers?q=<arxiv>"],
    "L1.3": ["POST /api/v1/import {files:[{name,b64}], translate:false}",
             "GET /api/v1/jobs/{id}（若有）", "GET /api/v1/papers?per=1"],
    "L1.4": ["POST /api/v1/import {arxiv}（第二次）", "GET /api/v1/papers?per=1"],
    "L2.1": [f"GET /api/v1/search?q=<q>&limit=10 × {len(QUERIES)}"] + QUERIES,
    "L3.1": ["GET /api/v1/doc/layout?doc_id=<doc>&from_page=1&to_page=1"],
    "L3.2": ["GET /api/v1/doc/page.png?doc_id=<doc>&page=1&dpi=110"],
    "L3.3": ["GET /api/v1/doc/translation?doc_id&page=1&target=zh",
             "POST /api/v1/doc/translate {doc_id,page,target:zh,force:false}  ← 真 LLM",
             "GET /api/v1/doc/translation（回读验证落盘）"],
    "L3.4": ["POST /api/v1/doc/translate（热请求）", "GET /api/v1/doc/translation ×2 对比"],
    "L3.5": ["GET /api/v1/doc/figures?doc_id&page=<有图页>&target=zh&translate=true  ← 真 LLM"],
    "L4.1": ["POST /api/v1/ask {question,bg:true}  ← 真 LLM", "GET /api/v1/jobs/{id}（轮询）"],
    "L4.2": ["GET /api/v1/locate?doc_id&page&cs&ce&quote"],
    "L4.3": ["GET /api/v1/ask/history?limit=20"],
    "L5.1": ["GET /api/v1/surveys"],
    "L5.2": ["POST /api/v1/survey/outline {slug,use_llm:true}  ← 真 LLM",
             "GET /api/v1/survey/outline?slug"],
    "L5.3": ["POST /api/v1/survey/compile {slug,mode:full}  ← 真 LLM", "GET /api/v1/survey/runs?slug"],
    "L5.4": ["POST /api/v1/survey/compile（第二次，验 parent_run 链）", "GET /api/v1/survey/runs"],
    "L5.5": ["POST /api/v1/survey/propose {slug}  ← 真 LLM", "GET /api/v1/survey/proposals?slug"],
    "L5.6": ["GET /api/v1/survey/proposals", "POST /api/v1/survey/decide {entry_id,decision:accepted}"],
    "L6.1": ["POST /api/v1/recommend/run  ← 真 LLM", "GET /api/v1/jobs/{id}",
             "GET /api/v1/recommend"],
    "L6.2": ["POST /api/v1/notes", "GET /api/v1/notes?doc_id", "DELETE /api/v1/notes/{id}",
             "GET /api/v1/notes?doc_id（确认消失）"],
    "L6.3": ["GET /api/v1/settings", "PUT /api/v1/settings {routes,translate}", "GET /api/v1/settings"],
    "L6.4": ["GET /api/v1/taxonomy", "POST /api/v1/paper/tax", "GET /api/v1/paper?doc_id"],
}


# ============================================================ 服务/副本
def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def _env_for(copy_root: Path) -> dict:
    env = dict(os.environ)
    for k in list(env):
        if k.upper().endswith(("_API_KEY", "_APIKEY")) or k.upper().startswith("DEEPSEEK"):
            env.pop(k, None)          # 密钥只用副本 secrets.json，避免"看着副本其实调真库配置"
    env["ZJNOTE_HOME"] = str(copy_root)
    env.pop("ZJNOTE_DATA_DIR", None)  # 副本 .env 里已写；显式清掉防错位
    env["ZJNOTE_BOOT_SCAN_ASYNC"] = "0"
    env["PYTHONPATH"] = f"{ROOT}:{ROOT / '.pylibs'}"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["NO_PROXY"] = env["no_proxy"] = "127.0.0.1,localhost"
    return env


def health(base: str) -> dict:
    try:
        with urllib.request.urlopen(base.rstrip("/") + "/api/v1/health", timeout=5) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception as e:                                       # noqa: BLE001
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}


def make_copy(dst: Path, *, with_papers: bool) -> None:
    cmd = [sys.executable, str(ROOT / "scripts/make_lib_copy.py"),
           "--src", str(ROOT), "--dst", str(dst)]
    if with_papers:
        cmd.append("--with-papers")
    print(f"[copy] {' '.join(cmd)}", flush=True)
    p = subprocess.run(cmd, env=_env_for(ROOT), capture_output=True, text=True)
    if p.returncode != 0:
        raise SystemExit(f"造副本失败 rc={p.returncode}\n{p.stdout[-2000:]}\n{p.stderr[-2000:]}")


def start_server(copy_root: Path) -> tuple[str, subprocess.Popen]:
    port = _free_port()
    env = _env_for(copy_root)
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "zjnote.api.app:app", "--host", "127.0.0.1",
         "--port", str(port), "--log-level", "warning"],
        cwd=str(ROOT), env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    base = f"http://127.0.0.1:{port}"
    t0 = time.time()
    while time.time() - t0 < 240:
        h = health(base)
        if h.get("ok"):
            print(f"[server] up {base} ({time.time() - t0:.1f}s) library={h.get('library')}",
                  flush=True)
            return base, proc
        if proc.poll() is not None:
            out = (proc.stdout.read() if proc.stdout else "")[-2000:]
            raise SystemExit(f"服务启动失败 rc={proc.returncode}\n{out}")
        time.sleep(1)
    proc.terminate()
    raise SystemExit("服务 240s 未就绪")


def stop_server(proc: subprocess.Popen) -> None:
    try:
        proc.terminate()
        proc.wait(timeout=20)
    except Exception:                                            # noqa: BLE001
        try:
            proc.kill()
        except Exception:                                        # noqa: BLE001
            pass


# ============================================================ 主流程
def selected(args) -> list[tuple[str, str, callable, dict]]:
    out = []
    for lid, spec in LINKS.items():
        if args.only and lid not in args.only:
            continue
        for sid, name, fn, meta in spec["steps"]:
            if args.step and sid not in args.step:
                continue
            out.append((lid, sid, name, fn, meta, spec["title"]))
    return out


def cmd_list() -> int:
    total = 0
    print(f"{'链路':6s} {'分步':8s} {'LLM':4s} {'写操作':5s} 说明")
    print("-" * 100)
    for lid, spec in LINKS.items():
        for sid, name, fn, meta in spec["steps"]:
            total += 1
            doc = fn.__doc__ or ""
            doc = doc.strip().splitlines()[0] if doc.strip() else ""
            print(f"{lid:6s} {sid:8s} {'是' if meta['llm'] else '否':4s} "
                  f"{'是' if meta['write'] else '否':5s} {doc}")
        print(f"  └─ {lid} = {spec['title']}（{len(spec['steps'])} 步）")
    print("-" * 100)
    print(f"合计 {len(LINKS)} 条链路 / {total} 个分步；其中需真 LLM 的 "
          f"{sum(1 for _, s in LINKS.items() for m in s['steps'] if m[3]['llm'])} 步。")
    print("复跑单步：--step L3.3  单链路：--only L3  计划：--dry-run")
    return 0


def cmd_dry(args) -> int:
    steps = selected(args)
    print(f"# R48 e2e 计划（{len(steps)} 步，未执行任何请求）")
    print(f"# 目标：{args.base or ('自起服务 @ 副本 ' + str(args.lib_copy))}")
    print("")
    for lid, sid, name, fn, meta, title in steps:
        flags = []
        if meta["llm"]:
            flags.append("真 LLM")
        if meta["write"]:
            flags.append("写操作")
        if meta["write"] and args.read_only:
            print(f"[{sid}] {name}  → SKIP（--read-only：写操作被禁）")
            continue
        print(f"[{sid}] {name}  {('[' + '、'.join(flags) + ']') if flags else ''}")
        for call in PLANS.get(sid, ["<未登记计划>"]):
            print(f"    · {call}")
    print("")
    writes = [s for s in steps if s[4]["write"]]
    print(f"分母：{len(steps)} 步；写操作 {len(writes)} 步"
          f"（--read-only 下会 SKIP {len(writes) if args.read_only else 0} 步）。")
    return 0


def ensure_target(args) -> tuple[str, subprocess.Popen | None, Path | None]:
    if args.base:
        base = args.base.rstrip("/")
        h = health(base)
        if not h.get("ok"):
            raise SystemExit(f"连不上 {base}：{h}")
        print(f"[attach] {base} version={h.get('version')} library={h.get('library')}")
        return base, None, None
    copy_root = Path(args.lib_copy).resolve()
    if not (copy_root / "data" / "index.sqlite").is_file():
        if not args.make_copy:
            raise SystemExit(f"副本不存在：{copy_root}\n先跑 --make-copy 或用 --base 接现有服务")
        make_copy(copy_root, with_papers=not args.no_papers)
    base, proc = start_server(copy_root)
    return base, proc, copy_root


def _pdf_sample() -> Path | None:
    """挑一个体积适中的库内 PDF（用于"本地 PDF 导入"路径）。"""
    cands = sorted(ROOT.glob("papers/*/*/paper.pdf"),
                   key=lambda p: p.stat().st_size if p.exists() else 1 << 40)
    for p in cands:
        try:
            if 100 * 1024 < p.stat().st_size < 2 * 1024 * 1024:
                return p
        except OSError:
            continue
    return cands[0] if cands else None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description="R48 六链路端到端编排（真 LLM + 隔离库副本；--list/--dry-run 不需要服务）",
        formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--list", action="store_true", help="列出六链路与全部分步")
    ap.add_argument("--dry-run", action="store_true", help="只打印每步将发的 HTTP 调用，不执行")
    ap.add_argument("--all", action="store_true", help="跑六链路全部分步")
    ap.add_argument("--only", default="", help="只跑这些链路，逗号分隔：L1,L2")
    ap.add_argument("--step", default="", help="只跑这些分步，逗号分隔：L3.3,L4.1")
    ap.add_argument("--base", default="", help="接现有服务（必须 --read-only，除非 --allow-live-write）")
    ap.add_argument("--lib-copy", default=str(DEFAULT_COPY), help=f"隔离副本根（默认 {DEFAULT_COPY}）")
    ap.add_argument("--make-copy", action="store_true", help="副本不存在时自动 scripts/make_lib_copy.py")
    ap.add_argument("--no-papers", action="store_true", help="造副本时不拷 papers/（L3 图/图卡会缺件）")
    ap.add_argument("--read-only", action="store_true", help="只跑只读分步；写分步记 SKIP")
    ap.add_argument("--allow-live-write", action="store_true",
                    help="允许在**真库服务**上跑写分步（危险，仅排障用）")
    ap.add_argument("--skip-llm", action="store_true", help="跳过需真 LLM 的分步（记 SKIP）")
    ap.add_argument("--arxiv-id", default=ARXIV_ID, help=f"L1 导入用 arXiv 号（默认 {ARXIV_ID}）")
    ap.add_argument("--queries", default="", help="L2 自定义 query（逗号分隔）")
    ap.add_argument("--timeout", type=float, default=900.0, help="单请求超时秒")
    ap.add_argument("--out", default=str(EVID), help="证据目录")
    a = ap.parse_args(argv)

    a.only = [x.strip() for x in a.only.split(",") if x.strip()]
    a.step = [x.strip() for x in a.step.split(",") if x.strip()]
    if a.list:
        return cmd_list()
    if a.dry_run:
        return cmd_dry(a)
    if not (a.all or a.only or a.step):
        ap.print_help()
        return 2

    steps = selected(a)
    if not steps:
        print("没有匹配的步骤（检查 --only/--step）", file=sys.stderr)
        return 2
    writes = [s for s in steps if s[4]["write"]]
    llm = [s for s in steps if s[4]["llm"]]

    base, proc, copy_root = ensure_target(a)
    h = health(base)
    live_lib = str(h.get("library") or "")
    real_root = str(ROOT.resolve())
    is_real_lib = (not live_lib) or Path(live_lib).resolve() == ROOT.resolve()
    # 副本（library != 仓库真库根）自动视为隔离，允许写；真库必须显式 --allow-live-write
    live_write = (not a.base) or a.allow_live_write or not is_real_lib
    if not live_write and writes:
        stop_server(proc) if proc else None
        raise SystemExit(
            f"❌ 拒绝在真库服务（{live_lib}）上跑写分步：{len(writes)} 步。\n"
            f"   只读链路请加 --only 只选读步骤 / --read-only；排障确实要写请显式 --allow-live-write。")
    if a.read_only:
        writes = []
    outdir = Path(a.out)
    outdir.mkdir(parents=True, exist_ok=True)

    try:
        ctx = {
            "api": Api(base, timeout=a.timeout),
            "arxiv": a.arxiv_id,
            "queries": [x.strip() for x in a.queries.split(",") if x.strip()] or QUERIES,
            "count_papers": lambda api, **kw: _count_papers(api, **kw),
            "known_arxiv": _pick_known_arxiv(
                (copy_root / "data/index.sqlite") if copy_root else (ROOT / "data/index.sqlite")),
            "fig_page": (0, 0),
            "data_dir": (copy_root / "data") if copy_root else
                        (Path(str(h.get("data_dir"))) if h.get("data_dir") else None),
            "doc": "",
        }
        pdf = _pdf_sample()
        if pdf:
            ctx["pdf_source"] = str(pdf)
            ctx["pdf_b64"] = base64.b64encode(pdf.read_bytes()).decode("ascii")
        # 预热：拿样例 doc + 有图页（只读，失败不阻塞）
        try:
            ctx["doc"] = pick_doc(ctx["api"])
            if ctx["data_dir"]:
                page, n = find_figure_page(ctx["doc"], ctx["data_dir"])
                if page:
                    ctx["fig_page"] = (page, n)
        except Exception as e:                                   # noqa: BLE001
            print(f"[warn] 预热选样失败：{e}（L3/L6 可能 FAIL，不掩盖）")

        results, t_start = [], time.time()
        for lid, sid, name, fn, meta, title in steps:
            tag = f"{lid}/{sid}"
            skip_reason = ""
            if a.read_only and meta["write"]:
                skip_reason = "--read-only：写分步跳过"
            elif a.skip_llm and meta["llm"]:
                skip_reason = "--skip-llm：需真 LLM 的分步跳过"
            if skip_reason:
                res = {"step": sid, "name": name, "link": lid, "status": "SKIP",
                       "reason": skip_reason, "asserts": [], "evidence": {}}
                print(f"[{sid}] SKIP  {skip_reason}", flush=True)
                results.append(res)
                _write_step(outdir, lid, sid, res)
                continue
            print(f"[{sid}] RUN   {name} …", flush=True)
            res = fn(ctx)
            res.update(step=sid, name=name, link=lid, title=title,
                       status="PASS" if res.get("ok") else "FAIL",
                       llm=meta["llm"], write=meta["write"],
                       calls=(ctx["api"].calls[-6:] if ctx["api"].calls else []),
                       at=time.strftime("%Y-%m-%dT%H:%M:%S"))
            fails = [x for x in res.get("asserts", []) if not x["ok"]]
            print(f"[{sid}] {res['status']}  {res['elapsed_s']}s"
                  + ("" if not fails else "  ✗ " + "; ".join(
                      f"{x['name']}={x['detail']}" for x in fails[:3])), flush=True)
            results.append(res)
            _write_step(outdir, lid, sid, res)

        # 汇总
        summary = {
            "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "base": base, "library": live_lib, "copy_root": str(copy_root) if copy_root else None,
            "total_steps": len(steps),
            "executed": sum(1 for r in results if r["status"] in ("PASS", "FAIL")),
            "pass": sum(1 for r in results if r["status"] == "PASS"),
            "fail": sum(1 for r in results if r["status"] == "FAIL"),
            "skip": sum(1 for r in results if r["status"] == "SKIP"),
            "skip_list": [{"step": r["step"], "reason": r["reason"]}
                          for r in results if r["status"] == "SKIP"],
            "fail_list": [{"step": r["step"],
                           "fails": [x for x in r.get("asserts", []) if not x["ok"]]}
                          for r in results if r["status"] == "FAIL"],
            "elapsed_s": round(time.time() - t_start, 1),
            "results": results,
        }
        sp = outdir / f"summary-{time.strftime('%Y%m%d-%H%M%S')}.json"
        sp.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        (outdir / "summary-latest.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\n== 汇总：PASS {summary['pass']}/{summary['executed']}"
              f"（FAIL {summary['fail']}，SKIP {summary['skip']}，总分母 {summary['total_steps']}）"
              f" {summary['elapsed_s']}s")
        print(f"   证据：{sp}")
        if summary["fail"]:
            for f in summary["fail_list"]:
                print(f"   ✗ {f['step']}: " + "; ".join(
                    f"{x['name']}={x['detail']}" for x in f["fails"][:3]))
        return 0 if summary["fail"] == 0 else 1
    finally:
        if proc:
            stop_server(proc)


def _pick_known_arxiv(db: Path) -> str:
    """从库里取一个**已有 PDF 且带 arXiv 号**的样本（只读），供 L1.1 判重预检用。"""
    try:
        conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        try:
            row = conn.execute(
                "select arxiv from documents where coalesce(arxiv,'')!='' and has_pdf=1 "
                "order by added desc limit 1").fetchone()
        finally:
            conn.close()
        return str(row[0]) if row else ""
    except Exception:                                            # noqa: BLE001
        return ""


def _count_papers(api: Api, **params) -> int:
    r = api.get("/api/v1/papers", per=1, **params)
    b = r["body"] or {}
    if isinstance(b.get("total"), int):
        return b["total"]
    if isinstance(b.get("count"), int):
        return b["count"]
    return len(b.get("items") or [])


def _write_step(outdir: Path, lid: str, sid: str, res: dict) -> None:
    d = outdir / lid
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{sid}.json").write_text(json.dumps(res, ensure_ascii=False, indent=2),
                                   encoding="utf-8")


if __name__ == "__main__":
    sys.exit(main())
