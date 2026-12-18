"""gold 门：**评估冻结基线**，不重生成（R50-B4-09，修"假绿"）。

修的是什么
----------
旧 `qa gold` 只调 `goldgen.build_all()`：用当前库重新生成 `zjnote/gold/*.json`（git 跟踪的
冻结基线）再打印"成功"。等于"用当前库出题、再自己答"，门必绿；而且跑一次门就把冻结基线
改写（工作树变脏）——门禁自己破坏了它要守护的基线。

现在的口径（本模块）
--------------------
`evaluate(settings)` 对**磁盘上冻结的** 4 套 gold 打分，全程**只读**、**不调 LLM**：
  · retrieval（50 例）：冻结 query → `retrieve.search(limit=5)`，命中 `expect_doc` 记 pass，
    给出 hit@5 / MRR，逐例失败明细（含检索降级原因）；整体有秒级预算，冷缓存先 warmup；
  · grounding（25 例）：确定性规则 —— 归一化后 `claim` 是否为 `evidence` 的子串
    （support 例应命中、unsupported 例应不命中），算出 accuracy / recall / FP 率；
  · translate（30 例）：结构断言（字段齐全、source 非空、target 必须留空、char 区间合理、
    doc_id 在真库 documents 表可追溯），**不重生成、不现场翻译**；
  · survey（3 类）：结构断言（3 例、5 个 rubric 维度、pass_score 不被下调、slug 在真库话题树可追溯）。

返回 `{ok, metrics, failures, baseline, gold_dir, elapsed_s}`；**ok 才 pass**。
另外在评估前后对冻结文件拍 sha256：若评估期间基线被改动，直接判红（`baseline_mutated`）——
"跑门不改基线"由评估器自己证明，不靠调用方自觉。
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
from pathlib import Path
from typing import Callable

from zjnote.config import Settings

# 冻结基线目录（与 goldgen.GOLD_DIR 同一处；goldgen 是"生成器"，本模块是"评委"）。
GOLD_DIR = Path(__file__).resolve().parent.parent.parent / "zjnote" / "gold"
GOLD_NAMES = ("retrieval", "grounding", "translate", "survey")

# --- retrieval 门槛 ---------------------------------------------------------
# 冻结基线 50 例（title 型反查标题、summary 型反查 TL;DR 首句）。
RETRIEVAL_CASES = 50
RETRIEVAL_K = 5
# hit@5 门槛（**实测后定**：2026-12-09 真库首跑 hit@5 = 1.00 = 50/50，title 25/25、
#   summary 25/25，见 `.work/r50/gold-eval.md`）。取 0.90 = 45/50：
#   · 不降门槛：旧 retrieval 门是 recall@10 ≥ 0.90，而 hit@5 ≤ hit@10，同一 0.90 在更严的
#     k=5 口径下等价或更严；任务书下限 0.80 只是"至少"，实测 1.00 后没有理由停在 0.80；
#   · 留 5 例（10pp）余量容忍语料演进造成的排序抖动与 9p 冷读；低于 0.90 说明检索实质性退化。
HIT_AT_5_MIN = 0.90
# 整体预算（秒）：50 例在真实 NTFS/9p 库上单例可到 ~30s（冷读 chunks_fts_data ~800MB）。
# 超预算不静默跳过样本（那会造出新的假绿），而是**判红**并提示热缓存重跑。
RETRIEVAL_BUDGET_S = 900.0
# 检索已降级（FTS 失同步/超预算）的样例即使命中也不可信：照实记进失败明细的 degraded 字段。

# --- grounding 门槛（确定性规则，与旧 judge.grounding_eval 同口径不放松）---
GROUNDING_CASES = 25
GROUNDING_ACC_MIN = 0.85          # 准确率
GROUNDING_RECALL_MIN = 0.90       # support 例召回（漏判"有据"就是放过幻觉）
GROUNDING_FP_RATE_MAX = 0.10      # unsupported 例误判率（负例是门禁的牙齿）

# --- translate / survey 结构门槛 -------------------------------------------
TRANSLATE_CASES = 30
TRANSLATE_REQUIRED = ("id", "doc_id", "page", "char_start", "char_end", "source", "target")
SURVEY_CASES = 3
SURVEY_DIMENSIONS = ["evidence_alignment", "no_outside_knowledge", "structure",
                     "terminology", "no_fluff"]
SURVEY_PASS_SCORE_MIN = 4.0       # 结构与口径只能收紧：基线里的 rubric 门槛不得被下调

_WS = re.compile(r"\s+")


# ---------------------------------------------------------------------------
# 冻结基线读取 / 指纹
# ---------------------------------------------------------------------------

def gold_path(name: str, gold_dir: Path | str | None = None) -> Path:
    return Path(gold_dir or GOLD_DIR) / f"{name}.json"


def load(name: str, gold_dir: Path | str | None = None) -> dict:
    """只读加载冻结基线（缺文件直接抛：没有基线就没有可评估的对象）。"""
    p = gold_path(name, gold_dir)
    if not p.exists():
        raise FileNotFoundError(f"gold 基线不存在: {p}（评估模式不生成；确需重建走 qa gold --build）")
    return json.loads(p.read_text(encoding="utf-8"))


def baseline_fingerprints(gold_dir: Path | str | None = None) -> dict:
    """冻结基线指纹：{name: {sha256, bytes}}；缺失记为 None（不静默补）。"""
    out: dict = {}
    for name in GOLD_NAMES:
        p = gold_path(name, gold_dir)
        if not p.is_file():
            out[name] = {"sha256": None, "bytes": 0, "missing": True}
            continue
        b = p.read_bytes()
        out[name] = {"sha256": hashlib.sha256(b).hexdigest(), "bytes": len(b)}
    return out


def _norm(text: str) -> str:
    return _WS.sub(" ", text or "").strip()


def _readonly_conn(settings: Settings) -> tuple[sqlite3.Connection | None, str]:
    """只读连接（`mode=ro`）。返回（连接, 说明）：拿不到连接时**必须带原因**——

    调用方据此把"未验证"写进 metrics/failures，而不是静默当成通过（G-NOSILENT 口径）。
    """
    db = Path(settings.db_path)
    if not db.is_file():
        return None, f"缺真库 {db}：来源追溯未验证（只读检查跳过，不伪造通过）"
    try:
        conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=5.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=5000")
        return conn, ""
    except Exception as e:                                   # noqa: BLE001
        return None, f"真库只读连接失败：{type(e).__name__}: {e}（来源追溯未验证）"


def _doc_ids_in_db(settings: Settings, ids: set[str]) -> tuple[set[str] | None, str]:
    """返回（真库 documents 表里存在的 doc_id 集合, 错误说明）。None = 无法验证。"""
    if not ids:
        return set(), ""
    conn, why = _readonly_conn(settings)
    if conn is None:
        return None, why
    try:
        rows = conn.execute(
            "SELECT doc_id FROM documents WHERE doc_id IN (%s)"
            % ",".join("?" * len(ids)), tuple(sorted(ids))).fetchall()
        return {r["doc_id"] for r in rows}, ""
    except Exception as e:                                   # noqa: BLE001
        return None, f"真库查询失败：{type(e).__name__}: {e}"
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 1) retrieval
# ---------------------------------------------------------------------------

def eval_retrieval(settings: Settings, *, gold_dir: Path | str | None = None,
                   k: int = RETRIEVAL_K, budget_s: float | None = None,
                   progress: Callable[[str], None] | None = None) -> dict:
    from zjnote.rag import retrieve

    gold = load("retrieval", gold_dir)
    cases = list(gold.get("cases") or [])
    budget = RETRIEVAL_BUDGET_S if budget_s is None else float(budget_s)
    failures: list[dict] = []

    # 结构断言：冻结基线本身不能被悄悄缩水（少一条 = 门变松）。
    if len(cases) < RETRIEVAL_CASES:
        failures.append({"kind": "baseline_shrunk", "cases": len(cases),
                         "expect": f">= {RETRIEVAL_CASES}"})
    for c in cases:
        miss = [f for f in ("id", "kind", "query", "expect_doc") if not c.get(f)]
        if miss:
            failures.append({"kind": "case_malformed", "id": c.get("id"), "missing": miss})
        elif c.get("kind") not in ("title", "summary"):
            failures.append({"kind": "case_kind_unknown", "id": c.get("id"),
                             "kind": c.get("kind")})
    structural_ids = {f.get("id") for f in failures}

    # 基线完整性：expect_doc 必须仍在真库 documents 表 —— "把 expect_doc 改坏/改成不存在的
    # id"是负例必红的确定性依据（否则单例坏掉只让 hit@5 掉 2pp，仍高于 0.80，会漏检）。
    # 真库不可读时只记录"未验证"（None），不伪造通过、也不误报。
    expect_ids = {c["expect_doc"] for c in cases if c.get("expect_doc")}
    present, db_note = _doc_ids_in_db(settings, expect_ids)
    untraceable = sorted(expect_ids - present) if present is not None else []
    for did in untraceable:
        failures.append({"kind": "expect_doc_not_traceable", "doc_id": did,
                         "hint": "expect_doc 不在真库 documents 表：基线被改坏（或语料已删）"
                                 " —— 需 `qa gold --build --reason` 受控重建"})

    # 冷缓存预热（只读；真库 chunks_fts_data ~800MB，9p 冷读首查可 25–90s）。
    t_warm = time.time()
    warm: dict = {}
    try:
        warm = dict(retrieve.warmup(settings) or {})
    except Exception as e:                                   # noqa: BLE001
        warm = {"ok": False, "error": f"{type(e).__name__}: {e}"}
    if progress:
        progress(f"retrieval: warmup {warm.get('elapsed_ms', '?')}ms "
                 f"({round(time.time() - t_warm, 1)}s)")

    t0 = time.time()
    hits = 0
    mrr = 0.0
    ran = 0
    slowest: list[dict] = []
    for i, c in enumerate(cases):
        if c.get("id") in structural_ids:
            continue
        if budget > 0 and (time.time() - t0) > budget:
            break
        diag: dict = {}
        t_case = time.time()
        try:
            res = retrieve.search(settings, c["query"], limit=k, diag=diag)
        except Exception as e:                               # noqa: BLE001
            failures.append({"kind": "search_error", "id": c["id"],
                             "error": f"{type(e).__name__}: {e}"})
            ran += 1
            continue
        ids = [r.get("doc_id") for r in res]
        ran += 1
        slowest.append({"id": c["id"], "s": round(time.time() - t_case, 1)})
        if c["expect_doc"] in ids:
            hits += 1
            mrr += 1.0 / (ids.index(c["expect_doc"]) + 1)
        else:
            failures.append({"kind": "miss", "id": c["id"], "case_kind": c.get("kind"),
                             "query": _norm(c["query"])[:90], "expect": c["expect_doc"],
                             "got": ids[:k], "degraded": bool(diag.get("degraded")),
                             "degraded_reason": diag.get("degraded_reason", "")})
        if progress and (i + 1) % 5 == 0:
            progress(f"retrieval: {ran}/{len(cases)} 累计 {round(time.time() - t0, 0)}s "
                     f"hit={hits}")

    elapsed = time.time() - t0
    hit_rate = round(hits / len(cases), 4) if cases else 0.0
    if ran < len(cases):
        failures.append({"kind": "budget_exhausted", "ran": ran, "cases": len(cases),
                         "budget_s": budget,
                         "hint": "冷缓存下别硬跑：先热一次（qa gold 会 warmup）再重跑；"
                                 "预算不静默跳过样本，按红处理"})
    metrics = {
        "cases": len(cases), "ran": ran, "k": k, "hits": hits,
        "hit_at_5": hit_rate, "mrr": round(mrr / max(1, ran), 4),
        "elapsed_s": round(elapsed, 1), "budget_s": budget,
        "expect_docs": len(expect_ids),
        "expect_docs_traceable": (len(expect_ids) - len(untraceable))
        if present is not None else None, "db_note": db_note,
        "warmup": warm, "slowest": sorted(slowest, key=lambda x: -x["s"])[:5],
        "pass_line": f"hit@{k} ≥ {HIT_AT_5_MIN}（{int(HIT_AT_5_MIN * RETRIEVAL_CASES)}/"
                     f"{RETRIEVAL_CASES}）且 50 例全部实跑（预算耗尽=红）",
    }
    blocking = {"baseline_shrunk", "case_malformed", "case_kind_unknown",
                "budget_exhausted", "search_error", "expect_doc_not_traceable"}
    ok = (not any(f["kind"] in blocking for f in failures)
          and len(cases) >= RETRIEVAL_CASES and ran == len(cases)
          and hit_rate >= HIT_AT_5_MIN)
    return {"ok": ok, "metrics": metrics, "failures": failures}


# ---------------------------------------------------------------------------
# 2) grounding（确定性，不调 LLM）
# ---------------------------------------------------------------------------

def _claim_in_evidence(claim: str, evidence: str) -> bool:
    """确定性判定：归一化空白后，claim 是否为 evidence（该例自带被引用 chunk 原文）的子串。

    不用模糊匹配/相似度：门禁要可复算、可解释；句子级精确包含正是 v1.46 构造正例的口径。
    """
    c, e = _norm(claim), _norm(evidence)
    return bool(c) and c in e


def eval_grounding(settings: Settings, *, gold_dir: Path | str | None = None,
                   progress: Callable[[str], None] | None = None) -> dict:
    gold = load("grounding", gold_dir)
    cases = list(gold.get("cases") or [])
    failures: list[dict] = []
    if len(cases) < GROUNDING_CASES:
        failures.append({"kind": "baseline_shrunk", "cases": len(cases),
                         "expect": f">= {GROUNDING_CASES}"})
    tp = fp = tn = fn = 0
    for c in cases:
        cid = c.get("id")
        kind = c.get("kind")
        if not cid or kind not in ("support", "unsupported") or not c.get("claim") \
                or not c.get("evidence"):
            failures.append({"kind": "case_malformed", "id": cid, "case_kind": kind})
            continue
        supported = _claim_in_evidence(c["claim"], c["evidence"])
        expect = kind == "support"
        if expect and supported:
            tp += 1
        elif expect and not supported:
            fn += 1
            failures.append({"kind": "false_negative", "id": cid,
                             "claim": _norm(c["claim"])[:100],
                             "doc_id": c.get("doc_id")})
        elif not expect and supported:
            fp += 1
            failures.append({"kind": "false_positive", "id": cid,
                             "claim": _norm(c["claim"])[:100],
                             "doc_id": c.get("doc_id"),
                             "hint": "负例的 claim 竟出现在 evidence 里：基线被改坏或规则失效"})
        else:
            tn += 1
    total = max(1, tp + fp + tn + fn)
    acc = (tp + tn) / total
    recall = tp / max(1, tp + fn)
    fpr = fp / max(1, fp + tn)
    # 来源追溯（advisory）：冻结基线由 v1.46 chunker 生成，真库重灌后 chunk 边界已漂移，
    # evidence 文本无法再按 (doc_id,page) 精确回查；因此只验证"被引用的文档仍在库里"。
    doc_ids = {c.get("doc_id") for c in cases if c.get("doc_id")}
    present, db_note = _doc_ids_in_db(settings, doc_ids)
    missing = sorted(doc_ids - present) if present is not None else []
    for did in missing:
        failures.append({"kind": "doc_not_traceable", "doc_id": did,
                         "hint": "claim 引用的文档已不在真库，基线无法追溯"})
    metrics = {
        "cases": total, "tp": tp, "fp": fp, "tn": tn, "fn": fn,
        "accuracy": round(acc, 4), "support_recall": round(recall, 4),
        "false_positive_rate": round(fpr, 4),
        "doc_ids": len(doc_ids), "doc_traceable": (len(doc_ids) - len(missing))
        if present is not None else None, "db_note": db_note,
        "rule": "normalized(claim) ∈ normalized(evidence) → support；不调 LLM",
        "pass_line": f"accuracy ≥ {GROUNDING_ACC_MIN} 且 support_recall ≥ "
                     f"{GROUNDING_RECALL_MIN} 且 fp_rate ≤ {GROUNDING_FP_RATE_MAX}",
    }
    ok = (not failures and acc >= GROUNDING_ACC_MIN
          and recall >= GROUNDING_RECALL_MIN and fpr <= GROUNDING_FP_RATE_MAX)
    if progress:
        progress(f"grounding: acc={metrics['accuracy']} recall={metrics['support_recall']} "
                 f"fp={fp}（{total} 例，确定性规则）")
    return {"ok": ok, "metrics": metrics, "failures": failures}


# ---------------------------------------------------------------------------
# 3) translate（结构断言，不重生成）
# ---------------------------------------------------------------------------

def eval_translate(settings: Settings, *, gold_dir: Path | str | None = None,
                   progress: Callable[[str], None] | None = None) -> dict:
    gold = load("translate", gold_dir)
    cases = list(gold.get("cases") or [])
    failures: list[dict] = []
    if len(cases) < TRANSLATE_CASES:
        failures.append({"kind": "baseline_shrunk", "cases": len(cases),
                         "expect": f">= {TRANSLATE_CASES}"})
    doc_ids: set[str] = set()
    for c in cases:
        cid = c.get("id")
        miss = [f for f in TRANSLATE_REQUIRED if f not in c]
        if miss:
            failures.append({"kind": "case_malformed", "id": cid, "missing": miss})
            continue
        if not _norm(c["source"]):
            failures.append({"kind": "source_empty", "id": cid})
        # 冻结基线"target 留空"：评测时现场翻译并缓存，硬编码答案会把门变成背题。
        if _norm(c.get("target") or ""):
            failures.append({"kind": "target_not_empty", "id": cid,
                             "hint": "冻结基线的 target 必须留空（否则门退化成背题）"})
        try:
            cs, ce = int(c["char_start"]), int(c["char_end"])
            if not (0 <= cs < ce):
                failures.append({"kind": "char_range_invalid", "id": cid,
                                 "char_start": cs, "char_end": ce})
        except Exception:                                    # noqa: BLE001
            failures.append({"kind": "char_range_invalid", "id": cid,
                             "char_start": c.get("char_start"),
                             "char_end": c.get("char_end")})
        if c.get("doc_id"):
            doc_ids.add(str(c["doc_id"]))
    present, db_note = _doc_ids_in_db(settings, doc_ids)
    missing = sorted(doc_ids - present) if present is not None else []
    for did in missing:
        failures.append({"kind": "doc_not_traceable", "doc_id": did,
                         "hint": "gold 片段的 doc_id 已不在真库 documents 表"})
    metrics = {
        "cases": len(cases), "expect_cases": TRANSLATE_CASES,
        "target_empty": sum(1 for c in cases if not _norm(c.get("target") or "")),
        "doc_ids": len(doc_ids),
        "doc_traceable": (len(doc_ids) - len(missing)) if present is not None else None,
        "db_note": db_note,
        "target_sample": "target 留空 → 结构断言可复算，不重生成、不调 LLM",
    }
    if progress:
        progress(f"translate: {len(cases)} 例结构断言，doc 可追溯 "
                 f"{metrics['doc_traceable']}/{metrics['doc_ids']}")
    return {"ok": not failures, "metrics": metrics, "failures": failures}


# ---------------------------------------------------------------------------
# 4) survey（结构断言，不重生成）
# ---------------------------------------------------------------------------

def eval_survey(settings: Settings, *, gold_dir: Path | str | None = None,
                progress: Callable[[str], None] | None = None) -> dict:
    gold = load("survey", gold_dir)
    cases = list(gold.get("cases") or [])
    failures: list[dict] = []
    dims = list(gold.get("dimensions") or [])
    missing_dims = [d for d in SURVEY_DIMENSIONS if d not in dims]
    if missing_dims:
        failures.append({"kind": "dimensions_missing", "missing": missing_dims})
    try:
        pass_score = float(gold.get("pass_score"))
    except Exception:                                        # noqa: BLE001
        pass_score = 0.0
        failures.append({"kind": "pass_score_missing", "value": gold.get("pass_score")})
    if pass_score and pass_score < SURVEY_PASS_SCORE_MIN:
        failures.append({"kind": "pass_score_downgraded", "value": pass_score,
                         "expect": f">= {SURVEY_PASS_SCORE_MIN}"})
    if len(cases) < SURVEY_CASES:
        failures.append({"kind": "baseline_shrunk", "cases": len(cases),
                         "expect": f">= {SURVEY_CASES}"})
    slugs = []
    for c in cases:
        miss = [f for f in ("slug", "title", "papers") if not c.get(f)]
        if miss:
            failures.append({"kind": "case_malformed", "slug": c.get("slug"),
                             "missing": miss})
            continue
        slugs.append(str(c["slug"]))
    # slug 可追溯：必须仍出现在真库的综述话题树里（list_slugs 只读）。
    trace_note = ""
    traceable = None
    try:
        from zjnote.survey import runs as runs_mod
        known = {str(s.get("slug")) for s in (runs_mod.list_slugs(settings) or [])}
        traceable = sum(1 for s in slugs if s in known)
        for s in slugs:
            if s not in known:
                failures.append({"kind": "slug_not_traceable", "slug": s})
    except Exception as e:                                   # noqa: BLE001
        trace_note = f"综述话题树不可读，slug 追溯未验证：{type(e).__name__}: {e}"
    metrics = {
        "cases": len(cases), "expect_cases": SURVEY_CASES,
        "dimensions": len(dims), "pass_score": pass_score,
        "slugs": len(slugs), "slug_traceable": traceable,
        "trace_note": trace_note,
    }
    if progress:
        progress(f"survey: {len(cases)} 例结构断言，dims={len(dims)} "
                 f"pass_score={pass_score} slug 可追溯 {traceable}/{len(slugs)}")
    return {"ok": not failures, "metrics": metrics, "failures": failures}


# ---------------------------------------------------------------------------
# 总评估
# ---------------------------------------------------------------------------

SECTIONS = ("retrieval", "grounding", "translate", "survey")


def evaluate(settings: Settings, *, gold_dir: Path | str | None = None,
             budget_s: float | None = None, k: int = RETRIEVAL_K,
             sections: tuple[str, ...] | None = None,
             progress: Callable[[str], None] | None = None) -> dict:
    """评估冻结 gold 基线，返回 `{ok, metrics, failures, baseline, ...}`（只读、不调 LLM）。"""
    want = tuple(sections or SECTIONS)
    t0 = time.time()
    before = baseline_fingerprints(gold_dir)
    out: dict = {"ok": True, "sections": {}, "failures": [], "metrics": {},
                 "baseline": before, "baseline_after": None,
                 "gold_dir": str(Path(gold_dir or GOLD_DIR)), "elapsed_s": 0.0}
    runners = {"retrieval": lambda: eval_retrieval(settings, gold_dir=gold_dir, k=k,
                                                   budget_s=budget_s, progress=progress),
               "grounding": lambda: eval_grounding(settings, gold_dir=gold_dir,
                                                   progress=progress),
               "translate": lambda: eval_translate(settings, gold_dir=gold_dir,
                                                   progress=progress),
               "survey": lambda: eval_survey(settings, gold_dir=gold_dir,
                                             progress=progress)}
    for name in want:
        try:
            sec = runners[name]()
        except FileNotFoundError as e:
            sec = {"ok": False, "metrics": {}, "failures": [{"kind": "baseline_missing",
                                                             "name": name, "error": str(e)}]}
        except Exception as e:                               # noqa: BLE001
            sec = {"ok": False, "metrics": {},
                   "failures": [{"kind": "evaluator_error", "name": name,
                                 "error": f"{type(e).__name__}: {e}"}]}
        sec["failures"] = [{**f, "gate": name} for f in (sec.get("failures") or [])]
        out["sections"][name] = sec
        out["metrics"][name] = sec.get("metrics") or {}
        out["failures"].extend(sec["failures"])
        if not sec.get("ok"):
            out["ok"] = False

    after = baseline_fingerprints(gold_dir)
    out["baseline_after"] = after
    changed = sorted(n for n in before if before[n].get("sha256") != after.get(n, {}).get("sha256"))
    if changed:
        out["ok"] = False
        out["failures"].append({"gate": "baseline", "kind": "baseline_mutated",
                                "changed": changed,
                                "hint": "评估器必须只读：冻结基线在评估期间被改写"})
    out["elapsed_s"] = round(time.time() - t0, 1)
    return out


def report_text(result: dict) -> str:
    """人读摘要（CLI 打到 stderr；stdout 保持纯 JSON 给 accept 解析）。"""
    m = result.get("metrics") or {}
    r = (m.get("retrieval") or {})
    g = (m.get("grounding") or {})
    t = (m.get("translate") or {})
    s = (m.get("survey") or {})
    lines = [
        f"gold 门：{'✅ PASS' if result.get('ok') else '❌ FAIL'} "
        f"（{result.get('elapsed_s')}s，基线目录 {result.get('gold_dir')}）",
        f"  retrieval hit@5={r.get('hit_at_5')} ({r.get('hits')}/{r.get('cases')}) "
        f"MRR={r.get('mrr')} 实跑={r.get('ran')} 耗时={r.get('elapsed_s')}s",
        f"  grounding accuracy={g.get('accuracy')} support_recall={g.get('support_recall')} "
        f"fp={g.get('fp')}（{g.get('cases')} 例，确定性规则）",
        f"  translate {t.get('cases')} 例结构断言，doc 可追溯 "
        f"{t.get('doc_traceable')}/{t.get('doc_ids')}",
        f"  survey {s.get('cases')} 例结构断言，dims={s.get('dimensions')} "
        f"pass_score={s.get('pass_score')}",
    ]
    fails = result.get("failures") or []
    if fails:
        lines.append(f"  失败明细 {len(fails)} 条：")
        for f in fails[:25]:
            lines.append("    - " + json.dumps(f, ensure_ascii=False)[:300])
        if len(fails) > 25:
            lines.append(f"    … 其余 {len(fails) - 25} 条见 JSON")
    return "\n".join(lines)
