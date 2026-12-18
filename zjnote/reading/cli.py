"""reading 子命令：layout / translate / figures / locate。"""
from __future__ import annotations

import json
import time
from pathlib import Path

from zjnote.config import load_settings


def _retranslate_stale(args) -> int:
    """译文落后页的检测与修复（v1.18.0，R17-⑤）。"""
    import json as _json
    from zjnote.config import load_settings
    from zjnote.llm.client import LLM
    from zjnote.reading import translate as tr

    s = load_settings()
    if getattr(args, "list", False):
        st = tr.stale_pages(s, limit=int(args.limit or 0))
        print(_json.dumps({"stale_pages": len(st),
                           "items": [{"doc_id": x["doc_id"], "page": x["page"],
                                      "missing": len(x["missing"]),
                                      "visible": x["visible"]} for x in st[:60]]},
                          ensure_ascii=False, indent=1))
        return 0
    with LLM(s) as llm:
        res = tr.retranslate_stale(s, llm, limit=int(args.limit or 0),
                                   only_doc=args.doc or "")
    print(_json.dumps(res, ensure_ascii=False, indent=1))
    return 0 if not res.get("pages_still_stale") else 1


def register(sub) -> None:
    p = sub.add_parser("reading", help="版面 / 翻译 / 图译 / 定位")
    ps = p.add_subparsers(dest="reading_cmd", required=True)

    lo = ps.add_parser("locate")
    lo.add_argument("--doc", required=True)
    lo.add_argument("--page", type=int, required=True)
    lo.add_argument("--cs", type=int, default=0)
    lo.add_argument("--ce", type=int, default=0)
    lo.add_argument("--quote")
    lo.set_defaults(func=_locate)

    tr = ps.add_parser("translate")
    tr.add_argument("--skip-refs", action="store_true", help="本次不翻参考文献（v1.19.0）")
    tr.add_argument("--skip-appendix", action="store_true", help="本次不翻附录（v1.19.0）")
    tr.add_argument("--doc", required=True)
    tr.add_argument("--page", type=int, required=True)
    tr.add_argument("--target", default="zh")
    tr.set_defaults(func=_translate)

    fg = ps.add_parser("figures")
    fg.add_argument("--doc", required=True)
    fg.add_argument("--page", type=int, required=True)
    fg.add_argument("--target", default="zh")
    fg.add_argument("--force", action="store_true")
    fg.set_defaults(func=_figures)

    ba = ps.add_parser("batch", help="批量翻译（写 sidecar，可断点续跑）")
    ba.add_argument("--skip-refs", action="store_true", help="本次不翻参考文献（v1.19.0）")
    ba.add_argument("--skip-appendix", action="store_true", help="本次不翻附录（v1.19.0）")
    ba.add_argument("--ids-file", required=True)
    ba.add_argument("--target", default="zh")
    ba.add_argument("--pages", type=int, default=0, help="每篇最多翻几页（0=全部）")
    ba.add_argument("--force", action="store_true", help="已有 sidecar 也重翻")
    ba.set_defaults(func=_batch)

    rp = ps.add_parser("repair", help="定点修复译文缺陷（空译/截断/数字丢失）")
    rp.add_argument("--ids-file", required=True)
    rp.add_argument("--target", default="zh")
    rp.set_defaults(func=_repair)

    ev = ps.add_parser("eval", help="译文质量评估（G1 结构 / G2 几何 / G3 保真 / G5 评委）")
    ev.add_argument("--ids-file", required=True)
    ev.add_argument("--target", default="zh")
    ev.add_argument("--judge", action="store_true", help="抽样调 flash 评委（产生少量费用）")
    ev.add_argument("--judge-sample", type=int, default=20)
    ev.add_argument("--out", default="", help="markdown 报告输出路径")
    ev.add_argument("--json", default="", help="JSON 结果输出路径")
    ev.set_defaults(func=_eval)

    lay = ps.add_parser("layout")
    lay.add_argument("--doc", required=True)
    lay.add_argument("--page", type=int, required=True)
    lay.set_defaults(func=_layout)

    rts = ps.add_parser("retranslate-stale",
                        help="把「译文落后于版面」的页整页重翻（v1.18.0 R17-⑤）")
    rts.add_argument("--limit", type=int, default=0, help="最多处理多少页（0=全部）")
    rts.add_argument("--doc", default="", help="只处理某篇")
    rts.add_argument("--list", action="store_true", help="只列出落后页，不翻译")
    rts.set_defaults(func=_retranslate_stale)

    rf = ps.add_parser("reflow", help="按需重抽版面行（旧库对齐新口径，不动 chunks/向量）")
    rf.add_argument("--docs", required=True, help="逗号分隔的 doc_id")
    rf.add_argument("--pages", default="", help="逗号分隔页码；缺省=整篇")
    rf.set_defaults(func=_reflow)


def _locate(args) -> int:
    from zjnote.reading import locator
    print(json.dumps(locator.locate(load_settings(), args.doc, args.page, args.cs, args.ce,
                                    quote=args.quote), ensure_ascii=False, indent=2))
    return 0


