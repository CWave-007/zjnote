#!/usr/bin/env python3
"""重算综述指标（v1.20.0，R19-②）。

为什么单独一个脚本：指标是**从正文文本算出来的派生量**（`survey_compare.metrics`），
口径改了（例如"散文段"改成按关键词识别）不必重跑模型——直接读 md 重算、写回
`survey_runs.metrics_json` / `sections_json` 即可，零成本、可复跑。

用法：python3 scripts/survey_recount.py [--apply]
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / ".pylibs"))

from zjnote.config import load_settings       # noqa: E402
from zjnote.core import store                # noqa: E402
from zjnote.survey import compare as CMP     # noqa: E402
from zjnote.survey import runs as R          # noqa: E402
from zjnote.survey import slices as S        # noqa: E402
# P1-9b：脚本隔离守卫（读真实库允许；写真实库需 --allow-real，见 scripts/_guard.py）
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: E402


def main() -> int:
    apply_ = "--apply" in sys.argv
    allow_real = "--allow-real" in sys.argv
    _guard.gate_write("survey_recount", write=apply_, allow_real=allow_real)
    s = load_settings()
    papers = S.load_papers(s)
    by_slug = {x["slug"]: x for x in S.build_slices(s, papers, s.survey, with_legacy=True)}
    conn = store.connect(s, readonly=not apply_)  # dry-run 只读打开
    n = changed = 0
    rows_out = []
    try:
        for r in conn.execute("SELECT run_id, slug, path, metrics_json, sections_json"
                              " FROM survey_runs WHERE mode='full' AND chosen=1").fetchall():
            sl = by_slug.get(r["slug"])
            if not sl:
                continue
            allowed = {p["ckey"] for p in sl["papers"]}
            try:
                md = R.read_md(s, dict(r))
            except Exception:
                continue
            # v1.21.0（R20-②）：用**新四维口径**重算（用户要求"历史分数按新标准重新打分"）；
            # 旧公式结果写进 `legacy_score` 以便对照。
            m = CMP.metrics(md, allowed, sl["papers"])
            n += 1
            old = json.loads(r["metrics_json"] or "{}")
            if any(old.get(k) != m.get(k) for k in ("score", "prose_anchored_ratio",
                                                    "score_sub", "legacy_score")):
                changed += 1
                rows_out.append((r["slug"], old.get("score"), m.get("score"),
                                 old.get("prose_anchored_ratio"), m.get("prose_anchored_ratio")))
                if apply_:
                    conn.execute("UPDATE survey_runs SET metrics_json=? WHERE run_id=?",
                                 (json.dumps(m, ensure_ascii=False), r["run_id"]))
        if apply_:
            conn.commit()
    finally:
        conn.close()
    print(json.dumps({"runs": n, "changed": changed, "applied": apply_}, ensure_ascii=False))
    for x in rows_out[:12]:
        print(f"  {x[0]}: score {x[1]} → {x[2]} | anchored {x[3]} → {x[4]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
