"""文献池**批量翻译**（v1.30.0 / P4）。

## 用户要的三件事（原话）

1. "从文献池里批量翻译" + 进度 **"批量翻译中 X/XX篇"**；
2. 默认 **只翻缺译文的页**，另给一个 **"强制重译"** 勾选（2026-11-12 锁定决策）；
3. 严格门控：**启动前先报预算**，超限即拒；每篇自检，**连续 3 篇 partial 自动暂停**。

## 为什么预估先做、跑完自停

v1.29.0 有一次自伤事故：一个后台自愈循环在 40 分钟里跑了 844 次 `figure_ocr` 计费调用
（≈ $0.42）才发现。那次的根因不是"模型贵"，而是**没人先算一下要花多少**。
所以这里的顺序是固定的：`plan()`（纯本地、不调模型）→ 估算 → 过预算闸 → 才允许 `run()`。

## 口径（写死在这里，避免各处漂移）

- **缺译文的页** = ① 没有译文 sidecar 的页；② sidecar 落后于当前版面的页
  （复用 `translate.stale_pages()` 的判据：可见块在 sidecar 里没有非空译文）。
- **强制重译** = 整本每一页都重翻，且 `use_cache=False`（缓存键含 prompt 版本，
  不显式关缓存的话"强制"重译会原样拿回旧译文）。
- **篇级自检**（跑完一篇立刻做）：
  `empty`（该翻却 0 条译文）/ `stale_left`（跑完仍缺）/ `geom_bad`（sidecar 块 rect 与版面块 rect 不一致）。
  任一非空 → 该篇判 `partial`；**连续 3 篇 `partial` 自动暂停**。
- **估算单位是 token**（不是美元）：v1.24.0 起产品面只显示 token，金额口径已移除。

## 估算常量从哪来（不许拍脑袋）

| 常量 | 值 | 来源 |
|---|---|---|
| `CHARS_PER_TOKEN` | 3.3 | 英文 tokenizer 经验值（≈4 字符/token，扣掉标点/换行） |
| `BLOCK_PROMPT_TOKENS` | **167** | **实测标定**：`ml.efficiency/2605.15284` p1–p2 强制重译（22 块 / 9,018 源字符 / 实际 8,152 token），扣掉纯字符部分后反解每块提示开销 |
| `OUT_RATIO` | 0.2725 | **实测**：`llm_calls` 里 `task='translate'` 累计 tokens_out / tokens_in = 2,441,988 / 8,961,897 |
| `SAFETY` | 1.35 | 安全系数（模型抖动 / 术语表命中差异 / 重试） |
| 每页块数 | **从本篇 sidecar 实测** | 取该篇已译页的 `len(blocks)` 均值；一篇都没有时用全库抽样均值（`basis` 会写明） |

> 首版把每块开销猜成 20 token、每页块数猜成 6 → 实测低估 **1.77×**（est 4,603 / actual 8,152）。
> 现在两个量都来自实测：块数从 sidecar 数，块开销反解。估算器准确率由每次任务的
> `est_vs_actual` 持续记录（>1 说明低估、<1 说明高估）。

跑完会把**实际** token 与估算一起写进结果（`actual_tokens` / `est_vs_actual`），
下次调参有据可依 —— 估算器自己的准确率也要被量。
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from zjnote.config import Settings

# 估算常量（改动请同步改模块 docstring 的表）
CHARS_PER_TOKEN = 3.3
BLOCK_PROMPT_TOKENS = 167     # 每块提示的固定开销（实测标定，见 docstring）
OUT_RATIO = 0.2725            # tokens_out / tokens_in（实测）
SAFETY = 1.35                 # 安全系数
DEFAULT_BLOCKS_PER_PAGE = 12  # 连一篇译文都没有时的兜底（全库抽样均值 ≈12）
# 单次批量任务的硬上限（token）。用户可在 settings.translate.batch_max_tokens 覆盖。
DEFAULT_BATCH_MAX_TOKENS = 1_200_000
# 连续多少篇 partial 自动暂停
PAUSE_AFTER_PARTIAL = 3
# 空译判定里"可见块"的角色（与 stale_pages 同口径）
VISIBLE_ROLES = ("body", "heading", "title", "abstract")


# ---------------------------------------------------------------- 基础查询
def _translations_dir(settings: Settings) -> Path:
    return Path(settings.data_dir) / "translations"


def doc_page_files(settings: Settings) -> dict[str, list[Path]]:
    """一次 glob：doc_id → 该篇所有译文 sidecar（批量计划复用，避免逐篇重扫）。"""
    out: dict[str, list[Path]] = {}
    for f in sorted(_translations_dir(settings).glob("*/p*.json")):
        out.setdefault(f.parent.name.replace("__", "/"), []).append(f)
    return out


def pages_total(settings: Settings, doc_id: str) -> int:
    """整篇页数。取版面缓存里的 `pages`（PDF 页数），失败返回 0。"""
    from zjnote.reading import layout as layout_mod
    try:
        return int(layout_mod.page_blocks(settings, doc_id, 1, with_cont=False).get("pages") or 0)
    except Exception:
        return 0


def sidecar_page(settings: Settings, path: Path) -> int:
    try:
        d = json.loads(Path(path).read_text(encoding="utf-8"))
        return int(d.get("page") or 0)
    except Exception:
        return 0


def _sidecar_of(settings: Settings, doc_id: str, page: int, target: str = "zh") -> dict:
    from zjnote.reading import translate as tr
    try:
        p = tr.sidecar_path(settings, doc_id, page)
        if not p.is_file():
            return {}
        d = json.loads(p.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def page_state(settings: Settings, doc_id: str, page: int, *, target: str = "zh") -> str:
    """`done` / `empty` / `missing`——**只看 sidecar 自身**（不重算版面，快）。

    "落后于版面"的页由 `translate.stale_pages()` 判（需要版面，慢一些），
    计划阶段对**有 sidecar 的页**才做这一步。
    """
    d = _sidecar_of(settings, doc_id, page, target)
    if not d:
        return "missing"
    st = d.get("stats") or {}
    try:
        translated = int(st.get("translated") or 0)
    except Exception:
        translated = sum(1 for b in d.get("blocks") or [] if str(b.get("target") or "").strip())
    return "done" if translated > 0 else "empty"


# ---------------------------------------------------------------- 估算
def estimate_tokens(chars: int, blocks: int) -> dict:
    """按模块 docstring 的常量算 token 估算（输入��输出/合计）。"""
    chars = max(0, int(chars))
    blocks = max(0, int(blocks))
    tin = chars / CHARS_PER_TOKEN + blocks * BLOCK_PROMPT_TOKENS
    tout = tin * OUT_RATIO
    total = (tin + tout) * SAFETY
    return {"tokens_in": int(round(tin)), "tokens_out": int(round(tout)),
            "tokens": int(round(total)), "safety": SAFETY,
            "chars_per_token": CHARS_PER_TOKEN,
            "block_prompt_tokens": BLOCK_PROMPT_TOKENS, "out_ratio": OUT_RATIO}


def _profile_of(path: Path) -> tuple[int, int] | None:
    """单个 sidecar → (源文字符数, 块数)；读不动返回 None。"""
    try:
        d = json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return None
    blocks = d.get("blocks") or []
    chars = sum(len(str(b.get("source") or "")) for b in blocks
                if str(b.get("source") or "").strip())
    return (chars, len(blocks)) if chars else None


def _doc_profile(files: list[Path], *, sample: int = 5) -> tuple[int, int, int]:
    """该篇"每页字符数 / 每页块数"（从**已有译文 sidecar** 数，不重算版面）。

    返回 (每页字符数, 每页块数, 读了几页)；读不到返回 (0, 0, 0)。
    """
    tot_c = tot_b = n = 0
    for f in files[:sample]:
        pr = _profile_of(f)
        if not pr:
            continue
        tot_c += pr[0]
        tot_b += pr[1]
        n += 1
    if not n:
        return 0, 0, 0
    return tot_c // n, max(1, tot_b // n), n


def _global_profile(settings: Settings, *, sample: int = 20) -> tuple[int, int, int]:
    """全库抽样：每页字符数 / 每页块数（给"一篇译文都没有"的新文献兜底）。"""
    files = sorted(_translations_dir(settings).glob("*/p*.json"))
    step = max(1, len(files) // max(1, sample))
    tot_c = tot_b = n = 0
    for f in files[::step][:sample]:
        pr = _profile_of(f)
        if not pr:
            continue
        tot_c += pr[0]
        tot_b += pr[1]
        n += 1
    if not n:
        return 2200, DEFAULT_BLOCKS_PER_PAGE, 0
    return tot_c // n, max(1, tot_b // n), n


# ---------------------------------------------------------------- 计划
# 术语建模（v1.33.0）：每篇 1 次调用（摘要+前 2 页 ≈3–5k 输入、≤40 条输出）。
# 批量翻译若不把这笔算进去，用户看到"估算 N token"却多花 5% —— 正是他反复强调的"别偷偷烧 token"。
TERMS_BUILD_TOKENS = 5500


def plan(settings: Settings, doc_ids: list[str], *, target: str = "zh",
         force: bool = False, max_pages: int = 0, mode: str = "full") -> dict:
    """**纯本地**计划 + 估算（不调模型、不写盘）。返回 `{ok, reason, est, totals, docs, budget}`。

    `ok=False` 表示**应当拒绝启动**（没有要翻的页 / 超预算 / 超单次上限），`reason` 给用户看。
    """
    from zjnote.llm import budget as budget_mod
    from zjnote.core import store as _store

    t0 = time.time()
    files_map = doc_page_files(settings)
    gchars, gblocks, gsample = _global_profile(settings)

    docs: list[dict] = []
    terms_docs = 0                 # 需要现场建模术语表的篇数（会被计入估算）
    tot_pages = 0
    tot_chars = 0
    tot_blocks = 0
    total_pages_all = 0
    for doc_id in doc_ids:
        n = pages_total(settings, doc_id)
        if not n:
            docs.append({"doc_id": doc_id, "pages_total": 0, "planned": [],
                         "reason": "版面未就绪（读不到页数）", "basis": "none"})
            continue
        total_pages_all += n
        files = files_map.get(doc_id) or []
        have: dict[int, Path] = {}
        for f in files:
            p = sidecar_page(settings, f)
            if p:
                have[p] = f
        missing = [p for p in range(1, n + 1) if p not in have]
        stale: list[int] = []
        if not force and have:
            # 只对**有 sidecar 的页**判"落后"（要读版面，成本可控）
            from zjnote.reading import translate as tr
            for it in tr.stale_pages(settings, only_doc=doc_id, files=files):
                if int(it["page"]) not in missing:
                    stale.append(int(it["page"]))
        planned = sorted(range(1, n + 1)) if force else sorted(set(missing) | set(stale))
        if max_pages and len(planned) > max_pages:
            planned = planned[:max_pages]
        # v1.36.0（B3 修）：`mode="body"` 必须**真的**少算 —— 旧实现只在翻译时跳过
        # 参考文献/附录，`plan()` 仍按整页计费，于是 dry_run 对两种 mode 给出**一模一样**
        # 的页数与 token（实测 12/12、94,641 token），等于虚报预算。
        # 这里在计划阶段就用同一判定（`translate.scope_skip_map`）逐页核算：
        #   · 整页都是被跳过的块 → 该页不翻（不计页、不计 token）；
        #   · 部分跳过 → 按**剩余块数/字符数**折算（blocks_per_page 仍按整页给参考）。
        skipped_pages: list[int] = []
        if (mode or "full") == "body" and planned:
            try:
                from zjnote.reading import layout as _lay
                from zjnote.reading import translate as _tr
                _keep: list[int] = []
                _cut_blocks = 0
                _cut_chars = 0
                for _pg in planned:
                    try:
                        _blocks = _lay.page_blocks(settings, doc_id, _pg).get("blocks") or []
                    except Exception:
                        _keep.append(_pg)
                        continue
                    if not _blocks:
                        _keep.append(_pg)
                        continue
                    _skip = _tr.scope_skip_map(settings, _blocks)
                    if not _skip:
                        _keep.append(_pg)
                        continue
                    _kept = [b for i, b in enumerate(_blocks) if i not in _skip]
                    if not _kept:
                        skipped_pages.append(_pg)
                        continue
                    _keep.append(_pg)
                    _cut_blocks += len(_skip)
                    _cut_chars += sum(len(str(b.get("text") or "")) for i, b in enumerate(_blocks)
                                      if i in _skip)
                planned = _keep
            except Exception:
                _cut_blocks = _cut_chars = 0
        else:
            _cut_blocks = _cut_chars = 0
        # 字符/块数估算：有 sidecar 用本篇实测均值；没有就用全库抽样均值（basis 里写明）
        cpp, bpp, nsample = _doc_profile(files)
        basis = "doc_sidecar"
        if not cpp:
            cpp, bpp, basis = gchars, gblocks, "global_sample"
        chars = max(0, cpp * len(planned) - _cut_chars)
        blocks = max(0, bpp * len(planned) - _cut_blocks)
        tot_pages += len(planned)
        tot_chars += chars
        tot_blocks += blocks
        # 术语表：默认开、每篇一次建模。已有 `data/glossary/<doc>.json` 的篇 0 成本。
        terms_build = False
        try:
            from zjnote.reading import docterms as _dt
            if planned and _dt.enabled(settings) and not _dt.load(settings, doc_id):
                terms_build = True
                terms_docs += 1
        except Exception:
            terms_build = False
        docs.append({"doc_id": doc_id, "pages_total": n, "planned": planned,
                     "skipped_pages": skipped_pages,
                     "skipped_blocks": _cut_blocks, "skipped_chars": _cut_chars,
                     "missing": len(missing), "stale": len(stale),
                     "chars_per_page": cpp, "blocks_per_page": bpp,
                     "basis": basis, "sample_pages": nsample, "terms_build": terms_build,
                     "chars": chars, "blocks": blocks, "reason": ""})

    est = estimate_tokens(tot_chars, tot_blocks)
    if terms_docs:
        est["terms_tokens"] = terms_docs * TERMS_BUILD_TOKENS
        est["tokens"] = int(est.get("tokens") or 0) + est["terms_tokens"]
    _sk_pages = sum(len(d.get("skipped_pages") or []) for d in docs)
    _sk_blocks = sum(int(d.get("skipped_blocks") or 0) for d in docs)
    est.update({"skipped_pages": _sk_pages, "skipped_blocks": _sk_blocks,
                "mode": (mode or "full"),
                "pages": tot_pages, "docs": len(doc_ids), "chars": tot_chars,
                "blocks": tot_blocks, "terms_docs": terms_docs,
                "basis": ("global_sample" if any(d.get("basis") == "global_sample" for d in docs)
                          else "doc_sidecar")})
    # 预算闸：① 全局 token 上限已超 → 拒；② 估算 + 已用 > 上限 → 拒；③ 单次批量上限 → 拒
    b: dict = {"ok": True, "reason": "", "used_today": 0, "daily_cap": 0,
               "used_month": 0, "monthly_cap": 0}
    try:
        conn = _store.connect(settings)
        try:
            b = budget_mod.check(settings, conn)
        finally:
            conn.close()
    except Exception as exc:                                   # noqa: BLE001
        b = {"ok": True, "reason": f"预算读取失败（按不限制处理）：{type(exc).__name__}"}
    cap = int((settings.translate or {}).get("batch_max_tokens") or DEFAULT_BATCH_MAX_TOKENS)
    reason = ""
    if tot_pages <= 0:
        reason = ("没有需要翻译的页" if not force
                  else "选中的文献没有可翻的页（版面未就绪？先打开一次让它建版面）")
    elif not b.get("ok"):
        reason = f"预算已超限，拒绝启动：{b.get('reason')}"
    elif b.get("daily_cap") and b.get("used_today", 0) + est["tokens"] > b["daily_cap"]:
        reason = (f"估算 {est['tokens']:,} token，今日已用 {b.get('used_today', 0):,}，"
                  f"会超过当日上限 {b['daily_cap']:,} —— 拒绝启动")
    elif b.get("monthly_cap") and b.get("used_month", 0) + est["tokens"] > b["monthly_cap"]:
        reason = (f"估算 {est['tokens']:,} token，本月已用 {b.get('used_month', 0):,}，"
                  f"会超过当月上限 {b['monthly_cap']:,} —— 拒绝启动")
    elif est["tokens"] > cap:
        reason = (f"估算 {est['tokens']:,} token，超过单次批量上限 {cap:,}"
                  f"（settings.translate.batch_max_tokens）—— 请缩小范围或分批")
    return {"ok": not reason, "reason": reason, "est": est,
            "totals": {"docs": len(doc_ids), "pages_total": total_pages_all,
                       "pages_planned": tot_pages,
                       "docs_with_work": sum(1 for d in docs if d.get("planned"))},
            "docs": docs, "budget": b, "cap_tokens": cap, "force": bool(force),
            "target": target, "seconds": round(time.time() - t0, 2)}


# ---------------------------------------------------------------- 篇级自检
def selfcheck_doc(settings: Settings, doc_id: str, pages: list[int], *, target: str = "zh") -> dict:
    """跑完一篇立刻做的三项自检（`empty` / `stale_left` / `geom_bad`）。"""
    from zjnote.reading import layout as layout_mod
    from zjnote.reading import translate as tr

    empty: list[int] = []
    stale_left: list[int] = []
    geom_bad: list[dict] = []
    for p in pages:
        d = _sidecar_of(settings, doc_id, p, target)
        st = d.get("stats") or {}
        try:
            translated = int(st.get("translated") or 0)
        except Exception:
            translated = None
        if translated is None:
            translated = sum(1 for b in d.get("blocks") or []
                             if str(b.get("target") or "").strip())
        if translated == 0:
            # 只有"该翻"的页才算空译：可见块存在却一条译文都没有
            try:
                pb = layout_mod.page_blocks(settings, doc_id, p)
            except Exception:
                pb = {}
            vis = [b for b in pb.get("blocks") or []
                   if (b.get("role") or "") in VISIBLE_ROLES and not b.get("junk")]
            if vis:
                empty.append(p)
        # 几何：sidecar 里的块 rect 必须与当前版面同 id 块的 rect 一致
        try:
            pb2 = layout_mod.page_blocks(settings, doc_id, p)
        except Exception:
            pb2 = {}
        rect_of = {str(b.get("block_id")): (b.get("rect") or {}) for b in pb2.get("blocks") or []}
        for b in d.get("blocks") or []:
            bid = str(b.get("block_id") or "")
            r1 = b.get("rect") or {}
            r2 = rect_of.get(bid)
            if not bid or r2 is None or not r1:
                continue
            if any(abs(float(r1.get(k) or 0) - float(r2.get(k) or 0)) > 1e-6
                   for k in ("x0", "y0", "x1", "y1")):
                if len(geom_bad) < 5:
                    geom_bad.append({"page": p, "block": bid})
    # 跑完仍缺：只看本篇（复用 stale_pages 判据，文件一次性传入）
    try:
        files = doc_page_files(settings).get(doc_id) or []
        left = tr.stale_pages(settings, only_doc=doc_id, files=files)
        stale_left = [int(it["page"]) for it in left if int(it["page"]) in set(pages)]
    except Exception:
        stale_left = []
    verdict = "ok" if not (empty or stale_left or geom_bad) else "partial"
    return {"doc_id": doc_id, "pages": len(pages), "verdict": verdict,
            "empty": empty, "stale_left": stale_left, "geom_bad": geom_bad}


def _tokens_translate(settings: Settings) -> int:
    """累计 `task='translate'` 的 token（前后各取一次，差值 = 本次任务实际用量）。"""
    from zjnote.core import store as _store
    try:
        conn = _store.connect(settings)
        try:
            row = conn.execute(
                "SELECT COALESCE(SUM(tokens_in),0) + COALESCE(SUM(tokens_out),0)"
                " FROM llm_calls WHERE task='translate'").fetchone()
        finally:
            conn.close()
        return int(row[0] or 0)
    except Exception:
        return 0


# ---------------------------------------------------------------- 执行
def run(settings: Settings, llm, plan_obj: dict, *, on_page=None, on_doc=None,
        pause_after: int = PAUSE_AFTER_PARTIAL) -> dict:
    """按计划跑批量翻译。**逐篇自检 + 连续 partial 自动暂停 + 预算中途复核**。

    进度回调：
      - `on_page(done, total, msg)`：页级（`total` = 全批计划页数）；
      - `on_doc(doc_result)`：篇级（含自检结论）。
    """
    from zjnote.llm import budget as budget_mod
    from zjnote.core import store as _store
    from zjnote.reading import translate as tr

    # 实际 token 用**前后差值**量：`at` 列是 `%Y-%m-%dT%H:%M:%S`，任何格式转换都会让
    # 字符串比较失效（首版把 `T` 换成空格 → `"2026-11-12 16:.." < "2026-11-12T.."`
    # 于是把当天全部历史行都算进来，3 页的任务量出 40,716 token、偏差 14.5×）。
    _tok0 = _tokens_translate(settings)
    docs = plan_obj.get("docs") or []
    total = sum(len(d.get("planned") or []) for d in docs)
    done = 0
    out = {"docs": [], "pages_done": 0, "pages_total": total, "paused": "",
           "paused_reason": "", "started": time.strftime("%Y-%m-%dT%H:%M:%S"),
           "target": plan_obj.get("target") or "zh", "force": bool(plan_obj.get("force"))}
    consecutive_partial = 0
    _should_stop = None
    try:
        from zjnote.api import jobs as _jobs_mod
        _should_stop = _jobs_mod.should_stop
    except Exception:
        _should_stop = None
    for d in docs:
        doc_id = d.get("doc_id") or ""
        pages = d.get("planned") or []
        if not pages:
            continue
        # 第四十四轮 B1：**全文翻译必须先建本文术语**（用户反馈①）。
        # 旧实现把术语建模藏在 `translate_page()` 的第一页里：①失败一次就被进程级
        # `_TERMS_TRIED` 记住、整篇不再尝试，于是"全文都翻完了、术语表还没出"；
        # ②估算阶段明明按"每篇一次建模"算了钱，执行阶段却完全不可见。
        # v1.47.0（B3-03 / MC05-H6）：收敛到 `docterms.ensure_build_wait()` —— 与导入
        # 同步路径/增强任务/CLI 走**同一个**顺序不变量（同步等待 + 超时 + 失败降级）：
        # 成功→继续；失败/超时→**不阻断**（`terms_failed=True`，页侧车标 terms_pending，
        # 之后可 `translate stale --apply` 补译），并在篇级结果里给出 `terms_status`。
        _terms_failed = False
        _terms_status = ""
        try:
            from zjnote.reading import docterms as _dt_b
            if _dt_b.enabled(settings):
                _tw = _dt_b.ensure_build_wait(settings, doc_id, llm=llm)
                _terms_status = str(_tw.get("state") or "")
                _terms_failed = _terms_status not in ("built", "skipped", "disabled")
        except Exception:
            _terms_failed = False
            _terms_status = "failed"
        # v1.31.0：用户撤销 → 在**篇边界**停下（已翻完的页保留，结果里带 cancelled）
        if _should_stop and _should_stop():
            out["paused"] = "cancelled"
            out["paused_reason"] = "用户撤销"
            out["cancelled"] = True
            break
        # 中途预算复核：跑之前就超了 → 立刻停（不再烧一篇）
        try:
            conn = _store.connect(settings)
            try:
                b = budget_mod.check(settings, conn)
            finally:
                conn.close()
        except Exception:                                      # noqa: BLE001
            b = {"ok": True}
        if not b.get("ok"):
            out["paused"] = "budget"
            out["paused_reason"] = str(b.get("reason") or "预算超限")
            break
        d_done = []
        d_failed = []
        for p in pages:
            if _should_stop and _should_stop():
                out["paused"] = "cancelled"
                out["paused_reason"] = "用户撤销"
                out["cancelled"] = True
                break
            try:
                res = tr.translate_and_save(settings, llm, doc_id, p, target=out["target"],
                                            force=out["force"])
            except Exception as exc:                            # noqa: BLE001
                d_failed.append({"page": p, "error": f"{type(exc).__name__}: {str(exc)[:120]}"})
                res = None
            done += 1
            d_done.append(p)
            if on_page:
                try:
                    on_page(done, total, f"{doc_id} p{p}")
                except Exception as _e_cb:                     # noqa: BLE001
                    # v1.54.0：页边界回调里的**任务控制信号**（暂停/撤销）必须上抛，不能吞；
                    # 其余回调异常仍忽略（进度展示失败不影响翻译）。
                    if type(_e_cb).__name__ in ("JobPaused", "JobCancelled"):
                        raise
            if not res:
                continue
        chk = selfcheck_doc(settings, doc_id, d_done, target=out["target"])
        row = {"doc_id": doc_id, **chk, "terms_failed": _terms_failed,
               "terms_status": _terms_status, "failed": d_failed,
               "pages_done": [p for p in d_done if p not in {f["page"] for f in d_failed}]}
        out["docs"].append(row)
        out["pages_done"] += len(row["pages_done"])
        if on_doc:
            try:
                on_doc(row)
            except Exception:
                pass
        if out.get("cancelled"):
            break
        if row["verdict"] == "partial":
            consecutive_partial += 1
            if consecutive_partial >= pause_after:
                out["paused"] = "partial"
                out["paused_reason"] = (f"连续 {consecutive_partial} 篇自检 partial"
                                        f"（最后一篇 {doc_id}：空译 {len(row['empty'])} 页 /"
                                        f" 仍缺 {len(row['stale_left'])} 页 /"
                                        f" 几何不一致 {len(row['geom_bad'])} 处）")
                break
        else:
            consecutive_partial = 0
    # 实际 token（前后差值；估算器自己的准确率也要被量）
    actual = max(0, _tokens_translate(settings) - _tok0)
    out["actual_tokens"] = actual
    est = int((plan_obj.get("est") or {}).get("tokens") or 0)
    out["est_tokens"] = est
    out["est_vs_actual"] = round(actual / est, 3) if est else None
    out["finished"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    out["ok"] = not out["paused"] and not out["paused_reason"]
    return out
