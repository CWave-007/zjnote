#!/usr/bin/env python3
"""清理 published 误判（v1.19.0，R18-④ W48 精度）。

对已写 `meta.json.published` 的条目做一次**venue 合法性复核**：不合格的回退
（published 清空、venue 还原成 `venue_preprint`、索引同步），并打印明细。
"""
from __future__ import annotations
import json, re, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / ".pylibs"))
from zjnote.config import load_settings
from zjnote.core import store
# P1-9b：脚本隔离守卫（读真实库允许；写真实库需 --allow-real，见 scripts/_guard.py）
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: E402

BAD = re.compile(r"^(authorized\s+licensed|downloaded\s+on|ieee$|acm$|©|\(c\)|all\s+rights|"
                 r"personal\s+use|digital\s+object|doi\b|https?://)", re.I)
WORD = re.compile(r"(conference|symposium|workshop|transactions|journal|letters|express|"
                  r"proceedings|magazine|review|communications|optics|photonics|nature|"
                  r"science|advances|ppopp|sigcomm|asplos|isca|micro|hpca|osdi|nsdi|eurosys|"
                  r"neurips|icml|iclr|cvpr|aaai|jmlr|mlsys|dac|ofc|cleo|ecoc)", re.I)


def main() -> int:
    # P1-9b：默认 dry-run（只打印将回退的条目）；--apply 才写 meta.json / 索引
    apply_ = "--apply" in sys.argv
    allow_real = "--allow-real" in sys.argv
    _guard.gate_write("fix_published_falsepos", write=apply_, allow_real=allow_real)
    s = load_settings()
    conn = store.connect(s, readonly=not apply_)  # dry-run 连"可写打开"都不做
    ok = reverted = 0
    detail = []
    for mp in Path(s.papers_dir).rglob("meta.json"):
        try:
            m = json.loads(mp.read_text(encoding="utf-8"))
        except Exception:
            continue
        p = m.get("published") or {}
        if p.get("status") != "published":
            continue
        v = str(p.get("venue") or "")
        if (len(v) >= 8 and not BAD.match(v) and WORD.search(v)):
            ok += 1
            continue
        m["published"] = {**p, "status": "rejected", "reject_reason": f"venue 不合法: {v[:40]}"}
        m["venue"] = m.get("venue_preprint") or m.get("venue") or "arXiv"
        did = f"{mp.parent.parent.name}/{mp.parent.name}"
        if apply_:
            mp.write_text(json.dumps(m, ensure_ascii=False, indent=2), encoding="utf-8")
            conn.execute("UPDATE documents SET venue=? WHERE doc_id=?", (m["venue"], did))
        reverted += 1
        detail.append((did[:40], v[:40]))
    if apply_:
        conn.commit()
    conn.close()
    print(json.dumps({"applied": apply_, "ok": ok, "reverted": reverted, "detail": detail},
                     ensure_ascii=False, indent=1)[:1200])
    if not apply_:
        print(f"[dry-run] 将回退 {reverted} 条 published 误判（meta.json + documents.venue）→ 不落盘；"
              f"加 --apply 才写库（写真实库还要 --allow-real）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
