"""survey 子命令：slices / compile / history / diff / propose / apply / advice。"""
from __future__ import annotations

import json

from zjnote.config import load_settings


def register(sub) -> None:
    p = sub.add_parser("survey", help="综述：切片 / 编译 / 版本 / 提案 / 建议")
    ps = p.add_subparsers(dest="survey_cmd", required=True)

    sl = ps.add_parser("slices", help="切片：注册（默认只 tax/col）")
    sl.add_argument("--with-legacy", action="store_true",
                    help="同时生成旧的 dom/sub/theme/topic 切片（仅归档复算用）")
    sl.set_defaults(func=_slices)
    ar = ps.add_parser("archive-legacy",
                       help="把旧的 dom/sub/theme/topic 切片归档到 survey_slices_archive（不删数据）")
    ar.add_argument("--dry-run", action="store_true", help="只报告不落库")
    ar.set_defaults(func=_archive_legacy)
    ps.add_parser("list").set_defaults(func=_list)

    c = ps.add_parser("compile")
    c.add_argument("--slug", required=True)
    c.add_argument("--no-llm", action="store_true")
    c.add_argument("--candidate", type=int, default=0, help="生成 N 个候选（跨 provider）")
    c.set_defaults(func=_compile)

    ca = ps.add_parser("compile-all", help="批量编译全部切片（并发，只加载一次语料）")
    ca.add_argument("--workers", type=int, default=3)
    ca.add_argument("--no-llm", action="store_true")
    ca.add_argument("--only", nargs="+", help="只编译指定 slug")
    ca.add_argument("--with-outline", action="store_true",
                    help="先出大纲再按大纲成文（v1.21.0：让每篇都有「子主题」一节）")
    ca.set_defaults(func=_compile_all)

    cmp_ = ps.add_parser("compare-legacy", help="legacy(v0.1) vs v1.0 对比表")
    cmp_.add_argument("--out")
    cmp_.set_defaults(func=_compare_legacy)

    # v1.42.8（第四十二轮 D19 自愈）：md 丢了但 DB 的 sections 还在 → 一条命令重建
    rmd = ps.add_parser("repair-md",
                        help="从 DB sections_json 重建丢失的版本 markdown（并补齐缺失的 .json 清单）")
    rmd.add_argument("--dry-run", action="store_true")
    rmd.set_defaults(func=_repair_md)

    ft = ps.add_parser("fix-titles", help="修复综述版本标题（H1 是 slug / frontmatter title 为空）")
    ft.add_argument("--dry-run", action="store_true", default=True)
    ft.add_argument("--apply", dest="dry_run", action="store_false")
    ft.add_argument("--slug", default="", help="只修某个切片（推荐：先按切片小步修）")
    ft.set_defaults(func=_fix_titles)

    h = ps.add_parser("history")
    h.add_argument("--slug", required=True)
    h.set_defaults(func=_history)

    ch = ps.add_parser("choose")
    ch.add_argument("--run", required=True)
    ch.set_defaults(func=_choose)

    pin = ps.add_parser("pin")
    pin.add_argument("--run", required=True)
    pin.add_argument("--off", action="store_true")
    pin.set_defaults(func=_pin)

    d = ps.add_parser("diff")
    d.add_argument("--a", required=True)
    d.add_argument("--b", required=True)
    d.set_defaults(func=_diff)

    pr = ps.add_parser("propose")
    pr.add_argument("--slug", required=True)
    pr.set_defaults(func=_propose)

    ap = ps.add_parser("proposals")
    ap.add_argument("--slug", required=True)
    ap.set_defaults(func=_proposals)

    dc = ps.add_parser("decide")
    dc.add_argument("--entry", required=True)
    dc.add_argument("--decision", choices=["accepted", "rejected"], required=True)
    dc.set_defaults(func=_decide)

    apx = ps.add_parser("apply")
    apx.add_argument("--slug", required=True)
    apx.set_defaults(func=_apply)

    ad = ps.add_parser("advice")
    ad.add_argument("--slug")
    ad.add_argument("--json", action="store_true")
    ad.set_defaults(func=_advice)

    lg = ps.add_parser("legacy", help="把现有 v0.1 正文冻结为 legacy 版本（重生前必做）")
    lg.add_argument("--date")
    lg.set_defaults(func=_legacy)

    au = ps.add_parser("audit", help="切片主题一致性体检（代表论文是否跑题）")
    au.add_argument("--slug", required=True)
    au.set_defaults(func=_audit)

    md = ps.add_parser("show")
    md.add_argument("--slug", required=True)
    md.add_argument("--run")
    md.set_defaults(func=_show)


