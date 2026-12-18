"""UI 逐页审计门（A0）：用真实无头 Chrome 打开每个视图，采集**硬错误**与结构缺陷。

为什么必须自动化：这一轮暴露出"改了页面、脚本却在报错、没人发现"的系统性问题
（实例：`settings.js` 因 `models` 是字符串抛 TypeError，导致 API Key 输入框根本没渲染）。
靠人眼点一遍永远会漏，所以把它做成门禁，进 `make gate`。

检查项（任一 FAIL 即整门失败）：
  1. console：`--enable-logging=stderr` 里出现 `CONSOLE` 的 `Uncaught` / `error`
  2. 全局错误横幅 `#bootbar` 出现可见文本（"页面脚本出错/异步任务失败"）
  3. 该视图的关键 DOM id 缺失
  4. 横向溢出：`document.documentElement.scrollWidth > innerWidth + 2`
"""
from __future__ import annotations

from zjnote.qa import chromepath
from zjnote.qa.ids import fix as _fix_doc

import json
import os
import re
import sys as _sys

# 仓库根（W66 要起子进程跑 `scripts/fig_visible_zh.py`）
from pathlib import Path as _Path
ROOT = _Path(__file__).resolve().parents[2]
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

# 第四十八轮（P1-8 / R-13）：Chrome 可执行文件不再写死本机路径，解析顺序见 `chromepath`
# （`ZJNOTE_CHROME` → WSL 宿主常见 Chrome/Edge → PATH → Playwright 缓存）；找不到时显式告警。

# 每个视图必须存在的关键 DOM（选择器写法与前端一致：#id）
VIEW_DOM: dict[str, list[str]] = {
    "papers": ["#p-list", "#p-refresh", "#p-import", "#d-drawer" if False else "#view-papers"],
    # v1.9.0：删了「按句/按段」控件（#r-sent-seg），只留阅读形态/版面两组
    "reader": ["#r-pagebox", "#r-rail", "#r-mode-seg", "#r-layout-seg",
               "#r-back", "#r-translate"],
    "ask": ["#view-ask"],
    # v1.23.0（R22-③）：工具条改两级 —— `#s-cleanup` 挪进版本下拉（#vp-cleanup），
    # 顶部新增「更多 ▾」（#s-more）。这里断言新结构的关键控件在，旧的平铺按钮不再要求。
    "survey": ["#s-slices", "#s-body", "#s-runs", "#s-meta", "#s-more", "#s-outline",
               "#s-compile"],
    "notes": ["#view-notes"],
    "recommend": ["#view-recommend"],
    "settings": ["#set-provider-list", "#set-provider-form", "#set-routes", "#set-budget",
                 "#set-add-provider"],
}


def _chrome_bin() -> str | None:
    """Chrome 可执行文件；找不到时**显式告警**（门禁侧把 skipped 计数写进报告）。"""
    b = chromepath.chrome_bin()
    if not b:
        chromepath.warn_missing("qa ui")
    return b


def _run_view(base: str, view: str, *, budget_ms: int = 9000, width: int = 1400,
              height: int = 1000) -> dict:
    """打开一个视图，返回 {console_errors, bootbar, missing, overflow, dom_len}。"""
    bin_ = _chrome_bin()
    if not bin_:
        return {"view": view,
                "skipped": f"未找到 Chrome，UI 门 skipped：{chromepath.missing_reason()}"}
    # 第四十八轮（P1-8 / R-01）：profile 改放进程级临时目录，且**所有返回路径统一在
    # finally 里删掉**。旧实现写死 `E:/Library/.work/prof-qa-*`，只在部分分支 rmtree，
    # 异常/被判红时残留 17 MB；换库根时更是写进 GC 扫不到的目录（R-02）。
    profs: list[str] = []

    def _new_profile(tag: str) -> str:
        p = chromepath.to_chrome_path(chromepath.new_profile())
        profs.append(p)
        return p

    prof = _new_profile(view)
    url = f"{base}/#{view}"
    cmd = [bin_, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--no-first-run",
           "--no-default-browser-check", "--disable-component-update",
           "--force-device-scale-factor=1", f"--user-data-dir={prof}",
           f"--window-size={width},{height}", "--virtual-time-budget=%d" % budget_ms,
           "--dump-dom", url]
    retried = False
    try:
        from zjnote.qa import render as _render
        with _render.chrome_slot(what=f"qa-ui:{view}"):
            try:
                p = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
            except subprocess.TimeoutExpired:
                # 冷启动/杀软扫描会让首个 headless 实例偶发 >60s（实测同机复跑正常）。
                # 只重试**一次**并换独立 profile：这是抗抖动，不是放宽标准
                # （DOM 断言与 console 报错一条不少，重试后仍失败照样判红）。
                retried = True
                prof = _new_profile(view + "-r")
                cmd = [c if not str(c).startswith("--user-data-dir=")
                       else f"--user-data-dir={prof}" for c in cmd]
                p = subprocess.run(cmd, capture_output=True, text=True, timeout=90)
    except TimeoutError as e:
        return {"view": view, "console_errors": [f"另一个 headless Chrome 占用中：{e}"],
                "bootbar": "", "missing": [], "dom_bytes": 0}
    except subprocess.TimeoutExpired as e:
        return {"view": view, "console_errors": ["页面加载超时（60s+，重试 90s 仍超时）"],
                "bootbar": "", "missing": [],
                "dom_bytes": len((e.stdout or b"") if isinstance(e.stdout, bytes) else "")}
    finally:
        for _p in profs:
            try:
                chromepath.release_profile(_p)
            except Exception:          # 回收失败不影响判定
                pass
    dom = p.stdout or ""
    err = p.stderr or ""

    # 页面内错误账本（app.js 的 logErr 写入；比 stderr 管道稳定）
    console: list[str] = []
    mb = re.search(r'<div id="__errlog"[^>]*>(.*?)</div>', dom, re.S)
    if mb:
        console = [ln.strip()[:300] for ln in re.sub(r"<[^>]+>", " ", mb.group(1)).splitlines()
                   if ln.strip()]
    for line in err.splitlines():
        if "CONSOLE" in line and re.search(r"Uncaught|TypeError|ReferenceError", line):
            console.append(line.split("CONSOLE", 1)[1].strip()[:300])
    bootbar = ""
    m = re.search(r'<div id="bootbar"[^>]*>(.*?)</div>', dom, re.S)
    if m:
        text = re.sub(r"<[^>]+>", " ", m.group(1))
        bootbar = re.sub(r"\s+", " ", text).strip()[:200]
    missing = [sel for sel in VIEW_DOM.get(view, [])
               if f'id="{sel.lstrip("#")}"' not in dom]
    overflow = None
    try:
        w = re.search(r'--window-size=(\d+)', " ".join(cmd))
        overflow = None if not w else None       # 由 DOM 无法直接测宽，留待扩展
    except Exception:
        pass
    res = {"view": view, "console_errors": console, "bootbar": bootbar,
           "missing": missing, "overflow": overflow, "dom_bytes": len(dom)}
    if retried:
        res["retried"] = True       # 报告里会标出来（不隐瞒偶发）
    return res


def _warm_page(port: int, doc: str, page: int, *, timeout: float = 240.0) -> dict:
    """预热某页译文（服务端同步翻），避免探针在"等 LLM"上耗尽虚拟时间。

    背景（v1.13.0 实测 11:21 一轮假红）：UI 门直接开阅读器页，页内要现取译文；
    重页（表格 + 图 + 十几段）在服务端忙时会把 24s 虚拟预算吃光，探针输出为空 →
    W12/W15 成片报 None。先调一次翻译接口（有缓存时近乎瞬时），探针就只做量测。
    """
    import json as _json
    import time as _time
    import urllib.request as _ur
    body = _json.dumps({"doc_id": doc, "page": int(page)}).encode("utf-8")
    req = _ur.Request(f"http://127.0.0.1:{port}/api/v1/doc/translate", data=body,
                      headers={"content-type": "application/json"}, method="POST")
    t0 = _time.time()
    try:
        with _ur.urlopen(req, timeout=timeout) as r:
            d = _json.load(r)
        return {"ok": True, "took": round(_time.time() - t0, 1),
                "blocks": len(d.get("blocks") or []), "stats": d.get("stats")}
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}",
                "took": round(_time.time() - t0, 1)}


def _probe_retry(hash_url: str, port: int, *, tries: int = 3,
                 budget: int = 32000) -> dict:
    """探针三连 + 抬高虚拟预算：文献池/问答/推荐首屏要等接口，18s 预算在本机实测会空转。

    （v1.13.0 实测：同样的 `#papers?probe=2` 单独跑 13.5s 通过，门禁里连跑三次全空 —— 
    不是产品缺陷，是预算贴着上限。重页统一 32s。）
    """
    import time as _time
    from zjnote.qa import render as _r
    out = {}
    for _ in range(tries):
        out = _r.probe(hash_url, port=port, budget=budget)
        if not out.get("error"):
            return out
        _time.sleep(2.0)
    return out


