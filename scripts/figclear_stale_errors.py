#!/usr/bin/env python3
"""清掉**过期的**图内文字错误标记（第四十五轮收尾）。

## 为什么

第四十四轮那次"预算耗尽"事故留下了大量
`region.translation_error = "BudgetExceeded: 已达当日 token 上限 …"`。
后来译文已经**重新补齐**（每条都有 `target`），但错误标记还留着 ——
`qa tails` 的 T9 于是看到 1,528 份侧车"带着内部错误落盘"，前端也会表现为
"已译"与"未识别"并存。

## 判据（只在**确凿**时清）

    该 region 的 `texts` **全部有条目、且每条都有非空 `target`** ⇒ 认为上一次失败已被后续
    成功覆盖，清掉 `translation_error`（以及同样过期的 `vlm_error`）。

任何一条缺译文就**不碰**（那说明失败是真的，保留证据供排查）。

用法：
    python3 scripts/figclear_stale_errors.py            # 只统计
    python3 scripts/figclear_stale_errors.py --apply    # 真写（原地、原子替换）
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / ".pylibs"))

from zjnote.config import load_settings          # noqa: E402
# P1-9b：脚本隔离守卫（读真实库允许；写真实库需 --allow-real，见 scripts/_guard.py）
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    _guard.add_allow_real(ap)
    a = ap.parse_args(argv)
    _guard.gate_write("figclear_stale_errors", write=a.apply, allow_real=a.allow_real)
    s = load_settings()
    files = sorted((Path(s.data_dir) / "figures").glob("*/p*.zh.json"))
    n_files = n_regions = 0
    for f in files:
        try:
            j = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        changed = 0
        for r in (j.get("regions") or []):
            ss = r.get("snap_stats") if isinstance(r.get("snap_stats"), dict) else {}
            # 错误可能落在三处：region 本身、snap_stats、以及字符串化的 "None"
            _keys = ("error", "translation_error", "vlm_error")
            _has = any(str(r.get(k) or "").strip() for k in _keys) or \
                any(str(ss.get(k) or "").strip() for k in _keys + ("extra_translate_error",))
            if not _has:
                continue
            ts = r.get("texts") or []
            if not ts or any(not str(t.get("target") or "").strip() for t in ts):
                continue                     # 缺译文 ⇒ 失败是真的，保留证据
            n_regions += 1
            for k in _keys:
                r.pop(k, None)
                ss.pop(k, None)
            ss.pop("extra_translate_error", None)
            changed += 1
        if changed:
            n_files += 1
            if a.apply:
                tmp = f.with_suffix(".json.tmp")
                tmp.write_text(json.dumps(j, ensure_ascii=False), encoding="utf-8")
                os.replace(tmp, f)
    print(f"{'已清理' if a.apply else '将清理'} {n_regions} 个 region（{n_files} 份侧车）"
          f"；扫描 {len(files)} 份")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
