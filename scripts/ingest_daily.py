#!/usr/bin/env python3
"""ingest_daily.py v2.0 —— 每日/周/月文献 zip/目录 → 入库（papers + notes/reports + 增量索引 + 日报回填 + 可选摘要）。

支持 ResearchSpace/daily_paper_tracker 结构（含三类目录）：
  workspace/<YYYY-MM-DD>/02_pdfs/{arxiv_id}[_vN].pdf        # 日
  workspace/<YYYY-MM-monthly>/...                            # 月聚合
  workspace/<YYYY-MM-DD-weekly>/...                          # 周聚合
  workspace/<dir>/05_reports/{daily,weekly,monthly}_report_*.md

规则真源：skills/kb-paper-ingest/rules.md（R1-R13）。要点：
  id 归一化剥 _vN；同 id 多版本取最高；🗑️ 清理清单（日报/周报/月报解析）∩ zip 内 id → excluded 入 _problems.json；
  在库件 --on-dup enrich：仅追加 meta._daily_brief 与 note.md「日报视角」小节（BRIEF 标记块整段替换，幂等），
  绝不重置 paper.pdf / meta 核心字段 / status/rating/tags/added。
  收尾对当日新件跑 fix_meta.is_dirty 只读扫描（A 轮 Tier 形态兜底，零编造红线：异常仅记录不臆修）。
  批次结束落盘 <date>.ingest_plan.json（可回放）+ notes/reports/.survey_trigger.json（供 kb-domain-survey 联动）。

用法：
  python3 ingest_daily.py --zip "new/每日文献检索与精读汇总_*.zip" --brief --on-dup enrich
  python3 ingest_daily.py --zip X.zip --date 2026-10-16 --brief
  python3 ingest_daily.py --zip X.zip --dry-run --brief      # 白盒四桶计数
  python3 ingest_daily.py --pdf 2610.14686.pdf --brief
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
import tempfile
import time
import zipfile
from pathlib import Path

import common
import classify_domain
import daily_brief
import fetch_meta
import fix_meta
import index_build

ARXIV_ID_RE = re.compile(r"^\d{4}\.\d{4,5}$")
VER_RE = re.compile(r"_v(\d+)$", re.IGNORECASE)
DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
MONTH_RE = re.compile(r"^\d{4}-\d{2}-monthly$")
WEEK_RE = re.compile(r"^\d{4}-\d{2}-\d{2}-weekly$")
BRIEF_MARK = "<!-- daily-brief -->"
BRIEF_END = "<!-- /daily-brief -->"


def norm_arxiv(ax: str) -> str:
    ax = (ax or "").strip().replace(".pdf", "").replace(".PDF", "")
    for pre in ("10.48550/arXiv.", "10.48550/arxiv.", "10.48550/", "arXiv:", "arxiv:"):
        if ax.startswith(pre):
            ax = ax[len(pre):]
    return re.sub(r"_?v\d+$", "", ax)


def _version(name: str) -> int:
    m = VER_RE.search(name.replace(".pdf", ""))
    return int(m.group(1)) if m else 1


_last_fetch_ts = 0.0


def _fetch_arxiv_retry(arxiv: str, tries: int = 4, gap: float = 3.0):
    """带节流+指数退避的 arXiv 拉取（窗口限流实证：zip2 weekly 连发 14 篇后批量失败）。
    gap 为最小批间间隔；第 i 次失败后额外退避 gap*2**i。"""
    global _last_fetch_ts
    last_err: Exception | None = None
    for i in range(tries):
        wait = gap - (time.time() - _last_fetch_ts)
        if wait > 0:
            time.sleep(wait)
        _last_fetch_ts = time.time()
        try:
            return fetch_meta.fetch_arxiv(arxiv)
        except fetch_meta.ArxivRateLimited as e:
            last_err = e
            backoff = min(120.0, 30.0 * (i + 1))  # 429：长冷却 30/60/90/120s
            print(f"  [429] {arxiv} 第{i+1}次限流，冷却 {backoff:.0f}s", file=sys.stderr)
            time.sleep(backoff)
        except RuntimeError as e:
            if "未找到" in str(e) or "无效" in str(e):
                raise  # 404/非法 id：不重试，直接让上层计 fail（不消耗限额）
            last_err = e
            backoff = gap * (2 ** i)
            print(f"  [retry] {arxiv} 第{i+1}次失败，退避 {backoff:.0f}s: {str(e)[:60]}", file=sys.stderr)
            time.sleep(backoff)
        except Exception as e:
            last_err = e
            backoff = gap * (2 ** i)
            print(f"  [retry] {arxiv} 第{i+1}次失败，退避 {backoff:.0f}s: {str(e)[:60]}", file=sys.stderr)
            time.sleep(backoff)
    raise last_err  # type: ignore[misc]


def _load_briefs(root: Path) -> dict:
    """对解压区 workspace 跑 daily_brief.aggregate，得到 briefs/cleaned。"""
    ws = root / "ResearchSpace" / "daily_paper_tracker" / "workspace"
    base = ws if ws.is_dir() else root
    return daily_brief.aggregate(base)


class Dedupe:
    """全库已有 arxiv id（归一化）/ paper id 集合，加载一次避免 per-PDF 扫全库。"""

    def __init__(self) -> None:
        self.arxiv_ids: set[str] = set()
        self.paper_ids: set[str] = set()
        for _, _pdir, meta in common.iter_papers():
            ax = norm_arxiv(meta.get("arxiv") or "")
            if ax:
                self.arxiv_ids.add(ax)
            if meta.get("id"):
                self.paper_ids.add(meta["id"])

    def exists(self, arxiv: str) -> bool:
        return arxiv in self.arxiv_ids or arxiv in self.paper_ids

    def add(self, meta: dict) -> None:
        ax = norm_arxiv(meta.get("arxiv") or "")
        if ax:
            self.arxiv_ids.add(ax)
        if meta.get("id"):
            self.paper_ids.add(meta["id"])


def _collect_days(root: Path) -> dict[str, dict]:
    ws = root / "ResearchSpace" / "daily_paper_tracker" / "workspace"
    base = ws if ws.is_dir() else root
    days: dict[str, dict] = {}
    if base.is_dir():
        for d in sorted(base.iterdir()):
            if not d.is_dir():
                continue
            if DAY_RE.match(d.name):
                kind = "daily"
            elif MONTH_RE.match(d.name):
                kind = "monthly"
            elif WEEK_RE.match(d.name):
                kind = "weekly"
            else:
                continue
            pdfs_dir, reps_dir = d / "02_pdfs", d / "05_reports"
            pdfs = sorted(pdfs_dir.glob("*.pdf")) if pdfs_dir.is_dir() else []
            # R6：同 id 多版本只留最高版本
            best: dict[str, tuple[int, Path]] = {}
            for p in pdfs:
                aid = norm_arxiv(p.stem)
                v = _version(p.name)
                if aid not in best or v > best[aid][0]:
                    best[aid] = (v, p)
            days[d.name] = {
                "pdfs": [t[1] for _aid, t in sorted(best.items())],
                "reports": sorted(reps_dir.glob("*_report_*.md")) if reps_dir.is_dir() else [],
                "kind": kind,
                "total_files": len(pdfs),
            }
    return days

# --- R8 日报回填：meta._daily_brief + note「日报视角」小便 ---

_BRIEF_KEYS = ("rating", "hot", "aidc_relevance", "brief_method",
               "brief_limitations", "aidc_implications", "brief_abstract")


def _brief_block(brief: dict | None) -> dict | None:
    if not brief:
        return None
    block = {"report": brief.get("report"), "report_kind": brief.get("report_kind"),
             "cleaned": False, "parsed_at": time.strftime("%Y-%m-%d")}
    for k in _BRIEF_KEYS:
        v = brief.get(k)
        block[k] = v if v else "[待验证]" if k.startswith("brief_") or k == "aidc_implications" else ""
    return block


def _section_md(block: dict) -> str:
    def row(label: str, key: str) -> str | None:
        v = (block.get(key) or "").strip()
        return f"- {label}：{v}" if v and v != "[待验证]" else None
    lines = [BRIEF_MARK, f"## 日报视角（来源：{block['report']}）"]
    head = f"- ★ 评级：{block.get('rating') or '未知'}{(('  ' + block['hot']) if block.get('hot') else '')}"
    lines.append(head)
    for label, key in (("AIDC 相关度", "aidc_relevance"), ("核心方法", "brief_method"),
                       ("主要局限", "brief_limitations"), ("AIDC 启示", "aidc_implications"),
                       ("摘要", "brief_abstract")):
        r = row(label, key)
        if r:
            lines.append(r)
    lines.append(BRIEF_END)
    return "\n".join(lines)


def upsert_note_brief(note_path: Path, block: dict) -> None:
    """若在 ☐ 已有 BRIEF 标记段则整段替换；否则插到 frontmatter 之后、正文之前。note 不存在则建最小骨架。"""
    sec = _section_md(block)
    if note_path.exists():
        txt = note_path.read_text(encoding="utf-8")
        if BRIEF_MARK in txt and BRIEF_END in txt:
            pre, rest = txt.split(BRIEF_MARK, 1)
            _, post = rest.split(BRIEF_END, 1)
            txt = pre + sec + post
        else:
            m = re.match(r"^---\n.*?\n---\n", txt, re.S)
            if m:
                txt = txt[:m.end()] + "\n" + sec + "\n\n" + txt[m.end():]
            else:
                txt = sec + "\n\n" + txt
    else:
        # note 不存在：用 generate_note.render_front 同款 frontmatter（lint 契约），后接日报视角小节
        meta_p = note_path.parent / "meta.json"
        if meta_p.exists():
            import generate_note
            meta = common.load_json(meta_p)
            txt = generate_note.render_front(meta) + "\n" + sec + "\n"
        else:
            txt = f"---\nid: \nupdated: {time.strftime('%Y-%m-%d')}\n---\n\n{sec}\n"
    note_path.write_text(txt, encoding="utf-8")


def _apply_brief(dom: str, pid: str, block: dict | None) -> None:
    """enrich/new 公共收尾：meta._daily_brief + note 小节。只读写 meta.json，不重渲 ref.bib。
    block=None（无日报命中）时静默跳过——enrich 仍计桶但不写任何内容。"""
    if not block:
        return
    pdir = common.paper_dir(dom, pid)
    mp = pdir / "meta.json"
    meta = common.load_json(mp) if mp.exists() else None
    if meta:
        meta["_daily_brief"] = block
        common.save_json(mp, meta)
    upsert_note_brief(pdir / "note.md", block)


def _copy_report(src: Path) -> Path:
    dst_dir = common.NOTES_DIR / "reports"
    dst_dir.mkdir(parents=True, exist_ok=True)
    dst = dst_dir / src.name
    if dst.exists():
        if dst.read_bytes() == src.read_bytes():
            return dst
        base, i = dst.stem, 2
        while (dst_dir / f"{base}-v{i}.md").exists():
            i += 1
        dst = dst_dir / f"{base}-v{i}.md"
    shutil.copy2(src, dst)
    return dst


def _meta_by_id(pid: str) -> "tuple[str, dict] | tuple[None, None]":
    for dom, pdir, meta in common.iter_papers():
        if meta.get("id") == pid or norm_arxiv(meta.get("arxiv") or "") == pid:
            return dom, meta
    return None, None


def _safe_arxiv_batch(ids: list[str]) -> dict[str, dict]:
    """一次性批量预拉取（fix_meta.arxiv_batch）；单批失败不拖垮全量——失败段缺席，
    由 ingest_pdf 的单篇 _fetch_arxiv_retry 兜底。"""
    out: dict[str, dict] = {}
    for i in range(0, len(ids), 30):
        chunk = ids[i:i + 30]
        try:
            out.update(fix_meta.arxiv_batch(chunk))
        except Exception as e:
            print(f"  [batch] 批 {i}-{i+len(chunk)} 预拉取失败，走单篇兜底: {str(e)[:60]}")
            # 单批失败时该批缺席，不追加；批间节流由 arxiv_batch 内部控制
    return out


def ingest_pdf(pdf_path: Path, dedupe: Dedupe, *, dry: bool = False,
               with_note: bool = False, model: str = "DeepSeek-V4-Flash",
               fallback_domain: str = "model-perf",
               briefs: dict | None = None, cleaned: set | None = None,
               on_dup: str = "skip", prefetch: dict | None = None) -> tuple[str, str]:
    arxiv = norm_arxiv(pdf_path.stem)
    if not ARXIV_ID_RE.match(arxiv):
        return "fail", f"{pdf_path.name} 非合法 arXiv id 文件名"
    briefs = briefs or {}
    if cleaned and arxiv in cleaned:
        return "excluded", f"{arxiv} 日报已清理（🗑️ benched），不入库"
    brief = briefs.get(arxiv)
    block = _brief_block(brief)
    if dedupe.exists(arxiv):
        if on_dup != "enrich":
            return "skip", "已在库"
        if dry:
            return "enrich", f"{arxiv} ← {brief['report'] if brief else '无日报命中'}"
        dom, _meta = _meta_by_id(arxiv)
        if not dom:
            return "fail", f"{arxiv} 在 dedupe 集但找不到 meta"
        _apply_brief(dom, arxiv, block)
        return "enrich", f"{arxiv} 回填日报小节（{brief['report'] if brief else '无报告'}）"
    if dry:
        tag = "brief✓" if brief else "brief✗"
        return "new", f"→ (dry, 未拉取 arXiv) {tag} | {arxiv}"
    fields = (prefetch or {}).get(arxiv)
    if fields is not None:
        fields = dict(fields)                       # 不污染 prefetch 缓存
        fields["venue"] = fields.get("venue") or "arXiv"  # 与单篇路径口径一致
    if fields is None:
        try:
            fields = _fetch_arxiv_retry(arxiv)
        except Exception as e:
            return "fail", f"arXiv fetch 失败: {str(e)[:80]}"
    title = fields.get("title", "")
    abstract = fields.get("abstract", "") or ""
    cat = fields.get("primary_category", "") or ""
    dom, score, _r = classify_domain.classify(title, abstract, cat)
    pending = False
    if dom is None:
        dom = fallback_domain
        pending = True
    meta = fetch_meta.build_meta(fields, dom)
    meta["id"] = arxiv  # R2：直投 id = arXiv 号（去版本号）
    meta["source"] = "daily-zip"
    if pending:
        meta["tags"] = sorted(set((meta.get("tags") or []) + ["待分类"]))
    pdir = common.paper_dir(dom, meta["id"])
    existed = pdir.exists()
    fetch_meta.save_meta(meta, dom)
    shutil.copy2(pdf_path, pdir / "paper.pdf")
    dedupe.add(meta)
    note_status = "off"
    if with_note:
        import generate_note
        st, _ = generate_note.gen_one(dom, pdir, meta, model=model)
        note_status = st
    if block:
        _apply_brief(dom, meta["id"], block)
        note_status = (note_status + "+brief").strip("+")
    return ("skip" if existed else "new", f"{meta['id']} → {dom} note:{note_status}")


def main(argv=None) -> int:
    p = argparse.ArgumentParser()
    src = p.add_mutually_exclusive_group(required=True)
    src.add_argument("--zip")
    src.add_argument("--dir")
    src.add_argument("--pdf", help="单篇 arXiv PDF 路径（每天随手丢一篇的场景）")
    p.add_argument("--date")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--no-index", action="store_true")
    p.add_argument("--notes", action="store_true")
    p.add_argument("--model", default="DeepSeek-V4-Flash")
    p.add_argument("--brief", action="store_true", help="吸收日报配套信息到 meta._daily_brief / note 小节")
    p.add_argument("--exclusions", help="清理排除清单文件（逐行 id，如 scripts/exclusions.txt），与 zip 内日报清理集取并集")
    p.add_argument("--on-dup", choices=["skip", "enrich"], default="skip",
                   help="在库件策略：skip=跳过（v1 行为）；enrich=回填日报视角（Q1=B）")
    args = p.parse_args(argv)

    dedupe = Dedupe()
    stamp = time.strftime("%Y-%m-%d")
    log = [f"# 每日入库日志 {time.strftime('%Y-%m-%d %H:%M')}", ""]
    total = {"new": 0, "skip": 0, "fail": 0, "enrich": 0, "excluded": 0}
    new_ids: list[tuple[str, str]] = []   # (domain, id)
    plan: list[dict] = []

    if args.pdf:
        st, info = ingest_pdf(Path(args.pdf), dedupe, dry=args.dry_run,
                              with_note=args.notes, model=args.model, on_dup=args.on_dup)
        total[st] += 1
        log.append(f"- [{st}] {Path(args.pdf).stem}: {info}")
        print(f"[{st}] {info}")
    else:
        with tempfile.TemporaryDirectory(prefix="ingest_daily_") as td:
            if args.zip:
                with zipfile.ZipFile(args.zip) as z:
                    z.extractall(td)
                root = Path(td)
            else:
                root = Path(args.dir)
            briefs, cleaned = ({}, set())
            if args.brief:
                agg = _load_briefs(root)
                briefs, cleaned = agg_briefs_from(agg)
            if args.exclusions:
                xf = Path(args.exclusions)
                if xf.is_file():
                    extra = {ln.strip() for ln in xf.read_text(encoding="utf-8").splitlines()
                             if ln.strip() and not ln.startswith("#")}
                    before = len(cleaned)
                    cleaned |= extra
                    if extra:
                        log.append(f"外部排除清单: {xf}（+{len(cleaned)-before} 条，合计 {len(cleaned)}）")
                log.append(f"日报吸收：briefs={len(briefs)} cleaned={len(cleaned)} "
                           f"({', '.join(agg['reports_scanned'])})")
            days = _collect_days(root)
            if args.date:
                days = {k: v for k, v in days.items() if k == args.date}
            if not days:
                print("未找到 workspace/<date> 结构", file=sys.stderr)
                return 1
            # 批量预拉取：全 zip 待 new 的 id（dedupe miss 且未清理）一次批完
            prefetch: dict = {}
            if not args.dry_run:
                todo = sorted({norm_arxiv(p.stem)
                               for b in days.values() for p in b["pdfs"]}
                              - {a for a in cleaned})
                todo = [a for a in todo if ARXIV_ID_RE.match(a) and not dedupe.exists(a)]
                if todo:
                    t0 = time.time()
                    prefetch = _safe_arxiv_batch(todo)
                    log.append(f"批量预拉取: {len(prefetch)}/{len(todo)} 成功，耗时 {time.time()-t0:.0f}s")
                    print(log[-1], flush=True)
                    if len(prefetch) < max(1, len(todo) // 2):
                        msg = (f"⚠️ 预拉取成功率过低（{len(prefetch)}/{len(todo)}），疑似 arXiv 限流窗口未过；"
                               f"本次中断以免单篇兜底大量消耗配额，可稍后原命令重跑（幂等）。")
                        print(msg, file=sys.stderr)
                        log.append(msg)
                        _flush_log(log)
                        return 2
            for date, bundle in days.items():
                log.append(f"## {date}（{bundle['kind']}，pdf={len(bundle['pdfs'])}）")
                for rep in bundle["reports"]:
                    if not args.dry_run:
                        dst = _copy_report(rep)
                        log.append(f"- 报告: {rep.name} → {dst.relative_to(common.ROOT)}")
                    else:
                        log.append(f"- 报告: {rep.name}（dry）")
                for pdf in bundle["pdfs"]:
                    st, info = ingest_pdf(pdf, dedupe, dry=args.dry_run,
                                          with_note=args.notes, model=args.model,
                                          briefs=briefs, cleaned=cleaned, on_dup=args.on_dup,
                                          prefetch=prefetch)
                    total[st] += 1
                    pid = norm_arxiv(pdf.stem)
                    if st == "new" and not args.dry_run:
                        dom = info.split(" → ")[1].split(" ")[0] if " → " in info else "?"
                        new_ids.append((dom, pid))
                        plan.append({"id": pid, "action": "new", "domain": dom,
                                     "report": (briefs.get(pid) or {}).get("report"),
                                     "day": date})
                    elif st == "enrich" and not args.dry_run:
                        plan.append({"id": pid, "action": "enrich",
                                     "report": (briefs.get(pid) or {}).get("report"), "day": date})
                    elif st == "excluded":
                        plan.append({"id": pid, "action": "excluded", "day": date})
                    line = f"- [{st}] {pdf.stem}: {info}"
                    log.append(line)
                    if args.dry_run:
                        print(line, flush=True)
                log.append("")

    summary = ("合计 new={new} enrich={enrich} skip={skip} "
               "excluded={excluded} fail={fail}").format(**total)
    log.insert(2, summary + "\n")
    print(summary)

    if not args.dry_run:
        _flush_log(log)
        rdir = common.NOTES_DIR / "reports"
        rdir.mkdir(parents=True, exist_ok=True)
        # 可回放 plan（rules.md §13）
        plan_path = rdir / f".{time.strftime('%Y-%m-%d')}.ingest_plan.json"
        _append_plan(plan_path, plan)
        # C3：新件质量兜底（只读扫描，dirty 仅记录到 _problems，等待 fix_meta 主流程）
        dirty_new = []
        for dom, pid in new_ids:
            mp = common.paper_dir(dom, pid) / "meta.json"
            if mp.exists():
                meta = common.load_json(mp)
                bad = fix_meta.is_dirty(meta) if meta else ["meta-missing"]
                if bad:
                    dirty_new.append({"id": f"{dom}/{pid}", "issues": bad})
        # 综述联动信号（rules.md §11）
        trig = {"affected_domains": {}, "topic_drift_threshold": 0.3,
                "catalog_rebuild_min": 20, "generated_at": time.strftime("%Y-%m-%d")}
        for dom, _pid in new_ids:
            trig["affected_domains"][dom] = trig["affected_domains"].get(dom, 0) + 1
        _append_plan(rdir / ".survey_trigger.json", [trig])
        # Q3=A：excluded（🗑️ 命中）写 _problems 式单独清单，永不入 papers/
        exc_ids = sorted({r["id"] for r in plan if r.get("action") == "excluded"})
        if exc_ids:
            _append_plan(rdir / ".excluded_ids.json", [
                {"id": i, "plan_day": next((r.get("day") for r in plan if r["id"] == i and r.get("action") == "excluded"), ""),
                 "reason": "日报清理（不在聚焦领域）", "recorded_at": stamp} for i in exc_ids])
            print(f"🗑️ excluded {len(exc_ids)} 篇 → notes/reports/.excluded_ids.json")
        if dirty_new:
            _append_plan(rdir / ".ingest_dirty_new.json", dirty_new)
            print(f"⚠️ 当日新件疑似 dirty {len(dirty_new)} 条，见 .ingest_dirty_new.json")
        print("日志:", (rdir / f"ingest_log_{time.strftime('%Y-%m-%d')}.md").relative_to(common.ROOT))
        if not args.no_index:
            stats = index_build.build_index(rebuild=False, with_embed=False)
            print("增量索引:", stats)
    return 0


def _flush_log(log: list) -> None:
    """把 log 数组追加到 ingest_log_<today>.md（中断/失败分支与正常收尾共用，防丢审计）。"""
    rdir = common.NOTES_DIR / "reports"
    rdir.mkdir(parents=True, exist_ok=True)
    lp = rdir / f"ingest_log_{time.strftime('%Y-%m-%d')}.md"
    mode = "a" if lp.exists() else "w"
    with lp.open(mode, encoding="utf-8") as f:
        f.write("\n".join(log) + "\n\n")


def _append_plan(path: Path, items: list) -> None:
    """追加写 plan（多条目共用一个 json 数组文件），保证可回放不覆盖。"""
    old = []
    if path.exists():
        try:
            old = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            old = []
    path.write_text(json.dumps(old + items, ensure_ascii=False, indent=1), encoding="utf-8")


def agg_briefs_from(agg: dict) -> tuple[dict, set]:
    return agg["briefs"], set(agg["cleaned"])


if __name__ == "__main__":
    sys.exit(main())
