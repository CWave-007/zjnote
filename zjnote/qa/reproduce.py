"""`zjnote demo reproduce`：固定样例跑通"版面→翻译→图译"，给出可对比的指标带（v1.14.0 P3）。

为什么需要：用户要确认"我这边看到的效果，换个环境/换个人能不能照样得到"。
做法是把 demo 用到的每一步固化成命令 + 指标，跑完落 run.json；多次运行可算均值/极差。

设计边界（写清楚，不含糊）：
  · 只跑**确定性可控**的三步（版面/翻译/图译）；问答/推荐/综述由既有的 W8/W9b/W20/W26 门覆盖，
    它们要花 LLM 钱且慢，用 `--with-llm` 才跑；
  · 不切换模型：`--label` 只用于命名这次运行（换供应商请在设置页改「模型来源」，本工具会记录当前路由）。
"""
from __future__ import annotations

from zjnote.qa.ids import fix as _fix_doc

import json
import statistics
import time
from pathlib import Path

QUESTIONS = [
    "MoE 训练的主要瓶颈是什么？",
    "注意力机制在长上下文下的开销从哪里来？",
    "光互连在 AI 数据中心里解决什么问题？",
]
CORPUS = [
    _fix_doc("dc-network/2609.30914"),      # 双栏 + 跨栏表 + 矢量图
    _fix_doc("dc-network/2610.02240"),      # 单栏 + 表格
    _fix_doc("model-perf/2501.07451"),      # 88 页单栏综述
    _fix_doc("dc-network/2401.02669"),      # 双栏 + 作者网格 + 图内标签
    _fix_doc("model-perf/2605.05049"),      # Piper：曾被误判单栏
]
PAGES = [1, 2, 3, 4, 5, 6]


def _route(settings) -> dict:
    try:
        r = settings.routes or {}
        t = (r.get("translate") or {}) if isinstance(r, dict) else {}
        return {"translate": t}
    except Exception:
        return {}


def _doc_metrics(settings, doc_id: str) -> dict:
    from zjnote.reading import layout as L
    from zjnote.reading import translate as T
    out = {"doc": doc_id, "pages": [], "blocks": 0, "col_two": 0,
           "translated": 0, "trans_blocks": 0, "figs": 0,
           "fig_texts": 0, "figs_snapped": 0}
    for p in PAGES:
        try:
            pb = L.page_blocks(settings, doc_id, p)
        except Exception as e:
            out["pages"].append({"page": p, "error": f"{type(e).__name__}: {e}"})
            continue
        cols = (pb.get("columns") or {}).get("kind")
        n = len(pb.get("blocks") or [])
        out["blocks"] += n
        out["col_two"] += int(cols == "two")
        side = T.load_overrides(settings, doc_id, p)
        tb = side.get("blocks") or []
        got = sum(1 for b in tb if str(b.get("target") or "").strip())
        out["trans_blocks"] += len(tb)
        out["translated"] += got
        out["pages"].append({"page": p, "kind": cols, "blocks": n,
                             "trans_blocks": len(tb), "translated": got,
                             "lv": pb.get("lv")})
        fig_side = settings.data_dir / "figures" / doc_id.replace("/", "__") / f"p{p}.zh.json"
        if fig_side.exists():
            d = json.loads(fig_side.read_text(encoding="utf-8"))
            for reg in d.get("regions") or []:
                out["figs"] += 1
                for t in reg.get("texts") or []:
                    out["fig_texts"] += 1
                    if t.get("snap") == "words":
                        out["figs_snapped"] += 1
    out["trans_coverage"] = round(out["translated"] / max(1, out["trans_blocks"]), 4)
    return out


def _translate_probe(settings, docs: list[str], *, per_page: int = 3) -> dict:
    """用**当前路由**重译若干块，与 sidecar 里的既有译文比相似度（文本类对照用）。

    为什么要它：`translate_coverage` 读的是 sidecar（模型无关），只能证明"结构一致"；
    换供应商真正要看的是"同一段原文，两个模型译出来像不像"。这里用 difflib 比例量化，
    阈值 0.75（用户口径），并把两边模型名记下来。
    """
    import difflib
    from zjnote.llm.client import LLM
    from zjnote.reading import translate as T

    # 只取**正文段**做对照：表格/代码/图内标签的 target 往往不是"一段话"，
    # 拿去和模型现译的段落比相似度会得到 0.2 这种噪声（v1.14.0 实测踩过）。
    picks = []
    for doc in docs:
        taken = 0
        for page in PAGES:
            if taken >= per_page:
                break
            side = T.load_overrides(settings, doc, page)
            for b in (side.get("blocks") or []):
                if str(b.get("role") or "") not in ("body", "caption", "heading"):
                    continue
                if b.get("skip_reason"):
                    continue
                src = str(b.get("source") or "").strip()
                tgt = str(b.get("target") or "").strip()
                if len(src) >= 120 and len(tgt) >= 30:
                    picks.append((doc, page, src, tgt))
                    taken += 1
                    if taken >= per_page:
                        break
    if not picks:
        return {"ok": False, "error": "没有可对照的译文（缺 sidecar）", "n": 0}
    sims, rows = [], []
    try:
        with LLM(settings) as llm:
            for doc, page, src, tgt in picks:
                res = llm.chat("translate", [{"role": "user", "content":
                        "把下面这段英文论文原文译成中文，只输出译文：\n" + src[:1200]}])
                # 注意：**不能先 str(res)** —— `Result` 的 repr 带 profile/model 字段，
                # 拿去和目标译文比相似度会得到 0.2 这种假数字（v1.14.0 实测踩过）。
                text = getattr(res, "text", None)
                if text is None:
                    text = res if isinstance(res, str) else str(res)
                sim = round(difflib.SequenceMatcher(None, str(text), tgt).ratio(), 3)
                sims.append(sim)
                rows.append({"doc": doc, "page": page, "sim": sim,
                             "chars": len(str(text))})
        mean = round(sum(sims) / len(sims), 3)
        return {"ok": True, "n": len(sims), "mean_similarity": mean,
                "min": min(sims), "max": max(sims),
                "pass": mean >= 0.75, "rows": rows}
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {str(e)[:160]}", "n": 0}


