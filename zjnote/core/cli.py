"""引用输出子命令：GB/T 7714 / BibTeX / IEEE / APA，支持批量与整域导出。

研究者的高频动作是"把这批文献的参考文献表复制走"，所以这里必须能在 CLI 里一口气拿到，
而不是只能一条条在界面里点。
"""
from __future__ import annotations

import json
from pathlib import Path

from zjnote.config import load_settings


def register(sub) -> None:
    p = sub.add_parser("cite", help="引用渲染（GB/T 7714 / BibTeX / IEEE / APA）")
    p.add_argument("--keys", nargs="+", help="论文 key：doc_id / paper-id / bibkey 都可")
    p.add_argument("--style", default="gbt7714",
                   choices=["gbt7714", "bibtex", "ieee", "apa"])
    p.add_argument("--domain", help="整域导出")
    p.add_argument("--all", action="store_true", help="全库导出")
    p.add_argument("--out", help="写到文件（默认打印到终端）")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=_cite)

    e = sub.add_parser("bib", help="导出 bib/domains/<domain>.bib（复用 v0.1 export_bib）")
    e.add_argument("--apply", action="store_true")
    e.set_defaults(func=_bib)


def _cite(args) -> int:
    from zjnote.core import cite as cite_mod
    from zjnote.core import files as F

    s = load_settings()
    keys: list[str] = list(args.keys or [])
    if args.all:
        keys = cite_mod.all_doc_ids(s)
    elif args.domain:
        keys = [F.doc_id(d, str(m.get("id") or p.name))
                for d, p, m in F.iter_documents(s) if d == args.domain]
    if not keys:
        print("需要 --keys / --domain / --all 之一")
        return 2
    resolved = []
    missing = []
    for k in keys:
        did = cite_mod.find_doc_id(s, k) if "/" not in k or k.count("/") == 1 else None
        if did is None:
            did = cite_mod.find_doc_id(s, k)
        (resolved if did else missing).append(did if did else k)
    lines = [cite_mod.render_one(s, did, args.style) for did in resolved]
    if args.json:
        print(json.dumps({"style": args.style, "count": len(lines), "lines": lines,
                          "missing": missing}, ensure_ascii=False, indent=2))
    else:
        text = "\n\n".join(lines) if args.style == "bibtex" else "\n".join(
            f"[{i}] {ln}" for i, ln in enumerate(lines, 1))
        if args.out:
            Path(args.out).write_text(text + "\n", encoding="utf-8")
            print(f"已写出 {len(lines)} 条 → {args.out}")
        else:
            print(text)
        if missing:
            print(f"\n⚠ 未匹配到 {len(missing)} 个 key：{missing[:5]}", flush=True)
    return 0 if resolved else 1


def _bib(args) -> int:
    import subprocess
    import sys

    s = load_settings()
    legacy = s.library_root / "scripts" / "export_bib.py"
    if not legacy.exists():
        print(f"找不到 v0.1 导出脚本：{legacy}")
        return 2
    cmd = [sys.executable, str(legacy)] + ([] if args.apply else [])
    proc = subprocess.run(cmd, cwd=str(legacy.parent), capture_output=True, text=True)
    print((proc.stdout or "").strip()[-2000:])
    if proc.returncode != 0:
        print((proc.stderr or "")[-800:], file=sys.stderr)
    return proc.returncode
