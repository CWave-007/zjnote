#!/usr/bin/env python3
"""全库精读笔记刷新（v1.19.0，R18-⑤ D4）——可断点续跑。

口径：
  · 只刷新机器小节（TL;DR/核心贡献/方法/结果/存疑与局限/可复用点/引用块）；
  · `与我的方向的关系`、`我的批注`、`日报视角（来源：…）` 等**非生成小节逐字保留**
    （实现见 `zjnote/ingest/notes_gen.py::merge_preserved`，基线见
     `data/qa/notes_keep_baseline.json`，门禁 W49）；
  · 进度写 `data/qa/notes_regen_done.txt`，重跑自动跳过已完成。

用法：
  python3 scripts/notes_regen_run.py                 # 处理全部剩余（后台跑）
  python3 scripts/notes_regen_run.py --limit 120     # 只处理 120 篇（分批）
  python3 scripts/notes_regen_run.py --workers 5
  python3 scripts/notes_regen_run.py --reindex       # 收口：重建这些篇的 note/meta 块
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / ".pylibs"))

from zjnote.config import load_settings          # noqa: E402
from zjnote.core import store                   # noqa: E402
from zjnote.ingest import notes_gen as G        # noqa: E402

DONE = ROOT / "data" / "qa" / "notes_regen_done.txt"
LOG = ROOT / "data" / "qa" / "notes_regen_fail.tsv"


def main() -> int:
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--workers", type=int, default=5)
    ap.add_argument("--reindex", action="store_true")
    args = ap.parse_args()
    s = load_settings()
    conn = store.connect(s)
    try:
        ids = [r["doc_id"] for r in conn.execute(
            "SELECT doc_id FROM documents WHERE note_path IS NOT NULL AND note_path!=''"
            " ORDER BY doc_id")]
    finally:
        conn.close()
    done = set(DONE.read_text(encoding="utf-8").split()) if DONE.exists() else set()
    todo = [d for d in ids if d not in done]
    if args.limit:
        todo = todo[: args.limit]
    if args.reindex:
        from zjnote.rag import index as idx
        n = 0
        for d in ids:
            try:
                idx.index_document(s, d)
                n += 1
            except Exception:
                pass
        print(json.dumps({"reindexed": n, "of": len(ids)}, ensure_ascii=False))
        return 0
    print(f"目标 {len(ids)} 篇 / 已完成 {len(done)} / 本次 {len(todo)}（并发 {args.workers}）",
          flush=True)
    if not todo:
        print(json.dumps({"remaining": 0}, ensure_ascii=False))
        return 0
    # 为什么不用 `regen_batch`（`ex.map` 保序消费）：实测卡在一篇病理 PDF 上时，
    # 后面已完成的任务全部积压、进度不再打印、done 文件也写不出来（第 9 轮实测卡了 20 分钟）。
    # 改成**分块 + as_completed**：谁先完成谁先记账，单篇卡死只影响自己（块级超时 600s）。
    from concurrent.futures import ThreadPoolExecutor, as_completed
    t0 = time.time()
    wrote: list[str] = []
    fails: list[dict] = []
    stats: dict[str, int] = {}
    CHUNK = 40
    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as ex:
        for i in range(0, len(todo), CHUNK):
            chunk = todo[i:i + CHUNK]
            futs = {ex.submit(G.generate_note, s, d, force=True, index=False): d for d in chunk}
            try:
                for fut in as_completed(futs, timeout=300):
                    d = futs[fut]
                    try:
                        r = fut.result()
                        st = str(r.get("status", "?"))
                    except Exception as e:                       # noqa: BLE001
                        st = f"error: {type(e).__name__}: {str(e)[:80]}"
                        r = {}
                    key = st.split(":")[0]
                    stats[key] = stats.get(key, 0) + 1
                    if key == "written":
                        wrote.append(d)
                        with DONE.open("a", encoding="utf-8") as f:
                            f.write(d + "\n")
                    else:
                        fails.append({"doc_id": d, "status": st})
            except TimeoutError:
                print(f"  ! 块 {i // CHUNK} 有任务超时（>300s），跳过剩余", flush=True)
                for fut, d in futs.items():
                    if not fut.done():
                        fails.append({"doc_id": d, "status": "timeout"})
            done_n = sum(stats.values())
            print(f"  [{time.strftime('%H:%M:%S')}] {done_n}/{len(todo)} 成功 "
                  f"{stats.get('written', 0)}", flush=True)
    if fails:
        with LOG.open("a", encoding="utf-8") as f:
            for x in fails:
                f.write(f"{x.get('doc_id')}\t{x.get('status')}\n")
    print(json.dumps({"total": len(todo), "stats": stats,
                      "marked_done": len(wrote), "fail": len(fails),
                      "seconds": round(time.time() - t0, 1)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