def _ask_step(settings, *, limit: int = 6) -> dict:
    """问答步骤：走本地 RAG + 引用核验（不依赖外网）。指标只看结构与证据，不评判文风。"""
    from zjnote.rag import answer as A
    rows = []
    try:
        ans = A.ask(settings, QUESTIONS[0], limit=limit)
        d = ans.as_dict() if hasattr(ans, "as_dict") else (ans if isinstance(ans, dict) else {})
        rows.append({"q": QUESTIONS[0][:30], "claims": len(d.get("claims") or []),
                     "evidence": len(d.get("evidence") or []),
                     "refused": bool(d.get("refused")),
                     "confidence": d.get("confidence"),
                     "chars": len(A.answer_text(ans)) if hasattr(A, "answer_text") else 0})
        return {"ok": True, "questions": rows, "claims": rows[0]["claims"],
                "evidence": rows[0]["evidence"], "refused": rows[0]["refused"]}
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {str(e)[:160]}", "questions": rows}


def _recommend_step(settings) -> dict:
    """推荐步骤：优先用当日缓存（不重复抓 arXiv）；没有缓存就明确标 blocked(network)。"""
    from zjnote.recommend import rank
    try:
        r = rank.run_daily(settings, limit=8)
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {str(e)[:160]}", "blocked": "network"}
    if r.get("error"):
        return {"ok": False, "error": r["error"], "blocked": "network"}
    return {"ok": True, "candidates": r.get("candidates"), "items": len(r.get("items") or []),
            "supplement": len(r.get("supplement") or []), "from_cache": r.get("from_cache"),
            "terms": r.get("terms") or []}


def _survey_step(settings) -> dict:
    """综述步骤：只跑**切片构建**（确定性、无 LLM），并检查已有成稿的章节完整度。"""
    from zjnote.survey import slices as S
    try:
        papers = S.load_papers(settings)
        built = S.build_slices(settings, papers, {"min_branch_papers": 6, "max_rep_branch": 40,
                                                  "min_theme_papers": 12})
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {str(e)[:160]}"}
    # 已有综述成稿的章节完整度（有则检查，没有就记 0，不假装）
    md_dir = settings.library_root / "notes" / "surveys"
    files = sorted(md_dir.rglob("*.md")) if md_dir.exists() else []
    sections = ["摘要", "引言", "讨论", "展望", "结论", "参考文献"]
    complete = 0
    if files:
        txt = files[-1].read_text(encoding="utf-8", errors="replace")
        complete = sum(1 for s2 in sections if s2 in txt)
    return {"ok": True, "slices": len(built), "survey_files": len(files),
            "sections_present": complete, "sections_total": len(sections)}


def reproduce(settings, *, label: str = "", docs: list[str] | None = None,
              with_steps: bool = False) -> dict:
    t0 = time.time()
    docs = docs or CORPUS
    rows = [_doc_metrics(settings, d) for d in docs]
    blocks = sum(r["blocks"] for r in rows)
    trans = sum(r["translated"] for r in rows)
    tb = sum(r["trans_blocks"] for r in rows)
    figs = sum(r["figs"] for r in rows)
    fig_texts = sum(r.get("fig_texts") or 0 for r in rows)
    snapped = sum(r["figs_snapped"] for r in rows)
    metrics = {
        "docs": len(rows),
        "layout_blocks": blocks,
        "layout_two_pages": sum(r["col_two"] for r in rows),
        "translate_coverage": round(trans / max(1, tb), 4),
        "figures": figs,
        "figure_snapped": snapped,
        "figure_snap_rate": round(snapped / max(1, fig_texts), 4),
    }
    out = {"label": label, "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
           "seconds": round(time.time() - t0, 1), "route": _route(settings),
           "metrics": metrics, "docs": rows}
    if with_steps:
        # ④ 要求"跑通 layout→translate→figures→ask→recommend→survey"：
        # 后三步单独记，失败不掩盖前三步的确定性指标（各步骤自己带 ok/blocked）。
        tr = _translate_probe(settings, docs)
        ask = _ask_step(settings)
        rec = _recommend_step(settings)
        sur = _survey_step(settings)
        out["steps"] = {"translate_probe": tr, "ask": ask, "recommend": rec, "survey": sur}
        out["metrics"]["translate_similarity"] = (tr.get("mean_similarity") or 0)
        out["metrics"]["ask_claims"] = ask.get("claims") or 0
        out["metrics"]["ask_refused"] = 1 if ask.get("refused") else 0
        out["metrics"]["recommend_items"] = (rec.get("items") or 0) + (rec.get("supplement") or 0)
        out["metrics"]["survey_slices"] = sur.get("slices") or 0
    return out


def compare(runs: list[dict]) -> dict:
    """多次运行的均值/极差（只对数值型指标）。"""
    keys = ["layout_blocks", "translate_coverage", "figures", "figure_snap_rate",
            "ask_claims", "recommend_items", "survey_slices"]
    out = {}
    for k in keys:
        vals = [r["metrics"][k] for r in runs if isinstance(r["metrics"].get(k), (int, float))]
        if not vals:
            continue
        out[k] = {"mean": round(statistics.fmean(vals), 4),
                  "min": round(min(vals), 4), "max": round(max(vals), 4),
                  "range": round(max(vals) - min(vals), 4)}
    return out
