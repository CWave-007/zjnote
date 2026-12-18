"""图内文字侧车 `stats` 重算（第四十五轮，2026-11-25）。

## 为什么需要它

`stats` 是**派生值**，必须等于内容本身。但历史上有若干写入路径改了 `regions` 却忘了重算，
于是出现"自相矛盾侧车"：**文件里 0 条区域、`stats.texts` 仍写着 44/73/98 条**。
这类文件对上层极不友好 —— 门禁按 `stats` 统计（图内文字译出率）、页面按 `regions` 铺热区，
两边读数互相打架，而且**没有任何红灯**（2026-11-20 那次孤儿清理把 133 页清空就是这么藏住的）。

判据与 `zjnote.figures._recount()` 完全一致：
  `stats.regions == len(regions)`、`stats.texts == Σ len(region.texts)`、
  `stats.translated == 有 target 的条数`、`stats.renderable == renderable() 为真的条数`。

## 纪律

- **只改 `stats`**，不碰 `regions` / `manifest` / 译文 / 签名 —— 它是"让文件不说谎"，不是"修内容"。
- 内容缺失（`regions` 空但历史 stats 报有文本）**不能**用本脚本"抹平"了事：
  那等于把"丢过数据"洗成"本来就没有"。这类页必须先重新识别（`figures.analyze_page(force=True)`），
  本脚本只负责收尾把计数对齐。默认 `--dry-run`，逐条打印"改前 → 改后"。

## 用法

    PYTHONPATH=<repo>/.pylibs:<repo> python3 scripts/fig_sidecar_recount.py [--apply]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from zjnote.config import load_settings                      # noqa: E402
from zjnote.reading import figures as _figs                 # noqa: E402
# P1-9b：脚本隔离守卫（读真实库允许；写真实库需 --allow-real，见 scripts/_guard.py）
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: E402


def _counts(data: dict) -> dict:
    regs = data.get("regions") or []
    texts = [t for r in regs for t in (r.get("texts") or [])]
    fill = sum(1 for t in texts if str(t.get("target") or "").strip())
    try:
        rend = sum(1 for t in texts if _figs.renderable(t))
    except Exception:
        rend = None
    out = {"regions": len(regs), "texts": len(texts),
           "translated": fill, "untranslated": len(texts) - fill}
    if rend is not None:
        out["renderable"] = rend
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="真的写盘（默认只报告）")
    _guard.add_allow_real(ap)
    args = ap.parse_args()
    _guard.gate_write("fig_sidecar_recount", write=args.apply, allow_real=args.allow_real)

    settings = load_settings()
    files = sorted((Path(settings.data_dir) / "figures").glob("*/p*.zh.json"))
    changed = 0
    lost_hint = 0
    for side in files:
        try:
            data = json.loads(side.read_text(encoding="utf-8"))
        except Exception:
            continue
        st = data.get("stats") or {}
        want = _counts(data)
        if all(int(st.get(k) or 0) == v for k, v in want.items()):
            continue
        changed += 1
        if not (data.get("regions") or []) and int(st.get("texts") or 0) > 0:
            lost_hint += 1           # 内容缺失的那类：先重识别，别拿计数把它洗白
        print(f"  {data.get('doc_id')} p{data.get('page')}: "
              f"stats { {k: st.get(k) for k in want} } → {want}"
              + ("  ⚠ 内容缺失，须先重新识别" if not (data.get("regions") or [])
                 and int(st.get("texts") or 0) > 0 else ""), flush=True)
        if args.apply:
            data["stats"] = {**st, **want}
            try:
                _figs.write_sidecar(side, data)
            except Exception as exc:                        # noqa: BLE001
                print(f"   写失败 {side.name}: {exc}", file=sys.stderr)
    print(f"[stats 重算] 侧车 {len(files)} 个 · 需改 {changed} 个"
          f"（其中 {lost_hint} 个属于内容缺失，重识别前不要执行 --apply）"
          f"{'' if args.apply else '（dry-run 未落盘）'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
