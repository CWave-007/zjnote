#!/usr/bin/env python3
"""W18 学科分类体检（v1.13.0）：人工标注样张 + 库内覆盖率，**不调 LLM**。

三类断言：
  1. **标注样张 top1**：12 条"标题+摘要 → 期望方向/一级"（人工按标题判断，可复核），
     命中 ≥9 条（75%）；
  2. **库内覆盖率**：随机 20 篇有标题的文献里，落到"方向"或"一级（方向待定）"的比例 ≥85%
     —— "全落待定"说明关键词体系没铺到位，不是"稳妥"；
  3. **无笔记必待定**：`has_notes=False` 时必须 `status != classified`
     （用户第 4① 条：没有直观信息就先待定，不许硬分）。

用法：`PYTHONPATH=.pylibs:. python3 scripts/qa_taxonomy.py [--json out.json]`
"""
from __future__ import annotations

import argparse
import json
import random
from pathlib import Path

from zjnote.config import load_settings
from zjnote.core import store
from zjnote.ingest import taxonomy as T

ROOT = Path(__file__).resolve().parent.parent

# 人工标注（按标题可复核）：期望 topic，或 None 表示"只要求落到一级"
LABELS = [
    ("Cross-Backend QIEO: Universal Runtime Portability across OpenMP 5, CUDA, HIP, and Multi-Language Interfaces",
     "runtime for quantum-inspired evolutionary algorithms with CUDA, HIP and OpenMP backends", "hpc.heterogeneous"),
    ("Infinite-LLM: Efficient LLM Service for Long Context with Distributed Attention",
     "LLM serving with KV cache and distributed attention", "ml.efficiency"),
    ("MoE-Hub: Taming Software Complexity for Seamless MoE Overlap",
     "expert parallel communication overlap for mixture of experts", "ml.efficiency"),
    ("Co-Packaged Optics for AI Datacenters: Power Budget and Thermal Challenges",
     "co-packaged optics optical engine with silicon photonics", "optics.cpo"),
    ("A 61-port fan-shaped Ge-on-Si photodetector array",
     "silicon photonics photodetector array for optical interconnect", "optics.cpo"),
    ("400 Gb/s PAM4 transmission with a silicon Mach-Zehnder modulator",
     "intensity modulation PAM4 optical link with DSP equalization", "optics.transmission"),
    ("O-band silicon photonics 2x2x2 polarization diversity optical switch",
     "optical switch with polarization diversity for optical networks", "optics.switching"),
    ("FAST: An Efficient Scheduler for All-to-All GPU Communication",
     "collective communication all-to-all scheduling in datacenter fabric", "net.dc-network"),
    ("An Extensible Software Transport Layer for GPU Networking",
     "RDMA transport congestion control for datacenter network", "net.dc-network"),
    ("Calibrating the Checksum: An Empirical False-Positive Bound for One-Sided ABFT on bfloat16 GEMM",
     "fault injection and checksum bound for GPU GEMM training", "ml.efficiency"),
    ("Revisiting Reliability in Large-Scale Machine Learning Training Systems",
     "fault injection reliability at scale in LLM training clusters", "ml.efficiency"),
    ("Wind farm layout optimization with a quantum-inspired evolutionary algorithm",
     "evolutionary optimization benchmark on wind farm layout", "math.optimization"),
]


def _abstract(conn, doc_id: str, n: int = 3) -> str:
    """取前 n 个块当"摘要代理"。

    为什么不止取第 1 块：不少 PDF 的第 1 块是期刊页眉/参考文献残留，只有几百字且没有主题词，
    用它会低估分类覆盖率（实测 65% vs 真实水平）。真实导入流程会拿到整篇全文/精读，取样更充分。
    """
    rows = conn.execute(
        "SELECT text FROM chunks WHERE doc_id=? AND kind!='meta' ORDER BY page, char_start LIMIT ?",
        (doc_id, n)).fetchall()
    return " ".join((dict(r)["text"] or "") for r in rows)[:3000]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=20)
    ap.add_argument("--json", default="")
    a = ap.parse_args()
    s = load_settings()
    # 1) 标注样张
    rows, hit = [], 0
    for title, abstract, want in LABELS:
        r = T.classify(title=title, abstract=abstract)
        ok = (r.get("topic") == want)
        hit += 1 if ok else 0
        rows.append({"title": title[:60], "want": want, "got": r.get("topic"),
                     "status": r.get("status"), "conf": r.get("confidence"), "ok": ok})
    print(f"W18-1 标注样张 top1：{hit}/{len(LABELS)}（阈值 ≥9）")
    for x in rows:
        print(f"  {'✓' if x['ok'] else '✗'} want={x['want']:22} got={str(x['got']):22} "
              f"{str(x['status']):12} conf={x['conf']} | {x['title'][:44]}")
    # 2) 库内覆盖率
    conn = store.connect(s)
    docs = [dict(r) for r in conn.execute(
        "SELECT doc_id,title FROM documents WHERE title IS NOT NULL AND length(title)>12"
        " ORDER BY random() LIMIT ?", (a.n,))]
    cov_n = cov_ok = 0
    samples = []
    for d in docs:
        r = T.classify(title=d["title"], abstract=_abstract(conn, d["doc_id"]))
        cov_n += 1
        if r.get("status") in ("classified", "pending_topic"):
            cov_ok += 1
        samples.append({"doc": d["doc_id"], "status": r.get("status"),
                        "topic": r.get("topic"), "field": r.get("field"),
                        "conf": r.get("confidence"), "title": d["title"][:50]})
    conn.close()
    cov = cov_ok / max(1, cov_n)
    print(f"W18-2 库内覆盖率：{cov_ok}/{cov_n} = {cov*100:.0f}%（阈值 ≥85%）")
    for x in samples[:8]:
        print(f"   {str(x['status']):13} {str(x['topic'] or x['field']):22} "
              f"conf={x['conf']} | {x['title']}")
    # 3) 无笔记必待定
    r0 = T.classify(title="Some paper about optics", abstract="", has_notes=False)
    no_note_ok = r0.get("status") != "classified"
    print(f"W18-3 无笔记必待定：{no_note_ok}（status={r0.get('status')}）")
    ok = (hit >= 9) and (cov >= 0.85) and no_note_ok
    print("W18 判定：", "PASS" if ok else "FAIL")
    if a.json:
        Path(a.json).write_text(json.dumps(
            {"labels": rows, "label_hit": hit, "coverage": round(cov, 3),
             "samples": samples, "no_note_ok": no_note_ok, "pass": ok},
            ensure_ascii=False, indent=1), encoding="utf-8")
        print("JSON →", a.json)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
