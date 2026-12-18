#!/usr/bin/env python3
"""fix_meta.py —— 缺陷 meta 修复（A 流）+ 发表版升级（B 流）。

【A 流 · --dirty】针对 2026-10-23 盘点的 56 篇缺陷论文（40 含「待人工核对」
+ 25 非法年份〔arXiv id 串入〕+ 11 title==id），五档分级处置：
  Tier A   id 为 arXiv 形态（2401.02669 等）→ arXiv Atom API 批量补齐
  Tier A'  id/题名内嵌 arXiv id（arxiv-2211-15841v1-... / "arXiv:2211.15841v1 ..."）
           → 抽取后走 Atom API
  Tier C   id 为 Nature DOI slug（s41586-*）→ 拼 10.1038/<slug> 走 Crossref
  Tier D   可检索题名（daydream 等）→ Crossref query.title，
           Jaccard≥0.85 才采纳；存在多个不同年份强匹配时按 meta 年份 ±1 消歧
  Tier E   机器修不了（OFC 程序码/占位下载页/中文内部文档）→ 如实报告，不改

【B 流 · --upgrade-pub】全库 arXiv 形态论文批扫 Atom API，凡已无 journal_ref/DOI
者保持 "arXiv preprint"（零编造）；凡有者经 Crossref 取最终发表版
（venue/year/volume/issue/pages/publisher/pub_type/doi）写回。

【保守写回纪律】只动白名单字段：title/authors/year/venue/doi/pub_type/
volume/issue/pages/publisher/bibkey；status/rating/tags/added 等用户字段永不触碰；
改动前后快照记入 meta._sync.meta_fix / upgrade_pub。

【两步工作流】--dry-run 生成 plan JSON 供人工核对；--apply 复用同一 plan 落盘
（同映射不二次抓取，除非 --refresh）。落盘动作 = meta.json 写回 +
note.md frontmatter 原地同步（title/bibkey/updated）+ ref.bib 按 pub_type 重渲。

用法：
  python3 fix_meta.py --dirty --dry-run
  python3 fix_meta.py --dirty --apply
  python3 fix_meta.py --upgrade-pub --dry-run
  python3 fix_meta.py --upgrade-pub --apply
  python3 fix_meta.py --report [--out notes/reports/meta_fix_2026-10-23.md]
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

import common
import fetch_meta
# P1-9b：脚本隔离守卫（读真实库允许；写真实库需 --allow-real，见 scripts/_guard.py）
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: E402

UA = "LibraryKB/1.0 (mailto:local@example.invalid)"
ARXIV_RE = re.compile(r"^\d{4}\.\d{4,5}(v\d+)?$")
REPORT_DEFAULT = common.ROOT / "notes" / "reports" / "meta_fix_2026-10-23.md"
PLAN_DIR = common.ROOT / "notes" / "reports"
FIX_PLAN = PLAN_DIR / ".fix_plan.json"
UPGRADE_PLAN = PLAN_DIR / ".upgrade_plan.json"

# 白名单：允许写回的 meta 字段
WRITABLE_FIELDS = ("title", "authors", "year", "venue", "doi", "pub_type",
                   "volume", "issue", "pages", "publisher", "bibkey")

# 修复成功后即失效的入库期诊断语（只从 meta.note 剥离这些片段；
# 人工批注如“修正: 从dc-network移入…”一律保留）
STALE_NOTE_PATTERNS = (
    "作者未能自动解析，需人工核对",
    "作者未能自动解析",
    "[标题待人工核对，以文件名为准]",
)

def clean_note_field(note: str) -> str | None:
    """剥离失效诊断语；返回剩余批注（空则返回 None 表示删键）。"""
    if not isinstance(note, str) or not note:
        return note or None
    parts = re.split(r"[;；]", note)
    kept = [p.strip() for p in parts
            if p.strip() and not any(sp in p for sp in STALE_NOTE_PATTERNS)]
    return "；".join(kept) if kept else None

# 计划确认的机器修不了（Tier E 直通）：OFC 程序码、占位下载页等
TERMINAL_IDS = {
    "genos-gigascience-2025": "占位 note（E9 遗留），题名即文件名，无可检索线索",
    "enable-javascript-and-cookies-to-continue": "下载拦截页当题名（Cloudflare），无论文实体",
    "habitat": "占位 note，题名即文件名，无可检索线索",
    "icc2027-cfp": "会议征稿通知占位，非论文实体",
    "m2f.4": "OFC 2026 程序码，题名 E9 乱码无法自动定位",
    "m3f.6": "OFC 2026 程序码，题名 E9 乱码无法自动定位",
    "tu2d.2": "OFC 2026 程序码，题名 E9 乱码无法自动定位",
}

# 题名水印/拦截页脏值（Tier D 预筛：这些题名不可用于 Crossref 检索）
BAD_TITLES = {
    "enable javascript and cookies to continue",
    "access denied",
}

# ---------------------------------------------------------------------------
# HTTP 基础（礼貌限速 + 重试）
# ---------------------------------------------------------------------------

def _http(url: str, timeout: int = 60, tries: int = 3, base_sleep: float = 1.5) -> bytes:
    last = None
    for t in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            last = e
            if e.code in (429, 500, 502, 503):
                time.sleep(base_sleep * (t + 1) * 2)
                continue
            raise
        except Exception as e:  # 网络抖动
            last = e
            time.sleep(base_sleep * (t + 1))
    raise RuntimeError(f"HTTP 多次失败: {url[:90]} ({last})")


def arxiv_batch(ids: list[str], chunk_retries: int = 3) -> dict[str, dict]:
    """arXiv Atom 批量查询：id_list ≤50/次、批间 ≥3.2s；429 窗口严重时段按批冷却重试。
    返回 {裸id: {title,...,abstract,primary_category,venue,url}}；查无记录的 id 缺席。
    """
    out: dict[str, dict] = {}
    ids = [i.strip() for i in ids if i.strip()]
    for bi in range(0, len(ids), 30):
        chunk = ids[bi:bi + 30]
        if bi:
            time.sleep(3.2)
        # arXiv 默认 max_results=10 会静默截断，显式放大
        url = ("http://export.arxiv.org/api/query?id_list=" + ",".join(chunk)
               + "&max_results=50")
        raw = None
        for attempt in range(chunk_retries):
            try:
                raw = _http(url).decode("utf-8", errors="replace")
                break
            except Exception as e:
                wait = 45.0 * (attempt + 1)
                print(f"[arxiv_batch] 批 {bi}-{bi+len(chunk)} 第{attempt+1}次失败，冷却 {wait:.0f}s: {str(e)[:50]}",
                      file=sys.stderr, flush=True)
                time.sleep(wait)
        if raw is None:
            continue  # 批彻底失败：缺席，交给调用方单篇兜底
        for e in re.findall(r"<entry>([\s\S]*?)</entry>", raw):
            mid = re.search(r"<id>http://arxiv\.org/abs/([^<]+)</id>", e)
            if not mid:
                continue
            bare = re.sub(r"v\d+$", "", mid.group(1).strip())
            tt = re.search(r"<title>([\s\S]*?)</title>", e)
            pub = re.search(r"<published>([^<]+)</published>", e)
            jr = re.search(r"<arxiv:journal_ref[^>]*>([\s\S]*?)</arxiv:journal_ref>", e)
            doi = re.search(r"<arxiv:doi[^>]*>([^<]+)</arxiv:doi>", e)
            auth = re.findall(r"<name>([^<]+)</name>", e)
            sm = re.search(r"<summary>([\s\S]*?)</summary>", e)
            abstract = re.sub(r"\s+", " ", sm.group(1)).strip() if sm else ""
            abstract = re.sub(r"^\s*Abstract\s*:\s*", "", abstract)
            pcat = re.search(r"<arxiv:primary_category[^>]*term=\"([^\"]+)\"", e) or \
                re.search(r"<arxiv:primary_category[^>]*term='([^']+)'", e)
            jref = jr.group(1).strip() if jr else ""
            out[bare] = {
                "title": re.sub(r"\s+", " ", tt.group(1)).strip() if tt else "",
                "authors": [a.strip() for a in auth if a.strip()],
                "year": int(pub.group(1)[:4]) if pub else 0,
                "published": pub.group(1)[:10] if pub else "",
                "journal_ref": jref,
                "venue": jref,                      # build_meta 兼容键
                "doi": doi.group(1).strip() if doi else "",
                "arxiv": bare,
                "url": "http://arxiv.org/abs/" + mid.group(1).strip(),
                "abstract": abstract,               # classify_domain 需要
                "primary_category": pcat.group(1) if pcat else "",
            }
    return out


def crossref_work(doi: str) -> dict | None:
    doi = doi.strip().lower()
    doi = re.sub(r"^https?://(dx\.)?doi\.org/", "", doi)
    url = "https://api.crossref.org/works/" + urllib.parse.quote(doi)
    time.sleep(0.15)  # 礼貌池限速
    try:
        d = json.loads(_http(url).decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise
    return d.get("message")


def crossref_query_title(title: str, rows: int = 3) -> list[dict]:
    q = urllib.parse.urlencode({"query.title": title, "rows": str(rows)})
    url = "https://api.crossref.org/works?" + q
    time.sleep(0.15)
    d = json.loads(_http(url).decode("utf-8", errors="replace"))
    return (d.get("message") or {}).get("items") or []


def crossref_query_bibliographic(query: str, rows: int = 3) -> list[dict]:
    q = urllib.parse.urlencode({"query.bibliographic": query, "rows": str(rows)})
    url = "https://api.crossref.org/works?" + q
    time.sleep(0.15)
    d = json.loads(_http(url).decode("utf-8", errors="replace"))
    return (d.get("message") or {}).get("items") or []


# ---------------------------------------------------------------------------
# 题名归一化与 Jaccard（Tier D 验收）
# ---------------------------------------------------------------------------

_LIG = {"\ufb00": "ff", "\ufb01": "fi", "\ufb02": "fl", "\ufb03": "ffi", "\ufb04": "ffl"}

def norm_title(t: str) -> str:
    t = (t or "").lower()
    for k, v in _LIG.items():
        t = t.replace(k, v)
    t = unicodedata.normalize("NFKD", t)
    t = re.sub(r"[{}\[\]()*_:;,.!?/\\&'\"~\u2019-]", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def jaccard(a: str, b: str) -> float:
    sa, sb = set(norm_title(a).split()), set(norm_title(b).split())
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / len(sa | sb)


_ALNUM = re.compile(r"[^a-z0-9]+")

def char_sim(a: str, b: str) -> float:
    """字符级相似度：norm 后剔除一切非 [a-z0-9]，difflib 比率。
    专治 E8/E9 抽取把题名单词粘连（computationcommunication…）导致 token Jaccard 失效。"""
    import difflib
    sa, sb = _ALNUM.sub("", norm_title(a)), _ALNUM.sub("", norm_title(b))
    if not sa or not sb:
        return 0.0
    return difflib.SequenceMatcher(None, sa, sb).ratio()


def match_score(query: str, cand_title: str) -> float:
    """题名录入验收分：Jaccard≥0.85 为主门，字符级 ≥0.92 为粘连题名的逃生门。"""
    j = jaccard(query, cand_title)
    c = char_sim(query, cand_title)
    return max(j, c if c >= 0.92 else 0.0)


# ---------------------------------------------------------------------------
# Crossref 记录 → 本库字段
# ---------------------------------------------------------------------------

_CR_TYPE = {
    "journal-article": "article",
    "proceedings-article": "inproceedings",
    "posted-content": "preprint",
}

def _unesc(s: str) -> str:
    """Crossref 偶发 HTML 实体（&amp; 等），写回前反义化。"""
    import html as _html
    return _html.unescape(s) if isinstance(s, str) else s


def crossref_fields(rec: dict) -> dict:
    title = _unesc(fetch_meta._pick_title(rec))
    authors = [_unesc(a) for a in fetch_meta._clean_authors(rec)]
    year = fetch_meta._pick_year(rec)
    venue = ""
    if isinstance(rec.get("container-title"), list) and rec["container-title"]:
        venue = _unesc(rec["container-title"][0] or "")
    pt = _CR_TYPE.get(rec.get("type", ""), "")
    if not pt:
        pt = "article" if venue else "preprint"
    return {
        "title": title,
        "authors": authors,
        "year": year,
        "venue": venue,
        "doi": (rec.get("DOI") or "").lower(),
        "pub_type": pt,
        "volume": str(rec.get("volume") or ""),
        "issue": str(rec.get("issue") or ""),
        "pages": str(rec.get("page") or ""),
        "publisher": str(rec.get("publisher") or ""),
    }


def arxiv_fields(rec: dict) -> dict:
    return {
        "title": rec["title"],
        "authors": rec["authors"],
        "year": rec["year"],
        "venue": "arXiv preprint",
        "doi": "",
        "pub_type": "preprint",
        "volume": "",
        "issue": "",
        "pages": "",
        "publisher": "",
    }


# ---------------------------------------------------------------------------
# 缺陷识别与分级
# ---------------------------------------------------------------------------

def is_dirty(meta: dict) -> list[str]:
    """缺陷三准则（与 2026-10-23 基线盘点逐字一致）。"""
    s = json.dumps(meta, ensure_ascii=False)
    reasons = []
    if "待人工核对" in s:
        reasons.append("pending")
    y = str(meta.get("year"))
    if y != "0" and not re.match(r"^(19|20)\d\d$", y):
        reasons.append(f"badyear({y})")
    if str(meta.get("title", "")) == str(meta.get("id", "")):
        reasons.append("title==id")
    return reasons


def extract_arxiv_id(*texts: str) -> str:
    """从 id/题名/source_pdf 抽取内嵌 arXiv id（裸号，无版本）。
    兼容 "arxiv-2211-15841v1-..." 连字符形态与 "arXiv:2211.15841v1" 冒号形态。"""
    for t in texts:
        t = t or ""
        m = re.search(r"arxiv[:\-/ ](\d{4})[.\-](\d{4,5})(v\d+)?", t, re.I)
        if m:
            return f"{m.group(1)}.{m.group(2)}"
    return ""


def classify(meta: dict) -> tuple[str, str]:
    """分级（不触网）：返回 (tier, hint)。hint 供抓取层用。"""
    pid = str(meta.get("id") or "")
    if pid in TERMINAL_IDS:
        return "E", TERMINAL_IDS[pid]
    if ARXIV_RE.match(pid):
        return "A", pid
    emb = extract_arxiv_id(pid, str(meta.get("title") or ""), str(meta.get("source_pdf") or ""))
    if emb:
        return "A'", emb
    if pid.startswith("s41586-"):
        return "C", f"10.1038/{pid}"
    title = str(meta.get("title") or "").strip()
    if not title or title == pid or norm_title(title) in BAD_TITLES \
            or "待人工核对" in title:
        return "E", "题名为占位/拦截页/乱码，无可检索线索"
    return "D", title


# ---------------------------------------------------------------------------
# plan 构建（触网；dry-run 与 apply 共用同一产物）
# ---------------------------------------------------------------------------

def _current_fields(meta: dict) -> dict:
    return {k: meta.get(k) for k in WRITABLE_FIELDS if k in meta}


def build_fix_plan() -> list[dict]:
    dirty = []
    for dom, pdir, meta in common.iter_papers():
        reasons = is_dirty(meta)
        if reasons:
            dirty.append((dom, pdir, meta, reasons))
    print(f"[fix] dirty 并集 {len(dirty)} 篇")
    records = []
    for dom, pdir, meta, reasons in dirty:
        tier, hint = classify(meta)
        records.append({
            "dom": dom, "pid": str(meta.get("id") or pdir.name),
            "tier": tier, "hint": hint,
            "source_pdf_hint": str(meta.get("source_pdf") or ""),
            "dirty_reasons": reasons,
            "status": "terminal" if tier == "E" else "pending",
            "source": "",
            "reason": hint if tier == "E" else "",
            "current": _current_fields(meta), "proposed": None,
        })

    # ---- Tier A / A'：arXiv 批量 ----
    tierA = [r for r in records if r["tier"] in ("A", "A'")]
    if tierA:
        want = sorted({r["hint"] for r in tierA})
        print(f"[fix] arXiv 批量抓取 {len(want)} 个 id …")
        got = arxiv_batch(want)
        for r in tierA:
            rec = got.get(r["hint"])
            if rec:
                r["proposed"] = arxiv_fields(rec)
                r["source"] = f"arxiv:{r['hint']}"
                r["status"] = "ok"
            else:
                r["status"], r["tier"] = "terminal", "E"
                r["reason"] = f"arXiv 无记录（id={r['hint']}，可能未公开/号段无效）"

    # ---- Tier C：Nature DOI slug ----
    for r in [r for r in records if r["tier"] == "C"]:
        doi = r["hint"]
        print(f"[fix] Crossref DOI 解析 {r['pid']} → {doi}")
        rec = crossref_work(doi)
        if rec:
            f = crossref_fields(rec)
            if f["title"]:
                r["proposed"], r["source"], r["status"] = f, f"crossref:{doi}", "ok"
                continue
        r["status"], r["tier"] = "terminal", "E"
        r["reason"] = f"Crossref 查无 DOI {doi}"

    # ---- Tier D：query.title → query.bibliographic 兜底；Jaccard≥0.85/字符≥0.92 验收 ----
    for r in [r for r in records if r["tier"] == "D"]:
        # 查询变体：meta 题名；source_pdf 文件名常保留完整分词（E8 抽取题名粘连时的替补证据）
        q_variants = [r["hint"]]
        sp = str(r.get("source_pdf_hint") or "")
        if sp:
            base = re.sub(r"\.pdf$", "", sp.rsplit("/", 1)[-1], flags=re.I)
            base = re.sub(r"[_\-]+", " ", base).strip()
            if base and norm_title(base) != norm_title(q_variants[0]):
                q_variants.append(base)
        print(f"[fix] Crossref 按题名检索 {r['pid']}: {q_variants[0][:60]}…")
        cands = []
        fetch_err = None
        for q in q_variants:
            for qkind, qfn in (("title", lambda: crossref_query_title(q, rows=5)),
                               ("biblio", lambda: crossref_query_bibliographic(q, rows=3))):
                try:
                    items = qfn()
                except Exception as e:
                    fetch_err = e
                    continue
                for it in items:
                    f = crossref_fields(it)
                    if not f["title"]:
                        continue
                    # 检索变体只用于召回候选；验收一律对齐 meta 主题名，
                    # 防止 source_pdf 短词变体（如 "daydream"）误配无关记录
                    sc = match_score(r["hint"], f["title"])
                    if sc >= 0.85:
                        cands.append((sc, f, qkind))
            if cands:
                break  # 已找到强匹配，不再尝试后续查询变体
        if fetch_err and not cands:
            r["status"], r["tier"] = "terminal", "E"
            r["reason"] = f"Crossref 查询失败: {fetch_err}"
            continue
        if not cands:
            r["status"], r["tier"] = "terminal", "E"
            r["reason"] = "Crossref query.title/query.bibliographic 均无 ≥验收阈值候选"
            continue
        # 多候选不同年份 → 用 meta 年份 ±1 消歧；单候选直接采纳（meta 年份本就在修复之列）
        years = {c[1]["year"] for c in cands if c[1]["year"]}
        pick = max(cands, key=lambda x: x[0])
        if len(years) > 1:
            my = r["current"].get("year")
            try:
                my = int(my)
            except (TypeError, ValueError):
                my = 0
            near = [c for c in cands if c[1]["year"] and abs(c[1]["year"] - my) <= 1]
            if near:
                pick = max(near, key=lambda x: x[0])
            else:
                r["status"], r["tier"] = "terminal", "E"
                r["reason"] = (f"多候选年份冲突（{sorted(years)}），无 meta 年份±1 内者")
                continue
        r["proposed"] = pick[1]
        r["source"] = f"crossref-{pick[2]}(score={pick[0]:.3f},doi={pick[1]['doi']})"
        r["status"] = "ok"

    ok = sum(1 for r in records if r["status"] == "ok")
    print(f"[fix] 映射完成：ok={ok} terminal={len(records) - ok}")
    return records


# ---------------------------------------------------------------------------
# bibkey 全库去重（-a/-b/-c）
# ---------------------------------------------------------------------------

def assign_bibkeys(target_keys: list[tuple[str, str, dict]]) -> dict[tuple[str, str], str]:
    """targets=[(dom, pid, proposed_fields)] → {(dom,pid): 新 bibkey}。
    先收集非目标论文全部 bibkey 为保留集，再按 (dom,pid) 字典序确定性分配。"""
    reserved: set[str] = set()
    tset = {(d, p) for d, p, _ in target_keys}
    for dom, pdir, meta in common.iter_papers():
        pid = str(meta.get("id") or pdir.name)
        if (dom, pid) in tset:
            continue
        bk = (meta.get("bibkey") or "").strip()
        if bk:
            reserved.add(bk)
    out: dict[tuple[str, str], str] = {}
    taken = set(reserved)
    for dom, pid, f in sorted(target_keys):
        base = fetch_meta.make_bibkey(f.get("authors") or [], f.get("year") or 0,
                                      f.get("title") or "")
        cand, i = base, 0
        while cand in taken:
            i += 1
            cand = f"{base}-{chr(96 + i)}"  # -a, -b, -c …
        taken.add(cand)
        out[(dom, pid)] = cand
    return out


# ---------------------------------------------------------------------------
# note.md frontmatter 原地同步（不重跑 LLM）
# ---------------------------------------------------------------------------

def sync_note_frontmatter(pdir: Path, *, title: str | None = None,
                          bibkey: str | None = None, today: str) -> bool:
    nf = pdir / "note.md"
    if not nf.exists():
        return False
    text = nf.read_text(encoding="utf-8", errors="replace")
    m = re.match(r"^(---\s*\n)([\s\S]*?)(\n---)", text)
    if not m:
        return False
    head, body, tail = m.group(1), m.group(2), m.group(3)
    lines = body.splitlines()
    seen = {"title": False, "bibkey": False, "updated": False}
    for i, ln in enumerate(lines):
        if title is not None and re.match(r"^title\s*:", ln):
            lines[i] = f"title: {title}"; seen["title"] = True
        elif bibkey is not None and re.match(r"^bibkey\s*:", ln):
            lines[i] = f"bibkey: {bibkey}"; seen["bibkey"] = True
        elif re.match(r"^updated\s*:", ln):
            lines[i] = f"updated: {today}"; seen["updated"] = True
    # 缺字段则补齐（updated 必补，作为本次同步痕迹）
    if title is not None and not seen["title"]:
        lines.append(f"title: {title}")
    if bibkey is not None and not seen["bibkey"]:
        lines.append(f"bibkey: {bibkey}")
    if not seen["updated"]:
        lines.append(f"updated: {today}")
    nf.write_text(head + "\n".join(lines) + tail + text[m.end():], encoding="utf-8")
    return True


# ---------------------------------------------------------------------------
# 落盘（apply 共用）
# ---------------------------------------------------------------------------

def apply_records(records: list[dict], sync_marker: str, today: str) -> dict:
    """按 plan 落盘。sync_marker ∈ {meta_fix, upgrade_pub}（记入 _sync 的键名）。"""
    # 兼容重跑：status 为 ok/applied 且带 proposed 的记录都进入幂等写入检查
    ok_records = [r for r in records if r["status"] in ("ok", "applied") and r["proposed"]]
    # 1) bibkey 全库去重分配
    key_map = assign_bibkeys([(r["dom"], r["pid"], r["proposed"]) for r in ok_records])
    stats = {"applied": 0, "bibkey_changed": 0, "note_synced": 0,
             "note_cleaned": 0, "skipped": 0}
    for r in ok_records:
        dom, pid = r["dom"], r["pid"]
        pdir = common.paper_dir(dom, pid)
        meta = common.load_json(pdir / "meta.json")
        if not meta:
            r["status"] = "skipped"; r["reason"] = "meta.json 读取失败"
            stats["skipped"] += 1
            continue
        before = dict(meta)
        newkey = key_map[(dom, pid)]
        fields = {k: v for k, v in r["proposed"].items() if k != "bibkey"}
        fields["bibkey"] = newkey
        changed = {k: v for k, v in fields.items()
                   if (k not in meta) or (meta.get(k) != v)}
        # 失效诊断语剥离（meta.note；人工批注保留，空则删键）
        note_now = str(meta.get("note") or "")
        note_new = clean_note_field(note_now)
        note_changed = note_now != (note_new or "")
        if not changed and not note_changed:
            r["status"] = "skipped"; r["reason"] = "字段无变化"
            stats["skipped"] += 1
            continue
        before_snap = {k: meta.get(k) for k in changed}
        meta.update(fields)
        if note_changed:
            if note_new is None:
                meta.pop("note", None)
            else:
                meta["note"] = note_new
        sync = meta.setdefault("_sync", {})
        if not isinstance(sync, dict):
            sync = meta["_sync"] = {}
        prev_marker = sync.get(sync_marker)
        if isinstance(prev_marker, dict) and prev_marker.get("before"):
            # 已有首轮修复快照：保留原 before/after，仅追加 note 清理痕迹，防覆盖
            if note_changed:
                prev_marker.setdefault("note_cleanup", []).append(
                    {"date": today, "before": note_now,
                     "after": note_new or "(删除空键)"})
                stats["note_cleaned"] += 1
        else:
            sync[sync_marker] = {
                "date": today, "tier": r["tier"], "source": r["source"],
                "before": before_snap, "after": {k: fields[k] for k in changed},
            }
            if note_changed:
                sync[sync_marker]["note_cleanup"] = [
                    {"date": today, "before": note_now,
                     "after": note_new or "(删除空键)"}]
                stats["note_cleaned"] += 1
        common.save_json(pdir / "meta.json", meta)
        # ref.bib 重渲（pub_type 分型；渲染器归 fetch_meta 属主）
        (pdir / "ref.bib").write_text(fetch_meta.to_bibtex(meta) + "\n", encoding="utf-8")
        # note.md frontmatter 原地同步（title/bibkey/updated，不重跑 LLM）
        if sync_note_frontmatter(
                pdir,
                title=fields.get("title") if fields.get("title") != before.get("title") else None,
                bibkey=newkey if newkey != before.get("bibkey") else None,
                today=today):
            stats["note_synced"] += 1
        if newkey != before.get("bibkey"):
            stats["bibkey_changed"] += 1
        r["status"] = "applied"
        r["after_bibkey"] = newkey
        stats["applied"] += 1
    return stats


# ---------------------------------------------------------------------------
# B 流：发表版升级 plan 构建
# ---------------------------------------------------------------------------

def build_upgrade_plan() -> list[dict]:
    targets = []
    for dom, pdir, meta in common.iter_papers():
        aid = fetch_meta.arxiv_bare_id(meta)
        if aid:
            targets.append((dom, str(meta.get("id") or pdir.name), aid, meta))
    print(f"[upgrade] arXiv 形态论文 {len(targets)} 篇")
    want = sorted({aid for _, _, aid, _ in targets})
    print(f"[upgrade] arXiv 批量抓取 {len(want)} 个 id …")
    got = arxiv_batch(want)
    records = []
    for dom, pid, aid, meta in targets:
        r = {"dom": dom, "pid": pid,  "tier": "U", "hint": aid,
             "status": "pending", "source": "", "reason": "",
             "current": _current_fields(meta), "proposed": None}
        records.append(r)
        rec = got.get(aid)
        if not rec:
            r["status"], r["reason"] = "kept", f"arXiv 无记录（id={aid}），保持现状"
            continue
        jr, doi = rec.get("journal_ref", ""), rec.get("doi", "")
        if not jr and not doi:
            # 无 journal_ref/DOI：venue 诚实保持 arXiv preprint，仅补齐 pub_type
            r["status"], r["reason"] = "kept", "arXiv 无 journal_ref/DOI，保持 arXiv preprint"
            r["proposed"] = {"pub_type": "preprint"}
            r["source"] = f"arxiv:{aid}"
            continue
        # 有最终版线索：优先 DOI → Crossref；仅 journal_ref → query.bibliographic + Jaccard 守卫
        f, src = None, ""
        if doi:
            cr = crossref_work(doi)
            if cr:
                f, src = crossref_fields(cr), f"crossref:{doi} (via arxiv:{aid})"
        if not f and jr:
            try:
                items = crossref_query_bibliographic(f"{rec['title']} {jr}")
            except Exception as e:
                r["status"] = "kept"; r["reason"] = f"Crossref 查询失败: {e}"
                continue
            cands = [(jaccard(rec["title"], crossref_fields(it)["title"]), crossref_fields(it))
                     for it in items]
            hit = max(cands, key=lambda x: x[0]) if cands else (0.0, None)
            if hit[0] >= 0.85 and hit[1] and hit[1]["title"]:
                f, src = hit[1], f"crossref-biblio(score={hit[0]:.3f},via arxiv:{aid})"
        if not f:
            r["status"] = "kept"
            r["reason"] = "有线索但 Crossref 未定位到最终版（保守不写回）"
            r["proposed"] = {"pub_type": "preprint"}
            r["source"] = f"arxiv:{aid}"
            continue
        r["proposed"], r["status"], r["source"] = f, "ok", src
    ok = sum(1 for r in records if r["status"] == "ok")
    kept = sum(1 for r in records if r["status"] == "kept")
    print(f"[upgrade] 最终版可写回 {ok} 篇 / 保持预印本 {kept} 篇")
    return records


# ---------------------------------------------------------------------------
# plan 持久化 / 加载
# ---------------------------------------------------------------------------

def save_plan(path: Path, kind: str, records: list[dict]):
    path.write_text(json.dumps({
        "kind": kind, "generated": datetime.now().isoformat(timespec="seconds"),
        "records": records,
    }, ensure_ascii=False, indent=1), encoding="utf-8")


def load_plan(path: Path) -> list[dict] | None:
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))["records"]
    except Exception:
        return None


# ---------------------------------------------------------------------------
# A4 报告渲染
# ---------------------------------------------------------------------------

def render_report(fix_records: list[dict] | None,
                  upg_records: list[dict] | None, today: str) -> str:
    lines = [f"# meta 修复与发表版升级报告（{today}）", ""]
    if fix_records is not None:
        ok = [r for r in fix_records if r["status"] in ("ok", "applied")]
        term = [r for r in fix_records if r["status"] == "terminal"]
        lines += [
            "## A 流：缺陷 meta 修复（56 篇基线）", "",
            f"- 修复成功：**{len(ok)}** 篇；Tier E 人工清单：**{len(term)}** 篇", "",
            "### before→after 对照", "",
            "| 论文 | Tier | 题名（前→后） | 年份（前→后） | venue（后） | 新 bibkey | 来源 |",
            "|---|---|---|---|---|---|---|",
        ]
        for r in sorted(ok, key=lambda x: (x["tier"], x["dom"], x["pid"])):
            p = r["proposed"] or {}
            t0 = (r["current"].get("title") or "")[:42]
            t1 = (p.get("title") or "")[:42]
            bk = r.get("after_bibkey") or "（apply 后分配）"
            lines.append(
                f"| {r['dom']}/{r['pid']} | {r['tier']} | {t0} → {t1} "
                f"| {r['current'].get('year')} → {p.get('year')} "
                f"| {(p.get('venue') or '')[:28]} | `{bk}` | {r['source'][:40]} |")
        lines += ["", "### Tier E 人工清单（机器修不了，如实呈现）", "",
                  "| 论文 | 原因 |", "|---|---|"]
        for r in sorted(term, key=lambda x: (x["dom"], x["pid"])):
            lines.append(f"| {r['dom']}/{r['pid']} | {r['reason'] or r['hint']} |")
        lines.append("")
    if upg_records is not None:
        ok = [r for r in upg_records if r["status"] in ("ok", "applied")
              and (r["proposed"] or {}).get("title")]
        kept = [r for r in upg_records if r["status"] == "kept"]
        lines += ["## B 流：发表版升级（引用以最终发表为准）", "",
                  f"- 升级为最终发表版：**{len(ok)}** 篇", ""]
        for r in sorted(ok, key=lambda x: (x["dom"], x["pid"])):
            p = r["proposed"] or {}
            lines.append(f"- {r['dom']}/{r['pid']} → {p.get('venue')} "
                         f"{p.get('volume')}({p.get('issue')}):{p.get('pages')}, "
                         f"{p.get('year')}（{(r['current'].get('venue') or 'arXiv preprint')} → 最终版）")
        lines.append(f"\n保持 arXiv preprint：{len(kept)} 篇（无 journal_ref/DOI 或 Crossref 未定位，零编造）。")
    lines += ["", "## 备注", "",
              "- 同源重复入库（同 source_pdf 多 meta）已另行清点，报告附 `## 重复入库`（如有）。",
              "- meta 年份在本次修复前本身即在缺陷之列；Tier D 多候选年份冲突时才以 meta 年份 ±1 消歧，单强匹配直接采纳并更正年份。",
              ""]
    return "\n".join(lines)


def render_dup_section() -> str:
    """同 source_pdf 多 meta 清点（全库对账，只报告不合并）。"""
    groups: dict[str, list[str]] = {}
    for dom, pdir, meta in common.iter_papers():
        sp = str(meta.get("source_pdf") or "")
        if sp:
            groups.setdefault(sp, []).append(f"{dom}/{meta.get('id') or pdir.name}")
    dups = {k: v for k, v in groups.items() if len(v) > 1}
    if not dups:
        return ""
    out = ["## 重复入库（同 source_pdf 指向多 meta；只清点、不合并，待用户裁决）", ""]
    for sp, items in sorted(dups.items()):
        out.append(f"- `{sp}`")
        for it in sorted(items):
            out.append(f"  - {it}")
    out.append("")
    return "\n".join(out)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="缺陷 meta 修复 + 发表版升级")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--dirty", action="store_true", help="A 流：56 篇缺陷 meta")
    g.add_argument("--upgrade-pub", action="store_true", help="B 流：arXiv 全库发表版升级")
    g.add_argument("--report", action="store_true", help="渲染 A4/B 汇总报告")
    ap.add_argument("--dry-run", action="store_true", help="只生成 plan，不写文件")
    ap.add_argument("--apply", action="store_true", help="按 plan 落盘（默认复用既有 plan）")
    _guard.add_allow_real(ap)
    ap.add_argument("--refresh", action="store_true", help="apply 时强制重抓（不复用 plan）")
    ap.add_argument("--out", default=str(REPORT_DEFAULT), help="报告输出路径")
    args = ap.parse_args(argv)
    _guard.gate_write("fix_meta", write=args.apply, allow_real=args.allow_real)
    today = datetime.now().strftime("%Y-%m-%d")

    if args.dirty or args.upgrade_pub:
        kind = "fix" if args.dirty else "upgrade"
        plan_path = FIX_PLAN if args.dirty else UPGRADE_PLAN
        if args.dry_run or (args.apply and (args.refresh or load_plan(plan_path) is None)):
            records = build_fix_plan() if args.dirty else build_upgrade_plan()
            save_plan(plan_path, kind, records)
            print(f"[{kind}] plan 已落盘 {plan_path}")
        else:
            records = load_plan(plan_path) or []
            print(f"[{kind}] 复用既有 plan（{len(records)} 条）")
        applyable = [r for r in records if r["status"] == "ok"]
        print(f"[{kind}] 计划：可修复 {len(applyable)} / 共 {len(records)} 条")
        if args.dry_run:
            for r in records:
                mark = {"ok": "✓", "terminal": "✗", "kept": "·"}.get(r["status"], "?")
                p = r.get("proposed") or {}
                print(f"  {mark} [{r['tier']}] {r['dom']}/{r['pid']}: "
                      f"{p.get('title', '')[:52] or r['reason'][:52]}")
            return 0
        # apply
        marker = "meta_fix" if args.dirty else "upgrade_pub"
        stats = apply_records(records, marker, today)
        save_plan(plan_path, kind, records)  # 回写 applied 状态
        print(f"[{kind}] 落盘完成: {stats}")
        # 报告随 apply 自动产出
        fx = load_plan(FIX_PLAN) if FIX_PLAN.exists() else None
        ug = load_plan(UPGRADE_PLAN) if UPGRADE_PLAN.exists() else None
        Path(args.out).write_text(render_report(fx, ug, today), encoding="utf-8")
        print(f"[report] 已渲染 {args.out}")
        return 0

    # --report
    fx = load_plan(FIX_PLAN) if FIX_PLAN.exists() else None
    ug = load_plan(UPGRADE_PLAN) if UPGRADE_PLAN.exists() else None
    if fx is None and ug is None:
        print("[report] 无既有 plan，请先跑 --dirty/--upgrade-pub", file=sys.stderr)
        return 2
    txt = render_report(fx, ug, today)
    dup = render_dup_section()
    if dup:
        txt = txt.replace("\n## 备注", "\n" + dup + "\n## 备注")
    Path(args.out).write_text(txt, encoding="utf-8")
    print(f"[report] 已渲染 {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
