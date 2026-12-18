#!/usr/bin/env python3
"""fix_tier_e.py —— Tier E 终端态论文自动收尾（kb-paper-ingest 配套；零编造）。

输入 11 篇 Tier E 清单（meta_fix_2026-10-23 口径）。策略：
 1) 可程序化查证的优先查证：OFC 程序码按 10.1364/OFC.2026.<Code> 直接查 Crossref；
    其余按既有 title/title_pdf/source_pdf 线索走 OpenAlex 搜索，仅在题名强匹配时采纳。
 2) 命中的：按白名单字段写回 title/authors/year/venue/doi/pub_type/pages/volume/issue/publisher，
    ref.bib 复用 fetch_meta.to_bibtex 重渲；`_sync.fix_tier_e` 记录 before/after 与证据 URL。
 3) 未命中/不可查证：不改书目核心字段；仅写 `_sync.fix_tier_e` 终态标记（placeholder/cfp/internal/unresolved）
    与已查证据，保证「待人工核对」状态被系统结论替代，但不臆造任何书目字段。

只动白名单字段与 _sync；status/rating/tags/added 等 curator 字段不碰。
用法：python3 fix_tier_e.py --dry-run | --apply
"""
from __future__ import annotations

import argparse
import html
import json
import re
import time
import urllib.parse
import urllib.request
from pathlib import Path

import common
import fetch_meta
import sys
# P1-9b：脚本隔离守卫（读真实库允许；写真实库需 --allow-real，见 scripts/_guard.py）
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: E402

UA = "LibraryKB/1.0 (mailto:local@example.invalid)"
CROSSREF = "https://api.crossref.org/works/"
OPENALEX = "https://api.openalex.org/works"

TIER_E = [
    ("model-perf", "1", {"kind": "internal", "query": None}),
    ("model-perf", "daydream", {"kind": "openalex_title", "query": "Daydream Accurately Estimating the Efficacy of Optimizations for DNN Training"}),
    ("model-perf", "daydream-accurately-estimating-the-ef-cacy-of-optimizations-for-dnn-training", {"kind": "openalex_title", "query": "Daydream Accurately Estimating the Efficacy of Optimizations for DNN Training"}),
    ("model-perf", "enable-javascript-and-cookies-to-continue", {"kind": "terminal", "cls": "placeholder-bot-block"}),
    ("model-perf", "genos-gigascience-2025", {"kind": "openalex_title", "query": "Genos GigaScience", "require_source": "GigaScience"}),
    ("model-perf", "genosm-biorxiv-2026", {"kind": "openalex_title", "query": "GenosM bioRxiv", "require_source": "bioRxiv"}),
    ("model-perf", "habitat", {"kind": "openalex_title", "query": "Habitat embodied AI platform"}),
    ("model-perf", "icc2027-cfp", {"kind": "terminal", "cls": "cfp-material"}),
    ("optical-interconnect", "m2f.4", {"kind": "ofc", "code": "M2F.4"}),
    ("optical-interconnect", "m3f.6", {"kind": "ofc", "code": "M3F.6"}),
    ("optical-interconnect", "tu2d.2", {"kind": "ofc", "code": "Tu2D.2"}),
]

WHITE_FIELDS = ("title", "authors", "year", "venue", "doi", "arxiv", "pub_type",
                "volume", "issue", "pages", "publisher")


def _get(url: str, timeout: int = 30) -> dict | None:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            if r.status == 404:
                return None
            return json.loads(r.read().decode("utf-8", "replace"))
    except Exception:
        return None


def crossref_doi(doi: str) -> dict | None:
    rec = _get(CROSSREF + urllib.parse.quote(doi, safe=""))
    return (rec or {}).get("message")


def openalex_search(query: str) -> dict | None:
    url = OPENALEX + "?per-page=5&search=" + urllib.parse.quote(query)
    rec = _get(url)
    return rec


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()


def _title_hit(want: str, got: str) -> bool:
    w, g = _norm(want), _norm(got)
    return bool(w and g and (w in g or g in w))


def from_crossref(msg: dict) -> dict:
    out = {}
    title = (msg.get("title") or [""])[0]
    if title:
        out["title"] = html.unescape(title)
    authors = []
    for a in msg.get("author") or []:
        name = " ".join(x for x in [a.get("given", ""), a.get("family", "")] if x).strip()
        if name:
            authors.append(name)
    if authors:
        out["authors"] = authors
    for k in ("volume", "issue", "publisher", "DOI"):
        pass
    if msg.get("DOI"):
        out["doi"] = msg["DOI"]
    if msg.get("container-title"):
        out["venue"] = html.unescape((msg.get("container-title") or [""])[0])
    for k in ("volume", "issue", "publisher"):
        if msg.get(k):
            out[k if k != "publisher" else "publisher"] = msg[k]
    if msg.get("page"):
        out["pages"] = msg["page"]
    y = fetch_meta._pick_year(msg) if hasattr(fetch_meta, "_pick_year") else 0
    if not y:
        for key in ("published-print", "published", "issued"):
            dp = (msg.get(key) or {}).get("date-parts")
            if dp:
                y = dp[0][0]
                break
    if y:
        out["year"] = y
    out["pub_type"] = "inproceedings" if (msg.get("container-title") or msg.get("event")) else "article"
    return out


