#!/usr/bin/env python3
"""书目元数据核验与回填（第四十五轮 · P0 红线）。

用户 2026-11-25：

> "作者录入影响到文献引用，而文献引用的数据绝对不允许有任何谬误……这是绝对红线，
>  必须准确（可以通过网络 Crossref 辅助核实，绝对不允许只凭借自己半吊子脚本就下定论）"

## 这个脚本做什么

对库里每篇文献：

1. **本地改进**：题名若像刊头/碎裂 → 用 `titlefix.extract_title` 重新抽；作者按"作者带"
   多行整取（`authors._first_page_detail`）。
2. **权威核验**：`bibverify.verify_record()` 依次查 Crossref（DOI 直查 → 题名检索）、
   arXiv（id → 题名）、DataCite（`10.48550/*`）；**容器记录（期刊/丛书）不算命中**。
3. **落地**：`verified` ⇒ 以权威源覆盖题名/作者/年/venue/DOI，旧值整份留在 `bib_before`；
   `needs_review` ⇒ **不动**，但把状态、原因、证据写进 `meta.bib` 供人工复核；
   假 DOI（占位符 / 只解析到容器记录）⇒ **清空**（宁可没有，也不能错）。
4. **报告**：逐篇 Before/After/依据 落 `notes/reports/`，可逐条复核。

## 用法

    # 只看结论，不写任何文件（默认）
    python3 scripts/bib_verify.py --scope needing

    # 真写（覆盖 meta.json + documents 行）
    python3 scripts/bib_verify.py --scope needing --apply

    # 只核验有 DOI 的那批（最快，先看规则对不对）
    python3 scripts/bib_verify.py --scope doi --apply

    # 断网复跑（全部走缓存，用于验证"结果可复现"）
    python3 scripts/bib_verify.py --scope needing --no-network

`--scope`：
    doi      只有读了 DOI 的篇
    suspect  题名像刊头/碎裂、或作者 <2 位、或 DOI 语法非法 的篇
    needing  上述 + `meta.bib` 缺失（= 从未核验过）
    all      全库
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / ".pylibs"))

from zjnote.config import load_settings                    # noqa: E402
from zjnote.ingest import authors as A                     # noqa: E402
from zjnote.ingest import bibverify as B                    # noqa: E402
from zjnote.ingest import titlefix as T                     # noqa: E402
# P1-9b：脚本隔离守卫（读真实库允许；写真实库需 --allow-real，见 scripts/_guard.py）
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: E402

STATE = "bib_verify_state.json"


def _meta_path(papers_dir: Path, domain: str, paper_id: str) -> Path:
    return papers_dir / domain / paper_id / "meta.json"


def _load_json(p: Path) -> dict:
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _write_json(p: Path, data: dict) -> None:
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(p)


def _suspicious(row: sqlite3.Row, meta: dict) -> bool:
    title = str(row["title"] or "")
    doi = str(row["doi"] or "")
    try:
        n_auth = len(json.loads(row["authors_json"] or "[]"))
    except Exception:
        n_auth = 0
    if T.is_masthead(title) or T.looks_garbled(title):
        return True
    if n_auth < 2:
        return True
    if doi and not B.doi_syntax_ok(doi):
        return True
    return False


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="书目核验与回填（P0 红线）")
    ap.add_argument("--scope", default="needing",
                    choices=("doi", "suspect", "needing", "all"))
    ap.add_argument("--apply", action="store_true", help="真写（默认只报告）")
    _guard.add_allow_real(ap)
    ap.add_argument("--limit", type=int, default=0, help="最多处理 N 篇（0=不限）")
    ap.add_argument("--only", default="", help="只处理 doc_id 含该子串的篇")
    ap.add_argument("--no-network", action="store_true", help="只用缓存，不联网")
    ap.add_argument("--retry-misses", action="store_true",
                    help="对上次网络失败的篇重新尝试")
    ap.add_argument("--report", default="", help="报告路径（默认自动按日期命名）")
    ap.add_argument("--all-status", action="store_true",
                    help="连已有台账（needs_review/unverified）的篇也重跑；默认只跑缺台账的")
    ap.add_argument("--stamp-deferred", action="store_true",
                    help="把网络/限流失败的篇也写进台账（status=unverified, reason=network）")
    args = ap.parse_args(argv)
    _guard.gate_write("bib_verify", write=args.apply, allow_real=args.allow_real)

    s = load_settings()
    conn = _guard.sqlite_rw(s.data_dir / "index.sqlite", script="bib_verify",
                               write=args.apply, allow_real=args.allow_real, timeout=30)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "SELECT doc_id, domain, paper_id, title, authors_json, doi, year, venue, meta_json,"
        " pdf_path FROM documents ORDER BY doc_id").fetchall()

    state_path = Path(s.data_dir) / STATE
    state = _load_json(state_path)
    seen = state.get("seen") or {}

    picked = []
    for r in rows:
        doc_id = str(r["doc_id"])
        if args.only and args.only not in doc_id:
            continue
        # ⚠ 选择阶段**不能逐篇读 meta.json**：全库 1,459 个文件在 9p 上要读好几分钟
        # （实测：`--scope suspect` 光筛选就超过 4 分钟，看起来像"卡死"）。
        # `documents.meta_json` 与 meta.json 由 T7 门禁保证一致，直接用它。
        try:
            meta = json.loads(r["meta_json"] or "{}") or {}
        except Exception:
            meta = {}
        has_doi = bool(str(r["doi"] or "").strip())
        verified_before = ((meta.get("bib") or {}).get("status") == "verified")
        if args.scope == "doi" and not has_doi:
            continue
        if args.scope == "suspect" and not _suspicious(r, meta):
            continue
        # 第 22 轮观察（选择口径）：`needing` 只该跑**还没有台账**的篇。
        # 旧口径"跳过 verified 且不可疑的"会把 needs_review/unverified 也重新拉进来，
        # 在限流环境下白烧请求额度、bib_missing 却一动不动（实测 490 vs 707 对不上）。
        _st = str((meta.get("bib") or {}).get("status") or "")
        if args.scope == "needing" and _st and not args.all_status:
            continue
        if args.scope == "needing" and (verified_before and not _suspicious(r, meta)):
            continue
        # 上次因网络/限流失败的篇：默认跳过，`--retry-misses` 时重试。
        # ⚠ 判据必须是 `reason` 而不是 `status`：网络失败记的是
        # `status=unverified, reason=network`，按 status 判会永远不重试。
        if str(seen.get(doc_id, {}).get("reason") or "") == "network" \
                and not args.retry_misses:
            continue
        picked.append((r, meta))
        if args.limit and len(picked) >= args.limit:
            break

    # ===== 批量预取 arXiv（一次 50 个 id）=====
    # 逐篇查 arXiv 会被它的"每 3 秒 1 次"限速拖到几小时（实测 10 分钟只推进 43 篇），
    # 而 `id_list` 支持逗号分隔批量取 ⇒ 653 篇只要 14 次请求。
    ax_map: dict = {}
    if not args.no_network:
        ids = []
        for r, meta in picked:
            did = str(r["doc_id"])
            aid = str(meta.get("arxiv") or "").strip()
            if not aid:
                m = re.search(r"(?<![0-9])(\d{4}\.\d{4,5})", did)
                aid = m.group(1) if m else ""
            if aid:
                ids.append(aid)
        if ids:
            uniq = sorted(set(ids))
            print(f"批量预取 arXiv：{len(uniq)} 个 id（每 50 个一次请求）…")
            ax_map = B.arxiv_by_ids(s, uniq)

    print(f"待核验 {len(picked)} 篇（scope={args.scope}, apply={bool(args.apply)}, "
          f"online={not args.no_network}）")
    t0 = time.time()
    stats = {"verified": 0, "needs_review": 0, "unverified": 0}
    deferred = 0
    locked = 0
    changes = []
    for i, (r, meta) in enumerate(picked, 1):
        doc_id = str(r["doc_id"])
        pdf = Path(str(r["pdf_path"] or ""))
        cur_title = str(meta.get("title") or r["title"] or "")
        cur_auth = meta.get("authors") or json.loads(r["authors_json"] or "[]") or []
        cur_doi = str(meta.get("doi") or r["doi"] or "")
        # --- ① 本地改进：题名像刊头/碎裂才重抽；作者带多行整取 ---
        title = cur_title
        if pdf.is_file() and (T.is_masthead(cur_title) or T.looks_garbled(cur_title)
                              or not cur_title.strip()):
            cand, src = T.best_title("", pdf)
            if cand and not T.is_masthead(cand):
                title = cand
        local_auth = list(cur_auth)
        if pdf.is_file() and len(local_auth) < 3:
            try:
                det = A._first_page_detail(pdf, title)
                got = det.get("authors") or []
                if len(got) > len(local_auth):
                    local_auth = got
            except Exception:
                pass
        # --- ② 权威核验 ---
        # arXiv 号：优先 meta，其次从 doc_id/题名里认（库内 `ml.attention/2002.05202` 这类
        # 篇的题名本身是 `arXiv:2002.05202v1 …` 的戳行，只有靠 id 才能查到权威记录）
        arxiv_id = str(meta.get("arxiv") or "").strip()
        if not arxiv_id:
            m_ax = re.search(r"(\d{4}\.\d{4,5})", doc_id) or re.search(
                r"arXiv:\s*(\d{4}\.\d{4,5})", cur_title, re.I)
            arxiv_id = m_ax.group(1) if m_ax else ""
        try:
            dec = B.verify_record(s, title=title, authors=local_auth, doi=cur_doi,
                                  year=str(r["year"] or ""), venue=str(r["venue"] or ""),
                                  arxiv=arxiv_id, online=not args.no_network)
        except Exception as e:                                     # noqa: BLE001
            dec = {"status": "unverified", "action": "keep", "reason": f"exception: {e}",
                   "record": {}, "diffs": {}, "tried": [], "evidence": {}}
        stats[dec.get("status") or "unverified"] = stats.get(dec.get("status") or "unverified", 0) + 1

        work = dict(meta)
        work.setdefault("title", cur_title)
        work.setdefault("authors", list(cur_auth))
        work.setdefault("doi", cur_doi)
        # 本地改进先落（即使还没来得及核验，也要把"刊头当题名"这种明显错值修掉）
        if title and title != cur_title:
            work["title"] = title
        if local_auth and local_auth != list(cur_auth):
            work["authors"] = local_auth
        res = B.apply_decision(work, dec)
        changed = res["changed"]
        if title != cur_title and "title" not in changed:
            changed.append("title")

        rec = {"doc_id": doc_id, "status": dec.get("status"), "reason": dec.get("reason") or "",
               "source": dec.get("source") or "", "matched_by": dec.get("matched_by") or "",
               "sim": dec.get("sim"), "changed": changed,
               "before": {"title": cur_title, "authors": list(cur_auth), "doi": cur_doi},
               "after": {"title": work.get("title"), "authors": work.get("authors"),
                         "doi": work.get("doi")},
               "evidence": dec.get("evidence") or {}, "tried": dec.get("tried") or []}
        changes.append(rec)
        seen[doc_id] = {"status": dec.get("status"), "reason": dec.get("reason") or "",
                        "at": time.strftime("%Y-%m-%dT%H:%M:%S")}

        flag = "✓" if dec.get("status") == "verified" else ("!" if dec.get("status") == "needs_review" else "?")
        print(f"  [{i}/{len(picked)}] {flag} {doc_id[:64]:<64} "
              f"{dec.get('status'):<12} {','.join(changed) or '-'}"
              f"{'  Δauthors ' + str(len(cur_auth)) + '→' + str(len(work.get('authors') or [])) if 'authors' in changed else ''}")

        _reason = str(dec.get("reason") or "")
        _deferred = (_reason == "network") and not args.stamp_deferred
        if _deferred:
            deferred += 1

        if args.apply and not _deferred:
            # ⚠ **先写 DB，成功后再写 meta.json**（第四十五轮实测踩坑）：
            # 并发回填时 DB 会被锁（`database is locked`），旧实现先写 meta.json ⇒
            # 磁盘上已是新值、库里还是旧值，正好制造出 `qa tails` T7 要抓的"两边各说一套"。
            # 现在带重试（SQLite 写锁通常几百毫秒释放），锁死则跳过 meta 写入并记账，
            # 下次重跑会补上 —— 绝不留下"只改一半"的状态。
            _ok = False
            for _try in range(6):
                try:
                    conn.execute(
                        "UPDATE documents SET title=?, authors_json=?, doi=?, year=?, venue=?,"
                        " meta_json=? WHERE doc_id=?",
                        (str(work.get("title") or ""),
                         json.dumps(work.get("authors") or [], ensure_ascii=False),
                         str(work.get("doi") or ""),
                         str(work.get("year") or "") or None,
                         str(work.get("venue") or ""),
                         json.dumps(work, ensure_ascii=False), doc_id))
                    conn.commit()
                    _ok = True
                    break
                except sqlite3.OperationalError as _e:
                    if "lock" not in str(_e).lower():
                        raise
                    time.sleep(1.5 * (2 ** _try))
            if not _ok:
                print(f"      ! {doc_id} 写库失败（database is locked）→ 已跳过 meta 写入，重跑即补")
                locked += 1
                seen[doc_id] = {"status": "deferred_lock", "reason": "locked",
                                "at": time.strftime("%Y-%m-%dT%H:%M:%S")}
                state["seen"] = seen
                _write_json(state_path, state)
                continue
            mp = _meta_path(Path(s.papers_dir), r["domain"], r["paper_id"])
            if mp.is_file():
                _write_json(mp, work)
            state["seen"] = seen
            _write_json(state_path, state)
    if args.apply:
        conn.commit()
        state["seen"] = seen
        state["last_run"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        _write_json(state_path, state)

    # ---------------- 报告 ----------------
    out = Path(args.report) if args.report else (
        ROOT / "notes/reports" / f"{time.strftime('%Y-%m-%d')}-书目核验报告.md")
    out.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        f"# 书目核验报告（{time.strftime('%Y-%m-%d %H:%M')}）",
        "",
        f"- 口径：`scope={args.scope}` / apply={bool(args.apply)} / "
        f"online={not args.no_network} / 处理 {len(picked)} 篇 / 用时 {time.time() - t0:.0f}s",
        f"- 结论分布：verified {stats.get('verified', 0)} · "
        f"needs_review {stats.get('needs_review', 0)} · unverified {stats.get('unverified', 0)}",
        "",
        "| doc_id | 结论 | 依据 | 改动 | 题名 Before → After | 作者数 | DOI |",
        "|---|---|---|---|---|---|---|",
    ]
    for c in changes:
        b, a = c["before"], c["after"]
        title_cell = (b["title"] or "")[:60]
        if (a["title"] or "") != (b["title"] or ""):
            title_cell += " → " + (a["title"] or "")[:70]
        lines.append(
            f"| `{c['doc_id'][:60]}` | {c['status']} | {c['source'] or '-'}/{c['matched_by'] or '-'} "
            f"(sim={c['sim']}) {('· ' + c['reason']) if c['reason'] else ''} | "
            f"{', '.join(c['changed']) or '-'} | {title_cell} | "
            f"{len(b['authors'])} → {len(a['authors'] or [])} | "
            f"{(b['doi'] or '-')} → {(a['doi'] or '-')} |")
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\n报告：{out}")
    print(f"（其中 {deferred} 篇因网络/限流未落库，稍后用 --retry-misses 补）")
    if locked:
        print(f"（另有 {locked} 篇因数据库被锁未能写入，重跑即补）")
    print(f"结论：{stats} / 用时 {time.time() - t0:.0f}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
