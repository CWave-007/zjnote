#!/usr/bin/env python3
"""RAG 检索体检（v1.11.0，R8）：不调 LLM，纯检索口径，秒级可复跑。

为什么单独做：本项目没有向量通道（DeepSeek 无 embeddings，接口预留），
召回全靠 **FTS5 BM25 + 中文 gram + 短查询 LIKE 兜底 + 来源权重/论文聚合/多样性**。
那就必须有一个**可复跑的基线**，否则"检索好不好"只能靠感觉。

口径（三条）
1. **hit@k**：用库里真实论文的标题/术语造查询，期望命中该文档 → 统计 top-k 是否含它；
2. **锚点完整**：命中条目必须带 doc_id + page（能跳阅读器核对），否则算坏条目；
3. **拒答代理**：3 条"库里肯定没有"的查询（生造术语），命中数应为 0 或极低分。

用法：
  `python3 scripts/rag_eval.py --n 20 --k 5 [--json out.json]`      # 标题召回体检
  `python3 scripts/rag_eval.py --semantic --k 3 [--json out.json]`   # 中文语义/跨语言子集（v1.12.0）
"""
from __future__ import annotations

import argparse
import json
import random
import re
from pathlib import Path

from zjnote.config import load_settings
from zjnote.core import store
from zjnote.rag import retrieve


def _pick_docs(settings, n: int) -> list[dict]:
    c = store.connect(settings)
    rows = c.execute(
        "SELECT doc_id, title FROM documents WHERE title IS NOT NULL AND length(title) > 12"
        " ORDER BY random() LIMIT ?", (n,)).fetchall()
    return [dict(r) for r in rows]


def _query_from_title(title: str) -> str:
    t = re.sub(r"[\\[\\](){}<>|/\\\\]", " ", title)
    t = re.sub(r"\\s+", " ", t).strip()
    words = t.split(" ")
    return " ".join(words[:9])


NEGATIVE = [
    "quantum entanglement of molten cheese lattice",
    "bafflegab zorblax hyperthreaded teapot",
    "unobtainium-based cold fusion packet scheduler",
]


# 语义 / 跨语言子集（v1.12.0，Q1）：**中文提问 → 英文论文**。
# 这是本项目检索栈的已知弱项（无向量通道，BM25 靠中文 gram 命中英文正文），
# 所以必须有固定子集、固定期望文档，才能"改前改后同尺子量"。
# expect 里任一 doc_id 进 top-k 即算命中；判定依据是**论文标题与问题主题相符**（可人工复核）。
SEMANTIC = [
    {"q": "光互连在 AI 数据中心里怎么降功耗",
     "expect": ["optical-interconnect/m3f.6"], "why": "Optical Switching for AI Factories"},
    {"q": "co-packaged optics 的封装与散热挑战",
     "expect": ["optical-interconnect/th3c.2", "optical-interconnect/th1d.3",
                "optical-interconnect/th2a.13"], "why": "CPO/玻璃波导/微梳 三篇均在讲封装"},
    {"q": "光交换机的调度算法有哪些",
     "expect": ["optical-interconnect/th2a.35"], "why": "HOCSS 光路交换机调度器"},
    {"q": "什么是 NPO 近封装光学",
     "expect": ["optical-interconnect/w1b.5"], "why": "面向 NPO/CPO 的 VCSEL"},
    {"q": "AI 集群里 GPU 之间怎么做参数同步",
     "expect": ["model-perf/2507.04786"], "why": "Demystifying NCCL"},
    {"q": "silicon photonics 激光器集成方案",
     "expect": ["optical-interconnect/th4b.3", "optical-interconnect/m4d.2",
                "optical-interconnect/th4a.4"], "why": "硅光调制/键合集成"},
    {"q": "数据中心网络的拥塞控制",
     "expect": ["dc-network/2504.17307"], "why": "可扩展软件传输层（GPU 网络）"},
    {"q": "大模型推理的显存瓶颈怎么缓解",
     "expect": ["dc-network/2401.02669"], "why": "Infinite-LLM 长上下文服务"},
]


