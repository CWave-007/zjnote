#!/usr/bin/env python3
"""50 篇代表文献里的 20 篇分层抽查（v1.19.0，R18-⑤ M6）。

查什么（用户口径："20 篇抽查（尤其是图内文字）"）：
  1. **译文覆盖率**：正文块有译文的比例（跳过参考文献/附录的块不算缺译）；
  2. **图内文字**：每页图区的 `texts` / `translated` / `untranslated`，以及 snap 分布
     （precise/words/vlm/estimate）——"图内文字"按钮能不能稳稳给出结果，看的就是这里；
  3. **巨框守卫**：任何图内文字框在页面上的宽度占比（旧 bug 是 0.403 页宽的一个巨框盖住小字）；
  4. **阅读器结构门**：直接跑 `qa.reader` 的 G2/G4/G5/G7/G8（跨栏混排、句矩形越界、摘要被跳过…）；
  5. 分级抽样：按主题分层，保证覆盖 ≥10 个方向。

用法：
  python3 scripts/spotcheck20.py                 # 抽 20 篇出报告（不写库）
  python3 scripts/spotcheck20.py --n 20 --seed 7
产物：data/qa/spotcheck20.json + notes/reports/spotcheck20.md
"""
from __future__ import annotations

import json
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / ".pylibs"))

from zjnote.config import load_settings          # noqa: E402
from zjnote.qa import reader_gate as RG          # noqa: E402
from zjnote.reading import figures as FIG        # noqa: E402
from zjnote.reading import layout as LAY         # noqa: E402
from zjnote.reading import translate as TR       # noqa: E402

MAX_BOX_AREA = 0.02       # 图内文字框的**面积**上限（页面积比例）。口径见 spotcheck_figs.py：
                          # 单行标签横向 0.3~0.65 页宽是正常的，用面积才抓得住"一大片盖住小字"
MIN_TR_COVER = 0.95       # 正文块译文覆盖率下限


def stratified(docs: list[str], n: int) -> list[str]:
    """按领域分层轮转取 n 篇（保证方向覆盖，而不是全挤在 ml.efficiency）。"""
    buckets: dict[str, list[str]] = defaultdict(list)
    for d in docs:
        buckets[d.split("/")[0]].append(d)
    out: list[str] = []
    keys = sorted(buckets)
    i = 0
    while len(out) < n and any(buckets[k] for k in keys):
        k = keys[i % len(keys)]
        if buckets[k]:
            out.append(buckets[k].pop(0))
        i += 1
    return out[:n]


