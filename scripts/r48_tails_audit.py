#!/usr/bin/env python3
"""scripts/r48_tails_audit.py —— G-TAIL：尾巴**绝对计数**硬门（只读真库，阈值 0）。

D 区（`.work/r48/analysis/p0-findings-ledger.md` 的「数据面尾巴」）要求每条尾巴都有
**绝对计数 + 分母 + 口径 + 阈值**，而不是"抽样看着还行"。本脚本算这五项：

| # | metric | 尾巴 | 分母 | 判据（口径） |
|---|---|---|---|---|
| 1 | `authors_missing` | 缺作者文献 | `papers/*/*/meta.json` 篇数 | `authors` 缺失 / 空数组 / 空串（布尔口径，不猜"该不该有作者"） |
| 2 | `lv_stale_pages` | lv 旧页 | `page_layout` 行数（= 页数） | `lv != zjnote.rag.index.LAYOUT_VERSION`（现行 26）；同时给「行口径」与「页口径（同页取 max lv）」 |
| 3 | `fig_sidecar_stale` | 图卡侧车失配 | `data/figures/*/p*.zh.json` 份数 | ①**全量便宜口径**：`snap_version != figures._SNAP_VERSION`；②**深口径**：`figures.sidecar_fresh()`（`regions_sig` + 每区 crop IoU≥0.95 + 块版面）。深口径按 `--sample` 抽样并在报告注明；`--full` 全量（慢） |
| 4 | `translation_pages_untranslated` | 未译页 | `data/translations/*/p*.json` 份数 | 沿用 `qa/tails` T1：有「非 skipped 且有源文本」的块，但所有 `target/zh/text_zh` 全空 |
| 5 | `terms_missing_pages` | 有译文缺术语页 | 同上（翻译侧车份数） | 沿用 `scripts/round44_accept.py::check_terms`：`terms_sig` 有值但与**当前**术语表指纹不一致；或该篇根本没有术语表（`docterms.sig()==""`） |

阈值全部 = **0**（绝对计数，不是比例）。允许清单 `tests/golden/r48/tail-allowlist.json`
（默认空）里逐条 `{metric, key, reason, approved_at}` 才能把计数清掉——P1-10 归零前，
本脚本就是要**红**，它给出的是"现状真实数字"。

## 只读保证（用户红线：门禁跑的时候真库在读写）

* sqlite 一律 `file:<db>?mode=ro`（URI 只读），不做任何 DDL/DML；
* 文件只 `read_text/read_bytes`；深口径（`sidecar_fresh`）在
  `zjnote.reading._writes.readonly()` 区间内执行 —— 该区间内 `page_blocks` 不自愈重抽、
  不写块缓存/侧车；另外对**被深扫的侧车文件**做 mtime/size 前后指纹，任何变化都报
  `mutated_files`（脚本自己绝不写，用来兜住被测代码的意外写）。
* 只写自己指定的 `--json` / 允许清单路径。

## 用法

```bash
python3 scripts/r48_tails_audit.py                       # 人读表；有尾巴 exit 1
python3 scripts/r48_tails_audit.py --json -              # 机读 JSON 到 stdout
python3 scripts/r48_tails_audit.py --json .work/r48/evidence/g-tail.json
python3 scripts/r48_tails_audit.py --metrics authors_missing,lv_stale_pages   # 只跑几项（快）
python3 scripts/r48_tails_audit.py --sample 100 --max-seconds 180   # 深扫抽样上限（--limit 同义）
python3 scripts/r48_tails_audit.py --limit 40 --max-seconds 90       # CI 推荐（≈60 s）
python3 scripts/r48_tails_audit.py --no-deep             # 跳过深扫（秒级，CI 用便宜口径）
python3 scripts/r48_tails_audit.py --full                # 深扫全量（2094 份，约 20 min，慎用）
```

退出码：`0` = 五项全 0（或全被批准清单覆盖）；`1` = 有尾巴；`2` = 量测自身出错
（库不存在 / JSON 坏了 —— 门禁坏掉要显式报）。
"""
from __future__ import annotations