def from_openalex(work: dict) -> dict:
    out = {}
    if work.get("display_name"):
        out["title"] = work["display_name"]
    authors = []
    for a in work.get("authorships") or []:
        nm = ((a.get("author") or {}).get("display_name") or "").strip()
        if nm:
            authors.append(nm)
    if authors:
        out["authors"] = authors
    if work.get("publication_year"):
        out["year"] = work["publication_year"]
    doi = work.get("doi") or ""
    if doi:
        out["doi"] = doi.replace("https://doi.org/", "")
    src = ((work.get("primary_location") or {}).get("source") or {})
    if src.get("display_name"):
        out["venue"] = src["display_name"]
    if work.get("biblio"):
        b = work["biblio"]
        if b.get("volume"):
            out["volume"] = str(b["volume"])
        if b.get("issue"):
            out["issue"] = str(b["issue"])
        if b.get("first_page") or b.get("last_page"):
            out["pages"] = "-".join(x for x in [b.get("first_page"), b.get("last_page")] if x)
    out["pub_type"] = "article"
    return out


def resolve_hint(hint: dict) -> tuple[dict | None, str]:
    if hint["kind"] == "ofc":
        doi = f"10.1364/OFC.2026.{hint['code']}"
        msg = crossref_doi(doi)
        if msg:
            return from_crossref(msg), f"https://doi.org/{doi}"
        # 备用：OpenAlex DOI 视图
        rec = _get(OPENALEX + "/doi:" + urllib.parse.quote(doi, safe=""))
        if rec:
            return from_openalex(rec), f"https://openalex.org/{rec.get('id','')}"
        return None, f"crossref/openalex miss: {doi}"
    if hint["kind"] == "openalex_title":
        rec = openalex_search(hint["query"])
        for w in (rec or {}).get("results", []):
            title = w.get("display_name") or ""
            src_name = (((w.get("primary_location") or {}).get("source") or {}).get("display_name") or "")
            core = hint["query"].split()[0]
            ok_title = _title_hit(" ".join(hint["query"].split()[:4]), title)
            ok_src = True
            if hint.get("require_source"):
                ok_src = hint["require_source"].lower() in src_name.lower()
            if ok_title and ok_src and core.lower() in _norm(title):
                return from_openalex(w), w.get("id") or "openalex"
        return None, f"openalex miss: {hint['query']}"
    return None, f"terminal:{hint.get('cls', 'unresolved')}"


def main() -> int:
    ap = argparse.ArgumentParser()
    op = ap.add_mutually_exclusive_group(required=True)
    op.add_argument("--dry-run", action="store_true")
    op.add_argument("--apply", action="store_true")
    _guard.add_allow_real(op)
    args = ap.parse_args()
    _guard.gate_write("fix_tier_e", write=args.apply, allow_real=args.allow_real)

    report = ["# Tier E 自动收尾报告", "", f"- 运行: {time.strftime('%Y-%m-%d %H:%M')}", ""]
    changed = terminal = 0
    for dom, pid, hint in TIER_E:
        pdir = common.paper_dir(dom, pid)
        mp = pdir / "meta.json"
        if not mp.exists():
            report.append(f"- ⚠️ {dom}/{pid}: meta.json 缺失")
            continue
        meta = common.load_json(mp)
        before = {k: meta.get(k) for k in WHITE_FIELDS}
        fields, evidence = resolve_hint(hint)
        if fields:
            # 零编造校验：标题强匹配（终端 internal/terminal 不进此分支）
            if hint["kind"] in ("openalex_title",) and not _title_hit(hint["query"], fields.get("title", "")):
                fields, evidence = None, f"rejected weak match: {evidence}"
            elif hint["kind"] == "ofc" and fields.get("doi") and hint["code"].lower() not in fields["doi"].lower():
                fields, evidence = None, f"rejected doi mismatch: {evidence}"
        if fields:
            meta.update({k: v for k, v in fields.items() if v not in (None, "", 0)})
            meta.setdefault("_sync", {})["fix_tier_e"] = {
                "status": "resolved", "at": time.strftime("%Y-%m-%d"),
                "evidence": evidence, "before": before,
                "after": {k: meta.get(k) for k in WHITE_FIELDS},
            }
            if args.apply:
                common.save_json(mp, meta)
                (pdir / "ref.bib").write_text(fetch_meta.to_bibtex(meta) + "\n", encoding="utf-8")
            report.append(f"- ✅ {dom}/{pid}: auto-resolved ← {evidence}")
            changed += 1
        else:
            meta.setdefault("_sync", {})["fix_tier_e"] = {
                "status": f"terminal-{hint.get('cls', 'unresolved')}",
                "at": time.strftime("%Y-%m-%d"), "evidence_checked": evidence,
                "note": "系统自动收尾：不臆造书目字段；保留现状，脱离'待人工核对'待办。",
            }
            if args.apply:
                common.save_json(mp, meta)
            report.append(f"- ⏹️ {dom}/{pid}: terminal（{hint.get('cls', 'unresolved')}）；证据：{evidence}")
            terminal += 1
    rpath = common.NOTES_DIR / "reports" / "tier_e_fix_2026-10-25.md"
    if args.apply:
        rpath.write_text("\n".join(report) + "\n", encoding="utf-8")
    print(f"resolved={changed} terminal={terminal} mode={'APPLY' if args.apply else 'DRY'}")
    print("\n".join(report[:12]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
