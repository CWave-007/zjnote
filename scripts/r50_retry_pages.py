#!/usr/bin/env python3
"""R50-B5 坏页复跑：备份侧车 → 产品块级路径 **force=True 绕缓存**重译 → 审计。

为什么 force：nanhuinfer 偶发不稳（乱码/半英半中），坏响应已进 llm_cache；不加 force 重跑会
命中同一缓存、复现同样坏结果。

用法：python3 scripts/r50_retry_pages.py --audit .work/r50/logs/quality-audit.json [--round 1]
"""
from __future__ import annotations
import argparse, json, shutil, sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from zjnote.config import load_settings          # noqa: E402
from zjnote.reading import translate as T        # noqa: E402
from zjnote.llm.client import LLM                # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--audit", default=".work/r50/logs/quality-audit.json")
    ap.add_argument("--round", type=int, default=1)
    ap.add_argument("--include-soft", action="store_true",
                    help="连软判据（疑似未译/过短）一起复跑；默认只复跑硬判据（乱码/explain_ver≠1）")
    a = ap.parse_args()
    s = load_settings()
    data = json.loads(Path(a.audit).read_text(encoding="utf-8"))
    items = [x for x in data.get("items") or [] if x.get("page")]
    if not getattr(a, "include_soft", False):
        items = [x for x in items if x.get("severity", "hard") == "hard"]
    log = Path(f".work/r50/logs/quality-retry-round{a.round}.jsonl")
    backup = Path(f".work/r50/backup-sidecars-round{a.round}")
    done = failed = 0
    with LLM(s) as llm, log.open("a", encoding="utf-8") as fh:
        for it in items:
            doc, page = it["doc"], int(it["page"])
            src = Path(s.data_dir) / "translations" / doc.replace("/", "__") / f"p{page}.json"
            rec = {"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "round": a.round,
                   "doc": doc, "page": page, "why": it.get("why")}
            try:
                if src.is_file():
                    dst = backup / doc.replace("/", "__") / f"p{page}.json"
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src, dst)
                res = T.translate_page(s, llm, doc, page, force=True, terms_wait=True)
                T.write_sidecar(s, doc, page, res)
                rec.update({"ok": True, "explain_ver": res.get("explain_ver"),
                            "target_sample": " ".join(str(b.get("target") or "")
                                                      for b in (res.get("blocks") or []))[:60]})
                done += 1
            except Exception as e:                             # noqa: BLE001
                msg = f"{type(e).__name__}: {str(e)[:200]}"
                rec.update({"ok": False, "error": msg})
                failed += 1
                # nanhuinfer 超时后进入 600s 熔断：同一进程里继续重试只会全部"直接跳过"，
                # 必须尽快退出本轮，交给外层等冷却后再开新进程（breaker 是进程内状态）。
                if "冷却期内" in msg or "breaker" in msg.lower():
                    fh.write(json.dumps(rec, ensure_ascii=False) + "\n"); fh.flush()
                    print(json.dumps({"round": a.round, "aborted": "provider_cooldown",
                                      "retried": done, "failed": failed}, ensure_ascii=False))
                    return 0
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n"); fh.flush()
    print(json.dumps({"round": a.round, "retried": done, "failed": failed,
                      "log": str(log), "backup": str(backup)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