import argparse
import json
import random
import sqlite3
import sys
import time
from datetime import date
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

# P1-11c：允许清单入库（门禁契约，需 review）；.work 被 gitignore 会让 CI 永久 skip。
ALLOWLIST = REPO_ROOT / "tests" / "golden" / "r48" / "tail-allowlist.json"
METRICS = ("authors_missing", "lv_stale_pages", "fig_sidecar_stale",
           "translation_pages_untranslated", "terms_missing_pages")


# =====================================================================================
# 1) 缺作者文献
# =====================================================================================


def iter_meta_files(papers_dir: Path) -> list[Path]:
    return sorted(papers_dir.glob("*/*/meta.json"))


def _authors_count(d: dict) -> int:
    a = d.get("authors")
    if isinstance(a, list):
        return len([x for x in a if str(x or "").strip()])
    if isinstance(a, str):
        return 1 if a.strip() else 0
    return 0


# round44_accept.py 已登记的「非遗漏」：会议 CFP / 期刊目次 / 无文本层扫描件，本来没有作者可抽。
NON_PAPER = {
    "unclassified/1", "unclassified/genos-gigascience-2025", "unclassified/habitat",
    "unclassified/icc2027-cfp", "unclassified/2611.13975",
    "unclassified/science-china-information-sciences-e5acae",
}


def metric_authors_missing(papers_dir: Path) -> dict:
    files = iter_meta_files(papers_dir)
    missing, bad_json, by_source = [], 0, {}
    for f in files:
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except Exception:                                  # noqa: BLE001
            bad_json += 1
            continue
        if _authors_count(d) == 0:
            # doc_id 以**磁盘路径**为准（`<domain>/<paper_dir>`，与 DB documents.doc_id 一致）；
            # meta.json 的 `id` 只是 slug，单独看会丢领域前缀（无法与 NON_PAPER 白名单对齐）。
            doc = f"{f.parent.parent.name}/{f.parent.name}"
            missing.append(doc)
            src = str(d.get("authors_source") or "<missing>")
            by_source[src] = by_source.get(src, 0) + 1
    non_paper = sorted(set(missing) & NON_PAPER)
    return {
        "metric": "authors_missing",
        "label": "缺作者文献",
        "count": len(missing) - 0,                        # 原始绝对计数（口径见 criterion）
        "denominator": len(files),
        "unit": "篇",
        "criterion": "papers/*/*/meta.json 的 authors 缺失/空数组/空串；不推断「该不该有作者」",
        "threshold": 0,
        "offenders": sorted(missing)[:20],
        "breakdown": {
            "by_authors_source": by_source,
            "unreadable_meta": bad_json,
            "non_paper_documented": len(non_paper),       # round44 已登记的非论文（非缺陷，但不是 0）
            "actionable": len([d for d in missing if d not in NON_PAPER]),
        },
    }


# =====================================================================================
# 2) lv 旧页
# =====================================================================================


def _ro_conn(db_path: Path) -> sqlite3.Connection:
    if not db_path.is_file():
        raise FileNotFoundError(f"库不存在：{db_path}")
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def metric_lv_stale(db_path: Path, cur_lv: int) -> dict:
    conn = _ro_conn(db_path)
    try:
        rows = conn.execute("SELECT lv, COUNT(*) n FROM page_layout GROUP BY lv ORDER BY lv").fetchall()
        total_rows = conn.execute("SELECT COUNT(*) FROM page_layout").fetchone()[0]
        total_pages = conn.execute(
            "SELECT COUNT(*) FROM (SELECT DISTINCT doc_id, page FROM page_layout)").fetchone()[0]
        stale_pages = conn.execute(
            "SELECT COUNT(*) FROM (SELECT doc_id, page, MAX(COALESCE(lv,0)) m FROM page_layout"
            " GROUP BY doc_id, page HAVING m != ?)", (cur_lv,)).fetchone()[0]
        docs = conn.execute("SELECT COUNT(DISTINCT doc_id) FROM page_layout").fetchone()[0]
    finally:
        conn.close()
    stale_rows = sum(int(r["n"]) for r in rows if int(r["lv"] or 0) != int(cur_lv))
    return {
        "metric": "lv_stale_pages",
        "label": "lv 旧页",
        "count": int(stale_pages),                        # 页口径（同页取 max lv）
        "denominator": int(total_pages),
        "unit": "页",
        "criterion": f"page_layout 行里 lv != 现行 LAYOUT_VERSION({cur_lv})；"
                     f"页口径=同(doc,page)取 max(lv) 后比较；行口径另列",
        "threshold": 0,
        "breakdown": {
            "current_lv": int(cur_lv),
            "by_lv": {str(r["lv"]): int(r["n"]) for r in rows},
            "stale_rows": int(stale_rows),
            "total_rows": int(total_rows),
            "docs_with_layout": int(docs),
        },
        "offenders": [],
    }


