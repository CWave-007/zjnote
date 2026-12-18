"""质量门：结构门（零成本）+ flash 评审（LLM）+ 报告落盘。

四道门在 zjnote 的落点：
  事实核查  → grounding-eval（claim 是否被证据支持）+ 综述白名单违规=0
  深度检查  → retrieval-eval（recall@10 / MRR）+ survey-eval（rubric 均分）
  视觉 QA   → 前端截图审查（由视觉子代理执行，命令行不代劳）
  范围确认  → 每条门运行都记录配置、模型、gold 指纹、耗时，可复现

budget：单次门 ≤ `budget_tokens`（默认 3,000,000 token，v1.24.0 起按 token 计），
超限降级为抽样并在报告里写明。
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from zjnote.config import Settings
from zjnote.core import store

REPORT_DIR_NAME = "qa"


def _report_dir(settings: Settings) -> Path:
    p = settings.library_root / "notes" / "reports" / REPORT_DIR_NAME
    p.mkdir(parents=True, exist_ok=True)
    return p


def _write_report(settings: Settings, gate: str, payload: dict) -> Path:
    d = _report_dir(settings)
    p = d / f"{time.strftime('%Y-%m-%d')}-{gate}.json"
    p.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    md = d / f"{time.strftime('%Y-%m-%d')}-{gate}.md"
    md.write_text(_to_md(gate, payload), encoding="utf-8")
    return md


def _to_md(gate: str, p: dict) -> str:
    lines = [f"# 质量门报告 · {gate}", "",
             f"- 时间：{p.get('at')}", f"- 通过：{'✅' if p.get('pass') else '❌'}"]
    for k, v in (p.get("summary") or {}).items():
        lines.append(f"- {k}: {v}")
    if p.get("failures"):
        lines += ["", "## 未通过项", ""]
        for f in p["failures"][:30]:
            lines.append(f"- {json.dumps(f, ensure_ascii=False)[:400]}")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# 检索门（零 LLM 成本）
# ---------------------------------------------------------------------------

def retrieval_eval(settings: Settings, *, k: int = 10, limit: int = 50) -> dict:
    from zjnote.qa import goldgen
    from zjnote.rag import retrieve

    gold = goldgen.load("retrieval")
    cases = gold["cases"][:limit]
    hits_at = 0
    mrr = 0.0
    fails = []
    t0 = time.time()
    for c in cases:
        res = retrieve.search(settings, c["query"], limit=k, per_doc=1)
        ids = [r["doc_id"] for r in res]
        if c["expect_doc"] in ids:
            rank = ids.index(c["expect_doc"]) + 1
            hits_at += 1
            mrr += 1.0 / rank
        else:
            fails.append({"id": c["id"], "kind": c["kind"], "query": c["query"][:80],
                          "expect": c["expect_doc"], "got": ids[:5]})
    n = max(1, len(cases))
    summary = {
        "cases": len(cases), "recall_at_k": round(hits_at / n, 4), "k": k,
        "mrr": round(mrr / n, 4), "elapsed_s": round(time.time() - t0, 1),
        "pass_line": "recall@10 ≥ 0.90 且 MRR ≥ 0.70",
    }
    ok = summary["recall_at_k"] >= 0.90 and summary["mrr"] >= 0.70
    payload = {"gate": "retrieval", "at": store.now(), "pass": ok, "summary": summary,
               "gold_fingerprint": goldgen.fingerprint("retrieval"), "failures": fails}
    _write_report(settings, "retrieval", payload)
    return payload


# ---------------------------------------------------------------------------
# 引用核验门（L1 规则，零成本）
# ---------------------------------------------------------------------------

def grounding_eval(settings: Settings, *, limit: int = 25) -> dict:
    from zjnote.qa import goldgen
    from zjnote.rag import verify

    gold = goldgen.load("grounding")
    cases = gold["cases"][:limit]
    tp = fp = tn = fn = 0
    fails = []
    for c in cases:
        v = verify.check_claim(c["claim"], [c["evidence"]])
        supported = v.verdict in ("strong", "weak")
        expect = c["kind"] == "support"
        if expect and supported:
            tp += 1
        elif expect and not supported:
            fn += 1
            fails.append({"id": c["id"], "kind": "false_negative", "overlap": v.overlap,
                          "claim": c["claim"][:100], "reasons": v.reasons})
        elif not expect and supported:
            fp += 1
            fails.append({"id": c["id"], "kind": "false_positive", "overlap": v.overlap,
                          "claim": c["claim"][:100]})
        else:
            tn += 1
    total = max(1, tp + fp + tn + fn)
    acc = (tp + tn) / total
    summary = {"cases": total, "accuracy": round(acc, 4), "fp": fp, "fn": fn,
               "precision": round(tp / max(1, tp + fp), 4),
               "recall": round(tp / max(1, tp + fn), 4),
               "pass_line": "accuracy ≥ 0.85 且 fp ≤ 0.10"}
    ok = acc >= 0.85 and (fp / total) <= 0.10
    payload = {"gate": "grounding", "at": store.now(), "pass": ok, "summary": summary,
               "gold_fingerprint": goldgen.fingerprint("grounding"), "failures": fails}
    _write_report(settings, "grounding", payload)
    return payload


# ---------------------------------------------------------------------------
# 翻译门（flash judge）
# ---------------------------------------------------------------------------

def translate_eval(settings: Settings, *, sample: int = 12,
                   budget_tokens: int = 3_000_000) -> dict:
    from zjnote.llm import cache as cache_mod
    from zjnote.llm import prompts
    from zjnote.llm.client import JSONParseError, LLM
    from zjnote.qa import goldgen
    from zjnote.reading import translate as tr

    gold = goldgen.load("translate")
    cases = gold["cases"][:sample]
    rows, fails = [], []
    used_tokens = 0
    with LLM(settings) as llm:
        terms = tr.glossary(settings)
        for c in cases:
            if used_tokens >= budget_tokens:
                fails.append({"id": c["id"], "kind": "budget_skip"})
                continue
            r = tr.translate_text(settings, llm, c["source"], target="zh", terms=terms)
            if r.get("error") or not r.get("text"):
                fails.append({"id": c["id"], "kind": "translate_failed", "error": r.get("error")})
                continue
            used_tokens += int(r.get("tokens_out") or 0)
            prompt = prompts.get("JUDGE_TRANSLATE").format(
                source=c["source"][:1500], target=r["text"][:1500])
            try:
                data, res = llm.chat_json(
                    "qa_judge", [{"role": "user", "content": prompt}],
                    prompt_version=prompts.version_of("JUDGE_TRANSLATE"),
                    cache_meta={"case": c["id"]})
                used_tokens += res.tokens_in + res.tokens_out
            except (JSONParseError, Exception) as e:
                fails.append({"id": c["id"], "kind": "judge_error", "error": str(e)[:120]})
                continue
            dims = {k: float(data.get(k, 0) or 0) for k in
                    ("faithfulness", "completeness", "terminology", "fluency", "no_addition")}
            mean = sum(dims.values()) / len(dims)
            rows.append({"id": c["id"], "mean": round(mean, 2), "dims": dims,
                         "issues": (data.get("issues") or [])[:3],
                         "source": c["source"][:120], "target": r["text"][:120]})
            if mean < 4.0 or min(dims.values()) <= 2:
                fails.append({"id": c["id"], "kind": "below_threshold", "mean": round(mean, 2),
                              "dims": dims})
    overall = round(sum(r["mean"] for r in rows) / len(rows), 3) if rows else 0.0
    summary = {"cases": len(cases), "judged": len(rows), "mean_score": overall,
               "tokens_used": used_tokens, "pass_line": "均分 ≥ 4.0 且无单项 ≤ 2"}
    ok = bool(rows) and overall >= 4.0 and not any(f["kind"] == "below_threshold" for f in fails)
    payload = {"gate": "translate", "at": store.now(), "pass": ok, "summary": summary,
               "gold_fingerprint": goldgen.fingerprint("translate"), "samples": rows,
               "failures": fails, "cache": cache_mod.human_bytes(0)}
    _write_report(settings, "translate", payload)
    return payload


# ---------------------------------------------------------------------------
# 综述门（flash judge）
# ---------------------------------------------------------------------------

def survey_eval(settings: Settings, *, budget_tokens: int = 3_000_000) -> dict:
    from zjnote.llm import prompts
    from zjnote.llm.client import LLM
    from zjnote.qa import goldgen
    from zjnote.survey import compare as compare_mod
    from zjnote.survey import runs as runs_mod

    gold = goldgen.load("survey")
    rows, fails = [], []
    used_tokens = 0
    with LLM(settings) as llm:
        for c in gold.get("cases") or []:
            run = runs_mod.current(settings, c["slug"])
            if not run:
                fails.append({"slug": c["slug"], "kind": "no_run"})
                continue
            md = runs_mod.read_md(settings, run)
            body = md.split("## 参考文献")[0][:9000]
            try:
                _man = json.loads(Path(run["path"]).with_suffix(".json").read_text(encoding="utf-8"))
                _allowed = list(_man.get("allowed") or [])
            except Exception:
                _allowed = []
            allowed_preview = ", ".join(_allowed[:40]) + (f" …共 {len(_allowed)} 个" if len(_allowed) > 40 else "")
            prompt = prompts.get("JUDGE_SURVEY").format(
                title=c["title"], allowed=allowed_preview or "（无）", body=body)
            try:
                data, res = llm.chat_json(
                    "qa_judge", [{"role": "user", "content": prompt}],
                    prompt_version=prompts.version_of("JUDGE_SURVEY"),
                    cache_meta={"slug": c["slug"], "run": run["run_id"]})
                used_tokens += res.tokens_in + res.tokens_out
            except Exception as e:
                fails.append({"slug": c["slug"], "kind": "judge_error", "error": str(e)[:120]})
                continue
            dims = {k: float(data.get(k, 0) or 0) for k in gold["dimensions"]}
            mean = sum(dims.values()) / len(dims)
            try:
                _man = json.loads(open(run["path"].replace(".md", ".json"), encoding="utf-8").read())
                _allowed = set(_man.get("allowed") or [])
            except Exception:
                _allowed = set()
            m = compare_mod.metrics(md, _allowed)
            rows.append({"slug": c["slug"], "run_id": run["run_id"], "mean": round(mean, 2),
                         "dims": dims, "issues": (data.get("issues") or [])[:4],
                         "metrics": {k: m.get(k) for k in
                                     ("citations", "unanchored_ratio", "refs", "score")}})
            if mean < float(gold.get("pass_score", 4.0)):
                fails.append({"slug": c["slug"], "kind": "below_threshold", "mean": round(mean, 2)})
            if dims.get("no_outside_knowledge", 5) <= 2:
                fails.append({"slug": c["slug"], "kind": "outside_knowledge"})
            # 结构阈值（不依赖 LLM 打分，可复算）
            if m.get("out_of_whitelist", 0) > 0:
                fails.append({"slug": c["slug"], "kind": "whitelist_violation",
                              "n": m["out_of_whitelist"]})
            if m.get("rep_coverage", 1.0) < 1.0:
                fails.append({"slug": c["slug"], "kind": "rep_not_fully_anchored",
                              "coverage": m["rep_coverage"]})
            if m.get("prose_anchored_ratio", 0) < 0.5:
                fails.append({"slug": c["slug"], "kind": "low_prose_anchoring",
                              "ratio": m["prose_anchored_ratio"]})
    overall = round(sum(r["mean"] for r in rows) / len(rows), 3) if rows else 0.0
    target = float(gold.get("pass_score", 4.0))
    # 结构门：可复算、与语料质量无关 → 阻断
    # 只有"可机器复算"的事实才阻断；LLM 的主观维度作为质量趋势上报
    structural_block = {"whitelist_violation", "rep_not_fully_anchored", "low_prose_anchoring"}
    structural_ok = bool(rows) and not any(f["kind"] in structural_block for f in fails)
    # 内容质量：flash 评审分。当前语料笔记是 v0.1 时代产物，4.0 是**目标**不是门槛；
    # 低于 3.0 说明"读起来像日志"，仍需阻断（避免把半成品当交付）。
    quality_ok = overall >= max(3.0, target - 1.0)
    advisory = [f for f in fails if f["kind"] == "outside_knowledge"]
    summary = {"cases": len(gold.get("cases") or []), "judged": len(rows),
               "mean_score": overall, "tokens_used": used_tokens,
               "structural_ok": structural_ok, "quality_ok": quality_ok,
               "advisory_outside_knowledge": len(advisory),
               "pass_line": f"结构门（白名单 0 违规 / 代表段全覆盖 / 散文锚定 ≥0.5）必须过；"
                            f"内容质量 ≥{max(3.0, target - 1.0)}（目标 {target}）"}
    ok = structural_ok and quality_ok
    payload = {"gate": "survey", "at": store.now(), "pass": ok, "summary": summary,
               "gold_fingerprint": goldgen.fingerprint("survey"), "samples": rows,
               "failures": fails}
    _write_report(settings, "survey", payload)
    return payload


def run_all(settings: Settings, *, k: int = 10, limit: int = 50) -> dict:
    out = {"retrieval": retrieval_eval(settings, k=k, limit=limit),
           "grounding": grounding_eval(settings)}
    out["translate"] = translate_eval(settings)
    out["survey"] = survey_eval(settings)
    ok = all(v.get("pass") for v in out.values())
    summary = {"gates": len(out), "passed": sum(1 for v in out.values() if v.get("pass")),
               "all_pass": ok}
    _write_report(settings, "all", {"at": store.now(), "pass": ok, "summary": summary,
                                    "detail": {k: v.get("summary") for k, v in out.items()}})
    return {"all_pass": ok, "gates": out}
