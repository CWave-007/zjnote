#!/usr/bin/env python3
"""export_bib.py —— 导出 bib/domains/<domain>.bib（聚合本域全部 ref.bib 条目）。

用法：
  python3 export_bib.py                    # 全部 domain
  python3 export_bib.py --domain optical-interconnect
规范真源：§7 bib/domains/<domain>.bib 由脚本按 tag 过滤生成，非真源。
"""
from __future__ import annotations

import argparse
import sys

import common
from cite import _all_metas, _render_bibtex


def main(argv=None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--domain", default=None, help="只导出指定 domain")
    args = p.parse_args(argv)

    metas = _all_metas().values()
    seen_keys: set = set()
    by_domain: dict[str, list[str]] = {}
    for meta in metas:
        dk = (meta.get("domain", ""), meta.get("id", ""))
        if dk in seen_keys:
            continue
        seen_keys.add(dk)
        dom = meta.get("domain", "")
        if args.domain and dom != args.domain:
            continue
        by_domain.setdefault(dom, []).append(_render_bibtex(meta))

    common.BIB_DIR.mkdir(parents=True, exist_ok=True)
    (common.BIB_DIR / "domains").mkdir(parents=True, exist_ok=True)
    for dom, entries in by_domain.items():
        # 去重关键：同一 bibkey 只保留一次
        seen = set()
        uniq = []
        for e in entries:
            k = e.split("{", 1)[1].split(",", 1)[0] if "{" in e else e
            if k in seen:
                continue
            seen.add(k)
            uniq.append(e)
        target = common.BIB_DIR / "domains" / f"{dom}.bib"
        target.write_text("\n\n".join(uniq) + "\n", encoding="utf-8")
        print(f"{target.relative_to(common.ROOT)}: {len(uniq)} 条")
    return 0


if __name__ == "__main__":
    sys.exit(main())
