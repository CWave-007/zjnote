"""rag 子命令：index / search / ask。"""
from __future__ import annotations

import json

from zjnote.config import load_settings


def register(sub) -> None:
    p = sub.add_parser("index", help="检索索引 build/verify/stats")
    ps = p.add_subparsers(dest="index_cmd", required=True)

    b = ps.add_parser("build")
    b.add_argument("--rebuild", action="store_true")
    b.add_argument("--workers", type=int, default=4)
    b.add_argument("--limit", type=int)
    b.add_argument("--no-pdf", action="store_true")
    b.add_argument("--resume", action="store_true", help="跳过已有版面的文档（断点续跑）")
    b.add_argument("--pdf-timeout", type=int, default=120)
    b.set_defaults(func=_index_build)

    v = ps.add_parser("verify")
    v.add_argument("--sample", type=int, default=20)
    # v1.48.0（R50-B1-08）：FTS 一致性用正确口径；--fix 自动 rebuild，--deep 额外
    # 跑 fts5 integrity-check（O(索引)，真库上十几秒；它不是失同步的判据）。
    v.add_argument("--fix", action="store_true", help="检测到 FTS 失同步/幽灵行时自动 rebuild")
    v.add_argument("--deep", action="store_true", help="额外跑 fts5 integrity-check")
    v.set_defaults(func=_index_verify)

    ps.add_parser("stats").set_defaults(func=_index_stats)

    rf = ps.add_parser("reflow", help="只重抽版面行（lv 升级/栏判定修正；不动 chunks 与向量）")
    rf.add_argument("--all", action="store_true", help="全库：所有 lv 落后的文档")
    rf.add_argument("--docs", default="", help="逗号分隔的 doc_id（与 --all 二选一）")
    rf.add_argument("--workers", type=int, default=2)
    rf.add_argument("--max-load", type=float, default=6.0, help="load1 超过就等（防死机）")
    rf.add_argument("--dry-run", action="store_true", help="只统计会变的页数，不写库")
    rf.add_argument("--pdf-timeout", type=int, default=120,
                    help="单 PDF 抽取超时秒数（默认 120；病理 PDF 会走 fitz 兜底，"
                         "给 20 s 能让兜底更快接管）")
    rf.set_defaults(func=_index_reflow)

    sm = ps.add_parser("sync-meta", help="把 meta.json 的变化同步回 documents 行（幂等）")
    sm.add_argument("--dry-run", action="store_true")
    sm.set_defaults(func=_index_sync_meta)

    bf = ps.add_parser("backfill", help="批量补版面（读 ids 文件，进程池抽取）")
    bf.add_argument("--ids-file", required=True)
    bf.add_argument("--workers", type=int, default=3)
    bf.add_argument("--pdf-timeout", type=int, default=90)
    bf.set_defaults(func=_index_backfill)

    s = sub.add_parser("search", help="全文检索")
    s.add_argument("query")
    s.add_argument("--limit", type=int, default=10)
    s.add_argument("--domain", action="append")
    s.set_defaults(func=_search)

    a = sub.add_parser("ask", help="带引用核验的问答")
    a.add_argument("question")
    a.add_argument("--limit", type=int, default=8)
    a.add_argument("--json", action="store_true")
    a.add_argument("--md", action="store_true", help="输出 markdown")
    a.set_defaults(func=_ask)


