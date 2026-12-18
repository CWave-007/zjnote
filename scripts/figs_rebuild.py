#!/usr/bin/env python3
"""图内文字全量重算（v1.20.0，R19-①）——可断点续跑、可分片并行。

为什么需要：`_SNAP_VERSION` 16→17→18 每变一次，全库 sidecar 全部作废；而"图内文字"是
**按需生成**的，用户没点过的那一页永远是旧的（或没有）。本轮改的是"长句不许被拆"这种
全局口径，必须**全库重算 + 逐图验证**，不能只看点过的那几页。

任务来源：`data/figures/*/p<page>_<idx>.png`（裁图存在 ⇒ 该页有图区）。
进度：`data/qa/figs_rebuild_done_v<snap>.txt`（`doc_id\tpage`），重跑自动跳过。
      v1.23.0（R22-④）：done 文件名**带 sidecar 快照版本**——否则 `_SNAP_VERSION` 一升级，
      脚本会认为"全都做完了"而跳过（实测 v20 一次性重建时第一次跑就 0 页）。
      回填：老文件 `figs_rebuild_done.txt` 视为 v19（那一轮就是 19）。
失败：`data/qa/figs_rebuild_fail.tsv`（带错误串，**不再静默**）。

用法：
  python3 scripts/figs_rebuild.py --workers 3              # 全量
  python3 scripts/figs_rebuild.py --workers 2 --shard 1/3  # 分片并行
  python3 scripts/figs_rebuild.py --limit 40               # 先跑一批看看
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / ".pylibs"))

from zjnote.config import load_settings       # noqa: E402
from zjnote.reading import figures as F       # noqa: E402
# P1-9b：脚本隔离守卫（读真实库允许；写真实库需 --allow-real，见 scripts/_guard.py）
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: E402

def _snap_version() -> int:
    try:
        sys.path.insert(0, str(ROOT))
        sys.path.insert(0, str(ROOT / ".pylibs"))
        from zjnote.reading import figures as _f
        return int(_f._SNAP_VERSION)
    except Exception:
        return 0


_SNAP = _snap_version()
_LEGACY_DONE = _guard.qa_dir("figs_rebuild_done.txt")


def done_path(tag: str = "") -> Path:
    """进度文件：默认按 sidecar 快照版本；带 `--tag` 时再挂一层（A/B 全量对比互不干扰）。"""
    base = f"figs_rebuild_done_v{_SNAP}"
    return _guard.qa_dir(f"{base}_{tag}.txt" if tag else f"{base}.txt")


def _set_path(kind: str, tag: str = "") -> Path:
    base = f"figs_rebuild_{kind}_v{_SNAP}" + (f"_{tag}" if tag else "")
    return ROOT / "data" / "qa" / f"{base}.txt"


def _load_set(p: Path) -> set[tuple[str, int]]:
    out: set[tuple[str, int]] = set()
    if p.is_file():
        for ln in p.read_text(encoding="utf-8").splitlines():
            if "\t" in ln:
                d, pg = ln.split("\t", 1)
                try:
                    out.add((d, int(pg)))
                except ValueError:
                    pass
    return out


def _save_set(p: Path, items: set[tuple[str, int]]) -> None:
    tmp = p.with_suffix(".tmp")
    tmp.write_text("".join(f"{d}\t{pg}\n" for d, pg in sorted(items)), encoding="utf-8")
    tmp.replace(p)


_LOCK = threading.Lock()
_CUR: set[tuple[str, int]] = set()
_CUR_PATH: Path | None = None


def _mark_current(item: tuple[str, int], *, add: bool) -> None:
    """记录"正在处理哪一页"：进程被超时杀掉时，残留项就是毒丸页。"""
    global _CUR
    if _CUR_PATH is None:
        return
    with _LOCK:
        if add:
            _CUR.add(item)
        else:
            _CUR.discard(item)
        try:
            _save_set(_CUR_PATH, _CUR)
        except Exception:
            pass


def fail_path(tag: str = "") -> Path:
    return ROOT / "data" / "qa" / ("figs_rebuild_fail" + (f"_{tag}" if tag else "") + ".tsv")


def tasks() -> list[tuple[str, int]]:
    pages: dict[str, set[int]] = {}
    for p in (ROOT / "data" / "figures").glob("*/p*_*.png"):
        m = re.match(r"p(\d+)_(\d+)\.png$", p.name)
        if not m:
            continue
        pages.setdefault(p.parent.name.replace("__", "/"), set()).add(int(m.group(1)))
    return sorted((d, pg) for d, pgs in pages.items() for pg in sorted(pgs))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--shard", default="")
    # v1.26.0（S8）：A/B 全量对比必须**强制重算**（否则签名命中就原样返回，等于没跑），
    # 且进度/失败文件按 tag 分开（一次 before 一次 after，或两人并行）。
    ap.add_argument("--force", action="store_true", help="忽略 sidecar 缓存，强制整页重算")
    # v1.26.0（S8 实测）：个别 PDF 会让 pdfminer 的 PS 解析器**死循环**（栈停在
    # `pdfminer/psparser.py::_parse_main`），单页分析永不返回。线程无法强杀，所以改成
    # **毒丸机制**：处理中的页写进 `figs_rebuild_current_*.txt`，进程被外层超时杀掉后，
    # 下一次启动把残留项并入 `figs_rebuild_hang_*.txt` 永久跳过（并记 fail 一行）。
    ap.add_argument("--tag", default="", help="本次运行标签（进度/失败文件名后缀）")
    _guard.add_allow_real(ap)
    _guard.add_apply(ap)
    args = ap.parse_args()
    # P1-9b：默认 dry-run（只数出待重算页）；--apply 才写回 sidecar，写真实库还要 --allow-real
    _guard.gate_write("figs_rebuild", write=args.apply, allow_real=args.allow_real)
    if not args.apply:
        _s = load_settings()
        _done: set = set()
        _dp = done_path(args.tag)
        if _dp.exists():
            for ln in _dp.read_text(encoding="utf-8").splitlines():
                if "\t" in ln:
                    _d, _pg = ln.split("\t", 1)
                    try:
                        _done.add((_d, int(_pg)))
                    except ValueError:
                        pass
        _todo = [t for t in tasks() if t not in _done]
        if args.shard:
            _i, _k = (int(x) for x in args.shard.split("/"))
            _todo = _todo[_i::_k]
        if args.limit:
            _todo = _todo[: args.limit]
        print(f"[dry-run] 将重算 {len(_todo)} 页图内文字（sidecar 快照 v{_SNAP}"
              f"{'，force' if args.force else ''}）→ 不落盘；"
              f"加 --apply 才落盘（写真实库还要 --allow-real）", flush=True)
        return 0
    DONE = done_path(args.tag)
    FAIL = fail_path(args.tag)
    global _CUR_PATH
    _CUR_PATH = _set_path("current", args.tag)
    HANG = _set_path("hang", args.tag)
    # v1.27.0（修 false-positive）：**残留 ≠ 死循环**。
    # 旧实现把"上一轮残留的 in-flight 页"一律并入永久跳过名单；但 OOM / SIGTERM 杀掉进程时，
    # 残留的是**当时正在跑的所有页**（实测两次被杀 ⇒ 236 页被误判成"pdfminer 卡死"永久跳过）。
    # 现在改成"**同一页连续残留 2 次**才判死循环"。
    _ONCE = _set_path("hang_once", args.tag)
    leftover = _load_set(_CUR_PATH)
    if leftover:
        once = _load_set(_ONCE)
        repeated = {x for x in leftover if x in once}
        first_time = leftover - repeated
        _save_set(HANG, _load_set(HANG) | repeated)
        _save_set(_ONCE, once | first_time)
        _save_set(_CUR_PATH, set())
        print(f"[hang] 上一轮残留 {len(leftover)} 页：首次 {len(first_time)}（下次重试）、"
              f"连续 2 次 {len(repeated)}（判死循环永久跳过）", flush=True)
    s = load_settings()
    todo = tasks()
    done = set()
    # v1.23.0：老 done 文件对应 v19；只在还没升过版时当作已完成的来源
    if _SNAP == 19 and _LEGACY_DONE.exists() and not DONE.exists():
        try:
            DONE.write_text(_LEGACY_DONE.read_text(encoding="utf-8"), encoding="utf-8")
        except Exception:
            pass
    if DONE.exists():
        for ln in DONE.read_text(encoding="utf-8").splitlines():
            if "\t" in ln:
                d, pg = ln.split("\t", 1)
                done.add((d, int(pg)))
    hang = _load_set(HANG)
    if hang:
        for d, pg in sorted(hang):
            if (d, pg) in set(tasks()):
                with FAIL.open("a", encoding="utf-8") as f:
                    f.write(f"{d}\t{pg}\t分析死循环（pdfminer 卡死；已加入跳过名单）\n")
        todo = [t for t in todo if t not in hang]
    todo = [t for t in todo if t not in done]
    if args.shard:
        i, k = (int(x) for x in args.shard.split("/"))
        todo = todo[i::k]
    if args.limit:
        todo = todo[: args.limit]
    print(f"总页 {len(tasks())} / 已完成 {len(done)} / 本次 {len(todo)}"
          f"（并发 {args.workers} · force={bool(args.force)} · tag={args.tag or '-'}）", flush=True)
    if not todo:
        print(json.dumps({"remaining": 0}, ensure_ascii=False))
        return 0
    from zjnote.llm.client import LLM
    t0 = time.time()
    ok = err = 0
    DONE.parent.mkdir(parents=True, exist_ok=True)

    def one(item: tuple[str, int]) -> tuple[tuple[str, int], str, int]:
        doc, pg = item
        _mark_current(item, add=True)
        try:
            with LLM(s) as llm:
                out = F.analyze_page(s, llm, doc, pg, translate=True, force=args.force)
            n = sum(len(r.get("texts") or []) for r in out.get("regions") or [])
            errs = [f"{r.get('region_id')}:{k}" for r in out.get("regions") or []
                    for k in ("error", "extra_translate_error", "translation_error")
                    if r.get(k) or (r.get("snap_stats") or {}).get(k)]
            if errs:
                return item, f"sidecar_error:{errs[:2]}", n
            return item, "", n
        except Exception as e:                                   # noqa: BLE001
            return item, f"{type(e).__name__}: {str(e)[:120]}", 0
        finally:
            _mark_current(item, add=False)

    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as ex:
        futs = {ex.submit(one, t): t for t in todo}
        for i, fut in enumerate(as_completed(futs), 1):
            item, e, n = fut.result()
            if e:
                err += 1
                with FAIL.open("a", encoding="utf-8") as f:
                    f.write(f"{item[0]}\t{item[1]}\t{e}\n")
            else:
                ok += 1
                with DONE.open("a", encoding="utf-8") as f:
                    f.write(f"{item[0]}\t{item[1]}\n")
            if i % 10 == 0:
                print(f"  [{time.strftime('%H:%M:%S')}] {i}/{len(todo)} ok={ok} err={err} "
                      f"({round(time.time() - t0)}s)", flush=True)
    print(json.dumps({"total": len(todo), "ok": ok, "err": err,
                      "seconds": round(time.time() - t0, 1)}, ensure_ascii=False))
    return 0 if err == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
