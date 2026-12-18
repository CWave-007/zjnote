#!/usr/bin/env python3
"""v1.53.10 全库图内文字侧车重生成（真入口 figures.analyze_page；可断点续跑/重试）。

优化：按 chunk 分配（每个 worker 复用同一个 LLM 客户端），失败页第二轮重试；
`ZJNOTE_NO_BREAKER=1` 防止一次超时封死整批；`--resume` 跳过已完成页。
"""
from __future__ import annotations
import argparse, json, os, sys, time, traceback
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def _pages_for(settings):
    base = Path(settings.data_dir) / "figures"
    out = []
    if not base.is_dir():
        return out
    for d in sorted(base.iterdir()):
        if not d.is_dir():
            continue
        doc = d.name.replace("__", "/")
        for f in d.glob("p*.zh.json"):
            try:
                out.append((doc, int(f.stem[1:].split(".")[0])))
            except Exception:
                pass
    return sorted(set(out))


def _status_of(rec: dict) -> str:
    """把运行记录归一为状态：translated / partial / no_regions / failed。

    兼容旧日志（没有 `status` 字段）：从 regions/texts/zh/stage/ok 反推，
    所以旧 `fig-full.jsonl` 里 32 条 `ok=True, regions=0` 会被识别为 `no_regions`。
    """
    st = str(rec.get("status") or "").strip()
    if st in ("translated", "partial", "no_regions", "failed"):
        return st
    try:
        regs = int(rec.get("regions") or 0)
        texts = int(rec.get("texts") or 0)
        zh = int(rec.get("zh") or 0)
    except Exception:
        return "failed"
    if rec.get("error") and not rec.get("ok"):
        return "failed"
    if regs <= 0:
        return "no_regions"
    if texts <= 0 or zh <= 0 or zh < texts:
        return "partial"
    if str(rec.get("stage") or "") not in ("", "translated"):
        return "partial"
    return "translated" if rec.get("ok") else "failed"


def _run_page(s, llm, doc: str, page: int, *, retries: int = 1) -> dict:
    """跑一页并给出**如实状态**（v1.54.0）：

    · `translated`：有图区、有图内文字、全部有译文且 stage=translated（才算 ok）；
    · `partial`   ：有图区但 0 文字 / 0 译 / 有空 target / stage 非 translated；
    · `no_regions`：版面没有图区（无侧车或 regions=0）——不再算成功；
    · `failed`    ：异常、chunk 失败、或侧车/区域带 error。

    "有 regions 但 0 译/空 target" 会**重试一次**（`retries=1`），仍不完整则如实记 partial，
    不静默、也不伪造侧车。
    """
    import time
    from zjnote.reading import figures
    t0 = time.time()
    rec = {"doc": doc, "page": page, "ok": False, "status": "failed", "attempts": 0, "ms": 0}
    last_err = ""
    for attempt in range(max(0, int(retries)) + 1):
        rec["attempts"] = attempt + 1
        try:
            r = figures.analyze_page(s, llm, doc, page, force=True, translate=True, persist=True)
            st = figures.figure_page_status(r)
            status = st["status"]
            if status == "no_texts":
                status = "partial"          # 有图区但 0 条文字：如实记 partial（不伪造文字）
            rec.update({"stage": r.get("stage"), "regions": st["regions"],
                        "texts": st["texts"], "zh": st["targets"],
                        "empty": st["empty_targets"], "status": status,
                        "ok": status == "translated", "error": st["error"]})
            if status == "partial" and attempt < int(retries) and (
                    st["texts"] <= 0 or st["targets"] <= 0 or st["empty_targets"] > 0):
                last_err = "partial-retry"
                continue
            if status == "failed" and attempt < int(retries):
                last_err = rec.get("error") or "failed-retry"
                continue
            break
        except Exception as e:                                     # noqa: BLE001
            last_err = f"{type(e).__name__}: {str(e)[:200]}"
            rec.update({"ok": False, "status": "failed", "error": last_err})
            if attempt < int(retries):
                continue
            break
    if rec.get("status") == "failed" and last_err and not rec.get("error"):
        rec["error"] = last_err
    rec["ms"] = round((time.time() - t0) * 1000)
    return rec


