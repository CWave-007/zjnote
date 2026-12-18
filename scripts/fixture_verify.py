#!/usr/bin/env python3
"""典型案例精细验证（v1.27.0，用户要求：先小样本逐图/逐字节确认，再做全量 A/B）。

对每个 fixture 页：
  ① **性能**：清掉该页块缓存后量 `page_blocks` 冷耗时（对照 v1.26 基线）；
  ② **几何**：每张卡的 idx / kind / rect / crop_mode；
  ③ **裁图**：crop PNG 的尺寸与字节数（供视觉子代理逐图判定）；
  ④ **图内文字逐条比对**：与基线侧车比较 `source` 集合（丢失/新增）、译文覆盖、
     并按"原文→译文"逐条打印，便于人工/视觉核对是否对得上。

用法：
  python3 scripts/fixture_verify.py --baseline data/qa/figtext_ab/v127-before-figures \
      --out data/qa/fixture_verify.json [--analyze]
  --analyze 会先对每页跑一次 `figures.analyze_page(force=True)`（会写侧车）
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / ".pylibs"))

from zjnote.config import load_settings      # noqa: E402
from zjnote.core import store               # noqa: E402
from zjnote.reading import figures as F     # noqa: E402
from zjnote.reading import layout as L      # noqa: E402

FIXTURES = [
    ("math.optimization/2609.30914", 6, "QIEO p6：TABLE VI 不该成卡；Fig.2/Fig.3 各 1 卡"),
    ("math.optimization/2609.30914", 7, "QIEO p7：TABLE IX 不该成卡"),
    ("ml.efficiency/2609.30998", 6, "PipeDRAM p6：fig5 绑定正确（无 两次比对不一致 ）"),
    ("ml.efficiency/2609.30998", 8, "PipeDRAM p8：fig7 裁图不该含正文/算法"),
    ("ml.efficiency/2609.30998", 12, "PipeDRAM p12：fig10 要抓全（含图体）"),
    ("ml.efficiency/2609.30998", 13, "PipeDRAM p13：fig11 至少要出 1 张卡"),
    ("ml.compression/2609.36763", 1, "SCORAS 首页：标题不判表格、作者/摘要不合并"),
    ("ml.compression/2609.36763", 4, "SCORAS p4：fig1 正常（无 两次比对不一致 ）"),
    ("ml.compression/2609.36763", 10, "SCORAS p10：折线图要抓全（含图体）"),
    ("ml.compression/2609.36763", 11, "SCORAS p11：fig3 不该框 TABLE II"),
    ("ml.hardware/2609.36111", 3, "DDR5 p3：fig2 顶部不被切"),
]


def _read_sidecar(base: Path, doc: str, page: int) -> dict | None:
    p = base / doc.replace("/", "__") / f"p{page}.zh.json"
    if not p.is_file():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None


def _texts(j: dict | None) -> list[dict]:
    out = []
    for r in (j or {}).get("regions") or []:
        for t in r.get("texts") or []:
            out.append({"src": str(t.get("source") or ""), "tgt": str(t.get("target") or ""),
                        "snap": str(t.get("snap") or "")})
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--baseline", default="data/qa/figtext_ab/v127-before-figures")
    ap.add_argument("--out", default="data/qa/fixture_verify.json")
    ap.add_argument("--analyze", action="store_true")
    # --fresh：**只清 blocks_json**（保留 lines_json！），强制该页按当前代码重算块。
    # 这是"逐页验证规则"的正确做法；绝不要 DELETE 整行（见下方注释与 memory/errors E105）。
    ap.add_argument("--fresh", action="store_true")
    args = ap.parse_args()
    s = load_settings()
    base = (ROOT / args.baseline) if not Path(args.baseline).is_absolute() else Path(args.baseline)
    rows = []
    for doc, page, label in FIXTURES:
        row: dict = {"doc": doc, "page": page, "label": label}
        if args.fresh:
            try:
                conn = store.connect(s)
                try:
                    # 只置空 blocks_json（派生的块缓存），**保留 lines_json**（版面真源）
                    conn.execute("UPDATE page_layout SET blocks_json=NULL WHERE doc_id=? AND page=?",
                                 (doc, page))
                    conn.commit()
                finally:
                    conn.close()
            except Exception:
                pass
        # ① 稳态耗时（**不要**删 page_layout 行来"制造冷启动"：那一行同时存 lines_json，
        #    删了等于毁掉该页版面数据。实测 2026-11-08 误删 11 页，已用 `index reflow` 修回。）
        t0 = time.time()
        pb = L.page_blocks(s, doc, page)
        row["blocks_seconds_warm"] = round(time.time() - t0, 3)
        cards = [{"idx": (b.get("fig") or {}).get("idx"), "kind": (b.get("fig") or {}).get("kind"),
                  "rect": {k: round(float((b.get("fig") or {}).get(k) or 0), 3)
                           for k in ("x0", "y0", "x1", "y1")},
                  "crop": (b.get("fig") or {}).get("crop_mode")}
                 for b in (pb.get("blocks") or []) if (b.get("fig") or {}).get("idx") is not None]
        row["cards"] = cards
        # ② 可选：重算侧车
        if args.analyze:
            from zjnote.llm.client import LLM
            t1 = time.time()
            try:
                with LLM(s) as llm:
                    F.analyze_page(s, llm, doc, page, translate=True, force=True)
            except Exception as e:                       # noqa: BLE001
                row["analyze_error"] = f"{type(e).__name__}: {e}"
            row["analyze_seconds"] = round(time.time() - t1, 2)
        # ③ 侧车逐条比对（before = 备份；after = 当前）
        jb = _read_sidecar(base, doc, page)
        ja = _read_sidecar(ROOT / "data" / "figures", doc, page)
        tb, ta = _texts(jb), _texts(ja)
        sb, sa = {t["src"] for t in tb if t["src"]}, {t["src"] for t in ta if t["src"]}
        row["before"] = {"regions": len((jb or {}).get("regions") or []), "texts": len(tb),
                         "translated": sum(1 for t in tb if t["tgt"].strip()),
                         "zh_chars": sum(1 for t in tb for c in t["tgt"] if "\u4e00" <= c <= "\u9fff")}
        row["after"] = {"regions": len((ja or {}).get("regions") or []), "texts": len(ta),
                        "translated": sum(1 for t in ta if t["tgt"].strip()),
                        "zh_chars": sum(1 for t in ta for c in t["tgt"] if "\u4e00" <= c <= "\u9fff")}
        row["lost_sources"] = sorted(sb - sa)[:12]
        row["added_sources"] = sorted(sa - sb)[:12]
        row["sample_pairs"] = [{"src": t["src"][:60], "tgt": t["tgt"][:60]} for t in ta[:6]]
        crops = sorted((ROOT / "data" / "figures" / doc.replace("/", "__")).glob(f"p{page}_*.png"))
        row["crops"] = [{"file": p.name, "bytes": p.stat().st_size} for p in crops]
        rows.append(row)
        print(json.dumps(row, ensure_ascii=False)[:1200], flush=True)
    out = (ROOT / args.out) if not Path(args.out).is_absolute() else Path(args.out)
    out.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    print("[done]", out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
