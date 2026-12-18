"""notes 子命令：list / add / rm / sync / gen（LLM 精读笔记）。"""
from __future__ import annotations

import json

from zjnote.config import load_settings


def register(sub) -> None:
    p = sub.add_parser("notes", help="用户笔记")
    ps = p.add_subparsers(dest="notes_cmd", required=True)

    ls = ps.add_parser("list")
    ls.add_argument("--doc")
    ls.add_argument("--kind")
    ls.set_defaults(func=_list)

    ad = ps.add_parser("add")
    ad.add_argument("--doc", required=True)
    ad.add_argument("--text", required=True)
    ad.add_argument("--kind", default="note", choices=["note", "excerpt"])
    ad.add_argument("--page", type=int)
    ad.add_argument("--quote")
    ad.set_defaults(func=_add)

    rm = ps.add_parser("rm")
    rm.add_argument("--id", required=True)
    rm.set_defaults(func=_rm)

    sy = ps.add_parser("sync")
    sy.add_argument("--doc")
    sy.set_defaults(func=_sync)

    gen = ps.add_parser("gen", help="用 LLM 生成/重写某篇的精读笔记")
    gen.add_argument("--doc", required=True)
    gen.add_argument("--force", action="store_true")
    gen.set_defaults(func=_gen)


def _list(args) -> int:
    from zjnote.notes import service as S
    for n in S.list_notes(load_settings(), doc_id=args.doc, kind=args.kind):
        print(f"{n['note_id']} [{n['kind']}] {n['doc_id']} p.{n.get('page')} :: "
              f"{(n.get('content') or '')[:60]}")
    return 0


def _add(args) -> int:
    from zjnote.notes import service as S
    n = S.create(load_settings(), doc_id=args.doc, content=args.text, kind=args.kind,
                 page=args.page, quote=args.quote)
    print(json.dumps(n, ensure_ascii=False, indent=2))
    return 0


def _rm(args) -> int:
    from zjnote.notes import service as S
    print("deleted" if S.delete(load_settings(), args.id) else "未找到")
    return 0


def _sync(args) -> int:
    from zjnote.notes import service as S
    s = load_settings()
    if args.doc:
        print(json.dumps(S.import_md(s, args.doc), ensure_ascii=False))
        return 0
    out = []
    from zjnote.core import files as F
    for domain, pdir, meta in F.iter_documents(s):
        if (pdir / "annotations.md").exists():
            out.append(S.import_md(s, F.doc_id(domain, str(meta.get("id") or pdir.name))))
    print(json.dumps({"synced": out}, ensure_ascii=False, indent=2))
    return 0


def _gen(args) -> int:
    from zjnote.ingest.notes_gen import generate_note
    r = generate_note(load_settings(), args.doc, force=args.force)
    print(json.dumps(r, ensure_ascii=False, indent=2))
    return 0