def _archive_legacy(args) -> int:
    """旧切片归档（v1.19.0，R18-③）。"""
    import json as _json
    from zjnote.config import load_settings
    from zjnote.survey import archive as _archive

    s = load_settings()
    res = _archive.archive_legacy(s, apply=not getattr(args, "dry_run", False))
    if not getattr(args, "dry_run", False):
        res["manifest"] = _archive.export_manifest(s)
    print(_json.dumps(res, ensure_ascii=False, indent=1)[:3000])
    return 0 if res.get("ok") else 1


def _slices(args) -> int:
    from zjnote.survey import slices as S
    s = load_settings()
    papers = S.load_papers(s)
    sl = S.build_slices(s, papers, s.survey,
                        with_legacy=bool(getattr(args, "with_legacy", False)))
    r = S.register(s, sl, s.survey)
    print(json.dumps({"slices": r, "total_papers": len(papers)}, ensure_ascii=False, indent=2))
    for x in sl[:20]:
        print(f"  {x['slug']:<46} {x['kind']:<5} {len(x['papers']):>4} 篇  {x['title'][:40]}")
    return 0


def _list(args) -> int:
    from zjnote.survey import runs as R
    s = load_settings()
    for r in R.list_slugs(s):
        print(f"{r['slug']:<46} {r['papers_cnt']:>4}篇 runs={r['runs']} stale={r['stale']} "
              f"{'✓ ' + (r['chosen_at'] or '') if r['chosen_at'] else '（未生成）'}")
    return 0


def _compile(args) -> int:
    from zjnote.llm.client import LLM
    from zjnote.survey import compare as C
    from zjnote.survey import compile as K
    from zjnote.survey import runs as R
    from zjnote.survey import slices as S
    s = load_settings()
    papers = S.load_papers(s)
    sl = [x for x in S.build_slices(s, papers, s.survey) if x["slug"] == args.slug]
    if not sl:
        print(f"切片不存在: {args.slug}")
        return 2
    target = sl[0]
    S.register(s, [target], s.survey)
    if args.candidate:
        out = C.generate_candidates(s, target, n=args.candidate)
        print(json.dumps([{"run_id": r.get("run_id"), "metrics": r.get("metrics")} for r in out],
                         ensure_ascii=False, indent=2))
        return 0
    llm = None
    if not args.no_llm:
        llm = LLM(s)
    try:
        res = K.compile_slice(s, target, llm=llm, use_llm=not args.no_llm)
    finally:
        if llm:
            llm.close()
    m = C.metrics(res.markdown, res.allowed)
    run = R.save(s, slug=target["slug"], title=target["title"], markdown=res.markdown,
                 sections=res.sections, info=res.info, problems=res.problems, metrics=m,
                 allowed=res.allowed, mode="full",
                 input_fingerprint=S.fingerprint(target["papers"]),
                 spec_hash=S.spec_hash(s.survey),
                 paper_keys=[p["ckey"] for p in target["papers"]],
                 doc_ids=[p["doc_id"] for p in target["papers"]])
    print(f"✓ {run['run_id']}  papers={res.info['papers_total']} reps={res.info['rep_count']} "
          f"refs={res.info['ref_count']} llm={res.llm_used}")
    print(f"  metrics: {json.dumps(m, ensure_ascii=False)}")
    if res.problems:
        print(f"  ⚠ problems {len(res.problems)} 条")
    return 0


def _compile_all(args) -> int:
    from zjnote.survey import batch
    r = batch.compile_all(load_settings(), workers=args.workers,
                          only=args.only, use_llm=not args.no_llm,
                          with_outline=bool(getattr(args, "with_outline", False)))
    print(json.dumps({k: v for k, v in r.items() if k != "rows"}, ensure_ascii=False, indent=2))
    bad = [x for x in r["rows"] if "error" in x]
    for b in bad[:8]:
        print(f"  ✗ {b['slug']}: {b['error'][:100]}")
    return 0 if r["failed"] == 0 else 1


def _compare_legacy(args) -> int:
    import time as _t
    from pathlib import Path as _P
    from zjnote.survey import batch
    s = load_settings()
    data = batch.compare_with_legacy(s)
    md = batch.render_compare_md(data)
    out = _P(args.out) if args.out else (
        s.library_root / "notes" / "reports" / f"survey_compare_{_t.strftime('%Y-%m-%d')}.md")
    out.write_text(md, encoding="utf-8")
    print(md)
    print(f"\n已写出 → {out}")
    return 0


