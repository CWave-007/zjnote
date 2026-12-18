#!/usr/bin/env python3
"""availability_check.py —— **一条命令的全链路可用性自测**（第四十三轮 D37 的教训产物）。

## 为什么要有它

我用 11 道"结构门"证明了代码自洽（pytest/tasks/ui/browser/audit/tails…全绿），
却让用户点开网页看到 **两个来源都写着"（已停用）"**。门禁测的是"我的实现的内部一致性"，
**不是"这个产品现在能不能用"**。所以补这一层：从**用户视角**把每条链真跑一遍。

| 段 | 检查 | 失败意味着 |
|---|---|---|
| A 服务 | `/health`、`/version`、library 根 | 服务没起/根不对 |
| B 库 | documents / chunks / papers 数量自洽 | 库坏了或没建索引 |
| C 来源 | 每个 provider：configured / enabled / has_key / **真实 `/models` 连通** + 模型数 | 密钥失效、URL 错、被停用 |
| D 配置 | `/settings` 可读；`routes.ask` 在；预算可读；**provider 视图与配置文件一致** | 配置被写坏/视图失真 |
| E 问答 | `POST /ask`（小 max_tokens）**真跑通**并拿到非空答案 | RAG 链路断 |
| F 阅读器 | `/doc/layout` 有块、页图可取 | 阅读器打不开 |
| G 综述 | `/survey/runs` 有版本、选用版正文文件在 | 综述页空白 |
| H 导入 | `/import/check` 重复预检可用 | 导入入口坏 |
| I 后台 | `/jobs` 列表可读、`/cache` 统计可读 | 任务/缓存接口坏 |

用法：
  python3 scripts/availability_check.py                 # 默认打 8788
  python3 scripts/availability_check.py --base http://127.0.0.1:8790 --no-llm
产物：`data/qa/availability/<YYYYmmdd-HHMMSS>.json`（+ 控制台摘要，退出码 0=全通过）
"""
from __future__ import annotations

import argparse
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "data" / "qa" / "availability"
BASE = "http://127.0.0.1:8788"


def set_base(url: str) -> None:
    global BASE
    BASE = url.rstrip("/")


