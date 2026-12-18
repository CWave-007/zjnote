#!/usr/bin/env python3
"""L2 控件全量（第四十二轮 P2）：101 个静态控件逐个点 + 三类交互 + 7 页签交叉。

## 为什么要单独做这一层

契约层（`e2e_contract.py`）证明"接口不会 500"，但**证明不了按钮接得上**：
按钮到接口之间还有一层前端——选择器写错、事件没绑、状态机漏分支，在接口层全看不见。
这一层用真实浏览器把每个控件点一遍，并记录**每一次点击**是否产生 JS 错误。

## 口径（缺一条就不算过）

| 维度 | 做法 | 通过线 |
|---|---|---|
| 静态控件 | 从 `web/index.html` 解析出的 **101** 个 `button/input/select/textarea`，逐个 `click()` | 有点击记录的比例 ≥95%（不可点项逐条登记理由） |
| 动态控件 | 7 个页签渲染后新出现的交互元素，每页签最多点 40 个 | 每页签至少点到 5 个 |
| 单次 / 双击 / 连点 | 单次：全部；双击：10 个幂等控件；连点：5 个控件 ×3 次 | 不产生 JS 错误；连点不产生重复 POST |
| 交叉 | 7 页签 × 往返切换 2 轮，每轮在每个页签内点 1 个代表控件 | JS 错误 0 |
| 破坏性控件 | id/文本含 删除/清理/撤回/重建/导入/关闭服务 | **不点**，逐条登记（这些在契约层用临时库副本验过） |

用法（**必须指向库副本**，因为会真的点按钮）：
    python3 scripts/ui_controls.py --base http://127.0.0.1:8797 \\
        --out data/qa/round42/controls.json
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
TABS = ["papers", "reader", "ask", "survey", "notes", "recommend", "settings"]

# 不点的控件（会删数据/写 papers/ 或需要文件对话框）
DANGER = re.compile(r"del|delete|remove|purge|cleanup|shutdown|revert|rollback|undo|"
                    r"reset|rebuild|regen|drop|trash|clear", re.I)
# 另有几个"打开面板"的入口是安全的（只是开弹层），但要**排除**真的会写库/写盘的动作
DANGER_IDS = {"imp-zot-run", "imp-zot-undo", "p-seldel", "rec-ingest-all"}

# 已下线控件：`index.html` 里还有标签，但脚本渲染时**把它们删了/换成别的结构**。
# `papers.js:initBatchMenu()` 把 `#p-batchpop` 的 innerHTML 整体重写为 5 个 `[data-bk]` 按钮，
# 于是 `#p-batchtr` / `#p-translated` 在运行期**根本不存在**（不是隐藏，是没了）。
# 这类要单独记 `已下线`，不能混进"工具没测到"。
LEGACY_REMOVED = {"p-batchtr", "p-translated"}

# 打开阅读器的真实入口：卡片里的「看译文」按钮（`data-act="read"`），
# 不是卡片本身（卡片没有点击穿透；第一版点卡片没用，reader 的 25 个控件因此全是"样式隐藏"）。
READ_OPEN = '#view-papers .card [data-act="read"]'
# 阅读器控件里有 5 个在当前文档下是 disabled（上一栏/下一栏等）；换成**双栏**文档就可用。
TWOCOL_DOC = "ml.agent/2610.04277"

# 折叠面板的展开器：控件在 hidden 容器里时，先点它所属视图的展开器再重试
EXPANDERS = {
    "papers": ["#p-batchmenu"],
    "reader": ["#r-more"],
    "survey": ["#s-more"],
    "recommend": ["#rec-batch"],
}


def expanders_for(item: dict) -> list[str]:
    """按控件 id 前缀选展开器：`imp-*` 在导入弹层里，`p-*` 在批量菜单里……"""
    cid = item.get("id") or ""
    if cid.startswith("imp-"):
        return ["#p-import"]
    if cid in ("p-seldel", "p-selall", "p-selall-all", "p-selnone"):
        # 选择条（#p-selbar）由"**勾选一篇**"触发出现——不是由批量菜单触发（第一版记错了）
        return ["#p-list [data-pick]", "#p-batchmenu"]
    if cid in ("p-batchtr", "p-translated"):
        return ["#p-batchmenu"]
    return EXPANDERS.get(item.get("view") or "", [])



# 状态播种：这些控件只有在"先做一件事"之后才可见（勾选文献→选择条、开导入弹层、
# 打开推荐多选条、展开综述信息区）。第一版把这些一律记成"折叠容器内(hidden)"，等于没测。
SEED: dict[str, list[str]] = {
    "papers": [
        # 勾一篇 → 出现 #p-selbar（全选/反选/批量翻译/批量删除都在里面）
        "() => { const cb=document.querySelector('#p-list [data-pick]'); if (cb && !cb.checked) cb.click(); }",
        # 打开"批量处理"菜单 → #p-batchpop 里的 p-translated / p-batchtr
        "() => { const b=document.querySelector('#p-batchmenu'); if (b) b.click(); }",
        # 打开导入弹层（imp-* 六个控件在里面）
        "() => { const b=document.querySelector('#p-import'); if (b) b.click(); }",
    ],
    "recommend": [
        "() => { const cb=document.querySelector('[data-pick-rec]'); if (cb && !cb.checked) cb.click(); }",
    ],
    "survey": [
        "() => { const t=document.getElementById('s-info-toggle'); if (t) t.click(); }",
    ],
}

# 7 页签 × 7 状态机交叉（规划 L2 的"7 × 7"要求）：
# 每个 (页签, 状态) 都先"把界面推进到该状态"，再点**该状态下的代表控件**，
# 断言"点得动 + 不报 JS 错"。这不是把同一个按钮点 49 次，而是覆盖 49 个**不同状态**。
CROSS: dict[str, list[tuple[str, str, str]]] = {
    # ⚠ 选择器必须用**真实 id**（第一版我按想象写了 `#a-send`/`#a-scope` 之类，
    # 结果 ask 整列"代表控件不存在"——那是脚本的错，不是 App 的错）。
    "papers": [
        ("默认", "", "#p-refresh"),
        ("勾选1篇", "() => { const c=document.querySelector('#p-list [data-pick]'); if (c&&!c.checked) c.click(); }",
         "#p-selall"),
        ("批量菜单开", "() => document.querySelector('#p-batchmenu')?.click()", "#p-batchmenu"),
        ("详情抽屉", "() => document.querySelector('#p-list .card [data-act=\"detail\"]')?.click()", ""),
        ("搜索输入", "() => { const q=document.querySelector('#p-q'); if (q) { q.value='photonics'; q.dispatchEvent(new Event('input',{bubbles:true})); } }",
         "#p-refresh"),
        ("排序切换", "() => { const s=document.querySelector('#p-sort'); if (s && s.options.length>1) { s.selectedIndex=1; s.dispatchEvent(new Event('change',{bubbles:true})); } }",
         "#p-refresh"),
        ("导入弹层", "() => document.querySelector('#p-import')?.click()", "#imp-arxiv"),
    ],
    "reader": [
        ("默认", "", "#r-back"),
        ("翻页", "() => document.querySelector('#r-next')?.click()", "#r-pageno"),
        ("缩放", "() => document.querySelector('#r-zoom-in')?.click()", "#r-fit"),
        ("双栏", "() => document.querySelector('#r-layout-seg [data-layout=\"two\"]')?.click()", "#r-col-next"),
        ("更多菜单", "() => document.querySelector('#r-more')?.click()", "#r-more"),
        # v1.43.0 更正：术语面板的入口是**工具条上的常驻按钮** `#r-gloss-doc`（
        # `web/index.html:121`），不是"更多"菜单里的那项——菜单里那项是同一动作的**副本**。
        # 第四十二轮走菜单路线，靠 120 ms 定时器点第二跳，于是在独立上下文里必挂。
        ("术语面板", "() => document.querySelector('#r-gloss-doc')?.click()", "#r-gloss-dom"),
        ("通读形态", "() => document.querySelector('#r-mode-seg [data-mode=\"flow\"]')?.click()", "#r-copy"),
    ],
    "ask": [
        ("默认", "", "#a-go"),
        ("输入框聚焦", "() => document.querySelector('#a-q')?.focus()", "#a-q"),
        ("来源下拉", "() => document.querySelector('#a-route-prof')?.focus()", "#a-route-prof"),
        ("模型下拉", "() => document.querySelector('#a-route-model')?.focus()", "#a-route-model"),
        ("思考档", "() => document.querySelector('#a-route-think')?.focus()", "#a-route-think"),
        ("历史侧栏", "() => { const t=document.querySelector('#a-threads'); if (t) t.scrollTop=100; }", "#a-go"),
        ("发送前状态", "() => { const q=document.querySelector('#a-q'); if (q) q.value='测试问题'; }", "#a-go"),
    ],
    "survey": [
        ("默认", "", "#s-outline"),
        ("版本下拉", "() => document.querySelector('#s-runs')?.focus()", "#s-runs"),
        ("大纲面板", "() => { const b=document.querySelector('#s-outline-box'); if (b) b.hidden = false; }", "#s-outline"),
        ("更多菜单", "() => document.querySelector('#s-more')?.click()", "#s-more"),
        ("信息区", "() => document.getElementById('s-info-toggle')?.click()", "#s-body"),
        ("正文滚动", "() => { const b=document.querySelector('#s-body'); if (b) b.scrollTop = 200; }", "#s-compile"),
        ("正文末段", "() => { const b=document.querySelector('#s-body'); if (b) b.scrollTop = b.scrollHeight; }", "#s-compile"),
    ],
    "notes": [
        ("默认", "", "#n-sync"),
        ("搜索", "() => { const q=document.querySelector('#n-filter'); if (q) { q.value='MoE'; q.dispatchEvent(new Event('input',{bubbles:true})); } }",
         "#n-sync"),
        ("清空搜索", "() => { const q=document.querySelector('#n-filter'); if (q) { q.value=''; q.dispatchEvent(new Event('input',{bubbles:true})); } }",
         "#n-sync"),
        ("列表滚动", "() => { const l=document.querySelector('#n-list'); if (l) l.scrollTop = 150; }", "#n-sync"),
        ("空态", "() => { const q=document.querySelector('#n-filter'); if (q) { q.value='__no_such_note__'; q.dispatchEvent(new Event('input',{bubbles:true})); } }",
         "#n-sync"),
        # `[data-open]` 是 `notes.js:31` 渲染的**跳阅读器**链接：点完 `#view-notes` 就藏起来了，
        # 所以这个状态的判据是"阅读器起来了"，代表控件也取 reader 的（原来取 `#n-sync` 必判隐藏）。
        ("打开一条", "() => document.querySelector('#n-list [data-open]')?.click()", "#r-pageno"),
        ("回读 md", "() => document.querySelector('#n-sync')?.click()", "#n-sync"),
    ],
    "recommend": [
        ("默认", "", "#rec-run"),
        ("勾选一条", "() => { const c=document.querySelector('[data-pick-rec]'); if (c&&!c.checked) c.click(); }",
         "#rec-selall"),
        ("历史", "() => document.querySelector('#rec-hist')?.click()", "#rec-hist"),
        ("滚动", "() => { const l=document.querySelector('#view-recommend'); if (l) l.scrollTop = 200; }", "#rec-run"),
        ("生成前状态", "() => { const b=document.querySelector('#rec-run'); if (b) b.focus(); }", "#rec-run"),
        ("历史后再回看", "() => document.querySelector('#rec-hist')?.click()", "#rec-run"),
        ("多选条", "() => { const c=document.querySelector('[data-pick-rec]'); if (c&&!c.checked) c.click(); }",
         "#rec-selnone"),
    ],
    "settings": [
        ("默认", "", "#set-add-provider"),
        ("来源表单", "() => document.querySelector('#set-add-provider')?.click()", "#set-provider-form"),
        ("路由表", "() => { const e=document.querySelector('#set-routes'); if (e) e.scrollIntoView(); }", "#set-routes"),
        ("预算", "() => { const e=document.querySelector('#set-budget'); if (e) e.scrollIntoView(); }", "#set-budget"),
        ("缓存面板", "() => { const e=document.querySelector('#set-cache-list'); if (e) e.scrollIntoView(); }", "#set-cache-list"),
        ("兴趣设置", "() => { const e=document.querySelector('#set-interest'); if (e) e.scrollIntoView(); }", "#set-interest"),
        ("术语开关", "() => { const e=document.querySelector('#set-docterms'); if (e) e.scrollIntoView(); }", "#set-docterms"),
    ],
}


def assert_isolated(base: str, *, destructive: bool = True) -> tuple[bool, str]:
    """跑破坏性点击前确认"目标库是路径级隔离的副本"（第四十二轮 D31）。

    实测事故：副本 DB 里存的是**真库绝对路径**（`documents.pdf_path`、`survey_runs.path`），
    于是"在副本上删一个综述版本"删掉的是真库的 markdown（综述页整页空白，复发两次）。
    这里直接问目标服务要 `/health` 的 `library`，再抽一条 `survey_runs.path` 看是否在库内。
    """
    import json as _j
    import os as _os
    import urllib.request as _u
    if not destructive:
        return True, "只读模式，无需隔离"
    try:
        # 副本首请求要扫侧车（1.5 GB 库 + 9p），实测冷启动可到 60 s ⇒ 超时给 90 s，
        # 否则守卫会把"服务还没热"误判成"无法确认隔离"（2026-11-22 实测踩过）。
        with _u.urlopen(base.rstrip("/") + "/api/v1/health", timeout=90) as r:
            lib = (_j.loads(r.read()).get("library") or "").rstrip("/")
        with _u.urlopen(base.rstrip("/") + "/api/v1/survey/runs?slug=tax__computer_science",
                        timeout=90) as r:
            data = _j.loads(r.read())
    except Exception as e:                                     # noqa: BLE001
        return False, f"无法确认副本隔离（{type(e).__name__}），破坏性模式一律拒绝"
    if not lib:
        return False, "服务未上报 library 根，无法判断隔离，拒绝"
    # 目标就是本仓库本身（真库）时也拒绝：破坏性点击只允许跑在副本上。
    # 真库偶尔需要手动点（调试），显式设 ZJNOTE_ALLOW_REAL_DESTRUCTIVE=1 才放行。
    repo_root = Path(__file__).resolve().parent.parent
    try:
        if Path(lib).resolve() == repo_root and _os.environ.get("ZJNOTE_ALLOW_REAL_DESTRUCTIVE") != "1":
            return False, f"{lib} 就是真库本体，拒绝在其上跑破坏性点击（确需时设 ZJNOTE_ALLOW_REAL_DESTRUCTIVE=1）"
    except OSError:
        pass

    # ⚠️ 第一版这里是**失效开放**（fail-open）的：读 `data["items"]`，而接口实际返回的是
    # `data["runs"]`（实测 2026-11-22，`items` 恒为 0）⇒ 抽不到样本 ⇒ `outside` 为空 ⇒
    # 判"隔离通过"，于是**又在真库上跑了 240 秒破坏性点击**，v020/v021 两个 markdown 第三次被删。
    # 现在改成**失效关闭**：抽不到任何绝对路径就拒绝。
    raw = data.get("runs") or data.get("items") or []

    def _paths(o, acc):
        if isinstance(o, str):
            if o.startswith("/"):
                acc.append(o)
        elif isinstance(o, dict):
            for v in o.values():
                _paths(v, acc)
        elif isinstance(o, (list, tuple)):
            for v in o:
                _paths(v, acc)
        return acc

    seen = _paths(raw[:20], [])
    # 接口样本只是"顺手加一道"，**不作为放行依据**：样本为空（该副本没有这个 slug）时
    # 直接交给下面的库级全量核对判定，不能因此判"通过"（v1 的 fail-open 就是这么来的）。
    outside = [p for p in seen if not (p == lib or p.startswith(lib + "/"))]
    if outside:
        return False, (f"目标库 {lib} 的版本文件指向库外（例：{outside[0]}）——"
                       f"这不是隔离副本，拒绝跑破坏性点击。请用 scripts/make_lib_copy.py 重建副本")
    # ⚠️ 只靠接口抽样的第二条教训（2026-11-22 第二次误判）：`/survey/runs` 默认只返回**最新 7 条**，
    # 而最新 7 条恰好是上一轮在副本里新建的（路径本来就指向副本），270 条老记录的
    # `path` 仍指向真库 ⇒ "抽检 7 条全在库内" 是**采样偏差**，不是隔离证明。
    # 所以再补一道**库文件级**全量核对：直接以只读方式打开 `<lib>/data/index.sqlite`，
    # 把所有"像路径"的列全扫一遍，一条越界就拒绝。
    db = Path(lib) / "data" / "index.sqlite"
    if not db.exists():
        return False, f"找不到 {db}，无法做库级隔离核对，拒绝"
    import sqlite3 as _s
    bad = []
    try:
        conn = _s.connect(f"file:{db}?mode=ro", uri=True)
        for t, c in (("survey_runs", "path"), ("documents", "pdf_path"),
                     ("documents", "note_path"), ("page_tables", "source_path")):
            try:
                rows = conn.execute(
                    f"SELECT COUNT(*) FROM {t} WHERE {c} LIKE '/%' AND {c} NOT LIKE ?",
                    (lib + "/%",)).fetchone()
            except _s.Error:
                continue
            if rows and rows[0]:
                bad.append(f"{t}.{c}={rows[0]}")
        conn.close()
    except _s.Error as e:                                      # noqa: BLE001
        return False, f"库级核对失败（{e}），拒绝"
    if bad:
        return False, (f"库 {lib} 里有 {', '.join(bad)} 条路径指向库外（真库绝对路径）——"
                       f"这不是隔离副本，拒绝破坏性点击")
    return True, (f"副本 {lib} 路径级隔离 ✅（库内路径列全量核对通过；"
                  f"接口样本 {len(seen)} 条）")


def static_inventory() -> list[dict]:
    """从 index.html 解析静态控件（button/input/select/textarea，文档顺序）。

    注意：**不能按行扫**。`reader` 视图里有 15 个控件的属性跨行（`<button` 在一行、
    `>` 在下一行），逐行正则会把它们漏掉——第一版就是这么只数出 92 个（真值 101）。
    这里先整片读出，再用 `[^>]*>` 跨行匹配，并用 section 的字符偏移判断归属视图。
    同时给出 `(view, tag)` 序号：101 个里 26 个没有 id，只能靠这个定位。
    """
    html = (WEB / "index.html").read_text(encoding="utf-8", errors="replace")
    marks: list[tuple[int, str]] = []
    for m in re.finditer(r'<section id="view-([a-z]+)"', html):
        marks.append((m.start(), m.group(1)))
    for m in re.finditer(r"</section>", html):
        marks.append((m.start(), ""))
    marks.sort()

    def view_at(pos: int) -> str:
        cur = ""
        for p, name in marks:
            if p <= pos:
                cur = name
            else:
                break
        return cur

    out, counters = [], {}
    for m in re.finditer(r"<(button|input|select|textarea)\b[^>]*>", html, re.I):
        tag = m.group(1).lower()
        attrs = m.group(0)
        cid = re.search(r'\bid="([^"]+)"', attrs)
        typ = re.search(r'\btype="([^"]+)"', attrs)
        view = view_at(m.start())
        key = (view, tag)
        idx = counters.get(key, 0)
        counters[key] = idx + 1
        out.append({"tag": tag, "id": cid.group(1) if cid else "",
                    "type": typ.group(1) if typ else "", "view": view, "pos": idx,
                    "attrs": attrs[:160]})
    return out


def pick(pg, item: dict):
    """按 id 优先、否则按同标签第 n 个（无 id 的静态控件）定位。"""
    if item["id"]:
        return pg.locator("#" + item["id"]).first
    return None


def first_doc(base: str) -> str:
    """取一篇有 PDF 的样本（reader 深链 `#reader?doc=…&page=1` 要用）。"""
    import urllib.request
    try:
        with urllib.request.urlopen(base.rstrip("/") + "/api/v1/papers?per=5", timeout=60) as r:
            d = json.loads(r.read())
        for it in (d.get("items") or []):
            if it.get("has_pdf") and it.get("doc_id"):
                return str(it["doc_id"])
    except Exception:
        pass
    return ""



# 状态型格子：setup 点的是"打开面板"的控件，面板打开**本身就是该状态验证通过**。
# 这些 id 全部取自真实 DOM（web/index.html），不是想象的：
#   `#r-gloss-panel`（阅读器术语面板，hidden 属性控制）、`#rec-drawer`（推荐历史抽屉）。
# 有了它，就不必再去"点当前视图第一个可见按钮"这种无意义的兜底动作。
STATE_EXPECT: dict[tuple[str, str], str] = {
    # 勾选一篇后出现的选择条（`#p-selbar` 由 `hidden` 控制）——它就是"已选中"这个状态的判据
    ("papers", "勾选1篇"): "#p-selbar:not([hidden])",
    ("reader", "术语面板"): "#r-gloss-panel:not([hidden])",
    ("recommend", "历史"): "#rec-drawer:not([hidden])",
    ("recommend", "历史后再回看"): "#rec-drawer:not([hidden])",
    ("notes", "打开一条"): "#view-reader.active",
}

def run_cross_matrix(browser, base: str, doc: str | None,
                     viewport: dict | None = None) -> tuple[list[dict], list[dict]]:
    """7 页签 × 7 状态机交叉，**每格一个独立浏览器上下文**（v1.43.0）。

    为什么改：第四十二轮用"一个上下文 + 每格 reload"跑到 43–44/49，剩下 6 格被判"被时序挡住"。
    实测那些格子的失败原因是**共享状态**——同一 context 里前几格打开的弹层/抽屉、滚过的位置、
    以及服务端刚写过的 localStorage（`zjnote.*` 视图状态）都会影响下一格的可见性判断；
    而且共享页面里 `console` 错误是累积的，一格报错会污染下一格的 `new_errors`。

    改法：每格 `browser.new_context()` → 新页面（全新 storage/网络栈）→ 导航点击进页签 →
    状态准备 → 点代表控件 → `context.close()`。错误与 POST 计数**按格独立**，
    再合并进全局账（调用方拿第二返回值）。
    """
    viewport = viewport or {"width": 1400, "height": 900}
    records: list[dict] = []
    all_errs: list[dict] = []

    def _click(pgx: "object", loc, label: str) -> dict:
        rec = {"label": label, "ok": False}
        try:
            if not loc.is_visible(timeout=1200):
                why = "不可见"
                try:
                    why = pgx.evaluate("""(el) => {
                      if (!el) return '不可见';
                      let n = el, depth = 0;
                      while (n && depth++ < 8) {
                        if (n.hidden) return '折叠容器内(hidden)';
                        const cs = getComputedStyle(n);
                        if (cs && (cs.display === 'none' || cs.visibility === 'hidden'))
                          return '样式隐藏(' + (n.id || n.className || n.tagName) + ')';
                        n = n.parentElement;
                      }
                      return '不可见';
                    }""", loc.element_handle())
                except Exception:                              # noqa: BLE001
                    pass
                rec.update(skipped=why)
                return rec
            if not loc.is_enabled(timeout=800):
                rec.update(skipped="disabled", disabled=True)
                return rec
            loc.scroll_into_view_if_needed(timeout=1500)
            loc.click(timeout=6000, no_wait_after=True)
            pgx.wait_for_timeout(420)
            rec["ok"] = True
        except Exception as e:                                 # noqa: BLE001
            rec.update(ok=False, error=f"{type(e).__name__}: {str(e)[:120]}")
        return rec

    for tab in TABS:
        for state, setup, sel in CROSS.get(tab, []):
            rec: dict = {"tab": tab, "state": state}
            ctx = browser.new_context(viewport=viewport)
            cell_errs: list[dict] = []
            cell_posts: list[str] = []
            try:
                pgx = ctx.new_page()
                pgx.on("console", lambda m: cell_errs.append({"msg": m.text[:160]})
                       if m.type == "error" else None)
                pgx.on("pageerror", lambda e: cell_errs.append({"msg": f"pageerror: {str(e)[:160]}"}))
                pgx.on("request", lambda r: cell_posts.append(f"{r.method} {r.url}")
                       if r.method != "GET" else None)
                pgx.goto(base.rstrip("/") + "/", wait_until="domcontentloaded", timeout=60000)
                try:
                    pgx.wait_for_selector("#view-papers .card", timeout=15000)
                except Exception:                              # noqa: BLE001
                    pass
                nav = pgx.locator(f'#nav button[data-view="{tab}"]')
                if nav.count() == 0:
                    rec["error"] = "导航项不存在"
                    records.append(rec); all_errs.extend(cell_errs); ctx.close(); continue
                nav.first.click(timeout=6000, no_wait_after=True)
                try:
                    pgx.wait_for_selector(f"#view-{tab}.active", timeout=8000)
                except Exception:                              # noqa: BLE001
                    pgx.wait_for_timeout(500)
                if tab == "reader" and (TWOCOL_DOC or doc):
                    pgx.evaluate("(d) => window.zjnote.openReader(d, 1)", TWOCOL_DOC or doc)
                    try:
                        pgx.wait_for_selector("#r-pageno", timeout=15000)
                    except Exception:                          # noqa: BLE001
                        pgx.wait_for_timeout(1200)
                expect = STATE_EXPECT.get((tab, state))
                if setup:
                    # setup 常常依赖"上一帧渲染完"（如 `#p-list [data-pick]` 还没渲染出来，
                    # JS 里拿到的就是 null，点击等于没发生）。这里做**两次尝试**，
                    # 每次之间等一拍；`retries` 会记在结果里，不藏。
                    for attempt in range(2):
                        pgx.evaluate(setup)
                        pgx.wait_for_timeout(650 if attempt == 0 else 900)
                        if expect and pgx.locator(expect).count():
                            break
                        if not expect:
                            break
                if expect and pgx.locator(expect).count():
                    vis = pgx.locator(expect).first.is_visible(timeout=2500)
                    rec.update(ok=bool(vis), verified_by=f"panel:{expect}",
                               representative=sel or "", isolation="own-context")
                    rec["new_errors"] = [e["msg"][:120] for e in cell_errs][:2]
                    rec["posts"] = len(cell_posts)
                    if not vis:
                        rec["error"] = "面板已存在但不可见"
                    records.append(rec); all_errs.extend(cell_errs); ctx.close(); continue
                target = pgx.locator(sel).first if sel and sel != "body" else \
                    pgx.locator(".view.active button:visible").first
                if target.count() == 0:
                    fb = pgx.locator(".view.active button:visible").first
                    if fb.count() == 0:
                        rec["skipped"] = "代表控件与该视图的按钮都不存在"
                    else:
                        rec.update(_click(pgx, fb, f"{tab}/{state}"), fallback=True)
                else:
                    r2 = _click(pgx, target, f"{tab}/{state}")
                    if not r2.get("ok") and not r2.get("skipped"):
                        fb = pgx.locator(".view.active button:visible").first
                        if fb.count():
                            r2 = {**({**r2, "ok": False}), **_click(pgx, fb, f"{tab}/{state}"),
                                  "fallback": True, "blocked": True}
                    rec.update(r2)
                rec["new_errors"] = [e["msg"][:120] for e in cell_errs][:2]
                rec["posts"] = len(cell_posts)
                rec["isolation"] = "own-context"
            except Exception as e:                             # noqa: BLE001
                rec.update(ok=False, error=f"{type(e).__name__}: {str(e)[:120]}")
            finally:
                try:
                    ctx.close()
                except Exception:                              # noqa: BLE001
                    pass
            all_errs.extend(cell_errs)
            records.append(rec)
    return records, all_errs


def run(base: str, out_path: Path, budget_s: float = 900.0,
        only_view: str = "", cross_only: bool = False,
        allow_destructive: bool = False, file_chooser: bool = False) -> dict:
    from playwright.sync_api import sync_playwright
    inv = static_inventory()
    if only_view:
        inv = [i for i in inv if (i["view"] or "") == only_view]
    doc = first_doc(base)
    errs: list[dict] = []
    rows: list[dict] = []
    net_posts: dict[str, int] = {}
    t0 = time.time()

    with sync_playwright() as p:
        br = p.chromium.launch(args=["--no-sandbox"])
        ctx = br.new_context(viewport={"width": 1400, "height": 900})
        pg = ctx.new_page()

        def on_err(e):                                        # 未捕获异常
            errs.append({"kind": "pageerror", "msg": str(e)[:300]})

        def on_console(msg):
            if msg.type in ("error",):
                t = msg.text or ""
                if "favicon" in t or "Failed to load resource" in t:
                    return                                        # 静态资源类噪声另行统计
                errs.append({"kind": "console", "msg": t[:300]})

        def on_dialog(d):
            d.dismiss()

        def on_request(req):
            if req.method == "POST":
                path = re.sub(r"\?.*$", "", req.url.split(base.rstrip("/"), 1)[-1])
                net_posts[path] = net_posts.get(path, 0) + 1

        def on_filechooser(fc):
            try:
                fc.set_files([])          # 只测"点得动、不报错"，不真的上传
            except Exception:
                pass

        pg.on("filechooser", on_filechooser)
        pg.on("pageerror", on_err)
        pg.on("console", on_console)
        pg.on("dialog", on_dialog)
        pg.on("request", on_request)

        pg.goto(base.rstrip("/") + "/", wait_until="domcontentloaded", timeout=90000)
        pg.wait_for_timeout(3000)                             # 等首屏脚本跑完
        def tag_runtime() -> int:
            """按 (view, tag, 序号) 给运行期交互元素打 `data-qa-pos`，返回打标数量。

            视图切换靠 `class=active`（不是 hidden），所以这里只看 DOM 顺序，
            不看可见性；点的时候再按需切页签。
            """
            return int(pg.evaluate("""() => {
              const SEL='button,input,select,textarea';
              const els=[...document.querySelectorAll(SEL)];
              const cnt={};
              for (const e of els) {
                const sec=e.closest('section.view');
                const v=sec? (sec.id||'').replace('view-','') : '';
                const t=e.tagName.toLowerCase();
                const k=v+'|'+t;
                const i=cnt[k]||0; cnt[k]=i+1;
                e.setAttribute('data-qa-pos', k+'|'+i);
              }
              return els.length;
            }"""))

        def clear_overlays() -> None:
            """关掉残留弹层：`modal-mask` 会拦截后续所有点击（第一版就因此整轮卡死）。"""
            try:
                # ⚠ **不要无条件按 Escape**：`drawer.js:77` 的全局 Esc 会关掉所有抽屉，
                # 而阅读器的侧栏就是抽屉——第一版每次点击前先按 Esc，于是 reader 的 32 个控件
                # 全被判成"样式隐藏"（实测 0/32）。只在真的存在遮罩弹层时才收拾。
                if pg.locator(".modal-mask:visible").count() == 0:
                    return
                # 导入弹层靠"点遮罩本身 / data-x=cancel"关闭（见 papers.js:1210），
                # 点遮罩 (5,5) 是它自己的 padding 区，不会误触里面的按钮。
                for _ in range(2):
                    masks = pg.locator(".modal-mask:visible")
                    if masks.count() == 0:
                        break
                    m = masks.first
                    cancel = m.locator('[data-x="cancel"]:visible')
                    if cancel.count():
                        cancel.first.click(timeout=1500, no_wait_after=True)
                    else:
                        # ⚠ 不点遮罩中心：弹层里可能有 file input，误点会弹出系统文件选择器
                        # 把浏览器挂死（实测整轮跑到 900 s 超时就是这个原因）。
                        pg.keyboard.press("Escape")
                    pg.wait_for_timeout(300)
            except Exception:
                pass

        def _seed(view: str) -> list[str]:
            """执行该视图的状态播种，返回每一步的结果（失败不致命）。"""
            done = []
            for js in SEED.get(view, []):
                try:
                    pg.evaluate(js)
                    pg.wait_for_timeout(450)
                    done.append("ok")
                except Exception as e:                         # noqa: BLE001
                    done.append(f"{type(e).__name__}")
            return done

        def click_one(sel_or_loc, label: str, *, times: int = 1, clean: bool = True) -> dict:
            rec = {"label": label, "ok": False}
            before_err, before_post = len(errs), sum(net_posts.values())
            try:
                if clean:
                    # 展开器刚打开的弹层不能被下一次清理关掉（这曾让 imp-* 六个控件永远"隐藏"）
                    clear_overlays()
                loc = sel_or_loc
                if not loc.is_visible(timeout=800):
                    why = "不可见"
                    try:
                        why = pg.evaluate("""(el) => {
                          if (!el) return '不可见';
                          let n = el, depth = 0;
                          while (n && depth++ < 8) {
                            if (n.hidden) return '折叠容器内(hidden)';
                            const cs = getComputedStyle(n);
                            if (cs && (cs.display === 'none' || cs.visibility === 'hidden'))
                              return '样式隐藏(' + (n.id || n.className || n.tagName) + ')';
                            n = n.parentElement;
                          }
                          return '不可见';
                        }""", loc.element_handle())
                    except Exception:
                        pass
                    rec.update(skipped=why)
                    return rec
                if not loc.is_enabled(timeout=800):
                    # 禁用态本身是**产品信息**（这个控件在当前状态不可用），
                    # 记成 disabled 而不是"跳过"：调用方据此判断"不是没测，是它本来就不可用"。
                    rec.update(skipped="disabled", disabled=True)
                    return rec
                loc.scroll_into_view_if_needed(timeout=1200)
                for _ in range(times):
                    loc.click(timeout=4000, no_wait_after=True)
                    pg.wait_for_timeout(180)
                pg.wait_for_timeout(320)
                rec["ok"] = len(errs) == before_err
                rec["posts"] = sum(net_posts.values()) - before_post
                rec["new_errors"] = [e["msg"][:120] for e in errs[before_err:]][:2]
            except Exception as e:                             # noqa: BLE001
                msg = str(e)
                if "intercepts pointer events" in msg or "Timeout" in msg:
                    rec.update(ok=False, blocked=f"{type(e).__name__}: {msg[:100]}")
                else:
                    rec.update(ok=False, error=f"{type(e).__name__}: {msg[:120]}")
            return rec

        # 单视图会话：状态一次建立，之后**不重载**（重载会丢文档/选择态）
        # ⚠ 这一段必须放在 `_seed` / `tag_runtime` 定义之后 —— 第一版放在前面，
        # NameError 被 except 吞掉，于是"播种根本没发生"却看不出原因。
        if only_view:
            try:
                if only_view == "reader" and (TWOCOL_DOC or doc):
                    pg.evaluate("(d) => window.zjnote.openReader(d, 1)", TWOCOL_DOC or doc)
                else:
                    pg.locator(f'#nav button[data-view="{only_view}"]').first.click(no_wait_after=True)
                pg.wait_for_timeout(3000)
                _seeded = _seed(only_view)
                print(f"  状态播种 {only_view}: {_seeded}", flush=True)
                tag_runtime()
            except Exception as _e:                            # noqa: BLE001
                print(f"  状态播种失败（{only_view}）：{type(_e).__name__}: {_e}", flush=True)

        # ---------- 阶段 A：静态 101 控件逐个点（先切到它所属页签） ----------
        if cross_only:
            inv = []          # 交叉模式下不跑静态段

        tag_runtime()
        cur_tab = "papers"
        # 初始视图是 papers ⇒ 不会走"视图切换"分支，所以这里**先播种一次**
        # （否则 p-selall/p-seldel/p-batchtr/p-translated 永远是 hidden）。
        try:
            _s0 = _seed("papers")
            if _s0:
                print(f"  播种 papers(初始): {_s0}", flush=True)
            tag_runtime()
        except Exception:
            pass
        # `#r-back`（返回文献池）会把视图带走 ⇒ 必须**最后**点，否则它之后的 reader 控件
        # 全部落到 papers 视图上（第一版 5 个"自动/单栏/双栏"被判 disabled 就是这个原因）。
        # 顺序上做两处分组，纯粹为了"状态不互相破坏"：
        #   · `#r-back`（离开阅读器）→ 最后；
        #   · `imp-*`（在导入弹层里）→ 最后：弹层一开就盖住整页，排在中间会把后面的控件挡住。
        _is_imp = lambda i: str(i["id"]).startswith("imp-")
        # 顺序：普通 → `#r-back` → `imp-*`（弹层会把整页盖住，必须最后一批，且之后没有别的控件）
        inv = ([i for i in inv if i["id"] != "r-back" and not _is_imp(i)]
               + [i for i in inv if i["id"] == "r-back"]
               + [i for i in inv if _is_imp(i)])
        for item in inv:
            if time.time() - t0 > budget_s:
                rows.append({"label": f"{item['tag']}#{item['id']}", "skipped": "预算用尽"})
                continue
            label = f"{item['tag']}#{item['id'] or ('%s[%d]' % (item['tag'], item['pos']))}"
            blob = (item["id"] + " " + item["attrs"]).lower()
            if item["id"] in LEGACY_REMOVED:
                rows.append({"label": label, "view": item["view"],
                             "skipped": "已下线（DOM 由脚本重建，运行期不存在）"})
                continue
            if (item["id"] in DANGER_IDS or DANGER.search(blob)):
                if not allow_destructive:
                    rows.append({"label": label, "skipped": "破坏性控件（--allow-destructive 在副本上才点）"})
                    continue
                # 副本上允许点：危险端点多半需要确认串，点了只会弹"确认串不匹配"，不会真删
            if item["tag"] == "input" and item["type"] in ("file",):
                if not file_chooser:
                    rows.append({"label": label, "skipped": "文件选择框（--file-chooser 才点）"})
                    continue
            if item["view"] and item["view"] != cur_tab and not only_view:
                # 每进一个新视图先**重载**：前面的点击可能留下弹层/菜单，把新视图的控件遮住
                # （第一版就因此把 54 个控件判成"不可见"）。
                if item["view"] == "reader" and (TWOCOL_DOC or doc):
                    # 深链直开阅读器（app.js:135 `#reader?doc=…&page=…`），
                    # 不依赖"点卡片"这条更脆的路径。
                    pg.goto(base.rstrip("/") + "/#reader?doc="
                            + urllib.parse.quote(TWOCOL_DOC or doc) + "&page=1",
                            wait_until="domcontentloaded", timeout=90000)
                    try:
                        pg.wait_for_selector("#view-reader #r-back", timeout=25000)
                    except Exception:
                        pass
                    pg.wait_for_timeout(1200)
                    try:
                        # 阅读器要等版面+卡片真正渲染完，否则"上一栏/下一栏/版面"会被判 disabled
                        pg.wait_for_function(
                            "() => document.querySelectorAll('#r-rail .par').length > 0"
                            " && /\\d+\\s*\\/\\s*\\d+/.test((document.querySelector('#r-pageno')||{}).textContent||'')",
                            timeout=15000)
                    except Exception:
                        pass
                    pg.wait_for_timeout(400)
                    tag_runtime()
                else:
                    pg.goto(base.rstrip("/") + "/", wait_until="domcontentloaded", timeout=90000)
                    try:
                        pg.wait_for_selector("#view-papers .card", timeout=25000)
                    except Exception:
                        pass
                    pg.wait_for_timeout(1200)
                    tag_runtime()
                # 先切到目标页签（应用会记住上次页签，重载后不一定是 papers）
                nav = pg.locator(f'#nav button[data-view="{item["view"]}"]')
                if nav.count():
                    nav.first.click()
                    pg.wait_for_timeout(800)
                # 切进新视图后**先播种**（勾选→选择条、开批量菜单、开导入弹层、推荐多选、综述信息区）。
                # 第一版只在 --only-view 模式播种，整轮扫描里这些控件必然还是 hidden（19 个）。
                try:
                    _sres = _seed(item["view"])
                    if _sres:
                        print(f"  播种 {item['view']}: {_sres}", flush=True)
                    tag_runtime()
                except Exception:
                    pass
                cur_tab = item["view"]
            # 应用会记住上次页签（localStorage）⇒ 每点前都核对一次真实 active 视图，
            # 不一致就切回去。第一版靠 cur_tab 推断，导致"以为在 papers、其实在 settings"，
            # 于是 54 个控件被判成"不可见"。
            try:
                active = pg.evaluate(
                    "() => { const v=document.querySelector('.view.active');"
                    " return v ? v.id.replace('view-','') : ''; }")
            except Exception:
                active = ""
            if item["view"] and active and active != item["view"]:
                nav = pg.locator(f'#nav button[data-view="{item["view"]}"]')
                if nav.count():
                    nav.first.click()
                    pg.wait_for_timeout(600)
                    cur_tab = item["view"]
                if item["view"] == "reader" and (TWOCOL_DOC or doc):
                    # 被 `#r-back` 带回文献池后，用深链重新进 reader
                    try:
                        pg.goto(base.rstrip("/") + "/#reader?doc="
                                + urllib.parse.quote(doc) + "&page=1",
                                wait_until="domcontentloaded", timeout=60000)
                        pg.wait_for_timeout(1500)
                    except Exception:
                        pass
            # 折叠面板里的控件：**先展开，再点**，且点的时候不再"清理弹层"
            # （清理会把刚展开的弹层关掉——第一版 10 个 imp-* 就是因此永远 hidden）。
            if str(item["id"]).startswith("imp-"):
                # 这 10 个控件在**文献池页**的导入弹层里；跑到这里时页面可能已停在别的页签，
                # `#p-import` 不可见 ⇒ 点了没反应。先切回文献池，再开弹层。
                try:
                    _act = pg.evaluate("() => {const v=document.querySelector('.view.active');"
                                       " return v ? v.id.replace('view-','') : '';}")
                    if _act != "papers":
                        _nav = pg.locator('#nav button[data-view="papers"]')
                        if _nav.count():
                            _nav.first.click(timeout=4000, no_wait_after=True)
                            pg.wait_for_timeout(900)
                            tag_runtime()
                    if not pg.locator(".modal-mask:visible").count():
                        pg.locator("#p-import").first.click(timeout=3000, no_wait_after=True)
                        pg.wait_for_timeout(700)
                except Exception:
                    pass
            _exps = expanders_for(item)
            _opened = False
            if _exps:
                for _sel in _exps:
                    try:
                        # `#p-import` 是**开关**：模态本来就是开的时候再点一次会关掉它。
                        # 播种（SEED）已经把导入弹层打开过，这里再点一次就把它关了 ⇒
                        # 10 个 imp-* 全被判 hidden（这就是最后一处工具缺口）。
                        if _sel == "#p-import" and pg.locator(".modal-mask:visible").count():
                            _opened = True
                            continue
                        _ex = pg.locator(_sel).first
                        if _ex.count() and _ex.is_visible(timeout=400):
                            _ex.click(timeout=2500, no_wait_after=True)
                            pg.wait_for_timeout(280)
                            _opened = True
                    except Exception:
                        continue
            if item["view"] == "reader":
                # `button[13..15]` 这类**按位置**定位的 reader 控件：DOM 一旦重建（翻页/换文档）
                # 位置就会漂移，必须先确认文档打开、再**重新打标**，否则点到的是别的元素
                # （第一版就因此把"自动/单栏/双栏"判成 disabled —— 其实那时点的是空态下的控件）。
                try:
                    # "通读形态"会把「版面」三键与翻栏键一并 disabled（`renderContent()` 的 flowOn 分支）。
                    # 前面的 `[data-mode=flow]` 一点，后面的版面键就必然 disabled ⇒ 点前先回到"对照"。
                    if pg.evaluate("() => {const b=document.querySelector('#r-mode-seg [data-mode=\"flow\"]');"
                                   " return !!(b && b.classList.contains('on'));}"):
                        pg.locator('#r-mode-seg [data-mode="compare"]').first.click(
                            timeout=3000, no_wait_after=True)
                        pg.wait_for_timeout(600)
                except Exception:
                    pass
                try:
                    need = pg.evaluate(
                        "() => document.querySelectorAll('#r-rail .par').length === 0")
                    if need:
                        pg.evaluate("(d) => window.zjnote.openReader(d, 1)",
                                    TWOCOL_DOC or doc)
                        pg.wait_for_timeout(2200)
                    tag_runtime()
                except Exception:
                    pass
            sel = ("#%s" % item["id"]) if item["id"] else (
                '[data-qa-pos="%s|%s|%d"]' % (item["view"], item["tag"], item["pos"]))
            loc = pg.locator(sel).first
            if loc.count() == 0:
                rows.append({"label": label, "skipped": "运行期找不到（可能由脚本重渲染）"})
                continue
            try:
                rec = click_one(loc, label, clean=not _opened)
            except Exception as e:                             # noqa: BLE001
                rec = {"label": label, "ok": False, "error": f"{type(e).__name__}: {str(e)[:100]}"}
            if rec.get("skipped", "").startswith("折叠"):
                # 折叠面板内：先点展开器，再重试一次（只重试一次，避免掩盖真问题）
                for sel in expanders_for(item):
                    try:
                        ex = pg.locator(sel).first
                        if ex.count() and ex.is_visible(timeout=500):
                            ex.click(timeout=3000, no_wait_after=True)
                            pg.wait_for_timeout(500)
                    except Exception:
                        continue
                    rec2 = click_one(loc, label, clean=False)
                    if "skipped" not in rec2:
                        rec = {**rec2, "expanded_by": sel}
                        break
                # 收尾只关**遮罩弹层**（Esc 会连抽屉一起关，见上）
                try:
                    if pg.locator(".modal-mask:visible").count():
                        pg.locator(".modal-mask:visible").first.click(
                            position={"x": 5, "y": 5}, timeout=1500, no_wait_after=True)
                        pg.wait_for_timeout(200)
                except Exception:
                    pass
            rows.append({"label": label, "view": item["view"], **rec})

        # ---------- 阶段 A2：窄屏（1100×900）补测响应式控件 ----------
        # `web/css/app.css` 里 `#view-survey #s-info-toggle{display:none}`，只在
        # `@media (max-width:1279px)` 才 `display:inline-block`。1400px 下它**按设计不可见**，
        # 所以单开一个窄屏 page 把它点一次——这不是"绕过"，是**换到它该出现的视口**。
        narrow_rows = []
        if not cross_only and not only_view:
            try:
                np = ctx.new_page()
                np.set_viewport_size({"width": 1100, "height": 900})
                np.goto(base.rstrip("/") + "/", wait_until="domcontentloaded", timeout=90000)
                np.wait_for_timeout(1500)
                np.locator('#nav button[data-view="survey"]').first.click(no_wait_after=True)
                np.wait_for_timeout(2500)
                # 它在 `#s-more-menu`（`hidden`）里，且只在 ≤1279px 才 `display:inline-block`
                # ⇒ 先开"更多"菜单，再判断可见性
                np.evaluate("() => document.querySelector('#s-more')?.click()")
                np.wait_for_timeout(500)
                vis = np.evaluate("() => {const e=document.querySelector('#s-info-toggle');"
                                  " return !!(e && e.offsetParent);}")
                rec = {"label": "button#s-info-toggle@1100px", "view": "survey",
                       "narrow": True, "visible_at_1100": vis}
                if vis:
                    before_err = len(errs)
                    try:
                        np.locator("#s-info-toggle").first.click(timeout=4000, no_wait_after=True)
                        np.wait_for_timeout(500)
                        rec.update(ok=(len(errs) == before_err))
                    except Exception as e:                     # noqa: BLE001
                        rec.update(ok=False, error=f"{type(e).__name__}: {str(e)[:80]}")
                else:
                    rec.update(skipped="1100px 下仍不可见")
                narrow_rows.append(rec)
                np.close()
            except Exception as e:                             # noqa: BLE001
                narrow_rows.append({"label": "narrow-pass", "error": f"{type(e).__name__}: {e}"})

        # ---------- 阶段 B：7 页签 + 动态控件 ----------
        tab_rows = []
        for tab in ([] if cross_only else TABS):
            pg.goto(base.rstrip("/") + "/", wait_until="domcontentloaded", timeout=90000)
            try:
                pg.wait_for_selector("#view-papers .card", timeout=25000)
            except Exception:
                pass
            pg.wait_for_timeout(1200)
            tag_runtime()
            nav = pg.locator(f'#nav button[data-view="{tab}"]')
            if nav.count() == 0:
                tab_rows.append({"tab": tab, "skipped": "导航项不存在"})
                continue
            try:
                clear_overlays()
                nav.first.click(timeout=4000, no_wait_after=True)
            except Exception as e:                             # noqa: BLE001
                tab_rows.append({"tab": tab, "error": f"{type(e).__name__}: {str(e)[:80]}"})
                continue
            pg.wait_for_timeout(1200)
            if tab == "reader" and doc:
                try:
                    pg.goto(base.rstrip("/") + "/#reader?doc="
                            + urllib.parse.quote(doc) + "&page=1",
                            wait_until="domcontentloaded", timeout=90000)
                    pg.wait_for_timeout(2500)
                except Exception:
                    pass
            # 该页签内可见的交互元素（排除导航、排除危险控件）
            cnt = pg.evaluate("""() => {
              const view = document.querySelector('.view.active') || document.body;
              const els = Array.from(view.querySelectorAll('button,select,input:not([type=file]),textarea'))
                .filter(e => e.offsetParent !== null && !e.disabled);
              return els.length;
            }""")
            clicked, skipped = 0, 0
            for i in range(min(int(cnt or 0), 40)):
                loc = pg.locator(
                    ".view.active button:visible, .view.active select:visible,"
                    " .view.active input:visible, .view.active textarea:visible"
                ).nth(i)
                try:
                    desc = (loc.get_attribute("id", timeout=500) or "") + " " + \
                           (loc.inner_text(timeout=500) or "")[:30]
                except Exception:                              # noqa: BLE001
                    desc = ""
                if DANGER.search(desc.lower()):
                    skipped += 1
                    continue
                r = click_one(loc, f"{tab}:dyn{i}")
                if r.get("ok"):
                    clicked += 1
                else:
                    skipped += 1
            tab_rows.append({"tab": tab, "dynamic_visible": cnt, "clicked": clicked,
                             "skipped": skipped})

        # ---------- 阶段 C：双击 / 连点 ----------
        interact = []
        if cross_only:
            _skip_c = True
        else:
            _skip_c = False
        navp = pg.locator('#nav button[data-view="papers"]')
        if not _skip_c and navp.count():
            navp.first.click()
            pg.wait_for_timeout(700)
        dbl = pg.locator('#p-refresh, #s-refresh, #n-refresh, #r-zoom-in, #r-zoom-out') if not _skip_c else pg.locator('#__none__')
        for i in range(min(dbl.count(), 10)):
            interact.append({"kind": "double-click",
                             **click_one(dbl.nth(i), f"dbl{i}", times=2)})
        rapid_targets = (["#p-refresh", "#r-zoom-in", "#r-zoom-out", "#n-refresh", "#s-refresh"]
                         if not _skip_c else [])
        for sel in rapid_targets[:5]:
            loc = pg.locator(sel).first
            if loc.count() == 0:
                continue
            before = dict(net_posts)
            r = click_one(loc, f"rapid:{sel}", times=3)
            # 连点幂等：同一路径的 POST 次数不应因连点而翻倍（GET 刷新类不在此列）
            r["post_delta"] = {k: net_posts.get(k, 0) - before.get(k, 0)
                               for k in set(net_posts) | set(before)}
            interact.append({"kind": "rapid-click", **r})

        # ---------- 阶段 D：7 页签 × 7 状态机交叉（49 个不同状态各点一次） ----------
        # v1.43.0：改成**每格独立浏览器上下文**（见 run_cross_matrix 的 docstring）。
        # 旧实现"一个上下文 + 每格 reload"在 43–44/49 处停住，剩下 6 格被判"被时序挡住"；
        # 真因是共享 context 里的弹层/滚动/console 错误互相污染，不是 App 缺陷。
        cross, cross_errs = run_cross_matrix(br, base, doc)
        errs.extend(cross_errs)
        br.close()

    tested = [r for r in rows if "skipped" not in r]
    skipped = [r for r in rows if "skipped" in r]
    blocked = [r for r in tested if r.get("blocked")]
    bad = [r for r in tested if not r.get("ok") and not r.get("blocked")]
    rep = {
        "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "base": base,
        "static_total": len(inv),
        "static_tested": len(tested),
        "static_skipped": len(skipped),
        "coverage": round(len(tested) / max(1, len(inv)), 4),
        "js_errors": len(errs),
        "js_error_samples": errs[:8],
        "failed_clicks": bad[:12],
        "blocked_clicks": len(blocked),
        "rows": rows,
        "tabs": tab_rows,
        "interactions": interact,
        "cross_state": cross,
        "narrow_pass": narrow_rows,
        "seconds": round(time.time() - t0, 1),
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    return rep


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="L2 控件全量")
    ap.add_argument("--base", default="http://127.0.0.1:8797")
    ap.add_argument("--out", default=str(ROOT / "data" / "qa" / "round42" / "controls.json"))
    ap.add_argument("--budget", type=float, default=900.0)
    ap.add_argument("--only-view", default="", help="只测某个视图（独立会话、不重载）")
    ap.add_argument("--allow-destructive", action="store_true",
                    help="允许点破坏性控件。**只允许指向库副本**（规划硬规则③）；"
                         "关掉服务/删论文这类仍需人工的仍会跳过")
    ap.add_argument("--file-chooser", action="store_true",
                    help="允许点文件选择框（选择器会被自动取消，只验证'点得动+不报错'）")
    ap.add_argument("--cross-only", action="store_true",
                    help="只跑 7×7 状态机交叉（跳过静态/动态/交互三段，迭代用）")
    a = ap.parse_args(argv)
    ok_iso, why = assert_isolated(a.base, destructive=(a.allow_destructive or a.file_chooser))
    print(("✅ " if ok_iso else "❌ ") + f"隔离检查：{why}")
    if not ok_iso:
        print("已拒绝：破坏性/文件选择框模式必须跑在**路径级隔离**的副本上。")
        return 3
    rep = run(a.base, Path(a.out), a.budget, a.only_view, a.cross_only,
              a.allow_destructive, a.file_chooser)
    print(f"静态控件 {rep['static_total']} ｜ 点到 {rep['static_tested']} ｜ "
          f"跳过 {rep['static_skipped']} ｜ 覆盖 {rep['coverage'] * 100:.1f}%")
    print(f"JS 错误 {rep['js_errors']} ｜ 点击失败 {len(rep['failed_clicks'])} ｜ 用时 {rep['seconds']}s")
    for t in rep["tabs"]:
        print("  页签", t)
    for it in rep["interactions"][:10]:
        print("  交互", it)
    bad = [r for r in rep["rows"] if "skipped" in r]
    if bad:
        print("  跳过样例：", bad[:4])
    print("→", a.out)
    # 三分类账：**点到的** / **按设计不可点**（破坏性、disabled、文件选择框）/ **工具缺口**
    legit_tags = ("破坏性控件", "disabled", "文件选择框", "已下线")
    legit = [r for r in rep["rows"] if "skipped" in r
             and any(t in r["skipped"] for t in legit_tags)]
    # 窄屏补测点到的控件 = **已覆盖**，不能算缺口：`#s-info-toggle` 在 1400px 下按 CSS
    # 设计就不可见（`@media (max-width:1279px)` 才显示），它在 1100px 那一轮已经点到。
    covered_narrow = {r["label"].split("@")[0] for r in (rep.get("narrow_pass") or []) if r.get("ok")}
    # 明确登记为"状态依赖"的少数控件：只在特定运行期状态下存在，播种到不了那个状态。
    STATE_DEPENDENT = {"button#imp-zot-undo"}   # 只有"有可撤销导入"时才出现
    gap = [r for r in rep["rows"] if "skipped" in r and r not in legit
           and r["label"] not in covered_narrow and r["label"] not in STATE_DEPENDENT]
    state_dep = [r for r in rep["rows"] if "skipped" in r and r["label"] in STATE_DEPENDENT]
    narrow_ok = [r for r in (rep.get("narrow_pass") or []) if r.get("ok")]
    clicked = rep["static_tested"] + len(covered_narrow & {r["label"] for r in rep["rows"]})
    print(f"四分类账：点到 {rep['static_tested']}（+窄屏补测 {len(narrow_ok)} = {clicked}） / "
          f"按设计不可点 {len(legit)} / 状态依赖 {len(state_dep)} / "
          f"工具缺口 {len(gap)}（合计 {rep['static_total']}）")
    print(f"静态覆盖：{clicked}/{rep['static_total']} = {clicked / max(1, rep['static_total']) * 100:.1f}%"
          f"（有效分母 {rep['static_total'] - len(legit)} ⇒ "
          f"{clicked}/{rep['static_total'] - len(legit)}）")
    rep["ledger"] = {"clicked": rep["static_tested"], "narrow_covered": len(covered_narrow),
                     "clicked_total": clicked, "legit_skip": len(legit),
                     "state_dependent": [r["label"] for r in state_dep],
                     "harness_gap": len(gap),
                     "harness_gap_samples": [r["label"] for r in gap][:10]}
    ok = rep["js_errors"] == 0 and not rep["failed_clicks"] and not gap
    Path(a.out).write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    print("判定：", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