# =====================================================================================
# 4) 未译页 / 5) 缺术语页（都走同一遍翻译侧车）
# =====================================================================================


def _target_text(b: dict) -> str:
    return str(b.get("target") or b.get("zh") or b.get("text_zh") or "").strip()


def iter_translation_sidecars(tr_dir: Path) -> list[Path]:
    return sorted(tr_dir.glob("*/p*.json"))


def scan_translations(tr_dir: Path, sig_fn=None) -> dict:
    """一遍扫完两个指标：未译页（T1 口径）+ 缺术语页（round44 reader-terms 口径）。

    `sig_fn(doc_id) -> str`：该篇**当前**术语表指纹（缺术语表返回 ""）。
    默认真实实现（`docterms.sig`），单测可注入。
    """
    files = iter_translation_sidecars(tr_dir)
    untranslated, terms_bad, terms_no_field = [], [], 0
    docs: dict[str, dict] = {}
    bad_json = 0
    for f in files:
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except Exception:                                  # noqa: BLE001
            bad_json += 1
            continue
        doc = str(d.get("doc_id") or f.parent.name.replace("__", "/"))
        page = int(d.get("page") or 0)
        blocks = d.get("blocks") or []
        need = [b for b in blocks if not b.get("skipped")
                and str(b.get("source") or b.get("text") or "").strip()]
        if need and not any(_target_text(b) for b in need):
            untranslated.append({"doc": doc, "page": page, "need": len(need)})
        old_sig = str(d.get("terms_sig") or "")
        docs.setdefault(doc, {"pages": 0, "old_sig": old_sig})
        docs[doc]["pages"] += 1
        if not old_sig:
            terms_no_field += 1
        cur = ""
        if sig_fn is not None:
            try:
                cur = str(sig_fn(doc) or "")
            except Exception:                              # noqa: BLE001
                cur = ""
        # 缺术语页：本篇现在没有术语表（有译文却无术语）→ 每一页都算缺；
        #           或侧车自带 terms_sig 但与当前术语表不一致（术语表重建过 / 老口径）。
        if cur == "" or (old_sig and old_sig != cur):
            terms_bad.append({"doc": doc, "page": page,
                              "sidecar_sig": old_sig[:12], "cur_sig": cur[:12]})
    no_gloss_docs = 0
    if sig_fn is not None:
        for doc in docs:
            try:
                if str(sig_fn(doc) or "") == "":
                    no_gloss_docs += 1
            except Exception:                              # noqa: BLE001
                no_gloss_docs += 1
    return {
        "untranslated": untranslated,
        "terms_bad": terms_bad,
        "terms_no_field": terms_no_field,
        "docs": len(docs),
        "docs_without_glossary": no_gloss_docs,
        "bad_json": bad_json,
        "files": len(files),
    }


def metric_translation(scan: dict) -> dict:
    n = len(scan["untranslated"])
    return {
        "metric": "translation_pages_untranslated",
        "label": "未译页（有侧车但译文全空）",
        "count": n,
        "denominator": scan["files"],
        "unit": "页",
        "criterion": "翻译侧车里有「非 skipped 且有源文本」的块，但所有 target/zh/text_zh 全空"
                     "（qa/tails T1 口径：跳过块与空源块按设计无译文，不计）",
        "threshold": 0,
        "offenders": scan["untranslated"][:20],
        "breakdown": {"docs": scan["docs"], "unreadable_sidecar": scan["bad_json"],
                      "untranslated_ratio": round(n / max(1, scan["files"]), 6)},
    }


