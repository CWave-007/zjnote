#!/usr/bin/env python3
"""按当前版面重译整篇（句级），写 sidecar。用法：
  python3 scripts/translate_doc.py <doc_id> [doc_id ...] [--pages 1-16] [--target zh]
"""
from __future__ import annotations
import sys, time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / ".pylibs"))

from zjnote.config import load_settings                    # noqa: E402
from zjnote.llm.client import LLM                         # noqa: E402
from zjnote.reading import layout, translate as tr        # noqa: E402


def parse_pages(spec: str) -> list[int]:
    a, _, b = spec.partition("-")
    lo = int(a)
    hi = int(b) if b else lo
    return list(range(lo, hi + 1))


def main(argv):
    opts = {"--pages", "--target"}
    docs, pages_spec, target = [], "", "zh"
    i = 0
    while i < len(argv):
        a = argv[i]
        if a in opts and i + 1 < len(argv):
            if a == "--pages":
                pages_spec = argv[i + 1]
            else:
                target = argv[i + 1]
            i += 2
            continue
        if not a.startswith("--"):
            docs.append(a)
        i += 1
    s = load_settings()
    t0 = time.time()
    with LLM(s) as llm:
        for doc in docs:
            total = int(layout.page_blocks(s, doc, 1, with_cont=False).get("pages") or 0)
            pages = parse_pages(pages_spec) if pages_spec else list(range(1, total + 1))
            print(f"== {doc}: {len(pages)} 页 → {target}")
            for p in pages:
                t1 = time.time()
                try:
                    res = tr.translate_page(s, llm, doc, p, target=target)
                except Exception as e:
                    print(f"   p{p} 失败 {type(e).__name__}: {e}")
                    continue
                if not res:
                    print(f"   p{p} 返回空（翻译链路异常），跳过落盘")
                    continue
                tr.write_sidecar(s, doc, p, res)
                st = res.get("stats") or {}
                print(f"   p{p} {time.time()-t1:5.1f}s blocks={st.get('blocks')} "
                      f"translated={st.get('translated')} cached={st.get('cached')} "
                      f"failed={st.get('failed')}", flush=True)
    print(f"总耗时 {time.time()-t0:.0f}s")


if __name__ == "__main__":
    main(sys.argv[1:])