def _index_reflow(args) -> int:
    """只重抽 page_layout（v1.14.0 P0）。带资源守护：load 过高就等，不硬跑。"""
    import os
    import time as _t
    from zjnote.core import store
    from zjnote.qa import resource as _res
    from zjnote.rag import index

    s = load_settings()
    os.environ["ZJ_MAX_LOAD"] = str(args.max_load)
    conn = store.connect(s)
    try:
        if args.all:
            ids = [r["doc_id"] for r in conn.execute(
                "SELECT DISTINCT doc_id FROM page_layout WHERE lv<? ORDER BY doc_id",
                (index.LAYOUT_VERSION,))]
        else:
            ids = [x.strip() for x in args.docs.split(",") if x.strip()]
    finally:
        conn.close()
    print(f"[reflow] 目标文档 {len(ids)} 篇 · workers={args.workers} · "
          f"max_load={args.max_load} · dry_run={args.dry_run}", flush=True)
    if not ids:
        print("[reflow] 没有 lv 落后的文档，无需重抽")
        return 0
    ok, why = _res.wait_for_room(label="reflow 启动前")
    if not ok:
        print(f"[reflow] ⚠ 资源不达标（{why}），仍继续但 workers=1")
        args.workers = 1
    t0 = _t.time()
    st = index.reflow_docs(s, ids, workers=args.workers, dry_run=args.dry_run,
                           pdf_timeout=getattr(args, "pdf_timeout", 120),
                           progress=lambda d: print(
                               f"[reflow] {d['done']}/{d['total']} 篇 · {d['pages']} 页 · "
                               f"load {_res.load1():.2f} · {_t.time()-t0:.0f}s", flush=True))
    st["seconds"] = round(_t.time() - t0, 1)
    print(json.dumps(st, ensure_ascii=False, indent=2))
    return 0


def _index_build(args) -> int:
    from zjnote.rag import index
    s = load_settings()
    st = index.build(s, rebuild=args.rebuild, workers=args.workers, limit=args.limit,
                     with_pdf=not args.no_pdf, resume=getattr(args, "resume", False),
                     pdf_timeout=getattr(args, "pdf_timeout", 120))
    print(json.dumps({k: v for k, v in st.items() if k != "warnings"}, ensure_ascii=False, indent=2))
    if st["warnings"]:
        print(f"⚠ {len(st['warnings'])} 条告警（前 5）:")
        for w in st["warnings"][:5]:
            print("  " + w)
    return 0


def _index_verify(args) -> int:
    from zjnote.rag import index
    r = index.verify(load_settings(), sample=args.sample,
                     fix=bool(getattr(args, "fix", False)),
                     deep=bool(getattr(args, "deep", False)))
    print(json.dumps(r, ensure_ascii=False, indent=2))
    return 0 if r["ok"] else 1


def _year_norm(v):
    """年份归一化：None/""/0/非法 → None（缺失）；正整数字符串/整数 → int。

    为什么 0 也算缺失：真实 meta.json 里存在 `"year": 0` 这种历史占位（14 篇），
    写回 DB 会让 `/api/v1/papers` 的 year 变成 0 而不是 null（把"缺失"变成"公元 0 年"）。
    """
    try:
        if v is None:
            return None
        s = str(v).strip()
        if s == "":
            return None
        n = int(float(s))
        return n if n > 0 else None
    except (TypeError, ValueError):
        # r48-silent-ok: 年份归一化的纯转换兜底（非法值=缺失→None）；调用方据此写 NULL，不是数据丢失
        return None