def metric_terms(scan: dict) -> dict:
    n = len(scan["terms_bad"])
    return {
        "metric": "terms_missing_pages",
        "label": "有译文缺术语页",
        "count": n,
        "denominator": scan["files"],
        "unit": "页",
        "criterion": "round44_accept.check_terms 口径：本篇无术语表（docterms.sig()==''）→ 每页都算缺；"
                     "或侧车 terms_sig 有值但与当前术语表指纹不一致。老侧车无 terms_sig 字段不单独判缺"
                     "（另列 informational）",
        "threshold": 0,
        "offenders": scan["terms_bad"][:20],
        "breakdown": {
            "docs_with_translation": scan["docs"],
            "docs_without_glossary": scan["docs_without_glossary"],
            "sidecars_without_terms_sig_field": scan["terms_no_field"],
        },
    }


# =====================================================================================
# 3) 图卡侧车失配（两级口径）
# =====================================================================================


def _snap_of(d: dict) -> int:
    try:
        return int(d.get("snap_version") or 0)
    except Exception:                                      # noqa: BLE001
        return 0


def _file_fp(p: Path) -> tuple[int, int]:
    st = p.stat()
    return (int(st.st_mtime_ns), int(st.st_size))


def metric_fig_stale(figs_dir: Path, snap_version: int, *, sample: int = 60,
                     max_seconds: float = 120.0, seed: int = 48,
                     deep: bool = True, fresh_fn=None, settings_factory=None) -> dict:
    files = sorted(figs_dir.glob("*/p*.zh.json"))
    cheap_stale, unreadable = [], 0
    cache: dict[Path, dict] = {}
    for f in files:
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except Exception:                                  # noqa: BLE001
            unreadable += 1
            continue
        cache[f] = d
        if _snap_of(d) != int(snap_version):
            cheap_stale.append(str(f.relative_to(figs_dir)))
    out = {
        "metric": "fig_sidecar_stale",
        "label": "图卡侧车失配",
        "count": len(cheap_stale),                         # 便宜口径（全量）先给绝对数
        "denominator": len(files),
        "unit": "份",
        "criterion": f"① 全量便宜口径：snap_version != figures._SNAP_VERSION({snap_version})；"
                     "② 深口径：figures.sidecar_fresh()（regions_sig + 每区 crop IoU≥0.95 + 块版面）",
        "threshold": 0,
        "offenders": cheap_stale[:20],
        "breakdown": {
            "cheap_snap_version_stale": len(cheap_stale),
            "unreadable_sidecar": unreadable,
            "deep": {"enabled": bool(deep)},
        },
    }
    if not deep:
        out["criterion"] += "；深口径本次 --no-deep 跳过"
        return out
    if not files:
        out["breakdown"]["deep"] = {"enabled": False, "reason": "没有侧车"}
        return out
    rng = random.Random(seed)
    pool = sorted(cache)
    if sample and sample > 0 and sample < len(pool):
        checked = sorted(rng.sample(pool, sample))
        sampled = True
    else:
        checked = pool
        sampled = False
    if settings_factory is None:
        from zjnote.config import load_settings
        settings = load_settings(root=REPO_ROOT)
        from zjnote.reading import figures as _figs
        from zjnote.reading import _writes

        def fresh_fn(d):                                   # type: ignore[assignment]
            return _figs.sidecar_fresh(settings, d.get("doc_id"), int(d.get("page") or 0), d)

        ctx = _writes.readonly
    else:
        settings = None
        ctx = None
    stale, errors, mutated = [], [], []
    before = {f: _file_fp(f) for f in checked}
    t0 = time.time()
    checked_n = 0
    if ctx is not None:
        cm = ctx()
    else:
        import contextlib
        cm = contextlib.nullcontext()
    with cm:
        for f in checked:
            if time.time() - t0 > float(max_seconds):
                break
            checked_n += 1
            d = cache[f]
            try:
                ok = fresh_fn(d)                           # type: ignore[misc]
            except Exception as e:                         # noqa: BLE001
                errors.append({"file": str(f.relative_to(figs_dir)),
                               "error": f"{type(e).__name__}: {str(e)[:120]}"})
                continue
            if ok is not True:
                stale.append(str(f.relative_to(figs_dir)))
    elapsed = time.time() - t0
    for f, fp in before.items():
        try:
            if _file_fp(f) != fp:
                mutated.append(str(f.relative_to(figs_dir)))
        except Exception:                                  # noqa: BLE001
            mutated.append(str(f.relative_to(figs_dir)))
    rate = (len(stale) / checked_n) if checked_n else 0.0
    out["count"] = len(stale)                              # 实测失配数（样本内绝对计数）
    out["breakdown"]["deep"] = {
        "enabled": True, "checked": checked_n, "sampled": sampled,
        "sample_requested": sample, "seed": seed,
        "stale_in_sample": len(stale), "stale_ratio": round(rate, 4),
        "estimated_total": int(round(rate * len(files))) if sampled else len(stale),
        "errors": errors[:10], "elapsed_s": round(elapsed, 2),
        "incomplete": checked_n < len(checked),
        "mutated_files": mutated,
    }
    out["offenders"] = stale[:20] or cheap_stale[:20]
    out["count_basis"] = ("sampled" if sampled else "full")
    return out


