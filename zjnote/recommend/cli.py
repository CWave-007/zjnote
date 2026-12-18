"""recommend 子命令：run / today / profile。"""
from __future__ import annotations

import json

from zjnote.config import load_settings


def register(sub) -> None:
    p = sub.add_parser("recommend", help="每日推荐与画像")
    ps = p.add_subparsers(dest="recommend_cmd", required=True)

    r = ps.add_parser("run")
    r.add_argument("--limit", type=int, default=8)
    r.add_argument("--force", action="store_true")
    r.add_argument("--use-web", action="store_true", help="（预留）联网探索通道")
    r.set_defaults(func=_run)

    ps.add_parser("today").set_defaults(func=_today)

    pf = ps.add_parser("profile")
    pf.add_argument("--set-domains")
    pf.add_argument("--set-keywords")
    pf.add_argument("--list", action="store_true")
    pf.add_argument("--rm")
    pf.set_defaults(func=_profile)


def _run(args) -> int:
    from zjnote.recommend import rank
    d = rank.run_daily(load_settings(), limit=args.limit, force=args.force,
                       use_web=args.use_web)
    print(json.dumps({k: v for k, v in d.items() if k != "items"}, ensure_ascii=False, indent=2))
    for it in d.get("items") or []:
        print(f"- [{it['score']:.3f}] {it['title'][:80]}")
        if it.get("tldr"):
            print(f"    {it['tldr']}")
    return 0


def _today(args) -> int:
    from zjnote.recommend import rank
    d = rank.today(load_settings())
    print(json.dumps({k: v for k, v in d.items() if k != "items"}, ensure_ascii=False, indent=2))
    for it in d.get("items") or []:
        print(f"- {it['title'][:80]}")
        if it.get("tldr"):
            print(f"    {it['tldr']}")
    return 0


def _profile(args) -> int:
    from zjnote.recommend import profile as P
    s = load_settings()
    if args.set_domains:
        P.upsert(s, "stated", "domains", [d.strip() for d in args.set_domains.split(",") if d.strip()])
    if args.set_keywords:
        P.upsert(s, "stated", "keywords",
                 [k.strip() for k in args.set_keywords.replace("，", ",").split(",") if k.strip()])
    if args.rm:
        print("deleted" if P.delete(s, args.rm) else "未找到")
    for e in P.list_entries(s):
        print(f"{e['entry_id']} [{e['kind']}] {e['key']} = "
              f"{json.dumps(e['value'], ensure_ascii=False)[:120]} conf={e['confidence']}")
    print("\n生效画像（问答/推荐只读 stated+confirmed）：")
    print(json.dumps(P.effective(s), ensure_ascii=False, indent=1)[:800])
    return 0
