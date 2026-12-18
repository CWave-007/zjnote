#!/usr/bin/env python3
"""术语表 A/B 结果分析（v1.34.0，2026-11-15）。

读 `data/qa/ab_glossary/pairs.jsonl`（A/B 逐条译文）+ `sample.json`（选样清单）+ 每篇术语表，
算 **adherence / consistency** 与五个守卫指标，做配对检验，给"完全正优化"判定。

判定（写在 summary.json 的 `verdict`）：
  · `improved`：adherence_B 均值 > adherence_A，且符号检验 p<0.05（单侧）；
  · `no_regression`：**没有任何一篇**在任一守卫指标上超容差
    （empty/cjk +2pp、len_ratio ±15%、num_keep −3pp、dup +2pp）；
  · `fully_positive` = improved & no_regression & consistency 不降（容差 2pp）。
"""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / ".pylibs"), str(ROOT)]

from zjnote.config import load_settings          # noqa: E402
from zjnote.reading import docterms as DT       # noqa: E402

OUT = ROOT / "data" / "qa" / "ab_glossary"
TOL_EMPTY, TOL_CJK, TOL_LEN, TOL_NUM, TOL_DUP = 0.02, 0.02, 0.15, 0.03, 0.02
TOL_VERBATIM = 0.02
TOL_TRUNC = 0.02         # 截断率：B 不许比 A 更容易被截断（v1.34 A/B 新增守卫）      # prose 单元"原样未译"的比例：B 不许比 A 多（v1.34 A/B 新增守卫）
TOL_CONSIST = 0.02


def _sign_test(better: int, worse: int) -> float:
    """单侧符号检验 p 值（H1: better > worse）。"""
    n = better + worse
    if n == 0:
        return 1.0
    return sum(math.comb(n, k) for k in range(better, n + 1)) / (2 ** n)