# =====================================================================================
# 允许清单 / 汇总
# =====================================================================================


def load_allowlist(path: Path) -> tuple[list[dict], list[str]]:
    if not path.is_file():
        return [], []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception as e:                                 # noqa: BLE001
        return [], [f"{path} 解析失败：{e}"]
    items = raw.get("items") if isinstance(raw, dict) else raw
    if not isinstance(items, list):
        return [], [f"{path} 结构非法：应为 {{'items': [...]}}"]
    good, errs = [], []
    for i, it in enumerate(items):
        if not isinstance(it, dict) or not it.get("metric"):
            errs.append(f"{path} items[{i}] 缺 metric")
            continue
        if not str(it.get("key") or "").strip():
            errs.append(f"{path} items[{i}]（{it.get('metric')}）缺 key"
                        f"（空 key 会无条件抵扣计数，禁止）")
            continue
        if not str(it.get("reason") or "").strip() or len(str(it.get("reason") or "")) < 12:
            errs.append(f"{path} items[{i}]（{it.get('metric')}）缺可读理由（≥12 字）")
            continue
        if not it.get("approved_at"):
            errs.append(f"{path} items[{i}]（{it.get('metric')}）缺 approved_at")
            continue
        good.append(it)
    return good, errs


def _allow_key(metric: str, off: dict | str) -> str:
    if isinstance(off, str):
        return off
    if metric == "authors_missing":
        return str(off)
    if metric == "terms_missing_pages":
        return f'{off.get("doc")}#{off.get("page")}'
    if metric == "translation_pages_untranslated":
        return f'{off.get("doc")}#{off.get("page")}'
    if metric == "fig_sidecar_stale":
        return str(off.get("doc"))
    return str(off)


def apply_allowlist(res: dict, allow: list[dict]) -> dict:
    """按 metric/offenders 粒度扣减；`kv` 条目也可按 doc_id 扣（lv 用 doc）。"""
    by_metric: dict[str, list[dict]] = {}
    for it in allow:
        by_metric.setdefault(str(it["metric"]), []).append(it)
    for m in res["metrics"]:
        items = by_metric.get(m["metric"], [])
        matched = 0
        for it in items:
            key = str(it.get("key") or "")
            if any(_allow_key(m["metric"], o) == key for o in (m.get("offenders") or [])):
                matched += 1
        m["allowlisted"] = matched
        m["count_allowed"] = max(0, int(m["count"]) - matched)
        m["allowed_entries"] = [i.get("key") for i in items]
    return res


