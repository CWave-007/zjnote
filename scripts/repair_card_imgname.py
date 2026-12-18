#!/usr/bin/env python3
"""scripts/repair_card_imgname.py —— P1-10c 存量修复：卡图文件名不变量（`img == p<page>_<idx>.png`）。

## 为什么需要它（根因，不是历史脏数据）

`layout.normalize_card_idx()`（`zjnote/reading/layout.py`）在**卡图已经渲染之后**把
`fig.idx` 从区域编号（100/300/1…）归一到 `0..N-1`，但既不重渲卡图、也不改 `fig["img"]`
⇒ 磁盘上仍是 `p<page>_<100>.png`，而块缓存里的 `fig.img` 也还挂着旧名。后果：

* **W34 语义错**：门禁按"当前 idx"取 `p<page>_<idx>.rect` 戳，拿到的是**另一张卡**的矩形
  （现场 `networks/2605.20982 p6`）；
* 前端按 `idx` 取 `p<page>_<idx>.png` 直接 404（`figure_img` 目前只能靠 `v=<sha8>` 反查兜底）。

P1-10b 普查（`.work/r48/evidence/p1-10b-imgname-census.json`）：全库 **1,722 张卡 / 394 篇**
命中。机制层面的根治在 `layout.repair_card_img_names()`（归一化之后 + 热缓存路径都会跑）；
本脚本负责**存量**：把剩下的页逐页过一遍，并留审计。

## 修法（与机制同源，不另立口径）

对每个违规卡（判据 = `layout.repair_card_img_names`）：
1. **纯改名**：旧文件存在、名字属于本页、`.rect` 戳就是该卡矩形 → `os.replace` 到
   `p<page>_<new>.png`（PNG 与戳一起搬，**不重渲**，同 rect 的渲染是确定性的）；
2. **重渲兜底**：旧文件缺失 / 戳与当前矩形不符 → `figures.crop_region()` 按当前矩形重渲；
3. **同页互换**：两步改名（先挪到 `.repair-*` 临时名，再落目标名），绝不互相覆盖；
4. 修完回写 `page_layout.blocks_json`（保留原 `_sig`），让热缓存下一次直接命中干净数据。

> 侧车（`p<page>.zh.json`）**不含卡图文件名字段**（只有 `rect`/`crop_sha`），改名不改内容、
> `crop_sha` 不变 ⇒ 侧车无需改；重渲路径的 `crop_sha` 由 `crop_region` 的调用方口径另行
> 处理（本脚本不伪造侧车字段，遵守"侧车只能由归属管线写"的既定纪律）。

## 隔离与审计纪律（P1-9b / `scripts/_guard.py`）

* **默认 dry-run**：只打印/落审计清单，不动任何文件与 DB；
* 写真库必须 `--apply --allow-real`；在 `ZJNOTE_HOME=/tmp/<copy>` 副本里 `--apply` 免授权；
* **机制开关**：`ZJNOTE_CARDIMG_REPAIR=0` 时读路径修复整体关闭（只报告不搬文件），
  此时脚本 `--apply` 会明确拒绝（exit 2），只允许 `--census-only` 的"只报告"演练；
* 每批 ≤ `--batch-size 50` 页，逐批 commit，逐页/逐批落 `--audit-jsonl`（含旧名→新名、模式、
  旧 `.rect`、重渲兜底原因），失败页单独列出、不中断整批；
* 跑前请确认无并发写库：`ps aux | grep -E "qa tasks|measure_|pytest"`。

## 用法

```bash
# 0) 只看普查计数（只读，约 15 s：3,371 页 / 90 MB blocks_json）
python3 scripts/repair_card_imgname.py --census-only

# 1) dry-run：列出要修的页与卡（默认全库、按 50 页/批展示）
python3 scripts/repair_card_imgname.py --limit-pages 50
python3 scripts/repair_card_imgname.py --census .work/r48/evidence/p1-10b-imgname-census.json

# 2) 副本库演练（不写用户库）
ZJNOTE_HOME=/tmp/p1_10c_lib python3 scripts/repair_card_imgname.py --apply

# 3) 真库分批（每批 ≤50 页，多次执行；--limit-pages 控制本次修多少页）
python3 scripts/repair_card_imgname.py --apply --allow-real --limit-pages 50
```

写域：本脚本只写 ①`data/figures/`（卡图/`.rect`，派生物）②`page_layout.blocks_json`（派生缓存）
③审计 jsonl（`data/qa/`）。**不动** PDF、`meta.json`、`note.md`、侧车、`bib/`。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

# P1-9b：脚本隔离守卫（读真实库允许；写真实库需 --allow-real，见 scripts/_guard.py）
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / ".pylibs"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import _guard  # noqa: E402

_SCRIPT = "repair_card_imgname"


# ---------------------------------------------------------------------------
# 读路径（一律只读连接；口径复用 layout 的实现，不另写一套）
# ---------------------------------------------------------------------------

def _load_blocks(conn, doc_id: str, page: int) -> dict | None:
    """读一页的 `blocks_json` 原文（dict 形态：`_sig`/`pages`/`cont_in`/`blocks`）。"""
    row = conn.execute(
        "SELECT blocks_json FROM page_layout WHERE doc_id=? AND page=?", (doc_id, page)
    ).fetchone()
    if not row or not row["blocks_json"]:
        return None
    try:
        payload = json.loads(row["blocks_json"])
    except ValueError as exc:                      # 坏缓存：显式上报给调用方
        return {"_bad_json": f"{type(exc).__name__}: {exc}"}
    return payload if isinstance(payload, dict) else None


def _classify(settings, doc_id: str, page: int, blocks: list[dict]) -> dict:
    """**只读预演**：直接调用产品侧的唯一计划函数 `layout.card_img_fix_plan()`。

    ⚠️ 脚本**不重新推导判据**（文件名拼法/戳容差/同页冲突处理都在 `layout` 里），
    否则 dry-run 说的和 apply 做的会漂移。
    """
    from zjnote.reading import layout as L

    plan = L.card_img_fix_plan(settings, doc_id, page, blocks)
    return {"doc_id": doc_id, "page": page, "plan": plan["plan"],
            "errors": plan["errors"], "renamed": plan["renamed"],
            "rendered": plan["rendered"], "cards": plan["cards"]}


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------

def _pages_from_census(path: Path) -> tuple[list[tuple[str, int]], dict]:
    """从 P1-10b 普查 JSON 取"受影响的页"（去重、保序），作为修复范围。"""
    data = json.loads(path.read_text(encoding="utf-8"))
    seen: set[tuple[str, int]] = set()
    pages: list[tuple[str, int]] = []
    for rec in data if isinstance(data, list) else []:
        try:
            key = (str(rec["doc_id"]), int(rec["page"]))
        except (KeyError, TypeError, ValueError):
            continue
        if key in seen:
            continue
        seen.add(key)
        pages.append(key)
    return pages, {"census_file": str(path), "census_cards": len(data or []),
                   "census_pages": len(pages)}


def _census(settings, args) -> dict:
    """全库普查不变量（委托 `layout.census_card_img_names`，阈值 0 口径）。"""
    from zjnote.reading import layout as L

    return L.census_card_img_names(settings, full=True, max_violations=10_000)


def _verify_binding_page(settings, doc_id: str, page: int) -> dict:
    """复核一页的 binding：侧车有 regions、`binding_missing` 为假、且每张卡与某 region IoU ≥0.95。

    `page_blocks(write=False)` 走只读区间（不落盘块缓存/图卡），所以这步不会污染修复结果。
    """
    from zjnote.reading import geom
    from zjnote.reading import layout as L

    side = Path(settings.data_dir) / "figures" / str(doc_id).replace("/", "__") / \
        f"p{int(page)}.zh.json"
    if not side.is_file():
        return {"ok": False, "why": "no_sidecar"}
    try:
        j = json.loads(side.read_text(encoding="utf-8"))
    except ValueError as exc:
        return {"ok": False, "why": f"bad_sidecar {type(exc).__name__}"}
    if j.get("binding_missing"):
        return {"ok": False, "why": f"binding_missing:{j.get('binding_why')}"}
    regs = [r.get("rect") or {} for r in (j.get("regions") or []) if isinstance(r, dict)]
    if not regs:
        return {"ok": False, "why": "regions_empty"}
    pb = L.page_blocks(settings, doc_id, int(page), write=False)
    cards = []
    for b in pb.get("blocks") or []:
        f = b.get("fig") if isinstance(b, dict) else None
        if not isinstance(f, dict) or f.get("idx") is None:
            continue
        try:
            cards.append({k: float(f[k]) for k in ("x0", "y0", "x1", "y1")})
        except (KeyError, TypeError, ValueError):
            continue
    if not cards:
        return {"ok": False, "why": "no_cards_after_heal"}
    worst = 1.0
    for c in cards:
        best = 0.0
        for rr in regs:
            try:
                best = max(best, float(geom.iou(c, rr)))
            except (KeyError, TypeError, ValueError):
                continue
        worst = min(worst, best)
    return {"ok": worst >= 0.95, "why": "" if worst >= 0.95 else f"max IoU {worst:.3f}",
            "cards": len(cards), "regions": len(regs)}


def _fix_binding(settings, args, audit_fh, out: dict) -> None:
    """修**卡 ↔ region 绑定**两类（P3 在 `optics.coherent/th3j.5 p2` 报的 binding_missing 家族）。

    口径（与 `census_card_img_names` 的绑定 pass 完全一致）：
      * `no_region`：卡存在但侧车没有对应 region（含 `binding_why=cards_without_region`）；
      * `region_mismatch`：侧车自己的 manifest 已对当前版面，但 region rect 与卡 rect IoU<0.95。
    修法**只走归属管线** `figures.analyze_page(force=True)`（不手写侧车字段、不伪造译文）；
    写前备份旧侧车到 `data/qa/cardimg_binding_backup/`，预算不足则整批拒绝（与 `figures refresh` 同口径）。
    """
    from zjnote.reading import layout as L

    cns = L.census_card_img_names(settings, full=True, max_violations=10_000)
    pages = sorted({(v["doc_id"], int(v["page"])) for v in cns.get("violations") or []
                    if v.get("kind") in ("no_region", "region_mismatch")})
    out["binding"] = {"before": cns.get("binding"), "target_pages": len(pages)}
    print(f"[{_SCRIPT}] 绑定类目标页 {len(pages)}：{pages[:8]}", flush=True)
    if not pages:
        return
    if not args.apply:
        for doc, page in pages:
            rec = {"doc_id": doc, "page": page, "status": "planned_binding"}
            audit_fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        return
    # 预算门（防"预算耗尽还强制重算 → 把已有译文冲掉"，与 `zjnote figures refresh` 同口径）
    from zjnote.core import store as _store
    from zjnote.llm import budget as _budget
    conn = _store.connect(settings)
    try:
        chk = _budget.check(settings, conn)
    finally:
        conn.close()
    if not chk.get("ok", True):
        out["binding"]["refused"] = chk.get("reason") or "预算已用尽"
        print(f"[{_SCRIPT}] 拒绝重建侧车：{out['binding']['refused']}（现有侧车保持不动）",
              file=sys.stderr)
        return
    from zjnote.llm.client import LLM
    from zjnote.reading import figures as F

    llm = LLM(settings)
    backup = _guard.report_path(settings, "qa", "cardimg_binding_backup")
    backup.mkdir(parents=True, exist_ok=True)
    done = failed = 0
    for doc, page in pages:
        side = Path(settings.data_dir) / "figures" / str(doc).replace("/", "__") / \
            f"p{int(page)}.zh.json"
        try:
            if side.is_file():
                (backup / f"{str(doc).replace('/', '__')}_p{int(page)}.zh.json").write_bytes(
                    side.read_bytes())
            F.analyze_page(settings, llm, doc, int(page), target="zh", force=True)
        except Exception as exc:                     # noqa: BLE001 - 显式上报 + 审计
            failed += 1
            rec = {"doc_id": doc, "page": page, "status": "fail_binding",
                   "error": f"{type(exc).__name__}: {exc}"}
            audit_fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
            audit_fh.flush()
            continue
        ver = _verify_binding_page(settings, doc, int(page))
        rec = {"doc_id": doc, "page": page,
               "status": "fixed_binding" if ver.get("ok") else "partial_binding",
               "verify": ver}
        audit_fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        audit_fh.flush()
        if ver.get("ok"):
            done += 1
        else:
            failed += 1
    out["binding"].update({"fixed": done, "failed": failed})
    print(f"[{_SCRIPT}] 绑定类修复：{done} 页成功 / {failed} 页失败", flush=True)


def _run(settings, args, audit_fh, out: dict) -> None:
    conn_rw = None
    pages = None
    scope = {"mode": "full-scan"}
    if args.census:
        pages, scope = _pages_from_census(Path(args.census))
        scope["mode"] = "census-json"
    # ① 普查/定点：找出要修的页
    if pages is None:
        cns = _census(settings, args)
        out["before_census"] = {k: cns.get(k) for k in
                                ("mode", "pages_scanned", "cards", "docs", "n_violations",
                                 "by_kind", "error")}
        pages = sorted({(v["doc_id"], int(v["page"])) for v in cns.get("violations") or []})
        scope["mode"] = "full-scan"
    else:
        # 指定了普查 JSON 时也记一份 before 普查（供前后对照）；--no-census 可省
        if not args.no_census:
            cns = _census(settings, args)
            out["before_census"] = {k: cns.get(k) for k in
                                    ("mode", "pages_scanned", "cards", "docs",
                                     "n_violations", "by_kind", "error")}
    if args.docs:
        keep = {d.strip() for d in args.docs.split(",") if d.strip()}
        pages = [p for p in pages if p[0] in keep]
    if args.limit_pages:
        pages = pages[: int(args.limit_pages)]
    out["scope"] = {**scope, "pages_targeted": len(pages)}
    print(f"[{_SCRIPT}] 目标页 {len(pages)}（{scope}）；dry_run={not args.apply}", flush=True)
    if getattr(args, "fix_binding", False):
        _fix_binding(settings, args, audit_fh, out)

    if not pages:
        out["pages"] = 0
        return

    # ② 只读连接用于预演/校验；真写时另开可写连接（过 _guard 门禁）
    ro = _guard.sqlite_ro(Path(settings.db_path))
    ro.row_factory = __import__("sqlite3").Row
    if args.apply:
        conn_rw = _guard.sqlite_rw(Path(settings.db_path), script=_SCRIPT, write=True,
                                   allow_real=args.allow_real)
        conn_rw.row_factory = __import__("sqlite3").Row
    page_rows: list[dict] = []
    batch_no = 0
    try:
        for i in range(0, len(pages), max(1, int(args.batch_size))):
            batch_no += 1
            batch = pages[i:i + max(1, int(args.batch_size))]
            print(f"[{_SCRIPT}] 批 {batch_no}：页 {i + 1}–{i + len(batch)}", flush=True)
            done = 0
            for doc_id, page in batch:
                src = conn_rw if conn_rw is not None else ro
                payload = _load_blocks(src, doc_id, page)
                if payload is None:
                    page_rows.append({"doc_id": doc_id, "page": page,
                                      "status": "skip_no_cache"})
                    continue
                if payload.get("_bad_json"):
                    page_rows.append({"doc_id": doc_id, "page": page,
                                      "status": "fail_bad_json",
                                      "detail": payload["_bad_json"]})
                    continue
                blocks = payload.get("blocks") or []
                pre = _classify(settings, doc_id, page, blocks)
                if not pre["plan"]:
                    page_rows.append({"doc_id": doc_id, "page": page,
                                      "status": "clean", "detail": pre})
                    continue
                if not args.apply:
                    rec = {"doc_id": doc_id, "page": page, "status": "planned",
                           "renamed": pre["renamed"], "rendered": pre["rendered"],
                           "cards": pre["plan"]}
                    page_rows.append(rec)
                    audit_fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
                    continue
                from zjnote.reading import layout as L
                rep = L.repair_card_img_names(settings, doc_id, page, blocks)
                wrote = bool(rep.get("renamed") or rep.get("rendered"))
                if wrote:
                    payload["blocks"] = blocks
                    conn_rw.execute(
                        "UPDATE page_layout SET blocks_json=? WHERE doc_id=? AND page=?",
                        (json.dumps(payload, ensure_ascii=False), doc_id, page))
                    conn_rw.commit()
                    done += 1
                # 修后逐卡校验（不信任返回值，回读磁盘/字段）
                post = _classify(settings, doc_id, page, blocks)
                status = "fixed" if (wrote and not post["plan"]) else (
                    "partial" if wrote else "fail_noop")
                rec = {"doc_id": doc_id, "page": page, "status": status,
                       "renamed": rep.get("renamed"), "rendered": rep.get("rendered"),
                       "errors": rep.get("errors") or [],
                       "before": pre["plan"], "after_left": post["plan"]}
                page_rows.append(rec)
                audit_fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
                audit_fh.flush()
            if conn_rw is not None:
                conn_rw.commit()
            audit_fh.write(json.dumps({"batch": batch_no, "pages": len(batch),
                                       "written_pages": done,
                                       "ts": time.strftime("%Y-%m-%dT%H:%M:%S")},
                                      ensure_ascii=False) + "\n")
            audit_fh.flush()
    finally:
        if conn_rw is not None:
            conn_rw.close()
        ro.close()

    # ③ 修后普查（只有 apply 才有意义；dry-run 用 before 计数对照）
    if args.apply and not args.no_census:
        out["after_census"] = {k: _census(settings, args).get(k) for k in
                               ("mode", "pages_scanned", "cards", "docs",
                                "n_violations", "by_kind", "error")}
    fixed = [r for r in page_rows if r.get("status") == "fixed"]
    out.update({
        "pages": len(page_rows),
        "fixed": len(fixed),
        "planned": len([r for r in page_rows if r.get("status") == "planned"]),
        "clean": len([r for r in page_rows if r.get("status") == "clean"]),
        "partial": [r for r in page_rows if r.get("status") == "partial"][:50],
        "failed": [r for r in page_rows if str(r.get("status", "")).startswith("fail")][:50],
        "skipped": len([r for r in page_rows if r.get("status") == "skip_no_cache"]),
    })


def main() -> int:
    ap = argparse.ArgumentParser(
        description="P1-10c 存量修复：卡图文件名不变量 img == p<page>_<idx>.png（默认 dry-run）")
    _guard.add_apply(ap)
    _guard.add_allow_real(ap)
    ap.add_argument("--census", default="",
                    help="只修 P1-10b 普查 JSON 里的页（默认：全库扫描不变量违规页）")
    ap.add_argument("--census-only", action="store_true",
                    help="只跑全库普查并打印计数（不预演、不修）")
    ap.add_argument("--docs", default="", help="逗号分隔 doc_id 白名单（副本演练/定点复查）")
    ap.add_argument("--limit-pages", type=int, default=0, help="本次最多处理多少页（0=全部）")
    ap.add_argument("--batch-size", type=int, default=50, help="每批页数（≤50，默认 50）")
    ap.add_argument("--no-census", action="store_true", help="不跑前后全库普查（省 15 s×2）")
    ap.add_argument("--fix-binding", action="store_true",
                    help="同时修绑定类（卡无 region / region rect 与卡不符）：走 "
                         "figures.analyze_page(force=True) 重建侧车（需 LLM；预算不足则拒绝）")
    ap.add_argument("--json-out", default="", help="结果 JSON 路径（默认 data/qa/ 下带时间戳）")
    ap.add_argument("--audit-jsonl", default="",
                    help="逐页审计 jsonl 路径（默认 data/qa/ 下带时间戳）")
    args = ap.parse_args()
    batch = max(1, min(50, int(args.batch_size)))
    if batch != int(args.batch_size):
        print(f"[{_SCRIPT}] --batch-size 收口到 {batch}（每批 ≤50 页的纪律）", file=sys.stderr)
    args.batch_size = batch

    settings = _guard.settings_for_script(
        _SCRIPT, write=bool(args.apply), allow_real=args.allow_real,
        targets={"库根": str(_guard.real_root()), "真实库": _guard.is_real_library()})
    if args.apply:
        # 机制开关（lead 裁决）：`ZJNOTE_CARDIMG_REPAIR=0` 时**读路径与脚本都不搬文件**，
        # 只允许用 `--census-only` 做"只报告"演练。明确拒绝，避免"以为修了其实没修"。
        from zjnote.reading import layout as _lay0
        if not _lay0.cardimg_repair_enabled():
            print(f"[{_SCRIPT}] ZJNOTE_CARDIMG_REPAIR=0（读路径修复被关闭）："
                  f"--apply 不会搬任何文件；只报告请用 --census-only，"
                  f"要修请 unset 该环境变量", file=sys.stderr)
            return 2
    ts = time.strftime("%Y%m%d-%H%M%S")
    out: dict = {"script": _SCRIPT, "ts": ts, "apply": bool(args.apply),
                 "real_library": _guard.is_real_library(),
                 "root": str(_guard.real_root())}
    if args.census_only:
        cns = _census(settings, args)
        out["census"] = cns
        print(json.dumps({k: cns.get(k) for k in
                          ("mode", "pages_scanned", "cards", "docs", "n_violations",
                           "by_kind", "truncated", "error")},
                         ensure_ascii=False, indent=2))
        tr = (cns.get("violations") or [])[:10]
        if tr:
            print("违规样例：", json.dumps(tr, ensure_ascii=False, indent=1))
    else:
        audit_path = Path(args.audit_jsonl) if args.audit_jsonl else _guard.report_path(
            settings, "qa", f"cardimg_repair_{'apply' if args.apply else 'dryrun'}_{ts}.jsonl")
        audit_path.parent.mkdir(parents=True, exist_ok=True)
        with audit_path.open("w", encoding="utf-8") as fh:
            _run(settings, args, fh, out)
        out["audit_jsonl"] = str(audit_path)
        print(f"[{_SCRIPT}] 审计：{audit_path}")
        print(json.dumps({k: out.get(k) for k in
                          ("scope", "pages", "fixed", "planned", "clean", "skipped",
                           "before_census", "after_census", "binding")},
                         ensure_ascii=False, indent=2))
        if out.get("partial"):
            print(f"[{_SCRIPT}] ⚠ 部分未修好的页 {len(out['partial'])}："
                  f"{json.dumps(out['partial'][:3], ensure_ascii=False)}", file=sys.stderr)
        if out.get("failed"):
            print(f"[{_SCRIPT}] ⚠ 失败页 {len(out['failed'])}："
                  f"{json.dumps(out['failed'][:3], ensure_ascii=False)}", file=sys.stderr)

    out_path = Path(args.json_out) if args.json_out else _guard.report_path(
        settings, "qa", f"cardimg_repair_{ts}.json")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[{_SCRIPT}] 结果 JSON：{out_path}")
    # 退出码：dry-run 永远 0（只是预演）；apply 时"有失败/部分失败"→ 1（可审计的红）
    if args.apply and (out.get("partial") or out.get("failed")):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