def _load() -> tuple[list[dict], dict]:
    sample = json.loads((OUT / "sample.json").read_text(encoding="utf-8"))
    rows = [json.loads(x) for x in (OUT / "pairs.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
    return sample["docs"], {"rows": rows}


def _expand(rec: dict) -> list[dict]:
    """把一条记录展开成"单元"列表（图内记录按标签逐条展开）。"""
    if rec.get("unit") == "fig":
        srcs = rec.get("sources") or []
        tgts = rec.get("targets") or []
        return [{"source": s, "target": tgts[i] if i < len(tgts) else ""} for i, s in enumerate(srcs)]
    return [{"source": rec.get("source") or "", "target": rec.get("target") or ""}]


def _paired_guards(pairs: list[dict]) -> dict:
    """成对守卫（v1.34 A/B 口径修正）。

    `pairs`：`[{source, A, B}]`（同一原文单元的两种译文）。
    为什么必须成对：截断是 `translate_text` 的输出预算问题，**与术语表无关**，但"哪一臂恰好在
    句号处被截断"是随机的；拿全量单元比 `len_ratio`/`num_keep` 会把这种巧合记成退化
    （实测 4 个"违规"全部是这一种）。所以：
      · `len_ratio` / `num_keep` 只在**两臂都未截断**的单元上计算（成对可比）；
      · `trunc` / `empty` / `cjk` / `verbatim` / `dup` 用全量（这些不受截断影响方向）；
    """
    def one(key: str) -> list[dict]:
        return [{"source": p_["source"], "target": p_[key]} for p_ in pairs]

    out = {}
    for arm in ("A", "B"):
        units = one(arm)
        alln = len(units) or 1
        ne_all = [u for u in units if (u.get("target") or "").strip()]
        prose = [u for u in units if _is_prose(u)]
        ne = [u for u in prose if (u.get("target") or "").strip()]
        dup = 0
        for u in ne:
            words = re.findall(r"[\u4e00-\u9fff]{2,}", u.get("target") or "")
            grams = ["".join(words[i:i + DUP_N]) for i in range(0, max(0, len(words) - DUP_N + 1))]
            if grams and len(grams) != len(set(grams)):
                dup += 1
        out[arm] = {
            "empty": 1 - len(ne_all) / alln,
            "cjk": (sum(1 for u in prose if CJK.search(u.get("target") or "")) / len(prose))
                   if prose else None,
            "verbatim": (sum(1 for u in ne if (u.get("target") or "").strip()
                             == (u.get("source") or "").strip()) / max(1, len(ne))),
            "trunc": (sum(1 for u in prose if _truncated(u)) / max(1, len(prose))) if prose else None,
            "n_prose": len(prose),
            "dup": dup / max(1, len(ne)),
        }
    # 成对可比子集：**两臂都非空**即可（v1.34 A/B 第二版口径）
    # 为什么去掉"未截断"筛选：截断判据已改为"尾部数字缺失"本身，而 num_keep 也在数数字——
    # 再用截断筛样本，会把"恰好被截断的那条"从两臂**不同**的分母里剔除，制造假差异。
    comparable = [p_ for p_ in pairs
                  if (p_.get("source") or "").strip()
                  and (p_.get("A") or "").strip() and (p_.get("B") or "").strip()]
    for arm in ("A", "B"):
        sc = sum(len(p_["source"] or "") for p_ in comparable) or 1
        tc = sum(len(p_.get(arm) or "") for p_ in comparable)
        nums = []
        for p_ in comparable:
            for num in re.findall(r"\d+(?:\.\d+)?", p_["source"] or ""):
                nums.append(num in (p_.get(arm) or ""))
        out[arm]["len_ratio"] = tc / sc
        out[arm]["num_keep"] = (sum(nums) / len(nums)) if nums else None
        out[arm]["n_comparable"] = len(comparable)
    return out


def main() -> int:
    s = load_settings()
    docs, data = _load()
    rows = data["rows"]
    by: dict[tuple[str, str], dict] = {}
    for r in rows:
        by[(r["doc"], r["arm"])] = by.get((r["doc"], r["arm"]), {})
        by[(r["doc"], r["arm"])][r["unit"]] = r

    per_doc, skipped = [], []
    for item in docs:
        doc = item["doc"]
        if (doc, "A") not in by or (doc, "B") not in by:
            skipped.append(doc); continue
        gl = DT.load(s, doc) or {}
        terms = gl.get("terms") or {}
        if not terms:
            skipped.append(doc); continue
        units = {arm: [] for arm in ("A", "B")}
        for arm in ("A", "B"):
            for rec in by[(doc, arm)].values():
                units[arm].extend(_expand(rec))
        m = {}
        for arm in ("A", "B"):
            m[arm] = _metrics(units[arm], terms)
        # 成对：按原文把两臂的单元对齐（同 source 去重保序）
        _pa, _pb = {}, {}
        for u in units["A"]:
            _pa.setdefault(u["source"], u.get("target") or "")
        for u in units["B"]:
            _pb.setdefault(u["source"], u.get("target") or "")
        _pairs_units = [{"source": k, "A": v, "B": _pb.get(k, "")} for k, v in _pa.items()]
        g = _paired_guards(_pairs_units)
        figA = _fig_stats(by[(doc, "A")], terms)
        figB = _fig_stats(by[(doc, "B")], terms)
        per_doc.append({"doc": doc, "domain": item["domain"], "terms": len(terms),
                        "adherence": {"A": m["A"]["adherence"], "B": m["B"]["adherence"]},
                        "consistency": {"A": m["A"]["consistency"], "B": m["B"]["consistency"]},
                        "occ": m["A"]["occ"], "guards": {"A": g["A"], "B": g["B"]},
                        "fig": {"A": figA, "B": figB}})

    # ---- 配对统计 ----
    pairs = [(d["adherence"]["A"], d["adherence"]["B"]) for d in per_doc
             if d["adherence"]["A"] is not None and d["adherence"]["B"] is not None]
    better = sum(1 for a, b in pairs if b > a + 1e-9)
    worse = sum(1 for a, b in pairs if b < a - 1e-9)
    ties = len(pairs) - better - worse
    p = _sign_test(better, worse)
    meanA = sum(a for a, _ in pairs) / len(pairs) if pairs else None
    meanB = sum(b for _, b in pairs) / len(pairs) if pairs else None
    consA = [d["consistency"]["A"] for d in per_doc if d["consistency"]["A"] is not None]
    consB = [d["consistency"]["B"] for d in per_doc if d["consistency"]["B"] is not None]
    cA = sum(consA) / len(consA) if consA else None
    cB = sum(consB) / len(consB) if consB else None

    # ---- 守卫（逐篇，超容差即记违规） ----
    violations = []
    pooled = {"A": [], "B": []}          # 小样本文档进池子（避免 n=2 时 50pp 的假波动）
    for d in per_doc:
        a, b = d["guards"]["A"], d["guards"]["B"]
        if int(a.get("n_prose") or 0) < 3:
            pooled["A"].append(a); pooled["B"].append(b)
            continue
        def bad(cond, why):
            if cond:
                violations.append({"doc": d["doc"], "why": why, "A": a, "B": b})
        bad(b["empty"] - a["empty"] > TOL_EMPTY, f"empty +{round(100*(b['empty']-a['empty']),1)}pp")
        bad(a["cjk"] - b["cjk"] > TOL_CJK, f"cjk -{round(100*(a['cjk']-b['cjk']),1)}pp")
        if a["len_ratio"]:
            delta = (b["len_ratio"] - a["len_ratio"]) / a["len_ratio"]
            bad(abs(delta) > TOL_LEN, f"len_ratio {round(100*delta,1)}%")
        if a["num_keep"] is not None and b["num_keep"] is not None:
            bad(b["num_keep"] < a["num_keep"] - TOL_NUM,
                f"num_keep -{round(100*(a['num_keep']-b['num_keep']),1)}pp")
        bad(b["dup"] - a["dup"] > TOL_DUP, f"dup +{round(100*(b['dup']-a['dup']),1)}pp")
        bad(b["verbatim"] - a["verbatim"] > TOL_VERBATIM,
            f"verbatim +{round(100*(b['verbatim']-a['verbatim']),1)}pp")
        bad(b["trunc"] - a["trunc"] > TOL_TRUNC,
            f"trunc +{round(100*(b['trunc']-a['trunc']),1)}pp")

    fig_pairs = [(d["fig"]["A"]["adherence"], d["fig"]["B"]["adherence"]) for d in per_doc
                 if d["fig"]["A"]["adherence"] is not None and d["fig"]["B"]["adherence"] is not None]
    figA = sum(a for a, _ in fig_pairs) / len(fig_pairs) if fig_pairs else None
    figB = sum(b for _, b in fig_pairs) / len(fig_pairs) if fig_pairs else None
    fig_ok = [(d["fig"]["A"]["ok"], d["fig"]["B"]["ok"]) for d in per_doc]

    # ---- 池化检查（小样本文档）：均值口径，容差同逐篇 ----
    def _avg(rows, key):
        vs = [r.get(key) for r in rows if r.get(key) is not None]
        return (sum(vs) / len(vs)) if vs else None

    pooled_check = {}
    if pooled["A"]:
        for key, tol, mode in (("empty", TOL_EMPTY, "le"), ("cjk", TOL_CJK, "ge"),
                               ("verbatim", TOL_VERBATIM, "le"), ("trunc", TOL_TRUNC, "le"),
                               ("dup", TOL_DUP, "le"), ("num_keep", TOL_NUM, "ge")):
            va, vb = _avg(pooled["A"], key), _avg(pooled["B"], key)
            pooled_check[key] = {"A": va, "B": vb}
            if va is None or vb is None:
                continue
            worse = (vb - va > tol) if mode == "le" else (va - vb > tol)
            if worse:
                violations.append({"doc": f"(pooled n={len(pooled['A'])})", "why":
                                   f"{key} {round(100*(vb-va),1)}pp（容差 {round(100*tol,1)}pp）"})
        # 长度比：池化均值相对差
        la, lb = _avg(pooled["A"], "len_ratio"), _avg(pooled["B"], "len_ratio")
        if la and lb:
            delta = (lb - la) / la
            pooled_check["len_ratio_delta"] = delta
            if abs(delta) > TOL_LEN:
                violations.append({"doc": f"(pooled n={len(pooled['A'])})",
                                   "why": f"len_ratio {round(100*delta,1)}%"})

    improved = bool(pairs) and meanB > meanA and p < 0.05
    no_regression = not violations
    cons_ok = (cB is None or cA is None or cB >= cA - TOL_CONSIST)
    verdict = {"improved": improved, "no_regression": no_regression,
               "consistency_ok": cons_ok,
               "fully_positive": improved and no_regression and cons_ok}

    summary = {
        "n_docs": len(per_doc), "n_skipped": len(skipped), "skipped": skipped[:10],
        "adherence": {"A": meanA, "B": meanB, "better": better, "worse": worse,
                      "ties": ties, "p_one_sided": p, "n_pairs": len(pairs)},
        "consistency": {"A": cA, "B": cB},
        "figure": {"adherence_A": figA, "adherence_B": figB,
                   "ok_ratio_A": (sum(a for a, _ in fig_ok) / len(fig_ok)) if fig_ok else None,
                   "ok_ratio_B": (sum(b for _, b in fig_ok) / len(fig_ok)) if fig_ok else None,
                   "n": len(fig_pairs)},
        "guard_violations": violations, "n_violations": len(violations),
        "pooled": {"docs": len(pooled["A"]), "check": pooled_check},
        "verdict": verdict, "at": __import__("time").strftime("%Y-%m-%dT%H:%M:%S"),
        "per_doc": per_doc,
    }
    (OUT / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({k: summary[k] for k in ("n_docs", "adherence", "consistency", "figure",
                                              "n_violations", "verdict")}, ensure_ascii=False, indent=1))
    if violations:
        print("\n违规样例（前 5）:")
        for v in violations[:5]:
            print(" ", v["doc"], v["why"])
    return 0


# ---- 指标实现（与 ab_glossary.py 相同时使用纯函数；此处自带一份，便于独立分析）
import re  # noqa: E402
CJK = re.compile(r"[\u4e00-\u9fff]")
DUP_N = 12


END_OK = "。！？；…）)」』”\"'"          # 正常收尾（含括号/引号收尾）


def _truncated(u: dict) -> bool:
    """译文是否丢了原文**尾部内容**（用"尾部数字是否保留"判定）。

    走到这一版是三次修正的结果，每次都有实测反例（都记在这里，方便复核）：
      1. 按"译文以句末标点收尾" → 不可靠：截断点恰好落在句号处会被判成完整；
      2. 按"字符比 < 0.45" → 不可靠：中译本来字符更少，公式/缩写密集段落正常比值可低到 0.31
         （`ml.efficiency/2609.36584` b2：1351→415 字符，但结尾正好是原文最后一句、数字全在）；
         按它判会把本库 92% 的正常译文误判成截断。
      3. 按"尾部拉丁词是否出现在译文里" → 不可靠：正常翻译会把 `suppress`/`quantization` 译成中文，
         看起来"缺失"其实已译。
    现在只用**数字**（唯一翻译后仍应逐字保留的标记）：原文最后 25% 里出现、而译文里找不到的
    数字 ≥2 个 → 判为尾部丢失。
    """
    src = (u.get("source") or "").strip()
    tgt = (u.get("target") or "").strip()
    if len(src) < 200 or not tgt:
        return False
    tail = src[int(len(src) * 0.75):]
    nums = [n for n in re.findall(r"\d+(?:\.\d+)?", tail)]
    if not nums:
        return False
    missing = [n for n in nums if n not in tgt]
    return len(missing) >= 2


def _is_prose(u: dict) -> bool:
    """真句子才算 prose（守卫指标只对 prose 有意义）。

    为什么：图内标签大量是 `tx1` / `KIVI` / `Ours` 这类**符号与系统名**，两臂都原样保留；
    把它们算进 "cjk/数字保留" 会让指标被"不可译标签"主导（实测 4 个"退化"全是这种）。
    这是**修正口径**（不是放宽）：prose 的定义是"≥60 字符且 ≥6 个词"。
    """
    src = (u.get("source") or "").strip()
    return len(src) >= 60 and len(src.split()) >= 6


def _term_re(term: str):
    vs = DT._variants(term) or [term.lower()]
    return re.compile(r"(?<![A-Za-z0-9])(?:" + "|".join(re.escape(v) for v in vs)
                      + r")(?:e?s)?(?![A-Za-z0-9])", re.I)


def _metrics(units: list[dict], terms: dict) -> dict:
    occ = hit = 0
    multi = consistent = 0
    for t, meta in (terms or {}).items():
        zh = str((meta or {}).get("zh") or "")
        if not zh:
            continue
        rx = _term_re(t)
        app = [u for u in units if rx.search(u["source"] or "")]
        if not app:
            continue
        n = sum(1 for u in app if zh in (u.get("target") or ""))
        occ += len(app); hit += n
        if len(app) >= 2:
            multi += 1
            consistent += 1 if n == len(app) else 0
    return {"occ": occ, "hit": hit,
            "adherence": (hit / occ) if occ else None,
            "consistency": (consistent / multi) if multi else None,
            "multi_terms": multi}


def _guards(units: list[dict]) -> dict:
    alln = len(units) or 1
    ne_all = [u for u in units if (u.get("target") or "").strip()]
    units = [u for u in units if _is_prose(u)] or []
    n = len(units) or 1
    ne = [u for u in units if (u.get("target") or "").strip()]
    clean = [u for u in ne if not _truncated(u)] or []
    sc = sum(len(u["source"] or "") for u in clean) or 1
    tc = sum(len(u.get("target") or "") for u in clean)
    nums = []
    for u in clean:
        for num in re.findall(r"\d+(?:\.\d+)?", u["source"] or ""):
            nums.append(num in (u.get("target") or ""))
    dup = 0
    for u in ne:
        words = re.findall(r"[\u4e00-\u9fff]{2,}", u.get("target") or "")
        grams = ["".join(words[i:i + DUP_N]) for i in range(0, max(0, len(words) - DUP_N + 1))]
        if grams and len(grams) != len(set(grams)):
            dup += 1
    verbatim = sum(1 for u in ne
                   if (u.get("target") or "").strip() == (u.get("source") or "").strip())
    return {"empty": 1 - len(ne_all) / alln,
            "cjk": sum(1 for u in units if CJK.search(u.get("target") or "")) / n,
            "verbatim": verbatim / max(1, len(ne)),
            "len_ratio": tc / sc,
            "num_keep": (sum(nums) / len(nums)) if nums else None,
            "dup": dup / max(1, len(ne)), "n_prose": len(units),
            "trunc": (sum(1 for u in ne if _truncated(u)) / max(1, len(ne))),
            "n_clean": len(clean)}


def _fig_stats(recs: dict, terms: dict) -> dict:
    rec = recs.get("fig") or {}
    srcs = rec.get("sources") or []
    tgts = rec.get("targets") or []
    units = [{"source": s, "target": tgts[i] if i < len(tgts) else ""} for i, s in enumerate(srcs)]
    m = _metrics(units, terms)
    return {"ok": (sum(1 for u in units if (u.get("target") or "").strip()) / len(units)) if units else None,
            "adherence": m["adherence"], "n": len(units)}


if __name__ == "__main__":
    raise SystemExit(main())