def _work_chunk(items):
    os.environ.setdefault("ZJNOTE_NO_BREAKER", "1")
    from zjnote.config import load_settings
    from zjnote.llm.client import LLM
    s = load_settings()
    recs = []
    try:
        with LLM(s) as llm:
            for doc, page in items:
                recs.append(_run_page(s, llm, doc, page, retries=1))
    except Exception as e:
        for doc, page in items:
            recs.append({"doc": doc, "page": page, "ok": False, "status": "failed",
                         "attempts": 0, "ms": 0,
                         "error": f"chunk-fail: {type(e).__name__}: {str(e)[:160]}"})
    return recs


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--workers", type=int, default=5)
    ap.add_argument("--chunk", type=int, default=6)
    ap.add_argument("--out", default="<repo>/.work/v153/regen-full/fig.jsonl")
    ap.add_argument("--retry-failed", action="store_true")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--pages-file", default="", help="只重生成这些图页（doc#pN 每行一个）")
    ap.add_argument("--reconcile-out", default="",
                    help="完整性对账 JSON 输出路径（默认 <out>.reconcile.json）")
    a = ap.parse_args()
    os.environ.setdefault("ZJNOTE_NO_BREAKER", "1")
    from zjnote.config import load_settings
    s = load_settings()
    items = _pages_for(s)
    if a.pages_file:
        # v1.53.11：显式页清单作为权威来源（洁净验收库会先清空 figures/ 侧车再全量重建；
        # 旧实现把 pages-file 与“现有侧车页”取交集 → 清空后交集为空，无法从零全量重建）。
        want = set()
        for line in Path(a.pages_file).read_text(encoding="utf-8").splitlines():
            if "#p" in line:
                d, pg = line.rsplit("#p", 1); want.add((d, int(pg)))
        items = sorted(want)
    if a.limit:
        items = items[:a.limit]
    out = Path(a.out)
    # v1.54.0：续跑按**状态**判定 —— translated/no_regions 是终态；partial/failed 可重试
    # （旧逻辑只认 `ok`：32 页 no_regions 被记成 ok 后“假完成”，partial 页却被混进 failed）。
    done_terminal, done_failed = set(), set()
    all_by_page: dict = {}
    if out.is_file():
        for line in out.read_text(encoding="utf-8").splitlines():
            try:
                r = json.loads(line)
            except Exception:
                continue
            k = (r.get("doc"), r.get("page"))
            all_by_page[k] = r                      # 同页多次尝试以最后一行为准
    for k, r in all_by_page.items():
        st = _status_of(r)
        if st in ("translated", "no_regions"):
            done_terminal.add(k)
        else:
            done_failed.add(k)
    if a.retry_failed:
        todo = [it for it in items if it in done_failed]
    else:
        todo = [it for it in items if it not in done_terminal]
    chunks = [todo[i:i + a.chunk] for i in range(0, len(todo), a.chunk)]
    print(f"pages_total={len(items)} already_terminal={len(done_terminal)} "
          f"retryable_before={len(done_failed)} todo={len(todo)} chunks={len(chunks)} "
          f"workers={a.workers}", flush=True)
    t0 = time.time(); done = 0
    counts = {"translated": 0, "partial": 0, "no_regions": 0, "failed": 0}
    failed = []
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "a", encoding="utf-8") as fo, ProcessPoolExecutor(max_workers=a.workers) as ex:
        futs = {ex.submit(_work_chunk, c): c for c in chunks}
        for fu in as_completed(futs):
            for rec in fu.result():
                done += 1
                st = _status_of(rec)
                counts[st] = counts.get(st, 0) + 1
                rec["status"] = st
                if st in ("partial", "failed"):
                    failed.append(f"{rec['doc']}#p{rec['page']}({st})")
                fo.write(json.dumps(rec, ensure_ascii=False) + "\n")
            fo.flush()
            if done % 20 < a.chunk or failed:
                print(f"[{done}/{len(todo)}] translated={counts['translated']} "
                      f"partial={counts['partial']} no_regions={counts['no_regions']} "
                      f"failed={counts['failed']} elapsed={round(time.time()-t0)}s "
                      f"last={rec.get('doc')}#p{rec.get('page')} {rec.get('ms')}ms "
                      f"{rec.get('error','')}", flush=True)
    print(f"DONE pages={done} translated={counts['translated']} partial={counts['partial']} "
          f"no_regions={counts['no_regions']} failed={counts['failed']} "
          f"elapsed={round(time.time()-t0)}s", flush=True)
    print("non-translated:", failed[:80], flush=True)
    # ===== v1.54.0：目标页 vs 有效侧车完整性对账（纯读；不写/不改侧车） =====
    try:
        from zjnote.reading import figures as _figs_rec
        # 目标页的终态以磁盘日志为准（含历史记录），no_regions 显式登记后不算缺口
        for line in (out.read_text(encoding="utf-8").splitlines() if out.is_file() else []):
            try:
                r = json.loads(line)
            except Exception:
                continue
            all_by_page[(r.get("doc"), r.get("page"))] = r
        nr_pages = [k for k, r in all_by_page.items() if _status_of(r) == "no_regions"]
        rec = _figs_rec.reconcile_figure_sidecars(s, items, target="zh",
                                                  no_regions_pages=nr_pages)
        rec_out = Path(a.reconcile_out) if a.reconcile_out else Path(str(out) + ".reconcile.json")
        try:
            rec_out.write_text(json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")
        except Exception:
            pass
        print("RECONCILE targets={targets} valid_sidecar={valid} translated={translated} "
              "partial={partial} no_regions={no_regions} missing={missing} "
              "empty_targets={empty_targets} unexplained={unexplained}".format(**rec), flush=True)
        if rec.get("partial_pages"):
            print("RECONCILE partial:", rec["partial_pages"][:20], flush=True)
        if rec.get("missing_pages"):
            print("RECONCILE missing:", rec["missing_pages"][:20], flush=True)
        print("RECONCILE written:", rec_out, flush=True)
    except Exception as e:                                          # noqa: BLE001
        print(f"RECONCILE failed: {type(e).__name__}: {e}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