def build_report(metrics: list[dict], allow: list[dict], *, errors=None) -> dict:
    res = {"gate": "G-TAIL", "generated_at": date.today().isoformat(),
           "threshold": 0, "metrics": metrics, "errors": errors or []}
    apply_allowlist(res, allow)
    failing = [m["metric"] for m in metrics if int(m["count_allowed"]) > 0]
    res["failing"] = failing
    res["verdict"] = "FAIL" if (failing or res["errors"]) else "PASS"
    res["exit"] = 0 if res["verdict"] == "PASS" else 1
    return res


# =====================================================================================
# 主流程
# =====================================================================================


def collect(args) -> dict:
    root = Path(args.root).resolve()
    data_dir = Path(args.data_dir).resolve() if args.data_dir else root / "data"
    papers = Path(args.papers).resolve() if args.papers else root / "papers"
    db = Path(args.db).resolve() if args.db else data_dir / "index.sqlite"
    figures = Path(args.figures).resolve() if args.figures else data_dir / "figures"
    translations = (Path(args.translations).resolve() if args.translations
                    else data_dir / "translations")
    want = [m.strip() for m in str(args.metrics).split(",") if m.strip()]
    unknown = [m for m in want if m not in METRICS]
    if unknown:
        raise SystemExit(f"未知 metric：{unknown}；可选 {list(METRICS)}")

    cur_lv = args.layout_version
    snap = args.snap_version
    if cur_lv is None or snap is None:
        from zjnote.rag.index import LAYOUT_VERSION
        from zjnote.reading.figures import _SNAP_VERSION
        cur_lv = LAYOUT_VERSION if cur_lv is None else cur_lv
        snap = _SNAP_VERSION if snap is None else snap

    metrics: list[dict] = []
    if "authors_missing" in want:
        metrics.append(metric_authors_missing(papers))
    if "lv_stale_pages" in want:
        metrics.append(metric_lv_stale(db, int(cur_lv)))
    if "translation_pages_untranslated" in want or "terms_missing_pages" in want:
        sig_fn = None
        if "terms_missing_pages" in want:
            from zjnote.config import load_settings
            from zjnote.reading import docterms
            s = load_settings(root=root)
            _cache: dict[str, str] = {}

            def sig_fn(doc: str) -> str:                   # noqa: F811
                if doc not in _cache:
                    _cache[doc] = str(docterms.sig(s, doc) or "")
                return _cache[doc]
        scan = scan_translations(translations, sig_fn=sig_fn)
        if "translation_pages_untranslated" in want:
            metrics.append(metric_translation(scan))
        if "terms_missing_pages" in want:
            metrics.append(metric_terms(scan))
    if "fig_sidecar_stale" in want:
        metrics.append(metric_fig_stale(
            figures, int(snap), sample=int(args.sample), max_seconds=float(args.max_seconds),
            seed=int(args.seed), deep=not args.no_deep))
    return {"metrics": metrics}