def doc_stats(s, doc: str) -> dict:
    d1 = LAY.page_blocks(s, doc, 1)
    pages = int(d1.get("pages") or 0)
    tr_pages = sum(1 for p in range(1, pages + 1) if TR.sidecar_path(s, doc, p).is_file())
    # ---- 译文覆盖（抽最多 8 页，含首页、末页、中间两页）
    probe = sorted({1, max(1, pages // 3), max(1, pages // 2), max(1, 2 * pages // 3), pages})
    probe = [p for p in probe if 1 <= p <= pages][:8]
    body = miss = skipped = 0
    for p in probe:
        f = TR.sidecar_path(s, doc, p)
        if not f.is_file():
            continue
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        for b in d.get("blocks") or []:
            if (b.get("role") or "") not in ("body", "heading", "title", "abstract"):
                continue
            body += 1
            if str(b.get("target") or "").strip():
                continue
            if b.get("skip_reason") or b.get("skipped"):
                skipped += 1
                continue
            miss += 1
    cover = (body - miss - skipped) / body if body else 1.0
    # ---- 图内文字（遍历全部图区 sidecar）
    figs = texts = translated = untrans = 0
    max_w = max_area = 0.0
    snap_kinds: dict[str, int] = defaultdict(int)
    fig_pages = 0
    fig_dir = Path(s.data_dir) / "figures" / doc.replace("/", "__")
    for f in sorted(fig_dir.glob("p*.zh.json")):
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        regs = d.get("regions") or []
        if not regs:
            continue
        fig_pages += 1
        for r in regs:
            figs += 1
            ss = r.get("snap_stats") or {}
            for k in ("precise", "words", "vlm", "estimate", "ocr"):
                if ss.get(k):
                    snap_kinds[k] += int(ss.get(k) or 0)
            for t in r.get("texts") or []:
                texts += 1
                if str(t.get("target") or "").strip():
                    translated += 1
                else:
                    untrans += 1
                bx = t.get("box_page") or []
                if len(bx) == 4:
                    w = float(bx[2]) - float(bx[0])
                    max_w = max(max_w, w)
                    # 与 spotcheck_figs 同口径：只对短标签（≤40 字）计面积，长句占大片是正常的
                    if len(str(t.get("source") or "").strip()) <= 40:
                        max_area = max(max_area, w * (float(bx[3]) - float(bx[1])))
    return {
        "doc": doc, "pages": pages, "translated_pages": tr_pages,
        "body_blocks": body, "missing": miss, "skipped": skipped,
        "cover": round(cover, 4),
        "fig_regions": figs, "fig_pages": fig_pages, "fig_texts": texts,
        "fig_translated": translated, "fig_untranslated": untrans,
        "fig_cover": round(translated / texts, 4) if texts else 1.0,
        "max_box_w": round(max_w, 4), "max_box_area": round(max_area, 5),
        "snap": dict(snap_kinds),
    }


def main() -> int:
    n = 20
    for a in sys.argv:
        if a.startswith("--n="):
            n = int(a.split("=", 1)[1])
        elif a.startswith("--n"):
            pass
    if "--n" in sys.argv:
        n = int(sys.argv[sys.argv.index("--n") + 1])
    s = load_settings()
    docs = (ROOT / "data" / "qa" / "translate50.txt").read_text(encoding="utf-8").split()
    pick = stratified(docs, n)
    rows, failures = [], []
    for _i, d in enumerate(pick, 1):
        try:
            st = doc_stats(s, d)
        except Exception as e:                                  # noqa: BLE001
            failures.append(f"{d}: 量测异常 {type(e).__name__}: {e}")
            continue
        print(f"  [{_i}/{len(pick)}] {d} 页={st['pages']} 覆盖={st['cover']:.1%} "
              f"图文字={st['fig_texts']}", flush=True)
        rows.append(st)
        if st["cover"] < MIN_TR_COVER:
            failures.append(f"{d}: 译文覆盖 {st['cover']:.1%} < {MIN_TR_COVER:.0%}"
                            f"（缺 {st['missing']}/{st['body_blocks']}）")
        if st["fig_texts"] and st["fig_cover"] < 0.98:
            failures.append(f"{d}: 图内文字译文 {st['fig_translated']}/{st['fig_texts']}")
        if st["max_box_area"] > MAX_BOX_AREA:
            failures.append(f"{d}: 图内文字框面积 {st['max_box_area']:.4f} 页² > {MAX_BOX_AREA}")
    # ---- 阅读器结构门（G2/G4/G5/G7/G8）
    # 阅读器结构门只在**前 5 篇**上跑：G 门会按页重算版面（不是读缓存），20 篇 × 8 页实测
    # 要半小时以上；结构口径在 `qa reader` 里已对 EXPECT 文档全量跑过，这里只是抽检。
    # `--no-rg` 跳过阅读器结构门：G 门会按页**重算**版面（不是读缓存）+ 渲染，
    # 20 篇 × 8 页实测要半小时以上；结构口径由 `qa reader`（accept 的第 7 门）全量覆盖。
    rg_pick = [] if "--no-rg" in sys.argv else pick[:5]
    try:
        rg = RG.check(s, rg_pick) if rg_pick else {"failures": []}
        rg_fail = list(rg.get("failures") or [])
    except Exception as e:                                      # noqa: BLE001
        rg_fail = [f"reader_gate 异常 {type(e).__name__}: {e}"]
    if rg_fail:
        failures.extend(f"reader: {x}" for x in rg_fail[:10])
    out = {"version": "1.19.0", "sampled": len(rows), "rows": rows,
           "failures": failures, "pass": not failures,
           "reader_gate": {"failures": len(rg_fail)}}
    (ROOT / "data" / "qa" / "spotcheck20.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    # markdown
    lines = ["# 20 篇分层抽查（v1.19.0，R18-⑤ M6）", "",
             f"抽 {len(rows)} 篇（按领域轮转），阈值：译文覆盖 ≥{MIN_TR_COVER:.0%}、"
             f"图内文字译出 ≥98%、实测框面积 ≤{MAX_BOX_AREA} 页²。", "",
             "| 文献 | 页 | 已译页 | 正文块 | 缺译 | 覆盖 | 图区 | 图内文字 | 译出 | 最大框宽 | snap |",
             "|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in rows:
        lines.append(f"| `{r['doc']}` | {r['pages']} | {r['translated_pages']} | "
                     f"{r['body_blocks']} | {r['missing']} | {r['cover']:.1%} | "
                     f"{r['fig_regions']} | {r['fig_texts']} | {r['fig_translated']} | "
                     f"{r['max_box_w']:.3f} | {r['snap']} |")
    lines += ["", f"**结论：{'PASS' if not failures else 'FAIL'}**（{len(failures)} 项）", ""]
    lines += [f"- {x}" for x in failures[:30]]
    (ROOT / "notes" / "reports" / "spotcheck20.md").write_text("\n".join(lines) + "\n",
                                                              encoding="utf-8")
    print(json.dumps({"pass": not failures, "sampled": len(rows), "failures": failures[:10]},
                     ensure_ascii=False))
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