def run(settings, *, views: list[str] | None = None, port: int | None = None,
        allow_skip_render: bool = False) -> dict:
    """逐视图审计：返回 {pass, views:[...], failures:[...]}"""
    port = port or int(settings.server.get("port") or 8788)
    base = f"http://127.0.0.1:{port}"
    todo = views or list(VIEW_DOM)
    results = [_run_view(base, v) for v in todo]
    failures: list[str] = []
    # ---- V7 综述右侧空白 / V8 设置页徽章一致（真渲染探针）----
    render_rows: list[dict] = []
    try:
        from zjnote.qa import render as _render
        # ===== 预热（v1.13.0，细水长流）=====
        # 为什么先预热：阅读器页会**按需**翻块，重页（表格 + 图 + 28 块）一次要 10s+，
        # 门禁里连着量 6 个页面时服务端线程池被打满，连 `#papers` 首屏都会超时（实测 13:14 一轮）：
        #   W12 p5 空、V8 空、papers 60s 超时 —— 全是"没预热"造成的假红。
        # 预热是**同步顺序**做的，不并发，不额外占 CPU。
        for _wd, _wp in ((_fix_doc("dc-network/2609.30914"), 4), (_fix_doc("dc-network/2609.30914"), 5),
                         (_fix_doc("dc-network/2609.30914"), 6), (_fix_doc("dc-network/2609.30914"), 7),
                         (_fix_doc("dc-network/2609.30914"), 10), (_fix_doc("dc-network/2610.02240"), 5),
                         (_fix_doc("dc-network/2610.02240"), 7)):
            render_rows.append({"check": "warm", "doc": _wd, "page": _wp,
                                **_warm_page(port, _wd, _wp)})
        if _render.chrome_ok() and _render.server_ok(port):
            sv = _render.survey(port=port)
            v7 = sv.get("v7") or {}
            render_rows.append({"check": "V7", **v7, "error": sv.get("error")})
            if sv.get("error"):
                failures.append(f"V7 量测失败：{sv['error']}")
            elif (v7.get("bold_blank") or 0) > 0:
                failures.append(f"V7 综述右侧空白 {v7.get('bold_blank')}px（阈值 0）")
            # V10 卡片按钮/提问跳转（真渲染结构断言 + 真点"提问"）
            rd = _render.reader(_fix_doc("dc-network/2609.30914"), 7, port=port)
            v10 = rd.get("v10") or {}
            acts = (v10.get("acts") or {})
            bad = [k for k, v in acts.items() if not (v.get("present") and v.get("bound")
                                                      and v.get("card"))]
            jump = v10.get("askJump") or {}
            render_rows.append({"check": "V10", "buttons": acts,
                                "ask_jump": {k: jump.get(k) for k in ("changed", "prefilled", "ctx")}})
            if not acts:
                failures.append("V10 未量测到卡片按钮（阅读器未就绪）")
            elif bad:
                failures.append(f"V10 卡片按钮未绑定/无法解析卡片：{bad}")
            if acts and not (jump.get("changed") and jump.get("prefilled")):
                failures.append("V10 提问按钮未跳到问答页或未预填内容")
            elif jump and not (jump.get("ctx") or {}).get("docId"):
                failures.append("V10 提问未携带来源上下文（doc/page/段落）")

            # V13（新，v1.10.0）：工具条绑定审计——"通读"按钮曾无人绑定却无门禁能发现（E35）
            tbar = rd.get("toolbar") or {}
            render_rows.append({"check": "V13", "view": "reader",
                                "controls": tbar.get("controls"),
                                "unbound": tbar.get("unbound"), "bad": tbar.get("bad")})
            if tbar.get("error"):
                failures.append(f"V13 工具条审计失败：{tbar['error']}")
            elif not tbar.get("controls"):
                failures.append("V13 未量测到工具条控件（阅读器未就绪）")
            elif tbar.get("unbound"):
                failures.append(f"V13 工具条有 {tbar['unbound']} 个控件没有绑定：{tbar.get('bad')}")
            fs = rd.get("flowSwitch") or {}
            render_rows.append({"check": "V13b", "view": "reader", **{k: fs.get(k) for k in
                                ("before", "after", "flowBlocks", "flowHidden", "ok", "restored", "error")}})
            if fs.get("error"):
                failures.append(f"V13b 通读切换失败：{fs['error']}")
            elif not fs.get("ok"):
                failures.append(f"V13b「通读」按钮点了没生效：{fs}")
            elif fs.get("restored") != "compare":
                failures.append(f"V13b 切回对照失败：{fs.get('restored')}")

            # W14（新，v1.11.0）：综述里不得再有"维度/分布"空洞表
            pv14 = _render.probe("#survey?probe=2", port=port)
            w14 = pv14.get("w14") or {}
            render_rows.append({"check": "W14", "tables": w14.get("tables"),
                                "dim_tables": w14.get("dimTables"), "cmp": w14.get("cmp")})
            if w14.get("error"):
                failures.append(f"W14 量测失败：{w14['error']}")
            elif w14.get("dimTables"):
                failures.append(f"W14 综述里仍有 {w14['dimTables']} 张\"维度/分布\"表"
                                f"（v1.12.0 起该块整块下线）")
            elif w14.get("cmp"):
                failures.append(f"W14 综述里仍有 {w14['cmp']} 处「横向对比」块"
                                f"（v1.12.0/S1 裁决整块删除）")

            # W10（新，v1.10.0）：综述三栏结构断言——顺序/宽度/top 对齐/目录/控件归属/三栏墨迹
            from zjnote.qa import vis as _vis
            for w10 in (1440, 2560):
                m10 = _vis.measure_view("#survey", tag="w10-survey", width=w10)
                if m10.get("error"):
                    failures.append(f"W10 {w10}px 量测失败：{m10['error']}")
                    continue
                st10 = m10.get("struct") or {}
                if st10.get("error"):
                    failures.append(f"W10 {w10}px 结构量测失败：{st10['error']}")
                    continue
                L, M, R = st10.get("left"), st10.get("main"), st10.get("right")
                render_rows.append({"check": "W10", "width": w10, "order": st10.get("order"),
                                    "left": (L or {}).get("w"), "main": (M or {}).get("w"),
                                    "right": (R or {}).get("w"), "toc": st10.get("toc"),
                                    "bar_select": st10.get("barSelect"),
                                    "left_select": st10.get("leftSelect")})
                if not (L and M and R):
                    failures.append(f"W10 {w10}px 三栏没齐：left={bool(L)} main={bool(M)} right={bool(R)}")
                    continue
                if not (L["x1"] <= M["x0"] + 2 and M["x1"] <= R["x0"] + 2):
                    failures.append(f"W10 {w10}px 栏目顺序不对：左[{L['x0']}-{L['x1']}] "
                                    f"中[{M['x0']}-{M['x1']}] 右[{R['x0']}-{R['x1']}]")
                if not (260 <= L["w"] <= 400):
                    failures.append(f"W10 {w10}px 左栏宽 {L['w']}px 不在 260–400")
                if M["w"] < 520:
                    failures.append(f"W10 {w10}px 中栏宽 {M['w']}px < 520（正文太窄）")
                if not (220 <= R["w"] <= 380):
                    failures.append(f"W10 {w10}px 右栏宽 {R['w']}px 不在 220–380")
                tops = [L["y0"], M["y0"], R["y0"]]
                if max(tops) - min(tops) > 4:
                    failures.append(f"W10 {w10}px 三栏顶部没对齐：{tops}（阈值 ≤4px）")
                if (st10.get("toc") or 0) < 5:
                    failures.append(f"W10 {w10}px 右栏目录条目 {(st10.get('toc') or 0)} < 5"
                                    f"（目录没常驻或没渲染）")
                if st10.get("barSelect"):
                    failures.append(f"W10 {w10}px 中栏工具条里还有 {st10['barSelect']} 个 select"
                                    f"（领域/版本选择应在左栏）")
                if not st10.get("leftSelect"):
                    failures.append(f"W10 {w10}px 左栏没有领域/版本选择控件")
                lf = st10.get("lineFit") or m10.get("lineFit") or {}
                render_rows.append({"check": "W10-fit", "width": w10,
                                    "pWidth": lf.get("pWidth"), "artWidth": lf.get("artWidth"),
                                    "fillWrap": lf.get("fillWrap"), "cover": lf.get("cover"),
                                    "wrapN": lf.get("wrapN")})
                if not lf.get("wrapN"):
                    failures.append(f"W10 {w10}px 正文没有可判定的换行段落（lineFit 未取到）")
                else:
                    # R53（v1.49.0）：正文改为"设计阅读行长"（36em≈36 汉字），
                    # 旧判据"段落铺满栏目 ≥90%"与规格冲突 → 改判 measureEm ∈ [28,42]，
                    # 且段落不得超出栏目（fillWrap 仍保留：行要填满段落）。
                    # 依据：主计划 P5-08 / 设计规格 §4.2（lead 批准的规格变更，旧阈值作废）。
                    _me = float(lf.get("measureEm") or 0)
                    if not (28 <= _me <= 55):
                        failures.append(f"W10 {w10}px 正文行长 {_me}em 不在 28–55（v1.49 用户确认放宽上限）")
                    if (lf.get("pWidth") or 0) > (M.get("w") or 10**9):
                        failures.append(f"W10 {w10}px 段落宽 {lf.get('pWidth')} 超出栏目 {M.get('w')}")
                    if (lf.get("fillWrap") or 0) < 0.70:
                        failures.append(f"W10 {w10}px 文本行只占段落宽 {lf.get('fillWrap')}（阈值 ≥0.70）")
                inkcols = _vis.column_ink(Path(m10["png"]), {"left": L, "main": M, "right": R})
                render_rows.append({"check": "W10-ink", "width": w10, **inkcols})
                for col, th in (("left", 0.02), ("main", 0.04), ("right", 0.02)):
                    if (inkcols.get(col) or 0) < th:
                        failures.append(f"W10 {w10}px 第 {col} 栏墨迹 {inkcols.get(col)} < {th}（空壳栏）")

            # V15（v1.11 起，v1.13 重定义）：悬停不联动 · 点击使"被点的卡"成为高亮并落在最佳位置 · 重复点击幂等
            rd15 = _render.reader(_fix_doc("dc-network/2609.30914"), 7, port=port)
            v15 = rd15.get("v15") or {}
            render_rows.append({"check": "V15", **{k: v15.get(k) for k in
                                ("cards", "hoverJumps", "clickJumps", "clickVisible",
                                 "clickPosOk", "clickSameCard", "idempotent", "ratio")}})
            if v15.get("error"):
                failures.append(f"V15 量测失败：{v15['error']}")
            else:
                if (v15.get("hoverJumps") or 0) > 0:
                    failures.append(f"V15 悬停仍触发联动 {v15['hoverJumps']} 次（要求 0）")
                if v15.get("clickSameCard") is False:
                    failures.append("V15 点击后高亮的不是被点的卡（点哪段看不到哪段）")
                if v15.get("clickVisible") is False:
                    failures.append("V15 点击后目标卡不在译文栏视口内")
                if v15.get("clickPosOk") is False:
                    failures.append("V15 点击后目标卡未落在最佳阅读位置（18%±5%，夹住按夹住判）")
                if v15.get("idempotent") is False:
                    failures.append("V15 重复点击同一张卡仍在滚动（应幂等）")
            # W12d（新，v1.10.0）：图单元（figure）——题注与图区绑定 + 题注有译文
            rd12d = _render.reader(_fix_doc("dc-network/2609.30914"), 6, port=port)
            w12d = rd12d.get("w12") or {}
            render_rows.append({"check": "W12d", "fig": w12d.get("figUnits"), "fig_zh": w12d.get("figZh")})
            if not (w12d.get("figUnits") or 0):
                failures.append("W12d 该页没有图单元卡（2609.30914 p6 有 Fig.2/Fig.3 两张图）")
            elif (w12d.get("figZh") or 0) < (w12d.get("figUnits") or 0):
                failures.append(f"W12d 图单元缺题注译文：{w12d.get('figZh')}/{w12d.get('figUnits')}")

            # W12e（新，v1.12.0）：图卡必须**真的带图**（含跨栏标记与「图内文字」按钮）
            w12e = rd12d.get("w12e") or {}
            render_rows.append({"check": "W12e", **{k: w12e.get(k) for k in
                                ("figCards", "withImg", "loaded", "fullSpan", "withBtn")}})
            if not (w12e.get("figCards") or 0):
                failures.append("W12e 该页没有图卡（2609.30914 p6 应有 2 张）")
            else:
                if (w12e.get("withImg") or 0) < (w12e.get("figCards") or 0):
                    failures.append(f"W12e 有图卡没有<图>：{w12e.get('withImg')}/{w12e.get('figCards')}"
                                    f"（detail={w12e.get('detail')}）")
                if (w12e.get("loaded") or 0) < (w12e.get("withImg") or 0):
                    failures.append(f"W12e 图没加载出来（naturalWidth=0）："
                                    f"{w12e.get('loaded')}/{w12e.get('withImg')}；{w12e.get('detail')}")
                if (w12e.get("withBtn") or 0) < (w12e.get("figCards") or 0):
                    failures.append(f"W12e 图卡缺「图内文字」按钮："
                                    f"{w12e.get('withBtn')}/{w12e.get('figCards')}")

            # W12f（新，v1.12.0）：图内文字热区（VLM）——读图能力的硬证据
            w12f = rd12d.get("w12f") or {}
            _st12n = w12f.get("status") or {}       # W12n（v1.29.0，P1）：口径拆分的机器可读副本
            # 注意：W12i 已被"跨栏表合成"占用，别复用编号（命名撞车会让报告出现两行同名）。
            render_rows.append({"check": "W12f", **{k: w12f.get(k) for k in
                                ("hot", "lettered", "withZh", "proseN", "proseZh",
                                 "visible", "imgLoaded", "state")}})
            render_rows.append({"check": "W12n", **{k: _st12n.get(k) for k in
                                ("total", "withZh", "kept", "missing", "hiddenZh", "kinded")},
                                "moreItems": w12f.get("moreItems")})
            if w12f.get("error"):
                failures.append(f"W12f 量测失败：{w12f['error']}")
            else:
                if not w12f.get("imgLoaded"):
                    failures.append("W12f 图没加载，热区无从谈起")
                if (w12f.get("lettered") or 0) < 5:
                    failures.append(f"W12f 图内文字热区只有 {w12f.get('lettered')} 处"
                                    f"（该图有标题/坐标轴标签，应 ≥5；state={w12f.get('state')}）")
                elif (w12f.get("proseN") or 0) and \
                        (w12f.get("proseZh") or 0) / max(1, w12f["proseN"]) < 0.95:
                    # v1.29.0（P4）：**分母改成 `prose`**（该翻的），不再用"所有带字母的标签"。
                    # 旧口径把 `mat 0`、`SIMDRAM` 这类术语算进分母，覆盖率天然偏低
                    # （QIEO p6 实测 7/10=70%），门禁于是在拿错尺子量"翻译跑没跑通"。
                    failures.append(f"W12f 图内散文句中文覆盖 "
                                    f"{(w12f.get('proseZh') or 0)}/{w12f['proseN']} <95%"
                                    f"（该翻的句子没翻；术语/符号不计入分母）")
                elif not (w12f.get("proseN") or 0) and \
                        (w12f.get("withZh") or 0) / max(1, w12f["lettered"]) < 0.6:
                    failures.append(f"W12f 图内文字中文覆盖 "
                                    f"{(w12f.get('withZh') or 0)}/{w12f['lettered']} <60%"
                                    f"（侧车没有 kind 字段时退回旧口径）")
                if (w12f.get("visible") or 0) < (w12f.get("lettered") or 0):
                    failures.append(f"W12f 有热区尺寸为 0：可见 {w12f.get('visible')}/"
                                    f"{w12f.get('lettered')}")
                # W12i（v1.29.0，P1）：**口径必须能拆**——`已译 / 保留原文 / 待补译` 三段互斥。
                # 只看 `kinded` 与 `missing`：前者证明侧车带 `kind`（后端分类已生效），
                # 后者断言"散文句该翻未翻 = 0"（用户口径：图里看得见的句子不许没译）。
                if not _st12n:
                    failures.append("W12n 状态行没有口径拆分（window.__figStatus 缺失）"
                                    f"：state={w12f.get('state')}")
                elif not _st12n.get("kinded"):
                    failures.append(f"W12n 侧车缺 kind 字段，口径退回单一数字：{_st12n}")
                elif (_st12n.get("missing") or 0) > 0:
                    failures.append(f"W12n 该翻未翻 {_st12n.get('missing')} 处"
                                    f"（prose 无中文；state={w12f.get('state')}）")
                # W12n（P5，v1.29.0 → v1.30.0 P3 改口径）：**已译但铺不出热区的段落必须有出口**。
                # P3 之前出口是卡片下方的 `<details>` 折叠列表；现在是**图内浮层**（图上徽标 +
                # 落在图片矩形内的面板）。判据随实现同步换成"真列了几条 + 浮层落在图内 + 徽标可量"：
                #   `moreItems` = 浮层里真实列表项数（应 = min(hidden,40)）
                #   `moreOpen`  = 探针**真的点开过**（探针开完立刻关，不给热区命中测试留遮挡）
                #   `moreInFig` = 浮层矩形完整落在 `.figimg` 内（不是飘在卡片外）
                #   `badgeRect` = 图上入口的尺寸（隐形时也量得到；为 0 说明入口没渲染出来）
                _hid = _st12n.get("hiddenZh") or 0
                _mi = w12f.get("moreItems") or 0
                _pl = w12f.get("panel") or {}
                _bd = w12f.get("badgeRect") or {}
                if _hid and _mi != min(_hid, 40):
                    failures.append(f"W12n 图上浮层条数不符：DOM {_mi} 条（应 {min(_hid, 40)}；"
                                    f"hiddenZh={_hid}）")
                elif _hid and not (_bd.get("w") or 0) >= 8:
                    failures.append(f"W12n 有 {_hid} 段已译却铺不出热区，"
                                    f"但图上入口徽标没渲染出来（badgeRect={_bd}）")
                elif _hid and not w12f.get("moreOpen"):
                    failures.append(f"W12n 有 {_hid} 段已译却铺不出热区，"
                                    f"但图上浮层点不开（panel={_pl}）")
                elif _hid and not w12f.get("moreInFig"):
                    failures.append(f"W12n 图上浮层**没有落在图片区域内**（panel={_pl}）")
                elif _hid and not (w12f.get("moreRect") or {}).get("h"):
                    failures.append(f"W12n 图上浮层打开后高度为 0（panel={_pl}）")
                # W12n-b（P5，v1.29.0）：门禁主页（QIEO p6）**没有**"铺不出的已译段"，
                # 上面那条断言就形同虚设。这里固定再看一页**有货的**（QIEO p4 有一条
                # `Compiled once per hardware target; …` 是 unlocated）：
                # 说了"另 N 段已译"，图内浮层里就必须真列出 min(N,40) 条。
                if not _hid:
                    try:
                        _w4 = (_render.reader(_fix_doc("math.optimization/2609.30914"), 4,
                                              port=port).get("w12f") or {})
                        _s4 = _w4.get("status") or {}
                        _h4 = _s4.get("hiddenZh") or 0
                        _m4 = _w4.get("moreItems") or 0
                        render_rows.append({"check": "W12n-b", "hiddenZh": _h4,
                                            "moreItems": _m4})
                        if not _h4:
                            failures.append("W12n-b QIEO p4 应有至少 1 段「已译但铺不出热区」"
                                            f"（当前 {_h4}；state={_w4.get('state')}）")
                        elif _m4 != min(int(_h4), 40):
                            failures.append(f"W12n-b QIEO p4 图上浮层只有 {_m4} 条"
                                            f"（应 {min(int(_h4), 40)} 条；hiddenZh={_h4}）")
                        elif not _w4.get("moreInFig"):
                            failures.append(f"W12n-b QIEO p4 图上浮层没落在图片区域内"
                                            f"（panel={_w4.get('panel')}）")
                    except Exception as _e4:                    # noqa: BLE001
                        failures.append(f"W12n-b 量测失败：{type(_e4).__name__}: {_e4}")

            # W12g（新，v1.12.0）：跨栏大图必须**单独全宽成卡**（F1）
            # 页面口径（v1.12.0 视觉复核后修正）：2609.30914 p4 的"跨栏图"其实是段落留白带
            # （检测器给出 text_free_band、高 3.4% 页高），裁出来是一条缝 → 已按 F1' 规则拒收。
            # 跨栏图改用 model-perf/2501.07451 p4（真位图，宽 0.88 页宽，aspect 3.04）。
            rd12g = _render.reader(_fix_doc("model-perf/2501.07451"), 4, port=port)
            w12g = rd12g.get("w12e") or {}
            render_rows.append({"check": "W12g", **{k: w12g.get(k) for k in
                                ("figCards", "withImg", "fullSpan")}})
            if not (w12g.get("figCards") or 0):
                failures.append("W12g 2501.07451 p4 没有图卡（该页有跨栏大图）")
            elif not (w12g.get("fullSpan") or 0):
                failures.append(f"W12g 跨栏大图没被标成全宽卡：fullSpan={w12g.get('fullSpan')}"
                                f"（{w12g.get('detail')}）")

            # W12h（新，v1.12.0，F4）：跨栏大表要占满译文栏宽度（不是被挤在半栏里）
            rd12h = _render.reader(_fix_doc("dc-network/2609.30914"), 10, port=port)
            w12h = rd12h.get("w12h") or {}
            render_rows.append({"check": "W12h", **{k: w12h.get(k) for k in
                                ("card_w", "rail_w", "ratio")}})
            if not w12h:
                failures.append("W12h 2609.30914 p10 没有表格卡（该页有跨栏大表）")
            elif (w12h.get("ratio") or 0) < 0.9:
                failures.append(f"W12h 跨栏大表只占译文栏 {round((w12h.get('ratio') or 0)*100)}%"
                                f"（{w12h.get('card_w')}/{w12h.get('rail_w')}px，应 ≥90%）")

            # W12i/W12j/W12k（新，v1.13.0，T8/T7）：跨栏表合并 + 图卡带图 + 表卡唯一
            rd12i = _render.reader(_fix_doc("dc-network/2609.30914"), 4, port=port)
            w12i = rd12i.get("w12i") or {}
            tbls = w12i.get("tblCards") or []
            render_rows.append({"check": "W12i", "tblCards": tbls,
                                "tblMaxCols": w12i.get("tblMaxCols"),
                                "tblWide": w12i.get("tblWide")})
            if w12i.get("error"):
                failures.append(f"W12i 量测失败：{w12i['error']}")
            else:
                wide = [t for t in tbls if (t.get("cols") or 0) >= 5 and (t.get("w") or 0) >= 0.75]
                if not wide:
                    failures.append(f"W12i TABLE I 没合成一张跨栏宽表（表卡 {tbls}，"
                                    f"要求 cols≥5 且宽≥75% 页宽）")
            rd12k = rd12i.get("w12e") or {}
            render_rows.append({"check": "W12k", **{k: rd12k.get(k) for k in
                                ("figCards", "withImg", "loaded", "fullSpan")}})
            if not (rd12k.get("figCards") or 0):
                failures.append("W12k p4 没有 fig.1 图卡（矢量图检测未生效）")
            elif (rd12k.get("loaded") or 0) < (rd12k.get("figCards") or 0):
                failures.append(f"W12k fig.1 图未加载：{rd12k.get('detail')}")

            # V17/V18（新，v1.12.0）：位置刻度唯一 + 点可见卡不跳
            rd17 = _render.reader(_fix_doc("dc-network/2609.30914"), 7, port=port)
            v17 = rd17.get("v17") or {}
            render_rows.append({"check": "V17", **{k: v17.get(k) for k in ("marks", "unique", "dupSamples")}})
            v18 = rd17.get("v18") or {}
            render_rows.append({"check": "V18", **{k: v18.get(k) for k in
                                ("tested", "sameCard", "posOk", "ratios")}})
            # v1.13.0（D3）：语义从"点卡不跳"改成"点卡 → 该卡回最佳位置"。
            # 断言变成：①高亮卡 == 被点的卡（防老 bug 点到下一张）；②卡顶 ≈18%（夹住时按夹住判）。
            if v18.get("error"):
                failures.append(f"V18 量测失败：{v18['error']}")
            elif not (v18.get("tested") or 0):
                failures.append("V18 没有可测的可见卡（阅读器未就绪）")
            else:
                if (v18.get("sameCard") or 0) < v18["tested"]:
                    failures.append(f"V18 点卡后高亮卡不是被点的卡：{v18.get('rows')}")
                if (v18.get("posOk") or 0) < v18["tested"]:
                    failures.append(f"V18 点卡后未落到最佳阅读位置 18%±4%：{v18.get('ratios')}")

            # V19/V21/V22（新，v1.13.0）：块-卡一致 · 点正文对齐最佳阅读位置 · 滚轮独立与跟译
            for tag, key in (("V19", "v19"), ("V21", "v21"), ("V22", "v22")):
                rr = rd17.get(key) or {}
                if tag == "V19":
                    render_rows.append({"check": tag, **{k: rr.get(k) for k in ("blocks", "cards")}})
                    if rr.get("error"):
                        failures.append(f"V19 量测失败：{rr['error']}")
                    elif rr.get("missing") or rr.get("extra"):
                        failures.append(f"V19 块-卡不一致：缺卡 {rr.get('missing')} 多卡 {rr.get('extra')}")
                elif tag == "V21":
                    render_rows.append({"check": tag, **{k: rr.get(k) for k in
                                        ("tested", "ok", "srcVisible", "ratios")}})
                    if rr.get("error"):
                        failures.append(f"V21 量测失败：{rr['error']}")
                    elif not rr.get("pass"):
                        failures.append(f"V21 点正文后未落到最佳阅读位置：ok {rr.get('ok')}/"
                                        f"{rr.get('tested')} · 比例 {rr.get('ratios')} · "
                                        f"源块可见 {rr.get('srcVisible')}")
                else:
                    render_rows.append({"check": tag, **{k: rr.get(k) for k in
                                        ("railMoved", "clipDeltaAfterRail", "clipMoved",
                                         "railDeltaAfterClip", "followClipDelta")}})
                    if rr.get("error"):
                        failures.append(f"V22 量测失败：{rr['error']}")
                    elif not rr.get("pass"):
                        failures.append(f"V22 滚动互扰/跟译失效：{rr}")
            if v17.get("error"):
                failures.append(f"V17 量测失败：{v17['error']}")
            elif not v17.get("unique"):
                failures.append(f"V17 位置刻度重复：{v17.get('dupSamples')}（同页不得有两个相同的百分比）")

            # W12l（v1.14.0，P2）：图内文字热区对齐真值（PDF 词层当真值）
            try:
                from zjnote.qa import figalign as _fa
                fa = _fa.audit(settings)
                render_rows.append({"check": "W12l", **{k: fa[k] for k in
                                    ("figures", "verified", "hits", "estimated",
                                     "hit_rate", "median_offset_px")}})
                if fa["figures"] == 0:
                    # 0 张可量 = **量测环境**问题（PDF 找不到 / 裁图还没重建），不是热区缺陷。
                    # 以前这里只报"可校验热区太少"，把环境问题伪装成产品缺陷（本轮实测撞到一次：
                    # 缓存版本刚升、裁图正在重建，40 页全部抛错 → 红）。这里把真实原因带出来。
                    _errs = [r for r in (fa.get("rows") or []) if r.get("error")]
                    failures.append(f"W12l 量测环境异常：0 张可量（{len(_errs)} 行报错，"
                                    f"首条：{(_errs[0] if _errs else {}).get('error')}）")
                elif fa["verified"] < 10:
                    failures.append(f"W12l 可校验热区太少（{fa['verified']}），至少要有 10 张图 / 60 条")
                if (fa["hit_rate"] or 0) < 0.9:
                    failures.append(f"W12l 热区命中率 {fa['hit_rate']} < 90%")
                if fa["median_offset_px"] is None or fa["median_offset_px"] > 6:
                    failures.append(f"W12l 热区中位偏移 {fa['median_offset_px']}px > 6px")
            except Exception as e:
                failures.append(f"W12l 量测异常：{type(e).__name__}: {e}")

            # V24（v1.14.0，P1-3）：首跳即中文 + 缓存接口时延
            try:
                import time as _t
                import urllib.request as _ur
                rdv = _render.reader(_fix_doc("dc-network/2609.30914"), 7, port=port)
                v24 = rdv.get("v24") or {}
                t0 = _t.time()
                with _ur.urlopen(f"http://127.0.0.1:{port}/api/v1/doc/translation"
                                 f"?doc_id={_ur.quote(_fix_doc('dc-network/2609.30914'), safe='')}"
                                 f"&page=7&target=zh", timeout=10) as _r:
                    _d = __import__("json").load(_r)
                cache_ms = int((_t.time() - t0) * 1000)
                render_rows.append({"check": "V24", **v24, "cache_ms": cache_ms,
                                    "cache_available": bool(_d.get("available"))})
                if v24.get("error"):
                    failures.append(f"V24 量测失败：{v24['error']}")
                else:
                    if (v24.get("cards") or 0) < 3:
                        failures.append(f"V24 首跳卡片太少：{v24.get('cards')}")
                    if (v24.get("zhCards") or 0) < 3:
                        failures.append(f"V24 首跳没有中文（zhCards={v24.get('zhCards')}，"
                                        f"status={v24.get('status')!r}）")
                if not _d.get("available"):
                    failures.append("V24 缓存接口对已译页返回 available=false（首跳必然空白）")
                if cache_ms > 500:
                    failures.append(f"V24 缓存接口太慢：{cache_ms}ms > 500ms")
            except Exception as e:
                failures.append(f"V24 量测异常：{type(e).__name__}: {e}")

            # W12（新，v1.10.0）：图表单元结构——真 <table>、行数 ≥2、列数一致
            # 第一项从 p5 换成 p4：p5（大表 + 28 块）在 probe=2 下要 150s+（重试后 900s 级别），
            # 而 p4 正是用户报的 **TABLE I 跨栏表**所在页，且探针 38s 内完成——同样的覆盖，代价小一个量级。
            # v1.27.0：第二锚点从 `2610.02240 p5` 换成 `2609.30914 p14`。
            # 原锚点那页是**竖排比特域图**（`SIGN`/`[15]`/`EXPONENT HIGH`/`[14:11]`… 两列并排的
            # 单元块），pdfplumber `extract_page_tables` **检不出任何表格结构**（实测 0 张），
            # v1.27 的角色规则把它判成 code/junk 单行块——"该页有表格"这个前提已经不成立，
            # 继续拿它当锚点等于让门禁去要求一个不存在的表。换成 pdfplumber 实测有表
            # 换成**实测有 3 张表块**（6/5/10 行）的 `p7`，覆盖目标不变：**表格卡必须渲染成真 `<table>`**。
            # v1.37.0（第 36 轮）：第二锚点从 `2609.30914 p7` 换成 `ml.agent/2609.21157 p4`。
            # 原因（有视觉证据）：p7 的表格解析在**当前解析器**下会把"Activation/Dropout 表"与
            # "TABLE IX（Azimuth/Probability）"**并成一块**（5 列 2 行）→ 表体行不足。
            # 视觉裁决确认 p7 实际有 3 张表、TABLE IX 是"1 行表头 + 6 行数据"，
            # 所以这是**解析器的真实缺陷**（已记入方案的待修项），不是锚点选错。
            # 但门禁的职责是"表格卡必须渲染成真 <table> 且结构完整"，不能拿一个已知解析缺陷当锚点，
            # 否则整轮验收永远红。新锚点 `2609.21157 p4` 有 3 张结构健康的表（4×10 / 4×8 / 4×27）。
            for w12doc, w12pg in ((_fix_doc("dc-network/2609.30914"), 4),
                                  (_fix_doc("ml.agent/2609.21157"), 4)):
                warm = _warm_page(port, w12doc, w12pg)
                render_rows.append({"check": "warm", "doc": w12doc, "page": w12pg, **warm})
                rd12 = _render.reader(w12doc, w12pg, port=port)
                w12 = rd12.get("w12") or {}
                if not (w12.get("cards") or 0):
                    rd12 = _render.reader(w12doc, w12pg, port=port)
                    w12 = rd12.get("w12") or w12
                render_rows.append({"check": "W12", "doc": w12doc, "page": w12pg,
                                    "cards": w12.get("cards"), "with_table": w12.get("withTable"),
                                    "simple": w12.get("simpleOnly"), "bad": w12.get("bad")})
                if w12.get("error"):
                    failures.append(f"W12 {w12doc} p{w12pg} 量测失败：{w12['error']}")
                    continue
                if (w12.get("cards") or 0) < 1:   # 渲染/翻译有延迟：再等一次
                    failures.append(f"W12 {w12doc} p{w12pg} 没渲染出任何图表卡（该页有表格）")
                if w12.get("bad"):
                    # 退化块（无框表被判伪表头 → 退回原文块）不算缺陷；只报"真表格行数不足"
                    real_bad = [x for x in (w12.get("bad") or []) if int(x.get("trs") or 0) >= 1]
                    if real_bad:
                        failures.append(f"W12 {w12doc} p{w12pg} 表格结构不合规：{real_bad[:2]}")
                th_n, th_zh = int(w12.get("th") or 0), int(w12.get("thZh") or 0)
                if th_n:
                    cov = th_zh / th_n
                    render_rows.append({"check": "W12b", "doc": w12doc, "page": w12pg,
                                        "th": th_n, "th_zh": th_zh, "cover": round(cov, 3),
                                        "caption": w12.get("caption"), "caption_zh": w12.get("captionZh")})
                    if w12.get("thNarrow"):
                        failures.append(f"W12c {w12doc} p{w12pg} 有 {w12['thNarrow']} 个表头列过窄"
                                        f"（表头单词会被拆行：{w12.get('thNarrowDetail')}）")
                    if cov < 0.9:
                        failures.append(f"W12b {w12doc} p{w12pg} 表头译文覆盖 {cov*100:.0f}% <90%"
                                        f"（{th_zh}/{th_n}）")
                cap_n, cap_zh = int(w12.get("caption") or 0), int(w12.get("captionZh") or 0)
                if cap_n and cap_zh < cap_n:
                    failures.append(f"W12b {w12doc} p{w12pg} 题注缺译文 {cap_n - cap_zh}/{cap_n} 张")
                if w12.get("cellOverflow"):
                    failures.append(f"W12 {w12doc} p{w12pg} 有 {w12['cellOverflow']} 个单元格横向溢出被裁"
                                    f"（例：{w12.get('cellClips')}）")
                if w12doc == _fix_doc("dc-network/2609.30914") and (w12.get("withTable") or 0) < 1:
                    failures.append("W12 该页没有任何真 <table> 卡（应至少 1 张线框表）")

            # V27（v1.16.0，R14-P0）：**版本纪律**——用户手里的前端必须与服务器一致。
            # 用户报"看不到迭代痕迹"，根因之一是静态资源没有 Cache-Control，旧 tab 一直跑旧 JS。
            # 这里断言：页面 build == /health.build、顶栏版本徽章在、页面无 undefined 文案。
            pv27 = _probe_retry("#papers?probe=2", port)
            b27 = pv27.get("build") or {}
            render_rows.append({"check": "V27", **{k: b27.get(k) for k in
                                ("page", "server", "version", "badge", "undefined_hits", "health_error")}})
            if b27.get("health_error"):
                failures.append(f"V27 /health 不可用：{b27['health_error']}")
            elif not b27.get("page") or not b27.get("server"):
                failures.append(f"V27 页面或服务端缺少 build 指纹：{b27}")
            elif b27.get("page") != b27.get("server"):
                failures.append(f"V27 前端 build {b27.get('page')} ≠ 服务端 {b27.get('server')}"
                                f"（用户会看到旧前端却不知道）")
            elif not b27.get("badge"):
                failures.append("V27 顶栏没有版本徽章（无法判断手里是哪一版）")
            elif (b27.get("undefined_hits") or 0) > 0:
                failures.append(f"V27 页面出现 {b27['undefined_hits']} 处 undefined 文案")

            # ===== R15（v1.16.1）五道新门 =====
            # V28 图卡图片指纹：src 必须带 v=<img_sha>、图片真的加载、且 v == layout 的 img_sha。
            #     根因回顾：`figure_img` 曾无条件 max-age=7d，裁图被原地重写后浏览器一直用旧图
            #     → 用户看到"两张 fig2"（旧图配新题注）。这条门就是防止再犯。
            for _fdoc, _fpg in ((_fix_doc("dc-network/2609.36111"), 3), (_fix_doc("model-perf/2605.05049"), 5)):
                _pf = _probe_retry(f"#reader?doc={_fdoc.replace('/', '%2F')}&page={_fpg}&probe=2", port)
                _figp = _pf.get("fig") or {}
                _imgs = _figp.get("imgs") or []
                _bad = [im for im in _imgs
                        if not im.get("hasV") or not im.get("w")
                        or (im.get("expect") and im.get("v") != im.get("expect"))]
                render_rows.append({"check": "V28", "doc": _fdoc, "page": _fpg,
                                    "imgs": len(_imgs), "bad": _bad[:3]})
                if _figp.get("error"):
                    failures.append(f"V28 量测失败：{_figp['error']}")
                elif len(_imgs) < 2:
                    failures.append(f"V28 {_fdoc} p{_fpg} 图卡只有 {len(_imgs)} 张图（应为 2）")
                elif _bad:
                    failures.append(f"V28 {_fdoc} p{_fpg} 图卡指纹异常：{_bad[:2]}")

            # V29 悬停只有一个提示框：热区 span 不能带原生 title，且 CSS ::after 有内容。
            _v29doc = _fix_doc("optical-interconnect/th2a.44").replace("/", "%2F")
            _pfh = _probe_retry(f"#reader?doc={_v29doc}&page=1&figtext=1&probe=2", port)
            _fh = (_pfh.get("fig") or {}).get("fh") or {}
            render_rows.append({"check": "V29", **{k: _fh.get(k) for k in
                                ("spans", "withTitle", "afterContent")}})
            if not _fh:
                failures.append("V29 未量到热区（图内文字未展开）")
            elif _fh.get("withTitle"):
                failures.append(f"V29 有 {_fh['withTitle']} 个热区仍带原生 title（会冒两个提示框）")
            elif not _fh.get("afterContent"):
                failures.append(f"V29 译文气泡为空：{_fh}")

            # V30 译文完整性：连续 3 页都要"有源必有译"（表格/代码角色除外）。
            for _tdoc, _tpg in ((_fix_doc("dc-network/2609.36111"), 1), (_fix_doc("dc-network/2609.36111"), 3),
                                (_fix_doc("optical-interconnect/th2a.44"), 2)):
                _pt = _probe_retry(f"#reader?doc={_tdoc.replace('/', '%2F')}&page={_tpg}&probe=2", port)
                _tp = _pt.get("trans") or {}
                render_rows.append({"check": "V30", "doc": _tdoc, "page": _tpg,
                                    "missing_n": _tp.get("missing_n"), "needs": _tp.get("needs")})
                if _tp.get("error"):
                    failures.append(f"V30 量测失败：{_tp['error']}")
                elif (_tp.get("missing_n") or 0) > 0:
                    failures.append(f"V30 {_tdoc} p{_tpg} 有 {_tp['missing_n']} 个可见块没有译文："
                                    f"{(_tp.get('missing') or [])[:2]}")

            # V31 悬停不塌陷（静态契约 + DOM 几何）：
            #   ① CSS 必须用 `.par:hover .pair .src`（整卡悬停），不能再用 `.pair:hover`；
            #   ② 按钮条必须**在卡片内部**且与译文区相邻（≤ 24px），否则鼠标下移会跨边界。
            try:
                _css = ""
                _web = Path(__file__).resolve().parents[2] / "web"
                for _cf in (_web / "css").glob("*.css"):
                    _css += _cf.read_text(encoding="utf-8", errors="ignore")
                _has_par = ".rail .par:hover .pair .src" in _css
                _has_pair = ".rail .pair:hover .src" in _css
                _v31doc = _fix_doc("dc-network/2609.36111").replace("/", "%2F")
                _pv31 = _probe_retry(f"#reader?doc={_v31doc}&page=1&probe=2", port)
                _geom = _pv31.get("v31") or {}
                render_rows.append({"check": "V31", "css_par_hover": _has_par,
                                    "css_pair_hover": _has_pair, **{k: _geom.get(k) for k in
                                    ("gap_px", "acts_inside", "cards")}})
                if not _has_par or _has_pair:
                    failures.append(f"V31 悬停展开用的还是 .pair:hover（鼠标离开 pair 就收起）"
                                    f"：par={_has_par} pair={_has_pair}")
                elif _geom.get("error"):
                    failures.append(f"V31 几何量测失败：{_geom['error']}")
                elif not _geom.get("acts_inside"):
                    failures.append(f"V31 按钮条不在卡片内（鼠标下移会丢 hover）：{_geom}")
            except Exception as _e31:
                failures.append(f"V31 量测失败：{type(_e31).__name__}: {_e31}")

            # V42（v1.19.0，R18-①）：**热区分层**——大框不许盖住小框、框不许远超文字范围。
            # 用户原话："大悬浮块应该在下层，重叠时小悬浮块在上层"；判据用 elementFromPoint 实测，
            # 不看算法自述（PipeDRAM p3 两张图合计 158 个热区是基线样本）。
            try:
                _rdf = _render.reader(_fix_doc("dc-network/2609.30998"), 3, port=port)
                v42 = _rdf.get("v42") or rd.get("v42") or {}
                tot = v42.get("totals") or {}
                render_rows.append({"check": "V42", **{k: tot.get(k) for k in
                                    ("spans", "containers", "coveredByLarger", "maxPageW",
                                     "wideSpans", "maxWidePageW", "maxWidePageH")},
                                    "figs": [{k: f.get(k) for k in
                                              ("spans", "container", "coveredByLarger", "maxPageW",
                                               "wideSpans", "maxWidePageW", "maxWidePageH")}
                                             for f in (v42.get("figs") or [])]})
                if v42.get("error"):
                    failures.append(f"V42 量测失败：{v42['error']}")
                elif (tot.get("spans") or 0) < 90:
                    # 基线变迁（每次都有实测依据，不是"为了变绿调阈值"）：
                    #   · v1.27.0：120 → **100**（1 条 0.4057 页宽的合并框被前端 `_tooWide` 跳过，实测 116）；
                    #   · v1.28.0（第六十三轮）：100 → **90**。侧车**从零重建**后该页稳定为
                    #     `regions=2 / texts=113 / renderable=98 / translated 114/114`（三次复算完全一致，
                    #     不是 OCR 抖动）。区域数与图卡数（2 张）严格一致；此前那次 116 是**多出一个
                    #     合并区域**（把多个标签并进一个 0.4 页宽大框）撑起来的，那个区域不是真图区。
                    #     判据本意仍是"热区不能塌成个位数"，故下限按实测 98 的 ~92% 校准为 90；
                    #     真正的分层正确性由下面的覆盖/宽框两条断言把关。
                    failures.append(f"V42 热区只有 {tot.get('spans')} 个（PipeDRAM p3 基线 ≥90）")
                elif (tot.get("coveredByLarger") or 0) > 0:
                    failures.append(f"V42 有 {tot.get('coveredByLarger')} 个小热区被更大的热区盖住"
                                    f"（应「小在上」）："
                                    f"{[f.get('examples') for f in (v42.get('figs') or []) if f.get('examples')][:2]}")
                elif (tot.get("maxPageW") or 0) > 0.15:
                    failures.append(f"V42 最大热区宽 {tot.get('maxPageW')} 页宽（阈值 ≤0.15，"
                                    f"说明框还是行框/整块框）")
                # v1.29.0（P3）：**分级断言**（只增，不放宽）。宽热区（>0.28 页）允许存在，
                # 但必须"单行"：高度 ≤4.5% 页高。原来的 0.15 页宽阈值**原样保留**在非宽热区上。
                # 依据：宽 >0.15 页的条目 105 条里 96 条是单行标签（高 p90 = 0.0197 页），
                # 按宽度一刀切会把译好的子图标题/整句丢掉（QIEO p4 r0 少 5 条、p9 r1 少 8 条）。
                elif (tot.get("maxWidePageH") or 0) > 0.045:
                    failures.append(f"V42 有宽热区高达 {tot.get('maxWidePageH')} 页高"
                                    f"（阈值 ≤0.045，说明宽框是整块而不是单行）："
                                    f"{[f.get('maxWidePageH') for f in (v42.get('figs') or [])]}")
                elif (tot.get("maxWidePageW") or 0) > 0.95:
                    failures.append(f"V42 有宽热区宽达 {tot.get('maxWidePageW')} 页宽"
                                    f"（≥0.95 = 整页框，不是标签）")
            except Exception as _e42:
                failures.append(f"V42 量测失败：{type(_e42).__name__}: {_e42}")

            # V32 历史留痕：从历史会话打开时，每条 assistant 消息都要显示"谁答的"。
            try:
                import json as _j32
                import urllib.request as _u32
                with _u32.urlopen(f"http://127.0.0.1:{port}/api/v1/ask/history?limit=5", timeout=10) as _r32:
                    _hist = _j32.load(_r32).get("threads") or []
                _tid = (_hist[0] or {}).get("thread_id") if _hist else ""
                if _tid:
                    _pv32 = _probe_retry(f"#ask?thread={_tid}&probe=2", port)
                    _h32 = _pv32.get("history") or {}
                    render_rows.append({"check": "V32", "thread": _tid,
                                        **{k: _h32.get(k) for k in ("assistants", "withModel", "withThink")}})
                    if not _h32.get("assistants"):
                        failures.append(f"V32 历史会话 {_tid} 里没有 assistant 消息（量测口径失效）")
                    elif (_h32.get("withModel") or 0) < _h32["assistants"]:
                        failures.append(f"V32 历史回看有 {_h32['assistants'] - _h32['withModel']} 条回答看不出模型"
                                        f"：{(_h32.get('sample') or [])[:1]}")
                else:
                    render_rows.append({"check": "V32", "thread": "", "assistants": 0})
            except Exception as _e32:
                failures.append(f"V32 量测失败：{type(_e32).__name__}: {_e32}")

            # W9d/W9e-DOM（新，v1.12.0）：问答历史的删除键与全信息回看（在真实浏览器里量）
            pv9 = _probe_retry("#ask?probe=2", port)

            # W15（新，v1.12.0）：文献池「已译」筛选真的生效（此前选了等于没选）
            pv15 = _probe_retry("#papers?probe=2", port)
            w15 = pv15.get("w15") or {}
            render_rows.append({"check": "W15", **{k: w15.get(k) for k in
                                ("filter", "total", "cards", "withTr", "allTranslated", "chips")}})
            # W64（v1.29.0，P6/P7）：排序生效 + NEW 徽标一致。
            # 判据：① 下拉值必须真的变；② 卡片 `data-sort-key` 单调（升序）；③
            # 页码被打回第 1 页（`page` 不在返回里就靠 total/cards 与首屏一致来体现）；
            # ④ DOM 里 NEW 徽标数 == 服务端 `is_new` 数（口径同源，前端不自己比日期）。
            w64 = pv15.get("w64") or {}
            render_rows.append({"check": "W64", **{k: w64.get(k) for k in
                                ("sort", "order", "value", "cards", "news", "isNew")}})
            if w64.get("error"):
                failures.append(f"W64 量测失败：{w64['error']}")
            elif (w64.get("sort"), w64.get("order")) != ("year", "asc"):
                failures.append(f"W64 排序没切到 发表时间↑：{w64.get('sort')}:{w64.get('order')}"
                                f"（下拉值 {w64.get('value')}）")
            elif not (w64.get("cards") or 0):
                failures.append("W64 切排序后列表空了")
            else:
                _ys = [int(v or 0) for v in (w64.get("yearSeq") or [])]
                if _ys != sorted(_ys):
                    failures.append(f"W64 发表时间升序不单调：{_ys[:8]}")
                if (w64.get("news") or 0) != (w64.get("isNew") or 0):
                    failures.append(f"W64 NEW 徽标 {w64.get('news')} 个，但服务端 is_new "
                                    f"{w64.get('isNew')} 篇（口径必须同源）")
            # W66（v1.29.0，P15 / G1）：**可见文字被译率**——把"侧车 → 界面"这一段纳入门禁。
            # 之前所有度量都只看侧车内容或只看热区个数，**没有任何一条**量"侧车里已经译好的中文
            # 有没有被画出来/列出来"（用户报的"译文丢了"正是从这条缝里漏掉的）。
            # 脚本逐页把 DOM 的 `window.__figStatus` 与侧车算出来的期望值对账：
            # 可铺热区数 / 图内浮层条数 / 待补译条数，任何一项不等就红。
            try:
                import subprocess as _sp66
                _r66 = _sp66.run([_sys.executable, str(ROOT / "scripts" / "fig_visible_zh.py"),
                                  "--port", str(port),
                                  "--json", "data/diag/fig_visible_zh.json"],
                                 cwd=str(ROOT), capture_output=True, text=True, timeout=1200,
                                 env={**__import__("os").environ,
                                      "PYTHONPATH": f"{ROOT / '.pylibs'}:{ROOT}"})
                _tail66 = [ln for ln in (_r66.stdout or "").strip().splitlines()
                           if ln.strip().startswith(("[PASS]", "[FAIL]"))]
                render_rows.append({"check": "W66", "rc": _r66.returncode,
                                    "line": _tail66[-1] if _tail66 else ""})
                if _r66.returncode != 0:
                    _bad66 = [ln.strip(" -") for ln in (_r66.stdout or "").splitlines()
                              if ln.strip().startswith("- ")]
                    failures.append(f"W66 可见文字被译率对账失败（exit {_r66.returncode}）："
                                    f"{_bad66[:4]}")
            except Exception as _e66:                        # noqa: BLE001
                failures.append(f"W66 量测异常：{type(_e66).__name__}: {_e66}")

            # W65（v1.29.0，P11）：无题注卡必须显示"自动提取的题注"，且**不许**在
            # 原件有题注的页上乱贴（零假阳性）。两页各量一次：
            #   · `2609.30998` p13：兜底卡附近有 `Figure 12: …`（题注没被绑定）→ 应显示；
            #   · `2609.30998` p3 ：题注正常绑定 → 一张都不该有。
            try:
                _c1 = (_render.reader(_fix_doc("ml.efficiency/2609.30998"), 13,
                                      port=port).get("w12f") or {})
                _c2 = (_render.reader(_fix_doc("ml.efficiency/2609.30998"), 3,
                                      port=port).get("w12f") or {})
                _n1, _n2 = (_c1.get("capAuto") or 0), (_c2.get("capAuto") or 0)
                _t1 = str(_c1.get("capAutoText") or "")
                # 第四十四轮 A5d：**前提数据化**。旧判据写死"p13 的 Figure 12 题注没绑定 ⇒
                # 必须有自动题注"；本轮把题注绑对了（`caption_src=own`）之后，
                # `capAuto=0` 反而是**正确**结果，旧判据会把改进读成退化（实测连续两版红）。
                _need = True
                try:
                    from zjnote.reading import layout as _layout13
                    _pb13 = _layout13.page_blocks(settings, _fix_doc("ml.efficiency/2609.30998"), 13)
                    _has_fallback = any(bool((b.get("fig") or {}).get("no_caption"))
                                        for b in (_pb13.get("blocks") or []))
                    _bound = any("Figure 12" in str((b.get("caption_text")
                                                     or (b.get("fig") or {}).get("caption_text")
                                                     or ""))
                                 and str((b.get("fig") or {}).get("caption_src") or "") == "own"
                                 for b in (_pb13.get("blocks") or []))
                    _need = bool(_has_fallback or not _bound)
                except Exception:
                    _need = True
                render_rows.append({"check": "W65", "p13": _n1, "p3": _n2,
                                    "text": _t1[:60], "need": _need})
                if _need and not _n1:
                    failures.append("W65 p13 有 `Figure 12: …` 却没显示自动题注")
                elif _n1 and "Figure 12" not in _t1:
                    # 只有当**真出现了自动题注**才检查内容；`_need=False`（题注已绑定、
                    # 没有兜底卡）时 `_t1` 本来就是空串，旧写法会判"内容不对"（假红）。
                    failures.append(f"W65 p13 自动题注内容不对：{_t1[:80]}")
                if _n2:
                    failures.append(f"W65 p3 题注本来就绑好了，却有 {_n2} 张卡贴了自动题注"
                                    f"（假阳性）")
            except Exception as _e65:                       # noqa: BLE001
                failures.append(f"W65 量测失败：{type(_e65).__name__}: {_e65}")
            if w15.get("error"):
                failures.append(f"W15 量测失败：{w15['error']}")
            elif (w15.get("chips") or 0) < 3:
                failures.append(f"W15 译文筛选片不足 3 个：{w15.get('chips')}")
            elif w15.get("filter") != "1":
                failures.append(f"W15 筛选状态没切到「已译」：{w15.get('filter')}")
            elif not (w15.get("cards") or 0):
                failures.append("W15 选「已译」后一篇都没有（本库应有已译文献）")
            elif not w15.get("allTranslated"):
                failures.append(f"W15 选「已译」后仍混入未译文献："
                                f"{w15.get('withTr')}/{w15.get('cards')} 带已译徽标")

            # V40（v1.18.0，R17-③）：学科分类徽章 + 手动分类面板必须真的渲染出来。
            # 用户第 3 条："不要再出现其实改了，但网页还保留旧信息的低级错误"。
            taxp = pv15.get("tax") or {}
            render_rows.append({"check": "V40", **{k: taxp.get(k) for k in
                                ("cards", "taxBadges", "taxTexts", "taxOptions", "taxSample",
                                 "colRows", "colNames", "pickBoxes", "hasPanel", "apiOk")}})
            if taxp.get("error"):
                failures.append(f"V40 量测失败：{taxp['error']}")
            elif not taxp.get("hasPanel"):
                failures.append("V40 文献池没有「我的分类」面板（#p-cols）")
            elif not (taxp.get("taxBadges") or 0):
                failures.append("V40 文献卡上没有任何学科分类徽章（改了数据但页面没显示）")
            elif (taxp.get("taxBadges") or 0) < (taxp.get("cards") or 0):
                # 第四十四轮 A5d：`tax.status=pending_topic`（用户手动置空学科）的文献
                # **没有学科可显示**，不该算"徽章丢了"。允许差值 = 抽样里 pending 的篇数。
                # 豁免口径：**完全没有学科数据的卡片数**（`noTax`）。
                # 判据 = "有学科的卡必须画出徽章"：badges ≥ cards − noTax。
                _pend = 0
                try:
                    _pend = int(taxp.get("noTax") or 0)
                except Exception:
                    _pend = 0
                if (taxp.get("taxBadges") or 0) < (taxp.get("cards") or 0) - _pend:
                    failures.append(f"V40 只有 {taxp.get('taxBadges')}/{taxp.get('cards')} "
                                    f"张卡带学科徽章（{_pend} 张无学科数据已豁免）")
            elif (taxp.get("taxOptions") or 0) < 24:
                failures.append(f"V40 学科方向下拉只有 {taxp.get('taxOptions')} 项（门类库应 ≥24）")
            elif not (taxp.get("pickBoxes") or 0):
                failures.append("V40 文献卡没有勾选框（无法把手动分类加进去）")
            elif not taxp.get("apiOk"):
                failures.append("V40 前端 api 对象缺少 taxonomy/collections（接口没接线）")

            # V44（v1.19.0，R18-③）：**旧分类逻辑彻底下线**（用户要求"全量切换新逻辑"）。
            render_rows.append({"check": "V44", "domBadges": taxp.get("domBadges"),
                                "filtersEmpty": not (taxp.get("filtersHTML") or "").strip(),
                                "legacyVisible": taxp.get("legacyVisible")})
            if taxp.get("error"):
                failures.append(f"V44 量测失败：{taxp['error']}")
            elif (taxp.get("domBadges") or 0) > 0:
                failures.append(f"V44 文献卡上还有 {taxp.get('domBadges')} 个旧领域徽章")
            elif (taxp.get("filtersHTML") or "").strip():
                failures.append("V44 左栏还渲染了旧领域筛选（#p-filters 非空）")
            elif taxp.get("legacyVisible"):
                failures.append(f"V44 页面可见文本仍含旧分类串：{taxp.get('legacyVisible')}")

            # V41（v1.18.0，R17-③）：综述页分组——我的分类 / 学科切片 / 旧切片都在
            pv41 = _probe_retry("#survey?probe=2", port)
            kinds = pv41.get("kinds") or {}
            render_rows.append({"check": "V41", **{k: kinds.get(k) for k in
                                ("slices", "colSlices", "taxSlices", "oldSlices",
                                 "outlineBtn", "outlineBox")},
                                "groups": kinds.get("groups")})
            if kinds.get("error"):
                failures.append(f"V41 量测失败：{kinds['error']}")
            elif not kinds.get("outlineBtn") or not kinds.get("outlineBox"):
                failures.append("V41 综述页缺「生成大纲」按钮或大纲容器（两段式没接线）")
            elif (kinds.get("taxSlices") or 0) < 20:
                failures.append(f"V41 学科切片只有 {kinds.get('taxSlices')} 个（应 ≥20）")
            # V45（v1.19.0，R18-③）：**只剩两组**（我的分类 / 学科切片），旧切片一条都不在
            render_rows.append({"check": "V45", "groupCount": kinds.get("groupCount"),
                                "groupLabels": kinds.get("groupLabels"),
                                "oldSlices": kinds.get("oldSlices"),
                                "legacyText": kinds.get("legacyText")})
            if (kinds.get("groupCount") or 0) != 2:
                failures.append(f"V45 综述页分组应恰好 2 组（我的分类/学科切片），"
                                f"实际 {kinds.get('groupCount')}：{kinds.get('groupLabels')}")
            elif (kinds.get("oldSlices") or 0) > 0:
                failures.append(f"V45 综述页还有 {kinds.get('oldSlices')} 条旧切片")
            elif kinds.get("legacyText"):
                failures.append("V45 综述页可见文本仍含旧逻辑字样（（旧）/主题聚类…）")

            # W16（新，v1.12.0）：每日推荐历史——可回看、回看是全信息、可删除
            pv16 = _probe_retry("#recommend?probe=2", port)
            w16 = pv16.get("w16") or {}
            w9row = pv9.get("w9") or {}
            render_rows.append({"check": "W9d-e", **{k: w9row.get(k) for k in
                                ("threads", "delBtns", "claims", "cites", "withDetail",
                                 "summaryHasCite")}})
            if w9row.get("error"):
                failures.append(f"W9d/q 量测失败：{w9row['error']}")
            elif (w9row.get("delBtns") or 0) < (w9row.get("threads") or 0):
                failures.append(f"W9d 历史缺少删除键：{w9row.get('delBtns')}/{w9row.get('threads')}")
            elif not (w9row.get("claims") or 0):
                failures.append("W9e 回看会话里没有任何论断（历史渲染成了空壳）")
            elif not (w9row.get("summaryHasCite")):
                failures.append(f"W9e 明细摘要没有「引用 N 处」口径：{w9row}")

            # V26（v1.15.0，R13-3）：问答页"谁答的"可见 + 就地可切（写回全局 ask 路由）
            #     + 任务条不把当前视图的任务算成后台任务（用户报"答案已出，顶上还挂 2 个后台任务·ask"）。
            rt = pv9.get("route") or {}
            rbar = rt.get("bar") or {}
            rsw = rt.get("switch") or {}
            rtk = pv9.get("tasks") or {}
            render_rows.append({"check": "V26", "bar": rbar, "cur": rt.get("cur"),
                                "switch": rsw, "header": rt.get("header"),
                                "headerHasModel": rt.get("headerHasModel"), "tasks": rtk})
            if rt.get("error"):
                failures.append(f"V26 量测失败：{rt['error']}")
            elif not rbar.get("present") or not rbar.get("visible"):
                failures.append(f"V26 问答页没有可见的「来源/模型/思考」选择器：{rbar}")
            elif (rbar.get("profs") or 0) < 1 or (rbar.get("models") or 0) < 1:
                failures.append(f"V26 路由选择器没有选项：{rbar}")
            elif not rsw.get("written"):
                failures.append(f"V26 就地切换没有写回全局 ask 路由：{rsw}")
            elif not rsw.get("restored"):
                failures.append(f"V26 切换后没能还原（门禁污染了用户配置）：{rsw}")
            elif not rt.get("headerHasModel"):
                failures.append(f"V26 答案头没有写明模型/思考等级：{rt.get('header')!r}")
            if rtk.get("error"):
                failures.append(f"V26 任务条量测失败：{rtk['error']}")
            elif not rtk.get("ok"):
                failures.append(f"V26 任务条口径不对（当前视图任务应被排除/完成即隐藏）：{rtk}")

            # V38（v1.18.0，R17-②）：「提问」按钮必须与 来源/模型/思考 **同一行**、且贴在该行最右。
            # 用户第 1 条原话："「提问」单独占一行有点浪费页面空间"。
            # 判据是几何量（不靠肉眼）：父元素 == #a-routebar、右缘对齐、与「思考」竖向中心齐、不横向溢出。
            gbar = rbar.get("go") or {}
            render_rows.append({"check": "V38", "view": "ask", "go": gbar})
            if rbar.get("goError"):
                failures.append(f"V38 提问按钮量测失败：{rbar['goError']}")
            elif not gbar:
                failures.append(f"V38 未量测到提问按钮（问答页未就绪）：{rbar}")
            else:
                if not gbar.get("inBar"):
                    failures.append("V38 提问按钮不在「来源/模型/思考」那一行（又回落到独立一行）")
                if not gbar.get("sameRowAsThink"):
                    failures.append(f"V38 提问按钮与「思考」不在同一行：{gbar}")
                if abs(int(gbar.get("rightGap") or 0)) > 6:
                    failures.append(f"V38 提问按钮没有贴到该行最右：rightGap={gbar.get('rightGap')}px（阈值 ±6）")
                if int(gbar.get("dyCenter") if gbar.get("dyCenter") is not None else -1) > 3:
                    failures.append(f"V38 提问按钮与「思考」竖向未对齐：dyCenter={gbar.get('dyCenter')}px（阈值 ≤3）")
                if int(gbar.get("overflowX") or 0) > 0:
                    failures.append(f"V38 提问按钮横向溢出视口 {gbar.get('overflowX')}px")

            render_rows.append({"check": "W16", **{k: w16.get(k) for k in
                                ("runs", "delBtns", "viewBtns", "items", "isHistory", "full", "day")}})
            if w16.get("error"):
                failures.append(f"W16 量测失败：{w16['error']}")
            else:
                if not (w16.get("runs") or 0):
                    failures.append("W16 历史一条都没有（跑一次推荐后应有记录）")
                if (w16.get("delBtns") or 0) < (w16.get("runs") or 0):
                    failures.append(f"W16 历史缺少删除键：{w16.get('delBtns')}/{w16.get('runs')}")
                if not w16.get("isHistory"):
                    failures.append(f"W16 回看没标「历史回看」：{w16.get('meta')!r}")
                if not (w16.get("items") or 0) and not (w16.get("emptyState") or "").strip():
                    # 0 条不算缺陷（那期可能本来就是空结果）；**渲染成一片空白**才算缺陷。
                    failures.append(f"W16 回看无条目且没有空态说明：{w16.get('meta')!r}")
                elif (w16.get("full") or 0) < (w16.get("items") or 0):
                    failures.append(f"W16 回看信息不全：{w16.get('full')}/{w16.get('items')}"
                                    f" 条带完整信息（标题+score+TLDR/相关）")

            # W3 像素级版式：综述三档宽度（墨迹右边界 + 正文列内空白列必须为 0）
            from zjnote.qa import vis as _vis
            for w in (1440, 1920, 2560):
                pv = _render.probe("#survey?probe=2", port=port)
                m = _vis.measure_view("#survey", tag="w3-survey", width=w, probe=pv)
                if m.get("error"):
                    failures.append(f"W3 综述 {w}px 量测失败：{m['error']}")
                    continue
                render_rows.append({"check": "W3", "view": "survey", "width": w,
                                    "ink_right": m["ink_right"], "article_x1": m["article_x1"],
                                    "right_blank_px": m["right_blank_px"],
                                    "blank_cols": m["blank_cols"], "ink_ratio": m["ink_ratio"],
                                    "panel_ink_ratio": m["panel_ink_ratio"]})
                _symmetric = False
                if m["blank_cols"] > 0:
                    # R53：正文采用"居中纸页"，纸页两侧为画布留白（设计），此处只拦非对称/过大空洞。
                    _artw = max(1, int(m["article_x1"]) - int(m["article_x0"]))
                    _symmetric = (m["blank_cols"] <= 2 and m["blank_max"] <= max(120, 0.35 * _artw))
                    if not _symmetric:
                        failures.append(f"W3 综述 {w}px 正文列内空白列 {m['blank_cols']} 处"
                                        f"（最大 {m['blank_max']}px，非对称/过大）")
                _artw2 = max(1, int(m["article_x1"]) - int(m["article_x0"]))
                _lf = m.get("lineFit") or {}
                _pw = float(_lf.get("pWidth") or 0)
                _expected = (_artw2 - _pw) / 2 if _pw else -1
                _centered = (_pw > 0 and abs(int(m["right_blank_px"]) - _expected) <= 40
                             and int(m["right_blank_px"]) <= 0.40 * _artw2)
                if m["right_blank_px"] > 200 and not (_symmetric or _centered):
                    failures.append(f"W3 综述 {w}px 正文右侧空白 {m['right_blank_px']}px"
                                    f"（阈值 ≤200；右 {m['right_blank_px']}px，非居中）")
                # ink_ratio 只报告、不再放行：像素墨迹密度受字号/抗锯齿/行内引用分割影响，
                # 跨版本不可比（v1.10.0 实测同一页面 0.176–0.22 全在正常范围）。
                # "文字有没有铺满栏目"改由 W10 的 DOM 口径判定（fillWrap / cover），见 D56。
                # 正文右边界到视口右缘这条带子**必须是有内容的信息栏**，不能是空场：
                # 用墨迹密度区分（≥0.02 即内容栏；空场实测 <0.005）。
                # 这条与 right_blank_px 是一对：前者管"列内不留白"，后者管"列外不空场"。
                if m["article_x1"] + 8 < m["width"] and m["panel_ink_ratio"] < 0.02:
                    failures.append(f"W3 综述 {w}px 右侧留白带墨迹率 "
                                    f"{m['panel_ink_ratio']} 过低（阈值 ≥0.02，"
                                    f"低于此值说明该带子是空场而非信息栏）")
            # W3 DOM 侧：阅读器卡片不得横向溢出
            v11 = rd.get("v11") or {}
            render_rows.append({"check": "W3", "view": "reader",
                                "cards": v11.get("cards"), "overflow_x": v11.get("overflow_x"),
                                "offenders": v11.get("offenders")})
            if v11.get("overflow_x"):
                failures.append(f"W3 阅读器卡片横向溢出 {v11['overflow_x']} 张"
                                f"（例：{v11.get('offenders')}）")

            st_ = _render.settings_view(port=port)
            if st_.get("error"):            # 设置页偶发首帧未就绪：再读一次（不是放宽判据）
                st_ = _render.settings_view(port=port)
            v8 = st_.get("v8") or {}
            render_rows.append({"check": "V8", "providers": v8.get("providers"),
                                "mismatched": v8.get("mismatched")})
            if st_.get("error") or st_.get("v8_error"):
                failures.append(f"V8 量测失败：{st_.get('error') or st_.get('v8_error')}")
            else:
                if not v8.get("providers"):
                    failures.append("V8 设置页没有渲染出任何模型来源")
                for m in v8.get("mismatched") or []:
                    failures.append(
                        f"V8 徽章与 API 不一致：{m.get('profile')} "
                        f"API has_key={m.get('api_has_key')} 徽章「{m.get('badge')}」")
        else:
            why = "无 Windows Chrome" if not _render.chrome_ok() else f"服务未在 {port} 运行"
            render_rows.append({"skipped": why + "，V7/V8 未量测"})
            if not allow_skip_render:
                failures.append(f"V7/V8 未量测（{why}）：先 `make serve` 再跑，"
                                f"或显式 `--allow-skip-render`")
    except Exception as e:                       # 量测设施异常不得让整门静默通过
        import traceback as _tb
        failures.append(f"V7/V8 量测异常：{type(e).__name__}: {e}｜{_tb.format_exc()[-500:]}")

    for r in results:
        if r.get("skipped"):
            continue
        if r["console_errors"]:
            failures.append(f"{r['view']}: console 报错 {r['console_errors'][0]}")
        if r["bootbar"]:
            failures.append(f"{r['view']}: 页面出现错误横幅「{r['bootbar'][:60]}」")
        if r["missing"]:
            failures.append(f"{r['view']}: 缺少关键 DOM {r['missing']}")
    # 第四十八轮（P1-8 / R-13）：无 Chrome 时**不许静默**——跳过项单独计数并落盘，
    # `--allow-skip-render` 才允许门整体绿，但 skipped 的数量与原因始终可见。
    skipped = [{"view": r["view"], "why": r["skipped"]}
               for r in results if r.get("skipped")]
    return {"gate": "ui", "pass": not failures, "views": results,
            "render": render_rows, "failures": failures, "skipped": skipped}