def _repair_md(args) -> int:
    from zjnote.survey import runs as runs_mod
    r = runs_mod.repair_missing_markdown(load_settings(), dry_run=getattr(args, "dry_run", False))
    print(json.dumps(r, ensure_ascii=False, indent=2))
    return 0


def _fix_titles(args) -> int:
    from zjnote.survey import runs as runs_mod
    r = runs_mod.fix_missing_titles(load_settings(), dry_run=bool(getattr(args, "dry_run", True)),
                                    slug=str(getattr(args, "slug", "") or ""))
    print(json.dumps(r, ensure_ascii=False, indent=2)[:4000])
    return 0


def _history(args) -> int:
    from zjnote.survey import runs as R
    s = load_settings()
    for r in R.history(s, args.slug):
        m = r.get("metrics") or {}
        print(f"{r['run_id']:<26} {r['mode']:<11} {'★' if r['chosen'] else ' '} "
              f"{'📌' if r['pinned'] else ' '} score={m.get('score')} "
              f"refs={m.get('refs')} unanchored={m.get('unanchored_ratio')} {r['created_at']}")
    return 0


def _choose(args) -> int:
    from zjnote.survey import runs as R
    print("ok" if R.choose(load_settings(), args.run) else "未找到")
    return 0


def _pin(args) -> int:
    from zjnote.survey import runs as R
    print("ok" if R.pin(load_settings(), args.run, not args.off) else "未找到")
    return 0


def _diff(args) -> int:
    from zjnote.survey import compare as C
    from zjnote.survey import runs as R
    s = load_settings()
    a, b = R.get_run(s, args.a), R.get_run(s, args.b)
    if not a or not b:
        print("版本不存在")
        return 2
    print(f"metrics A: {json.dumps(a.get('metrics'), ensure_ascii=False)}")
    print(f"metrics B: {json.dumps(b.get('metrics'), ensure_ascii=False)}")
    for d in C.diff(R.read_md(s, a), R.read_md(s, b)):
        print(f"\n### {d['section']}  +{d['added']} -{d['removed']}")
        for line in d["diff"][:40]:
            print("   " + line)
    return 0


def _propose(args) -> int:
    from zjnote.survey import merge
    print(json.dumps(merge.propose(load_settings(), args.slug), ensure_ascii=False, indent=2)[:4000])
    return 0


def _proposals(args) -> int:
    from zjnote.survey import merge
    for p in merge.list_proposals(load_settings(), args.slug):
        print(f"{p['entry_id']} {p['section']:<10} {p['decision']:<9} {p['change_type']}")
    return 0


def _decide(args) -> int:
    from zjnote.survey import merge
    print("ok" if merge.decide(load_settings(), args.entry, args.decision) else "未找到")
    return 0


def _apply(args) -> int:
    from zjnote.survey import merge
    r = merge.apply(load_settings(), args.slug)
    print(json.dumps({k: v for k, v in (r or {}).items() if k != "run"}, ensure_ascii=False, indent=2))
    return 0


def _advice(args) -> int:
    from zjnote.survey import triggers
    s = load_settings()
    adv = triggers.analyze(s, args.slug)
    if args.json:
        print(json.dumps(adv, ensure_ascii=False, indent=2))
    else:
        for a in adv:
            print("• " + triggers.one_liner(a))
    return 0


def _legacy(args) -> int:
    from zjnote.survey import legacy
    r = legacy.snapshot(load_settings(), date=args.date)
    print(json.dumps({k: v for k, v in r.items() if k != "skipped_no_slice"},
                     ensure_ascii=False, indent=2))
    if r.get("skipped_no_slice"):
        print("未匹配到切片的正文（未登记但不影响文件保存）:", r["skipped_no_slice"][:8])
    return 0


def _audit(args) -> int:
    from zjnote.survey import compare as C
    from zjnote.survey import runs as R
    from zjnote.survey import slices as S
    s = load_settings()
    run = R.current(s, args.slug)
    if not run:
        print("该切片还没有版本")
        return 2
    papers = S.load_papers(s)
    sl = [x for x in S.build_slices(s, papers, s.survey) if x["slug"] == args.slug]
    key = sl[0]["key"] if sl else ""
    dom = sl[0]["domain"] if sl else ""
    d = C.topic_drift(R.read_md(s, run), papers, slice_key=key, domain=dom)
    print(json.dumps(d, ensure_ascii=False, indent=2))
    return 0 if d["drift_ratio"] < 0.3 else 1


def _show(args) -> int:
    from zjnote.survey import runs as R
    s = load_settings()
    run = R.get_run(s, args.run) if args.run else R.current(s, args.slug)
    if not run:
        print("无版本")
        return 2
    print(R.read_md(s, run))
    return 0