def render_human(res: dict, top: int) -> str:
    lines = [f"# G-TAIL 尾巴绝对计数 · {res['verdict']}", "",
             "| 尾巴 | 计数 | 允许 | 分母 | 单位 | 阈值 | 口径 / 备注 |",
             "|---|---|---|---|---|---|---|"]
    for m in res["metrics"]:
        note = m["criterion"]
        bd = m.get("breakdown") or {}
        deep = bd.get("deep") or {}
        if deep.get("enabled"):
            note += (f'；深扫 {deep["checked"]}/{m["denominator"]}（sampled={deep["sampled"]}，'
                     f'{deep["elapsed_s"]}s，样本失配 {deep["stale_in_sample"]}，'
                     f'外推≈{deep["estimated_total"]}）')
            if deep.get("incomplete"):
                note += " ⚠未扫完（--max-seconds）"
            if deep.get("errors"):
                note += f'；深扫错误 {len(deep["errors"])}'
            if deep.get("mutated_files"):
                note += f'；⚠被测代码改动了 {len(deep["mutated_files"])} 个侧车'
        if m["metric"] == "lv_stale_pages":
            note += f'；lv 分布 {bd.get("by_lv")}'
        if m["metric"] == "authors_missing":
            note += (f'；非论文(已登记) {bd["non_paper_documented"]}，'
                     f'真待回填 {bd["actionable"]}')
        flag = "❌" if int(m["count_allowed"]) > 0 else "✅"
        lines.append(f'| {flag} `{m["metric"]}` {m["label"]} | {m["count"]} | '
                     f'{m.get("allowlisted", 0)} | {m["denominator"]} | {m["unit"]} | '
                     f'{m["threshold"]} | {note} |')
    lines.append("")
    for m in res["metrics"]:
        offs = m.get("offenders") or []
        if offs and int(m["count_allowed"]) > 0:
            lines.append(f'### {m["metric"]} 前 {min(top, len(offs))} 条')
            for o in offs[:top]:
                lines.append(f'- `{json.dumps(o, ensure_ascii=False)[:160]}`')
            lines.append("")
    if res["errors"]:
        lines.append("## 门禁自身错误")
        for e in res["errors"]:
            lines.append(f"- {e}")
    lines.append(f'exit={res["exit"]}（阈值全 0；P1-10 归零前本门就是要红）')
    return "\n".join(lines)


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="G-TAIL：全库尾巴绝对计数（只读，阈值 0）")
    ap.add_argument("--root", default=str(REPO_ROOT), help="库根（默认脚本上一级）")
    ap.add_argument("--data-dir", default=None, help="data 目录（默认 <root>/data）")
    ap.add_argument("--papers", default=None, help="papers 目录（默认 <root>/papers）")
    ap.add_argument("--db", default=None, help="sqlite（默认 <data>/index.sqlite）")
    ap.add_argument("--figures", default=None, help="图侧车目录（默认 <data>/figures）")
    ap.add_argument("--translations", default=None,
                    help="译文侧车目录（默认 <data>/translations）")
    ap.add_argument("--metrics", default=",".join(METRICS),
                    help="只跑指定 metric（逗号分隔）")
    ap.add_argument("--sample", "--limit", dest="sample", type=int, default=60,
                    help="图侧车深扫抽样条数（0=全量；默认 60；--limit 为同义别名）")
    ap.add_argument("--max-seconds", type=float, default=120.0,
                    help="深扫时间预算（秒，默认 120；超时按已扫样本外推并标 incomplete）")
    ap.add_argument("--seed", type=int, default=48, help="抽样种子（可复现）")
    ap.add_argument("--no-deep", action="store_true", help="跳过图侧车深扫（便宜口径，秒级）")
    ap.add_argument("--layout-version", type=int, default=None, help="覆盖 LAYOUT_VERSION（排障用）")
    ap.add_argument("--snap-version", type=int, default=None, help="覆盖 figures._SNAP_VERSION")
    ap.add_argument("--allowlist", default=str(ALLOWLIST), help="允许清单 JSON")
    ap.add_argument("--json", nargs="?", const="-", default=None, metavar="PATH",
                    help="输出机读 JSON（不给值或 - = stdout）")
    ap.add_argument("--top", type=int, default=8, help="人读摘要 offenders 条数")
    args = ap.parse_args(argv)

    allow, allow_errs = load_allowlist(Path(args.allowlist).resolve())
    errors = list(allow_errs)
    try:
        collected = collect(args)
    except SystemExit:
        raise
    except Exception as e:                                 # noqa: BLE001
        errors.append(f"量测失败：{type(e).__name__}: {e}")
        collected = {"metrics": []}
    res = build_report(collected["metrics"], allow, errors=errors)

    if args.json:
        payload = json.dumps(res, ensure_ascii=False, indent=1)
        if args.json == "-":
            print(payload)
        else:
            p = Path(args.json)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(payload + "\n", encoding="utf-8")
            print(f"[ok] JSON → {p}", file=sys.stderr)
    if not args.json or args.json != "-":
        print(render_human(res, args.top))
    if errors:
        return 2
    return res["exit"]


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
