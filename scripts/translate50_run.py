#!/usr/bin/env python3
"""50 篇代表文献的全量翻译（v1.19.0，R18-⑥，可断点续跑）。

- 读 `data/qa/translate50.txt`（选片脚本产出）；
- 已完成（该篇所有页都有 sidecar）的跳过；`data/qa/translate50_done.txt` 记录已处理；
- 走 `translate_page_sentences`（阅读器主路径），**按当前配置跳过参考文献/附录**；
- 每篇打印页数与跳过统计，便于核对 W50 语义在真实翻译里生效。
用法：python3 scripts/translate50_run.py [--limit 3] [--pages 0]
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / ".pylibs"))

from zjnote.config import load_settings      # noqa: E402
from zjnote.llm.client import LLM           # noqa: E402
from zjnote.reading import layout as L      # noqa: E402
from zjnote.reading import translate as T   # noqa: E402


def main() -> int:
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=3, help="本次处理几篇")
    ap.add_argument("--pages", type=int, default=0, help="每篇最多几页（0=全部）")
    ap.add_argument("--shard", default="", help="分片 i/k（并行跑：只处理 todo[i::k]）")
    args = ap.parse_args()
    s = load_settings()
    lst = (ROOT / "data" / "qa" / "translate50.txt").read_text(encoding="utf-8").split()
    done_f = ROOT / "data" / "qa" / "translate50_done.txt"
    done = set(done_f.read_text(encoding="utf-8").split()) if done_f.exists() else set()
    todo = [d for d in lst if d not in done]
    if args.shard:
        i, k = (int(x) for x in args.shard.split("/"))
        todo = todo[i::k]
        print(f"分片 {i}/{k}：本次分到 {len(todo)} 篇", flush=True)
    print(f"总 {len(lst)} 篇，已完成 {len(done)}，本次处理 {min(args.limit, len(todo))} 篇",
          flush=True)
    rc = 0
    with LLM(s) as llm:
        for doc in todo[: args.limit]:
            t0 = time.time()
            pb = L.page_blocks(s, doc, 1)
            n = int(pb.get("pages") or 0)
            limit = args.pages or n
            pages_done = 0
            skipped_ref = skipped_app = 0
            for p in range(1, limit + 1):
                side = T.sidecar_path(s, doc, p)
                if side.is_file():
                    pages_done += 1
                    continue
                try:
                    res = T.translate_page_sentences(s, llm, doc, p)
                    T.write_sidecar(s, doc, p, res)
                    st = res.get("stats") or {}
                    skipped_ref += sum(1 for b in res.get("blocks") or []
                                       if b.get("skip_reason") == "reference")
                    skipped_app += sum(1 for b in res.get("blocks") or []
                                       if b.get("skip_reason") == "appendix")
                    pages_done += 1
                except Exception as e:                       # noqa: BLE001
                    print(f"  ! {doc} p{p}: {type(e).__name__}: {str(e)[:80]}", flush=True)
                    rc = 1
            with done_f.open("a", encoding="utf-8") as f:
                f.write(doc + "\n")
            print(f"  ✓ {doc} {pages_done}/{n} 页 · 跳过 参考文献 {skipped_ref} / 附录 "
                  f"{skipped_app} 块 · {round(time.time() - t0, 1)}s", flush=True)
    left = len([d for d in lst if d not in (set(done_f.read_text(encoding='utf-8').split())
                                            if done_f.exists() else set())])
    print(json.dumps({"remaining": left}, ensure_ascii=False))
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