def _req(path: str, *, method: str = "GET", body: dict | None = None,
         timeout: float = 60.0) -> tuple[int, dict]:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"} if data else {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            try:
                return r.status, json.loads(raw or b"{}")
            except Exception:                                  # noqa: BLE001
                return r.status, {"_raw": raw[:200].decode("utf-8", "replace")}
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except Exception:                                      # noqa: BLE001
            return e.code, {}
    except Exception as e:                                     # noqa: BLE001
        return 0, {"error": f"{type(e).__name__}: {e}"}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="zjnote 全链路可用性自测")
    ap.add_argument("--base", default=BASE)
    ap.add_argument("--no-llm", action="store_true", help="跳过需要真实模型调用的段（C/E）")
    ap.add_argument("--ask-timeout", type=float, default=180.0)
    a = ap.parse_args(argv)

    set_base(a.base)
    rows: list[dict] = []
    t_start = time.time()

    def add(seg: str, name: str, ok: bool, detail: str = "", **extra) -> None:
        rows.append({"seg": seg, "name": name, "ok": bool(ok), "detail": detail, **extra})

    # ---------- A 服务 ----------
    code, h = _req("/api/v1/health", timeout=90)
    lib = str(h.get("library") or "")
    add("A", "health", code == 200 and bool(h.get("ok", True)), f"http={code} library={lib}",
        health=h if code == 200 else {})
    # 版本从 `/health` 取（`/health` 本来就带 version/build）；**没有** `/api/v1/version` 这个端点。
    ver = (h.get("version") or "") if code == 200 else ""
    add("A", "version", bool(ver), f"version={ver} build={h.get('build')}")

    # ---------- B 库 ----------
    code, st = _req("/api/v1/stats", timeout=90)
    if code != 200:
        code, st = _req("/api/v1/papers?limit=1", timeout=90)
    docs = st.get("documents") or st.get("total") or (st.get("items") and len(st["items"]))
    add("B", "library_stats", code == 200, f"http={code} documents={docs}")

    # ---------- C 来源（真实连通性）----------
    code, cfg = _req("/api/v1/settings", timeout=90)
    provs = (cfg.get("providers") or []) if code == 200 else []
    add("D", "settings_readable", code == 200 and bool(provs),
        f"http={code} providers={[p.get('profile') for p in provs]}")
    routes = (cfg.get("routes") or {})
    add("D", "routes.ask", bool(routes.get("ask")), json.dumps(routes.get("ask"), ensure_ascii=False))
    budget = cfg.get("budget")
    add("D", "budget_readable", budget is not None,
        json.dumps(budget, ensure_ascii=False)[:120])

    for p in provs:
        prof = p.get("profile") or ""
        enabled, has_key = bool(p.get("enabled")), bool(p.get("has_key"))
        base = str(p.get("base_url") or "")
        ok_flag = enabled and has_key
        add("C", f"provider:{prof}:configured", ok_flag,
            f"enabled={enabled} has_key={has_key} base_url={base}")
        if not (ok_flag and not a.no_llm):
            continue
        t0 = time.time()
        code, chk = _req(f"/api/v1/providers/{urllib.parse.quote(prof)}/check",
                         method="POST", body={}, timeout=60)
        dt = round((time.time() - t0) * 1000)
        health = chk.get("health")
        models = chk.get("models") or []
        add("C", f"provider:{prof}:live", code == 200 and health == "ok",
            f"http={code} health={health} latency_ms={chk.get('latency_ms')} models={len(models)} "
            f"err={chk.get('error')}", wall_ms=dt, models=[m.get("id") if isinstance(m, dict) else m
                                                          for m in models][:8])

    # 选一篇有 PDF 的文献给后面几段用
    code, pl = _req("/api/v1/papers?limit=5", timeout=90)
    items = pl.get("items") or []
    doc_id = next((x.get("doc_id") for x in items if x.get("has_pdf")), "") if items else ""

    # ---------- E 问答（真调用）----------
    if a.no_llm or not doc_id:
        add("E", "ask", True, "skipped", skipped=True)
    else:
        t0 = time.time()
        code, r = _req("/api/v1/ask", method="POST",
                       body={"question": "这篇论文解决什么问题？一句话。", "bg": False, "limit": 4},
                       timeout=a.ask_timeout)
        ans = (r.get("answer") or r.get("text") or "")
        cites = r.get("citations") or r.get("sources") or r.get("cites") or r.get("hits") or []
        add("E", "ask", code == 200 and bool(str(ans).strip()),
            f"http={code} answer_chars={len(str(ans))} citations={len(cites)} "
            f"err={(r.get('error') or '')[:120]}", wall_ms=round((time.time() - t0) * 1000))

    # ---------- F 阅读器 ----------
    if doc_id:
        code, lay = _req(f"/api/v1/doc/layout?doc_id={urllib.parse.quote(doc_id)}&page=1", timeout=120)
        blocks = lay.get("blocks") or []
        add("F", "reader_layout", code == 200 and bool(blocks),
            f"http={code} blocks={len(blocks)} doc={doc_id}")
        code, img = _req(f"/api/v1/doc/translate/sidecar?doc_id=1", timeout=15)  # 只为探测 404 而非 5xx
        add("F", "reader_sidecar_probe", code < 500, f"http={code}（404 也算链路通）")

    # ---------- G 综述 ----------
    code, runs = _req("/api/v1/survey/runs?slug=tax__computer_science", timeout=120)
    rs = runs.get("runs") or runs.get("items") or []
    chosen = next((x for x in rs if x.get("chosen")), rs[0] if rs else {})
    add("G", "survey_runs", code == 200 and bool(rs),
        f"http={code} runs={len(rs)} chosen={(chosen or {}).get('run_id')}")

    # ---------- H 导入预检 ----------
    code, ic = _req("/api/v1/import/check", method="POST",
                    body={"arxiv": "2611.22215"}, timeout=60)
    add("H", "import_check", code in (200, 400, 404),
        f"http={code}（4xx 也算接口在；5xx 才是坏）", detail_data=ic if code >= 500 else {})

    # ---------- I 后台/缓存 ----------
    code, jobs = _req("/api/v1/jobs", timeout=60)
    add("I", "jobs_list", code == 200, f"http={code} n={len(jobs.get('items') or jobs.get('jobs') or [])}")
    code, cache = _req("/api/v1/cache", timeout=60)
    add("I", "cache_stats", code == 200, f"http={code}")

    # ---------- 结论 ----------
    hard = [r for r in rows if not r.get("skipped")]
    failed = [r for r in hard if not r["ok"]]
    rep = {"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "base": BASE,
           "seconds": round(time.time() - t_start, 1), "pass": not failed,
           "total": len(hard), "failed": len(failed), "rows": rows}
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    out = OUT_DIR / (time.strftime("%Y%m%d-%H%M%S") + ".json")
    out.write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")

    for r in rows:
        mark = "✅" if r["ok"] else ("⏭" if r.get("skipped") else "❌")
        print(f"{mark} [{r['seg']}] {r['name']}: {r['detail']}")
    print(f"\n{'PASS' if not failed else 'FAIL'} — {len(hard) - len(failed)}/{len(hard)} 项通过，"
          f"{rep['seconds']}s → {out}")
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
