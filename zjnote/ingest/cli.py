"""ingest 子命令：入库 / 体检 / 修复 / 生成笔记。"""
from __future__ import annotations

import json
from pathlib import Path

from zjnote.config import load_settings


def register(sub) -> None:
    p = sub.add_parser("ingest", help="入库与库健康度")
    ps = p.add_subparsers(dest="ingest_cmd", required=True)

    p_h = ps.add_parser("health", help="PDF 健康度体检（写回 documents + 报告；"
                                       "--orphans 列孤儿目录 / --register 补登记）")
    p_h.add_argument("--orphans", action="store_true",
                     help="只列『磁盘有 paper.pdf、库里没有行』的孤儿目录（只读）")
    p_h.add_argument("--register", action="store_true",
                     help="把孤儿目录里有 PDF 且不是中间目录的篇目补登记（走正常 import_pdf）")
    p_h.add_argument("--dry-run", action="store_true", help="与 --register 搭配：只打印计划")
    p_h.set_defaults(func=_health)

    # 第四十四轮 C3：作者信息补写（规则 1–3 级回退；--llm 才允许模型复核）
    p_a = ps.add_parser("authors", help="作者信息补写（PDF 元数据 / XMP / 首页文本三级回退；"
                                        "默认只体检，--backfill 才写回）")
    p_a.add_argument("--backfill", action="store_true", help="真写回（默认只 dry-run 体检）")
    p_a.add_argument("--llm", action="store_true",
                     help="规则都失败时允许 LLM 复核（需在设置里打开 ingest.authors_llm；"
                          "使用 routes.authors_extract 指定的模型，逐篇记录 token）")
    p_a.add_argument("--limit", type=int, default=0, help="最多处理 N 篇（调试用）")
    p_a.set_defaults(func=_authors)

    # v1.24.0（R23-E）：删除一篇文献（彻底删；默认先打印影响清单，需 --i-know 才真删）
    rm = ps.add_parser("delete", help="删除一篇文献（彻底删，不可恢复；先看影响清单）")
    rm.add_argument("doc_id", help="如 ml.efficiency/2609.30998")
    rm.add_argument("--i-know", action="store_true",
                    help="确认彻底删除（不传则只打印影响清单，不动任何文件/行）")
    rm.add_argument("--force", action="store_true", help="跳过确认串校验（脚本用）")
    rm.set_defaults(func=_delete)

    fm = ps.add_parser("fix-meta", help="元数据质量修复（复用 v0.1 fix_meta：Tier 分级 + 发表版升级）")
    fm.add_argument("--dirty", action="store_true", help="只扫缺陷件")
    fm.add_argument("--apply", action="store_true")
    fm.add_argument("--upgrade-pub", action="store_true", help="arXiv → 发表版升级")
    fm.add_argument("--only-new", action="store_true")
    fm.add_argument("--since")
    fm.set_defaults(func=_fix_meta)

    ln = ps.add_parser("lint", help="领域/标签/术语漂移检查（复用 v0.1 lint）")
    ln.set_defaults(func=_lint)

    zp = ps.add_parser("zip", help="zip/目录入库（复用 v0.1 ingest_daily 四桶流水 + v1.0 补索引）")
    zp.add_argument("--zip", dest="zip_path")
    zp.add_argument("--dir", dest="dir_path")
    zp.add_argument("--date")
    zp.add_argument("--brief", action="store_true", default=True)
    zp.add_argument("--no-brief", dest="brief", action="store_false")
    zp.add_argument("--on-dup", choices=["skip", "enrich"], default="enrich")
    zp.add_argument("--dry-run", action="store_true")
    zp.add_argument("--no-index", dest="no_index", action="store_true")
    zp.set_defaults(func=_zip)

    pl = ps.add_parser("plan", help="为不可用 PDF 生成修复计划（本地源匹配 + CSV）")
    pl.set_defaults(func=_plan)

    rl = ps.add_parser("repair-local", help="用本地源修复不可用 PDF（逐篇验证后替换）")
    rl.add_argument("--apply", action="store_true", help="真正执行（默认 dry-run）")
    rl.add_argument("--limit", type=int)
    rl.set_defaults(func=_repair_local)

    r = ps.add_parser("repair", help="对有 arXiv 号的坏 PDF 重新下载")
    r.add_argument("--apply", action="store_true", help="真正执行（默认 dry-run）")
    r.add_argument("--limit", type=int)
    r.add_argument("--gap", type=float, default=3.2, help="arXiv 请求间隔（秒）")
    r.set_defaults(func=_repair)

    ps.add_parser("report", help="生成 PDF 健康度 markdown 报告").set_defaults(func=_report)

    ng = ps.add_parser("notes-gap", help="笔记缺口体检（输出报告 + CSV + 待办清单）")
    ng.set_defaults(func=_notes_gap)

    nf = ps.add_parser("notes-fix-tldr", help="零成本补 TL;DR（从已有小节抽句，不调模型）")
    nf.add_argument("--apply", action="store_true")
    nf.add_argument("--from-gap", action="store_true", help="读取最近一次 notes-gap 的清单")
    nf.add_argument("--doc", action="append")
    nf.set_defaults(func=_notes_fix_tldr)

    rg = ps.add_parser("notes-regen", help="批量重生成笔记（并发，读 ids 文件）")
    rg.add_argument("--ids-file", required=True)
    rg.add_argument("--workers", type=int, default=5)
    rg.add_argument("--index", action="store_true", help="完成后顺便重建这些篇的索引")
    rg.set_defaults(func=_notes_regen)

    # v1.18.0（R17-③）：全量学科分类（幂等；source=manual 不覆盖）
    cl = ps.add_parser("classify", help="全量学科分类：写入 doc_tax + meta.json.tax（默认全库）")
    cl.add_argument("--all", action="store_true", help="全库重算（默认行为）")
    cl.add_argument("--dry-run", action="store_true", help="只统计不落库")
    cl.add_argument("--limit", type=int, default=0, help="只算前 N 篇（调试用）")
    cl.add_argument("--no-meta", action="store_true", help="不写 meta.json.tax（只写库）")
    cl.add_argument("--force", action="store_true", help="全量重新落位：覆盖已有 auto 分类（manual 仍跳过）")
    cl.add_argument("--set", default="", help="手动指定：<doc_id>=<topic_slug>（写 source=manual）")
    cl.set_defaults(func=_classify)

    rh = ps.add_parser("rehome", help="文献目录全链路迁移（旧文件夹 → 学科方向），R18-⑤")
    rh.add_argument("action", choices=["plan", "apply", "db", "cache", "bib", "rollback"])
    rh.add_argument("--batch", type=int, default=200)
    rh.add_argument("--limit", type=int, default=0)
    rh.set_defaults(func=_rehome)

    pub = ps.add_parser("published", help="预印本 → 正式发表信息（首页文本层/OCR/LLM，R18-④）")
    pub.add_argument("--limit", type=int, default=0)
    pub.add_argument("--dry-run", action="store_true")
    pub.add_argument("--no-llm", action="store_true", help="只用正则+OCR，不调模型")
    pub.add_argument("--doc", default="", help="只处理某篇")
    pub.set_defaults(func=_published)

    n = ps.add_parser("note", help="为某篇生成/重写精读笔记（LLM）")
    n.add_argument("--doc", required=True)
    n.add_argument("--force", action="store_true")
    n.add_argument("--no-index", action="store_true", help="写完不重建索引（批量时用）")
    n.set_defaults(func=_note)

    # v1.26.0（R25-①）：单篇 arXiv 入库（复现/回归用；计划里 §24.4 写的这条命令之前根本不存在）
    ia = ps.add_parser("arxiv", help="按 arXiv 号入库一篇（取元数据 → 分类 → 可选出笔记）")
    ia.add_argument("arxiv_id", help="如 2406.02539（vN 后缀会自动去掉）")
    ia.add_argument("--domain", default="auto", help="auto=按学科分类；也可给定门类 slug")
    ia.add_argument("--note", default="none", choices=["none", "tldr", "full"])
    ia.add_argument("--translate", action="store_true")
    ia.add_argument("--json", action="store_true", help="只打印结果 JSON")
    ia.set_defaults(func=_arxiv)