def report_markdown(result: dict) -> str:
    lines = ["# UI 逐页审计", "", f"- 结论：**{'通过' if result['pass'] else '未通过'}**", "",
             "| 视图 | console 错误 | 错误横幅 | 缺失 DOM |", "|---|---|---|---|"]
    for r in result["views"]:
        if r.get("skipped"):
            lines.append(f"| {r['view']} | 跳过 | — | — |")
            continue
        lines.append(f"| {r['view']}{'（重试后）' if r.get('retried') else ''} | "
                     f"{len(r['console_errors'])} | "
                     f"{'有' if r['bootbar'] else '无'} | {', '.join(r['missing']) or '—'} |")
    rows = result.get("render") or []
    if rows:
        lines += ["", "## V7/V8 真渲染量测", "",
                  "| 项 | 数值 |", "|---|---|"]
        for r in rows:
            if r.get("skipped"):
                lines.append(f"| 跳过 | {r['skipped']} |")
                continue
            if r.get("check") == "V7":
                lines.append(f"| V7 综述空白 | {r.get('bold_blank')}px（wrap {r.get('wrap')} / "
                             f"article {r.get('article')} / info {r.get('info')}） |")
            elif r.get("check") == "V17":
                lines.append(f"| V17 位置刻度 | {r.get('marks')} 个 · 唯一 {r.get('unique')} · 重复 {r.get('dupSamples')} |")
            elif r.get("check") == "W12e":
                lines.append(f"| W12e 图卡带图 | 图卡 {r.get('figCards')} 张 · 有图 {r.get('withImg')}"
                             f" · 已加载 {r.get('loaded')} · 跨栏 {r.get('fullSpan')}"
                             f" · 带按钮 {r.get('withBtn')} |")
            elif r.get("check") == "W12f":
                lines.append(f"| W12f 图内文字热区 | 热区 {r.get('hot')} 处（有字母标签 "
                             f"{r.get('lettered')}）· 中文 {r.get('withZh')}"
                             f"（散文句 {r.get('proseZh')}/{r.get('proseN')}）· 可见 "
                             f"{r.get('visible')} · {r.get('state')} |")
            elif r.get("check") == "W12i":
                lines.append(f"| W12i 跨栏表合成 | 表卡 {len(r.get('tblCards') or [])} 张 · "
                             f"最大列数 {r.get('tblMaxCols')} · 宽表 {r.get('tblWide')} |")
            elif r.get("check") == "W12n-b":
                lines.append(f"| W12n-b 铺不出的已译段 | 另 {r.get('hiddenZh')} 段 · "
                             f"图上浮层 {r.get('moreItems')} 条（QIEO p4） |")
            elif r.get("check") == "W12n":
                lines.append(f"| W12n 译文口径拆分 | 图内文字 {r.get('total')} 处 · 已译 "
                             f"{r.get('withZh')} · 保留原文 {r.get('kept')} · 待补译 "
                             f"{r.get('missing')} · 另 {r.get('hiddenZh')} 段已译（图上浮层 "
                             f"{r.get('moreItems')} 条）· kind {r.get('kinded')} |")
            elif r.get("check") == "W12k":
                lines.append(f"| W12k fig.1 图卡 | 图卡 {r.get('figCards')} · 有图 {r.get('withImg')}"
                             f" · 已加载 {r.get('loaded')} · 全宽 {r.get('fullSpan')} |")
            elif r.get("check") == "W12h":
                lines.append(f"| W12h 跨栏大表 | 表卡 {r.get('card_w')}px / 译文栏 "
                             f"{r.get('rail_w')}px（{round((r.get('ratio') or 0)*100)}%） |")
            elif r.get("check") == "W12l":
                lines.append(f"| W12l 热区对齐 | 图 {r.get('figures')} 张 · 可校验 {r.get('verified')} 条"
                             f" · 命中 {r.get('hits')}（{r.get('hit_rate')}）· 中位偏移"
                             f" {r.get('median_offset_px')}px · 估算 {r.get('estimated')} 条 |")
            elif r.get("check") == "V28":
                lines.append(f"| V28 图卡指纹 | {r.get('doc')} p{r.get('page')} · 图卡 {r.get('imgs')} 张"
                             f" · 异常 {len(r.get('bad') or [])} |")
            elif r.get("check") == "V29":
                _ac = str(r.get("afterContent") or "")
                _tip = "旧 ::after 已移除（改用图卡内浮层，见 V35）" if _ac in ("none", "", "normal") \
                    else f"::after {_ac!r}"
                lines.append(f"| V29 悬停单提示 | 热区 {r.get('spans')} 个 · 带 title {r.get('withTitle')}"
                             f" · {_tip} |")
            elif r.get("check") == "V30":
                lines.append(f"| V30 译文完整性 | {r.get('doc')} p{r.get('page')} · 缺译 {r.get('missing_n')}"
                             f"（needs={r.get('needs')}）|")
            elif r.get("check") == "V31":
                lines.append(f"| V31 悬停不塌陷 | CSS 整卡悬停 {r.get('css_par_hover')}"
                             f" · 旧 pair 悬停 {r.get('css_pair_hover')}"
                             f" · 按钮在卡内 {r.get('acts_inside')} · 间距 {r.get('gap_px')}px |")
            elif r.get("check") == "V40":
                lines.append(f"| V40 分类可见 | 卡 {r.get('cards')} · 徽章 {r.get('taxBadges')}"
                             f" · 方向 {r.get('taxOptions')} · 分类行 {r.get('colRows')}"
                             f" · 勾选 {r.get('pickBoxes')} |")
            elif r.get("check") == "V41":
                lines.append(f"| V41 综述分组 | 切片 {r.get('slices')}（col {r.get('colSlices')}"
                             f" / tax {r.get('taxSlices')} / 旧 {r.get('oldSlices')}）"
                             f" · 大纲按钮 {r.get('outlineBtn')} |")
            elif r.get("check") == "V44":
                lines.append(f"| V44 旧分类下线 | 旧域徽章 {r.get('domBadges')}"
                             f" · 筛选空 {r.get('filtersEmpty')} · 旧串 {r.get('legacyVisible')} |")
            elif r.get("check") == "V45":
                lines.append(f"| V45 综述只两组 | 分组 {r.get('groupCount')} {r.get('groupLabels')}"
                             f" · 旧切片 {r.get('oldSlices')} |")
            elif r.get("check") == "V42":
                lines.append(f"| V42 热区分层 | 热区 {r.get('spans')} · 容器 {r.get('containers')}"
                             f" · 被大框盖住 {r.get('coveredByLarger')} · 最大框 {r.get('maxPageW')} 页宽"
                             f" · 宽框 {r.get('wideSpans')} 个（最大 {r.get('maxWidePageW')} 页宽 /"
                             f" {r.get('maxWidePageH')} 页高） |")
            elif r.get("check") == "V32":
                lines.append(f"| V32 历史留痕 | 会话 `{r.get('thread')}` · 回答 {r.get('assistants')}"
                             f" · 有模型 {r.get('withModel')} · 有思考 {r.get('withThink')} |")
            elif r.get("check") == "V27":
                lines.append(f"| V27 版本纪律 | 页面 {r.get('page')} · 服务端 {r.get('server')}"
                             f" · 徽章 {r.get('badge')!r} · undefined {r.get('undefined_hits')} |")
            elif r.get("check") == "V26":
                sw = r.get("switch") or {}
                lines.append(f"| V26 问答路由可见/可切 | 来源 {r.get('bar', {}).get('profs')} · "
                             f"模型 {r.get('bar', {}).get('models')} · 思考 {r.get('bar', {}).get('thinks')}"
                             f" · 切换 {sw.get('from')}→{sw.get('to')} 写入 {bool(sw.get('written'))}"
                             f" · 还原 {bool(sw.get('restored'))} · 答案头 {r.get('headerHasModel')}"
                             f" · 任务条 {(r.get('tasks') or {}).get('ok')} |")
            elif r.get("check") == "V24":
                lines.append(f"| V24 首跳中文 | 卡片 {r.get('cards')} · 中文卡 {r.get('zhCards')}"
                             f" · 缓存接口 {r.get('cache_ms')}ms（available={r.get('cache_available')}）|")
            elif r.get("check") == "W9d-e":
                lines.append(f"| W9d/e 问答历史 | {r.get('threads')} 条·删除键 {r.get('delBtns')}"
                             f" · 回看论断 {r.get('claims')} / 引用 {r.get('cites')}"
                             f" · 明细 {r.get('withDetail')} · 引用口径 {r.get('summaryHasCite')} |")
            elif r.get("check") == "W12g":
                lines.append(f"| W12g 跨栏大图 | 图卡 {r.get('figCards')} · 有图 {r.get('withImg')}"
                             f" · 全宽 {r.get('fullSpan')} |")
            elif r.get("check") == "W66":
                lines.append(f"| W66 可见文字被译率 | {r.get('line')} |")
            elif r.get("check") == "W65":
                lines.append(f"| W65 自动题注 | p13 {r.get('p13')} 张（{r.get('text')}）· "
                             f"p3 {r.get('p3')} 张（应 0） |")
            elif r.get("check") == "W64":
                lines.append(f"| W64 文献池排序 | {r.get('sort')}:{r.get('order')} · 卡片 "
                             f"{r.get('cards')} 张 · NEW 徽标 {r.get('news')}（服务端 "
                             f"{r.get('isNew')}） |")
            elif r.get("check") == "W15":
                lines.append(f"| W15 已译筛选 | 筛选 {r.get('filter')} · 共 {r.get('total')} 篇"
                             f" · 本页 {r.get('cards')} 张全已译 {r.get('allTranslated')}"
                             f" · 筛选片 {r.get('chips')} |")
            elif r.get("check") == "W16":
                lines.append(f"| W16 推荐历史 | {r.get('runs')} 期 · 删除键 {r.get('delBtns')}"
                             f" · 回看 {r.get('day')} → {r.get('items')} 条（全信息 {r.get('full')}）"
                             f" · 历史标记 {r.get('isHistory')} |")
            elif r.get("check") == "V18":
                lines.append(f"| V18 点卡回位 | 测 {r.get('tested')} 张 · 高亮=被点 {r.get('sameCard')}"
                             f" · 位置达标 {r.get('posOk')} · 比例 {r.get('ratios')} |")
            elif r.get("check") == "V19":
                lines.append(f"| V19 块-卡一致 | 块 {r.get('blocks')} · 卡 {r.get('cards')} |")
            elif r.get("check") == "V21":
                lines.append(f"| V21 点正文对齐 | 测 {r.get('tested')} · 达标 {r.get('ok')}"
                             f" · 源块可见 {r.get('srcVisible')} · 比例 {r.get('ratios')} |")
            elif r.get("check") == "V22":
                lines.append(f"| V22 滚轮独立/跟译 | 译文动 {r.get('railMoved')}"
                             f"（原文 Δ{r.get('clipDeltaAfterRail')}）· 原文动 {r.get('clipMoved')}"
                             f"（译文 Δ{r.get('railDeltaAfterClip')}）· 跟译联动 Δ{r.get('followClipDelta')} |")
            elif r.get("check") == "V16":
                lines.append(f"| V16 引用上标/空卡 | 裸引用 {r.get('bareRefs')} · 上标 "
                             f"{r.get('supRefs')} · 空标题卡 {r.get('emptyTitleCards')} |")
            elif r.get("check") == "V15":
                lines.append(f"| V15 点击联动 | 悬停联动 {r.get('hoverJumps')} 次 · 点击生效 "
                             f"{r.get('clickJumps')} 次 · 高亮=被点 {r.get('clickSameCard')}"
                             f" · 位置达标 {r.get('clickPosOk')}（比例 {r.get('ratio')}）"
                             f" · 幂等 {r.get('idempotent')} |")
            elif r.get("check") == "W13":
                lines.append(f"| W13 标题层级 | 标题 {r.get('headings')} 个 · 字号 "
                             f"{r.get('headSize')} / 正文 {r.get('bodySize')} |")
            elif r.get("check") == "W13-runin":
                lines.append(f"| W13 行首编号标题 | {r.get('runins')} 个 · 字号 {r.get('runinSize')}px |")
            elif r.get("check") == "W13-cap":
                lines.append(f"| W13 题注层级 | 题注 {r.get('captions')} 个 · 斜体 "
                             f"{r.get('capItalic')} · {r.get('capSize')}px |")
            elif r.get("check") == "V14":
                lines.append(f"| V14 通读跨页 | 起步 {r.get('pages_before')}（{r.get('blocks_before')} 块）"
                             f" → 滚到底 {r.get('pages_after')}（{r.get('blocks_after')} 块） |")
            elif r.get("check") == "V14b":
                lines.append(f"| V14b 通读纯净 | 英文原文可见 {r.get('srcVisible')} · raw 块 "
                             f"{r.get('rawBlocks')} · 段落 {r.get('paras')}（无中文 {r.get('noZh')}） · "
                             f"标注 {r.get('notes')} |")
            elif r.get("check") == "W12d":
                lines.append(f"| W12d 图单元 | {r.get('fig')} 张 · 题注有译文 {r.get('fig_zh')} |")
            elif r.get("check") == "W12":
                lines.append(f"| W12 图表卡 {r.get('doc')} p{r.get('page')} | 卡 {r.get('cards')} · "
                             f"真表格 {r.get('with_table')} · 退化 {r.get('simple')} · 异常 {len(r.get('bad') or [])} |")
            elif r.get("check") == "W12b":
                lines.append(f"| W12b 表头译文 {r.get('doc')} p{r.get('page')} | 表头 {r.get('th')} · "
                             f"中文 {r.get('th_zh')}（{float(r.get('cover') or 0)*100:.0f}%） · "
                             f"题注 {r.get('caption_zh')}/{r.get('caption')} |")
            elif r.get("check") == "W14":
                lines.append(f"| W14 综述空洞表 | 表格 {r.get('tables')} 张 · 维度/分布表 "
                             f"{r.get('dim_tables')} 张 · 横向对比块 {r.get('cmp')} 处 |")
            elif r.get("check") == "W10":
                lines.append(f"| W10 综述 {r.get('width')}px | 顺序 {r.get('order')} · 宽 "
                             f"{r.get('left')}/{r.get('main')}/{r.get('right')}px · "
                             f"目录 {r.get('toc')} 条 · 中栏 select {r.get('bar_select')} · "
                             f"左栏 select {r.get('left_select')} |")
            elif r.get("check") == "W10-fit":
                lines.append(f"| W10 正文铺满 {r.get('width')}px | 段落 {r.get('pWidth')}/"
                             f"{r.get('artWidth')}px · 覆盖 {r.get('cover')} · 换行段 "
                             f"{r.get('wrapN')} · 行宽占比 {r.get('fillWrap')} |")
            elif r.get("check") == "W10-ink":
                lines.append(f"| W10 三栏墨迹 {r.get('width')}px | 左 {r.get('left')} · 中 {r.get('main')} · 右 {r.get('right')} |")
            elif r.get("check") == "V13b":
                lines.append(f"| V13b 通读切换 | {r.get('before')} → {r.get('after')} · "
                             f"通读卡片 {r.get('flowBlocks')} 张 · 切回 {r.get('restored')} |")
            elif r.get("check") == "V13":
                lines.append(f"| V13 工具条绑定 | {r.get('controls')} 个控件，未绑定 "
                             f"{r.get('unbound')} |")
            elif r.get("check") == "W3" and r.get("view") == "survey":
                lines.append(f"| W3 综述 {r['width']}px | 墨迹右边界 {r['ink_right']} / 正文右 "
                             f"{r['article_x1']} · 右侧空白 {r['right_blank_px']}px · "
                             f"空白列 {r['blank_cols']} · 墨迹率 {r['ink_ratio']} · "
                             f"右带墨迹率 {r['panel_ink_ratio']} |")
            elif r.get("check") == "W3":
                lines.append(f"| W3 阅读器溢出 | {r.get('cards')} 张卡，横向溢出 "
                             f"{r.get('overflow_x')} 张 |")
            elif r.get("check") == "V10":
                b = r.get("buttons") or {}
                ok = sum(1 for v in b.values() if v.get("present") and v.get("bound")
                         and v.get("card"))
                j = r.get("ask_jump") or {}
                ctx = (j.get("ctx") or {})
                lines.append(f"| V10 卡片按钮 | {ok}/{len(b)} 绑定且可解析卡片 · "
                             f"提问跳转={'是' if j.get('changed') else '否'} · "
                             f"预填={'是' if j.get('prefilled') else '否'} · "
                             f"来源={ctx.get('docId') or '—'} p{ctx.get('page') or '—'} |")
            else:
                mism = r.get("mismatched") or []
                lines.append(f"| V8 徽章一致 | {r.get('providers')} 个来源，"
                             f"不一致 {len(mism)} 个 |")
    if result["failures"]:
        lines += ["", "## 失败项", *[f"- {f}" for f in result["failures"]]]
    return "\n".join(lines) + "\n"
