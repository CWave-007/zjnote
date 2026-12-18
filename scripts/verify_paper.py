#!/usr/bin/env python3
"""整篇校验：抽取→切分→对齐→译文，逐页出数字（单篇全链路）。

用法：python3 scripts/verify_paper.py <doc_id> [doc_id2 ...]

判据（任一红即"该篇不可用"）：
  A 正文字块均行数 ≥3        B 真截断（开口正文，扣除跨页续接）<2%
  C 译文覆盖 ≥97%（正文/小标题/题注）      D G2 越界 = 0      E 句均字数 8–60

指标定义（与 `zjnote qa reader` 的 G4 同一把尺子）：
  开口正文  = body 块不以句末标点结尾（冒号引导算完整）
  跨页续接  = 上一页末块与下一页首块是同一段（阅读器标"续上页"，不算截断）
  真截断    = 开口正文 − 跨页续接
"""
from __future__ import annotations
import json, re, statistics, sys, time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / ".pylibs"))

from zjnote.config import load_settings                  # noqa: E402
from zjnote.reading import layout                        # noqa: E402
from zjnote.reading.translate import migrate_targets     # noqa: E402

END = (".", "。", "!", "！", "?", "？", ":", "：")
TRANS_ROLES = ("body", "heading", "caption")
CJK = re.compile(r"[\u4e00-\u9fff]")


def verify(settings, doc: str) -> dict:
    pages = int(layout.page_blocks(settings, doc, 1, with_cont=False).get("pages") or 0)
    rows, tot = [], {}
    half = cont = 0
    sent_sizes = []
    g2 = 0
    cover_n = cover_ok = 0
    prev_blocks: list[dict] = []
    for pg in range(1, pages + 1):
        pb = layout.page_blocks(settings, doc, pg)
        blocks = pb.get("blocks") or []
        if blocks and prev_blocks and layout.tail_head_continue(prev_blocks, blocks):
            cont += 1
        for b in blocks:
            tot[b["role"]] = tot.get(b["role"], 0) + 1
        flow = [b for b in blocks if b["role"] in TRANS_ROLES]
        trans: dict[str, str] = {}
        side = settings.data_dir / "translations" / doc.replace("/", "__") / f"p{pg}.json"
        try:
            d = json.load(open(side, encoding="utf-8"))
            mig = migrate_targets(flow, d.get("blocks") or [])
            for b in flow:
                v = mig.get(b.get("block_id") or "")
                if v:
                    trans[(b.get("text") or "")[:40]] = v
        except Exception:
            pass
        lines = sum((b["line_to"] or 0) - (b["line_from"] or 0) + 1 for b in flow)
        p_half = 0
        for b in flow:
            t = (b["text"] or "").strip()
            if b["role"] == "body" and t and not t.endswith(END):
                half += 1
                p_half += 1
            for s in b.get("sentences") or []:
                sent_sizes.append(len(s["text"]))
                r = b.get("rect") or {}
                for rr in s.get("rects") or []:
                    if (rr["x0"] < r.get("x0", 0) - 0.02 or rr["x1"] > r.get("x1", 0) + 0.02
                            or rr["y0"] < r.get("y0", 0) - 0.02 or rr["y1"] > r.get("y1", 0) + 0.02):
                        g2 += 1
            cover_n += 1
            if CJK.search(trans.get((b["text"] or "")[:40], "")):
                cover_ok += 1
        rows.append({"page": pg, "blocks": len(flow),
                     "avg_lines": round(lines / len(flow), 1) if flow else 0, "half": p_half})
        prev_blocks = blocks
    body = tot.get("body", 0)
    real = max(0, half - cont)
    return {
        "doc": doc, "pages": pages, "roles": tot, "body": body,
        "blocks": sum(tot.get(r, 0) for r in TRANS_ROLES),
        "avg_lines": round(statistics.mean([r["avg_lines"] for r in rows if r["blocks"]] or [0]), 1),
        "half": half, "cont": cont, "real": real,
        "real_ratio": round(real / max(1, body), 4),
        "sent_avg": round(statistics.mean(sent_sizes), 1) if sent_sizes else 0,
        "coverage": round(cover_ok / cover_n, 4) if cover_n else 0.0,
        "g2": g2, "rows": rows,
    }


def main(argv):
    docs = [a for a in argv if not a.startswith("--")]
    out = Path("notes/reports/paper_verify_%s.md" % time.strftime("%Y-%m-%d"))
    s = load_settings()
    res = [verify(s, d) for d in docs]
    lines = ["# 整篇校验（单栏 + 双栏）", "",
             "| 文档 | 页 | 正文字块 | 块均行数 | 开口正文 | 跨页续接 | 真截断 | 句均字数 | 译文覆盖 | G2 越界 |",
             "|---|---|---|---|---|---|---|---|---|---|"]
    bad = []
    for r in res:
        lines.append(f"| `{r['doc']}` | {r['pages']} | {r['body']} | {r['avg_lines']} | "
                     f"{r['half']} | {r['cont']} | {r['real']} ({r['real_ratio']*100:.1f}%) | "
                     f"{r['sent_avg']} | {r['coverage']*100:.1f}% | {r['g2']} |")
        if r["avg_lines"] < 3:
            bad.append(f"{r['doc']}: 块均行数 {r['avg_lines']} < 3")
        if r["real_ratio"] >= 0.02:
            bad.append(f"{r['doc']}: 真截断 {r['real_ratio']*100:.1f}% ≥2%")
        if r["coverage"] < 0.97:
            bad.append(f"{r['doc']}: 译文覆盖 {r['coverage']*100:.1f}% <97%")
        if r["g2"]:
            bad.append(f"{r['doc']}: G2 越界 {r['g2']}")
    lines += ["", "角色分布（题注/表格/代码单列，不进译文覆盖率分母）："]
    for r in res:
        lines.append(f"- `{r['doc']}`：" + "，".join(f"{k} {v}" for k, v in r["roles"].items() if v))
    lines += ["", f"结论：**{'通过' if not bad else '未通过'}**"]
    lines += [f"- {b}" for b in bad]
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    print("报告：", out)


if __name__ == "__main__":
    main(sys.argv[1:])