def _arxiv(args) -> int:
    """单篇 arXiv 入库（v1.26.0）。返回码：0 = 完整；3 = 已入库但元数据/分类待补。"""
    from zjnote.ingest import import_ as imp

    s = load_settings()
    out = imp.import_arxiv(s, args.arxiv_id, domain=args.domain, note=args.note,
                           translate=bool(args.translate),
                           progress=(None if args.json else (lambda m: print("·", m))))
    print(json.dumps(out, ensure_ascii=False, indent=1)[:4000])
    if not out.get("ok") and not out.get("partial"):
        return 1
    return 0 if out.get("ok") else 3


def _rehome(args) -> int:
    """目录迁移（plan/apply/db/cache/bib/rollback）。"""
    import json as _json
    from zjnote.ingest import rehome as _rh

    s = load_settings()
    act = args.action
    if act == "plan":
        res = _rh.plan(s)
    elif act == "apply":
        res = _rh.apply(s, batch=int(args.batch or 200), limit=int(args.limit or 0))
    elif act == "db":
        res = _rh.db(s)
    elif act == "cache":
        res = _rh.cache(s)
    elif act == "bib":
        res = _rh.bib(s)
    else:
        res = _rh.rollback(s)
    print(_json.dumps(res, ensure_ascii=False, indent=1)[:3000])
    return 0 if res.get("ok") else 1


