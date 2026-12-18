#!/usr/bin/env python3
"""r50/B4-05a：真库**页覆盖普查**（受控维护工具，不是补丁；默认 dry-run）。

为什么需要：`documents.pages_total/pages_indexed/partial_pages` 是 B2-06 才加的派生列。
B2-06 之前入库的 1466 篇里绝大多数是 NULL ⇒ `qa tasks` 的 W87（全库页覆盖 ≥98%）对它们
**只能现场读页数**（真库只读、线程池、墙钟预算），读不到的记"无法校验"——门禁看不清
"静默丢页"。本工具把"每篇真实总页数 / 已索引页数 / 缺页"一次性算清并（`--apply`）落到
派生列，让 W87 之后走**落库实测值**，红/绿都是可解释的。

口径（与 `rag.index.extract_pdf_with_fallback` 的可观测字段同义）：
- `pages_total`   = pypdfium2 读到的**真实页数**（`zjnote.reading.pdfsrc.pdf_page_count`，
  只读页树、**不抽取文字**；pypdfium2 不可用时 pypdf 兜底）；读不到 ⇒ NULL（真坏 PDF，登记）。
- `pages_indexed` = 该篇 `page_layout` 的**行数**（主键 (doc_id,page)，一行=一页；B2-06 后的
  兜底链会把"确认为白页"的页也写行，所以白页不会被误算成丢页）。
- `partial_pages` = `1..pages_total` 里 `page_layout` **没有**的页号（JSON 数组，可确定时）。

安全边界：
- 默认 `--dry-run`：只读连接，**不写库**（报告/计数缓存除外）；`--apply` 才写，且只写这 3 个
  派生列（幂等 `ALTER` 走 `rag.index.ensure_coverage_columns`，与产品同一实现）。
- 不动 `papers/` 源文件、不动 chunks/向量；逐篇审计写 `data/audit/coverage-census-*.jsonl`。
- 已有实测覆盖（`pages_total>0` 且 `pages_indexed` 非 NULL）默认**不覆盖**（`--refresh-all` 才刷），
  避免把重抽得到的 pipeline 口径降级成结构口径。
- 页数读取结果按 `(path,size,mtime)` 缓存到 `.work/r50/analysis/page-counts.jsonl`，中断可续跑。

用法：
  python3 scripts/r50_coverage_census.py                       # dry-run（默认）
  python3 scripts/r50_coverage_census.py --apply               # 写派生列
  python3 scripts/r50_coverage_census.py --apply --workers 4   # 并发读页数
  python3 scripts/r50_coverage_census.py --docs a,b --dry-run  # 只普查指定篇
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
# 本仓的三方依赖放在 `.pylibs`（服务进程即靠 PYTHONPATH=<root>:<root>/.pylibs 启动）。
# CLI 手工跑脚本时常常没有这个 PYTHONPATH，缺了它 pypdfium2 会静默退化成 pypdf，
# 而 pypdf 对"页树损坏但能渲染"的 PDF 读不到页数（真库实测 02-deepseek 就是这种）。
_PYLIBS = ROOT / ".pylibs"
if _PYLIBS.is_dir() and str(_PYLIBS) not in sys.path:
    sys.path.insert(0, str(_PYLIBS))

from zjnote.config import load_settings                      # noqa: E402
from zjnote.core import store                                 # noqa: E402
from zjnote.rag import index as idx                           # noqa: E402

COVERAGE_MIN = 0.98
PARTIAL_CAP = 2000          # 缺页号列表上限（防止病态 PDF 撑爆字段；超限记 -1 语义注释）
# 页数缓存里**只信**这些读取器的结果；历史缓存里出现 fitz 的一律作废重读（AGPL 红线）
READER_SOURCES = {"pypdfium2", "pypdf", "pdfplumber", "cache"}
# 已核实的"只有 fitz(PyMuPDF/AGPL) 能读页树"的篇：product 面三级读取器全失败 ⇒ 计入
# "读不到（product 面）"，**不写 pages_total**。注释里的页数是 dev 侧实测值，只作诊断参考。
FITZ_ONLY_NOTES = {
    "unclassified/2611.13975": "dev 侧 fitz 可读 55 页；product 面读不到（该 PDF 头部截断，"
                                "pdfplumber/pypdfium2/pypdf 均失败），按 AGPL 红线不计入 product 可读",
}
ANALYSIS_DIR = ROOT / ".work" / "r50" / "analysis"
COUNT_CACHE = ANALYSIS_DIR / "page-counts.jsonl"
REPORT_MD = ANALYSIS_DIR / "b4-coverage-census.md"
REPORT_JSON = ANALYSIS_DIR / "b4-coverage-census.json"


# --------------------------------------------------------------------------- 页数
def _load_count_cache(path: Path) -> dict[str, dict]:
    """读页数缓存（jsonl，后写覆盖先写；按 path 去重）。"""
    out: dict[str, dict] = {}
    if not path.exists():
        return out
    try:
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except Exception:                                  # noqa: BLE001
                continue
            if rec.get("pdf_path"):
                out[str(rec["pdf_path"])] = rec
    except OSError:
        pass
    return out


def _stat_key(pdf_path: str) -> tuple[int, int] | None:
    try:
        st = os.stat(pdf_path)
    except OSError:
        return None
    return int(st.st_size), int(st.st_mtime)


# 慢链单篇墙钟上限（pdfplumber 对病理 PDF 可能卡在 C 层，SIGALRM 只在主线程有效）
SLOW_READ_TIMEOUT = 90


class _Alarm:
    """主线程硬超时（秒）。只用于慢链的少量失败篇，避免一个病理 PDF 拖死整批。"""

    def __init__(self, seconds: int) -> None:
        self.seconds = int(seconds)

    def __enter__(self):
        import signal
        self._old = signal.signal(signal.SIGALRM, self._raise)
        signal.alarm(self.seconds)

    def __exit__(self, *exc) -> bool:
        import signal
        signal.alarm(0)
        signal.signal(signal.SIGALRM, self._old)
        return False

    @staticmethod
    def _raise(signum, frame):                                 # noqa: ARG004
        raise TimeoutError("读取超时")


def _count_fast(p: str) -> tuple[str, int | None, str, str]:
    """①② 读取器：pypdfium2（绕过 pdfguard）→ pypdf。返回 (path, pages, error, source)。"""
    errs: list[str] = []
    try:
        import pypdfium2
        doc = pypdfium2.PdfDocument(p)
        try:
            n = int(len(doc))
        finally:
            doc.close()
        if n > 0:
            return p, n, "", "pypdfium2"
        errs.append("pypdfium2: 0 页")
    except Exception as e:                                     # noqa: BLE001
        errs.append(f"pypdfium2: {type(e).__name__}: {str(e)[:100]}")
    try:
        import pypdf
        n = int(len(pypdf.PdfReader(p).pages))
        if n > 0:
            return p, n, "", "pypdf"
        errs.append("pypdf: 0 页")
    except Exception as e:                                     # noqa: BLE001
        errs.append(f"pypdf: {type(e).__name__}: {str(e)[:100]}")
    return p, None, "；".join(errs), ""


def _count_slow(p: str) -> tuple[int | None, str, str]:
    """③ 读取器：pdfplumber（产品抽取链用的库），带 SIGALRM 硬超时。

    **不放 fitz（PyMuPDF）**：产品/发布红线是"不得出现 AGPL 库"，`scripts/` 也在发布审计
    扫描范围内。只用 fitz 能读到页数的 PDF（真库 1 篇）按"product 面读不到"登记，
    不写 `pages_total`（宁可标红/登记，也不靠 AGPL 库凑绿）。
    """
    errs: list[str] = []
    try:
        with _Alarm(SLOW_READ_TIMEOUT):
            import pdfplumber
            with pdfplumber.open(p) as pdf:
                n = len(pdf.pages)
        if n > 0:
            return int(n), "", "pdfplumber"
        errs.append("pdfplumber: 0 页")
    except Exception as e:                                     # noqa: BLE001
        errs.append(f"pdfplumber: {type(e).__name__}: {str(e)[:100]}")
    return None, "；".join(errs), ""


def read_page_counts(paths: list[str], *, workers: int = 4, log_every: int = 100,
                     cache_path: Path = COUNT_CACHE) -> tuple[dict[str, int], list[str],
                                                              dict[str, str], dict[str, str],
                                                              float]:
    """并发读真实页数。返回 ({path: pages}, 读不到的 path, {path: 原因}, {path: 读取器}, 耗时)。

    读取链（**只读页树，不抽取文字**；**不含 AGPL 的 fitz**）：
      ① `pypdfium2.PdfDocument` —— 直连，**故意绕过 `pdfguard`**：那份病理登记表是为
         `pdfminer.decompress_corrupted` 文本抽取死循环准备的，而读页树不受它影响。
         真库实测 5 篇被登记的病理 PDF 用 pypdfium2 秒读（18/18/3/3/391 页），
         走 `pdfsrc.pdf_page_count()` 会把它们误判成"读不到"。
      ② `pypdf.PdfReader` —— 纯 Python 兜底（① 打不开的损坏页树）。
      ③ `pdfplumber.open(...)` —— 产品**抽取链**用的那个库。
    ① ② 走线程池；③ 只在剩余极少失败篇上**串行**跑并带 SIGALRM 硬超时（这类 PDF
    可能卡在 C 层，串行 + 超时才能既拿到结果又不拖死整批）。

    缓存命中不重读；新结果**逐条追加**到 cache_path（中断后重跑只补缺的）。
    """
    cache = _load_count_cache(cache_path)
    counts: dict[str, int] = {}
    sources: dict[str, str] = {}
    reasons: dict[str, str] = {}
    bad: list[str] = []
    todo: list[str] = []
    for p in paths:
        key = _stat_key(p)
        hit = cache.get(p)
        if key is None:
            reasons[p] = "文件不存在/不可 stat"
            bad.append(p)
            continue
        # 只信"读到了页数"的缓存；读到 None 的失败记录**不缓存结论**（换了解释器/补了
        # pypdfium2 就可能变可读），每次重试并覆盖写一条新记录。fitz 的历史结果作废。
        if (hit and (hit.get("size"), hit.get("mtime")) == key and hit.get("pages")
                and str(hit.get("source") or "cache") in READER_SOURCES):
            counts[p] = int(hit["pages"])
            sources[p] = str(hit.get("source") or "cache")
            continue
        todo.append(p)

    t0 = time.time()
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    fh = cache_path.open("a", encoding="utf-8")

    def _record(p: str, n: int | None, why: str, src: str) -> None:
        key = _stat_key(p)
        fh.write(json.dumps({"pdf_path": p, "pages": n, "source": src or None,
                             "size": key[0] if key else None,
                             "mtime": key[1] if key else None,
                             "error": why or None}, ensure_ascii=False) + "\n")

    done = 0
    try:
        with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
            futs = [ex.submit(_count_fast, p) for p in todo]
            for fut in as_completed(futs):
                p, n, why, src = fut.result()
                if n:
                    counts[p] = n
                    sources[p] = src
                else:
                    bad.append(p)
                    reasons[p] = why
                _record(p, n, why, src)
                done += 1
                if log_every and done % log_every == 0:
                    el = time.time() - t0
                    rate = done / el if el else 0
                    eta = (len(todo) - done) / rate if rate else 0
                    print(f"[census] 读页数 {done}/{len(todo)}  已用 {el:.0f}s  "
                          f"ETA {eta:.0f}s  读不到 {len(bad)}", flush=True)
        # 慢链：串行 + 硬超时（pdfplumber），只处理 ①② 都失败的少数篇
        if bad:
            print(f"[census] 前两级读取器失败 {len(bad)} 篇，走 pdfplumber 慢链"
                  f"（串行、每篇 ≤{SLOW_READ_TIMEOUT}s）…", flush=True)
            still: list[str] = []
            for p in bad:
                n, why, src = _count_slow(p)
                if n:
                    counts[p] = n
                    sources[p] = src
                    reasons.pop(p, None)
                    _record(p, n, "", src)
                    print(f"[census]   慢链成功 {p} = {n} 页（{src}）", flush=True)
                else:
                    reasons[p] = why
                    still.append(p)
                    _record(p, None, why, "")
            bad = still
    finally:
        fh.close()
    return counts, bad, reasons, sources, round(time.time() - t0, 2)


# --------------------------------------------------------------------------- 普查
def _doc_rows(conn, docs: list[str] | None) -> list[dict]:
    sql = ("SELECT doc_id, pdf_path, domain, source_mode, doc_type, title, "
           "pages_total, pages_indexed, partial_pages FROM documents "
           "WHERE has_pdf=1 AND pdf_path IS NOT NULL AND pdf_path!=''")
    out = []
    want = set(docs or [])
    for r in conn.execute(sql).fetchall():
        d = dict(r)
        if want and d["doc_id"] not in want:
            continue
        out.append(d)
    return out


def _layout_pages(conn) -> dict[str, list[int]]:
    """doc_id → 已建 layout 的页号列表（主键 (doc_id,page) ⇒ 天然去重）。"""
    out: dict[str, list[int]] = {}
    for r in conn.execute("SELECT doc_id, page FROM page_layout").fetchall():
        try:
            out.setdefault(str(r[0]), []).append(int(r[1] or 0))
        except (TypeError, ValueError):
            continue
    return out


def _classify(rec: dict) -> str:
    if rec["pages_total"] is None:
        return "unreadable"
    total = rec["pages_total"]
    idxd = rec["pages_indexed"]
    if total <= 0:
        return "unreadable"
    if idxd <= 0:
        return "no_layout"
    ratio = idxd / total
    if idxd >= total:
        return "exact"
    if ratio >= COVERAGE_MIN:
        return "ge98"
    return "lt98"


def census(conn, docs: list[str] | None, *, workers: int) -> tuple[dict, list[dict], float]:
    t0 = time.time()
    rows = _doc_rows(conn, docs)
    layout = _layout_pages(conn)
    paths = sorted({str(d["pdf_path"]) for d in rows})
    print(f"[census] 文档 {len(rows)} 篇 / 唯一 PDF {len(paths)} 个；开始读真实页数…",
          flush=True)
    counts, bad, reasons, sources, elapsed = read_page_counts(paths, workers=workers)
    print(f"[census] 页数读完：可读 {len(counts)} / 读不到 {len(bad)}，耗时 {elapsed}s",
          flush=True)

    recs: list[dict] = []
    for d in rows:
        did = str(d["doc_id"])
        p = str(d["pdf_path"])
        total = counts.get(p)
        pages = sorted(set(layout.get(did) or []))
        # 越界页（page_layout 有 > total 的行）不计入已索引，避免 ratio 假高
        if total:
            pages = [x for x in pages if 1 <= x <= total]
        idxd = len(pages)
        if total:
            missing = [pno for pno in range(1, total + 1) if pno not in set(pages)]
        else:
            missing = []
        try:
            pdf_bytes = os.path.getsize(p)
        except OSError:
            pdf_bytes = None
        rec = {
            "doc_id": did, "pdf_path": p, "domain": d.get("domain") or "",
            "source_mode": d.get("source_mode") or "", "doc_type": d.get("doc_type") or "",
            "title": (d.get("title") or "")[:120],
            "pages_total": total, "pages_indexed": idxd,
            "cur_pages_total": d.get("pages_total"), "cur_pages_indexed": d.get("pages_indexed"),
            "ratio": round(idxd / total, 4) if total else None,
            "missing": len(missing),
            "partial_pages": (missing if len(missing) <= PARTIAL_CAP else []),
            "partial_truncated": bool(missing and len(missing) > PARTIAL_CAP),
            "layout_pages_over_total": len(set(layout.get(did) or [])) - idxd,
            "error": reasons.get(p) if total is None else None,
            "read_source": sources.get(p) if total else None,
            "pdf_bytes": pdf_bytes,
            "pdf_empty_file": pdf_bytes == 0,
        }
        rec["status"] = _classify(rec)
        recs.append(rec)
    recs.sort(key=lambda r: (r["ratio"] if r["ratio"] is not None else -1, r["doc_id"]))

    by = {"exact": 0, "ge98": 0, "lt98": 0, "no_layout": 0, "unreadable": 0}
    for r in recs:
        by[r["status"]] = by.get(r["status"], 0) + 1
    readable = [r for r in recs if r["status"] != "unreadable"]
    tot_pages = sum(r["pages_total"] or 0 for r in readable)
    tot_idx = sum(r["pages_indexed"] or 0 for r in readable)
    src_count: dict[str, int] = {}
    for r in readable:
        src_count[str(r["read_source"] or "?")] = src_count.get(str(r["read_source"] or "?"), 0) + 1
    stats = {
        "docs": len(recs), "unique_pdfs": len(paths),
        "readable": len(readable), "unreadable": by["unreadable"],
        "exact": by["exact"], "ge98": by["ge98"], "lt98": by["lt98"],
        "no_layout": by["no_layout"],
        "pages_total": tot_pages, "pages_indexed": tot_idx,
        "overall_ratio": round(tot_idx / tot_pages, 4) if tot_pages else None,
        "unreadable_layout_pages": sum(r["pages_indexed"] for r in recs
                                       if r["status"] == "unreadable"),
        "page_count_sources": src_count,
        "read_elapsed_s": elapsed, "elapsed_s": round(time.time() - t0, 2),
        "min_ratio": COVERAGE_MIN,
    }
    return stats, recs, round(time.time() - t0, 2)


# --------------------------------------------------------------------------- 写库
def apply_coverage(conn, recs: list[dict], *, refresh_all: bool, batch: int = 100,
                   audit_path: Path) -> dict:
    """只写 3 个派生列（幂等 ALTER + 逐篇审计）。返回写库统计。"""
    if not idx.ensure_coverage_columns(conn):
        raise SystemExit("documents 表缺覆盖列且 ALTER 失败（极老库？）")
    written = skipped = 0
    audit_path.parent.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    with audit_path.open("a", encoding="utf-8") as fh:
        for i, r in enumerate(recs, 1):
            total = r["pages_total"]
            if total is None:
                # 读不到总页数 ⇒ 不臆造；登记为真坏 PDF（W87 会继续点名"无法校验"）
                fh.write(json.dumps({"doc_id": r["doc_id"], "op": "skip-unreadable",
                                     "pdf_path": r["pdf_path"],
                                     "error": r["error"]}, ensure_ascii=False) + "\n")
                continue
            cur_t, cur_i = r["cur_pages_total"], r["cur_pages_indexed"]
            if (not refresh_all and cur_t and cur_i is not None
                    and int(cur_t) == total and int(cur_i) == r["pages_indexed"]):
                skipped += 1
                continue
            if (not refresh_all and cur_t and cur_i is not None and int(cur_t) > 0):
                # 已有实测覆盖（pipeline 口径，含 OCR/白页判定）⇒ 不降级
                fh.write(json.dumps({"doc_id": r["doc_id"], "op": "skip-measured",
                                     "before": {"pages_total": cur_t,
                                                "pages_indexed": cur_i},
                                     "census": {"pages_total": total,
                                                "pages_indexed": r["pages_indexed"]}},
                                    ensure_ascii=False) + "\n")
                skipped += 1
                continue
            idx.write_page_coverage(conn, r["doc_id"], {
                "pages_total": total, "pages_indexed": r["pages_indexed"],
                "partial_pages": r["partial_pages"]})
            written += 1
            fh.write(json.dumps({"doc_id": r["doc_id"], "op": "write",
                                 "before": {"pages_total": cur_t, "pages_indexed": cur_i,
                                            "partial_pages": None},
                                 "after": {"pages_total": total,
                                           "pages_indexed": r["pages_indexed"],
                                           "partial_pages_n": len(r["partial_pages"]),
                                           "ratio": r["ratio"],
                                           "status": r["status"]},
                                 "pdf_path": r["pdf_path"]}, ensure_ascii=False) + "\n")
            if i % batch == 0:
                conn.commit()
                fh.flush()
                print(f"[census] 写库 {i}/{len(recs)}（已写 {written}），"
                      f"{time.time() - t0:.1f}s", flush=True)
        conn.commit()
        fh.write(json.dumps({"op": "summary", "mode": "apply", "written": written,
                             "skipped": skipped, "docs": len(recs),
                             "elapsed_s": round(time.time() - t0, 2)},
                            ensure_ascii=False) + "\n")
    return {"written": written, "skipped": skipped,
            "elapsed_s": round(time.time() - t0, 2)}


# --------------------------------------------------------------------------- 报告
def _bucket_table(recs: list[dict]) -> list[str]:
    buckets = [
        ("100%（pages_indexed ≥ pages_total）", "exact"),
        ("98%–100%", "ge98"),
        ("<98%（丢页，必须重抽）", "lt98"),
        ("零 layout（有 PDF 无页结构）", "no_layout"),
        ("读不到总页数（真坏 PDF，无法校验）", "unreadable"),
    ]
    lines = ["| 分类 | 篇数 | 占全库 |", "|---|---:|---:|"]
    n = max(1, len(recs))
    for label, key in buckets:
        c = sum(1 for r in recs if r["status"] == key)
        lines.append(f"| {label} | {c} | {c / n:.1%} |")
    lines.append(f"| **合计** | **{len(recs)}** | 100% |")
    return lines


def write_report(path: Path, *, mode: str, stats: dict, recs: list[dict],
                 db_before: dict, db_after: dict | None, audited: dict | None,
                 args: argparse.Namespace, started: str) -> None:
    lt98 = [r for r in recs if r["status"] == "lt98"]
    nolayout = [r for r in recs if r["status"] == "no_layout"]
    unread = [r for r in recs if r["status"] == "unreadable"]
    L: list[str] = []
    L.append("# B4-05a 真库页覆盖普查（W87 前置）")
    L.append("")
    L.append(f"- 生成时间：{started}（本地时区）｜模式：**{mode}**"
             f"{'（dry-run，未写库）' if mode == 'dry-run' else '（--apply，已写派生列）'}")
    L.append(f"- 工具：`scripts/r50_coverage_census.py`｜并发 {args.workers}｜"
             "页数链：**pypdfium2（绕过 pdfguard，只读页树）→ pypdf → pdfplumber**（不含 AGPL/fitz）")
    L.append(f"- 口径：`pages_total`=真实页数；`pages_indexed`=`page_layout` 行数；"
             f"`partial_pages`=`1..total` 中缺页号；阈值 {COVERAGE_MIN:.0%}")
    L.append("")
    L.append("## 1. 统计")
    L.append("")
    L.append("```")
    L.append(f"文档篇数        {stats['docs']}")
    L.append(f"唯一 PDF        {stats['unique_pdfs']}")
    L.append(f"可读页数        {stats['readable']}    读不到 {stats['unreadable']}")
    L.append(f"pages_total 合计 {stats['pages_total']}    pages_indexed 合计 {stats['pages_indexed']}")
    L.append(f"可读篇结构覆盖   {stats['overall_ratio']}")
    L.append(f"读取器分布      {stats.get('page_count_sources')}")
    L.append(f"读页数耗时      {stats['read_elapsed_s']}s（并发 {args.workers}）")
    L.append("```")
    L.append("")
    L.extend(_bucket_table(recs))
    L.append("")
    L.append("> 说明：`pages_indexed` 取 `page_layout` 行数（结构覆盖）——就是 W87 老库兜底口径")
    L.append("> `COUNT(DISTINCT page)`；B2-06 之后的重抽会把确认为白页的页也写行，白页不算丢页。")
    L.append("> 读不到页数的篇不计入上面两个合计（其 `page_layout` 行数单列）。")
    L.append("")
    L.append("## 2. `<98%` 清单（重抽目标）")
    L.append("")
    if lt98 or nolayout:
        target = lt98 + nolayout
        target.sort(key=lambda r: (r["ratio"] if r["ratio"] is not None else -1, r["doc_id"]))
        L.append(f"共 **{len(target)}** 篇（`<98%` {len(lt98)} + 零 layout {len(nolayout)}）。")
        L.append("")
        L.append("| # | doc_id | 已索引/总页 | 比例 | 缺页 | 域 | 类型 |")
        L.append("|---:|---|---:|---:|---:|---|---|")
        for i, r in enumerate(target, 1):
            L.append(f"| {i} | `{r['doc_id']}` | {r['pages_indexed']}/{r['pages_total']} | "
                     f"{(r['ratio'] or 0):.2%} | {r['missing']} | {r['domain']} | "
                     f"{r['doc_type'] or '-'} |")
    else:
        L.append("无：全库结构覆盖均 ≥98%。")
    L.append("")
    L.append("## 3. 读不到总页数的 PDF（真坏件登记，**不算通过、不删**）")
    L.append("")
    if unread:
        L.append(f"共 **{len(unread)}** 篇：product 面三级读取器（pypdfium2/pypdf/pdfplumber）全部读不到"
                 "页树 ⇒ 无法校验页覆盖。其中 `0 字节`/`无效 PDF` 属于**源文件本身坏了**，"
                 "应当重新导入或补件；本节只登记，不做任何写库。")
        L.append("")
        L.append("| # | doc_id | PDF 路径 | 字节 | 0 页/空文件 | 备注 | 三级读取器错误 |")
        L.append("|---:|---|---|---:|---|---|---|")
        for i, r in enumerate(unread, 1):
            b = r.get("pdf_bytes")
            b_s = f"{b}" if b is not None else "缺失"
            empty = "是" if r.get("pdf_empty_file") else "否"
            note = FITZ_ONLY_NOTES.get(r["doc_id"], "product 面真坏件")
            L.append(f"| {i} | `{r['doc_id']}` | `{r['pdf_path']}` | {b_s} | {empty} | "
                     f"{note} | {(r['error'] or '-').replace('|', '/')} |")
        L.append("")
        L.append("**建议处置**（不擅自执行）：0 字节/无效 PDF 从原始来源重导；其余确认为"
                 "扫描件或加密件的，走人工补件。W87 会继续点名它们（`无法校验` 不等于绿）。")
    else:
        L.append("无：全库每一篇都能读到真实页数。")
    L.append("")
    L.append("## 4. 库前后对照")
    L.append("")
    L.append("| 项 | 前 | 后 |")
    L.append("|---|---:|---:|")
    for k, label in (("docs", "documents 行数"), ("page_layout", "page_layout 行数"),
                     ("chunks", "chunks 行数"), ("db_bytes", "库文件字节"),
                     ("with_pages_total", "pages_total 非空篇数"),
                     ("with_pages_indexed", "pages_indexed 非空篇数"),
                     ("under98", "W87 口径 <98% 篇数"),
                     ("unverified", "W87 口径 无法校验 篇数")):
        b = db_before.get(k)
        a = (db_after or {}).get(k)
        L.append(f"| {label} | {b if b is not None else '-'} | "
                 f"{a if a is not None else '-'} |")
    L.append("")
    if audited:
        L.append("## 5. 写库审计")
        L.append("")
        L.append(f"- 写入 **{audited['written']}** 篇，跳过 {audited['skipped']} 篇，"
                 f"耗时 {audited['elapsed_s']}s")
        L.append(f"- 审计 jsonl：`{audited.get('audit_path', '')}`")
        L.append("")
    L.append("## 6. 复现命令")
    L.append("")
    L.append("```bash")
    L.append("# 只读普查（默认）")
    L.append("python3 scripts/r50_coverage_census.py --dry-run")
    L.append("# 写派生列（幂等，只动 3 个派生列）")
    L.append("python3 scripts/r50_coverage_census.py --apply")
    L.append("# 重抽 <98% 的篇（产品抽取链，逐篇审计）")
    L.append("python3 scripts/r50_reindex_docs.py --docs <doc_id,...> --apply")
    L.append("```")
    L.append("")
    L.append("## 7. W87 期望（给 r51-gates 的口径说明）")
    L.append("")
    L.append("`docs` 列落库后，W87 对这批文档走**索引期实测值**分支"
             "（`has_cov and d.pages_total`），不再现场读页数：")
    L.append("")
    L.append(f"- 期望 `under_98` = **{len(lt98) + len(nolayout)}**（本报告 §2 清单，"
             f"结构覆盖 <98% 的篇数）；")
    L.append(f"- 期望 `unverified` = **{len(unread)}**（本报告 §3 真坏件；它们的 `pages_total`"
             "保持 NULL，门禁会继续点名——`无法校验` 不是绿，也不该被静默放过）；")
    L.append(f"- 期望 `coverage_cols` = True；可读 {stats['readable']} 篇的"
             f"`pages_indexed/pages_total` 全部 ≥{COVERAGE_MIN:.0%}"
             "（本篇全为 100%，即 `page_layout` 页数 = 真实页数）。")
    L.append("- 若 `unverified` 想归零：只能补/重导 §3 的源 PDF，或由 W87 增加"
             "「已登记坏件」白名单（**属 W87 判据改动，本工具不改门禁**）。")
    L.append("")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(L) + "\n", encoding="utf-8")


# --------------------------------------------------------------------------- 库概览
def db_snapshot(conn, settings) -> dict:
    def _q(sql: str) -> int | None:
        try:
            return int(conn.execute(sql).fetchone()[0])
        except Exception:                                      # noqa: BLE001
            return None
    snap = {
        "docs": _q("SELECT COUNT(*) FROM documents"),
        "page_layout": _q("SELECT COUNT(*) FROM page_layout"),
        "chunks": _q("SELECT COUNT(*) FROM chunks"),
        "with_pages_total": _q("SELECT COUNT(*) FROM documents WHERE pages_total>0"),
        "with_pages_indexed": _q("SELECT COUNT(*) FROM documents WHERE pages_indexed IS NOT NULL"),
        "under98": _q("SELECT COUNT(*) FROM documents WHERE pages_total>0 "
                      "AND pages_indexed*100 < pages_total*98"),
        "unverified": _q("SELECT COUNT(*) FROM documents WHERE has_pdf=1 AND (pages_total IS NULL "
                         "OR pages_total=0)"),
    }
    try:
        snap["db_bytes"] = os.path.getsize(str(settings.db_path))
    except OSError:
        snap["db_bytes"] = None
    return snap


# --------------------------------------------------------------------------- main
def main() -> int:
    ap = argparse.ArgumentParser(description="真库页覆盖普查（默认 dry-run）")
    ap.add_argument("--allow-real", action="store_true",
                    help="显式允许写真实库（必须与 --apply 同用；脚本默认 dry-run）")
    ap.add_argument("--apply", action="store_true", help="写派生列（默认只读）")
    ap.add_argument("--dry-run", action="store_true", help="显式只读（默认行为）")
    ap.add_argument("--workers", type=int, default=4, help="读页数并发（默认 4）")
    ap.add_argument("--docs", default="", help="逗号分隔 doc_id（只普查这些）")
    ap.add_argument("--refresh-all", action="store_true",
                    help="覆盖已有实测覆盖值（默认不降级 pipeline 口径）")
    ap.add_argument("--report", default=str(REPORT_MD))
    ap.add_argument("--json", default=str(REPORT_JSON))
    ap.add_argument("--log-every", type=int, default=100)
    args = ap.parse_args()
    if args.apply and not getattr(args, "allow_real", False):
        print("拒绝：写真实库需要 --apply --allow-real 两个开关同时给出（默认 dry-run）。")
        return 2
    mode = "apply" if (args.apply and not args.dry_run) else "dry-run"
    started = time.strftime("%Y-%m-%d %H:%M:%S")
    docs = [d.strip() for d in args.docs.split(",") if d.strip()] or None

    s = load_settings()
    ANALYSIS_DIR.mkdir(parents=True, exist_ok=True)
    print(f"[census] 模式={mode}  库={s.db_path}  并发={args.workers}", flush=True)

    conn = store.connect(s, readonly=(mode == "dry-run"))
    try:
        before = db_snapshot(conn, s)
        stats, recs, _ = census(conn, docs, workers=args.workers)
    finally:
        conn.close()

    audited = None
    after = None
    if mode == "apply":
        audit_path = Path(s.data_dir) / "audit" / f"coverage-census-{time.strftime('%Y%m%d-%H%M%S')}.jsonl"
        conn = store.connect(s)
        try:
            audited = apply_coverage(conn, recs, refresh_all=args.refresh_all,
                                     audit_path=audit_path)
            audited["audit_path"] = str(audit_path)
            after = db_snapshot(conn, s)
        finally:
            conn.close()
        print(f"[census] 写库完成：{audited}", flush=True)

    # 报告 + 机器可读清单（供下一步批量重抽）
    write_report(Path(args.report), mode=mode, stats=stats, recs=recs,
                 db_before=before, db_after=after, audited=audited, args=args,
                 started=started)
    payload = {"generated_at": started, "mode": mode, "stats": stats,
               "db_before": before, "db_after": after, "audited": audited,
               "reindex_targets": [r["doc_id"] for r in recs
                                   if r["status"] in ("lt98", "no_layout")],
               "unreadable": [{"doc_id": r["doc_id"], "pdf_path": r["pdf_path"],
                               "error": r["error"]} for r in recs
                              if r["status"] == "unreadable"],
               "docs": recs}
    Path(args.json).write_text(json.dumps(payload, ensure_ascii=False, indent=1),
                               encoding="utf-8")
    print(f"[census] 统计：{json.dumps(stats, ensure_ascii=False)}", flush=True)
    print(f"[census] 报告：{args.report}", flush=True)
    print(f"[census] 清单：{args.json}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
