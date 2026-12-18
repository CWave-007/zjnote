#!/usr/bin/env python3
"""v1.53.10 全库翻译侧车重生成（真入口 zjnote；existing sidecar pages；可断点续跑）。

- 只处理 `data/translations/*/p*.json` 已有页（默认 174 docs / 3,594 页）；
- 每个 doc 一个 worker；失败页在第二轮重试一次；
- `--resume` 跳过 out 里已 ok 的 doc；`ZJNOTE_NO_BREAKER=1` 建议由启动方设置；
- 结果逐 doc 追加 JSONL（可审计：ok/failed/pages/ms/error）。
"""
from __future__ import annotations
import argparse, json, os, sys, time, traceback
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def _pages_for(settings, doc):
    d = Path(settings.data_dir) / "translations" / doc.replace("/", "__")
    out = []
    if d.is_dir():
        for f in d.glob("p*.json"):
            try:
                out.append(int(f.stem[1:]))
            except Exception:
                pass
    return sorted(set(out))


def _work(args):
    doc, only_pages = args
    os.environ.setdefault("ZJNOTE_NO_BREAKER", "1")
    from zjnote.config import load_settings
    from zjnote.ingest import import_ as imp
    s = load_settings()
    pages = sorted(set(only_pages)) if only_pages else _pages_for(s, doc)
    t0 = time.time()
    rec = {"doc": doc, "pages": len(pages), "ok": 0, "failed": [], "ms": 0}
    try:
        r = imp.translate_all_pages(s, doc, target="zh", pages=pages)
        rec["ok"] = len(r.get("ok_pages") or [])
        rec["failed"] = r.get("failed_pages") or []
    except Exception as e:
        rec["error"] = f"{type(e).__name__}: {str(e)[:200]}"
        traceback.print_exc()
    rec["ms"] = round((time.time() - t0) * 1000)
    return rec


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--workers", type=int, default=7)
    ap.add_argument("--out", default="<repo>/.work/v153/regen-full/trans.jsonl")
    ap.add_argument("--only", default="")
    ap.add_argument("--retry-failed", action="store_true", help="只重试 out 里 failed 的 doc")
    ap.add_argument("--pages-file", default="", help="只重生成这些页（doc#pN 每行一个）")
    a = ap.parse_args()
    os.environ.setdefault("ZJNOTE_NO_BREAKER", "1")
    from zjnote.config import load_settings
    s = load_settings()
    only_map = {}
    if a.pages_file:
        for line in Path(a.pages_file).read_text(encoding="utf-8").splitlines():
            if "#p" in line:
                d, pg = line.rsplit("#p", 1); only_map.setdefault(d, set()).add(int(pg))
    if a.only:
        docs = [x.strip() for x in a.only.split(",") if x.strip()]
    elif only_map:
        docs = sorted(only_map)
    else:
        docs = sorted(p.name.replace("__", "/") for p in (Path(s.data_dir) / "translations").iterdir()
                      if p.is_dir())
    out = Path(a.out)
    done_ok, done_failed = set(), set()
    if out.is_file():
        for line in out.read_text(encoding="utf-8").splitlines():
            try:
                r = json.loads(line)
            except Exception:
                continue
            if r.get("error") or r.get("failed"):
                done_failed.add(r.get("doc"))
            else:
                done_ok.add(r.get("doc"))
    if a.retry_failed:
        todo = [d for d in docs if d in done_failed]
    else:
        todo = [d for d in docs if d not in done_ok]
    print(f"docs_total={len(docs)} already_ok={len(done_ok)} failed_before={len(done_failed)} "
          f"todo={len(todo)} workers={a.workers}", flush=True)
    t0 = time.time(); done = 0; ok_pages = 0; failed = []
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "a", encoding="utf-8") as fo, ProcessPoolExecutor(max_workers=a.workers) as ex:
        futs = {ex.submit(_work, (d, sorted(only_map.get(d, ())) if only_map else [])): d for d in todo}
        for fu in as_completed(futs):
            rec = fu.result(); done += 1; ok_pages += rec["ok"]
            failed += [f"{rec['doc']}#p{p}" for p in rec["failed"]]
            fo.write(json.dumps(rec, ensure_ascii=False) + "\n"); fo.flush()
            if done % 5 == 0 or rec.get("error") or rec.get("failed"):
                print(f"[{done}/{len(todo)}] ok_pages={ok_pages} failed={len(failed)} "
                      f"elapsed={round(time.time()-t0)}s last={rec['doc']} {rec['ok']}p "
                      f"{rec['ms']}ms {rec.get('error','')}", flush=True)
    print(f"DONE docs={done} ok_pages={ok_pages} failed={len(failed)} elapsed={round(time.time()-t0)}s",
          flush=True)
    print("failed:", failed[:80], flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