def _published(args) -> int:
    """预印本 → 正式发表（v1.19.0，R18-④）。"""
    import json as _json
    from zjnote.ingest import published as _pub

    s = load_settings()
    only = [args.doc] if getattr(args, "doc", "") else None
    res = _pub.run(s, limit=int(args.limit or 0), dry_run=bool(args.dry_run),
                   only=only, use_llm=not bool(getattr(args, "no_llm", False)))
    st = res.get("stats") or {}
    print(_json.dumps({k: v for k, v in st.items() if k != "ok_items"},
                      ensure_ascii=False, indent=1)[:3000])
    for it in (st.get("ok_items") or [])[:20]:
        print(f"  {it['doc_id'][:36]:36s} {str(it.get('venue'))[:48]:48s} "
              f"c={it.get('confidence')} {it.get('source')}")
    return 0


def _classify(args) -> int:
    """全量学科分类（v1.18.0，R17-③）。"""
    from zjnote.ingest import classify as clf
    s = load_settings()
    manual = (getattr(args, "set", "") or "").strip()
    if manual:
        did, _, topic = manual.partition("=")
        res = clf.set_manual(s, did.strip(), topic=topic.strip())
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("ok") else 1
    st = clf.classify_all(s, dry_run=bool(getattr(args, "dry_run", False)),
                          limit=int(getattr(args, "limit", 0) or 0),
                          write_meta=not getattr(args, "no_meta", False),
                          force=bool(getattr(args, "force", False)))
    print(json.dumps(st, ensure_ascii=False, indent=2)[:4000])
    if getattr(args, "dry_run", False):
        return 0
    # 量不到即红：方向级覆盖率 <85% 视为分类体系不达标（用户 R17 决策 1 的验收线）
    return 0 if st.get("coverage", 0) >= 0.85 else 1


def _authors(args) -> int:
    """作者补写：`zjnote ingest authors [--backfill] [--llm] [--limit N]`。"""
    from zjnote.config import load_settings
    from zjnote.ingest import authors as A

    s = load_settings()
    r = A.backfill(s, dry_run=not getattr(args, "backfill", False),
                   allow_llm=bool(getattr(args, "llm", False)),
                   limit=int(getattr(args, "limit", 0) or 0))
    # ⚠ 第四十四轮教训（与 `qa reader` 同一个坑）：**给机器读的 JSON 绝不截断**。
    # 旧写法打 `[:4000]`，135 篇的清单在第 150 行被切断 ⇒ 下游 `json.loads` 直接炸，
    # 看起来像"命令失败"。现在：完整报告落盘，stdout 只打紧凑摘要。
    try:
        out = Path(s.library_root) / "data" / "qa" / "round44" / "authors-backfill.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(r, ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception:
        out = None
    items = r.get("items") or []
    got2 = [x for x in items if len(x.get("authors") or []) >= 2]
    print(json.dumps({"dry_run": r.get("dry_run"), "docs": r.get("docs"),
                      "applied": r.get("applied"), "found_ge2": len(got2),
                      "detail": str(out) if out else None}, ensure_ascii=False))
    return 0


def _health(args) -> int:
    from zjnote.ingest import repair
    s = load_settings()
    # v1.42.5（第四十二轮 D24/D27）：孤儿目录体检 + 一键补登记。
    # 起因：导入是"先落文件、后建库行"，被打断就留下"磁盘有、库里没有"的目录，
    # `qa tasks` 的 W44 会红，用户也会遇到"磁盘有这篇、界面上找不到"。
    if getattr(args, "orphans", False) or getattr(args, "register", False):
        if getattr(args, "register", False):
            r = repair.register_orphans(s, dry_run=getattr(args, "dry_run", False))
        else:
            r = repair.orphans(s)
        print(json.dumps(r, ensure_ascii=False, indent=2))
        return 0
    r = repair.health(s)
    print(json.dumps(r["summary"], ensure_ascii=False, indent=2))
    return 0


def _run_legacy(script: str, args: list[str]) -> int:
    import subprocess
    import sys
    s = load_settings()
    p = s.library_root / "scripts" / script
    if not p.exists():
        print(f"找不到 v0.1 脚本：{p}")
        return 2
    proc = subprocess.run([sys.executable, str(p)] + args, cwd=str(p.parent),
                          capture_output=True, text=True)
    print((proc.stdout or "").strip()[-4000:])
    if proc.returncode != 0:
        print((proc.stderr or "")[-1500:], file=sys.stderr)
    return proc.returncode


