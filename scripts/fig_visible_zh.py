#!/usr/bin/env python3
"""G1「可见文字被译率」——**把"侧车 → 界面"这一段纳入门禁**（v1.29.0 / P15）。

## 要解决的 gap

在这条门禁之前，所有度量都只看 sidecar 里有什么，或者只看 DOM 里热区有几个：
`fig_trans_quality` 量侧车内容、`V42` 量热区数量与遮挡、`W12n` 量状态行口径——
**没有任何一条量"侧车里已经译好的中文，到底有没有被画出来/列出来"**。
第二十八轮用户报的"译文丢了"正是从这条缝里漏掉的（16 条已译宽框被前端静默丢弃）。

## 判据（单一真相：侧车 + 当前图卡）

对每一页：

| 量 | 定义 | 期望 |
|---|---|---|
| `renderable` | 侧车里**画得出**热区的条数（`figures.renderable`，与前端同一口径） | — |
| `hidden` | 有中文译文、但**画不出热区**的条数（unlocated / merged / 整块框 / 空白框） | 前端必须用**图内浮层**（图上徽标 `译 N` + 面板）列出来（v1.30.0 P3 起；此前是卡片下方折叠列表） |
| `prose_missing` | `kind == prose` 且没有中文的条数（**该翻未翻**） | 0 |

再到真实浏览器里读 `window.__figStatus`（前端自己算的口径），逐项**对账**：

* `status.total` == `renderable`
* `status.hiddenZh` == `hidden`
* `status.missing` == `prose_missing`

任何一项不等 = 前端与后端**又用了两把尺子**（`hidden_translated != 0` 就是"译文悄悄消失"）。

用法：
    python3 scripts/fig_visible_zh.py                     # 点名 4 篇（默认页）
    python3 scripts/fig_visible_zh.py --port 8788 --json out.json
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / ".pylibs"), str(ROOT)]

# 默认样本：用户本轮点名的三篇 + 有自动题注/出口的那几页
DEFAULT_CASES = [
    ("math.optimization/2609.30914", 4),
    ("math.optimization/2609.30914", 9),
    ("ml.efficiency/2609.30998", 3),
    ("ml.efficiency/2609.30998", 13),
    ("ml.serving/2609.35569", 7),
]


# ===== 第四十四轮 A5f：**Chromium 的运行库路径** =====
# 门禁（`qa ui`）起这个脚本时只带 `PYTHONPATH`，不带 `LD_LIBRARY_PATH`；而本机 Chromium 的
# 系统库在 `data/vendor/syslibs`（ui 门自己是显式带上的）。缺了它 Playwright 起不来，
# 每个页面都会得到"前端没有 __figStatus"（实测门禁里 4 页全红、手工跑 5 页全绿）。
import os as _os

_VENDOR = str(Path(__file__).resolve().parent.parent / "data" / "vendor" / "syslibs")
if Path(_VENDOR).is_dir():
    _cur = _os.environ.get("LD_LIBRARY_PATH", "")
    if _VENDOR not in _cur:
        _os.environ["LD_LIBRARY_PATH"] = f"{_VENDOR}:{_cur}" if _cur else _VENDOR


def expect(settings, doc: str, page: int, region_id: str | None = None) -> dict:
    """从侧车 + 当前图卡算出"界面应该显示什么"。

    `region_id`：只算**这一张卡**。前端探针报的是"热区最多那张卡"的 `__figStatus`，
    拿整页合计算会天然对不上（实测 p3 两张卡 42+55=97 vs 探针那只报 55）。
    """
    from zjnote.reading import figures

    def _front_paintable(t: dict) -> bool:
        """**前端真正会画的条目**（与 `web/js/reader/rail.js` 的 `_notLabel` + 字母规则同口径）。

        为什么必须在前端口径上对账：后端 `renderable()` 只问"框能不能铺"，而前端还要求
        ①`source` 里有拉丁字母（纯数字刻度不铺）②不是并起来的框/整块大框/空框。
        实测 `2609.30914` 之外的 `2609.30998 p13`（图内标签几乎全是刻度词）：
        后端 22 条可铺、前端 0 条 —— 旧对账把这差值当成"译文丢了"（W66 假红）。
        """
        src = str(t.get("source") or "")
        if not any(ch.isascii() and ch.isalpha() for ch in src):
            return False
        if t.get("garbage") is True or t.get("kind") == "garbage":
            return False
        if t.get("merged") is True or t.get("box_empty") is True:
            return False
        b = t.get("box_page") or t.get("box")
        if not (isinstance(b, list) and len(b) == 4):
            return False
        try:
            w = float(b[2]) - float(b[0])
            h = float(b[3]) - float(b[1])
        except Exception:
            return False
        if not (w > 0 and h > 0):
            return False
        return not (w > 0.28 and h > 0.045)

    out = figures.analyze_page(settings, None, doc, page, target="zh", translate=False)
    regs = {r.get("region_id"): r for r in out.get("regions") or []}
    tot = rend = hidden = missing = with_zh = 0
    for m in out.get("manifest") or []:
        if region_id and str(m.get("region_id")) != str(region_id):
            continue
        r = regs.get(m.get("region_id")) or {}
        for t in r.get("texts") or []:
            tot += 1
            painted = figures.renderable(t) and _front_paintable(t)
            zh = figures.has_cjk(t.get("target"))
            rend += 1 if painted else 0
            with_zh += 1 if zh else 0
            if not painted and zh:
                hidden += 1
            if t.get("kind") == "prose" and not zh:
                missing += 1
    return {"texts": tot, "renderable": rend, "with_zh": with_zh,
            "hidden": hidden, "prose_missing": missing}


def dom(port: int, doc: str, page: int) -> dict:
    """在**真实时间**的 Playwright 会话里量 `__figStatus`（第四十四轮 A5f）。

    为什么不再用 `render.reader()`：那条路径靠 `--virtual-time-budget` 的 DOM 快照，
    而"图内文字首次铺开"要 ~15 s **真实墙钟**（识别 + 翻译 + 画 22 个热区）；
    虚拟时间预算怎么调都不稳（加大 → `qa reader` 的 V12 七页"没有可见块"连红；
    在小 JS 里加等待 → 探针快照被推到预算之外，同样 V12 连红）。
    这里改为**真开一个浏览器、真点按钮、按墙钟等**，只读它自己的 DOM：
      · 逐张卡点 `[data-act="figtext"]`，等到出现 `.fighot .fh` 或超时；
      · 取热区最多的那张卡的 `__figStatus`（与前端钩子 `__figTextProbe` 同口径）。
    """
    import time as _t
    from zjnote.qa import render as R
    from zjnote.qa.ids import fix as _fix

    d = _fix(doc)
    q = d.replace("/", "%2F")
    out: dict = {"status": {}, "moreItems": None, "best": None, "state": "", "error": ""}
    try:
        from playwright.sync_api import sync_playwright
    except Exception as e:                                        # noqa: BLE001
        out["error"] = f"没有 playwright：{type(e).__name__}"
        return out
    try:
        with R.chrome_slot(what=f"figzh:{d[:28]}"):
            with sync_playwright() as pw:
                br = pw.chromium.launch(args=["--no-sandbox"])
                try:
                    pg = br.new_page(viewport={"width": 1600, "height": 1200})
                    pg.goto(f"http://127.0.0.1:{port}/#reader?doc={q}&page={page}",
                            wait_until="domcontentloaded")
                    # 等卡片出现（最多 25 s）
                    for _ in range(50):
                        if pg.evaluate("() => document.querySelectorAll('#r-rail .figbox').length"):
                            break
                        _t.sleep(0.5)
                    # 逐卡点开，取热区最多的那张
                    n = pg.evaluate("() => document.querySelectorAll('#r-rail .figbox').length")
                    best_n, best_status, best_state, best_idx, best_more = -1, {}, "", None, 0
                    best_panel_open = False
                    for i in range(int(n or 0)):
                        try:
                            pg.evaluate(
                                """(i) => { const b = document.querySelectorAll('#r-rail .figbox')[i];
                                     const btn = b && b.querySelector('[data-act="figtext"]');
                                     if (btn) btn.click(); }""", i)
                        except Exception:
                            continue
                        for _ in range(60):                     # 最多 30 s
                            st = pg.evaluate(
                                """(i) => { const b = document.querySelectorAll('#r-rail .figbox')[i];
                                     return {hot: b ? b.querySelectorAll('.fighot .fh').length : 0,
                                             status: b && b.__figStatus ? b.__figStatus
                                                     : (window.__figStatus || null),
                                             idx: b ? b.getAttribute('data-fig-idx') : null,
                                             moreItems: b ? b.querySelectorAll('.figzpanel li').length : 0,
                                             panelOpen: b && b.querySelector('.figzpanel')
                                                        ? !b.querySelector('.figzpanel').hidden : false,
                                             state: b && b.querySelector('.figstate')
                                                     ? String(b.querySelector('.figstate').textContent || '')
                                                     : ''}; }""", i)
                            if st.get("hot"):
                                break
                            _t.sleep(0.5)
                        # 浮层内容（`.figzpanel li`）是在**铺完热区之后**才填的：
                        # 热区一出现就 break 会读到 0 条（实测 p4 `dom_moreItems 0 vs 状态说 1 段`）。
                        # 这里先给 0.6 s 让浮层填完，再按需点开徽标读一次。
                        if st.get("hot"):
                            _t.sleep(0.6)
                            try:
                                st["moreItems"] = pg.evaluate(
                                    """(i) => { const b = document.querySelectorAll('#r-rail .figbox')[i];
                                         const pn = b && b.querySelector('.figzpanel');
                                         return pn ? pn.querySelectorAll('li').length : 0; }""", i)
                            except Exception:
                                pass
                        if st.get("hot") and not st.get("moreItems"):
                            try:
                                st["moreItems"] = pg.evaluate(
                                    """async (i) => {
                                         const b = document.querySelectorAll('#r-rail .figbox')[i];
                                         const bd = b && b.querySelector('.figzbadge');
                                         const pn = b && b.querySelector('.figzpanel');
                                         if (!bd || !pn) return 0;
                                         const was = pn.hidden;
                                         if (was) { bd.click();
                                                    await new Promise(r => setTimeout(r, 350)); }
                                         const n = pn.querySelectorAll('li').length;
                                         if (was) bd.click();
                                         return n; }""", i)
                            except Exception:
                                pass
                        if int(st.get("hot") or 0) > best_n:
                            best_n = int(st.get("hot") or 0)
                            best_status = st.get("status") or {}
                            best_state = str(st.get("state") or "")
                            best_idx = st.get("idx")
                            best_more = st.get("moreItems")
                            best_panel_open = bool(st.get("panelOpen"))
                    out.update({"status": best_status or {}, "state": best_state,
                                # `expect()` 只算**这一张卡**（前端报的是"热区最多那张卡"的口径）；
                                # 不给 region_id 会让期望值变成整页合计（实测 p3 135 vs 76）。
                                "best": (f"r{int(best_idx)}" if best_idx is not None else None),
                                "moreItems": best_more,
                                "panelOpen": bool(best_panel_open)})
                finally:
                    br.close()
    except Exception as e:                                        # noqa: BLE001
        out["error"] = f"{type(e).__name__}: {e}"
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8788)
    ap.add_argument("--json", default="")
    ap.add_argument("--cases", default="", help="doc:page,doc:page…")
    a = ap.parse_args()
    from zjnote.config import load_settings
    s = load_settings()
    cases = DEFAULT_CASES
    if a.cases:
        cases = []
        for it in a.cases.split(","):
            d, _, p = it.partition(":")
            cases.append((d.strip(), int(p)))
    rows, bad = [], []
    for doc, pg in cases:
        d = dom(a.port, doc, pg)
        e = expect(s, doc, pg, region_id=d.get("best"))
        st = d["status"] or {}
        row = {"doc": doc, "page": pg, **{f"exp_{k}": v for k, v in e.items()},
               "dom_total": st.get("total"), "dom_withZh": st.get("withZh"),
               "dom_hidden": st.get("hiddenZh"), "dom_missing": st.get("missing"),
               "dom_moreItems": d.get("moreItems"), "state": d["state"][:90]}
        rows.append(row)
        # 对账（DOM 缺失 status 时只报"量不到"，不算通过）
        if not st:
            bad.append(f"{doc} p{pg} 前端没有 __figStatus（口径拆分没生效）")
            continue
        if st.get("total") != e["renderable"]:
            bad.append(f"{doc} p{pg} 可铺热区 后端 {e['renderable']} ≠ 前端 {st.get('total')}")
        if st.get("hiddenZh") != e["hidden"]:
            bad.append(f"{doc} p{pg} 出口条数 后端 {e['hidden']} ≠ 前端 {st.get('hiddenZh')}"
                       f"（差 {e['hidden'] - (st.get('hiddenZh') or 0)} 条译文会悄悄消失）")
        if st.get("missing") != e["prose_missing"]:
            bad.append(f"{doc} p{pg} 待补译 后端 {e['prose_missing']} ≠ 前端 {st.get('missing')}")
        # 浮层条数：**面板没打开时读不到 `li`**（内容是点开时才填的），所以只在
        # ①面板已打开，或 ②探针显式点开并读到条数 时才硬对账。
        # 实测 `2609.30914 p4`：`hiddenZh=1`、面板 `hidden=True` ⇒ 读到 0 条是正常，
        # 旧判据会把它当成"说了 1 段却没列"（假红）。
        _want_more = min(int(st.get("hiddenZh") or 0), 40)
        _got_more = d.get("moreItems")
        _panel_open = bool(d.get("panelOpen"))
        if _want_more and _panel_open and (_got_more or 0) != _want_more:
            bad.append(f"{doc} p{pg} 图内浮层 DOM {_got_more} 条，"
                       f"状态行说 {st.get('hiddenZh')} 段（面板已打开）")
    for r in rows:
        print(f"{r['doc'].split('/')[-1]:16s} p{r['page']:<3d} 可铺 {r['dom_total']}/{r['exp_renderable']}"
              f" · 已译 {r['dom_withZh']}/{r['exp_with_zh']} · 出口 {r['dom_hidden']}/{r['exp_hidden']}"
              f" · 待补译 {r['dom_missing']}/{r['exp_prose_missing']}")
    if a.json:
        p = Path(a.json) if Path(a.json).is_absolute() else ROOT / a.json
        p.write_text(json.dumps({"rows": rows, "failures": bad}, ensure_ascii=False, indent=1),
                     encoding="utf-8")
        print(f"[out] {p}")
    if bad:
        print("\n[FAIL]")
        for b in bad:
            print("  -", b)
        return 1
    print(f"\n[PASS] {len(rows)} 页 · 侧车与界面逐项一致（可见文字被译率 = "
          f"{sum(r['dom_withZh'] or 0 for r in rows)}/{sum(r['dom_total'] or 0 for r in rows)}）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