def _index_sync_meta(args) -> int:
    """**把 meta.json 的变化同步回索引行**（第六十六轮，tails 门 T7 红）。

    为什么需要：`meta.json` 有几条独立的写入路径（ingest、published 补全、bibkey/引用补全……），
    不是每条都会顺手更新 `documents.meta_json`。实测 3 篇的 `meta.json` 多了 `bibkey`/`metadata`
    两个字段，而索引行还是旧快照 —— 这类"两边各说一套"肉眼看不出来，只有逐行比才发现
    （tails 门 T7 就是这么抓到的）。
    这个命令只做一件事：**以 meta.json 为准**回写 `meta_json/venue/doi/year`，幂等、可选 dry-run。
    """
    import json as _json
    import sqlite3
    from pathlib import Path

    s = load_settings()
    papers = Path(s.papers_dir)
    conn = sqlite3.connect(str(Path(s.data_dir) / "index.sqlite"), timeout=30)
    conn.row_factory = sqlite3.Row
    n = scanned = 0
    try:
        rows = conn.execute("SELECT doc_id, domain, paper_id, venue, doi, year, meta_json"
                            " FROM documents").fetchall()
        for r in rows:
            mp = papers / r["domain"] / r["paper_id"] / "meta.json"
            if not mp.exists():
                continue
            scanned += 1
            try:
                m = _json.loads(mp.read_text(encoding="utf-8", errors="replace") or "{}")
            except Exception:
                continue
            try:
                dbm = _json.loads(r["meta_json"] or "{}")
            except Exception:
                dbm = None

            # 目标列值（与下面 UPDATE 用同一套口径）
            _venue = (m.get("venue") or "")
            _doi = (m.get("doi") or "")
            _yr = _year_norm(m.get("year"))
            # P1-10b：不能只比 meta_json —— 实测有文档"meta_json 已同步、但 year 列仍是空"
            # （sync-meta 之前漏更列），会被 `dbm == m` 直接跳过。列值也要比。
            _same = (dbm == m and r["venue"] == _venue and r["doi"] == _doi
                     and _year_norm(r["year"]) == _yr)
            if _same:
                continue
            if args.dry_run:
                print(f"  [dry] {r['doc_id']}: {sorted(set(m) ^ set(dbm or {}))[:6]}", flush=True)
                n += 1
                continue
            # P1-10b（2026-12-07 数据修复）：`year` 缺失必须写 **NULL**，不能写 ""。
            # 实测把 meta.year=null 的文档写成 "" 后，`/api/v1/papers` 的 year 从 null 变 ""，
            # 违反"缺值留空、不猜"的契约（也让快照 S7a 的 papers 项假红）。
            _yr = m.get("year")
            try:
                _yr = int(_yr) if _yr is not None and str(_yr).strip() != "" else None
            except (TypeError, ValueError):
                _yr = None
            conn.execute("UPDATE documents SET meta_json=?, venue=?, doi=?, year=? WHERE doc_id=?",
                         (_json.dumps(m, ensure_ascii=False), (m.get("venue") or ""),
                          (m.get("doi") or ""), _yr, r["doc_id"]))
            n += 1
        if not args.dry_run:
            conn.commit()
    finally:
        conn.close()
    print(f"index sync-meta: 扫描 {scanned} 篇 / {'将' if args.dry_run else '已'}更新 {n} 行")
    return 0


def _index_backfill(args) -> int:
    """注意：必须经 `python3 -m zjnote` 入口调用——
    多进程用的是 spawn，主模块必须可被导入；`python -c` 或 /tmp 脚本会 BrokenProcessPool。
    """
    from pathlib import Path

    from zjnote.rag import index
    s = load_settings()
    ids = [x.strip() for x in Path(args.ids_file).read_text(encoding="utf-8").split() if x.strip()]
    if not ids:
        print("ids 文件为空")
        return 2
    print(f"待补版面 {len(ids)} 篇（workers={args.workers}）")
    st = index.index_documents(s, ids, workers=args.workers, pdf_timeout=args.pdf_timeout)
    print(json.dumps({k: v for k, v in st.items() if k != "warnings"}, ensure_ascii=False, indent=2))
    for w in st["warnings"][:8]:
        print("  ! " + w)
    return 0 if st["ok"] else 1


def _index_stats(args) -> int:
    from zjnote.core import store
    s = load_settings()
    conn = store.connect(s)
    try:
        print(json.dumps(store.stats(conn), ensure_ascii=False, indent=2))
    finally:
        conn.close()
    return 0


def _search(args) -> int:
    from zjnote.rag import retrieve
    hits = retrieve.search(load_settings(), args.query, limit=args.limit, domains=args.domain)
    if not hits:
        print("无匹配")
        return 0
    for i, h in enumerate(hits, start=1):
        pos = f"p.{h['page']}" if h["page"] else "—"
        print(f"[{i}] {h['title'][:70]} · {pos} · {h['source_type']} · score={h['score']}")
        print(f"    {h['text'][:200].replace(chr(10), ' ')}")
    return 0


def _ask(args) -> int:
    from zjnote.rag import answer as answer_mod
    ans = answer_mod.ask(load_settings(), args.question, limit=args.limit)
    if args.json:
        print(json.dumps(ans.as_dict(), ensure_ascii=False, indent=2))
    elif args.md:
        print(answer_mod.render_markdown(ans))
    else:
        print(answer_mod.answer_text(ans))
        st = ans.as_dict()["stats"]
        print(f"\n（claims={st['claims']} strong={st['strong']} weak={st['weak']} "
              f"dropped={st['dropped']} confidence={ans.confidence} "
              f"{ans.timings_ms.get('total', 0)}ms）")
    return 0
