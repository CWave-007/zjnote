#!/usr/bin/env python3
"""fetch_meta.py —— DOI/arXiv/手工 → meta.json + BibTeX 条目。

数据源：Crossref（DOI）、arXiv API（arxiv id）、OpenAlex（可选兜底）。
生成物：papers/<domain>/<paper-id>/meta.json + 可打印/可追加的 BibTeX 条目。

用法：
  python3 fetch_meta.py --doi 10.1109/xyz --domain optical-interconnect
  python3 fetch_meta.py --arxiv 2401.00001 --domain dc-network
  python3 fetch_meta.py --title "..." --author "A" --year 2024 --venue OFC --doi 10.x --domain dc-network
  python3 fetch_meta.py --doi 10.1109/xyz --json      # 仅打印 meta.json，不落盘

规范真源：docs/2026-10-14-知识库架构规范.md §6（meta.json schema）。v1.0 冻结。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

import common

# Crossref 建议的礼貌池 + UA；太快会 429
UA = "LibraryKB/1.0 (mailto:local@example.invalid)"
RATE_SLEEP = 0.6  # 秒；连续请求间隔

# ---------------------------------------------------------------------------
# HTTP 基础
# ---------------------------------------------------------------------------

def _http_json(url: str, timeout: int = 30) -> dict | list:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))

# ---------------------------------------------------------------------------
# 字段清洗（Crossref 返回的 nested/随机值）
# ---------------------------------------------------------------------------

def _clean_authors(record: dict) -> list[str]:
    out = []
    for a in record.get("author", []) or []:
        fam = (a.get("family") or a.get("name") or "").strip()
        giv = (a.get("given") or "").strip()
        if not fam:
            continue
        out.append(f"{giv} {fam}".strip())
    return out or ([] if not record.get("author") else [])

def _pick_title(record: dict) -> str:
    t = record.get("title") or []
    if isinstance(t, list) and t:
        return str(t[0]).strip()
    return ""

def _pick_year(record: dict) -> int:
    for key in ("published-print", "published-online", "published", "created", "issued"):
        d = record.get(key)
        if isinstance(d, dict) and d.get("date-parts"):
            y = d["date-parts"][0][0]
            if y:
                try:
                    return int(y)
                except (TypeError, ValueError):
                    pass
    return 0

# ---------------------------------------------------------------------------
# Crossref（DOI）
# ---------------------------------------------------------------------------

def fetch_crossref(doi: str) -> dict | None:
    doi = doi.strip().lower().replace("https://doi.org/", "").replace("http://dx.doi.org/", "")
    url = "https://api.crossref.org/works/" + urllib.parse.quote(doi)
    try:
        msg = _http_json(url)
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"Crossref 请求失败（{e.code}）: {doi}") from e
    return msg.get("message")

def _crossref_to_fields(rec: dict) -> dict:
    if not rec:
        raise RuntimeError("Crossref 返回空记录")
    title = _pick_title(rec)
    if not title:
        raise RuntimeError("Crossref 记录缺少标题")
    authors = _clean_authors(rec)
    year = _pick_year(rec)
    venue = ""
    if isinstance(rec.get("container-title"), list) and rec["container-title"]:
        venue = rec["container-title"][0] or ""
    # arXiv 预印本的替代识别
    alt_arxiv = ""
    for alt in rec.get("alternative-id", []) or []:
        if "arxiv" in str(alt).lower():
            alt_arxiv = str(alt)
            break
    return {
        "title": title,
        "authors": authors,
        "year": year,
        "venue": venue,
        "doi": rec.get("DOI", ""),
        "url": rec.get("URL", ""),
        "arxiv": alt_arxiv,
        "type": rec.get("type", ""),
    }

# ---------------------------------------------------------------------------
# arXiv API（ID 或全文 id，如 2401.00001 或 cond-mat/9609212）
# ---------------------------------------------------------------------------

ARXIV_ID_RE = re.compile(r"^(?:\d{4}\.\d{4,5}(?:v\d+)?|[a-z\-]+\.[A-Z]{2}/\d{7}(?:v\d+)?)$")

def _arxiv_api_url(arxiv_id: str) -> str:
    q = arxiv_id.strip()
    # 去掉版本号对 API 无影响，但先保留
    return "http://export.arxiv.org/api/query?id_list=" + urllib.parse.quote(q)

class ArxivRateLimited(RuntimeError):
    """HTTP 429（Too Many Requests）——调用方应冷却降速（区别于 404/网络抖动，不可一概重试）。"""


def fetch_arxiv(arxiv_id: str) -> dict | None:
    ar = arxiv_id.strip().lower().replace("arxiv:", "")
    if not ARXIV_ID_RE.match(ar):
        raise RuntimeError(f"无效 arxiv id: {arxiv_id}")
    try:
        raw = _http_xml(_arxiv_api_url(ar))
    except urllib.error.HTTPError as e:
        if e.code == 429:
            raise ArxivRateLimited(f"arXiv 429 Too Many Requests: {arxiv_id}") from e
        if e.code == 404:
            raise RuntimeError(f"arXiv 未找到该 id: {arxiv_id}") from e
        raise RuntimeError(f"arXiv 请求失败: {arxiv_id}") from e
    except Exception as e:
        raise RuntimeError(f"arXiv 请求失败: {arxiv_id}") from e
    # 极简 Atom 解析（避免引入 feedparser 依赖）
    entry = _xml_inner(raw, "entry") or raw
    title = _xml_tag(entry, "title")
    if title in ("Error", ""):
        raise RuntimeError(f"arXiv 未找到该 id: {arxiv_id}")
    authors = [re.sub(r"<[^>]+>", "", n).strip() for n in _xml_all(entry, "name")]
    published = _xml_tag(entry, "published")
    year = 0
    if published:
        try:
            year = int(published[:4])
        except ValueError:
            year = 0
    link = _xml_tag(entry, "id") or ("https://arxiv.org/abs/" + ar)
    summary = _xml_tag(entry, "summary")
    # 摘要里可能带 arxiv 惯用首句 "Abstract:"
    if summary:
        summary = re.sub(r"^\s*Abstract\s*:\s*", "", summary, flags=re.I)
    # 主分类（arXiv primary_category term，如 cs.LG / physics.optics），供分域兜底
    primary_cat = ""
    m_cat = re.search(r"<(?:arxiv:)?primary_category[^>]*term=\"([^\"]+)\"", raw, re.S) or \
        re.search(r"<(?:arxiv:)?primary_category[^>]*term='([^']+)'", raw, re.S)
    if m_cat:
        primary_cat = m_cat.group(1)
    return {
        "title": re.sub(r"\s+", " ", title).strip(),
        "authors": authors,
        "year": year,
        "venue": "arXiv",
        "doi": "",
        "url": link,
        "arxiv": ar,
        "abstract": summary,
        "primary_category": primary_cat,
        "type": "preprint",
    }

def _http_xml(url: str, timeout: int = 30) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8")

def _xml_tag(xml: str, tag: str) -> str:
    m = re.search(rf"<{tag}[^>]*>(.*?)</{tag}>", xml, re.S)
    if not m:
        return ""
    return re.sub(r"<[^>]+>", "", m.group(1)).strip()

def _xml_all(xml: str, tag: str) -> list[str]:
    return re.findall(rf"<{tag}[^>]*>(.*?)</{tag}>", xml, re.S)

def _xml_inner(xml: str, tag: str) -> str:
    m = re.search(rf"<{tag}[^>]*>(.*?)</{tag}>", xml, re.S)
    return m.group(1) if m else ""

# ---------------------------------------------------------------------------
# OpenAlex 兜底（无 Crossref 时按 DOI）
# ---------------------------------------------------------------------------

def fetch_openalex_doi(doi: str) -> dict | None:
    doi = doi.strip().lower().replace("https://doi.org/", "").replace("http://dx.doi.org/", "")
    url = "https://api.openalex.org/works/https://doi.org/" + urllib.parse.quote(doi)
    try:
        rec = _http_json(url)
    except Exception as e:
        raise RuntimeError(f"OpenAlex 请求失败: {doi}") from e
    return {
        "title": rec.get("title", ""),
        "authors": [a.get("author", {}).get("display_name", "") for a in rec.get("authorships", [])],
        "year": (rec.get("publication_year") or 0),
        "venue": ((rec.get("primary_location") or {}).get("source") or {}).get("display_name", "") if rec.get("primary_location") else "",
        "doi": rec.get("doi", "").replace("https://doi.org/", ""),
        "url": rec.get("doi", ""),
        "arxiv": "",
        "type": rec.get("type", ""),
    }

# ---------------------------------------------------------------------------
# bibkey 生成（无 Zotero 时由本脚本充当书目字段属主）
# ---------------------------------------------------------------------------

def _author_family(authors: list[str]) -> str:
    """取首作者的姓（ASCII 小写片段）；中文名则整段保留并剔除空白。

    清洗后为空（纯中文/符号名）时回退到原文首个非空 token，保证不丢信息。
    """
    raw = (authors[0].strip() if authors and authors[0] else "") if authors else ""
    if not raw:
        return "unknown"
    # 姓取最后一个 token（处理“名 姓”）
    fam_raw = raw.split()[-1] if raw.split() else raw
    fam = re.sub(r"[^a-zA-Z0-9]", "", fam_raw).lower()
    if fam:
        return fam
    # 回退：保留 Unicode（中文等）并去空白
    fam_uni = re.sub(r"\s+", "", raw).lower()
    return fam_uni or "unknown"


def make_bibkey(authors: list[str], year: int, title: str) -> str:
    family = _author_family(authors)
    word = re.sub(r"[^a-zA-Z0-9\u4e00-\u9fff]+", " ", title or "").strip().split()
    first = word[0].lower() if word else "paper"
    # bibkey 最后仍做 ASCII 化（取标题首个可用词），避免纯中文 key 不便使用
    first_ascii = re.sub(r"[^a-zA-Z0-9]", "", first).lower() or "paper"
    return f"{family}{year}{first_ascii}"

def make_paper_id(authors: list[str], year: int, title: str) -> str:
    family = _author_family(authors)
    STOP = {"the", "a", "an", "of", "for", "and", "on"}
    raw_words = re.sub(r"[^a-zA-Z0-9\u4e00-\u9fff]+", " ", title or "").lower().split()
    words = [w for w in raw_words if w not in STOP]
    # paper-id 允许中文保留（目录可含中文），但统一小写
    clean = [re.sub(r"[^a-zA-Z0-9\u4e00-\u9fff]", "", w) for w in words[:3]]
    clean = [w for w in clean if w]
    return f"{year}-{family}-" + ("-".join(clean) if clean else "paper")

# ---------------------------------------------------------------------------
# 组装 meta.json（§6 schema）
# ---------------------------------------------------------------------------

def build_meta(fields: dict, domain: str) -> dict:
    authors = fields.get("authors", [])
    title = fields.get("title", "")
    year = fields.get("year", 0)
    pid = make_paper_id(authors, year, title)
    return {
        "id": pid,
        "type": "paper",
        "title": title,
        "authors": [a for a in authors if a],
        "year": year,
        "venue": fields.get("venue", ""),
        "doi": fields.get("doi", ""),
        "arxiv": fields.get("arxiv", ""),
        "url": fields.get("url", ""),
        "pdf": "paper.pdf",
        "bibkey": make_bibkey(authors, year, title),
        "domain": domain,
        "tags": [],
        "status": "unread",
        "rating": 0,
        "code_url": None,
        "related": [],
        "added": time.strftime("%Y-%m-%d"),
        "source": fields.get("source", "crossref"),
        "citations": {"cites": [], "cited_by": [], "src": "", "fetched": ""},
        "_sync": {"bib_updated": time.strftime("%Y-%m-%d"), "zotero_key": ""},
    }

# ---------------------------------------------------------------------------
# BibTeX 条目
# ---------------------------------------------------------------------------

_ARXIV_DOI_RE = re.compile(r"^10\.48550/arXiv\.(\d{4}\.\d{4,5})(v\d+)?$", re.I)

def arxiv_bare_id(meta: dict) -> str:
    """从 meta 提取裸 arXiv id（无版本号）：优先 meta.arxiv（可能是
    "10.48550/arXiv.2505.09764" DataCite DOI 形态），再退回 arXiv 形态 id。"""
    ax = (meta.get("arxiv") or "").strip()
    m = _ARXIV_DOI_RE.match(ax)
    if m:
        return m.group(1)
    m = re.search(r"(?:arxiv:)?(\d{4}\.\d{4,5})(v\d+)?$", ax, re.I)
    if m:
        return m.group(1)
    pid = str(meta.get("id") or "")
    if re.fullmatch(r"\d{4}\.\d{4,5}", pid):
        return pid
    return ""

def pub_type_of(meta: dict) -> str:
    """meta.pub_type 缺失时的兼容推断：有非 arXiv venue → article，否则 preprint。"""
    pt = str(meta.get("pub_type") or "").lower()
    if pt in ("article", "inproceedings", "preprint"):
        return pt
    venue = str(meta.get("venue") or "").strip()
    if venue and not venue.lower().startswith("arxiv"):
        return "article"
    return "preprint"

def to_bibtex(meta: dict) -> str:
    """渲染 BibTeX。分型由 pub_type 决定：
    - article        → @article（journal/volume/number/pages/publisher 齐全）
    - inproceedings  → @inproceedings（booktitle/pages/publisher）
    - preprint/其他  → @misc + eprint/archiveprefix（arXiv 预印本诚实标注）
    """
    pt = pub_type_of(meta)
    etype = {"article": "article", "inproceedings": "inproceedings"}.get(pt, "misc")
    key = meta.get("bibkey") or make_bibkey(meta.get("authors", []), meta.get("year", 0), meta.get("title", ""))
    lines = [f"@{etype}{{{key},"]
    if meta.get("title"):
        lines.append(f"  title = {{{meta['title']}}},")
    authors = meta.get("authors", [])
    if authors:
        lines.append("  author = {" + " and ".join(str(a) for a in authors if str(a).strip()) + "},")
    if meta.get("year"):
        lines.append(f"  year = {{{meta['year']}}},")
    aid = arxiv_bare_id(meta)
    if etype == "misc" and aid:
        lines.append(f"  eprint = {{{aid}}},")
        lines.append("  archiveprefix = {arXiv},")
        # meta.arxiv 为 DataCite DOI 形态时如实落 doi 字段（可溯源，非编造）
        if _ARXIV_DOI_RE.match((meta.get("arxiv") or "").strip()):
            lines.append(f"  doi = {{{meta['arxiv'].strip()}}},")
        lines.append(f"  note = {{{meta.get('venue') or 'arXiv preprint'}}},")
    else:
        if etype == "article" and meta.get("venue"):
            lines.append(f"  journal = {{{meta['venue']}}},")
        if etype == "inproceedings" and meta.get("venue"):
            lines.append(f"  booktitle = {{{meta['venue']}}},")
        if meta.get("volume"):
            lines.append(f"  volume = {{{meta['volume']}}},")
        if meta.get("issue"):
            lines.append(f"  number = {{{meta['issue']}}},")
        if meta.get("pages"):
            lines.append(f"  pages = {{{meta['pages']}}},")
        if meta.get("publisher"):
            lines.append(f"  publisher = {{{meta['publisher']}}},")
        if meta.get("doi"):
            lines.append(f"  doi = {{{meta['doi']}}},")
    if meta.get("url"):
        lines.append(f"  url = {{{meta['url']}}},")
    lines[-1] = lines[-1].rstrip(",")
    lines.append("}")
    return "\n".join(lines)

# ---------------------------------------------------------------------------
# 写入落盘
# ---------------------------------------------------------------------------

def save_meta(meta: dict, domain: str):
    paper_dir = common.paper_dir(domain, meta["id"])
    paper_dir.mkdir(parents=True, exist_ok=True)
    common.save_json(paper_dir / "meta.json", meta)
    bib_path = paper_dir / "ref.bib"
    bib_path.write_text(to_bibtex(meta) + "\n", encoding="utf-8")
    return paper_dir

# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------

def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="DOI/arXiv/手工 → meta.json + BibTeX")
    p.add_argument("--doi", help="DOI（也可含 https://doi.org 前缀）")
    p.add_argument("--arxiv", help="arXiv id（如 2401.00001）")
    p.add_argument("--title", help="手工模式：标题")
    p.add_argument("--author", action="append", help="手工模式：作者（可多次）")
    p.add_argument("--year", type=int, help="手工模式：年份")
    p.add_argument("--venue", default="", help="手工模式：venue")
    p.add_argument("--domain", default="optical-interconnect", help="领域 slug（默认 optical-interconnect）")
    p.add_argument("--use-openalex", action="store_true", help="DOI 时优先 OpenAlex 兜底")
    p.add_argument("--json", action="store_true", help="仅打印 meta.json 到 stdout，不落盘")
    args = p.parse_args(argv)

    fields = {}
    src = "manual"
    try:
        if args.doi and not args.use_openalex:
            fields = _crossref_to_fields(fetch_crossref(args.doi))
            src = "crossref"
        elif args.doi and args.use_openalex:
            fields = fetch_openalex_doi(args.doi)
            src = "openalex"
        elif args.arxiv:
            fields = fetch_arxiv(args.arxiv)
            src = "arxiv"
        elif args.title:
            fields = {
                "title": args.title,
                "authors": args.author or [],
                "year": args.year or 0,
                "venue": args.venue,
                "doi": args.doi or "",
                "arxiv": "",
                "url": "",
                "type": "manual",
            }
        else:
            p.print_help(sys.stderr)
            return 2
    except RuntimeError as e:
        print(f"错误: {e}", file=sys.stderr)
        return 1

    fields["source"] = src
    meta = build_meta(fields, args.domain)

    if args.json:
        print(json.dumps(meta, ensure_ascii=False, indent=2))
        return 0

    paper_dir = save_meta(meta, args.domain)
    print(f"已写入: {paper_dir / 'meta.json'}")
    print(f"  BibTeX: {paper_dir / 'ref.bib'}")
    print(f"  paper_id/bibkey: {meta['id']} / {meta['bibkey']}")
    return 0

if __name__ == "__main__":
    sys.exit(main())