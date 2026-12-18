#!/usr/bin/env python3
"""前端交互时延探针（v1.38.0 · 每批改动的**性能基线**）。

为什么单独做一个：`qa browser` 是**功能门**，它只能告诉你"没坏"，不能告诉你"没变慢"。
本轮用户的红线是"严禁任何形式任何细节的性能倒退"，所以每次改动前后都要有同一把尺子量
同一批交互。这个脚本就是那把尺子：5 个场景，各跑 N 轮取中位，输出可比对的 JSON。

场景：
  S1 文献池点「阅读」→ 正文首个 `.par` 出现           （冷启动路径）
  S2 论文 A → 论文 B 切换 → 正文首个 `.par` 来自 B      （同时校验串档：见 `docB_ok`）
  S3 文献池「文献引用」下拉：打开时延 / 点击外部关闭时延
  S4 阅读器里点「图内文字」→ 图卡状态行出现终态        （图内文字链路）
  S5 翻页（第 1 页 → 第 2 页）→ 正文重绘完成

用法：
  python3 scripts/ui_latency_probe.py --tag base --rounds 3
  python3 scripts/ui_latency_probe.py --tag after --rounds 3
  python3 scripts/ui_latency_probe.py --diff base after     # 比对两份结果

纪律：只读操作（除 S2 会切换文档、S3 会开关下拉），不写任何业务数据、不触发批量任务。
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / ".pylibs"))

BASE_URL = "http://127.0.0.1:8788"
OUT_DIR = ROOT / "data" / "diag" / "uiperf"
DOC_A = "ml.agent/2611.17320"        # Learning When Diffusion LM Should Regenerate
DOC_B = "ml.agent/2611.17323"        # AgentSSL


def _ensure_playwright():
    os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(Path.home() / ".cache" / "ms-playwright"))
    try:
        from zjnote.qa.browser import _ensure_libs
        from zjnote.config import load_settings
        ld, _err = _ensure_libs(load_settings())
        if ld:
            os.environ["LD_LIBRARY_PATH"] = ld + (":" + os.environ["LD_LIBRARY_PATH"]
                                                  if os.environ.get("LD_LIBRARY_PATH") else "")
    except Exception:                                # noqa: BLE001
        pass
    from playwright.sync_api import sync_playwright
    return sync_playwright


def _open_reader(pg, doc: str, page: int = 1) -> float:
    """从文献池走「阅读」进阅读器，返回"首块出现"的毫秒数。"""
    pg.goto(f"{BASE_URL}/#papers", wait_until="domcontentloaded", timeout=40000)
    pg.wait_for_selector(".card[data-doc]", timeout=40000)
    t0 = time.perf_counter()
    pg.evaluate("""(id) => { const b=[...document.querySelectorAll('.card[data-doc]')]
        .find(c => c.dataset.doc === id);
        if (b) b.querySelector('[data-act="read"]')?.click(); }""", doc)
    pg.wait_for_selector("#view-reader .par", timeout=60000)
    return (time.perf_counter() - t0) * 1000


def _first_par_text(pg) -> str:
    try:
        return (pg.eval_on_selector("#view-reader .par", "e => (e.innerText||'').slice(0,160)") or "")
    except Exception:                                # noqa: BLE001
        return ""


def probe(rounds: int) -> dict:
    sync_playwright = _ensure_playwright()
    rows: dict[str, list] = {k: [] for k in
                             ("S1_open_A", "S2_switch_A_to_B", "S3_menu_open",
                              "S3_menu_close_outside", "S4_fig_text", "S4b_fig_same_doc",
                              "S5_flip_page")}
    docB_ok = []
    first_pars: list[str] = []
    stale_flags: list[bool] = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        ctx = browser.new_context(viewport={"width": 1500, "height": 1000})
        pg = ctx.new_page()
        for _ in range(rounds):
            # ---- S1：冷启动进阅读器
            try:
                rows["S1_open_A"].append(round(_open_reader(pg, DOC_A), 1))
            except Exception as e:                   # noqa: BLE001
                rows["S1_open_A"].append(None)
                print(f"  ! S1 {type(e).__name__}: {e}", file=sys.stderr)

            # ---- S2：A → B 切换（并校验首块确实来自 B）
            try:
                t0 = time.perf_counter()
                # **用户真实路径**：回文献池、点另一篇的「看译文」。
                # （原先用 `#r-doc` 的 select 切换，但页面重新加载后 option 列表可能还没填好，
                #  `s.value = id` 会被静默忽略 → 探针以为切换了、其实还停在上一篇，误报串档。）
                pg.goto(f"{BASE_URL}/#papers", wait_until="domcontentloaded", timeout=40000)
                pg.wait_for_selector(".card[data-doc]", timeout=40000)
                pg.evaluate("""(id) => { const b=[...document.querySelectorAll('.card[data-doc]')]
                    .find(c => c.dataset.doc === id);
                    if (b) b.querySelector('[data-act="read"]')?.click(); }""", DOC_B)
                # **关键**：不能只等 `.par` 出现 —— 上一次渲染的 .par 还在 DOM 里，
                # 会立刻匹配到论文 A 的内容（这一步最初就误判成"串档"）。
                # 正确做法：等首块**不再是 A 的内容**；等不到（超时）才说明真的残留。
                try:
                    pg.wait_for_function("""() => {
                        const el = document.querySelector('#view-reader .par');
                        if (!el) return false;
                        const t = el.innerText || '';
                        return !/Learning When Diffusion|remasking|MDLM/.test(t);
                    }""", timeout=30000)
                    stale = False
                except Exception:                    # noqa: BLE001
                    stale = True
                time.sleep(0.2)
                ms = (time.perf_counter() - t0) * 1000
                rows["S2_switch_A_to_B"].append(round(ms, 1))
                txt = _first_par_text(pg)
                first_pars.append(txt[:120])
                # 串档判据：**A 的首页文本不能出现**（A 讲 diffusion/remasking），
                # 且 B 的首页应该能读到 SSL/Agent 相关词。两者都满足才算没串档。
                a_markers = ("diffusion", "remasking", "MDLM")
                b_markers = ("SSL", "Agent", "MLE", "agent", "semi-supervised",
                             "Semi-Supervised", "unlabeled", "Unlabeled")
                stale_flags.append(stale)
                docB_ok.append((not stale) and (not any(m in txt for m in a_markers))
                               and any(m in txt for m in b_markers))
            except Exception as e:                   # noqa: BLE001
                rows["S2_switch_A_to_B"].append(None)
                docB_ok.append(False)
                print(f"  ! S2 {type(e).__name__}: {e}", file=sys.stderr)

            # ---- S3：引用下拉（打开 / 点外部关闭）
            try:
                pg.goto(f"{BASE_URL}/#papers", wait_until="domcontentloaded", timeout=40000)
                pg.wait_for_selector(".card[data-doc]", timeout=40000)
                t0 = time.perf_counter()
                pg.evaluate("""() => document.querySelector('.card[data-doc] [data-act="cite"]')?.click()""")
                pg.wait_for_selector("[data-citemenu]:not([hidden])", timeout=30000)
                rows["S3_menu_open"].append(round((time.perf_counter() - t0) * 1000, 1))
                t0 = time.perf_counter()
                # 点"页面空白"（body 左上角，避开菜单与卡片）
                pg.mouse.click(4, 4)
                closed = pg.evaluate("""() => {
                    const m = document.querySelector('[data-citemenu]');
                    return !!m && m.hidden === true; }""")
                rows["S3_menu_close_outside"].append(
                    round((time.perf_counter() - t0) * 1000, 1) if closed else None)
            except Exception as e:                   # noqa: BLE001
                rows["S3_menu_open"].append(None)
                rows["S3_menu_close_outside"].append(None)
                print(f"  ! S3 {type(e).__name__}: {e}", file=sys.stderr)

            # ---- S4：图内文字（点第一张图的按钮直到状态行出现终态）
            # 注意：论文 A 的图在 p9、p1 没有图卡 —— 直接深链到 p9，否则永远找不到按钮。
            try:
                pg.goto(f"{BASE_URL}/#reader?doc={DOC_A}&page=9",
                        wait_until="domcontentloaded", timeout=60000)
                pg.wait_for_selector("#view-reader [data-act=\"figtext\"]", timeout=60000)
                t0 = time.perf_counter()
                hit = pg.evaluate("""() => {
                    const b = document.querySelector('#view-reader [data-act="figtext"]');
                    if (b) { b.click(); return true; } return false; }""")
                if hit:
                    pg.wait_for_function("""() => {
                        const s = document.querySelector('#view-reader .figstate');
                        return !!s && !/识别图内文字/.test(s.textContent || ''); }""",
                                         timeout=90000)
                    rows["S4_fig_text"].append(round((time.perf_counter() - t0) * 1000, 1))
                else:
                    rows["S4_fig_text"].append(None)
            except Exception as e:                   # noqa: BLE001
                rows["S4_fig_text"].append(None)
                print(f"  ! S4 {type(e).__name__}: {e}", file=sys.stderr)

            # ---- S4b：**同一文档内**点图内文字（换文档不清缓存，这才是真实阅读路径）
            # 用来区分"S4 变慢是因为每次换文档都清缓存"还是"图内文字链路本身变慢"。
            try:
                pg.goto(f"{BASE_URL}/#reader?doc={DOC_A}&page=9",
                        wait_until="domcontentloaded", timeout=60000)
                pg.wait_for_selector("#view-reader [data-act=\"figtext\"]", timeout=60000)
                time.sleep(1.0)                      # 让首帧/缓存稳定
                t0 = time.perf_counter()
                # 先点一次把缓存填满（不计时）
                if pg.evaluate("""() => { const b=document.querySelector('#view-reader [data-act="figtext"]');
                    if (b && !b.disabled) { b.click(); return true; } return false; }"""):
                    pg.wait_for_function("""() => {
                        const s = document.querySelector('#view-reader .figstate');
                        return !!s && !/识别图内文字/.test(s.textContent || ''); }""", timeout=90000)
                    # 再点一次：此时缓存已就绪（真实阅读里反复看同一张图就是这种命中）
                    t0 = time.perf_counter()
                    pg.evaluate("""() => { const b=document.querySelector('#view-reader [data-act="figtext"]');
                        if (b && !b.disabled) b.click(); }""")
                    pg.wait_for_function("""() => {
                        const s = document.querySelector('#view-reader .figstate');
                        return !!s && !/识别图内文字/.test(s.textContent || ''); }""", timeout=90000)
                    rows["S4b_fig_same_doc"].append(round((time.perf_counter() - t0) * 1000, 1))
                else:
                    rows["S4b_fig_same_doc"].append(None)
            except Exception as e:                   # noqa: BLE001
                rows["S4b_fig_same_doc"].append(None)
                print(f"  ! S4b {type(e).__name__}: {e}", file=sys.stderr)

            # ---- S5：翻页（判据 = 页码**发生变化**，不能写死"变成 2"：S4 会把我们带到 p9）
            try:
                _pn0 = pg.evaluate("() => (document.querySelector('#r-pageno')||{}).textContent || ''")
                t0 = time.perf_counter()
                pg.keyboard.press("ArrowRight")
                pg.wait_for_function("""(prev) => {
                    const el = document.querySelector('#r-pageno');
                    return el && el.textContent.trim() !== prev.trim(); }""", arg=_pn0, timeout=60000)
                rows["S5_flip_page"].append(round((time.perf_counter() - t0) * 1000, 1))
            except Exception as e:                   # noqa: BLE001
                rows["S5_flip_page"].append(None)
                print(f"  ! S5 {type(e).__name__}: {e}", file=sys.stderr)
        browser.close()
    res = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "rounds": rounds,
           "docB_first_par_ok": docB_ok, "docB_first_par_text": first_pars,
           "docB_stale_timeout": stale_flags,
           "rows": rows, "median": {}}
    for k, v in rows.items():
        ok = [x for x in v if isinstance(x, (int, float))]
        res["median"][k] = round(statistics.median(ok), 1) if ok else None
    return res


def diff(tag_a: str, tag_b: str) -> int:
    a = json.loads((OUT_DIR / f"{tag_a}.json").read_text(encoding="utf-8"))
    b = json.loads((OUT_DIR / f"{tag_b}.json").read_text(encoding="utf-8"))
    print(f"{'scenario':24s} {tag_a:>10s} {tag_b:>10s} {'delta':>9s}  verdict")
    bad = 0
    for k in a["median"]:
        x, y = a["median"].get(k), b["median"].get(k)
        if x is None or y is None:
            print(f"{k:24s} {str(x):>10s} {str(y):>10s} {'—':>9s}  (缺数据)")
            continue
        d = y - x
        rel = d / x if x else 0
        # 判据：绝对 >50 ms **且** 相对 >5% 才算退化（前端时延本身有 ±20 ms 抖动）
        verdict = "REGRESS" if (d > 50 and rel > 0.05) else ("better" if (d < -50 and rel < -0.05) else "same")
        if verdict == "REGRESS":
            bad += 1
        print(f"{k:24s} {x:10.1f} {y:10.1f} {d:+9.1f}  {verdict} ({rel*100:+.1f}%)")
    okA = all(a["docB_first_par_ok"]) if a["docB_first_par_ok"] else False
    okB = all(b["docB_first_par_ok"]) if b["docB_first_par_ok"] else False
    print(f"\n串档校验（首块来自论文B）: {tag_a}={okA}  {tag_b}={okB}")
    print("结论：" + ("无性能退化且串档校验通过" if (not bad and okB) else
                     f"⚠️ {bad} 项退化" if bad else "⚠️ 串档校验未通过"))
    return 0 if (not bad and okB) else 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", default="")
    ap.add_argument("--rounds", type=int, default=3)
    ap.add_argument("--diff", nargs=2, metavar=("A", "B"))
    a = ap.parse_args()
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    if a.diff:
        return diff(a.diff[0], a.diff[1])
    if not a.tag:
        print(__doc__)
        return 2
    res = probe(a.rounds)
    (OUT_DIR / f"{a.tag}.json").write_text(json.dumps(res, ensure_ascii=False, indent=1),
                                           encoding="utf-8")
    print(json.dumps({"tag": a.tag, "median": res["median"],
                      "docB_first_par_ok": res["docB_first_par_ok"]},
                     ensure_ascii=False, indent=1))
    print("->", OUT_DIR / f"{a.tag}.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