def _semantic(s, k: int) -> dict:
    """跑语义子集：返回每条的命中/名次/最高分，以及 hit@k。"""
    rows, hit = [], 0
    for item in SEMANTIC:
        try:
            hits = retrieve.search(s, item["q"], limit=k)
        except Exception as e:
            rows.append({"q": item["q"], "error": f"{type(e).__name__}: {e}"})
            continue
        ids = [h.get("doc_id") for h in hits]
        # v1.39.0：**按 paper_id 比对，不按整条 doc_id 比对**。
        # 原因：`expect` 里写的是 2026-11-01 那轮的 doc_id（`optical-interconnect/m3f.6`），
        # 而 2026-11 的目录重组（rehome）把域目录改名成了 `optics.switching` / `net.*` / `ml.*`，
        # 于是整条串永远对不上 → 2026-11-21 实测语义子集打出 **0/8**，
        # 但 top1 命中的恰恰就是那篇论文（`optics.switching/m3f.6`）。
        # 那是**测试脚本的期望过期**，不是召回退化。论文的身份是 paper_id（`m3f.6`），
        # 域目录只是组织方式，所以这里按 paper_id 比对。
        def _pid(x: str) -> str:
            return str(x or "").split("/")[-1]
        exp = set(item["expect"])
        exp_pid = {_pid(x) for x in item["expect"]}
        rank = None
        for i, did in enumerate(ids, start=1):
            if did in exp or _pid(did) in exp_pid:
                rank = i
                break
        ok = rank is not None
        hit += 1 if ok else 0
        rows.append({"q": item["q"], "why": item["why"], "hit": ok, "rank": rank,
                     "top_score": round(float((hits[0].get("score") if hits else 0) or 0), 3),
                     "top": [{"doc_id": h.get("doc_id"), "page": h.get("page"),
                              "score": round(float(h.get("score") or 0), 3),
                              "title": (h.get("title") or "")[:70]} for h in hits]})
    return {"k": k, "hit": hit, "n": len(SEMANTIC),
            "recall": round(hit / max(1, len(SEMANTIC)), 3), "rows": rows}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=20)
    ap.add_argument("--k", type=int, default=5)
    ap.add_argument("--json", default="")
    ap.add_argument("--semantic", action="store_true",
                    help="只跑 8 条中文语义/跨语言子集（v1.12.0，Q1）")
    a = ap.parse_args()
    s = load_settings()
    if a.semantic:
        sem = _semantic(s, a.k)
        print(f"语义子集 hit@{a.k}: {sem['hit']}/{sem['n']} = {sem['recall']*100:.1f}%")
        for r in sem["rows"]:
            print(f"  {'✓' if r.get('hit') else '✗'} rank={r.get('rank')} "
                  f"top={r.get('top_score')} 《{r['q']}》")
        if a.json:
            Path(a.json).write_text(json.dumps(sem, ensure_ascii=False, indent=2), encoding="utf-8")
            print("JSON →", a.json)
        return 0
    docs = _pick_docs(s, a.n)
    rows, hit = [], 0
    for d in docs:
        q = _query_from_title(d["title"])
        try:
            hits = retrieve.search(s, q, limit=a.k)
        except Exception as e:                     # 检索异常要显式报，不吞
            rows.append({"doc": d["doc_id"], "q": q, "error": f"{type(e).__name__}: {e}"})
            continue
        ids = [h.get("doc_id") for h in hits]
        ok = d["doc_id"] in ids
        # 锚点完整性：必须能回到来源。note 类块没有页码，用 kind 区分；
        # 其余（pdf 块）必须同时有 doc_id + page，否则算"坏条目"（无法跳阅读器核对）。
        def _anchored(h):
            if not h.get("doc_id"):
                return False
            kind = (h.get("kind") or h.get("source_type") or "")
            # 笔记与综述都是**库内自产文本**，本来就没有 PDF 页码：有 doc_id 即可回溯
            if kind in ("note", "survey"):
                return True
            return bool(h.get("page"))
        anchored = all(_anchored(h) for h in hits) if hits else False
        hit += 1 if ok else 0
        rows.append({"doc": d["doc_id"], "q": q, "hit": ok, "rank": (ids.index(d["doc_id"]) + 1) if ok else None,
                     "hits": len(hits), "anchored": anchored})
    # 生造查询：检索层没有分数阈值（BM25 总会返回东西），这里只记录**数量与最高分**，
    # 真正的"拒答正确性"由 `answer.ask()`（无据拒答）决定——见报告里的说明，不在这里冒充。
    neg = []
    for q in NEGATIVE:
        try:
            hits = retrieve.search(s, q, limit=a.k)
        except Exception:
            hits = []
        top = max([float(h.get("score") or h.get("bm") or 0) for h in hits] or [0])
        neg.append({"q": q, "hits": len(hits), "top_score": round(top, 3)})
    recall = hit / max(1, len(rows))
    bad_anchor = sum(1 for r in rows if r.get("anchored") is False)
    neg_hits = sum(1 for n in neg if n["hits"] > 0)   # 仅记录：检索层无阈值，命中不代表答得出
    report = {"n": len(rows), "k": a.k, "hit": hit, "recall_at_k": round(recall, 3),
              "bad_anchor": bad_anchor, "negative_queries": neg, "negative_with_hits": neg_hits,
              "rows": rows}
    print(f"hit@{a.k}: {hit}/{len(rows)} = {recall*100:.1f}%  | 坏条目 {bad_anchor}  | "
          f"生造查询有命中 {neg_hits}/{len(neg)}")
    if a.json:
        Path(a.json).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print("JSON →", a.json)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
