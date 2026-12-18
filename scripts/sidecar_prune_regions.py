"""图内文字侧车「孤儿区域」清理（v1.38.0 第八十三轮）。

## 为什么需要它

侧车（`data/figures/<doc>/p<page>.zh.json`）里的 `regions` 是按**当页当时的图卡**建的。
一旦卡片被撤（`settle_card_identity` 的 junk / 重复 / 压正文 / 表格切片 / 极薄条带 / 无裁图），
侧车里那条 region 就成了**孤儿**：`crop_rect` 指向一张已经不存在（或已改几何）的卡。

后果是 `tasks` 门 **W60** 直接红（"sidecar 的 crop_rect 与当前版面图卡矩形不一致 ⇒ 热区会错位"），
实测 2026-11-20 就因此红了 2 处（`2502.06643/p6/r0`、`2610.07098/p4/r300`）——
两页的卡都被"极薄条带"规则撤了，而侧车还留着 r0/r300。
全库同类孤儿区域另有 ~390 条（历史遗留），一并清掉能同时改善 W35 的构成口径。

## 做法

1. 逐篇逐页取**当前**卡片的 idx 集合（`figures._page_figure_rects`，走块缓存，很便宜）；
2. 侧车里 `region_id` 不在该集合的 region **整条删除**，`manifest` 里对应的条目也删；
3. 只有真的变了才落盘（`figures.write_sidecar`，原子写，服务进程并发读安全）；
4. 顺手统计：删了多少 region / 多少 manifest 条目 / 命中多少页。

## 用法

    PYTHONPATH=<repo>/.pylibs:<repo> python3 scripts/sidecar_prune_regions.py [--dry-run]

退出码 0 = 跑完（改动看汇总行）。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from zjnote.config import load_settings                      # noqa: E402
from zjnote.reading import figures as _figs                 # noqa: E402
from zjnote.reading import layout as _layout                # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="只统计不落盘")
    ap.add_argument("--limit", type=int, default=0, help="只处理前 N 个侧车（0=全部）")
    ap.add_argument("--allow-full-clear", action="store_true",
                    help="允许把某页的 region **全部**删光（默认禁止：整页清空必须人工确认）")
    args = ap.parse_args()

    settings = load_settings()
    root = Path(settings.data_dir) / "figures"
    files = sorted(root.glob("*/p*.zh.json"))
    if args.limit:
        files = files[: args.limit]
    n_files = n_pages_changed = n_regions = n_manifest = skipped = skipped_evidence = 0
    cache: dict[tuple[str, int], set[int]] = {}
    for side in files:
        try:
            data = json.loads(side.read_text(encoding="utf-8"))
        except Exception:
            continue
        doc = str(data.get("doc_id") or side.parent.name.replace("__", "/"))
        page = int(data.get("page") or 0)
        key = (doc, page)
        if key not in cache:
            try:
                cache[key] = {int(i) for i, _ in _figs._page_figure_rects(settings, doc, page)}
            except Exception:
                cache[key] = set()
        live = cache[key]
        regions = data.get("regions") or []
        # **保护**：如果"当前没有卡"但侧车里有区域，必须确认这不是"读不到版面"（缺 PDF /
        # 块算失败）导致的假阴性 —— 那种情况下清区域等于把整页图译删掉。只有版面确实读出来、
        # 且真的没有卡，才允许清。
        if not live and regions:
            try:
                pb = _layout.page_blocks(settings, doc, page)
                if not (pb.get("blocks") or []):
                    skipped += 1
                    continue
            except Exception:
                skipped += 1
                continue
        keep = [r for r in regions
                if int(str(r.get("region_id") or "r0")[1:] or 0) in live]
        # ===== 第四十五轮（2026-11-25）增补：**整页清空必须显式授权** =====
        # 事故：2026-11-20 03:15 这次跑批把 **133 页**的图内文字清成 `regions: []`
        # （`ml.serving/2609.34380 p5` 一页 98 条、`ml.serving/2609.32283 p8` 73 条…），
        # 而其中 **129 页的当前版面明明还有图卡**（`_page_figure_rects` 现在又能读到）。
        # 即那一次 `live` 是**假阴性**；旧代码只挡住"blocks 为空"（有正文的页永远非空），
        # 于是整页区域被删光，`stats` 还留着旧计数 ⇒ 文件"看起来有 98 条文本"、实际一条不剩。
        # 规则：默认**不做整页清空**；确属"卡全撤了"的页，用 `--allow-full-clear` 显式授权，
        # 并逐页打印，别让一次静默跑批再把整库图译抹掉。
        if not keep and regions and not args.allow_full_clear:
            skipped_evidence += 1
            try:
                _pb = _layout.page_blocks(settings, doc, page)
                _ev = len([b for b in (_pb.get("blocks") or []) if (b.get("fig") or {})])
            except Exception:
                _ev = -1
            print(f"   跳过（会整页清空 {len(regions)} 个区域；当前图卡={len(live)}、"
                  f"版面图卡证据={_ev}） {doc} p{page}；确需清空请加 --allow-full-clear",
                  file=sys.stderr)
            continue
        gone = len(regions) - len(keep)
        man = data.get("manifest") or []
        keep_man = [m for m in man
                    if int(m.get("fig_idx") or 0) in live or m.get("region_id") is None]
        gone_man = len(man) - len(keep_man)
        n_files += 1
        if not gone and not gone_man:
            continue
        n_pages_changed += 1
        n_regions += gone
        n_manifest += gone_man
        if args.dry_run:
            continue
        data["regions"] = keep
        data["manifest"] = keep_man
        # ===== 第四十五轮（2026-11-25）增补：**改完的重算 stats** =====
        # 旧实现只改 `regions`/`manifest`，`stats` 保持原样 ⇒ 出现"文件里 0 个区域、
        # stats 写着 98 条文本"的自相矛盾侧车（正是 11-20 那批 133 页的形态）。
        # `stats` 是派生物，必须与内容同源（与 `figures._recount` 口径一致）。
        try:
            _tot = sum(len(r.get("texts") or []) for r in keep)
            _fill = sum(1 for r in keep for t in (r.get("texts") or [])
                        if str(t.get("target") or "").strip())
            _st = data.setdefault("stats", {})
            _st["regions"] = len(keep)
            _st["texts"] = _tot
            _st["translated"] = _fill
            _st["untranslated"] = _tot - _fill
            if not keep:
                _st["renderable"] = 0
        except Exception:
            pass
        try:
            _figs.write_sidecar(side, data)
        except Exception as exc:                            # noqa: BLE001
            print(f"   写失败 {side.name}: {exc}", file=sys.stderr)
    print(f"[孤儿清理] 侧车 {n_files} 个 · 需改 {n_pages_changed} 个 · "
          f"删 region {n_regions} 条 · 删 manifest {n_manifest} 条"
          f" · 跳过（版面读不到）{skipped} 个"
          f" · 跳过（版面仍有图卡证据）{skipped_evidence} 个"
          f"{'（dry-run 未落盘）' if args.dry_run else ''}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
