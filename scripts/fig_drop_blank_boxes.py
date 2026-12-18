"""fig_drop_blank_boxes.py —— 把"框底下没有字"的热区**收回**（第四十五轮，2026-11-26）。

## 为什么

`mark_empty_boxes()` 会给"框底下没有墨迹"的图内文字打 `box_empty: true`，前端
（`web/js/reader/rail.js:640`）**据此不画热区**。但侧车里仍然留着 `box_page`：

1. 数据与渲染契约不一致：一份"可渲染的框"摆在那儿，谁读侧车都可能当真；
2. 门禁 W35 按 `box_page` 量"框内墨迹"，这些空框会把它拉红（实测
   `ml.efficiency/fea-based-… p2 r2`：17 条里 5 条空框 + 6 条压字，`ink 0.05 < 0.15` 判红）。

**做法**：只把 `box_page` 摘掉，`source`/`target` 原样保留（内容不丢，只是不再提供热区），
并按既有语义打 `box_dropped="no_ink"`（与 `_sanitize_regions` 里 `outside_region` 同款）。
`renderable()` 会因此返回 False，前端本来也不画 —— 行为不变，数据变诚实。

## 纪律

- 默认 `--dry-run`，逐条打印"页 + 文本 + 框"；
- 只动 `box_empty=true` 的条目；`--apply` 时同时把 `stats.renderable` 重算（派生值必须与内容同源）。

## 用法

    PYTHONPATH=<repo>/.pylibs:<repo> python3 scripts/fig_drop_blank_boxes.py [--apply]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from zjnote.config import load_settings                        # noqa: E402
from zjnote.reading import figures as _figs                    # noqa: E402
# P1-9b：脚本隔离守卫（读真实库允许；写真实库需 --allow-real，见 scripts/_guard.py）
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    _guard.add_allow_real(ap)
    ap.add_argument("--limit", type=int, default=0)
    a = ap.parse_args(argv)
    _guard.gate_write("fig_drop_blank_boxes", write=a.apply, allow_real=a.allow_real)

    settings = load_settings()
    files = sorted((Path(settings.data_dir) / "figures").glob("*/p*.zh.json"))
    if a.limit:
        files = files[: a.limit]
    n_blocks = n_pages = n_texts = 0
    for f in files:
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        n = 0
        for reg in data.get("regions") or []:
            for t in reg.get("texts") or []:
                if not t.get("box_empty") or not t.get("box_page"):
                    continue
                n += 1
                if not a.apply and n <= 3:
                    print(f"    {data.get('doc_id')} p{data.get('page')} "
                          f"{str(t.get('source'))[:40]!r} box={t.get('box_page')}")
                t.pop("box_page", None)
                t["box_dropped"] = "no_ink"
        if not n:
            continue
        n_pages += 1
        n_texts += n
        if not a.apply:
            continue
        st = data.setdefault("stats", {})
        try:
            st["renderable"] = sum(1 for r in (data.get("regions") or [])
                                   for t in (r.get("texts") or []) if _figs.renderable(t))
        except Exception:
            pass
        try:
            _figs.write_sidecar(f, data)
            n_blocks += 1
        except Exception as exc:                              # noqa: BLE001
            print(f"   写失败 {f.name}: {exc}", file=sys.stderr)
    print(f"[空框回收] 命中 {n_texts} 条 / {n_pages} 页"
          f"{f' · 已写 {n_blocks} 份' if a.apply else '（dry-run 未落盘）'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
