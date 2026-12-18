"""块级缓存预热 / 定向修复 + 图卡不变量体检（v1.38.0 第八十轮）。

两个用途，同一份体检代码：

1. **预热**（默认）：`layout._BLOCKS_CACHE_VERSION` 升级后，已存的 `page_layout.blocks_json`
   全部失效，读路径要等用户点开那一页才重算（冷页 0.04 s，图页 5–8 s）。跑门禁/验收前先离线
   重算一遍，避免门禁把时间耗在重算上（实测 `tasks` 门曾因此从 766 s 涨到 1410 s）。
2. **定向修复**（`--only-bad`）：**只**挑出"缓存签名已失效"或"存量图卡违例"的页，把它们的
   `blocks_json` 置空后重算。为什么需要这个模式：升 `_BLOCKS_CACHE_VERSION` 会让**全库**
   已读过的页掉回冷启动（用户口径：任何性能倒退都不接受），而真正需要重算的其实只有
   几何违例的那几十页 —— 定向失效既拿到正确性，又不牺牲性能。

体检口径（"单一真相"）：
   · `fig` 存在却没有整数 `idx`（幽灵卡：下游一律 `int(idx or 0)`，会和真卡 r0 撞车）
   · 题注与图区不同栏（横向重叠 < 25%）——用户看到的是一张"别人的图"
   · 同页两张卡共用同一个 `idx`
   · `fig` 有 `img` 但磁盘上没有对应 PNG / `.rect` 戳与 `fig` 矩形不符

用法：
    PYTHONPATH=<repo>/.pylibs:<repo> python3 scripts/blocks_prewarm.py \\
        [--only-bad] [--limit N] [--doc DOC_ID] [--out /tmp/blocks_prewarm.jsonl]

退出码：0 = 跑完（违例看 JSONL 汇总行）；2 = 有页重算抛异常。
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from zjnote.config import load_settings                      # noqa: E402
from zjnote.reading import layout as _layout                # noqa: E402
# P1-9b：脚本隔离守卫（读真实库允许；写真实库需 --allow-real，见 scripts/_guard.py）
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: E402


def _inspect(settings, doc_id: str, page: int, blocks: list[dict]) -> list[dict]:
    """按"有 fig 就是活卡"的口径体检一页，返回违例清单。"""
    bad: list[dict] = []
    seen: dict[int, str] = {}
    for b in blocks:
        f = b.get("fig") or {}
        if not f:
            continue
        bid = str(b.get("block_id") or "?")
        idx = f.get("idx")
        if not isinstance(idx, int):
            bad.append({"kind": "no_idx", "block": bid, "role": b.get("role"), "idx": idx})
            continue
        if idx in seen:
            bad.append({"kind": "dup_idx", "block": bid, "other": seen[idx], "idx": idx})
        seen[idx] = bid
        cr = b.get("rect") or {}
        try:
            ox = min(float(cr["x1"]), float(f["x1"])) - max(float(cr["x0"]), float(f["x0"]))
            wc = max(1e-6, float(cr["x1"]) - float(cr["x0"]))
        except Exception:
            continue
        if ox / wc < 0.25:
            bad.append({"kind": "cross_col", "block": bid, "role": b.get("role"),
                        "idx": idx, "overlap": round(ox / wc, 3)})
        img = str(f.get("img") or "")
        if img:
            root = Path(settings.data_dir) / "figures" / doc_id.replace("/", "__")
            if not (root / img).is_file():
                bad.append({"kind": "img_missing", "block": bid, "idx": idx, "img": img})
            stamp = root / f"p{page}_{idx}.rect"
            try:
                if stamp.is_file():
                    d = json.loads(stamp.read_text(encoding="utf-8"))
                    if any(abs(float(d.get(k, -9)) - float(f.get(k, -8))) > 0.002
                           for k in ("x0", "y0", "x1", "y1")):
                        bad.append({"kind": "stamp_mismatch", "block": bid, "idx": idx})
            except Exception:
                pass
    for v in bad:
        v.update({"doc_id": doc_id, "page": page})
    return bad


def _select_bad(settings) -> list[tuple[str, int, str]]:
    """挑出需要重算的页：缓存签名失效 + 存量几何违例（幽灵卡交给读路径归一，不必重算）。

    **必须逐行流式**：早先版本靠 `.fetchall()` 把 3,4xx 页的 `lines_json`/`blocks_json`
    一次性读进内存（单进程峰值 >1 GB，实测把开发机跑到假死）。游标逐行 + 每行处理完立刻
    丢引用后，峰值只与单页大小相关。
    """
    con = _guard.sqlite_ro(settings.data_dir / "index.sqlite", timeout=30)
    con.row_factory = sqlite3.Row
    out: dict[tuple[str, int], str] = {}
    try:
        q = ("SELECT doc_id, page, lines_json, cols_json, lv, blocks_json FROM page_layout"
             " WHERE blocks_json IS NOT NULL ORDER BY doc_id, page")
        cur = con.execute(q)
        while True:
            r = cur.fetchone()
            if r is None:
                break
            doc_id, page = r["doc_id"], int(r["page"])
            try:
                cached = json.loads(r["blocks_json"])
                if not isinstance(cached, dict):
                    continue
                _sig_ok = True
                try:
                    lines = json.loads(r["lines_json"]) if r["lines_json"] else []
                    cols = json.loads(r["cols_json"]) if r["cols_json"] else None
                    want = _layout._blocks_sig(r, lines, cols)
                    del lines, cols
                except Exception:
                    want = ""
                if want and cached.get("_sig") != want:
                    _sig_ok = False
                if not _sig_ok:
                    out[(doc_id, page)] = "sig_stale"
                    continue
                # 存量几何违例：题注与图区不同栏 / 同页重号（幽灵卡不在此列，读路径会归一）
                seen: dict[int, str] = {}
                for b in cached.get("blocks") or []:
                    f = b.get("fig") or {}
                    if not f or not isinstance(f.get("idx"), int):
                        continue
                    if f["idx"] in seen:
                        out[(doc_id, page)] = "dup_idx"
                    seen[f["idx"]] = str(b.get("block_id"))
                    cr = b.get("rect") or {}
                    try:
                        ox = min(float(cr["x1"]), float(f["x1"])) - max(float(cr["x0"]),
                                                                        float(f["x0"]))
                        wc = max(1e-6, float(cr["x1"]) - float(cr["x0"]))
                    except Exception:
                        continue
                    if ox / wc < 0.25 and (doc_id, page) not in out:
                        out[(doc_id, page)] = "cross_col"
            finally:
                del r
    finally:
        con.close()
    return [(d, p, why) for (d, p), why in out.items()]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only-bad", action="store_true",
                    help="只重算'签名失效/几何违例'的页（定向修复，默认全库预热）")
    ap.add_argument("--limit", type=int, default=0, help="只处理前 N 页（0=全部）")
    ap.add_argument("--doc", default="", help="只处理某篇")
    ap.add_argument("--out", default="/tmp/blocks_prewarm.jsonl")
    ap.add_argument("--every", type=int, default=100, help="每 N 页打一行进度")
    ap.add_argument("--shard", type=int, default=0, help="分片号（0 起）")
    ap.add_argument("--of", type=int, default=1, help="分片总数（>1 时并行跑多个进程）")
    _guard.add_allow_real(ap)
    _guard.add_apply(ap)
    args = ap.parse_args()

    # P1-9b：默认 dry-run（只数出待重算页）；--apply 才重算落库，写真实库还要 --allow-real
    _guard.gate_write("blocks_prewarm", write=args.apply, allow_real=args.allow_real)
    settings = load_settings()
    reasons: dict[tuple[str, int], str] = {}
    if args.only_bad:
        picked = _select_bad(settings)
        for d, p, why in picked:
            reasons[(d, p)] = why
        pages = [{"doc_id": d, "page": p} for d, p, _ in picked]
    else:
        con = _guard.sqlite_ro(settings.data_dir / "index.sqlite", timeout=30)
        con.row_factory = sqlite3.Row
        try:
            sql = "SELECT DISTINCT doc_id, page FROM page_layout WHERE blocks_json IS NOT NULL"
            params: tuple = ()
            if args.doc:
                sql += " AND doc_id=?"
                params = (args.doc,)
            sql += " ORDER BY doc_id, page"
            pages = [{"doc_id": r["doc_id"], "page": int(r["page"])}
                     for r in con.execute(sql, params)]
        finally:
            con.close()
    if args.of > 1:
        # 按序号取模分片：多个进程各跑一份，互不重叠（内存各自 ~1 GB，2 片在 4 GB 空闲下安全）
        pages = [p for i, p in enumerate(pages) if i % args.of == args.shard]
    if args.limit:
        pages = pages[: args.limit]
    total = len(pages)
    print(f"[预热] 待重算 {total} 页（blocks 缓存版本 {_layout._BLOCKS_CACHE_VERSION}"
          f"{'，定向修复' if args.only_bad else '，全库预热'}）", flush=True)

    if not args.apply:
        kinds: dict[str, int] = {}
        for p in pages:
            why = reasons.get((p["doc_id"], int(p["page"])))
            if why:
                kinds[why] = kinds.get(why, 0) + 1
        print(f"[dry-run] 将重算 {total} 页" +
              (f"（并将 {total} 页 blocks_json 置空后重算）" if args.only_bad else "") +
              (f"；违例分类 {kinds}" if kinds else "") + "；加 --apply 才落盘（写真实库还要 --allow-real）")
        return 0

    if args.only_bad and pages:
        # 定向修复必须先把这些页的缓存置空，否则 `page_blocks` 会命中旧缓存原地返回
        con = _guard.sqlite_rw(settings.data_dir / "index.sqlite", script="blocks_prewarm",
                               write=args.apply, allow_real=args.allow_real, timeout=30)
        try:
            con.executemany("UPDATE page_layout SET blocks_json=NULL WHERE doc_id=? AND page=?",
                            [(p["doc_id"], p["page"]) for p in pages])
            con.commit()
        finally:
            con.close()
        print(f"[预热] 已置空 {total} 页缓存，开始重算", flush=True)

    out = Path(args.out).open("w", encoding="utf-8")
    t0 = time.time()
    stats = {"ok": 0, "err": 0, "cards": 0, "bad": 0}
    kinds: dict[str, int] = {}
    for i, r in enumerate(pages, 1):
        doc_id, page = r["doc_id"], int(r["page"])
        try:
            pb = _layout.page_blocks(settings, doc_id, page)
            blocks = pb.get("blocks") or []
        except Exception as exc:                              # noqa: BLE001
            stats["err"] += 1
            out.write(json.dumps({"kind": "error", "doc_id": doc_id, "page": page,
                                  "error": f"{type(exc).__name__}: {exc}"},
                                 ensure_ascii=False) + "\n")
            continue
        stats["ok"] += 1
        stats["cards"] += sum(1 for b in blocks if b.get("fig"))
        for v in _inspect(settings, doc_id, page, blocks):
            stats["bad"] += 1
            kinds[v["kind"]] = kinds.get(v["kind"], 0) + 1
            if reasons.get((doc_id, page)):
                v["reason"] = reasons[(doc_id, page)]
            out.write(json.dumps(v, ensure_ascii=False) + "\n")
        if args.every and i % args.every == 0:
            el = time.time() - t0
            rate = i / max(1e-6, el)
            eta = (total - i) / max(1e-6, rate)
            print(f"[预热] {i}/{total} · {rate:.2f} 页/s · 已用 {el/60:.1f} min · "
                  f"预计剩余 {eta/60:.1f} min · 卡 {stats['cards']} · 违例 {stats['bad']} · "
                  f"错误 {stats['err']}", flush=True)
    out.write(json.dumps({"kind": "summary", **stats, "kinds": kinds,
                          "seconds": round(time.time() - t0, 1)},
                         ensure_ascii=False) + "\n")
    out.close()
    print(f"[预热] 完成：{stats['ok']} 页 · 卡 {stats['cards']} · 违例 {stats['bad']} "
          f"{kinds} · 错误 {stats['err']} · 用时 {(time.time()-t0)/60:.1f} min", flush=True)
    return 2 if stats["err"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