def _translate(args) -> int:
    from zjnote.llm.client import LLM
    from zjnote.reading import translate as T
    s = load_settings()
    # v1.19.0（R18-⑥）：命令行可临时覆盖翻译范围（不改全局配置）
    if getattr(args, "skip_refs", False):
        s.translate["skip_refs"] = True
    if getattr(args, "skip_appendix", False):
        s.translate["skip_appendix"] = True
    with LLM(s) as llm:
        res = T.translate_page(s, llm, args.doc, args.page, target=args.target)
    print(json.dumps(res.get("stats"), ensure_ascii=False))
    for b in res["blocks"][:6]:
        print(f"- {b['source'][:70]}\n  → {b['target'][:90]}")
    return 0


def _figures(args) -> int:
    from zjnote.llm.client import LLM
    from zjnote.reading import figures
    s = load_settings()
    with LLM(s) as llm:
        res = figures.analyze_page(s, llm, args.doc, args.page, target=args.target,
                                      force=args.force)
    print(json.dumps({"regions": len(res.get("regions") or [])}, ensure_ascii=False))
    for r in res.get("regions") or []:
        print(f"- region {r['region_id']} ({r.get('reason')}) texts={len(r['texts'])}")
        for t in r["texts"][:4]:
            print(f"    {t['source'][:50]} → {t['target'][:50]}")
    return 0


def _reflow(args) -> int:
    from zjnote.rag.index import reflow_pages
    pages = [int(x) for x in args.pages.split(",") if x.strip()] if args.pages else None
    out = []
    for doc in [d.strip() for d in args.docs.split(",") if d.strip()]:
        out.append(reflow_pages(load_settings(), doc, pages))
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


def _layout(args) -> int:
    from zjnote.reading import layout as L
    pb = L.page_blocks(load_settings(), args.doc, args.page)
    print(json.dumps({"blocks": len(pb["blocks"])}, ensure_ascii=False))
    for b in pb["blocks"][:10]:
        print(f"- [{b['role']}] {b['text'][:80]}")
    return 0


def _ids(path: str) -> list[str]:
    return [l.strip() for l in Path(path).read_text(encoding="utf-8").splitlines()
            if l.strip() and not l.startswith("#")]


def _batch(args) -> int:
    from zjnote.llm.client import LLM
    from zjnote.reading import translate as T
    from zjnote.reading import layout as L
    s = load_settings()
    if getattr(args, "skip_refs", False):
        s.translate["skip_refs"] = True
    if getattr(args, "skip_appendix", False):
        s.translate["skip_appendix"] = True
    ids = _ids(args.ids_file)
    only = set(ids)
    done_pages = 0
    t0 = time.time()
    with LLM(s) as llm:
        for i, doc in enumerate(ids, 1):
            pb = L.page_blocks(s, doc, 1)
            n = int(pb.get("pages") or 0)
            limit = args.pages or n
            got = 0
            for p in range(1, limit + 1):
                side = T.sidecar_path(s, doc, p)
                if side.is_file() and not args.force:
                    got += 1
                    continue
                res = T.translate_page_sentences(s, llm, doc, p, target=args.target)
                T.write_sidecar(s, doc, p, res)
                got += 1
                done_pages += 1
                st = res.get("stats") or {}
                print(f"[{i}/{len(ids)}] {doc} p{p}/{limit} 句 {st.get('sentences_translated')}/"
                      f"{st.get('sentences')} 失败 {st.get('failed')}（累计 {done_pages} 页，"
                      f"{time.time()-t0:.0f}s）", flush=True)
            print(f"== {doc}: {got}/{n} 页已落盘", flush=True)
    return 0


def _eval(args) -> int:
    from zjnote.reading import eval as E
    s = load_settings()
    res = E.run(s, _ids(args.ids_file), target=args.target, use_llm_judge=args.judge,
                judge_sample=args.judge_sample)
    print(json.dumps({"pass": res["pass"],
                      "docs": {d["doc_id"]: {"coverage": d["coverage"],
                                             "g2_outside": d["g2_outside"],
                                             "empty": d["empty_target"],
                                             "num_missing": d["num_missing"]}
                               for d in res["documents"]},
                      "judge": (res.get("judge") or {}).get("mean")},
                     ensure_ascii=False, indent=2))
    md = E.report_markdown(res)
    out = Path(args.out) if args.out else (s.library_root / "notes" / "reports" /
                                           time.strftime("reader_eval_%Y-%m-%d.md"))
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(md, encoding="utf-8")
    if args.json:
        Path(args.json).write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"报告：{out}")
    return 0 if res["pass"] else 1


def _repair(args) -> int:
    """扫描 sidecar，只重译有缺陷的句子。"""
    from zjnote.llm.client import LLM
    from zjnote.reading import translate as T
    s = load_settings()
    ids = _ids(args.ids_file)
    t0 = time.time()
    total_flag = total_fix = 0
    with LLM(s) as llm:
        for i, doc in enumerate(ids, 1):
            import glob
            pages = sorted(glob.glob(str(s.data_dir / "translations" /
                                         doc.replace("/", "__") / "p*.json")))
            for f in pages:
                page = int(f.rsplit("p", 1)[1].split(".")[0])
                r = T.repair_page(s, llm, doc, page, target=args.target)
                if r.get("flagged"):
                    total_flag += r["flagged"]
                    total_fix += r.get("fixed", 0)
                    print(f"[{i}/{len(ids)}] {doc} p{page} 标记 {r['flagged']} 修好 {r.get('fixed')}",
                          flush=True)
    print(f"合计：缺陷句 {total_flag}，修好 {total_fix}，用时 {time.time()-t0:.0f}s")
    return 0
