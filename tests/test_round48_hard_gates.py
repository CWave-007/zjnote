"""第四十八轮 P1-11a：两条硬门脚本的**判据单测**（G-NOSILENT / G-TAIL）。

只测**判据本身**（AST 命中 / 白名单 / 基线棘轮 / 绝对计数 / 阈值 0），全部离线：
临时目录 + 临时 sqlite，不碰用户真库（会话级护栏 `_guard_real_library` 照常生效）。

被测文件（`scripts/r48_*.py` 不是包，按路径 import）：
  · `scripts/r48_silent_audit.py` —— G-NOSILENT；
  · `scripts/r48_tails_audit.py`   —— G-TAIL。
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import sqlite3
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def _load(module_name: str, rel: str):
    spec = importlib.util.spec_from_file_location(module_name, REPO / rel)
    assert spec and spec.loader, rel
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


silent = _load("r48_silent_audit", "scripts/r48_silent_audit.py")
tails = _load("r48_tails_audit", "scripts/r48_tails_audit.py")


# =====================================================================================
# G-NOSILENT：AST 正/反例
# =====================================================================================

_BAD = '''
def only_pass():
    try:
        a = 1
    except Exception:
        pass


def only_continue():
    for i in range(3):
        try:
            b = i
        except ValueError:
            continue


def returns_none():
    try:
        c = 1
    except Exception:
        return None


def returns_empty():
    try:
        d = 1
    except OSError:
        return []


def inline_pass():
    try:
        e = 1
    except Exception: pass


def pass_then_continue():
    for i in range(2):
        try:
            f = i
        except Exception:
            pass
        continue
'''

_GOOD = '''
import logging

log = logging.getLogger(__name__)


def logged():
    try:
        a = 1
    except Exception as e:
        log.warning("坏了：%s", e)


def re_raised():
    try:
        b = 1
    except Exception:
        raise


def failure_reported():
    try:
        c = 1
    except Exception as e:
        report_failure("page_truth", e)


def collected():
    errs = []
    try:
        d = 1
    except Exception as e:
        errs.append(str(e))
    return errs


def returned_default():
    try:
        e = 1
    except Exception:
        return {"ok": False}
'''

_WRITE_PATH = '''
def save_refbib(p, text):
    try:
        p.write_text(text, encoding="utf-8")
    except OSError:
        pass
'''


def _mk(root: Path, rel: str, code: str) -> Path:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(code, encoding="utf-8")
    return p


def _scan_tmp(tmp_path: Path, code: str) -> list[dict]:
    _mk(tmp_path, "zjnote/reading/mod.py", code)
    findings, errors, n = silent.scan_paths([tmp_path / "zjnote"], tmp_path)
    assert not errors, errors
    assert n == 1
    return findings


def test_bad_codes_all_detected(tmp_path):
    """四类静默形态 + 单行 `except: pass` + pass 后接 continue 全部命中。"""
    findings = _scan_tmp(tmp_path, _BAD)
    by_func = {(f["func"], f["kind"]) for f in findings}
    assert ("only_pass", "pass") in by_func
    assert ("only_continue", "continue") in by_func
    assert ("returns_none", "return_none") in by_func
    assert ("returns_empty", "return_empty") in by_func
    assert ("inline_pass", "pass") in by_func
    inline = [f for f in findings if f["func"] == "inline_pass"][0]
    assert inline["inline"] is True, "单行 `except: pass` 必须被标成 inline"
    ptc = [f for f in findings if f["func"] == "pass_then_continue"][0]
    assert ptc["pass_then_continue"] is True, "空 except 后接 continue 必须标记"


def test_good_codes_not_flagged(tmp_path):
    """有任何上报动作（log/report_failure/raise/errors.append）或返回非空值 → 不算静默。"""
    findings = _scan_tmp(tmp_path, _GOOD)
    assert findings == [], [(f["func"], f["kind"]) for f in findings]


def test_write_path_is_high_severity(tmp_path):
    """try 体里落盘 + handler 静默 ⇒ severity=high（A-01/B 家族同构点）。"""
    findings = _scan_tmp(tmp_path, _WRITE_PATH)
    assert len(findings) == 1
    f = findings[0]
    assert f["severity"] == "high"
    assert "write_text" in f["try_writes"]
    assert f["data_path"] is True, "zjnote/reading/ 属数据面"


def test_allowlist_entries_require_reason_and_date(tmp_path):
    """白名单条目缺理由/缺批准日期 ⇒ 条目本身是错误（不许糊过去）。"""
    p = tmp_path / "allow.json"
    p.write_text(json.dumps({"items": [{"file": "x.py", "func": "f", "kind": "pass"}]}),
                 encoding="utf-8")
    entries, errs = silent.load_allowlist(p)
    assert entries == [] and errs, "缺 reason/approved_at 必须报错"

    p.write_text(json.dumps({"items": [{
        "file": "x.py", "func": "f", "kind": "pass",
        "reason": "纯诊断文件写失败，不影响用户可见结果", "approved_at": "2026-12-07"}]}),
        encoding="utf-8")
    entries, errs = silent.load_allowlist(p)
    assert len(entries) == 1 and not errs


def test_baseline_ratchet_blocks_new_silent_failures(tmp_path, monkeypatch):
    """基线内 = 存量放行；基线外新增 = violation（"静默失败不许新增"）。"""
    monkeypatch.setattr(silent, "MUST_FIX", [])            # 本测只验棘轮
    _mk(tmp_path, "zjnote/reading/mod.py", "def old():\n    try:\n        a=1\n"
                                           "    except Exception:\n        pass\n")
    _, _, _ = silent.scan_paths([tmp_path / "zjnote"], tmp_path)
    findings, _errs, _n = silent.scan_paths([tmp_path / "zjnote"], tmp_path)
    baseline = tmp_path / "base.json"
    silent.write_baseline(baseline, findings)
    allow = tmp_path / "allow.json"
    allow.write_text(json.dumps({"items": []}), encoding="utf-8")

    def _run():
        return silent.run(argparse.Namespace(
            root=str(tmp_path), paths=["zjnote"], allowlist=str(allow),
            baseline=str(baseline), strict=False))

    res = _run()
    assert res["violations"] == [], res["violations"]
    assert res["verdict"] == "PASS" and res["exit"] == 0

    with open(tmp_path / "zjnote" / "reading" / "mod.py", "a", encoding="utf-8") as fh:
        fh.write("\n\ndef new_one():\n    try:\n        b=1\n    except Exception:\n        pass\n")
    res = _run()
    assert res["verdict"] == "FAIL" and res["exit"] == 1
    new = [v for v in res["violations"] if v.get("func") == "new_one"]
    assert new and new[0]["why"] in ("new", "no-baseline")


def test_must_fix_cannot_be_allowlisted(tmp_path, monkeypatch):
    """「必须修」类别即使进了白名单也照样进 violations（白名单不能洗白必须修项）。"""
    monkeypatch.setattr(silent, "MUST_FIX", [{
        "id": "TEST-A", "file": "zjnote/reading/mod.py", "symbol": "old",
        "kind": "pass", "class": "silent", "check": "test", "what": "假的必须修项"}])
    monkeypatch.setattr(silent, "_CHECKERS", {"test": lambda: (False, "仍未修")})
    _mk(tmp_path, "zjnote/reading/mod.py", "def old():\n    try:\n        a=1\n"
                                           "    except Exception:\n        pass\n")
    findings, _e, _n = silent.scan_paths([tmp_path / "zjnote"], tmp_path)
    baseline = tmp_path / "base.json"
    silent.write_baseline(baseline, findings)
    allow = tmp_path / "allow.json"
    allow.write_text(json.dumps({"items": [{
        "file": "zjnote/reading/mod.py", "func": "old", "kind": "pass",
        "reason": "试图把必须修项塞进白名单", "approved_at": "2026-12-07"}]}),
        encoding="utf-8")
    res = silent.run(argparse.Namespace(root=str(tmp_path), paths=["zjnote"],
                                        allowlist=str(allow), baseline=str(baseline),
                                        strict=False))
    why = [v["why"] for v in res["violations"]]
    assert "must_fix" in why, res["violations"]
    assert res["must_fix"][0]["status"] == "outstanding"


def test_strict_mode_flags_legacy_findings(tmp_path, monkeypatch):
    """--strict：存量也算红（P1-10 基线归零后的 CI 目标态）。"""
    monkeypatch.setattr(silent, "MUST_FIX", [])
    _mk(tmp_path, "zjnote/reading/mod.py", "def old():\n    try:\n        a=1\n"
                                           "    except Exception:\n        pass\n")
    findings, _e, _n = silent.scan_paths([tmp_path / "zjnote"], tmp_path)
    baseline = tmp_path / "base.json"
    silent.write_baseline(baseline, findings)
    allow = tmp_path / "allow.json"
    allow.write_text(json.dumps({"items": []}), encoding="utf-8")
    ns = argparse.Namespace(root=str(tmp_path), paths=["zjnote"], allowlist=str(allow),
                            baseline=str(baseline), strict=True)
    res = silent.run(ns)
    assert res["verdict"] == "FAIL" and len(res["violations"]) == 1


def test_real_repo_scan_is_clean_of_errors():
    """对真仓跑一遍 AST：不许有语法错误/读不到文件（门禁自身不能坏）。"""
    findings, errors, _n = silent.scan_paths([REPO / "zjnote"], REPO)
    assert not errors, errors
    assert findings, "真仓不可能 0 命中（历史 `except: pass` 存量）"


# =====================================================================================
# G-TAIL：五项绝对计数
# =====================================================================================


def test_authors_missing_counts(tmp_path):
    papers = tmp_path / "papers"
    _mk(papers, "d1/paper-a/meta.json", json.dumps({"id": "paper-a", "title": "A"}))
    _mk(papers, "d1/paper-b/meta.json",
        json.dumps({"id": "paper-b", "title": "B", "authors": []}))
    _mk(papers, "d2/paper-c/meta.json",
        json.dumps({"id": "paper-c", "authors": ["X", "Y"]}))
    _mk(papers, "unclassified/icc2027-cfp/meta.json",
        json.dumps({"id": "icc2027-cfp", "authors": []}))
    m = tails.metric_authors_missing(papers)
    assert m["denominator"] == 4
    assert m["count"] == 3, m
    assert m["breakdown"]["actionable"] == 2, "已登记非论文（unclassified/icc2027-cfp）不算待回填"
    assert m["breakdown"]["non_paper_documented"] == 1


def test_lv_stale_counts(tmp_path):
    db = tmp_path / "index.sqlite"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE page_layout (doc_id TEXT, page INTEGER, lv INTEGER)")
    con.executemany("INSERT INTO page_layout VALUES (?,?,?)", [
        ("d/1", 1, 26), ("d/1", 2, 25),           # 第 2 页旧口径
        ("d/2", 1, 26), ("d/2", 1, 26),           # 同页两行，都是 26
        ("d/2", 3, 24),                            # 旧口径
    ])
    con.commit()
    con.close()
    before = (db.stat().st_mtime_ns, db.stat().st_size)
    m = tails.metric_lv_stale(db, 26)
    after = (db.stat().st_mtime_ns, db.stat().st_size)
    assert before == after, "只读量测不许改库文件"
    assert m["count"] == 2, m                 # 页口径：d/1#2 与 d/2#3
    assert m["denominator"] == 4              # 4 个不同页
    assert m["breakdown"]["stale_rows"] == 2
    assert m["breakdown"]["total_rows"] == 5


def test_translation_untranslated_and_terms(tmp_path):
    tr = tmp_path / "translations"
    _mk(tr, "d__1/p1.json", json.dumps({
        "doc_id": "d/1", "page": 1, "terms_sig": "SIG",
        "blocks": [{"source": "hello", "target": ""}]}))          # 未译
    _mk(tr, "d__1/p2.json", json.dumps({
        "doc_id": "d/1", "page": 2, "terms_sig": "SIG",
        "blocks": [{"source": "hi", "target": "你好"}]}))          # 正常
    _mk(tr, "d__1/p3.json", json.dumps({
        "doc_id": "d/1", "page": 3, "terms_sig": "SIG",
        "blocks": [{"source": "table", "target": "", "skipped": True}]}))  # 跳过块不算未译
    _mk(tr, "d__2/p1.json", json.dumps({
        "doc_id": "d/2", "page": 1, "terms_sig": "OLD",
        "blocks": [{"source": "x", "target": "某"}]}))            # 术语签名过期
    _mk(tr, "d__3/p1.json", json.dumps({
        "doc_id": "d/3", "page": 1,
        "blocks": [{"source": "y", "target": "某"}]}))            # 无术语表

    sig = {"d/1": "SIG", "d/2": "NEW", "d/3": ""}.get
    scan = tails.scan_translations(tr, sig_fn=lambda d: sig(d) or "")

    m_un = tails.metric_translation(scan)
    assert m_un["count"] == 1, m_un                # 只有 d/1 p1
    assert m_un["denominator"] == 5
    assert m_un["breakdown"]["docs"] == 3

    m_tm = tails.metric_terms(scan)
    # d/2 p1 签名不一致（1 页）+ d/3 无术语表（其 1 页）= 2
    assert m_tm["count"] == 2, m_tm
    assert m_tm["breakdown"]["docs_without_glossary"] == 1


def test_fig_sidecar_stale_cheap_and_deep(tmp_path):
    figs = tmp_path / "figures"
    _mk(figs, "d__1/p1.zh.json", json.dumps({"doc_id": "d/1", "page": 1, "snap_version": 21}))
    _mk(figs, "d__1/p2.zh.json", json.dumps({"doc_id": "d/1", "page": 2, "snap_version": 20}))
    # 便宜口径：全量 snap_version 判定
    m = tails.metric_fig_stale(figs, 21, deep=False)
    assert m["denominator"] == 2
    assert m["count"] == 1 and m["offenders"] == ["d__1/p2.zh.json"]
    # 深口径：注入 fresh_fn（p2 失配），不碰真库/真 PDF
    m2 = tails.metric_fig_stale(figs, 21, sample=0, max_seconds=5, deep=True,
                                fresh_fn=lambda d: d["page"] != 2,
                                settings_factory=lambda: None)
    assert m2["count"] == 1, m2
    d = m2["breakdown"]["deep"]
    assert d["checked"] == 2 and d["sampled"] is False and d["mutated_files"] == []


def test_gate_threshold_zero_and_allowlist(tmp_path):
    metrics = [
        {"metric": "authors_missing", "label": "x", "count": 2, "denominator": 10,
         "unit": "篇", "criterion": "c", "threshold": 0, "offenders": ["a/1", "a/2"]},
        {"metric": "lv_stale_pages", "label": "y", "count": 0, "denominator": 10,
         "unit": "页", "criterion": "c", "threshold": 0, "offenders": []},
    ]
    res = tails.build_report(metrics, [])
    assert res["verdict"] == "FAIL" and res["exit"] == 1
    assert res["failing"] == ["authors_missing"]

    allow = [
        {"metric": "authors_missing", "key": "a/1", "reason": "已登记的非论文（CFP），无作者可抽",
         "approved_at": "2026-12-07"},
        {"metric": "authors_missing", "key": "a/2", "reason": "扫描件无文本层，无作者可抽，已人工确认",
         "approved_at": "2026-12-07"},
    ]
    res2 = tails.build_report(metrics, allow)
    assert res2["verdict"] == "PASS" and res2["exit"] == 0, res2
    assert res2["metrics"][0]["count_allowed"] == 0


def test_tail_allowlist_requires_reason(tmp_path):
    p = tmp_path / "tail-allow.json"
    p.write_text(json.dumps({"items": [{"metric": "authors_missing", "key": "a/1"}]}),
                 encoding="utf-8")
    entries, errs = tails.load_allowlist(p)
    assert entries == [] and errs
    p.write_text(json.dumps({"items": [{"metric": "authors_missing", "key": "a/1",
                                        "reason": "已登记的非论文（会议 CFP），无作者可抽",
                                        "approved_at": "2026-12-07"}]}), encoding="utf-8")
    entries, errs = tails.load_allowlist(p)
    assert len(entries) == 1 and not errs


def test_metric_names_match_task_spec():
    """五项 metric 名称就是任务书里的名字（不许改名漂移）。"""
    assert tails.METRICS == ("authors_missing", "lv_stale_pages", "fig_sidecar_stale",
                             "translation_pages_untranslated", "terms_missing_pages")