def _fix_meta(args) -> int:
    a = []
    if args.dirty: a.append("--dirty")
    if args.apply: a.append("--apply")
    if args.upgrade_pub: a.append("--upgrade-pub")
    if args.only_new: a.append("--only-new")
    if args.since: a += ["--since", args.since]
    return _run_legacy("fix_meta.py", a)


def _lint(args) -> int:
    return _run_legacy("lint.py", [])


def _zip(args) -> int:
    from zjnote.ingest import zip_in
    r = zip_in.run(load_settings(), zip_path=args.zip_path, dir_path=args.dir_path,
                   date=args.date, brief=args.brief, on_dup=args.on_dup,
                   dry_run=args.dry_run, index_new=not args.no_index)
    out = {k: v for k, v in r.items() if k not in ("legacy_stderr_tail",)}
    print(json.dumps(out, ensure_ascii=False, indent=2)[:3000])
    if r.get("legacy_stderr_tail"):
        print("--- legacy stderr ---")
        print("\n".join(r["legacy_stderr_tail"]))
    return 0 if r.get("ok") else 1


def _plan(args) -> int:
    from zjnote.ingest import repair
    r = repair.build_plan(load_settings())
    print(json.dumps({"by_kind": r["by_kind"], "rows": len(r["rows"]),
                      "csv": r["csv_path"]}, ensure_ascii=False, indent=2))
    return 0


def _repair_local(args) -> int:
    from zjnote.ingest import repair
    r = repair.repair_local(load_settings(), apply=args.apply, limit=args.limit)
    print(json.dumps(r, ensure_ascii=False, indent=2))
    return 0


def _repair(args) -> int:
    from zjnote.ingest import repair
    r = repair.repair(load_settings(), apply=args.apply, gap=args.gap, limit=args.limit)
    print(json.dumps({k: v for k, v in r.items() if k != "results"}, ensure_ascii=False, indent=2))
    for x in r["results"][:10]:
        print(" ", x.get("doc_id"), "→", x.get("action") or ("ok" if x.get("ok") else x.get("error")))
    return 0


def _report(args) -> int:
    from zjnote.ingest import repair
    print(repair.report(load_settings()))
    return 0


def _notes_gap(args) -> int:
    from zjnote.ingest import note_fix
    r = note_fix.audit(load_settings())
    print(json.dumps(r, ensure_ascii=False, indent=2))
    return 0


def _notes_fix_tldr(args) -> int:
    import json as _json
    from pathlib import Path as _P
    from zjnote.ingest import note_fix
    s = load_settings()
    ids = list(args.doc or [])
    if args.from_gap:
        d = s.library_root / "notes" / "reports"
        cands = sorted(d.glob("note_gap_*.json"))
        if not cands:
            print("找不到 note_gap_*.json，请先跑 ingest notes-gap")
            return 2
        ids += _json.loads(_P(cands[-1]).read_text(encoding="utf-8")).get("zero_cost") or []
    if not ids:
        print("没有指定文档（用 --doc 或 --from-gap）")
        return 2
    r = note_fix.fix_tldr_batch(s, ids, apply=args.apply)
    print(json.dumps(r, ensure_ascii=False, indent=2)[:1500])
    return 0


def _notes_regen(args) -> int:
    from pathlib import Path as _P
    from zjnote.ingest.notes_gen import regen_batch
    ids = [x.strip() for x in _P(args.ids_file).read_text(encoding="utf-8").split() if x.strip()]
    if not ids:
        print("ids 文件为空")
        return 2
    print(f"批量重生 {len(ids)} 篇，并发 {args.workers}")
    r = regen_batch(load_settings(), ids, workers=args.workers, index=args.index)
    print(json.dumps(r, ensure_ascii=False, indent=2)[:2000])
    return 0


def _note(args) -> int:
    from zjnote.ingest.notes_gen import generate_note
    print(json.dumps(generate_note(load_settings(), args.doc, force=args.force,
                                   index=not getattr(args, "no_index", False)),
                     ensure_ascii=False, indent=2))
    return 0


def _delete(args) -> int:
    """删除一篇文献（v1.24.0，R23-E）。"""
    from zjnote.ingest import remove as remove_mod

    s = load_settings()
    imp = remove_mod.impact(s, args.doc_id)
    if not imp.get("ok"):
        print(f"✗ {imp.get('error')}")
        return 1
    print(json.dumps(imp, ensure_ascii=False, indent=2))
    if not args.i_know:
        print("\n（只做了体检，没有删除。加 --i-know 才会**彻底删除**，不可恢复）")
        return 0
    if not args.force:
        hint = str(imp.get("confirm_hint") or "")
        typed = input(f"键入标题前 {len(hint)} 个字符以确认删除：").strip()
        if typed.lower() != hint.lower():
            print("✗ 确认串不匹配，已取消")
            return 2
    out = remove_mod.remove(s, args.doc_id)
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0 if out.get("ok") else 1
