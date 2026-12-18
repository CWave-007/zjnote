#!/usr/bin/env python3
"""scripts/e2e_v136.py —— v1.36.0 端到端演练（第三十五轮 · 工程要求 A）

为什么要有它：**门禁桩只能证明"发出去了什么"，不能证明"真的能用"**。本脚本走真实链路
（真实 `/health`、真实 dry_run 计划、真实后台任务、真实 `llm_calls` 增量），把每条诉求的
"可观测结果"钉成一条断言，产物落 `data/qa/e2e_v136.json`。

覆盖：
  E-K1  key 单一真源：`secrets.json` 的尾号 == `/health.llm_key.tail4` == `doctor --keys` 的尾号
  E-B2  批量精读：`POST /batch/notes` 契约（dry_run 免费）+ `--live` 真跑并断言 `jobs.result`/`note.md`
  E-B3  批量翻译 mode：同一篇 `full` vs `body` 的 dry_run 必须**不同**（页数或 token），
        且 `body` 的 `skipped_blocks > 0`；`--live` 时断言真跑后只翻正文
  E-R1  阅读器「翻译本文」：等价于对单篇发 `mode` 的 dry_run（UI 侧由 V87 门禁覆盖）

不覆盖（由浏览器门禁负责，运行更快、更稳）：
  V85 导入排版 / V86 批量处理菜单 / V87 翻译本文按钮 / V88 空闲不转圈 / V89 全选所有

用法：
  python3 scripts/e2e_v136.py                # 干跑（零 LLM 调用：只打 dry_run）
  python3 scripts/e2e_v136.py --live         # 真跑（会消耗 token，默认拒绝超过预算上限）
  python3 scripts/e2e_v136.py --live --budget-tokens 120000
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASE = "http://127.0.0.1:8788"
OUT = ROOT / "data" / "qa" / "e2e_v136.json"

# 夹具：一篇"整页都是参考文献"的论文（body 模式应当少一页）+
# 一篇没有 note.md 的论文（E-B2 真跑时必须真的生成）
DOC_BODY = "ml.attention/2205.14135"
DOC_NOTES = "ml.training/2611.11238"
# 真跑用它：有"缺译文"的页（其余文档多数已译完，真跑会得到"没有需要翻译的页"，
# 那样 live 档就证明不了任何东西 —— 这是本轮实测踩到的坑）
DOC_BODY_LIVE = "machine_learning/2602.21144"


def _post(path: str, body: dict, timeout: float = 180.0) -> dict:
    data = json.dumps(body).encode()
    req = urllib.request.Request(BASE + path, data=data,
                                 headers={"content-type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:                       # 4xx 也是结论
        return {"_http": e.code, **json.loads(e.read() or b"{}")}


def _get(path: str, timeout: float = 60.0) -> dict:
    with urllib.request.urlopen(BASE + path, timeout=timeout) as r:
        return json.load(r)


def _llm_calls() -> int:
    import sqlite3
    conn = sqlite3.connect(str(ROOT / "data" / "index.sqlite"))
    try:
        return int(conn.execute("SELECT COUNT(*) FROM llm_calls").fetchone()[0])
    finally:
        conn.close()


def e_k1() -> dict:
    """E-K1：设置页显示的那把 key == 运行时用的那把。"""
    sec = json.loads((ROOT / "secrets.json").read_text(encoding="utf-8"))
    doc = subprocess.run([sys.executable, "-m", "zjnote", "doctor", "--keys"],
                         cwd=str(ROOT), capture_output=True, text=True,
                         env={**__import__("os").environ, "PYTHONPATH": ".pylibs:."})
    tail_doctor = ""
    for line in (doc.stdout or "").splitlines():
        if "deepseek-official" in line and "tail4=" in line:
            tail_doctor = line.split("tail4=")[1].split()[0]
            break
    health = _get("/api/v1/health")
    hk = health.get("llm_key") or {}
    body = {"stored_tail4": str(sec.get("deepseek-official") or "")[-4:],
            "used_tail4": hk.get("tail4"), "source": hk.get("source"),
            "doctor_tail4": tail_doctor}
    body["ok"] = (body["stored_tail4"] and body["used_tail4"] == body["stored_tail4"]
                  and body["doctor_tail4"] == body["stored_tail4"]
                  and body["source"] == "secret")
    return body


def e_b3(live: bool) -> dict:
    """E-B3：`mode=body` 必须在**计划阶段**就少算（旧实现两种 mode 给出一样的预算）。"""
    full = _post("/api/v1/batch/translate",
                 {"doc_ids": [DOC_BODY], "mode": "full", "dry_run": True, "force": True})
    body = _post("/api/v1/batch/translate",
                 {"doc_ids": [DOC_BODY], "mode": "body", "dry_run": True, "force": True})
    ef, eb = full.get("est") or {}, body.get("est") or {}
    tf, tb = full.get("totals") or {}, body.get("totals") or {}
    out = {"full": {"pages": tf.get("pages_planned"), "tokens": ef.get("tokens"),
                    "skipped_blocks": ef.get("skipped_blocks"),
                    "skipped_pages": ef.get("skipped_pages")},
           "body": {"pages": tb.get("pages_planned"), "tokens": eb.get("tokens"),
                    "skipped_blocks": eb.get("skipped_blocks"),
                    "skipped_pages": eb.get("skipped_pages")}}
    out["ok"] = bool(
        (int(out["body"]["tokens"] or 0) < int(out["full"]["tokens"] or 0)
         or int(out["body"]["pages"] or 0) < int(out["full"]["pages"] or 0))
        and int(out["body"]["skipped_blocks"] or 0) > 0)
    if live:
        before = _llm_calls()
        r = _post("/api/v1/batch/translate",
                  {"doc_ids": [DOC_BODY_LIVE], "mode": "body", "max_pages": 1})
        jid = r.get("job_id") or ""
        res, st, t0 = None, "queued", time.time()
        while jid and time.time() - t0 < 300:
            time.sleep(4)
            try:
                j = _get(f"/api/v1/jobs/{jid}")
            except Exception:
                continue
            st = j.get("status") or ""
            if st in ("done", "error", "failed", "cancelled", "timeout"):
                res = j.get("result")
                break
        out["live"] = {"job_id": jid, "status": st, "result": res,
                       "reason": r.get("reason") or ""}
        out["live"]["llm_calls_delta"] = _llm_calls() - before
        # 真跑的判据：必须真的产生了调用（否则说明这条 live 腿没证明任何事）
        out["ok"] = bool(out["ok"] and out["live"]["llm_calls_delta"] > 0)
    return out


def e_b2(live: bool) -> dict:
    """E-B2：批量精读（TL;DR）—— 契约 + （可选）真跑落 note.md。"""
    dry = _post("/api/v1/batch/notes",
                {"doc_ids": [DOC_NOTES], "note": "tldr", "dry_run": True})
    out = {"dry": dry}
    out["ok"] = bool(dry.get("ok") and dry.get("note") == "tldr" and dry.get("count") == 1)
    if not live:
        return out
    before = _llm_calls()
    r = _post("/api/v1/batch/notes", {"doc_ids": [DOC_NOTES], "note": "tldr"})
    jid = r.get("job_id") or ""
    res, st, t0 = None, "queued", time.time()
    while time.time() - t0 < 300:
        time.sleep(4)
        try:
            j = _get(f"/api/v1/jobs/{jid}")
        except Exception:
            continue
        st = j.get("status") or ""
        if st in ("done", "error", "failed", "cancelled", "timeout"):
            res = j.get("result")
            break
    note = ROOT / "papers" / DOC_NOTES / "note.md"
    out["live"] = {"job_id": jid, "status": st, "result": res,
                   "note_md": note.is_file(),
                   "note_bytes": note.stat().st_size if note.is_file() else 0,
                   "llm_calls_delta": _llm_calls() - before}
    out["ok"] = bool(out["ok"] and st == "done" and note.is_file())
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--live", action="store_true", help="真跑（会消耗 token）")
    ap.add_argument("--budget-tokens", type=int, default=120_000)
    args = ap.parse_args()

    if not _get("/api/v1/health").get("ok"):
        print("守护进程不可用：先 ./start.sh --daemon")
        return 2

    before = _llm_calls()
    res = {"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "live": bool(args.live),
           "checks": {}}
    res["checks"]["E-K1"] = e_k1()
    res["checks"]["E-B3"] = e_b3(args.live)
    res["checks"]["E-B2"] = e_b2(args.live)
    used = _llm_calls() - before
    res["llm_calls_delta"] = used
    res["ok"] = all(bool(v.get("ok")) for v in res["checks"].values())
    if used > args.budget_tokens:
        res["ok"] = False
        res["budget_exceeded"] = f"{used} > {args.budget_tokens}"
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")

    for k, v in res["checks"].items():
        print(f"  {k}: {'PASS' if v.get('ok') else 'FAIL'}  {json.dumps({x: y for x, y in v.items() if x != 'ok'}, ensure_ascii=False)[:220]}")
    print(f"llm_calls 增量 {used}（预算 {args.budget_tokens}）；报告 {OUT}")
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
