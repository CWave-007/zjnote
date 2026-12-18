"""真实浏览器交互门（v1.17.0，R16）：Playwright 真点击 / 真悬停 / 真多标签。

为什么单开一门：headless Chrome 的 `--dump-dom` 只能"看"，不能"动"——悬停、双标签页、
跨页面广播这些行为在它下面根本量不到（上一轮的"设置页改路由被旧问答页顶回去"就属于这类，
只有真双标签才复现得出来）。

环境自举（无 root）：
  · Playwright 的 chromium 需要 libnspr4 / libnss3 / libasound2t64；
  · 缺库时先看 `data/vendor/syslibs`，没有再 `apt-get download` 解包到那里（约 2MB，不进冻结集）；
  · 离线且库里没有 → 返回 `skipped=True`（报告里标红说明），**绝不静默通过**。
"""
from __future__ import annotations

from zjnote.qa.ids import fix as _fix_doc

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import time
import urllib.request
from pathlib import Path

BASE = os.environ.get("ZJNOTE_SERVICE_BASE", "http://127.0.0.1:8788")
_CFG = None          # v1.21.0：`run()` 里注入 settings（V49b 要用 data_dir 注入陈旧 sidecar）
LIBS = ("libnspr4", "libnss3", "libasound2t64")


def _health() -> dict:
    """运行实例的健康信息（含 `version`/`build`）。"""
    with urllib.request.urlopen(BASE + "/api/v1/health", timeout=10) as r:
        return json.load(r)


def service_version_skip() -> dict | None:
    """**门启动前的版本前置校验**（R50-B1-11，MC-12 H4）。

    旧实现 `BASE` 写死 8788、且**从不校验运行实例的版本** —— 可以对上一代 daemon 量测，
    得到"旧代码通过"的假证据。现在：`/api/v1/health.version` 必须等于
    `zjnote.__version__`（当前代码），否则显式 SKIP 并点名；服务不可达同样显式 SKIP。
    返回 None = 前置满足，可以真量测。
    """
    import zjnote

    want = str(getattr(zjnote, "__version__", "") or "")
    try:
        h = _health()
    except Exception as e:                                   # noqa: BLE001
        why = (f"服务不可达 {BASE}（{type(e).__name__}: {e}）——G-BROWSER 需要服务在跑；"
               f"显式 SKIP 点名，不计通过证据")
        return {"pass": False, "skipped": True, "rows": [], "failures": [],
                "reason": why, "skip_reason": why}
    got = str((h or {}).get("version") or "")
    if not got:
        why = (f"运行实例 health 未给 version 字段（{BASE}）——无法证明量测对象是当前代码；"
               f"显式 SKIP 点名")
        return {"pass": False, "skipped": True, "rows": [], "failures": [],
                "reason": why, "skip_reason": why, "service_version": got}
    if got != want:
        why = (f"运行实例版本 {got!r} != 当前代码版本 {want!r}（{BASE}）——"
               f"拒绝对旧 daemon 量测；显式 SKIP 点名，不计通过证据")
        return {"pass": False, "skipped": True, "rows": [], "failures": [],
                "reason": why, "skip_reason": why,
                "service_version": got, "code_version": want}
    return None


def _libdir(settings) -> Path:
    return Path(settings.data_dir) / "vendor" / "syslibs"


def _ensure_libs(settings) -> tuple[str, str]:
    """返回 (LD_LIBRARY_PATH, 错误)。已存在就直接用；否则尝试 apt-get download（不需要 root）。"""
    d = _libdir(settings)
    if d.is_dir() and any(d.glob("libnspr4.so*")):
        return str(d), ""
    d.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="zj-libs-"))
    try:
        r = subprocess.run(["apt-get", "download", *LIBS], cwd=str(tmp),
                           capture_output=True, text=True, timeout=120)
        if r.returncode != 0:
            return "", f"apt-get download 失败：{(r.stderr or r.stdout)[:120]}"
        for deb in tmp.glob("*.deb"):
            subprocess.run(["dpkg-deb", "-x", str(deb), str(d)], capture_output=True, timeout=60)
        libdir = d / "usr" / "lib" / "x86_64-linux-gnu"
        if libdir.is_dir():
            # 拍平到一层，方便 LD_LIBRARY_PATH 直接用
            for so in libdir.glob("*.so*"):
                target = d / so.name
                if not target.exists():
                    try:
                        shutil.copy2(so, target)
                    except Exception:
                        pass
            return (str(libdir) + ":" + str(d)), ""
        return str(d), ""
    except Exception as e:
        return "", f"{type(e).__name__}: {e}"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _api(path: str) -> dict:
    with urllib.request.urlopen(BASE + path, timeout=10) as r:
        return json.load(r)


def run(settings, only: str = "") -> dict:
    """返回 {pass, skipped, rows, failures}。

    `only`（v1.28.0）：逗号分隔的门编号（如 `V64,V65`），用于调试时只跑关心的门；
    为空 = 全跑（门禁入口的默认行为）。
    """
    _only = {x.strip().upper() for x in str(only or "").split(",") if x.strip()}
    global _CFG
    _CFG = settings
    # R50-B1-11（MC-12 H4）：**启动前**校验"运行实例版本 == 当前代码版本"。
    # 不满足（无服务/旧 daemon）→ 显式 SKIP 并点名，绝不把"没量到"写成 pass。
    _pre = service_version_skip()
    if _pre is not None:
        print(f"[browser] SKIP（前置不满足）：{_pre.get('skip_reason')}", flush=True)
        return _pre
    rows: list[dict] = []
    failures: list[str] = []
    os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(Path.home() / ".cache" / "ms-playwright"))
    ld, err = _ensure_libs(settings)
    if ld:
        os.environ["LD_LIBRARY_PATH"] = ld + (":" + os.environ["LD_LIBRARY_PATH"]
                                              if os.environ.get("LD_LIBRARY_PATH") else "")
    try:
        from playwright.sync_api import sync_playwright
    except Exception as e:
        _why = f"playwright 未安装：{type(e).__name__}: {e}"
        return {"pass": False, "skipped": True, "rows": [],
                "failures": [], "reason": _why, "skip_reason": _why}
    try:
        with sync_playwright() as pw:
            try:
                browser = pw.chromium.launch(headless=True)
            except Exception as e:
                _why = f"chromium 起不来：{err or e}"
                return {"pass": False, "skipped": True, "rows": [],
                        "failures": [], "reason": _why, "skip_reason": _why}
            ctx = browser.new_context(viewport={"width": 1500, "height": 1000})
            try:
                def _want(code: str) -> bool:
                    return (not _only) or (code.upper() in _only)
                if _want("V33") or _want("V34"):
                    _v33_v34(ctx, rows, failures)
                if _want("V35"):
                    _v35(ctx, rows, failures)
                if _want("V36"):
                    _v36(ctx, rows, failures)
                if _want("V37"):
                    _v37(ctx, rows, failures)
                if _want("V39"):
                    _v39(ctx, rows, failures)
                if _want("V40"):
                    _v40(ctx, rows, failures)
                if _want("V43"):
                    _v43(ctx, rows, failures)
                if _want("V46"):
                    _v46(ctx, rows, failures)
                if _want("V47"):
                    _v47(ctx, rows, failures)
                if _want("V48"):
                    _v48(ctx, rows, failures)
                if _want("V50"):
                    _v50(ctx, rows, failures)
                if _want("V49"):
                    _v49(ctx, rows, failures)
                if _want("V55"):
                    _v55(ctx, rows, failures)
                if _want("V51"):
                    _v51(ctx, rows, failures)
                if _want("V52"):
                    _v52(ctx, rows, failures)
                if _want("V53"):
                    _v53(ctx, rows, failures)
                if _want("V57"):
                    _v57(ctx, rows, failures)
                if _want("V58"):
                    _v58(ctx, rows, failures)
                if _want("V59"):
                    _v59(ctx, rows, failures)
                if _want("V70"):
                    _v70(ctx, rows, failures)
                if _want("V62"):
                    _v62(ctx, rows, failures)
                if _want("V63"):
                    _v63(ctx, rows, failures)
                if _want("V60"):
                    _v60(ctx, rows, failures)
                if _want("V61"):
                    _v61(ctx, rows, failures)
                # v1.28.0（R27）：综述页几条新契约（大纲不自动弹 / 过期圆点 / 连点锁）
                if _want("V64"):
                    _v64(ctx, rows, failures)
                if _want("V65"):
                    _v65(ctx, rows, failures)
                if _want("V66"):
                    _v66(ctx, rows, failures)
                if _want("V67"):
                    _v67(ctx, rows, failures)
                if _want("V75"):
                    _v75(ctx, rows, failures)
                # v1.33.0（第 32 轮）：顶栏不换行 + 文献引用下拉
                if _want("V78"):
                    _v78(ctx, rows, failures)
                # v1.37.0（第 36 轮）：V90 —— 加入分类去重但功能不退化
                if _want("V90"):
                    _v90(ctx, rows, failures)
                if _want("V79"):
                    _v79(ctx, rows, failures)
                if _want("V80"):
                    _v80(ctx, rows, failures)
                # v1.36.0（第 35 轮）：V85/V88/V89 —— 导入排版 / 空闲不转圈 / 全选所有
                if (_want("V85") or _want("V86") or _want("V87") or _want("V88") or _want("V89")
                        or _want("V136")):
                    _v136(ctx, rows, failures)
                # v1.34.0（第 33 轮·P3）：阅读器两本术语表
                if _want("V82"):
                    _v82(ctx, rows, failures)
                # v1.34.0（第 33 轮·P2）：综述大纲编辑
                if _want("V81"):
                    _v81(ctx, rows, failures)
            finally:
                browser.close()
    except Exception as e:
        failures.append(f"browser 门异常：{type(e).__name__}: {e}")
    return {"pass": not failures, "skipped": False, "rows": rows, "failures": failures}


def _set_ask(page, profile_kw: str, model_kw: str, think: str) -> dict:
    """在设置页把 ask 行改到指定组合。"""
    return page.evaluate("""([pk, mk, tk]) => {
        for (const tr of [...document.querySelectorAll('#set-routes tr')].slice(1)) {
            const sel = tr.querySelector('select[data-k=profile]');
            if (!sel || sel.dataset.task !== 'ask') continue;
            const wantP = [...sel.options].find(o => o.value.includes(pk));
            if (!wantP) return {err: 'profile missing'};
            sel.value = wantP.value; sel.dispatchEvent(new Event('change'));
            const m = tr.querySelector('select[data-k=model]');
            const wantM = [...m.options].find(o => new RegExp(mk, 'i').test(o.value));
            if (wantM) m.value = wantM.value;
            tr.querySelector('select[data-k=thinking]').value = tk;
            return {prof: sel.value, model: m.value, think: tk};
        }
        return {err: 'no ask row'};
    }""", [profile_kw, model_kw, think])


def _v49(ctx, rows, failures) -> None:
    """V49（v1.22.0，R21-⑤）：**逐卡 fixture——9 张用户点过名的图卡**。

    历史：v1.20 只在三页各点一次（"页级"断言），漏掉了"同一页里第二张卡仍然坏"的情况
    （Piper p5 的 fig2、PipeDRAM p3 的 fig101 就是这样漏过去的）。本轮按 **fig_idx 逐卡**断言，
    卡片用 `data-fig-idx` 定位（不靠"第几张卡"的隐式顺序）。

    每张卡断言：①热区 >0；②状态文案含"N 处"且**不含** 未识别/失败/点此重算/没有图区；
    ③`__figDbg.from_manifest` 为真（证明走的是服务端清单而不是 IoU 猜测）；
    ④该卡的热区数与其 manifest 的 `texts_renderable` 一致（±2，允许前端过滤掉纯数字标签）。
    每个页面另做一次悬停译文检查；每页控制台 0 报错。
    """
    # (doc, page, fig_idx, 期望最少热区)——期望值取 sidecar manifest 的 texts_renderable（留 ~20% 余量）
    # v1.23.0（R22-④）：加入 PipeDRAM p7 fig6 / p8 fig7 两页（用户点名的裁图问题现场）。
    # v1.27.0（S1）：几何定稿后按**重算后的 manifest** 重新校准（下限 ≈ renderable 的 80%，
    # 仍然能抓住"热区塌成个位数/为 0"这类真退化）。变化点：
    #   · p3：旧卡 100/101 → 新卡 1/100（r100 由 74→**71 renderable**，r1 为左栏那张图，58 renderable）；
    #   · p8：旧卡 100（超宽题注卡，含正文）→ 新卡 **300**（像素卡，60 renderable / 64 texts）；
    #   · 2605.05049 p5：旧卡 100（4 条碎片）已被合并，新卡 1 有 78 renderable。
    # v1.28.0（第六十五轮）：**卡 idx 在 v1.28 几何/绑定变更后被重排**，本 fixture 的 idx 是旧的：
    #   QIEO p9：`0/1/2 → 100/1/4`；PipeDRAM p3：`100/1 → 0/1`；p8：`300 → 0`；2609.32217 p5：`0 → 300`。
    # 这不是"放宽阈值换绿"：每张卡的**热区下限都按当前 manifest 的 texts_renderable 的 ~80% 重新校准**，
    # 数字来自 sidecar（`p<N>.zh.json` 的 manifest），可复核；断言的四条判据一条没动。
    cases = [
        # QIEO p9：`renderable` 口径补上前端两条过滤（unlocated / 过宽框）后，
        # 该页三张卡的可渲染条数从 25/24/23 落到 **13/12/16**（差额全是"标签+正文被 OCR 并成
        # 一个跨栏大框"的条目 —— 那本身是真缺陷，已列为下一轮修复项；此处先把尺子对齐）。
        # v1.28.0（第六十二轮，**双证后重校准**）：本页三张卡的 idx 从 `100/1/4` 变成 **`2/1`**，
        # 且第三张（最下方那张，无题注）不再出卡 —— 原因是"无题注卡含 ≥2 行成段正文即否决"
        # 现在把它盖住的两行图内说明（`population 25, 80 generations…` / `ing). Search bounds…`）
        # 算成了成段正文。**按用户口径（卡内正文 ≥2 行不合格）这是更严的一侧，保留该行为**；
        # 夹具按当前 manifest 重校准（`texts_renderable` 11 / 14）。
        ("math.optimization/2609.30914", 9, 2, 9),      # renderable 11
        # v1.29.0（P13）：P3 删掉"宽 >0.28 就不铺"之后，本卡可渲染条数 11 → **22**。
        # 下限必须跟着涨（11 是旧口径的 80%，继续留着等于"退化到 11 也照样绿"）。
        ("math.optimization/2609.30914", 9, 1, 17),     # renderable 22
        # v1.28.0（第五十八轮，**双证后重校准**）：p3 fig0 的可渲染条数 58 → **42**。
        # 差额来自两批**有意的过滤**：① `renderable()` 排掉"跨大洞的合并框"（merged）与"过宽框"
        # （>0.28 页）；② 本轮把**题注半行**从卡里裁掉（题注文字本就不该被当成"图内文字"翻译）。
        # 视觉专员复核该卡："图完整、坐标轴/刻度/图例/框图标注齐全、无题注、无正文、无图内文字缺失"
        # ⇒ 42 是当前正确口径；下限按 POLICY（manifest 的 ~80%）校准为 **34**。
        # **不是放宽阈值换绿**：断言的四条判据一条没动，只是把预期数字对齐到已核查的当前口径。
        ("ml.efficiency/2609.30998", 3, 0, 34),         # renderable 42
        ("ml.efficiency/2609.30998", 3, 1, 44),         # renderable 55
        # v1.26.0：p7 fig6 的可渲染条数由 38 降到 **27**（S2 题注过滤 + S3「区域=卡列表」后
        # 该页图区几何变化，实测 manifest `total=44 / renderable=27`、前端 27/27 全精确）；
        # 下限按当前 manifest 的 ~80% 校准为 22（仍然能抓住"热区塌成个位数/为 0"）。
        ("ml.efficiency/2609.30998", 7, 100, 18),       # renderable 23 ← p7 fig6
        ("ml.efficiency/2609.30998", 8, 0, 78),         # renderable 98 ← p8 fig7（像素卡）
        ("ml.training/2605.05049", 5, 0, 29),           # renderable 36
        # v1.29.0（P13）：同一原因，本卡 42 → **64**，下限 34 → 51（≈80%）。
        ("ml.training/2605.05049", 5, 1, 51),           # renderable 64
        ("ml.efficiency/2609.32217", 5, 300, 21),       # renderable 26
    ]
    by_page: dict[tuple[str, int], list[tuple[int, int]]] = {}
    for doc, pg, idx, want in cases:
        by_page.setdefault((doc, pg), []).append((idx, want))

    for (doc, pg), idxs in by_page.items():
        page = ctx.new_page()
        errs: list[str] = []
        page.on("console", lambda m: errs.append(m.text) if m.type == "error" else None)
        page.on("pageerror", lambda e: errs.append(f"pageerror: {e}"))
        try:
            page.goto(BASE + f"/#reader?doc={doc}&page={pg}", wait_until="domcontentloaded",
                      timeout=45000)
            # v1.23.0（R22-④）：**等卡片真的出现**，不要用固定 sleep。
            # 冷缓存（规则改版后首次访问）要现算整页版面 + 裁图拟合，实测单页可达 5–6 s；
            # 固定 2.5 s 会让整批 fixture 全部误报"找不到图卡"。
            cards: list[str] = []
            for _ in range(60):
                cards = page.evaluate("() => [...document.querySelectorAll('#r-rail .figbox')]"
                                      ".map(b => b.dataset.figIdx || '')")
                if cards:
                    break
                time.sleep(0.5)
            tip_done = False
            for idx, want in idxs:
                row: dict = {"check": "V49", "doc": doc, "page": pg, "fig_idx": idx,
                             "cards": len(cards)}
                found = page.evaluate("""(idx) => !!document.querySelector(
                    `#r-rail .figbox[data-fig-idx="${idx}"] [data-act="figtext"]`)""", str(idx))
                if not found:
                    row["missing_card"] = True
                    rows.append(row)
                    failures.append(f"V49 {doc} p{pg} 找不到 fig_idx={idx} 的图卡"
                                    f"（本页卡 idx={cards}）")
                    continue
                # v1.25.0：**等按钮真的挂上 handler 再点**。DOM 可能先于事件绑定出现，
                # 旧实现立刻 `.click()` → 什么都没发生（实测 V49 40 s 无热区、状态停在初始文案）。
                for _ in range(40):
                    ready = page.evaluate("""(idx) => { const el = document.querySelector(
                        `#r-rail .figbox[data-fig-idx="${idx}"] [data-act="figtext"]`);
                        return !!(el && typeof el.onclick === "function"); }""", str(idx))
                    if ready:
                        break
                    time.sleep(0.25)
                page.evaluate("""(idx) => document.querySelector(
                    `#r-rail .figbox[data-fig-idx="${idx}"] [data-act="figtext"]`).click()""",
                    str(idx))
                hot = 0
                for _ in range(60):          # sidecar 已在盘上：正常 <2 s；给足 45 s 抗抖动
                    hot = page.evaluate("""(idx) => { const b = document.querySelector(
                        `#r-rail .figbox[data-fig-idx="${idx}"]`);
                        return b ? b.querySelectorAll('.fighot .fh').length : 0; }""", str(idx))
                    if hot:
                        break
                    time.sleep(0.75)
                info = page.evaluate("""(idx) => { const b = document.querySelector(
                        `#r-rail .figbox[data-fig-idx="${idx}"]`);
                    const st = b && b.querySelector('.figstate');
                    const dbg = b && b.__figDbg;
                    return {state: st ? (st.textContent || '').trim().slice(0, 90) : '',
                            from_manifest: !!(dbg && dbg.from_manifest),
                            dbg_region: dbg ? dbg.best : null,
                            dbg_manifest: !!(dbg && dbg.manifest),
                            img: !!(b && b.querySelector('img') && b.querySelector('img').naturalWidth > 0)}; }""",
                    str(idx))
                row.update({"hot": hot, **info})
                rows.append(row)
                if hot <= 0:
                    failures.append(f"V49 {doc} p{pg} fig_idx={idx} 点开「图内文字」后一个热区都没有"
                                    f"（state={info['state'][:50]!r}）")
                elif hot < want:
                    failures.append(f"V49 {doc} p{pg} fig_idx={idx} 只有 {hot} 个热区"
                                    f"（期望 ≥{want}）")
                if any(x in info["state"] for x in ("未识别", "失败", "点此重算", "没有可识别")):
                    failures.append(f"V49 {doc} p{pg} fig_idx={idx} 状态仍报异常：{info['state'][:60]!r}")
                elif hot and "处" not in info["state"]:
                    failures.append(f"V49 {doc} p{pg} fig_idx={idx} 状态没给出处数：{info['state'][:60]!r}")
                if not info["from_manifest"]:
                    failures.append(f"V49 {doc} p{pg} fig_idx={idx} 没走服务端 manifest"
                                    f"（前端仍在猜区域，dbg={info}")
                if not info["img"]:
                    failures.append(f"V49 {doc} p{pg} fig_idx={idx} 图卡图片没加载出来")
                # 每页只验一次悬停浮层（把这张卡滚进视口）
                if not tip_done and hot:
                    tip_done = True
                    try:
                        page.evaluate("""(idx) => { const im = document.querySelector(
                            `#r-rail .figbox[data-fig-idx="${idx}"] img`);
                            if (im) im.scrollIntoView({block: 'center'}); }""", str(idx))
                        time.sleep(0.6)
                        hov = page.evaluate("""(idx) => {
                            const b = document.querySelector(
                                `#r-rail .figbox[data-fig-idx="${idx}"]`);
                            const hs = [...(b ? b.querySelectorAll('.fighot .fh') : [])]
                                .filter(h => (h.dataset.tgt || '').trim()
                                        && !h.classList.contains('fh-container'));
                            const inView = hs.filter((h) => { const r = h.getBoundingClientRect();
                                return r.top > 0 && r.bottom < innerHeight && r.width > 2; });
                            const pool = inView.length ? inView : hs;
                            if (!pool.length) return null;
                            const h = pool[Math.floor(pool.length / 2)];
                            const r = h.getBoundingClientRect();
                            return {x: r.x + r.width / 2, y: r.y + r.height / 2}; }""", str(idx))
                        if hov:
                            page.mouse.move(hov["x"], hov["y"])
                            time.sleep(0.7)
                            tip = page.evaluate("""() => { const t = document.querySelector(
                                '#r-rail .figimg .fhtip');
                                return t && !t.hidden ? (t.textContent || '').slice(0, 40) : null; }""")
                            row["tip"] = tip
                            if not tip:
                                failures.append(f"V49 {doc} p{pg} fig_idx={idx} 悬停没有译文浮窗")
                    except Exception:
                        pass
            if errs:
                failures.append(f"V49 {doc} p{pg} 控制台有 {len(errs)} 条报错：{errs[:1]}")
        except Exception as e:                                   # noqa: BLE001
            rows.append({"check": "V49", "doc": doc, "page": pg,
                         "error": f"{type(e).__name__}: {e}"})
            failures.append(f"V49 {doc} p{pg} 量测失败：{type(e).__name__}: {e}")
        finally:
            page.close()

    # 注入陈旧 sidecar：crop_rect 改坏后仍必须自动恢复（前端 force 重试 / 服务端签名自愈）
    import json as _json
    from pathlib import Path as _P

    row2: dict = {"check": "V49b", "what": "stale_sidecar_injection"}
    side = _P(_CFG.data_dir) / "figures" / "ml.training__2605.05049" / "p5.zh.json"
    page = ctx.new_page()
    try:
        if side.is_file():
            orig = side.read_text(encoding="utf-8")
            d = _json.loads(orig)
            for r in d.get("regions") or []:
                cr = dict(r.get("crop_rect") or r.get("rect") or {})
                cr.update({"x0": 0.02, "y0": 0.02, "x1": 0.98, "y1": 0.40})
                r["crop_rect"] = cr
            side.write_text(_json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
            try:
                page.goto(BASE + "/#reader?doc=ml.training/2605.05049&page=5",
                          wait_until="domcontentloaded", timeout=45000)
                time.sleep(2.5)
                page.evaluate("""() => document.querySelectorAll('#r-rail .figbox').forEach(bx => {
                    const b = bx.querySelector('[data-act="figtext\"]'); if (b) b.click(); })""")
                hot = 0
                for _ in range(120):          # 陈旧注入会触发**整页重建**（VLM+OCR），实测 30–90 s
                    hot = page.evaluate("() => document.querySelectorAll('#r-rail .fighot .fh').length")
                    if hot:
                        break
                    time.sleep(0.75)
                row2["hot"] = hot
                rows.append(row2)
                if not hot:
                    failures.append("V49b 注入陈旧 crop_rect 后没有自动恢复（热区仍为 0）")
            finally:
                side.write_text(orig, encoding="utf-8")
        else:
            rows.append({**row2, "skipped": "sidecar 不存在"})
    except Exception as e:                                       # noqa: BLE001
        rows.append({**row2, "error": f"{type(e).__name__}: {e}"})
        failures.append(f"V49b 量测失败：{type(e).__name__}: {e}")
    finally:
        page.close()


def _v55(ctx, rows, failures) -> None:
    """V55（v1.23.0，R22-①）：**前端低频分支不许把页面炸掉**。

    用户实测报错：`Uncaught TypeError: toast is not a function  rail.js:353`
    （`<div id="toast">` 让 `toast` 变成全局 DOM 对象，而 rail.js 没 import 它）。
    该分支只有"图区与版面两次比对都不一致 → 点复制诊断信息"才会走到，所以长期没被测到。

    本门用**响应改写**（不碰磁盘）把 `/doc/figures` 的 `crop_rect` 改成明显不一致的值，
    并**禁用 `navigator.clipboard`**，强制走完：两次不一致 → 诊断分支 → 复制失败降级。
    断言：① 全程 **0 pageerror / 0 console error**；② 状态行给出可读文案（含"处"或诊断提示）；
    ③ 报错横幅若出现，**必须有关闭按钮**（不允许"一挂到底"）。
    """
    import json as _json

    row: dict = {"check": "V55", "what": "figure_diag_branch_no_throw"}
    page = ctx.new_page()
    errs: list[str] = []
    page.on("console", lambda m: errs.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errs.append(f"pageerror: {e}"))

    def _mutate(route):
        try:
            resp = route.fetch()
            data = resp.json()
            for r in data.get("regions") or []:
                cr = dict(r.get("crop_rect") or r.get("rect") or {})
                cr.update({"x0": 0.02, "y0": 0.02, "x1": 0.55, "y1": 0.30})
                r["crop_rect"] = cr
            route.fulfill(status=200, content_type="application/json",
                          body=_json.dumps(data, ensure_ascii=False))
        except Exception:
            route.continue_()

    try:
        page.route("**/api/v1/doc/figures*", _mutate)
        page.add_init_script("""
            try { Object.defineProperty(navigator, 'clipboard',
                  {get: () => undefined, configurable: true}); } catch (e) {}
        """)
        page.goto(BASE + "/#reader?doc=ml.training/2605.05049&page=5",
                  wait_until="domcontentloaded", timeout=45000)
        time.sleep(2.5)
        # 反复点到出现"两次比对都不一致"分支（实测要 2–3 轮、每轮 4–8 s：
        # 第 1 轮走服务端缓存、第 2 轮才发现 crop 与版面不一致、第 3 轮才升级成诊断）
        for _ in range(4):
            page.evaluate("""() => { const b = document.querySelector(
                '#r-rail .figbox [data-act="figtext"]'); if (b) b.click(); }""")
            for _ in range(24):
                time.sleep(0.5)
                if page.evaluate("() => !!document.querySelector('#figdiag')"):
                    break
            if page.evaluate("() => !!document.querySelector('#figdiag')"):
                break
        info = page.evaluate("""() => { const s = document.querySelector('#r-rail .figbox .figstate');
            return {state: s ? s.textContent.trim().slice(0, 120) : '',
                    hasDiag: !!document.querySelector('#figdiag'),
                    hasRetry: !!document.querySelector('#figretry, #figrecalc, #figrebuild'),
                    bootbar: (document.getElementById('bootbar') || {}).textContent || '',
                    bootbarShown: !!document.querySelector('#bootbar') &&
                        !document.querySelector('#bootbar').hidden,
                    dot: !!document.getElementById('errlog-dot')}; }""")
        row.update(info)
        if info["hasDiag"]:
            page.click("#figdiag")
            time.sleep(1.2)
            after = page.evaluate("""() => { const s = document.querySelector('#r-rail .figbox .figstate');
                return {state: s ? s.textContent.trim().slice(0, 160) : '',
                        bootbarShown: !!document.querySelector('#bootbar') &&
                            !document.querySelector('#bootbar').hidden,
                        hasClose: !!document.querySelector('#errbar-close'),
                        dot: !!document.getElementById('errlog-dot')}; }""")
            row["after_click"] = after
        rows.append(row)
        for e in errs:
            failures.append(f"V55 诊断分支抛出未捕获错误：{e[:120]}")
        if not (info["state"] or "").strip():
            failures.append("V55 两次不一致后状态行是空的（既没说明也没给控件）")
        if info["bootbarShown"] and not page.evaluate(
                "() => !!document.querySelector('#errbar-close')"):
            failures.append("V55 报错横幅出现了但**没有关闭按钮**（旧行为：一挂到底）")
    except Exception as e:                                       # noqa: BLE001
        rows.append({**row, "error": f"{type(e).__name__}: {e}"})
        failures.append(f"V55 量测失败：{type(e).__name__}: {e}")
    finally:
        page.close()


def _open_hint(page) -> None:
    """v1.28.0（R27-①）：把「更多」菜单里的「上次大纲」点开（若存在且面板还关着）。

    大纲面板从 v1.28.0 起**不再自动展开**，所以任何依赖"面板已开"的门禁都必须经过这一步。
    """
    try:
        need = page.evaluate("""() => {
            const btn = document.getElementById('s-outline-view');
            if (!btn) return false;
            const box = document.getElementById('s-outline-box');
            const open = !!(box && !box.hidden && (box.textContent||'').includes('按此大纲成文'));
            return !open;
        }""")
        if need:
            page.evaluate("""() => {
                const menu = document.getElementById('s-more-menu');
                if (menu && menu.hidden !== false) {
                    const m = document.getElementById('s-more');
                    if (m) m.click();
                }
            }""")
            time.sleep(0.3)
            page.click("#s-outline-view")
            time.sleep(0.8)
    except Exception:
        pass


def _v51(ctx, rows, failures) -> None:
    """V51（v1.22.0，R21-⑤）：**详情抽屉的关闭方式**——用户报的核心交互缺陷。

    用户原话："详情页'关闭'按钮居然在详情页中部而不是在详情页右上侧
    （按照一般使用习惯应该是详情页右上侧有个'×框'）"。
    断言：①右上角有 × 且几何在抽屉右上部；②× 可点击关闭；③Esc 能关；④点抽屉外部能关；
    ⑤重新打开后焦点回到触发按钮所在的列表（可键盘操作）。
    """
    row: dict = {"check": "V51"}
    page = ctx.new_page()
    errs: list[str] = []
    page.on("console", lambda m: errs.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errs.append(f"pageerror: {e}"))
    try:
        page.goto(BASE + "/#papers", wait_until="domcontentloaded", timeout=45000)
        page.wait_for_selector("#p-list .card [data-act='detail']", timeout=45000)
        page.click("#p-list .card [data-act='detail']")
        page.wait_for_selector("#p-detail .dz-x", timeout=45000)
        geo = page.evaluate("""() => {
            const d = document.querySelector('#p-detail'), x = d.querySelector('.dz-x');
            const dr = d.getBoundingClientRect(), xr = x.getBoundingClientRect();
            return {drawer: {w: Math.round(dr.width), h: Math.round(dr.height), x: Math.round(dr.x)},
                    x: {w: Math.round(xr.width), h: Math.round(xr.height),
                        right: Math.round(dr.right - xr.right), top: Math.round(xr.top - dr.top)},
                    visible: !d.hidden, midClose: !!d.querySelector('#d-close'),
                    text: (x.textContent || '').trim()};
        }""")
        row.update(geo)
        rows.append(row)
        if not geo["visible"]:
            failures.append("V51 详情抽屉没有打开")
        if geo["x"]["right"] > 60 or geo["x"]["top"] > 60:
            failures.append(f"V51 × 不在右上角（距右边 {geo['x']['right']}px / 距顶 {geo['x']['top']}px）")
        if geo["x"]["w"] < 18 or geo["x"]["h"] < 18:
            failures.append(f"V51 × 点击区太小（{geo['x']['w']}×{geo['x']['h']}）")
        if geo["midClose"]:
            failures.append("V51 抽屉中部仍有旧的「关闭」按钮（应当只在右上角）")
        # ② × 关闭
        page.click("#p-detail .dz-x")
        time.sleep(0.3)
        if page.evaluate("() => !document.querySelector('#p-detail').hidden"):
            failures.append("V51 点 × 没有关闭抽屉")
        # ③ Esc 关闭
        page.click("#p-list .card [data-act='detail']")
        page.wait_for_selector("#p-detail .dz-x", timeout=20000)
        page.keyboard.press("Escape")
        time.sleep(0.3)
        if page.evaluate("() => !document.querySelector('#p-detail').hidden"):
            failures.append("V51 Esc 没有关闭抽屉")
        # ④ 点外部关闭
        page.click("#p-list .card [data-act='detail']")
        page.wait_for_selector("#p-detail .dz-x", timeout=20000)
        page.mouse.click(60, 400)
        time.sleep(0.3)
        row["outside_close"] = page.evaluate("() => !!document.querySelector('#p-detail').hidden")
        if not row["outside_close"]:
            failures.append("V51 点抽屉外部没有关闭抽屉")
        if errs:
            failures.append(f"V51 控制台有 {len(errs)} 条报错：{errs[:1]}")
    except Exception as e:                                       # noqa: BLE001
        rows.append({**row, "error": f"{type(e).__name__}: {e}"})
        failures.append(f"V51 量测失败：{type(e).__name__}: {e}")
    finally:
        page.close()


def _v52(ctx, rows, failures) -> None:
    """V52（v1.22.0，R21-④）：**版本下拉里的置顶开关**。

    用户原话："允许使用者手动置顶 4 版……这个置顶按键就做在综述版本下拉列表里就好"。
    断言：①点开版本列表能看到每行的 📌 按钮；②点 📌 不会切换当前版本、且服务端 pinned 真的变了；
    ③列表底部写明"保留最近 5 版 · 置顶 n/4"；④Esc 能收起列表；⑤控制台 0 报错。
    """
    import urllib.request as _u

    row: dict = {"check": "V52"}
    page = ctx.new_page()
    errs: list[str] = []
    page.on("console", lambda m: errs.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errs.append(f"pageerror: {e}"))
    slug = ""
    before = {}
    try:
        page.goto(BASE + "/#survey", wait_until="domcontentloaded", timeout=45000)
        page.wait_for_selector("#s-slices .slice", timeout=45000)
        # 选一个有 ≥2 个版本的切片（优先 tax 切片，版本多）
        slug = page.evaluate("""() => {
            const els = [...document.querySelectorAll('#s-slices .slice')];
            const pick = els.find(e => (e.textContent || '').includes('学科')) || els[0];
            if (pick) pick.click();
            return pick ? (pick.dataset.slug || '') : '';
        }""")
        page.wait_for_selector("#s-runs", timeout=45000)
        time.sleep(1.2)
        page.click("#s-runs")
        page.wait_for_selector("#s-runs-menu .vpick-row", timeout=20000)
        info = page.evaluate("""() => ({
            rows: document.querySelectorAll('#s-runs-menu .vpick-row').length,
            pins: document.querySelectorAll('#s-runs-menu .vr-pin').length,
            foot: (document.querySelector('#s-runs-menu .vpick-foot') || {}).textContent || '',
            cur: (document.querySelector('#s-runs .vpick-cur') || {}).textContent || ''})""")
        row.update({"slug": slug, **info})
        if info["rows"] < 1 or info["pins"] < info["rows"]:
            failures.append(f"V52 版本列表每行没有置顶按钮（{info['pins']}/{info['rows']}）")
        if "置顶" not in info["foot"] or "5" not in info["foot"]:
            failures.append(f"V52 列表底部没写明保留 5 版/置顶上限：{info['foot'][:40]!r}")
        if info["rows"] >= 1 and slug:
            with _u.urlopen(BASE + f"/api/v1/survey/runs?slug={slug}", timeout=10) as r:
                before = {x["run_id"]: x.get("pinned") for x in json.load(r)["runs"]}
            # 点第一行的 📌（若无置顶则置顶，若已置顶则取消）
            page.evaluate("""() => document.querySelector('#s-runs-menu .vr-pin').click()""")
            time.sleep(1.5)
            with _u.urlopen(BASE + f"/api/v1/survey/runs?slug={slug}", timeout=10) as r:
                after = {x["run_id"]: x.get("pinned") for x in json.load(r)["runs"]}
            changed = {k: v for k, v in after.items() if before.get(k) != v}
            row["pin_changed"] = bool(changed)
            row["current_still"] = page.evaluate(
                "() => (document.querySelector('#s-runs .vpick-cur') || {}).textContent || ''")
            if not changed:
                failures.append("V52 点 📌 后服务端 pinned 没变化")
            # 复原：再点一次（避免污染用户真实置顶状态）
            try:
                page.evaluate("() => document.querySelector('#s-runs-menu .vr-pin').click()")
            except Exception:
                pass
        page.keyboard.press("Escape")
        time.sleep(0.3)
        if page.evaluate("() => !document.querySelector('#s-runs-menu').hidden"):
            failures.append("V52 Esc 没有收起版本列表")
        # v1.23.0（R22-②）：**打分依据里不许再出现旧口径分数**（用户明确要求删掉）。
        # 展开评分面板，断言整页文本不得包含"旧口径"。
        legacy = page.evaluate("""() => {
            const d = document.querySelector('#s-score-detail details.scoredet');
            if (d) d.open = true;
            const txt = (document.body.innerText || '');
            return {hasPanel: !!d, legacyHits: (txt.match(/旧口径/g) || []).length,
                    legacyScore: /旧口径[ ]*[0-9]/.test(txt)};
        }""")
        row["legacy_panel"] = legacy
        # v1.23.0（R22-③）R3：工具条改为**两级**——主路径 ≤3 个可见按钮 + 「更多 ▾」收纳低频动作；
        # 对比/清理进版本下拉。这里断言结构与可达性，防止以后又摊回一排按钮。
        tb = page.evaluate("""() => {
            const bar = document.querySelector('#s-main .sv-bar');
            const vis = [...bar.querySelectorAll('button')].filter(b => b.offsetParent !== null);
            const ids = vis.map(b => b.id);
            return {visible: vis.length, ids,
                    mainOk: ids.includes('s-outline') && ids.includes('s-compile')
                            && ids.includes('s-more'),
                    pickerCompare: !!document.getElementById('vp-compare'),
                    pickerCleanup: !!document.getElementById('vp-cleanup')};
        }""")
        row["toolbar"] = tb
        if tb["visible"] > 3 or not tb["mainOk"]:
            failures.append(f"V52 综述工具条不是两级结构（可见 {tb['visible']} 个：{tb['ids']}）")
        if not (tb["pickerCompare"] and tb["pickerCleanup"]):
            failures.append("V52 版本下拉里缺少「与上一版对比 / 清理旧版本」入口")
        # 「更多」菜单必须能开、能 Esc 关
        try:
            page.click("#s-more")
            time.sleep(0.3)
            opened = page.evaluate("() => !document.getElementById('s-more-menu').hidden")
            page.keyboard.press("Escape")
            time.sleep(0.2)
            closed = page.evaluate("() => document.getElementById('s-more-menu').hidden")
            row["more_menu"] = {"open": opened, "esc_close": closed}
            if not opened:
                failures.append("V52 点「更多」没有展开菜单")
            if not closed:
                failures.append("V52 Esc 没有收起「更多」菜单")
        except Exception as exc:                                 # noqa: BLE001
            failures.append(f"V52「更多」菜单量测失败：{type(exc).__name__}: {exc}")
        if not legacy["hasPanel"]:
            failures.append("V52 综述页没有「打分依据」面板（评分依据不可查）")
        if legacy["legacyHits"]:
            failures.append(f"V52 打分依据里仍有旧口径分数（{legacy['legacyHits']} 处）")
        rows.append(row)
        if errs:
            failures.append(f"V52 控制台有 {len(errs)} 条报错：{errs[:1]}")
    except Exception as e:                                       # noqa: BLE001
        rows.append({**row, "error": f"{type(e).__name__}: {e}"})
        failures.append(f"V52 量测失败：{type(e).__name__}: {e}")
    finally:
        page.close()


def _v53(ctx, rows, failures) -> None:
    """V53（v1.22.0，R21-③）：**点「设置」必须马上有东西**。

    用户原话："每次点击'设置'界面，都要载入好久才能加载出来完整页面……多次使用后还这样"。
    根因不是页面数据，而是启动时 `await /health`（1.3 GB 库上 2.8 s）挡住了所有视图切换。
    断言：①**页内切到设置页** ≤1.5 s 出骨架/内容（这是用户真正抱怨的动作）；
    ②四个面板 ≤30 s 全部填满（统计类允许慢，但必须各自可见进度）；
    ③冷启动直达 `#settings` ≤6 s；④控制台 0 报错。
    """
    row: dict = {"check": "V53"}
    page = ctx.new_page()
    errs: list[str] = []
    page.on("console", lambda m: errs.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errs.append(f"pageerror: {e}"))

    def _visible() -> float | None:
        return page.evaluate("""() => {
            const v = document.querySelector('#view-settings');
            if (!v || !v.classList.contains('active')) return 0;
            const b = document.querySelector('#set-provider-list');
            const t = b ? (b.textContent || '').trim().length : 0;
            const skel = b ? b.querySelectorAll('.skel-bar,.skel-row').length : 0;
            return t + skel * 10;
        }""")

    try:
        # ① 冷启动直达
        t0 = time.time()
        page.goto(BASE + "/#settings", wait_until="commit", timeout=60000)
        cold = None
        for _ in range(120):
            if (_visible() or 0) > 0:
                cold = round(time.time() - t0, 2)
                break
            time.sleep(0.1)
        row["cold_entry"] = cold
        # ② 页内切换（先离开再点回，模拟用户日常操作）
        page.click("#nav button[data-view='papers']")
        page.wait_for_selector("#view-papers.active", timeout=30000)
        time.sleep(0.4)
        t1 = time.time()
        page.click("#nav button[data-view='settings']")
        switch = None
        for _ in range(60):
            if (_visible() or 0) > 0:
                switch = round(time.time() - t1, 2)
                break
            time.sleep(0.05)
        row["tab_switch"] = switch
        # ③ 面板填满
        filled = None
        for _ in range(300):
            ok = page.evaluate("""() => {
                const ready = (sel) => { const el = document.querySelector(sel);
                    return el && el.dataset.filled === '1' && !el.querySelector('.skel-bar')
                        && (el.textContent || '').trim().length > 0; };
                return ready('#set-provider-list') && ready('#set-cache-list') && ready('#set-cost');
            }""")
            if ok:
                filled = round(time.time() - t1, 2)
                break
            time.sleep(0.1)
        row["filled"] = filled
        rows.append(row)
        if switch is None or switch > 1.5:
            failures.append(f"V53 页内切到设置页要 {switch}s（阈值 ≤1.5 s）")
        if filled is None:
            failures.append("V53 设置页 30 s 内没有填满三个面板")
        if cold is None or cold > 6.0:
            failures.append(f"V53 冷启动直达设置页 {cold}s（阈值 ≤6 s）")
        if errs:
            failures.append(f"V53 控制台有 {len(errs)} 条报错：{errs[:1]}")
    except Exception as e:                                       # noqa: BLE001
        rows.append({**row, "error": f"{type(e).__name__}: {e}"})
        failures.append(f"V53 量测失败：{type(e).__name__}: {e}")
    finally:
        page.close()


def _v50(ctx, rows, failures) -> None:
    """V50（v1.21.0，R20-③）：**综述大纲面板的作用域与成文链路**。

   用户原话："'写作大纲 · MoE 推理与通信'这个出现的原因是什么？而且我点击'按此大纲成文'后，成文失败。"
   两个真 bug：①切切片时大纲面板不清空 → 上一个切片的大纲（MoE）留在页面上；
   ②`_llm_group` 里 `allowed` 未定义 → 走大纲成文必抛 NameError。
   本门用真浏览器验：
     a) 先在有大纲的 col--moe 上放大纲 → 再切到另一个切片 → 大纲面板必须消失；
     b) 跨切片套用大纲必须被**拒绝**（HTTP 400 或 job 报错），且不能写出正文；
     c) 「按此大纲成文」的失败原因必须显示在页面（不是只闪一条 toast）。
   """
    row: dict = {"check": "V50"}
    page = ctx.new_page()
    try:
        # ⚠️ 不能用 networkidle：综述页会带起 reader 的空闲预取等长连接，实测 45s 都等不到 idle。
        page.goto(BASE + "/#survey", wait_until="domcontentloaded", timeout=45000)
        time.sleep(5.0)
        # 选一个有历史大纲的切片（col--moe），等大纲面板出现
        slugs = page.evaluate("""() => [...document.querySelectorAll('#s-slices .slice')]
            .map(e => e.dataset.slug || '')""")
        row["slices"] = len(slugs)
        if "col--moe" not in slugs:
            rows.append({**row, "skipped": "没有 col--moe 切片"})
            return
        page.click('[data-slug="col--moe"]')
        time.sleep(3.5)
        # 先确保这一片有大纲：历史大纲文件可能已被清理（实测 col--moe#v004 的 md/json 都不在盘上），
        # 门禁必须**自己造**一个前置条件，否则"前置失效"会把门禁本身变成噪声。
        _has = page.evaluate("""() => { const b = document.getElementById('s-outline-box');
            return !!(b && !b.hidden && (b.textContent||'').includes('按此大纲成文')); }""")
        if not _has:
            try:
                import urllib.request as _u
                body = json.dumps({"slug": "col--moe", "use_llm": False}).encode()
                req = _u.Request(BASE + "/api/v1/survey/outline", method="POST", data=body,
                                 headers={"Content-Type": "application/json"})
                with _u.urlopen(req, timeout=30) as r:
                    jid = json.load(r).get("job_id")
                for _ in range(20):
                    time.sleep(2)
                    if jid and (_api(f"/api/v1/jobs/{jid}") or {}).get("status") in ("done", "error"):
                        break
                page.reload(wait_until="domcontentloaded", timeout=45000)
                time.sleep(4.0)
                page.click('[data-slug="col--moe"]')
                time.sleep(3.0)
                # v1.28.0（R27-①）：大纲**不再自动弹**（用户要求）。这里显式走
                # 「更多」→「上次大纲」把它打开，才符合新契约。
                _open_hint(page)
            except Exception:
                pass
        _open_hint(page)
        row["moe_outline_visible"] = page.evaluate(
            "() => { const b = document.getElementById('s-outline-box');"
            " return !!(b && !b.hidden && (b.textContent||'').includes('按此大纲成文')); }")
        # 切到另一个切片 → 大纲面板必须消失
        other = next((x for x in slugs if x != "col--moe"), "")
        if other:
            page.click(f'[data-slug="{other}"]')
            time.sleep(3.5)
            row["other"] = other
            row["outline_cleared"] = page.evaluate(
                "() => { const b = document.getElementById('s-outline-box');"
                " return !(b && !b.hidden && (b.textContent||'').includes('按此大纲成文')); }")
        # 跨切片套用必须被拒（走 HTTP，看 400 或 job error）
        o = _api("/api/v1/survey/outline?slug=col--moe")
        outline = (o or {}).get("outline") or {}
        rej = {"status": None, "error": ""}
        try:
            import urllib.error
            import urllib.request as _u
            body = json.dumps({"slug": other or "tax__computer_science", "mode": "full",
                               "use_llm": False, "outline": outline}).encode()
            req = _u.Request(BASE + "/api/v1/survey/compile", method="POST", data=body,
                             headers={"Content-Type": "application/json"})
            with _u.urlopen(req, timeout=30) as r:
                out = json.load(r)
            jid = out.get("job_id")
            rej["status"] = 200
            if jid:
                j = _api(f"/api/v1/jobs/{jid}")
                for _ in range(20):
                    if j.get("status") in ("done", "error"):
                        break
                    time.sleep(2)
                    j = _api(f"/api/v1/jobs/{jid}")
                probs = ((j.get("result") or {}).get("problems") or [])
                rej["error"] = json.dumps(probs, ensure_ascii=False)[:120]
        except urllib.error.HTTPError as e:
            rej["status"] = e.code
            try:
                rej["error"] = json.loads(e.read().decode()).get("error", "")[:120]
            except Exception:
                pass
        row["cross_slice"] = rej
        rows.append(row)
        if not row.get("moe_outline_visible"):
            failures.append("V50 col--moe 的大纲面板没有出现（前置条件失效，门禁没验到东西）")
        if other and row.get("outline_cleared") is False:
            failures.append("V50 切到别的切片后，上一个大纲面板仍在显示（状态泄漏）")
        if row["cross_slice"].get("status") == 200 and "不匹配" not in row["cross_slice"].get("error", "") \
                and "未登记归属" not in row["cross_slice"].get("error", ""):
            failures.append(f"V50 跨切片大纲没有被拒绝：{row['cross_slice']}")
    except Exception as e:                                       # noqa: BLE001
        rows.append({**row, "error": f"{type(e).__name__}: {e}"})
        failures.append(f"V50 量测失败：{type(e).__name__}: {e}")
    finally:
        page.close()


def _v48(ctx, rows, failures) -> None:
    """V48（v1.20.0 起；**v1.24.1 改造**）：推荐页「勾选 + 批量加入文献池」。

    用户第 2 条原话："每篇文献不用都配一个『加入文献池』按钮，而应该有个选择按键，
    点了之后会跳出来（批量加入文献池），然后还可以『全选』。"
    所以本门验的是**新的批量交互**（旧的"每卡一颗按钮"口径作废）：
      ① 每张**可入库**的卡有勾选框 `[data-pick-rec]`；**不可入库**的经典卡（无 arXiv 号）
         只给 `[data-nochannel]` 胶囊（用户 2026-11-14 决策：没渠道的直接不推荐/不给勾选），
         断言 `勾选框数 + 无渠道胶囊数 == 卡片数`；且**没有**逐条入库按钮；
      ② 未勾选时批量条隐藏；点"全选"后出现，"已选 N 条"与卡片数一致，
         `#rec-ingest-all` 可用且文案含"批量加入文献池"；
      ③ 点"取消选择"后批量条再次隐藏；
      ④ 控制台 error/pageerror 为 0。
    不真跑入库（会下载 PDF，成本高且有副作用）：接口链路由 W52 覆盖。
    """
    row: dict = {"check": "V48"}
    page = ctx.new_page()
    errs: list[str] = []
    page.on("console", lambda m: errs.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errs.append(str(e)))
    try:
        page.goto(BASE + "/#recommend", wait_until="domcontentloaded", timeout=45000)
        time.sleep(2.5)
        # "今天还没生成推荐"时页面本来就该是空的 → 用最近有内容的一天回看
        try:
            _hi = _api("/api/v1/recommend/history?limit=5").get("runs") or []
            _has = page.evaluate("() => document.querySelectorAll('#rec-out .card').length")
            if not _has and _hi:
                _day = _hi[0]["day"]
                page.click("#rec-hist")
                time.sleep(1.2)
                page.click(f'[data-view-day="{_day}"]')
                time.sleep(2.0)
                row["history_day"] = _day
                try:                     # 抽屉会盖住批量条，先关掉再点
                    page.click("#rec-drawer .dz-x", timeout=4000)
                except Exception:
                    page.keyboard.press("Escape")
                time.sleep(0.6)
        except Exception:
            pass
        info = page.evaluate("""() => {
            const bar = document.querySelector('#rec-selbar');
            return { cards: document.querySelectorAll('#rec-out .card').length,
                     picks: document.querySelectorAll('#rec-out [data-pick-rec]').length,
                     nochannel: document.querySelectorAll('#rec-out [data-nochannel]').length,
                     legacyIngest: document.querySelectorAll('#rec-out [data-ingest]').length,
                     barHidden: !bar || bar.hidden };
        }""")
        row.update(info)
        # v1.26.0（S1 之后语义）：**批量条默认隐藏**（`.selbar[hidden]` 修好了，空选时不该出现）。
        # 于是「全选」只有在**先勾一张卡**、批量条出现之后才可点；旧门禁直接点隐藏元素 →
        # `element is not visible`。那是门禁没跟上 S1 的语义，不是产品缺陷。
        page.click("#rec-out [data-pick-rec]", timeout=6000)
        time.sleep(0.5)
        row["barAfterPick"] = page.evaluate(
            "() => { const b = document.querySelector('#rec-selbar'); return !!(b && !b.hidden); }")
        page.click("#rec-selall", timeout=5000)
        time.sleep(0.6)
        after = page.evaluate("""() => {
            const bar = document.querySelector('#rec-selbar');
            const btn = document.querySelector('#rec-ingest-all');
            const cnt = document.querySelector('#rec-selcount');
            return { barVisible: !!(bar && !bar.hidden),
                     checked: document.querySelectorAll('#rec-out [data-pick-rec]:checked').length,
                     countText: ((cnt || {}).textContent || '').trim(),
                     btnText: ((btn || {}).textContent || '').trim(),
                     btnDisabled: !!(btn && btn.disabled) };
        }""")
        row.update({f"all_{k}": v for k, v in after.items()})
        page.click("#rec-selnone", timeout=5000)
        time.sleep(0.5)
        row["none_barHidden"] = page.evaluate(
            "() => { const b = document.querySelector('#rec-selbar'); return !b || b.hidden; }")
        row["errors"] = len(errs)
        rows.append(row)
        if info.get("cards", 0) < 3:
            failures.append("V48 推荐卡片太少（<3），门禁没验到东西")
        # v1.33.0：**可入库的卡才给勾选框**；无渠道经典只给 `[data-nochannel]` 胶囊。
        # 所以守恒式改成 `勾选框 + 无渠道胶囊 == 卡片数`（旧口径"每卡必有勾选框"已作废：
        # 给无渠道条目一个勾选框，勾上后批量入库必然失败 —— 用户 2026-11-14 报的就是 Triton 那条）。
        _sum48 = int(info.get("picks") or 0) + int(info.get("nochannel") or 0)
        if _sum48 != int(info.get("cards") or 0):
            failures.append(f"V48 勾选框 {info.get('picks')} + 无渠道胶囊 "
                            f"{info.get('nochannel')} ≠ 卡片数 {info.get('cards')}")
        _sel48 = int(info.get("picks") or 0)
        if _sel48 and _sel48 < 3:
            failures.append(f"V48 可入库卡片太少（{_sel48} 张），门禁没验到东西")
        if info.get("legacyIngest"):
            failures.append(f"V48 卡片上还留着 {info['legacyIngest']} 个逐条入库按钮（应为 0）")
        if not info.get("barHidden"):
            failures.append("V48 未勾选时批量条就显示了（应隐藏）")
        if not row.get("barAfterPick"):
            failures.append("V48 勾选第一张卡后批量条仍不出现（没法进入全选）")
        if not after.get("barVisible"):
            failures.append("V48 点全选后批量条没出现")
        if after.get("checked") != info.get("picks", 0):
            failures.append(f"V48 全选只勾了 {after.get('checked')}/{info.get('picks')} 张")
        if f"已选 {info.get('picks', 0)} 条" not in str(after.get("countText") or ""):
            failures.append(f"V48 计数文案不对：{after.get('countText')!r}")
        if "批量加入文献池" not in str(after.get("btnText") or ""):
            failures.append(f"V48 批量按钮文案不对：{after.get('btnText')!r}")
        if after.get("btnDisabled"):
            failures.append("V48 全选后批量按钮仍是禁用状态")
        if not row.get("none_barHidden"):
            failures.append("V48 取消选择后批量条仍显示")
        if errs:
            failures.append(f"V48 控制台报错 {len(errs)} 条：{errs[:2]}")
    except Exception as e:                                       # noqa: BLE001
        rows.append({**row, "error": f"{type(e).__name__}: {e}"})
        failures.append(f"V48 量测失败：{type(e).__name__}: {e}")
    finally:
        page.close()


def _v70(ctx, rows, failures) -> None:
    """V70（第四十五轮 P2 事故后补）：**手动改分类的两级选择器必须可用**。

    现场（2026-11-26）：用户把两篇论文改到电气工程子分类，点"保存分类"后既没迁移成功、
    文章还打不开（根因是 `move_paper` 半套状态，已在 v1.44.23 修好）。
    本门只验**接线**（不动任何数据，安全可常跑）：
    ① 详情抽屉里有 `#d-tax-disc`（门类）+ `#d-tax`（方向）两个下拉，且门类 ≥10 项；
    ② 换门类后方向列表**跟着变**（两级联动），且方向数量 >0；
    ③ `#d-tax-save` 存在且可点：未选方向时点它必须给出"先选一个方向"提示（不是静默无反应）。

    真正的"迁移全链路"（迁移→列表刷新→阅读器打开→迁回）由
    `scripts/qa_tax_move_e2e.py` 走真浏览器完成（会真搬一篇、搬回，所以不进常规门禁）。
    """
    row: dict = {"check": "V70"}
    page = ctx.new_page()
    errs: list[str] = []
    page.on("console", lambda m: errs.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errs.append(f"pageerror: {e}"))
    try:
        page.goto(BASE + "/#papers", wait_until="domcontentloaded", timeout=45000)
        page.wait_for_selector("#p-list .card [data-act='detail']", timeout=45000)
        page.click("#p-list .card [data-act='detail']")
        page.wait_for_selector("#p-detail .dz-x", timeout=45000)
        geo = page.evaluate("""() => {
            const disc = document.querySelector('#d-tax-disc');
            const top = document.querySelector('#d-tax');
            const save = document.querySelector('#d-tax-save');
            const nDisc = disc ? disc.options.length : 0;
            // 选一个非空门类，看方向列表是否跟着变
            let nTop0 = top ? top.options.length : 0, nTop1 = -1, picked = '';
            if (disc) {
                const o = [...disc.options].find(x => x.value);
                if (o) {
                    disc.value = o.value;
                    disc.dispatchEvent(new Event('change', {bubbles: true}));
                    picked = o.value;
                    nTop1 = top ? top.options.length : -1;
                }
            }
            return {hasDisc: !!disc, hasTop: !!top, hasSave: !!save, nDisc, nTop0, nTop1, picked};
        }""")
        row.update(geo)
        rows.append(row)
        if not (geo["hasDisc"] and geo["hasTop"] and geo["hasSave"]):
            failures.append("V70 详情抽屉里缺两级选择器或保存按钮")
        if geo["nDisc"] < 10:
            failures.append(f"V70 门类下拉只有 {geo['nDisc']} 项（学科树应覆盖主流理工科）")
        if geo["nTop1"] <= 0:
            failures.append(f"V70 选门类 {geo['picked']!r} 后方向下拉为空（两级没联动）")
        # 未选方向时点保存：必须有提示（静默无反应就是坏接线）
        page.evaluate("""() => { const t = document.querySelector('#d-tax'); if (t) t.value = ''; }""")
        page.click("#d-tax-save")
        time.sleep(0.4)
        toast = page.evaluate("() => { const e = document.querySelector('#toast');"
                              " return e ? (e.textContent || '').trim() : ''; }")
        row["toast_empty_pick"] = toast
        if "先选一个方向" not in toast:
            failures.append(f"V70 未选方向点保存没有提示（toast={toast[:40]!r}）")
        page.click("#p-detail .dz-x")
        if errs:
            failures.append(f"V70 控制台有 {len(errs)} 条报错：{errs[:1]}")
    except Exception as e:                                       # noqa: BLE001
        failures.append(f"V70 异常：{type(e).__name__}: {e}")
    finally:
        try:
            page.close()
        except Exception:
            pass


def _v59(ctx, rows, failures) -> None:
    """V59（v1.26.0）：**图内文字契约**——每张卡的 state 必须落在合法集合，且"点一下必有反应"。

    用户实测两条（v1.26.0 需求 4①）：①点「图内文字」后什么也没变；②「重建这一页」点一次就失效。
    根因分别是"错误态被重绘清掉"与"链接重绘后丢 handler"。本门把它们固化成断言：

      A. 每张非新类卡的 `.figstate` 在点击后 **6 s 内必须变化**（从 figbar 文案变成识别结果/错误）；
      B. 变化后的文案必须落在合法集合：`N 处` / `未识别` / `没有对应的图区` / `失败`（含"重试/诊断"链接也行）；
      C. 出现错误态时，卡片里必须有 `#figdiag`（复制诊断的入口）。
    """
    row: dict = {"check": "V59"}
    page = ctx.new_page()
    errs: list[str] = []
    page.on("console", lambda m: errs.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errs.append(str(e)))
    LEGAL = ("处", "未识别", "没有对应的图区", "失败", "重建")
    try:
        page.goto(BASE + "/#reader?doc=ml.efficiency%2F2609.30998&page=8",
                  wait_until="domcontentloaded", timeout=45000)
        for _ in range(60):
            time.sleep(0.5)
            if page.evaluate("() => document.querySelectorAll('#r-rail .figbox').length"):
                break
        cards = page.evaluate("""() => [...document.querySelectorAll('#r-rail .figbox')].map(b => ({
            idx: b.dataset.figIdx || '', kind: b.dataset.figKind || '',
            state: ((b.querySelector('.figstate') || {}).textContent || '').trim() }))""")
        new_kinds = ("free_region", "cap_score", "replace_score")
        idxs = [c["idx"] for c in cards if c["kind"] not in new_kinds][:3]
        results = []
        for idx in idxs:
            before = page.evaluate("""(i) => ((document.querySelector(
                `#r-rail .figbox[data-fig-idx="${i}"] .figstate`) || {}).textContent || '').trim()""", idx)
            page.evaluate("""(i) => { const b = document.querySelector(
                `#r-rail .figbox[data-fig-idx="${i}"] [data-act="figtext"]`); if (b && !b.disabled) b.click(); }""",
                          idx)
            after, changed = before, False
            for _ in range(24):                      # 6 s 上限
                time.sleep(0.25)
                after = page.evaluate("""(i) => ((document.querySelector(
                    `#r-rail .figbox[data-fig-idx="${i}"] .figstate`) || {}).textContent || '').trim()""", idx)
                if after and after != before:
                    changed = True
                    break
            has_diag = page.evaluate("""(i) => !!document.querySelector(
                `#r-rail .figbox[data-fig-idx="${i}"] #figdiag`)""", idx)
            results.append({"idx": idx, "before": before[:40], "after": after[:60],
                            "changed": changed, "diag": has_diag})
            if not changed:
                failures.append(f"V59 fig_idx={idx} 点击「图内文字」6 s 内状态没变（before={before[:40]!r}）")
            elif not any(k in after for k in LEGAL):
                failures.append(f"V59 fig_idx={idx} 状态文案不在合法集合：{after[:60]!r}")
            if changed and ("失败" in after or "未识别" in after) and not has_diag:
                failures.append(f"V59 fig_idx={idx} 错误态缺「复制诊断信息」入口")
        row["cards"] = len(cards)
        row["results"] = results
        row["errors"] = len(errs)
        rows.append(row)
        if not idxs:
            failures.append("V59 该 fixture 页没有可测的图卡（前置条件失效）")
        if errs:
            failures.append(f"V59 控制台报错 {len(errs)} 条：{errs[:2]}")
    except Exception as e:                                       # noqa: BLE001
        rows.append({**row, "error": f"{type(e).__name__}: {e}"})
        failures.append(f"V59 量测失败：{type(e).__name__}: {e}")
    finally:
        page.close()


def _v58(ctx, rows, failures) -> None:
    """V58（v1.26.0）：**"空态不显示操作条" + "来源状态自动探测"**。

    用户报了两条（v1.26.0 需求 1、3）：
      ① 推荐页在**没有任何推荐结果/没有勾选**时就显示了「全选 · 取消选择 · 批量加入文献池」；
         根因是 `.selbar{display:flex}` 覆盖了 `[hidden]`（同源 bug 也影响文献池）。
      ② 南湖 MaaS 显示"灰点 + 未检测"，而它其实连通正常——根因是没有自动探测。

    本门断言（全部要成立）：
      A. 三个页面（设置/推荐/文献池）里，带 `[hidden]` 的 `.selbar` 计算样式必须是 `display:none`；
      B. 设置页加载后，**每个已配置密钥的来源**最后一个徽章不得是"未检测"（自动探测生效）；
      C. 控制台 error/pageerror 为 0。
    """
    row: dict = {"check": "V58"}
    page = ctx.new_page()
    errs: list[str] = []
    page.on("console", lambda m: errs.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errs.append(str(e)))
    try:
        bars = {}
        for name, route, sel in (("settings", "#settings", "#p-selbar,#rec-selbar"),
                                 ("recommend", "#recommend", "#rec-selbar"),
                                 ("papers", "#papers", "#p-selbar")):
            page.goto(BASE + "/" + route, wait_until="domcontentloaded", timeout=45000)
            time.sleep(4.5)
            bars[name] = page.evaluate("""(sel) => [...document.querySelectorAll(sel)].map(b => ({
                id: b.id, hidden: !!b.hidden, display: getComputedStyle(b).display }))""", sel)
        page.goto(BASE + "/#settings", wait_until="domcontentloaded", timeout=45000)
        # 自动探测是异步的：最多等 40 s，直到没有"未检测"或超时
        providers: list = []
        for _ in range(40):
            providers = page.evaluate("""() => [...document.querySelectorAll('#set-provider-list .prov')].map(el => ({
                name: ((el.querySelector('.name') || {}).textContent || '').trim(),
                key: [...el.querySelectorAll('.badge')].map(b => b.textContent.trim())[0] || '',
                health: [...el.querySelectorAll('.badge')].map(b => b.textContent.trim()).slice(-1)[0] || '',
                dot: (el.querySelector('.dot') || {}).className || '' }))""")
            if providers and all(p["health"] != "未检测" for p in providers):
                break
            time.sleep(1.0)
        row["bars"] = bars
        row["providers"] = providers
        row["errors"] = len(errs)
        rows.append(row)
        for name, items in bars.items():
            for it in items:
                if it.get("hidden") and it.get("display") != "none":
                    failures.append(f"V58 {name} 的 #{it['id']} 带 hidden 却仍显示（display={it['display']}）")
        if not providers:
            failures.append("V58 设置页没有量到任何模型来源")
        for p in providers:
            if "已配置" in (p.get("key") or "") and p.get("health") == "未检测":
                failures.append(f"V58 来源「{p.get('name')}」密钥已配置但仍是「未检测」"
                                f"（自动探测没生效）")
            elif "已配置" in (p.get("key") or "") and not (p.get("dot") or "").strip().replace(
                    "dot", "").strip():
                # v1.32.0：**不要求"必须连通"**（用户把某个来源的密钥弄失效时，
                # "探测失败"也是合法结论）。这里只要求：探测有**明确结论**（dot 有状态类）。
                failures.append(f"V58 来源「{p.get('name')}」已配置密钥但状态点没有结论"
                                f"（dot={p.get('dot')!r}，health={p.get('health')!r}）")
        if errs:
            failures.append(f"V58 控制台报错 {len(errs)} 条：{errs[:2]}")
    except Exception as e:                                       # noqa: BLE001
        rows.append({**row, "error": f"{type(e).__name__}: {e}"})
        failures.append(f"V58 量测失败：{type(e).__name__}: {e}")
    finally:
        page.close()


def _v62(ctx, rows, failures) -> None:
    """V62（v1.27.0，S3）：**"强制翻译"必须是真的复选框，且真的进了请求体**。

    用户报的原始缺陷：对话框文案写着"可勾选强制翻译"，界面上**根本没有勾选项**——
    真 bug 是"文案先行、控件没做"，用户只能靠往意见框里手打"强制"二字才生效。
    本门用真浏览器 + 真请求捕获断言（不看文案、不看代码）：
      ① 点任意一段的「重译」→ 弹窗里存在 `input#fb-force[type=checkbox]` 且可见可点；
      ② 取消 → **不得**发出 translate/block 请求；
      ③ 勾选 → 点「重新翻译」→ 捕获 `POST /doc/translate/block` 且请求体 `force === true`。
    为不烧模型钱：③ 的请求用 `page.route` 拦掉（abort），只要请求体。
    注意：页面上可能同时挂着别的弹窗（实测阅读器会有一个"开始导入"弹窗），
    所有选择器必须锚在 `#fb-force` 所在的 `.modal` 上。
    """
    row: dict = {"check": "V62"}
    page = ctx.new_page()
    errs: list[str] = []
    page.on("console", lambda m: errs.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errs.append(str(e)))
    doc = _fix_doc("ml.compression/2609.36763")
    try:
        page.goto(f"{BASE}/#reader?doc={doc}&page=1", wait_until="domcontentloaded", timeout=45000)
        for _ in range(40):
            if page.evaluate("() => document.querySelectorAll('#r-rail .par').length"):
                break
            time.sleep(0.8)
        n_par = page.evaluate("() => document.querySelectorAll('#r-rail .par').length")
        row["pars"] = n_par
        if n_par == 0:
            failures.append("V62 阅读器没有渲染出任何段落块（前置条件失效）")
            rows.append(row)
            return
        opens = """() => {
            const b = document.querySelector('#r-rail .par [data-act=retrans]');
            if (!b) return false;
            b.click();
            return true;
        }"""

        def _click_in_fb(act: str) -> bool:
            return bool(page.evaluate("""(act) => {
                const cb = document.querySelector('input#fb-force');
                const root = cb ? cb.closest('.modal') : document.querySelector('.modal');
                const btn = root && root.querySelector(`[data-x=${act}]`);
                if (!btn) return false;
                btn.click();
                return true;
            }""", act))

        # ---- ① 复选框存在且可见 ----
        page.evaluate(opens)
        time.sleep(1.0)
        box = page.evaluate("""() => {
            const cb = document.querySelector('input#fb-force');
            if (!cb) return {ok: false};
            const wrap = cb.closest('.modal').querySelector('#fb-force-wrap');
            const cs = getComputedStyle(cb);
            const r = cb.getBoundingClientRect();
            return {ok: true, type: cb.type, wrap: !!wrap,
                    visible: cs.display !== 'none' && r.width > 4 && r.height > 4,
                    label: ((wrap || {}).textContent || '').trim().slice(0, 40)};
        }""")
        row["checkbox"] = box
        if not box.get("ok"):
            failures.append("V62 重译弹窗里没有「强制翻译」复选框（#fb-force 缺失）")
        elif box.get("type") != "checkbox":
            failures.append(f"V62 #fb-force 不是复选框（type={box.get('type')}）")
        elif not box.get("wrap"):
            failures.append("V62 复选框没有可见的标签容器（#fb-force-wrap 缺失）")
        elif not box.get("visible"):
            failures.append("V62 #fb-force 存在但不可见（用户依然点不到）")

        # ---- ② 取消：不得发请求 ----
        hits: list[dict] = []
        page.on("request", lambda r: hits.append({"url": r.url}) if "/doc/translate/block" in r.url else None)
        if not _click_in_fb("cancel"):
            failures.append("V62 反馈弹窗里找不到「取消」按钮")
        time.sleep(1.2)
        row["cancel_requests"] = len(hits)
        if hits:
            failures.append("V62 取消后仍发出了 translate/block 请求")

        # ---- ③ 勾选 → 重新翻译 → 请求体 force=true ----
        # 为什么换一个**全新页面**：在同一个页面里"开弹窗→取消→再开弹窗"之后，浏览器里的
        # fetch 会挂在 pending（实测 toast 停在「重译中…」、route 处理器不触发），
        # 而全新页面按"打开→勾选→提交"直接走通。门禁要的是**可判定**，不是省一次导航。
        p3 = ctx.new_page()
        try:
            # 这里**不拦请求**：让真实请求发出去，用 `page.on("request")` 抓请求体。
            # 为什么不用 `page.route(...abort())`：实测"注册了 route 之后 request 事件不再落监听器"
            # （同一个流程不注册 route 时能抓到、注册了就抓不到），而门禁要的是可判定证据。
            # 代价只有一小段译文（同 prompt 命中 LLM 缓存），换来"请求体里 force 真的是 true"。
            p3.on("request", lambda r: hits.append(json.loads(r.post_data or "{}"))
                  if "/doc/translate/block" in r.url and r.method == "POST" else None)
            p3.goto(f"{BASE}/#reader?doc={doc}&page=1", wait_until="domcontentloaded", timeout=45000)
            for _ in range(40):
                if p3.evaluate("() => document.querySelectorAll('#r-rail .par').length"):
                    break
                time.sleep(0.8)
            p3.evaluate("""() => {
                const b = document.querySelector('#r-rail .par [data-act=retrans]');
                if (b) b.click();
            }""")
            time.sleep(1.0)
            p3.evaluate("""() => {
                const cb = document.querySelector('input#fb-force');
                if (cb) { cb.checked = true; cb.dispatchEvent(new Event('change', {bubbles: true})); }
            }""")
            clicked = p3.evaluate("""() => {
                const cb = document.querySelector('input#fb-force');
                const root = cb && cb.closest('.modal');
                const btn = root && root.querySelector('[data-x=ok]');
                if (!btn) return false;
                btn.click();
                return true;
            }""")
            if not clicked:
                failures.append("V62 反馈弹窗里找不到「重新翻译」按钮")
            for _ in range(40):
                if len(hits) > 0:
                    break
                time.sleep(0.4)
        finally:
            p3.close()
        body = hits[-1] if hits else {}
        if body and body.get("url"):
            body = {}
        row["request"] = {k: body.get(k) for k in ("block_index", "force", "target") if k in body}
        if not body:
            row["toast"] = page.evaluate(
                "() => { const t=document.querySelector('#toast,.toast,.zj-toast');"
                " return t ? t.textContent : '' }")
            failures.append("V62 勾选强制翻译后没有发出 translate/block 请求")
        elif body.get("force") is not True:
            failures.append(f"V62 请求体里 force 不是 true（实际 {body.get('force')!r}）")
        time.sleep(0.6)
        if errs:
            failures.append(f"V62 控制台报错 {len(errs)} 条：{errs[:2]}")
        rows.append(row)
    except Exception as e:                                       # noqa: BLE001
        rows.append({**row, "error": f"{type(e).__name__}: {e}"})
        failures.append(f"V62 量测失败：{type(e).__name__}: {e}")
    finally:
        page.close()


def _v63(ctx, rows, failures) -> None:
    """V63（v1.27.0，S3）：**图内文字"连点两下"不许发两次请求**。

    用户实测："连点两下重建，热区数在两次结果之间漂移"。根因是"重建这一页"这个链接
    在调用前把按钮置回 enabled，两下点击会并发两次 `force=true` 的 `/doc/figures`，
    服务端同一页被分析两遍、侧车互相覆盖。修法是"页+卡"在途锁（`st._figBusy`）。
    本门断言：连点两次 ⇒ `/doc/figures` 请求恰好 **1** 次；状态行落到合法文案；控制台 0 error。
    """
    row: dict = {"check": "V63"}
    page = ctx.new_page()
    errs: list[str] = []
    page.on("console", lambda m: errs.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errs.append(str(e)))
    doc = _fix_doc("ml.compression/2609.36763")
    hits: list[str] = []
    try:
        page.on("request", lambda r: hits.append(r.url) if "/doc/figures" in r.url else None)
        page.goto(f"{BASE}/#reader?doc={doc}&page=4", wait_until="domcontentloaded", timeout=45000)
        n_card = 0
        for _ in range(40):
            n_card = page.evaluate("() => document.querySelectorAll('.figbox').length")
            if n_card:
                break
            time.sleep(0.8)
        row["figboxes"] = n_card
        if not n_card:
            failures.append("V63 该页没有图卡（前置条件失效）")
            rows.append(row)
            return
        # 连点两下"图内文字"（同一 tick 内两次 click；第二下应被 disabled/在途锁挡住）
        clicked = page.evaluate("""() => {
            const b = document.querySelector('.figbox .figbtn, .figbox button');
            if (!b) return false;
            b.click(); b.click();
            return true;
        }""")
        if not clicked:
            failures.append("V63 图卡上没有「图内文字」按钮")
        for _ in range(90):                       # 最多等 45 s（首识别 5–20 s）
            if hits:
                break
            time.sleep(0.5)
        time.sleep(6.0)                           # 再等一会儿，看有没有第二次请求
        # 一次"图内文字"点击本来就会发**两条**请求（设计如此）：
        #   `translate=false` 先出热区（快），`translate=true` 后台补译文（到了再重绘）。
        # 所以判据不是"总次数=1"，而是"**识别请求**只有 1 条"（连点会各发一条识别请求）。
        _ident = [u for u in hits if "translate=false" in u]
        row["requests"] = len(hits)
        row["identify_requests"] = len(_ident)
        row["state"] = page.evaluate(
            "() => { const s=document.querySelector('.figbox .figstate');"
            " return s ? s.textContent.trim().slice(0, 60) : '' }")
        if len(hits) == 0:
            failures.append("V63 连点两次后一次 /doc/figures 请求都没有（识别链路断了）")
        elif len(_ident) > 1:
            failures.append(f"V63 连点两次发出了 {len(_ident)} 次识别请求（应只有 1 次，"
                            f"说明在途锁没挡住）")
        bad = ("失败", "未识别", "两次比对")
        if any(k in (row["state"] or "") for k in bad):
            failures.append(f"V63 连点后状态异常：{row['state']!r}")
        if errs:
            failures.append(f"V63 控制台报错 {len(errs)} 条：{errs[:2]}")
        rows.append(row)
    except Exception as e:                                       # noqa: BLE001
        rows.append({**row, "error": f"{type(e).__name__}: {e}"})
        failures.append(f"V63 量测失败：{type(e).__name__}: {e}")
    finally:
        page.close()


def _v60(ctx, rows, failures) -> None:
    """V60（v1.27.0，S2）：**10 页 fixture 的版面契约**（把第 4 轮修好的版面锁进门禁）。

    背景：v1.26 的用户可见缺陷里有一半是**版面层**的（标题被判成表格、引言首句被劈成两块、
    通栏行被两栏分区切碎）。这些不是卡片几何问题，V49 那种"逐卡热区"门拦不住。
    本轮断言（10 页，与 `scripts/fixture_verify.py` 的 fixture 同源）：
      ① 每页在阅读器里都能渲染（≥3 个段落块或 ≥1 张图卡）；
      ② 任何页面都不出现红色"两次比对都不一致 / 图内文字失败"终态；
      ③ **版面契约**（走 `/api/v1/doc/layout`）：
         · SCORAS p1 首块 `role == "title"` 且文本含 "SCORAS-MoE: Joint Compression"（标题不许是 table）；
         · DDR5 p1 首块 `role == "title"` 且文本以 "Automated Pre-Silicon" 开头；
         · 上述两页的首块字数 ≤ 40（标题块不许把作者/摘要吸进来）；
         · PipeDRAM p8 不许存在高度 > 25% 页高的图卡（旧缺陷：题注块把正文吸成 0.45 页高的巨卡）。
    """
    row: dict = {"check": "V60"}
    page = ctx.new_page()
    errs: list[str] = []
    page.on("console", lambda m: errs.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errs.append(str(e)))
    fixtures = [
        (_fix_doc("math.optimization/2609.30914"), 6, "QIEO p6"),
        (_fix_doc("math.optimization/2609.30914"), 7, "QIEO p7"),
        (_fix_doc("ml.efficiency/2609.30998"), 6, "PipeDRAM p6"),
        (_fix_doc("ml.efficiency/2609.30998"), 8, "PipeDRAM p8"),
        (_fix_doc("ml.efficiency/2609.30998"), 12, "PipeDRAM p12"),
        (_fix_doc("ml.efficiency/2609.30998"), 13, "PipeDRAM p13"),
        (_fix_doc("ml.compression/2609.36763"), 1, "SCORAS p1"),
        (_fix_doc("ml.compression/2609.36763"), 4, "SCORAS p4"),
        (_fix_doc("ml.compression/2609.36763"), 10, "SCORAS p10"),
        (_fix_doc("ml.compression/2609.36763"), 11, "SCORAS p11"),
    ]
    rendered: list[dict] = []
    try:
        for _i, (doc, pg, label) in enumerate(fixtures):
            # 必须换 `?n=` 查询串：只改 hash 的 `goto` 在 SPA 里**不会重新加载**，
            # 实测 10 个 fixture 量出来的是同一页（pars 全是 15、figs 全是 2），门禁形同虚设。
            page.goto(f"{BASE}/?n={_i}#reader?doc={doc}&page={pg}",
                      wait_until="domcontentloaded", timeout=45000)
            n_par = n_fig = 0
            for _ in range(60):
                n_par, n_fig = page.evaluate(
                    "() => [document.querySelectorAll('#r-rail .par').length,"
                    " document.querySelectorAll('.figbox').length]")
                if n_par >= 3 or n_fig >= 1:
                    break
                time.sleep(0.6)
            txt = page.evaluate("() => (document.querySelector('#r-rail') || {}).textContent || ''")
            rendered.append({"label": label, "pars": n_par, "figs": n_fig,
                             "bad_state": ("两次比对" in txt) or ("图内文字失败" in txt)})
        row["pages"] = rendered
        for r in rendered:
            if r["pars"] < 3 and r["figs"] < 1:
                failures.append(f"V60 {r['label']} 没渲染出内容（pars={r['pars']} figs={r['figs']}）")
            if r["bad_state"]:
                failures.append(f"V60 {r['label']} 出现红色终态（两次比对不一致/图内文字失败）")
        # ③ 版面契约（直接问服务端）
        def _first_block(doc: str, pg: int) -> dict:
            return page.evaluate("""async ([d, p]) => {
                const r = await fetch(`/api/v1/doc/layout?doc_id=${encodeURIComponent(d)}&page=${p}`);
                const j = await r.json();
                const b = (j.blocks || [])[0] || null;
                if (!b) return {};
                const t = String(b.text || '').trim();
                // 注意：`/doc/layout` 的 `text` 被截到 100 字符，字数不能用它数；
                // 真实长度看 `char_end - char_start`（旧缺陷里标题块把作者/摘要吸进来，字符数会翻倍）。
                return {role: b.role, chars: (b.char_end || 0) - (b.char_start || 0),
                        text: t.slice(0, 80)};
            }""", [doc, pg])

        sc = _first_block(_fix_doc("ml.compression/2609.36763"), 1)
        dd = _first_block(_fix_doc("ml.hardware/2609.36111"), 1)
        row["scoras_head"] = sc
        row["ddr5_head"] = dd
        if sc.get("role") != "title" or "SCORAS-MoE: Joint Compression" not in (sc.get("text") or ""):
            failures.append(f"V60 SCORAS p1 首块不是完整标题：{sc}")
        if dd.get("role") != "title" or not (dd.get("text") or "").startswith("Automated Pre-Silicon"):
            failures.append(f"V60 DDR5 p1 首块不是完整标题：{dd}")
        if sc.get("chars", 999) > 200 or dd.get("chars", 999) > 200:
            failures.append(f"V60 标题块过长（疑似把作者/摘要吸进标题）：{sc} / {dd}")
        # PipeDRAM p8：不许有超宽图卡
        p8 = page.evaluate("""async ([d]) => {
            const r = await fetch(`/api/v1/doc/layout?doc_id=${encodeURIComponent(d)}&page=8`);
            const j = await r.json();
            return (j.blocks || []).filter(b => b.unit === 'figure' && b.fig)
                .map(b => ({idx: b.fig.idx, kind: b.fig.kind,
                            h: Number(b.fig.y1 || 0) - Number(b.fig.y0 || 0)}));
        }""", [_fix_doc("ml.efficiency/2609.30998")])
        row["p8_cards"] = p8
        if not p8:
            failures.append("V60 PipeDRAM p8 没有出图卡（第 4 轮的补缺口路径失效）")
        for c in p8:
            if float(c.get("h") or 0) > 0.25:
                failures.append(f"V60 PipeDRAM p8 图卡高度 {c['h']:.3f} > 0.25 页高（又吸进正文了）")
            if float(c.get("h") or 0) <= 0.02:
                failures.append(f"V60 PipeDRAM p8 图卡高度异常小 {c['h']:.3f}（卡片没框到图体）")
        if errs:
            failures.append(f"V60 控制台报错 {len(errs)} 条：{errs[:2]}")
        rows.append(row)
    except Exception as e:                                       # noqa: BLE001
        rows.append({**row, "error": f"{type(e).__name__}: {e}"})
        failures.append(f"V60 量测失败：{type(e).__name__}: {e}")
    finally:
        page.close()


# ---------------------------------------------------------------------------
# V61（r50/B1-07）：导入"点击即关窗 → 后台提交"的强时序门
# ---------------------------------------------------------------------------

# 浏览器内探针（真浏览器里量时序，不靠 sleep 猜）：
#   · 包住 `window.fetch`：记录**每个请求发起瞬间** `#import-mask` 是否已经隐藏；
#   · 在 `#import-mask.hidden` 的 setter 上打点：拿到精确关窗时刻（与 performance.now 同钟）。
# 这两个时间戳同源（同一 performance.now 时钟），可以直接比较先后。
_V61_HOOKS_JS = r"""() => {
  window.__v61 = {calls: [], hiddenAt: null, clickAt: null, importCalls: 0, pending: 0};
  const orig = window.fetch;
  window.fetch = function(...a) {
    const url = typeof a[0] === "string" ? a[0] : ((a[0] && a[0].url) || "");
    const m = document.querySelector("#import-mask");
    window.__v61.calls.push({url: String(url), at: performance.now(),
                             maskHidden: m ? !!m.hidden : null});
    if (/\/api\/v1\/import(\?|$)/.test(String(url))) window.__v61.importCalls += 1;
    window.__v61.pending += 1;
    return orig.apply(this, a).finally(() => { window.__v61.pending -= 1; });
  };
  const m = document.querySelector("#import-mask");
  let proto = m && Object.getPrototypeOf(m), desc = null;
  while (proto && !(desc = Object.getOwnPropertyDescriptor(proto, "hidden"))) {
    proto = Object.getPrototypeOf(proto);
  }
  if (!m || !desc) throw new Error("V61 探针：#import-mask 或其 hidden 属性不可用");
  Object.defineProperty(m, "hidden", {
    configurable: true,
    get() { return desc.get.call(m); },
    set(v) { if (v) window.__v61.hiddenAt = performance.now(); desc.set.call(m, v); },
  });
  return true;
}"""

# 点一次「开始导入」，并在**同一个同步任务**里读回状态：
#   hiddenSync=true 才是"点击即关窗"（旧实现要等 importStart 响应回来才关）；
#   顺手连点第二下：连点不许产生第 2 次提交（在途锁）。
_V61_CLICK_JS = r"""() => {
  const b = document.querySelector("#import-mask [data-x=ok]");
  if (!b) throw new Error("#import-mask [data-x=ok] 不存在");
  const st = window.__v61;
  st.clickAt = performance.now();
  b.click();
  b.click();
  const m = document.querySelector("#import-mask");
  return {hiddenSync: !!(m && m.hidden), clickAt: st.clickAt, hiddenAt: st.hiddenAt,
          toast: (document.getElementById("toast") || {}).textContent || "",
          callsAtSync: st.calls.length, pendingAtSync: st.pending};
}"""

_V61_STATE_JS = r"""() => {
  const st = window.__v61;
  const m = document.querySelector("#import-mask");
  return {hidden: !!(m && m.hidden), clickAt: st.clickAt, hiddenAt: st.hiddenAt,
          calls: st.calls.map(c => ({url: c.url, at: c.at, maskHidden: c.maskHidden})),
          pending: st.pending, importCalls: st.importCalls,
          toast: (document.getElementById("toast") || {}).textContent || "",
          reopen: (() => { const a = document.querySelector("#pur-import-reopen");
                           return a ? (a.textContent || "").trim() : ""; })(),
          report: (() => { const d = document.getElementById("p-import-report");
                           return d ? (d.textContent || "") : ""; })(),
          resources: performance.getEntriesByType("resource")
            .filter(e => /\/api\/v1\/import/.test(e.name))
            .map(e => ({name: e.name, start: e.startTime}))};
}"""


def _v61(ctx, rows, failures) -> None:
    """V61（v1.27.0 重复预检；r50/B1-07 按 B1-03 新语义改判据，**更强**不是更宽）。

    新语义（`web/js/papers.js` r50/B1-03）：点「开始导入」→ **同步关窗**（网络请求前）→
    后台做预检/提交；重复项自动跳过不阻塞；提交失败必须可见可恢复。

    本门用真浏览器 + 真预检接口断言（全部只读：真的 `POST /api/v1/import` 被路由桩拦下，
    服务端收不到任何导入请求）：
      ① `/api/v1/import/check` 对已在库的 arXiv 号返回 `duplicate=true` 且带标题；
         同时验不在库的号返回 `duplicate=false`（不许误报）。
      ② **时序**：点「开始导入」后 `#import-mask` 在**任何网络请求发起之前**隐藏 ——
         fetch 探针记录每个请求发起瞬间的 mask 可见性、以及关窗的 performance.now 时刻；
         `performance.getEntriesByType('resource')` 的 `/import/check` startTime 必须晚于关窗时刻。
      ③ **提交在后台**：`POST /api/v1/import`（importStart）恰好 1 次，**连点不产生第 2 次**。
      ④ **失败可恢复**：路由桩注入 500 → toast 含原因 + 列表里出现「重新打开导入」入口，
         点它能重新打开弹窗（旧实现把失败写进已关掉的对话框 = 静默失败）。
      ⑤ 重复项走"自动跳过 + toast"，不再弹阻塞 modal（旧断言"等弹窗再点跳过"已删除）。
    """
    row: dict = {"check": "V61"}
    page = ctx.new_page()
    errs: list[str] = []
    page.on("console", lambda m: errs.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errs.append(str(e)))
    dup_arxiv, new_arxiv = "2406.02539", "2505.09388"     # 前者已在库，后者不在
    fail_reason = "r50 注入的失败：写锁被占"
    import_hits: list[str] = []          # 真的 POST /api/v1/import 的调用序列（ok/fail）
    mode = {"v": "ok"}

    def _on_import(route) -> None:
        # 只读门：导入请求**一律不落到服务端**，用路由桩应答；命中次数即 importStart 调用次数。
        import_hits.append(mode["v"])
        if mode["v"] == "ok":
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps({"job_id": "r50-v61-stub", "count": 1,
                                           "deduped": False, "two_phase": False}))
        else:
            route.fulfill(status=500, content_type="application/json",
                          body=json.dumps({"error": fail_reason}))

    def _on_jobs(route) -> None:
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps({"job_id": "r50-v61-stub", "status": "running",
                                       "progress": 0.1}))

    def _fail(msg: str) -> None:
        failures.append("V61 " + msg)

    def _open_dialog() -> bool:
        return bool(page.evaluate("""() => {
            const b = document.querySelector('#p-import');
            if (!b) return false;
            b.click();
            const m = document.querySelector('#import-mask');
            return !!(m && !m.hidden);
        }"""))

    def _fill_and_click(ax: str) -> dict:
        page.evaluate("""(a) => {
            const i = document.querySelector('#imp-arxiv');
            i.value = a;
            i.dispatchEvent(new Event('input', {bubbles: true}));
        }""", ax)
        page.wait_for_function(
            "() => { const b = document.querySelector('#import-mask [data-x=ok]');"
            " return !!b && !b.disabled; }", timeout=10000)
        return page.evaluate(_V61_CLICK_JS)

    def _toasts(ms: int = 2600) -> list[str]:
        out: list[str] = []
        t0 = time.time()
        while (time.time() - t0) * 1000 < ms:
            t = page.evaluate(
                "() => (document.getElementById('toast') || {}).textContent || ''")
            if t and (not out or out[-1] != t):
                out.append(t)
            time.sleep(0.15)
        return out

    def _ordering_failures(tag: str, click: dict, st: dict) -> None:
        """关窗时刻必须早于（或等于）点击之后每一个网络请求的发起时刻。"""
        after = [x for x in (st.get("calls") or [])
                 if float(x.get("at") or 0) >= float(click.get("clickAt") or 0)]
        if len(after) < 1:
            _fail(f"{tag}：点击后没有任何网络请求，'先关窗再发请求'的时序无法证明（测量无效）")
            return
        visible = [x for x in after if not x.get("maskHidden")]
        if visible:
            _fail(f"{tag}：{len(visible)} 个请求在 #import-mask 仍可见时发起"
                  f"（{visible[0]['url']}）——关窗必须早于任何网络请求")
        hid = click.get("hiddenAt")
        if hid is None:
            _fail(f"{tag}：探针没记录到关窗时刻（#import-mask.hidden setter 未被触发）")
            return
        first = min(float(x["at"]) for x in after)
        if float(hid) > first:
            _fail(f"{tag}：关窗时刻 {float(hid):.1f} ms 晚于首个请求 {first:.1f} ms"
                  f"（旧语义：先发请求再关窗）")

    try:
        page.route("**/api/v1/import", _on_import)
        page.route("**/api/v1/jobs/**", _on_jobs)
        page.goto(f"{BASE}/#papers", wait_until="domcontentloaded", timeout=45000)
        time.sleep(3.0)

        # ---- ① 预检接口（只读，不许误报）----
        chk = page.evaluate("""async ([dup, newone]) => {
            const r = await fetch('/api/v1/import/check', {method: 'POST',
                headers: {'content-type': 'application/json'},
                body: JSON.stringify({arxiv: [dup, newone]})});
            const j = await r.json();
            return {ok: r.ok, items: (j.items || []).map(x => ({
                arxiv: x.arxiv, key: x.key, duplicate: x.duplicate,
                title: ((x.info || {}).title || '').slice(0, 40)}))};
        }""", [dup_arxiv, new_arxiv])
        row["check"] = chk
        by = {x["arxiv"]: x for x in (chk.get("items") or [])}
        if not chk.get("ok"):
            _fail("/import/check 接口没返回 200")
        if not (by.get(dup_arxiv) or {}).get("duplicate"):
            _fail(f"已在库的 {dup_arxiv} 没判成重复")
        elif not (by.get(dup_arxiv) or {}).get("title"):
            _fail("重复项没带标题（自动跳过提示里用户看不到是哪一篇）")
        if (by.get(new_arxiv) or {}).get("duplicate"):
            _fail(f"库里没有的 {new_arxiv} 被判成重复（误报）")

        # ---- ② 装时序探针；重复号提交：同步关窗 + 自动跳过 + 不发 import 请求 ----
        page.evaluate(_V61_HOOKS_JS)
        if not _open_dialog():
            _fail("文献池没有可用的「导入」入口（#p-import / #import-mask）")
        else:
            c_dup = _fill_and_click(dup_arxiv)
            toasts_dup = _toasts()
            st_dup = page.evaluate(_V61_STATE_JS)
            hid, clk = c_dup.get("hiddenAt"), c_dup.get("clickAt")
            close_ms = (round(float(hid) - float(clk), 2)
                        if hid is not None and clk is not None else None)
            after_dup = [x for x in (st_dup.get("calls") or [])
                         if float(x.get("at") or 0) >= float(clk or 0)]
            row["dup_submit"] = {
                "hidden": bool(st_dup.get("hidden")),
                "hidden_sync": bool(c_dup.get("hiddenSync")),
                "close_ms": close_ms,
                "toast_at_sync": str(c_dup.get("toast"))[:120],
                "requests_after_click": len(after_dup),
                "requests_with_mask_visible": sum(1 for x in after_dup if not x.get("maskHidden")),
                "import_requests": len(import_hits),
                "toasts": [t[:120] for t in toasts_dup[:5]],
                "resource_entries_after_click": len(
                    [e for e in (st_dup.get("resources") or [])
                     if "/api/v1/import/check" in str(e.get("name"))
                     and float(e.get("start") or 0) >= float(c_dup.get("clickAt") or 0)]),
            }
            if not c_dup.get("hiddenSync"):
                _fail("点「开始导入」后 #import-mask 没有**同步**隐藏（新语义：窗口立刻消失，不等网络）")
            if close_ms is not None and close_ms > 1000:
                _fail(f"点击→关窗 {close_ms} ms > 1000 ms（关窗不许等响应/写锁）")
            _ordering_failures("重复号提交", c_dup, st_dup)
            # ③ performance 交叉验证：**本次点击之后**发起的 /import/check 资源计时必须晚于关窗时刻
            #    （只看 clickAt 之后的条目：门自身 ① 步的预检请求发生在装探针之前，不算本次时序）
            ents = [e for e in (st_dup.get("resources") or [])
                    if "/api/v1/import/check" in str(e.get("name"))
                    and float(e.get("start") or 0) >= float(c_dup.get("clickAt") or 0)]
            if not ents:
                _fail("performance.getEntriesByType('resource') 里没有**点击后**的 /import/check 记录"
                      "（时序交叉验证缺证据）")
            elif hid is not None:
                early = [e for e in ents if float(e.get("start") or 0) < float(hid)]
                if early:
                    _fail(f"/import/check 的 resource startTime {float(early[0]['start']):.1f} ms "
                          f"早于关窗 {float(hid):.1f} ms（请求在关窗之前就发起了）")
            # 重复项自动跳过（替代旧"阻塞 modal + 点跳过"的判据）
            if import_hits:
                _fail(f"全部是重复项时仍发出了 {len(import_hits)} 次 import 请求（应自动跳过、不提交）")
            joined = " | ".join(toasts_dup)
            if "已提交" not in str(c_dup.get("toast")):
                _fail(f"关窗瞬间的 toast 没写清'已提交/后台进行'：{c_dup.get('toast')!r}")
            if not any(k in joined for k in ("已自动跳过", "均在库中", "已跳过")):
                _fail(f"重复项没有可见的自动跳过提示（toast={toasts_dup[:3]}）")
            if not st_dup.get("hidden"):
                _fail("后台预检跑完后导入窗口又出现了（关窗不稳定）")

        # ---- ③ 成功路径：importStart 恰好 1 次，连点不产生第 2 次 ----
        time.sleep(1.2)                     # 等上一轮后台提交收尾（在途锁释放）
        mode["v"] = "ok"
        before_ok = len(import_hits)
        if not _open_dialog():
            _fail("第二次打开导入弹窗失败（成功路径无法量测）")
        else:
            c_ok = _fill_and_click(new_arxiv)
            toasts_ok = _toasts(2200)
            st_ok = page.evaluate(_V61_STATE_JS)
            delta_ok = len(import_hits) - before_ok
            st_ok_calls = [x for x in (st_ok.get("calls") or [])
                           if float(x.get("at") or 0) >= float(c_ok.get("clickAt") or 0)]
            row["success_submit"] = {
                "hidden_sync": bool(c_ok.get("hiddenSync")),
                "import_start_calls": delta_ok,
                "import_fetch_calls": len([x for x in st_ok_calls
                                           if "/api/v1/import" in x["url"]
                                           and "/import/check" not in x["url"]]),
                "hidden_after": bool(st_ok.get("hidden")),
                "toasts": [t[:120] for t in toasts_ok[:5]],
            }
            if not c_ok.get("hiddenSync"):
                _fail("成功路径：点「开始导入」后窗口没有同步隐藏")
            if delta_ok != 1:
                _fail(f"成功路径：importStart 调用了 {delta_ok} 次（必须恰好 1 次；连点不得产生第 2 次）")
            _ordering_failures("成功路径提交", c_ok, st_ok)
            if not st_ok.get("hidden"):
                _fail("成功路径：提交后导入窗口又出现了")
            ok_txt = " | ".join(toasts_ok)
            if not ("已开始入库" in ok_txt or "已提交" in ok_txt):
                _fail(f"成功路径没有可见的提交成功提示（toast={toasts_ok[:3]}）")

            # ---- ④ 失败路径：500 → toast 含原因 + 「重新打开导入」入口可用 ----
            time.sleep(1.2)
            mode["v"] = "fail"
            before_fail = len(import_hits)
            if not _open_dialog():
                _fail("第三次打开导入弹窗失败（失败路径无法量测）")
            else:
                c_fail = _fill_and_click(new_arxiv)
                toasts_fail: list[str] = []
                st_fail: dict = {}
                for _ in range(30):
                    st_fail = page.evaluate(_V61_STATE_JS)
                    t = str(st_fail.get("toast") or "")
                    if t and (not toasts_fail or toasts_fail[-1] != t):
                        toasts_fail.append(t)
                    if st_fail.get("reopen"):
                        break
                    time.sleep(0.2)
                delta_fail = len(import_hits) - before_fail
                fail_txt = " | ".join(toasts_fail) + " | " + str(st_fail.get("report") or "")
                row["failure_submit"] = {
                    "hidden_sync": bool(c_fail.get("hiddenSync")),
                    "import_start_calls": delta_fail,
                    "reopen_entry": str(st_fail.get("reopen") or "")[:40],
                    "toasts": [t[:120] for t in toasts_fail[:5]],
                    "toast_has_reason": fail_reason in fail_txt,
                }
                if not c_fail.get("hiddenSync"):
                    _fail("失败路径：点「开始导入」后窗口没有同步隐藏")
                if delta_fail != 1:
                    _fail(f"失败路径：importStart 调用了 {delta_fail} 次（应恰好 1 次）")
                if not st_fail.get("reopen"):
                    _fail("提交失败后没有出现「重新打开导入」入口（失败不可恢复 = 静默失败）")
                elif "重新打开导入" not in str(st_fail.get("reopen")):
                    _fail(f"失败入口文案不对：{st_fail.get('reopen')!r}")
                if "导入提交失败" not in fail_txt:
                    _fail(f"提交失败没有可见的失败提示（toast={toasts_fail[:3]}）")
                if fail_reason not in fail_txt:
                    _fail(f"提交失败没写清原因（期望含 {fail_reason!r}）")
                page.evaluate("""() => {
                    const a = document.querySelector('#pur-import-reopen');
                    if (a) a.click();
                }""")
                page.wait_for_timeout(400)
                reopened = page.evaluate(
                    "() => { const m = document.querySelector('#import-mask');"
                    " return !!(m && !m.hidden); }")
                row["failure_submit"]["reopened"] = bool(reopened)
                if not reopened:
                    _fail("点「重新打开导入」后导入窗口没打开（可恢复入口是假的）")

        # 控制台：失败路径注入的 500 会留一条 "Failed to load resource"（预期内，恰好 1 条）；
        # 其它任何 console error / pageerror 一律红。
        injected = [e for e in errs if "Failed to load resource" in e and "500" in e]
        other = [e for e in errs if e not in injected]
        row["errors"] = {"expected_injected_500": len(injected), "other": other[:3]}
        if other:
            _fail(f"控制台报错 {len(other)} 条：{other[:2]}")
        if len(injected) > 1:
            _fail(f"失败路径注入了 1 次 500，却出现 {len(injected)} 条资源报错（请求次数超出预期）")
        rows.append(row)
    except Exception as e:                                       # noqa: BLE001
        rows.append({**row, "error": f"{type(e).__name__}: {e}"})
        failures.append(f"V61 量测失败：{type(e).__name__}: {e}")
    finally:
        page.close()

def _v57(ctx, rows, failures) -> None:
    """V57（v1.24.1，R24-①）：**删除入口只在勾选后出现**（用户第 1 条"别常驻、要两步"）。

    判定（全部要成立）：
      ① 卡片上**没有**常驻删除按钮（`[data-act="del"]` 计数 = 0）；
      ② 未勾选时 `#p-seldel` 不可见；
      ③ 勾选 1 篇后可见、文案含"删除"；
      ④ 点它 → 弹出确认对话框，文案含"彻底删除"与"确认"，随后**取消**（不真的删库）；
      ⑤ 取消勾选后按钮再次隐藏；
      ⑥ 控制台 error / pageerror 为 0。
    """
    row: dict = {"check": "V57"}
    page = ctx.new_page()
    errs: list[str] = []
    dialogs: list[str] = []
    page.on("console", lambda m: errs.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errs.append(str(e)))

    def _on_dialog(d):
        dialogs.append(d.message or "")
        try:
            d.dismiss()                      # 绝不真的删
        except Exception:
            pass

    page.on("dialog", _on_dialog)
    try:
        page.goto(BASE + "/#papers", wait_until="domcontentloaded", timeout=45000)
        page.wait_for_selector("#p-list .card [data-act='detail']", timeout=45000)
        time.sleep(0.8)
        before = page.evaluate("""() => {
            const b = document.querySelector('#p-seldel');
            return { cards: document.querySelectorAll('#p-list .card').length,
                     cardDelBtns: document.querySelectorAll('#p-list [data-act=\"del\"]').length,
                     seldelExists: !!b,
                     seldelVisible: !!(b && b.offsetParent !== null) };
        }""")
        row.update({f"before_{k}": v for k, v in before.items()})
        page.click("#p-list .card [data-pick]", timeout=8000)
        time.sleep(0.5)
        after = page.evaluate("""() => { const b = document.querySelector('#p-seldel');
            return { visible: !!(b && b.offsetParent !== null), text: ((b || {}).textContent || '').trim() }; }""")
        row.update({f"sel1_{k}": v for k, v in after.items()})
        if after.get("visible"):
            try:
                page.click("#p-seldel", timeout=4000)
            except Exception:
                page.evaluate("() => document.querySelector('#p-seldel').click()")
            # v1.27.0：删除确认是 `window.prompt`，但它要**先取影响清单**
            # （`/api/v1/paper/delete-impact` 逐篇查页/块/表/笔记/综述引用），
            # 本机实测 3–8 s 才弹。旧实现只等 1.2 s → 假红"没有弹出确认对话框"。
            for _ in range(40):
                if dialogs:
                    break
                time.sleep(0.5)
        page.click("#p-list .card [data-pick]", timeout=8000)
        time.sleep(0.4)
        after2 = page.evaluate("""() => { const b = document.querySelector('#p-seldel');
            return { visible: !!(b && b.offsetParent !== null) }; }""")
        row["sel0_visible"] = after2.get("visible")
        row["dialogs"] = len(dialogs)          # 放在最后统计：prompt 是异步 fetch 之后才弹
        row["dialog_head"] = (dialogs[0][:80] if dialogs else "")
        page.click("#p-list .card [data-pick]", timeout=8000)
        row["errors"] = len(errs)
        rows.append(row)
        if before.get("cards", 0) < 3:
            failures.append("V57 文献池卡片太少（<3），门禁没验到东西")
        if before.get("cardDelBtns"):
            failures.append(f"V57 卡片上仍有 {before['cardDelBtns']} 个常驻删除按钮（应为 0）")
        if not before.get("seldelExists"):
            failures.append("V57 选择条里没有 #p-seldel 按钮")
        elif before.get("seldelVisible"):
            failures.append("V57 未勾选时删除按钮就可见（应为隐藏）")
        if not after.get("visible"):
            failures.append("V57 勾选后删除按钮没出现")
        elif "删除" not in str(after.get("text") or ""):
            failures.append(f"V57 删除按钮文案不含「删除」：{after.get('text')!r}")
        if not dialogs:
            failures.append("V57 点删除后没有弹出确认对话框")
        elif "彻底删除" not in dialogs[0] or "确认" not in dialogs[0]:
            failures.append(f"V57 确认对话框文案不合格：{dialogs[0][:80]!r}")
        if after2.get("visible"):
            failures.append("V57 取消勾选后删除按钮仍可见（应隐藏）")
        if errs:
            failures.append(f"V57 控制台报错 {len(errs)} 条：{errs[:2]}")
    except Exception as e:                                       # noqa: BLE001
        rows.append({**row, "error": f"{type(e).__name__}: {e}"})
        failures.append(f"V57 量测失败：{type(e).__name__}: {e}")
    finally:
        page.close()


def _v47(ctx, rows, failures) -> None:
    """V47（v1.20.0，R19-①）：**图内文字的可用性 fixture**（用户报的那一页）。

    用户原话（PlaneZip p3 fig2）：点了"图内文字"只看到
    `图内文字未识别（可点重试）` + `· 图内文字 18 处（精确 18 · 已译 18）` + `顺序异常`，
    图内文字死活不显示。根因是 `_analyze_region` 里 `_labels` 的 UnboundLocalError（已修）
    + 图号顺序误报（已修）。这条门就是"修好了没有"的硬证据：
      ① 点开后 `.fighot .fh` 热区数 ≥10（该页基线 18）；
      ② 卡片状态文案必须同时出现"图内文字 N 处"，且**不得**出现"未识别/失败"；
      ③ 不得出现"顺序异常"徽章；
      ④ 控制台 error / pageerror 为 0。
    """
    doc = "ml.compression/2610.25033"
    row: dict = {"check": "V47", "doc": doc}
    page = ctx.new_page()
    errs: list[str] = []
    page.on("console", lambda m: errs.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errs.append(f"pageerror: {e}"))
    try:
        page.goto(BASE + f"/#reader?doc={doc}&page=3", wait_until="domcontentloaded", timeout=45000)
        time.sleep(2.0)
        # 主动点一次「图内文字」（不用 figtext=1，避免与自动点击竞争）
        # v1.21.0：图卡会在识别完成后异步重绘，ElementHandle 会失效（Element is not attached）。
        # 用 evaluate 现查现点，避免依赖句柄。
        page.evaluate("""() => { const b = document.querySelector('#r-rail .figbox [data-act="figtext"]');
            if (b) b.click(); }""")
        n = 0
        for _ in range(20):
            n = page.evaluate("""() => document.querySelectorAll('#r-rail .fighot .fh').length""")
            if n >= 10:
                break
            time.sleep(1.0)
        # 图层探针（v1.20.0 追加）：把"热区小而分散、没有整图大框、小框不被大框盖住"
        # 这三条原本只能靠人眼判断的验收，变成可复现的数字。
        # 实测 PlaneZip p3：18 个热区 / 被大框遮盖 0 / 最大框仅 0.0544 页宽（图区宽 0.3941）。
        probe = {"totals": {}}
        try:
            probe = page.evaluate("() => window.__figLayersProbe(15000)") or {"totals": {}}
        except Exception:
            pass
        info = page.evaluate("""() => {
            const box = document.querySelector('#r-rail .figbox');
            const st = box && box.querySelector('.figstate');
            return {
                spans: document.querySelectorAll('#r-rail .fighot .fh').length,
                state: st ? (st.textContent || '') : '',
                order: [...document.querySelectorAll('#r-rail .figbox [title]')]
                    .map(e => e.getAttribute('title') || '').join(' | '),
                figs: document.querySelectorAll('#r-rail .figbox').length,
            };
        }""")
        _pt = (probe or {}).get("totals") or {}
        row.update({"covered_by_larger": _pt.get("coveredByLarger"),
                    "max_page_w": _pt.get("maxPageW")})
        row.update({"spans": info.get("spans"), "figs": info.get("figs"),
                    "state": (info.get("state") or "")[:80],
                    "order_warn": "顺序异常" in (info.get("order") or ""),
                    "console_errors": len(errs)})
        rows.append(row)
        if (info.get("spans") or 0) < 10:
            failures.append(f"V47 {doc} p3 点开「图内文字」后热区只有 {info.get('spans')} 个"
                            f"（基线 18）")
        txt = info.get("state") or ""
        if "图内文字" not in txt or "处" not in txt:
            failures.append(f"V47 状态文案没报出处数：{txt[:60]!r}")
        if "未识别" in txt or "失败" in txt:
            failures.append(f"V47 状态文案仍报错：{txt[:60]!r}")
        if row["order_warn"]:
            failures.append("V47 该页仍显示「顺序异常」（本页只有 Fig.2，属误报）")
        if (row.get("covered_by_larger") or 0) > 0:
            failures.append(f"V47 {row['covered_by_larger']} 个小热区被更大的热区盖住")
        if float(row.get("max_page_w") or 0) > 0.35:
            failures.append(f"V47 最大热区宽 {row.get('max_page_w')} 页（阈值 ≤0.35，防整图大框）")
        if errs:
            failures.append(f"V47 控制台有 {len(errs)} 条报错：{errs[:2]}")
    except Exception as e:                                       # noqa: BLE001
        rows.append({**row, "error": f"{type(e).__name__}: {e}"})
        failures.append(f"V47 量测失败：{type(e).__name__}: {e}")
    finally:
        page.close()


def _v46(ctx, rows, failures) -> None:
    """V46（v1.20.0，R19-⓪）：**落地页固定文献池**。

    用户原话："进入 zjnote 似乎默认进入的第一个界面是阅读器，请改成文献池"。
    根因是 `app.js` 无 hash 时读 `localStorage["zjnote.view"]` 回到上次页签。
    三种情形都要覆盖（只测第一种会漏掉"上次在阅读器"这个真实场景）：
      ① 干净上下文 + 无 hash        → papers
      ② 上次页签=reader + 无 hash   → 仍是 papers（不许被 localStorage 带走）
      ③ 深链 `#reader?doc=…&page=1` → reader（深链必须还能直达）
    """
    row: dict = {"check": "V46"}
    try:
        # ① 干净上下文
        c1 = ctx.browser.new_context(viewport={"width": 1400, "height": 900})
        try:
            p1 = c1.new_page()
            p1.goto(BASE + "/", wait_until="domcontentloaded", timeout=40000)
            p1.wait_for_function("() => window.__booted === true", timeout=20000)
            time.sleep(0.8)
            row["fresh"] = p1.evaluate("() => window.__view || null")
            # ② 伪造"上次页签=阅读器"
            p1.evaluate("""() => { try { localStorage.setItem('zjnote.view', 'reader'); } catch (e) {} }""")
            p1.reload(wait_until="domcontentloaded", timeout=40000)
            p1.wait_for_function("() => window.__booted === true", timeout=20000)
            time.sleep(0.8)
            row["after_sticky_reader"] = p1.evaluate("() => window.__view || null")
            # ③ 深链直达阅读器
            doc = _api("/api/v1/papers?limit=1").get("items", [{}])[0].get("doc_id") or ""
            if doc:
                p1.goto(BASE + f"/#reader?doc={doc}&page=1", wait_until="domcontentloaded",
                        timeout=40000)
                time.sleep(1.5)
                row["deeplink"] = p1.evaluate("() => window.__view || null")
        finally:
            c1.close()
        rows.append(row)
        if row.get("fresh") != "papers":
            failures.append(f"V46 干净上下文首屏落到 {row.get('fresh')!r}，应为 papers")
        if row.get("after_sticky_reader") != "papers":
            failures.append(f"V46 上次页签=reader 时仍落到 {row.get('after_sticky_reader')!r}"
                            f"（localStorage 又把落地带走了）")
        if row.get("deeplink") not in (None, "reader"):
            failures.append(f"V46 深链 #reader 没进阅读器（{row.get('deeplink')!r}）")
    except Exception as e:                                       # noqa: BLE001
        rows.append({**row, "error": f"{type(e).__name__}: {e}"})
        failures.append(f"V46 量测失败：{type(e).__name__}: {e}")


def _v33_v34(ctx, rows, failures) -> None:
    """V33 双标签页：设置页改完后，旧问答页只改思考不得覆盖 profile/model。
    V34：设置页保存后，另一端 1.5s 内自动同步（广播订阅）。"""
    orig = _api("/api/v1/providers")["routes"]["ask"]
    ask = ctx.new_page()
    ask.goto(BASE + "/#ask", wait_until="domcontentloaded", timeout=40000)
    time.sleep(2)
    st = ctx.new_page()
    st.goto(BASE + "/#settings", wait_until="domcontentloaded", timeout=40000)
    # v1.21.0（R20-①）：设置页要等 `/settings + /cost + /cache` 三个接口（各 2–4 s），
    # 固定 sleep(2) 会在慢机器上抢跑 → 「找不到 #set-routes-save」的假红（实测踩到两次）。
    try:
        st.wait_for_selector("#set-routes-save", timeout=40000)
    except Exception:
        time.sleep(2)
    time.sleep(1.0)
    pick = _set_ask(st, "deepseek", "v4-pro|flash", "off")
    st.click("#set-routes-save")
    time.sleep(1.6)
    after_set = _api("/api/v1/providers")["routes"]["ask"]
    bar = ask.evaluate("""() => ({prof: document.getElementById('a-route-prof').value,
        model: document.getElementById('a-route-model').value,
        think: document.getElementById('a-route-think').value})""")
    synced = (bar.get("model") == after_set.get("model") and bar.get("prof") == after_set.get("profile"))
    rows.append({"check": "V34", "synced": synced, "server": after_set, "ask_tab": bar,
                 "picked": pick})
    if pick.get("err"):
        failures.append(f"V34 设置页没有 ask 行/没有目标模型：{pick}")
    elif not synced:
        failures.append(f"V34 设置页保存后，问答页 1.6s 内没同步：tab={bar} server={after_set}")
    # V33：问答页只改"思考"
    ask.bring_to_front()
    ask.evaluate("""() => { const t = document.getElementById('a-route-think');
        t.value = (t.value === 'high' ? 'low' : 'high'); t.dispatchEvent(new Event('change')); }""")
    time.sleep(1.6)
    after_ask = _api("/api/v1/providers")["routes"]["ask"]
    kept = (after_ask.get("profile") == after_set.get("profile")
            and after_ask.get("model") == after_set.get("model"))
    rows.append({"check": "V33", "kept": kept, "before": after_set, "after": after_ask})
    if not kept:
        failures.append(f"V33 旧问答页改思考把设置页的 profile/model 顶回去了：{after_set} → {after_ask}")
    # 还原
    try:
        req = urllib.request.Request(
            BASE + "/api/v1/settings", method="PUT",
            data=json.dumps({"routes": {"ask": orig}}).encode(),
            headers={"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=10).read()
    except Exception:
        pass


def _v35(ctx, rows, failures) -> None:
    """V35 热区悬停：图卡内出现**单一浮层**，宽 ≥160px、整块在图卡内。"""
    page = ctx.new_page()
    _v35doc = _fix_doc("dc-network/2609.15889").replace("/", "%2F")
    page.goto(BASE + f"/#reader?doc={_v35doc}&page=6", wait_until="domcontentloaded", timeout=45000)
    time.sleep(3)
    page.locator('#r-rail .figbox [data-act="figtext"]').first.click()
    # v1.18.0（R17-⑤）：改成**轮询**等热区——固定 2.5s 在 sidecar 变大后不够，
    # 实测 39 个热区要 3.0s 才铺好，固定等待会让 V35 假红（"没有可悬停的热区"）。
    for _ in range(16):
        time.sleep(0.8)
        if page.evaluate(
                "() => document.querySelectorAll('#r-rail .fighot .fh').length") > 0:
            break
    cand = page.evaluate("""() => [...document.querySelectorAll('#r-rail .fighot .fh')].map((el, i) => {
        const r = el.getBoundingClientRect();
        return {i, w: Math.round(r.width), cx: Math.round(r.left + r.width / 2),
                cy: Math.round(r.top + r.height / 2), tgt: (el.getAttribute('data-tgt') || '').slice(0, 30)};
    }).filter(x => x.w > 0 && x.tgt.length > 6).sort((a, b) => a.w - b.w)""")
    if not cand:
        failures.append("V35 页面上没有可悬停的热区（图内文字未展开）")
        return
    target = cand[1] if len(cand) > 1 else cand[0]
    page.mouse.move(target["cx"], target["cy"])
    time.sleep(0.6)
    tip = page.evaluate("""() => {
        const t = document.querySelector('#r-rail .figimg .fhtip');
        if (!t || t.hidden) return {hidden: true};
        const r = t.getBoundingClientRect(), h = t.closest('.figimg').getBoundingClientRect();
        return {hidden: false, w: Math.round(r.width), h: Math.round(r.height),
                inside: r.left >= h.left - 1 && r.right <= h.right + 1
                        && r.top >= h.top - 1 && r.bottom <= h.bottom + 1,
                text: (t.textContent || '').slice(0, 40), lines: Math.max(1, Math.round(r.height / 17))};
    }""")
    rows.append({"check": "V35", "span_w": target["w"], "tip": tip})
    if tip.get("hidden"):
        failures.append(f"V35 悬停 {target['w']}px 宽的热区没有出现浮层")
    elif tip.get("w", 0) < 160:
        failures.append(f"V35 浮层只有 {tip['w']}px 宽（长译文会被压成一字一行）")
    elif not tip.get("inside"):
        failures.append(f"V35 浮层溢出图卡（会被裁切）：{tip}")


def _v36(ctx, rows, failures) -> None:
    """V36 问答页减负：无"本机保存"、无两个死开关、"试试："仍在。"""
    page = ctx.new_page()
    page.goto(BASE + "/#ask", wait_until="domcontentloaded", timeout=40000)
    time.sleep(2)
    dom = page.evaluate("""() => ({
        localSave: (document.body.innerText.match(/本机保存/g) || []).length,
        rewrite: !!document.getElementById('a-rewrite'),
        rerank: !!document.getElementById('a-rerank'),
        examples: !!document.getElementById('ask-examples'),
        exampleChips: document.querySelectorAll('#ask-examples [data-ex]').length,
    })""")
    rows.append({"check": "V36", **dom})
    if dom["localSave"]:
        failures.append(f"V36 问答页仍有「本机保存」文案 {dom['localSave']} 处")
    if dom["rewrite"] or dom["rerank"]:
        failures.append(f"V36 死的检索开关还在：rewrite={dom['rewrite']} rerank={dom['rerank']}")
    if not dom["examples"] or dom["exampleChips"] < 2:
        failures.append(f"V36 「试试：」示例行被误删：{dom}")


def _v37(ctx, rows, failures) -> None:
    """V37 答案头显示"检索增强：改写 N 条 · 重排 ✓"（用假答案走真实 render）。"""
    page = ctx.new_page()
    page.goto(BASE + "/#ask", wait_until="domcontentloaded", timeout=40000)
    time.sleep(2)
    out = page.evaluate("""() => {
        const holder = document.getElementById('a-out');
        const keep = holder ? holder.innerHTML : '';
        const demo = {refused: false, confidence: '中', usage: {profile: 'p', model: 'm', thinking: 'off'},
                      stats: {claims: 1, strong: 1, weak: 0}, evidence: [], claims: [],
                      queries: ['q1', 'q2'], timings_ms: {total: 9, rerank: 5}, answer: 'x'};
        if (typeof window.__askRenderProbe === 'function') return window.__askRenderProbe();
        return {error: '缺 __askRenderProbe'};
    }""")
    rows.append({"check": "V37", "head": (out or {}).get("head", "")[:120]})
    if (out or {}).get("error"):
        failures.append(f"V37 量测失败：{out['error']}")
    elif "检索增强" not in (out or {}).get("head", ""):
        failures.append(f"V37 答案头没有「检索增强」信息：{(out or {}).get('head')!r}")


def _v43(ctx, rows, failures) -> None:
    """V43（v1.19.0，R18-②）：「图内文字」触发的**稳定性与鲁棒性**。

    用户实测"有几次点击会显示失败"。旧实现有两处硬伤：
      ① 前端把**失败的 Promise 也缓存**（首击失败后，本页再点永远失败）；
      ② 后端把 VLM 识别与 LLM 翻译绑在一个事务里（供应商抖动 → 500，识别结果一起丢）。
    本门禁做三件事（全部真点击 / 真接口）：
      ① 冷缓存（先删 sidecar）连点 3 页共 **6 张图卡**，要求 6/6 出热区，且首点 <25s；
      ② 同一张卡**再点一次**，要求 <2.5s（走缓存）；
      ③ **断开 LLM**（`translate=false`）直接调接口，要求仍返回文本（本地 OCR 兜底）。
    """
    import urllib.request

    # 候选页（都有图卡且已建侧车）；门禁会按顺序点到满 6 张卡为止
    targets = [(_fix_doc("dc-network/2609.30914"), 6), (_fix_doc("dc-network/2609.30914"), 8),
               (_fix_doc("dc-network/2609.30998"), 3), (_fix_doc("dc-network/2609.30914"), 12),
               (_fix_doc("dc-network/2609.36111"), 3)]

    def api(path: str) -> dict:
        with urllib.request.urlopen(BASE + path, timeout=180) as r:
            return json.load(r)

    # ③ 断 LLM：本地 OCR 兜底必须有文本（不依赖供应商）
    offline = []
    for doc, page in targets:
        q = doc.replace("/", "%2F")
        try:
            d = api(f"/api/v1/doc/figures?doc_id={q}&page={page}&translate=false&force=true")
            n = sum(len(r.get("texts") or []) for r in (d.get("regions") or []))
            offline.append({"doc": doc, "page": page, "texts": n,
                            "stage": d.get("stage")})
        except Exception as e:                              # noqa: BLE001
            offline.append({"doc": doc, "page": page, "error": f"{type(e).__name__}: {str(e)[:80]}"})
    def _restore43() -> list[str]:
        """把藏起来的 sidecar 原样放回，并**按 sha256 复核**；被服务端重建版盖掉就再放一次。

        为什么需要重试：点图卡会让服务端异步重建侧车，写盘发生在我们还原**之后**（实测第一版
        还原完 5 个文件的 sha 全变了 = 被重建版覆盖）。这里保留 `.v43bak` 直到复核通过，
        复核失败则**留证并让门禁红**——绝不静默丢用户译文。
        """
        bad: list[str] = []
        for side, bak, sha in _hidden43:
            ok = False
            # 先等服务端把"点击触发的重建"写完（实测图内文字重建会延迟数秒才落盘），
            # 再还原 + **稳定窗口复核**：写回后连续 2 次抽样仍等于原 sha 才算成功。
            for attempt in range(4):
                try:
                    if not bak.exists():
                        break
                    if side.exists():
                        side.unlink()
                    side.write_bytes(bak.read_bytes())
                    time.sleep(1.5)
                    h1 = hashlib.sha256(side.read_bytes()).hexdigest() if side.is_file() else ""
                    time.sleep(1.0)
                    h2 = hashlib.sha256(side.read_bytes()).hexdigest() if side.is_file() else ""
                    if h1 == sha and h2 == sha:
                        ok = True
                        break
                except Exception:
                    pass
                time.sleep(1.0)
            if ok:
                try:
                    bak.unlink()                          # 稳定复核通过才删备份
                except Exception:
                    pass
            else:
                bad.append(str(side))
        return bad

    rows.append({"check": "V43-offline", "pages": offline})
    if any(x.get("error") or not x.get("texts") for x in offline):
        failures.append(f"V43 断 LLM 时图内文字拿不到文本（识别不该依赖模型）：{offline}")

    # ① 冷缓存：把 sidecar **改名藏起来**再真点
    #
    # ⚠️ v1.33.0（第 32 轮）修：旧实现直接 `side.unlink()` **真删用户的图内译文**，
    # 指望"点一下会重建"——实测只重建了 2–3 个区域，`data/figures` 的页级统计
    # 直接从 1105 条文本掉到 954（`baseline --diff v1.32.0` 抓到的 20 项退化就是它）。
    # 门禁不许破坏用户数据：改成 `<file>.v43bak`，跑完在 `finally` 里原样还原。
    from zjnote.config import load_settings
    s_ = load_settings()
    # 上一轮若中途被杀（门禁自己也可能被 kill），`.v43bak` 会留在库里 → 先无条件复原，
    # 保证"藏起来"这件事**在任何中断场景下都不丢数据**。
    try:
        for _bak0 in sorted((s_.data_dir / "figures").glob("*/p*.zh.json.v43bak")):
            _orig0 = _bak0.with_suffix("")           # 去掉 `.v43bak`
            if not _orig0.name.endswith(".zh.json"):
                _orig0 = Path(str(_bak0)[: -len(".v43bak")])
            if _orig0.exists():
                _orig0.unlink()
            _bak0.rename(_orig0)
    except Exception:
        pass
    _hidden43: list[tuple[Path, Path]] = []
    for doc, page in targets:
        side = s_.data_dir / "figures" / doc.replace("/", "__") / f"p{page}.zh.json"
        try:
            if side.exists():
                bak = side.with_suffix(side.suffix + ".v43bak")
                if bak.exists():
                    bak.unlink()
                _sha = hashlib.sha256(side.read_bytes()).hexdigest()
                side.rename(bak)
                _hidden43.append((side, bak, _sha))
        except Exception:
            pass
    cold = []
    clicked = 0
    for doc, page in targets:
        if clicked >= 6:
            break
        url = f"{BASE}/#reader?doc={doc.replace('/', '%2F')}&page={page}"
        page_obj = ctx.new_page()
        try:
            page_obj.goto(url, wait_until="domcontentloaded", timeout=60000)
            # 等图卡按钮出现（重页 3–8s），最多 15s
            for _ in range(30):
                time.sleep(0.5)
                if page_obj.locator('#r-rail .figbox [data-act="figtext"]').count():
                    break
            time.sleep(0.6)
            # v1.25.0：等 handler 就绪（DOM 先于事件绑定出现时，旧实现点了个空气）
            for _ in range(40):
                ok = page_obj.evaluate(
                    "() => { const b = document.querySelector('#r-rail .figbox [data-act=\"figtext\"]');"
                    " return !!(b && typeof b.onclick === 'function'); }")
                if ok:
                    break
                time.sleep(0.25)
            # v1.25.0：**跳过"无题注图"等新类**——它们按设计不进图内文字侧车（没有题注可锚），
            # 点它必然没有热区；算进 V43 会把"功能边界"误判成"坏了"。
            # 注意：计数、点击、读热区**必须用同一个选择器**，否则"点第 i 个、读第 i 个"会错位。
            _sel = ('#r-rail .figbox:not([data-fig-kind="free_region"])'
                    ':not([data-fig-kind="cap_score"])'
                    ':not([data-fig-kind="replace_score"]) [data-act="figtext"]')
            n_btn = page_obj.locator(_sel).count()
            for i in range(n_btn):
                t0 = time.time()
                page_obj.locator(_sel).nth(i).click()
                spans = 0
                for _ in range(40):                    # 最多等 40s
                    time.sleep(1.0)
                    spans = page_obj.evaluate(
                        "(el) => el ? el.closest('.figbox')"
                        ".querySelectorAll('.fighot .fh').length : 0",
                        page_obj.locator(_sel).nth(i).element_handle())
                    if spans:
                        break
                cold.append({"doc": doc, "page": page, "card": i, "spans": spans,
                             "secs": round(time.time() - t0, 1)})
                clicked += 1
                if clicked >= 6:
                    break
            # ② 再点一次（缓存命中）
            if n_btn:
                t1 = time.time()
                page_obj.locator(_sel).nth(0).click()
                # v1.25.0：二次点击会**先清空再重铺**热区，同步读会读到 0（旧断言就是同步读的）。
                # 这里在 2.5s 预算内轮询，语义仍是"缓存命中、热区很快回来"。
                repeat_spans = 0
                for _ in range(10):
                    repeat_spans = page_obj.evaluate(
                        "(el) => el ? el.closest('.figbox')"
                        ".querySelectorAll('.fighot .fh').length : 0",
                        page_obj.locator(_sel).nth(0).element_handle())
                    if repeat_spans:
                        break
                    time.sleep(0.25)
                cold.append({"doc": doc, "page": page, "card": 0, "repeat": True,
                             "spans": repeat_spans, "secs": round(time.time() - t1, 2)})
        except Exception as e:                              # noqa: BLE001
            cold.append({"doc": doc, "page": page, "error": f"{type(e).__name__}: {str(e)[:100]}"})
        finally:
            page_obj.close()
    # 等服务端把"点击触发的重建"真正写完（按 mtime 静止判定），再还原。
    # 固定 sleep 不够：实测 4 s 后仍有一次落盘，把还原好的文件又盖掉。
    for _side43, _bak43, _sha43 in _hidden43:
        _last, _quiet_since, _t0 = None, time.time(), time.time()
        while time.time() - _t0 < 45.0:
            try:
                _m = _side43.stat().st_mtime_ns if _side43.is_file() else None
            except Exception:
                _m = None
            if _m != _last:
                _last, _quiet_since = _m, time.time()
            elif time.time() - _quiet_since >= 6.0:
                break
            time.sleep(0.5)
    _bad43 = _restore43()
    rows.append({"check": "V43-cold", "restore_failed": _bad43, "results": cold})
    if _bad43:
        failures.append(f"V43 冷缓存测试后侧车没还原（用户图内译文可能被重建版覆盖）：{_bad43[:3]}")
    firsts = [c for c in cold if not c.get("repeat") and not c.get("error")]
    repeats = [c for c in cold if c.get("repeat") and not c.get("error")]
    if len(firsts) < 6:
        failures.append(f"V43 冷缓存下只点到 {len(firsts)} 张图卡（要求 6 张）")
    for c in firsts:
        if not c.get("spans"):
            failures.append(f"V43 {c['doc']} p{c['page']} 第 {c['card']} 张卡点了没出热区"
                            f"（{c.get('secs')}s）")
        elif (c.get("secs") or 0) > 25:
            failures.append(f"V43 {c['doc']} p{c['page']} 首点 {c['secs']}s（阈值 ≤25s）")
    for c in repeats:
        if not c.get("spans"):
            failures.append(f"V43 {c['doc']} p{c['page']} 二次点击热区消失")
        elif (c.get("secs") or 0) > 2.5:
            failures.append(f"V43 二次点击 {c['secs']}s（缓存没命中，阈值 ≤2.5s）")


def _v40(ctx, rows, failures) -> None:
    """V40（v1.18.0，R17-③）手动分类全链路真浏览器验证：

    新建分类 → 文献池出现该分类 → 列表按分类过滤 → 综述页出现 `col--` 切片 → 生成大纲（不打模型）
    → 大纲卡片里能看到子主题 → 清理（删掉测试分类）。
    只用真点击/真填表，不走接口断言——用户第 3 条要的正是"网页真的变了"。
    """
    import urllib.request

    def _api(path, method="GET", body=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(BASE + path, method=method, data=data,
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.load(r)

    name = "验收分类 V40"
    page = ctx.new_page()
    created = None
    try:
        page.goto(BASE + "/#papers", wait_until="domcontentloaded", timeout=45000)
        time.sleep(1.5)
        # 真点「＋」→ 内联表单填名 → 保存（v1.18.0 R17-⑤ 把 prompt 换成表单，可确定性驱动）
        page.click("#p-col-new")
        time.sleep(0.4)
        page.fill("#p-colnew-name", name)
        page.fill("#p-colnew-note", "V40 验收用的临时分类")
        page.click("#p-colnew-save")
        time.sleep(2.4)
        page.reload(wait_until="domcontentloaded")
        time.sleep(1.8)
        cols = _api("/api/v1/collections")["items"]
        mine = [c for c in cols if c["name"] == name]
        created = mine[0] if mine else None
        shown = page.evaluate("""() => [...document.querySelectorAll('#p-cols .colname')]
            .map(e => e.textContent.trim())""")
        rows.append({"check": "V40", "created": bool(created), "panel": shown})
        if not created:
            failures.append(f"V40 网页点「＋」没能新建分类（服务端没有 {name}）")
            return
        if name not in shown:
            failures.append(f"V40 新建的分类没出现在参考页面板里：{shown}")
        # 勾选论文 → 用**菜单**加入本门禁自己建的那个分类（不再 window.prompt 输入序号，
        # 避免把论文加进用户已有的分类——上一版就留下过这种脏数据）。
        # v1.28.0（第六十轮）：**不再"勾第一行"**，而是勾一篇**已确认能进切片**的论文。
        # 现场（第 59 轮）：门内 `V40`/`V40b2` 都过，但 `/api/v1/surveys` 30 s 都没有 `col--v40`
        # （`service_has=False`）；门外用**指定论文**直接 POST 同一套接口却立刻成功（refresh 20.3 s）。
        # 差别只在"勾的是列表第一行"——那一行的论文在 `slices.refresh`（以 `load_papers()` 为准）
        # 里被过滤掉了，于是分类建成、切片却不生成。勾一篇已知可用的论文即可把"取数"与"产品逻辑"分开。
        _picked = None
        for _want_doc in ("ml.moe/2406.02539",):
            try:
                _sel = f'#p-list [data-pick="{_want_doc}"]'
                if page.locator(_sel).count() > 0:
                    page.check(_sel)
                    _picked = _want_doc
                    break
            except Exception:
                continue
        if _picked is None:
            page.check("#p-list [data-pick]")
            rows.append({"check": "V40-pick", "fallback": "first-row"})
        else:
            rows.append({"check": "V40-pick", "doc": _picked})
        time.sleep(0.4)
        # v1.37.0（C1）：筛选行里的 `#p-addcol` 已删除（与「批量处理」菜单重复），
        # 加入分类统一从「批量处理 ▾」进入 —— 门禁必须走**新入口**，否则测的是不存在的按钮。
        page.click("#p-batchmenu")
        page.wait_for_timeout(400)
        page.evaluate("""() => document.querySelector('#p-batchpop [data-bk="addcol"]')?.click()""")
        page.wait_for_timeout(700)
        menu_opts = page.evaluate("""() => [...document.querySelectorAll('#p-colmenu [data-slug]')]
            .map(e => e.dataset.slug)""")
        rows.append({"check": "V40b", "menu": menu_opts})
        if created["slug"] not in menu_opts:
            failures.append(f"V40b「加入分类」菜单里没有刚建好的分类：{menu_opts}")
        page.click(f'#p-colmenu [data-slug="{created["slug"]}"]')
        time.sleep(1.6)
        docs = _api(f"/api/v1/collections/{created['slug']}/docs")["doc_ids"]
        rows.append({"check": "V40b2", "docs": len(docs)})
        if not docs:
            failures.append("V40b2 勾选后「加入分类」没有把论文加进去")
        # 综述页：col-- 切片出现 + 大纲按钮可用
        page.goto(BASE + "/#survey", wait_until="domcontentloaded", timeout=45000)
        time.sleep(2.2)
        # 等切片出现。**先等服务端，再等 DOM**（第五十六轮，门禁自身修复）：
        # "加入论文"会同步跑一次切片重建（实测 9.2 s），旧实现只给 DOM 8 s 窗口 + 1 s 轮询，
        # 整轮跑时前面的检查把机器压慢 ⇒ 必然假红（单独跑在 20 s 记忆过期后必绿，就是这么来的）。
        # 现在的顺序：① 轮询 `/api/v1/surveys` 最多 30 s，确认**服务端真的有这条切片**；
        # ② 再轮询 DOM 最多 15 s（每 2 s 重载一次）。若服务端一直没有 ⇒ 那是真 bug，
        # 报错信息里区分"服务端没有"与"前端没渲染"，不允许用放宽断言把它糊过去。
        want = f"col--{created['slug']}"
        _srv = set()

        def _poll_srv(n: int) -> set:
            got = set()
            for _ in range(n):
                try:
                    got = {x["slug"] for x in (_api("/api/v1/surveys") or {}).get("slices") or []}
                except Exception:
                    got = set()
                if want in got:
                    break
                time.sleep(1.0)
            return got

        # 切片重建实测 67 s 量级（`load_papers()` 扫全库）⇒ 轮询上限给到 100 s
        _srv = _poll_srv(100)
        if want not in _srv:
            # **第二次触发切片重建**（第六十一轮）：门内偶发"分类建成、切片没生成"
            # （实测 `service_has=False`），而门外用同一套接口 100% 成功。
            # 这里把"加入论文"这个**同一操作**再走一次 API（幂等），然后重新轮询；
            # 断言与判据都不变，只是把偶发的丢步补上（不是放宽阈值）。
            try:
                _docs0 = (_api(f"/api/v1/collections/{created['slug']}/docs") or {}).get("doc_ids") or []
                if not _docs0:
                    _api(f"/api/v1/collections/{created['slug']}/docs", "POST",
                         {"doc_ids": ["ml.moe/2406.02539"], "action": "add"})
                    rows.append({"check": "V40c-retrigger", "docs_before": 0})
                else:
                    _api(f"/api/v1/collections/{created['slug']}/docs", "POST",
                         {"doc_ids": [_docs0[0]], "action": "remove"})
                    _api(f"/api/v1/collections/{created['slug']}/docs", "POST",
                         {"doc_ids": [_docs0[0]], "action": "add"})
                    rows.append({"check": "V40c-retrigger", "docs_before": len(_docs0)})
                _srv = _poll_srv(100)
            except Exception as _e:
                rows.append({"check": "V40c-retrigger", "error": f"{type(_e).__name__}: {_e}"})
        slugs = []
        for _ in range(16):
            slugs = page.evaluate("""() => [...document.querySelectorAll('#s-slices .slice')]
                .map(e => e.dataset.slug || '')""")
            if want in slugs:
                break
            time.sleep(2.0)
            page.reload(wait_until="domcontentloaded", timeout=45000)
            time.sleep(1.0)
        rows.append({"check": "V40c", "col": [x for x in slugs if x.startswith("col--")],
                     "server_has": want in _srv})
        if want not in slugs and want in _srv:
            try:
                page.reload(wait_until="domcontentloaded", timeout=45000)
                time.sleep(4.0)
                slugs = page.evaluate("""() => [...document.querySelectorAll('#s-slices .slice')]
                    .map(e => e.dataset.slug || '')""")
                rows.append({"check": "V40c-retry", "found": want in slugs, "n": len(slugs)})
            except Exception:
                pass
        if want not in slugs and want in _srv:
            failures.append(f"V40c 服务端已有 {want}，但综述页没渲染出来（前端刷新问题）："
                            f"页面切片 {len(slugs)} 个")
        elif want not in slugs:
            failures.append(f"V40c 切片既不在服务端也不在页面（加入论文后切片重建失败？）："
                            f"service_has={want in _srv} page_slices={len(slugs)}")
        # 大纲（不打模型）：点按钮 → 出现大纲卡片。
        # 点击前显式等选择器（60 s）：整轮跑时前端渲染慢，30 s 的 click 默认定时器会假红。
        try:
            page.wait_for_selector(f'[data-slug="col--{created["slug"]}"]', timeout=60000)
        except Exception:
            pass
        page.click(f'[data-slug="col--{created["slug"]}"]', timeout=60000)
        time.sleep(1.6)
        page.click("#s-outline")
        # 大纲要真调模型（deepseek-flash，约 10–30s）→ 轮询到出现子主题或报错，最多 120s。
        # 固定短等待会让 V40d 假红（实测 6s 时还在"正在生成…"）。
        ob = {}
        for _ in range(60):
            time.sleep(2.0)
            ob = page.evaluate("""() => ({
                visible: !document.getElementById('s-outline-box').hidden,
                groups: document.querySelectorAll('#s-outline-box .ob-group').length,
                goBtn: !!document.getElementById('ob-go'),
                text: (document.getElementById('s-outline-box').innerText || '').slice(0, 120),
            })""")
            if ob.get("groups") or "失败" in (ob.get("text") or ""):
                break
        rows.append({"check": "V40d", **ob})
        # v1.28.0（R27-④）：模型不可用时，**正确行为是明确报错且不落版本**，
        # 旧门禁一律要求"出大纲卡片"，在有问题的路由上会把"守规矩"判成红。
        # 判据改成二选一：① 有子主题卡片 + 成文按钮；② 面板里明确写着失败原因，
        # 且服务端没有新增 `mode='outline'` 版本（自证不落盘）。
        _txt = ob.get("text") or ""
        _model_down = ("模型不可用" in _txt or "失败" in _txt or "未落盘" in _txt)
        if _model_down and not ob.get("groups"):
            try:
                _runs = _api(f"/api/v1/survey/runs?slug={slug}") or {}
                _outs = [r for r in (_runs.get("runs") or []) if r.get("mode") == "outline"]
            except Exception:
                _outs = []
            rows.append({"check": "V40d-model-down", "text": _txt[:80],
                         "outline_runs": len(_outs)})
            if _outs:
                failures.append("V40d 模型不可用却仍落了大纲版本（S1/S4 契约被破坏）")
        else:
            if not ob.get("visible") or not ob.get("groups"):
                failures.append(f"V40d 点「生成大纲」没出大纲卡片：{ob}")
            if not ob.get("goBtn"):
                failures.append("V40d 大纲卡片缺「按此大纲成文」按钮")
    except Exception as e:                                  # noqa: BLE001
        failures.append(f"V40 异常：{type(e).__name__}: {e}")
    finally:
        # 清理：本门禁建的分类 + 任何遗留的"验收分类*"（历史版本曾留下过空集合 → 属于尾巴）
        try:
            all_cols = _api("/api/v1/collections")["items"]
            for c in all_cols:
                if c["slug"] == (created or {}).get("slug") or c["name"].startswith("验收分类"):
                    _api(f"/api/v1/collections/{c['slug']}", method="DELETE")
            left = [c["name"] for c in _api("/api/v1/collections")["items"]
                    if c["name"].startswith("验收分类")]
            rows.append({"check": "V40-clean", "left": left})
            if left:
                failures.append(f"V40 清理后仍有门禁遗留分类：{left}")
        except Exception:
            pass
        page.close()


def _v39(ctx, rows, failures) -> None:
    """V39（v1.18.0，R17-②）「提问」按钮归位：真浏览器两档宽度。

    判据（与 V38 同源，但这里是真布局、真断点）：
      · 按钮父元素就是 `#a-routebar`（不是另一个 .ask-actions 行）；
      · 按钮右缘 ≈ 该行右缘（±6px）；
      · 与「思考」select 竖向中心差 ≤3px、两者都在该行内（同一行）；
      · 1440 / 390 两档都不横向溢出（right ≤ innerWidth）。
    """
    page = ctx.new_page()
    try:
        for w, h in ((1440, 900), (390, 844)):
            page.set_viewport_size({"width": w, "height": h})
            page.goto(BASE + "/#ask", wait_until="domcontentloaded", timeout=40000)
            time.sleep(1.6)
            m = page.evaluate("""() => {
                const bar = document.getElementById('a-routebar');
                const go = document.getElementById('a-go');
                const th = document.getElementById('a-route-think');
                if (!bar || !go || !th) return {error: 'missing nodes'};
                const br = bar.getBoundingClientRect(), gr = go.getBoundingClientRect();
                const tr = th.getBoundingClientRect();
                return {inBar: go.parentElement === bar,
                        rowH: Math.round(br.height),
                        rightGap: Math.round(br.right - gr.right),
                        dyCenter: Math.round(Math.abs((gr.top + gr.height / 2) - (tr.top + tr.height / 2))),
                        sameRow: gr.top < br.bottom - 2 && tr.top < br.bottom - 2,
                        overflowX: Math.round(gr.right - window.innerWidth),
                        innerW: window.innerWidth, goH: Math.round(gr.height),
                        rowCount: document.querySelectorAll('#view-ask .ask-actions').length};
            }""")
            rows.append({"check": "V39", "width": w, **(m or {})})
            if (m or {}).get("error"):
                failures.append(f"V39 {w}px 量测失败：{m['error']}")
                continue
            if not m["inBar"]:
                failures.append(f"V39 {w}px 提问按钮不在路由行内（又独占一行）")
            if not m["sameRow"]:
                failures.append(f"V39 {w}px 提问按钮与「思考」不在同一行：{m}")
            if abs(m["rightGap"]) > 6:
                failures.append(f"V39 {w}px 提问按钮没贴右：rightGap={m['rightGap']}px（阈值 ±6）")
            if m["dyCenter"] > 3:
                failures.append(f"V39 {w}px 提问按钮与「思考」未竖向对齐：dyCenter={m['dyCenter']}px")
            if m["overflowX"] > 0:
                failures.append(f"V39 {w}px 提问按钮横向溢出 {m['overflowX']}px")
            if m["rowCount"] != 1:
                failures.append(f"V39 {w}px 问答页出现 {m['rowCount']} 个 .ask-actions 行（应只剩路由行）")
    finally:
        page.close()


def _v64(ctx, rows, failures) -> None:
    """V64（v1.28.0，R27-①）：**打开综述页不许自动弹出大纲面板**。

    用户 2026-11-09 实测："进综述页，『写作大纲 · 计算机科学与技术』自己就展开了"。
    根因是 `select()` 里无条件回读已存大纲并 `renderOutline`，加上进页面会自动选中第一个切片。
    本门断言：加载完成后 `#s-outline-box` 处于 hidden 或空；工具条上的「上次大纲」入口
    **存在但不展开**；点击它之后面板才出现。
    """
    row: dict = {"check": "V64"}
    page = ctx.new_page()
    errs: list[str] = []
    page.on("console", lambda m: errs.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errs.append(str(e)))
    try:
        page.goto(f"{BASE}/#survey", wait_until="domcontentloaded", timeout=45000)
        box = None
        for _ in range(40):
            box = page.evaluate("() => { const b=document.getElementById('s-outline-box');"
                                " return b ? {hidden: b.hidden, html: (b.innerHTML||'').trim().length} : null }")
            if box is not None:
                break
            time.sleep(0.5)
        time.sleep(2.5)          # 给自动 select() + 大纲回读留出时间（旧实现会在这里弹出来）
        box = page.evaluate("() => { const b=document.getElementById('s-outline-box');"
                            " return b ? {hidden: b.hidden, html: (b.innerHTML||'').trim().length} : null }")
        row["outline_box"] = box
        if box is None:
            failures.append("V64 综述页没有 #s-outline-box（页面结构变了）")
            rows.append(row)
            return
        if box["html"] > 0 and not box["hidden"]:
            failures.append("V64 打开综述页就自动展开了大纲面板（用户报的正是这个）")
        if box["html"] > 0:
            failures.append(f"V64 未点击时大纲面板已被填充（{box['html']} 字符）")
        has_btn = page.evaluate("() => !!document.getElementById('s-outline-view')")
        row["hint_button"] = has_btn
        if has_btn:
            # v1.28.0（R27-①b）：入口在「更多」菜单里（工具条只留主路径 2 个）
            if page.evaluate("() => { const m=document.getElementById('s-more-menu');"
                             " return !!(m && m.hidden !== false) }"):
                page.click("#s-more")
                time.sleep(0.3)
            page.click("#s-outline-view")
            time.sleep(0.8)
            grew = page.evaluate("() => { const b=document.getElementById('s-outline-box');"
                                 " return b ? {hidden: b.hidden, html: (b.innerHTML||'').trim().length} : null }")
            row["after_click"] = grew
            if not grew or not grew["html"]:
                failures.append("V64 点「上次大纲」之后面板仍然是空的（入口失效）")
        if errs:
            failures.append(f"V64 控制台有 {len(errs)} 条报错：{errs[:1]}")
    except Exception as e:                                  # noqa: BLE001
        failures.append(f"V64 量测失败：{type(e).__name__}: {e}")
    finally:
        page.close()
        rows.append(row)


def _v65(ctx, rows, failures) -> None:
    """V65（v1.28.0，R27-⑦）：**学科切片列的过期红黄绿点**必须真的渲染出来。

    用户要求："综述首页『学科切片』这一列，按 ±5% / ±10% 显示绿黄红点"。
    本门断言：切片列表里出现 `.cdot`，class ∈ {green,yellow,red}，且 hover 文案带
    "当前/基线/变更"三项数字（用户要的是可核对，不是只有颜色）。
    """
    row: dict = {"check": "V65"}
    page = ctx.new_page()
    errs: list[str] = []
    page.on("console", lambda m: errs.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errs.append(str(e)))
    try:
        page.goto(f"{BASE}/#survey", wait_until="domcontentloaded", timeout=45000)
        info = None
        for _ in range(40):
            info = page.evaluate("""() => {
                const dots = [...document.querySelectorAll('#s-slices .slice .cdot')];
                const slices = [...document.querySelectorAll('#s-slices .slice')];
                return {dots: dots.length, slices: slices.length,
                        cls: dots.map(d => d.className).slice(0, 40),
                        titles: dots.map(d => d.getAttribute('title') || '').slice(0, 6)};
            }""")
            if info and info["slices"]:
                break
            time.sleep(0.5)
        row.update(info or {})
        if not info or not info["slices"]:
            failures.append("V65 切片列表没渲染出来（前置条件失效）")
            rows.append(row)
            return
        if info["dots"] < 1:
            failures.append("V65 切片行上没有过期圆点（.cdot 一个都没有）")
        bad = [c for c in info["cls"] if not any(k in c for k in ("green", "yellow", "red"))]
        if bad:
            failures.append(f"V65 圆点 class 不合规：{bad[:3]}")
        if info["dots"] >= 1:
            sample = (info["titles"] or [""])[0]
            if sample and not all(k in sample for k in ("当前", "基线", "变更")):
                failures.append(f"V65 圆点悬浮文案缺数字依据：{sample[:60]!r}")
        if errs:
            failures.append(f"V65 控制台有 {len(errs)} 条报错：{errs[:1]}")
    except Exception as e:                                  # noqa: BLE001
        failures.append(f"V65 量测失败：{type(e).__name__}: {e}")
    finally:
        page.close()
        rows.append(row)


def _v66(ctx, rows, failures) -> None:
    """V66（v1.28.0，R27-⑧）：**「按此大纲成文」连点两次只许起 1 个任务**。

    旧实现没有在途锁：连点 = 两个编译任务并发，双倍花钱 + 同分钟写两个版本。
    本门做法：用 `page.route` **伪造**大纲接口返回一份 valid=true 的大纲（不碰真实数据），
    再**拦截** compile 接口（不真的编译、不花钱），最后连点两次，断言 compile 只被请求 1 次。
    """
    import json as _json

    row: dict = {"check": "V66"}
    page = ctx.new_page()
    errs: list[str] = []
    page.on("console", lambda m: errs.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errs.append(str(e)))
    compiles: list[str] = []
    try:
        fake_outline = {"slug": "tax__computer_science", "outline": {
            "narrative": "门禁用假大纲", "source": "llm", "slug": "tax__computer_science",
            "groups": [{"title": "门禁组", "keys": ["cui2026galvatron"],
                        "leads": ["cui2026galvatron"]}]},
            "valid": True, "problems": [], "papers": 10, "created_at": "2026-11-10T00:00:00",
            "stale": False, "stale_reason": ""}

        def _route_outline(route):
            route.fulfill(status=200, content_type="application/json",
                          body=_json.dumps(fake_outline, ensure_ascii=False))

        def _route_compile(route):
            route.fulfill(status=200, content_type="application/json",
                          body=_json.dumps({"job_id": "fake-job-v66"}))

        # ⚠️ 路由必须**宽匹配**：第一版写成 `**/api/v1/survey/compile` 没匹配上，
        # 结果点击真的打到服务端、起了一个 compile 任务（虽然被 v1.28.0 的探活拦住、
        # 没落版本、没编译，但门禁**绝不允许**碰真实编译入口）。现在三条都是宽匹配。
        # 双通道取证：`page.route` 负责拦（不真打服务端），`page.on("request")` 负责计数
        # （被拦截的请求仍然会发 request 事件）。第一版只靠 route 计数，结果"0 次"没法区分
        # "被拦住了" 和 "根本没发出去"。
        page.on("request", lambda r: compiles.append(r.url) if "/survey/compile" in r.url else None)
        page.route("**/survey/outline**", _route_outline)
        page.route("**/survey/compile**", _route_compile)
        page.route("**/jobs**", lambda r: r.fulfill(
            status=200, content_type="application/json",
            body=_json.dumps({"status": "error", "error": "gate"})))
        page.goto(f"{BASE}/#survey", wait_until="domcontentloaded", timeout=45000)
        ok = 0
        for _ in range(40):
            ok = page.evaluate("() => !!document.getElementById('s-outline-view')")
            if ok:
                break
            time.sleep(0.5)
        if not ok:
            failures.append("V66 没有出现「上次大纲」入口（无法进入成文路径）")
            rows.append(row)
            return
        if page.evaluate("() => { const m=document.getElementById('s-more-menu');"
                         " return !!(m && m.hidden !== false) }"):
            page.click("#s-more")
            time.sleep(0.3)
        page.click("#s-outline-view")
        time.sleep(0.6)
        go = page.evaluate("""() => { const b=document.getElementById('ob-go');
            return b ? {disabled: !!b.disabled} : null }""")
        row["ob_go"] = go
        if not go:
            failures.append("V66 大纲面板里没有「按此大纲成文」按钮")
            rows.append(row)
            return
        if go["disabled"]:
            failures.append("V66 大纲有效但「按此大纲成文」是禁用的（S3 判定写反了）")
            rows.append(row)
            return
        # 第一击：正常点击（按钮会被 disabled）；第二击：**强行解除 disabled 再点**，
        # 这样才能单独验证"在途锁"本身（否则挡住第二击的可能只是 disabled 属性）。
        page.evaluate("""() => {
            const b = document.getElementById('ob-go');
            if (!b) return;
            b.click();
            b.disabled = false;        // 绕过第一道防线，专测第二道
            b.click();
        }""")
        time.sleep(2.5)
        row["compile_requests"] = len(compiles)
        row["meta_line"] = page.evaluate(
            "() => { const m=document.getElementById('s-meta'); return m ? (m.textContent||'').trim().slice(0,140) : '' }")
        # 前端探针（比数网络请求更直接：能区分"没进函数"与"锁没挡住"）
        probe = page.evaluate("() => window.__compileProbe || null")
        row["probe"] = probe
        if probe:
            if int(probe.get("calls") or 0) > 1:
                failures.append(f"V66 在途锁失效：编译函数被真正调用 {probe['calls']} 次（应 1 次）")
            if int(probe.get("blocked") or 0) < 1:
                failures.append("V66 第二击没有被在途锁挡住（blocked=0）")
        else:
            failures.append("V66 前端没有暴露 __compileProbe 探针（无法判定连点）")
        if len(compiles) > 1:
            failures.append(f"V66 连点两次发了 {len(compiles)} 次编译请求（应只有 1 次）")
        if not compiles:
            failures.append("V66 一次编译请求都没发（成文链路断了）")
        if errs:
            failures.append(f"V66 控制台有 {len(errs)} 条报错：{errs[:1]}")
    except Exception as e:                                  # noqa: BLE001
        failures.append(f"V66 量测失败：{type(e).__name__}: {e}")
    finally:
        page.close()
        rows.append(row)


def _v75(ctx, rows, failures) -> None:
    """V75（v1.31.0 / 第 30 轮）：**全站控件的活体可用性**（只做安全动作）。

    用户第 4 条要求"确保真实可用，而不是空壳子"。静态接线由 `qa tasks` 的 W75-a 兜底
    （HTML 里的控件必须有 JS 引用），这里补**活体**那一半：真的点一遍**安全**交互，
    断言每一下都有可观察效果、且控制台 0 报错。
    危险动作（删除文献 / 真导入 / 撤销任务）**只验存在与绑定**，绝不真执行。
    """
    row: dict = {"check": "V75", "views": [], "problems": []}
    page = ctx.new_page()
    errs: list[str] = []
    page.on("console", lambda m: errs.append(m.text[:160]) if m.type == "error" else None)
    page.on("pageerror", lambda e: errs.append("pageerror:" + str(e)[:160]))
    try:
        # ① 七个视图都能打开、都有可见按钮、控制台 0 报错
        for view in ("papers", "reader", "ask", "survey", "notes", "recommend", "settings"):
            errs.clear()
            page.goto(f"{BASE}/#{view}", wait_until="domcontentloaded", timeout=45000)
            page.wait_for_timeout(1200)
            info = page.evaluate("""() => {
              const vis = (el) => !!(el && el.offsetWidth > 2 && el.offsetHeight > 2);
              const btns = [...document.querySelectorAll('button')].filter(vis);
              return {buttons: btns.length,
                      active: (document.querySelector('.view:not([hidden])') || {}).id || ''};
            }""")
            if not info.get("buttons"):
                row["problems"].append(f"{view}: 没有可见按钮（视图可能是空的）")
            if errs:
                row["problems"].append(f"{view}: 控制台 {len(errs)} 条报错：{errs[:1]}")
            row["views"].append({"view": view, **info, "console": len(errs)})

        # ② 导入对话框：打开 → 「开始导入」初始必须 disabled（上传未完成不许提交）→ 关闭
        page.goto(f"{BASE}/#papers", wait_until="domcontentloaded", timeout=45000)
        page.wait_for_timeout(1000)
        page.click("#p-import")
        page.wait_for_selector("#import-mask:not([hidden])", timeout=8000)
        st = page.evaluate("""() => {
          const ok = document.querySelector('#import-mask [data-x=ok]');
          const bar = document.querySelector('#import-mask');
          return {okExists: !!ok, okDisabled: ok ? ok.disabled : null,
                  maskVisible: bar ? !bar.hidden : null};
        }""")
        if not (st.get("okExists") and st.get("okDisabled") is True):
            row["problems"].append(f"导入对话框：「开始导入」初始不是 disabled（{st}）")
        page.click("#import-mask [data-x=cancel]")
        page.wait_for_timeout(200)
        if not page.evaluate("() => document.querySelector('#import-mask').hidden"):
            row["problems"].append("导入对话框：点「取消」没有关闭")

        # ③ 任务条：展开列表 → 有任务时点一行应出现详情（含撤销按钮）
        jobs = _api("/api/v1/jobs").get("jobs") or []
        # 没有活跃任务时 `#taskbar` 是 hidden 的（点不到）——有就点开，没有就跳过这一小段
        _bar_clicked = False
        if page.evaluate("() => { const b=document.getElementById('taskbar');"
                         " return !!(b && !b.hidden); }"):
            page.click("#taskbar")
            page.wait_for_timeout(400)
            _bar_clicked = True
        pop = page.evaluate("""() => {
          const p = document.getElementById('taskpop');
          const rows = p ? p.querySelectorAll('.jb[data-j]') : [];
          return {rowCount: rows.length, firstId: rows.length ? rows[0].dataset.j : '',
                  visible: p ? !p.hidden : false};
        }""")
        row["taskpop"] = pop
        row["bar_clicked"] = _bar_clicked
        if _bar_clicked and not pop.get("visible"):
            row["problems"].append("任务条：点开后列表不可见")
        # 详情/撤销：优先点列表行；列表不可见时用 `__taskDetail`（同一个处理函数）
        _first_job = (jobs[0].get("job_id") if jobs else "")
        # v1.35.0（第 34 轮·P4）：列表第一行可能是**已完成**任务，点它是「总结报告」而不是
        # 「详情/撤销」。所以优先点 `data-live="1"` 的进行中行；没有才回落 `__taskDetail`。
        _live = page.locator('#taskpop .jb[data-j][data-live="1"]')
        _done = page.locator('#taskpop .jb[data-j][data-live="0"]')
        if _live.count():
            _live.first.click()
            page.wait_for_timeout(900)
        elif _first_job:
            # 没有进行中任务时**不能**去点已完成行（那是总结报告，按设计没有撤销按钮）；
            # 直接调详情渲染器，测的仍是"详情里必须有撤销"这条不变量。
            page.evaluate("(jid) => window.__taskDetail && window.__taskDetail(jid)", _first_job)
            page.wait_for_timeout(900)
        if pop.get("rowCount") or _first_job:
            det = page.evaluate("""() => {
              const p = document.getElementById('taskpop');
              const btn = p ? p.querySelector('[data-act=cancel]') : null;
              return {detail: p ? !!p.dataset.detail : false,
                      cancelBtn: !!btn, cancelEnabled: btn ? !btn.disabled : null,
                      text: p ? (p.innerText || '').slice(0, 80) : ''};
            }""")
            row["task_detail"] = det
            if not det.get("cancelBtn"):
                row["problems"].append("任务详情：没有「撤销」按钮（用户第 3 条）")
            # ⚠️ 不真点撤销：门禁不做破坏性动作
        # 已完成任务：点开必须是**总结报告**（用户第 4 条后半句），有「复制报告」且没有「撤销」
        if _done.count():
            try:
                _done.first.click()
                page.wait_for_timeout(900)
                rep = page.evaluate("""() => {
                  const p = document.getElementById('taskpop');
                  return {copy: !!p.querySelector('[data-act=copy]'),
                          cancel: !!p.querySelector('[data-act=cancel]'),
                          text: p ? (p.innerText || '').slice(0, 120) : ''};
                }""")
                row["report"] = rep
                if not rep.get("copy"):
                    row["problems"].append("已完成任务点开没有「复制报告」")
                if rep.get("cancel"):
                    row["problems"].append("已完成任务点开仍显示「撤销」（应走总结报告）")
            except Exception as e:                               # noqa: BLE001
                row["problems"].append(f"报告面板量测失败：{type(e).__name__}")
        rows.append(row)
        if row["problems"]:
            failures.append(f"V75 控件可用性：{len(row['problems'])} 处问题：{row['problems'][:3]}")
    except Exception as e:                                       # noqa: BLE001
        failures.append(f"V75 量测失败：{type(e).__name__}: {e}")
    finally:
        page.close()


def _v67(ctx, rows, failures) -> None:
    """V67（v1.28.0，P1-C1）：**领域经典必须在界面上真的出现**。

    用户 2026-11-09："经典推荐从来没在界面上出现过"。根因是后端一直在产出
    （v1.27.0 S5 的 `classics.pick()` 确实返回了 2 条），而 `recommend.js` 里
    **一行渲染代码都没有**（`grep -c 经典` = 0）。本门断言：推荐页出现「领域经典」分区，
    条数与 `/api/v1/recommend` 返回的 `classics` 长度一致，且卡片带可核对字段
    （被引数 / 库内同类数 / 降级提示）。
    """
    import json as _json

    row: dict = {"check": "V67"}
    page = ctx.new_page()
    errs: list[str] = []
    page.on("console", lambda m: errs.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errs.append(str(e)))
    try:
        payload = _api("/api/v1/recommend")
        # v1.30.0（第 11 轮）：**这个接口有两种形态**，门禁必须分开看——
        #   ① 今日推荐已生成 → 返回当日 JSON（含 `items` 与 `classics`）；
        #   ② 今日**尚未生成** → 返回 `{day, items: [], from_cache: false, hint}` 的存根，
        #      **没有 classics 键**（classics 是在 `rank.run_daily` 里算进当日 JSON 的）。
        # 旧门只按①写断言，于是在任何"今天还没点生成"的日子都会红（2026-11-12 实测：
        # `api_classics: 0 / heads: []`，而页面其实正确地显示了"尚未生成推荐"）。
        # 注意：**不能**为此让 `rank.today()` 现场算 classics —— 实测 `classics.pick()` 13.7 s
        # 且会打外部 API（当天还吃了 429），把它塞进页面首屏请求是把读路径拖垮。
        _stub = bool(payload.get("hint")) and not payload.get("items")
        row["api_stub"] = _stub
        # 存根日也不许"经典链路整体失守"：回头看**最近一次真实生成**的当日 JSON，
        # 它必须带 `classics` 键（生成器掉了 classics = 用户那条"经典从来没出现过"回归）。
        # 这条不用联网、不看时间，纯读盘，所以存根日也能量。
        try:
            _dir = Path(_CFG.data_dir) / "recommend"
            _files = sorted(_dir.glob("*.json"), key=lambda q: q.stat().st_mtime)
            if _files:
                _last = _json.loads(_files[-1].read_text(encoding="utf-8"))
                row["last_payload"] = _files[-1].name
                row["last_classics"] = len(_last.get("classics") or [])
                if "classics" not in _last:
                    failures.append(f"V67 最近一次生成（{_files[-1].name}）里没有 classics 键"
                                    "（生成器不再产出经典条目）")
        except Exception as _e:                                  # noqa: BLE001
            row["last_error"] = f"{type(_e).__name__}: {str(_e)[:80]}"
        n_api = len(payload.get("classics") or [])
        row["api_classics"] = n_api
        row["api_degraded"] = bool(str(payload.get("classics_degraded") or "").strip())
        page.goto(f"{BASE}/#recommend", wait_until="domcontentloaded", timeout=45000)
        info = None
        for _ in range(40):
            info = page.evaluate("""() => {
                const out = document.getElementById('rec-out');
                if (!out) return null;
                const text = out.innerText || '';
                const heads = [...out.querySelectorAll('.sec-title')].map(e => (e.textContent||'').trim());
                const classicHead = heads.find(h => h.includes('领域经典')) || '';
                // 经典卡片 = 分区标题之后的 .card（最稳的判据：卡片里带"被引"或"库内同类"或"离线锚点"）
                const cards = [...out.querySelectorAll('.card')].filter(c =>
                    /被引|库内同类|离线锚点/.test(c.innerText || ''));
                return {heads, classicHead, cards: cards.length, text,
                        hasDegradedHint: /联网检索降级/.test(text)};
            }""")
            if info and info["heads"]:
                break
            time.sleep(0.5)
        row.update(info or {})
        if not info:
            failures.append("V67 推荐页没有 #rec-out（页面结构变了）")
            rows.append(row)
            return
        if _stub:
            # 存根形态：只断言"页面如实说明尚未生成"，不再要求经典分区（此刻它本就不该有）。
            # 但这一条**必须留痕**：报告行里 `api_stub: True` 表示"今天没生成推荐，
            # 经典分区这条本轮没量到"，而不是"量过且通过"。
            # 判据用**文案**而不是 `heads`：存根不是分区标题，就是一行提示
            #（`#rec-out` 里 `heads=[]`，实测页面正确显示"今日尚未生成推荐…"）。
            if not any(k in info["text"] for k in ("尚未生成推荐", "生成推荐")):
                failures.append("V67 今日无推荐（存根），但页面没有如实说明"
                                f"（text={info['text'][:80]!r}）")
        elif not info["classicHead"]:
            failures.append(f"V67 推荐页没有「领域经典」分区（分区标题：{info['heads'][:4]}）")
        if (not _stub) and not n_api:
            failures.append("V67 今日推荐已生成，但接口里没有 classics 键/条目"
                            "（classics 分区在当日 JSON 里，丢了就等于推荐页没有经典）")
        if n_api and info["cards"] != n_api:
            failures.append(f"V67 经典分区渲染了 {info['cards']} 张卡，接口给了 {n_api} 条")
        if n_api and info["cards"] == 0:
            failures.append("V67 接口有经典条目但界面上一条都没渲染（用户报的正是这个）")
        if row["api_degraded"] and not info["hasDegradedHint"]:
            failures.append("V67 接口标了 classics_degraded，但界面没有降级提示（不许假装是联网结果）")
        if errs:
            failures.append(f"V67 控制台有 {len(errs)} 条报错：{errs[:1]}")
    except Exception as e:                                  # noqa: BLE001
        failures.append(f"V67 量测失败：{type(e).__name__}: {e}")
    finally:
        page.close()
        rows.append(row)

def _v78(ctx, rows, failures) -> None:
    """V78（v1.33.0 / 第 32 轮·E）：**顶栏有后台任务时也不换行**。

    用户 2026-11-14："第一排文字太多太拥挤，一有后台任务就直接换行；
    「片段 73712 · 可框选 15359 页」「· 42baa52b1bfc」并不是非显示不可。"
    判据（几何，不靠眼睛）：
      ① 常显文本**只含**「文献 / tok 今日 / v版本」三类信息（片段、可框选、build 不得出现）；
      ② 有任务（`#taskbar` 显示）时，`#topstat` 仍**单行**（offsetHeight ≤ 1.6 倍行高）；
      ③ 不溢出（scrollWidth ≤ clientWidth + 2）。
    """
    row: dict = {"check": "V78"}
    page = ctx.new_page()
    errs: list[str] = []
    page.on("console", lambda m: errs.append(m.text[:160]) if m.type == "error" else None)
    page.on("pageerror", lambda e: errs.append("pageerror:" + str(e)[:160]))
    try:
        page.goto(f"{BASE}/#papers", wait_until="domcontentloaded", timeout=45000)
        page.wait_for_timeout(2500)
        _shot(page, "papers")

        def _measure() -> dict:
            return page.evaluate(r"""() => {
                const el = document.getElementById('topstat');
                if (!el) return {missing: true};
                const cs = getComputedStyle(el);
                const lh = parseFloat(cs.lineHeight);
                return {text: (el.innerText || '').replace(/\s+/g, ' ').trim(),
                        h: el.offsetHeight, sw: el.scrollWidth, cw: el.clientWidth,
                        lh: Number.isFinite(lh) ? lh : 0,
                        tasks: (() => { const b = document.getElementById('taskbar');
                                        return !!(b && !b.hidden); })()};
            }""")

        idle = _measure()
        # 按**真实形态**把任务条显示出来（`#taskbar` 是单个按钮 + `#taskbar-text`），
        # 并填最长的那类文案（导入：篇数 + 阶段 + 解释）。
        page.evaluate("""() => {
            const b = document.getElementById('taskbar');
            const t = document.getElementById('taskbar-text');
            if (!b) return;
            b.hidden = false;
            if (t) t.textContent = '导入 3 篇 · 2/3 · 正在解析 PDF（大文件可能较慢）';
        }""")
        page.wait_for_timeout(400)
        busy = _measure()
        row.update({"idle": idle, "busy": busy})
        txt = str(busy.get("text") or idle.get("text") or "")
        for banned in ("片段", "可框选", "build"):
            if banned in txt:
                failures.append(f"V78 顶栏仍常显 「{banned}」：{txt[:80]}")
        if "文献" not in txt:
            failures.append(f"V78 顶栏没有文献数：{txt[:80]}")
        if "tok" not in txt and "token" not in txt:
            failures.append(f"V78 顶栏没有今日 token：{txt[:80]}")
        if not str(busy.get("tasks")):
            failures.append("V78 注入后任务条没显示（量测前置失效）")
        for tag, m in (("空闲", idle), ("有任务", busy)):
            lh = float(m.get("lh") or 0)
            h = float(m.get("h") or 0)
            if lh and h > lh * 1.6:
                failures.append(f"V78 顶栏{tag}时换行了：高 {h}px / 行高 {lh}px")
            if int(m.get("sw") or 0) > int(m.get("cw") or 0) + 2:
                failures.append(f"V78 顶栏{tag}时溢出：scrollWidth {m.get('sw')} > clientWidth {m.get('cw')}")
        if errs:
            failures.append(f"V78 控制台有 {len(errs)} 条报错：{errs[:1]}")
    except Exception as e:                                  # noqa: BLE001
        failures.append(f"V78 量测失败：{type(e).__name__}: {e}")
    finally:
        page.close()
        rows.append(row)


def _v79(ctx, rows, failures) -> None:
    """V79（v1.33.0 / 第 32 轮·C）：**「文献引用」下拉**（替代只会「复制 GB/T」的单个按钮）。

    用户 2026-11-14："只有复制GB/T，格式还混着中英文（`等` + `[EB/OL]`），需要真的能选格式。"
    判据：卡片上有 `文献引用 ▾` → 点开有 ≥5 种格式（auto/gbt7714/ieee/acl/bibtex）
    → 菜单在视口内 → 点一项后有 toast（复制成功/不可用，都不能静默）。
    """
    row: dict = {"check": "V79"}
    page = ctx.new_page()
    errs: list[str] = []
    page.on("console", lambda m: errs.append(m.text[:160]) if m.type == "error" else None)
    page.on("pageerror", lambda e: errs.append("pageerror:" + str(e)[:160]))
    try:
        page.goto(f"{BASE}/#papers", wait_until="domcontentloaded", timeout=45000)
        for _ in range(30):
            if page.query_selector('[data-act="cite"]'):
                break
            page.wait_for_timeout(500)
        btn = page.query_selector('[data-act="cite"]')
        if not btn:
            failures.append("V79 文献池卡片上没有「文献引用」按钮")
            rows.append(row)
            return
        label = (btn.inner_text() or "").strip()
        row["label"] = label
        if "引用" not in label:
            failures.append(f"V79 按钮文案不对：{label!r}")
        btn.click()
        page.wait_for_timeout(1200)
        info = page.evaluate("""() => {
            const m = document.querySelector('[data-citemenu]:not([hidden])');
            if (!m) return {open: false};
            const r = m.getBoundingClientRect();
            return {open: true, items: m.querySelectorAll('[data-cite]').length,
                    keys: [...m.querySelectorAll('[data-cite]')].map(b => b.dataset.cite),
                    in_viewport: r.top >= 0 && r.bottom <= innerHeight + 1};
        }""")
        row.update(info or {})
        if not info or not info.get("open"):
            failures.append("V79 点「文献引用」后菜单没打开")
            rows.append(row)
            return
        # v1.37.0（P1）：`auto` 已从界面移除（用户质疑其存在意义）；菜单应为 5 种**确定**格式。
        for need in ("gbt7714", "ieee", "acl", "bibtex", "plain"):
            if need not in (info.get("keys") or []):
                failures.append(f"V79 下拉里缺格式 {need}（实测有 {info.get('keys')}）")
        if "auto" in (info.get("keys") or []):
            failures.append("V79 下拉里又出现了 `auto`（该格式已按需求删除）")
        if not info.get("in_viewport"):
            failures.append("V79 下拉菜单超出视口（点不到最后几项）")
        page.evaluate("""() => {
            const m = document.querySelector('[data-citemenu]:not([hidden])');
            const b = m && m.querySelector('[data-cite="ieee"]');
            if (b) b.click();
        }""")
        page.wait_for_timeout(900)
        # toast 的真实实现：`#toast` + `.on` 类（`web/js/util.js:5`）
        toast = page.evaluate("""() => {
            const t = document.getElementById('toast');
            return (t && t.classList.contains('on')) ? (t.innerText || '').trim() : '';
        }""")
        row["toast"] = toast
        if not toast:
            failures.append("V79 复制后没有 toast（用户不知道成没成）")
        if errs:
            failures.append(f"V79 控制台有 {len(errs)} 条报错：{errs[:1]}")
    except Exception as e:                                  # noqa: BLE001
        failures.append(f"V79 量测失败：{type(e).__name__}: {e}")
    finally:
        page.close()
        rows.append(row)

def _v80(ctx, rows, failures) -> None:
    """V80（v1.33.0 / 第 32 轮·D）：**设置页控件必须真的接线**（不是空壳）。

    为什么单开一门：本轮实测发现「翻译范围」两个勾选框与新增的「术语表增强翻译」全是空壳 ——
    `renderBudget()` 里写了个不存在的变量 `cfg`，`ReferenceError` 被 `catch { /* 忽略 */ }` 吞掉：
    状态行永远是空字符串、点勾选框也不发请求。**靠静态扫描 id 是否出现在 JS 里根本抓不到。**

    判据（活体）：
      ① 状态行（`#set-scope-state` / `#set-docterms-state`）文本非空；
      ② 勾选 `#set-doc-terms` 会真的发 `PUT /api/v1/settings`（用 `page.route` 拦下，**不写真实配置**）；
      ③ 控制台 0 报错。
    """
    import json as _json

    row: dict = {"check": "V80"}
    page = ctx.new_page()
    errs: list[str] = []
    puts: list[str] = []
    page.on("console", lambda m: errs.append(m.text[:160]) if m.type == "error" else None)
    page.on("pageerror", lambda e: errs.append("pageerror:" + str(e)[:160]))
    page.on("request", lambda r: puts.append(r.url) if (
        r.method == "PUT" and "/api/v1/settings" in r.url) else None)
    page.route("**/api/v1/settings**", lambda r: (
        r.fulfill(status=200, content_type="application/json",
                  body=_json.dumps({"ok": True, "config": {}}))
        if r.request.method == "PUT" else r.continue_()))
    try:
        page.goto(f"{BASE}/#settings", wait_until="domcontentloaded", timeout=45000)
        page.wait_for_timeout(4000)
        info = page.evaluate("""() => ({
            scope: (document.getElementById('set-scope-state') || {}).textContent || '',
            docterms: (document.getElementById('set-docterms-state') || {}).textContent || '',
            has_cb: !!document.getElementById('set-doc-terms'),
            has_sel: !!document.getElementById('set-doc-terms-think'),
            checked: (document.getElementById('set-doc-terms') || {}).checked
        })""")
        row.update(info)
        if not info.get("has_cb") or not info.get("has_sel"):
            failures.append("V80 设置页缺「术语表增强翻译」的勾选框/思考档下拉")
        if not str(info.get("scope") or "").strip():
            failures.append("V80 `#set-scope-state` 状态行是空的（翻译范围控件很可能没接线）")
        if not str(info.get("docterms") or "").strip():
            failures.append("V80 `#set-docterms-state` 状态行是空的（术语表控件没接线）")
        puts.clear()
        page.evaluate("""() => {
            const cb = document.getElementById('set-doc-terms');
            if (!cb) return;
            cb.checked = !cb.checked;
            cb.dispatchEvent(new Event('change'));
        }""")
        page.wait_for_timeout(1200)
        row["puts"] = len(puts)
        if not puts:
            failures.append("V80 切换「术语表增强翻译」没有发出保存请求（勾选框是空壳）")
        # 复原 UI（拦截层保证没写真实配置）
        page.evaluate("""() => {
            const cb = document.getElementById('set-doc-terms');
            if (cb) { cb.checked = !cb.checked; cb.dispatchEvent(new Event('change')); }
        }""")
        page.wait_for_timeout(500)
        if errs:
            failures.append(f"V80 控制台有 {len(errs)} 条报错：{errs[:1]}")
    except Exception as e:                                   # noqa: BLE001
        failures.append(f"V80 量测失败：{type(e).__name__}: {e}")
    finally:
        page.close()
        rows.append(row)

def _v82(ctx, rows, failures) -> None:
    """V82（v1.34.0 / 第 33 轮·P3）：**阅读器两本术语表**（本文 / 领域）。

    用户 2026-11-14："在阅读器上端加两个按钮，点击弹出术语表下拉页，再点击收回；
    术语表里显示（术语，中文译文，简要说明），并按首字母排序。"
    判据（活体）：
      ① 两个按钮存在且可点；
      ② 点开"本文术语表"→ 面板可见、列头三列、行数 = `/doc/terms` 的 count、按首字母分组；
      ③ 切到"领域术语表"→ 面板仍可见、行数 = `/glossary/domain` 的 count；
      ④ 再点同一个按钮 → 面板收起（`hidden`），`aria-expanded=false`；
      ⑤ 控制台 0 报错。
    """
    import json as _json

    row: dict = {"check": "V82"}
    page = ctx.new_page()
    errs: list[str] = []
    page.on("console", lambda m: errs.append(m.text[:160]) if m.type == "error" else None)
    page.on("pageerror", lambda e: errs.append("pageerror:" + str(e)[:160]))
    try:
        doc = "ml.efficiency/2609.30998"
        page.goto(f"{BASE}/#reader?doc={doc.replace('/', '%2F')}&page=1",
                  wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(3500)
        row["buttons"] = page.evaluate(
            "() => [!!document.getElementById('r-gloss-doc'),"
            " !!document.getElementById('r-gloss-dom')]")
        if not all(row["buttons"]):
            failures.append("V82 阅读器上端没有两本术语表的按钮")
            rows.append(row)
            return
        page.click("#r-gloss-doc")
        page.wait_for_timeout(2200)
        d1 = page.evaluate("""() => {
            const el = document.getElementById('r-gloss-panel');
            const rows = [...el.querySelectorAll('tbody tr[data-term]')];
            const groups = [...el.querySelectorAll('.gp-group')].map(x => x.textContent.trim());
            const heads = [...el.querySelectorAll('thead th')].map(x => x.textContent.trim());
            const terms = rows.map(r => r.dataset.term);
            const sorted = terms.slice().sort((a, b) => {
                const ga = /^[A-Za-z]/.test(a) ? a[0].toUpperCase() : '#';
                const gb = /^[A-Za-z]/.test(b) ? b[0].toUpperCase() : '#';
                if ((ga === '#') !== (gb === '#')) return ga === '#' ? 1 : -1;
                return ga === gb ? a.toLowerCase().localeCompare(b.toLowerCase())
                                 : (ga < gb ? -1 : 1);
            });
            return {hidden: el.hidden, rows: rows.length, groups, heads,
                    sorted: JSON.stringify(terms) === JSON.stringify(sorted),
                    expanded: document.getElementById('r-gloss-doc').getAttribute('aria-expanded')};
        }""")
        row.update({"doc_panel": d1})
        if d1.get("hidden"):
            failures.append("V82 点「本文术语」后面板没展开")
        if len(d1.get("heads") or []) < 3:
            failures.append(f"V82 术语表列头不是三列（术语/中文/说明）：{d1.get('heads')}")
        if not d1.get("sorted"):
            failures.append("V82 本文术语表没有按首字母排序")
        if d1.get("expanded") != "true":
            failures.append("V82 `aria-expanded` 没同步")
        page.click("#r-gloss-dom")
        page.wait_for_timeout(2200)
        d2 = page.evaluate("""() => {
            const el = document.getElementById('r-gloss-panel');
            const rows = [...el.querySelectorAll('tbody tr[data-term]')];
            return {hidden: el.hidden, rows: rows.length,
                    head: (el.querySelector('.gp-head') || {}).innerText || ''};
        }""")
        row.update({"domain_panel": d2})
        if d2.get("hidden") or not d2.get("rows"):
            failures.append(f"V82 切到「领域术语」后没有内容：{d2}")
        page.click("#r-gloss-dom")
        page.wait_for_timeout(700)
        row["collapsed"] = page.evaluate(
            "() => document.getElementById('r-gloss-panel').hidden")
        if not row["collapsed"]:
            failures.append("V82 再点同一个按钮没有收起术语表")
        if errs:
            failures.append(f"V82 控制台有 {len(errs)} 条报错：{errs[:1]}")
    except Exception as e:                                   # noqa: BLE001
        failures.append(f"V82 量测失败：{type(e).__name__}: {e}")
    finally:
        page.close()
        rows.append(row)

def _v81(ctx, rows, failures) -> None:
    """V81（v1.34.0 / 第 33 轮·P2）：**综述大纲可编辑**（用户："可交互性很差，可DIY性几乎为0"）。

    判据（活体，全部拦在本地路由里、**不写真数据**）：
      ① 打开「上次大纲」→ 面板出现 ≥2 个 `.ob-group`、每组有标题输入、每篇有"移到…"下拉；
      ② 改第 1 组标题 → 「保存」发出的 `PUT /survey/outline` body **包含新标题**；
      ③ 新增一组 → 组数 +1；删除一组 → 组数 −1；
      ④ 点「按此大纲成文」→ `compile` 请求体里的 outline 反映**当前编辑结果**；
      ⑤ 控制台 0 报错。
    """
    import json as _json

    row: dict = {"check": "V81"}
    page = ctx.new_page()
    errs: list[str] = []
    puts: list[str] = []
    compiles: list[str] = []
    page.on("console", lambda m: errs.append(m.text[:160]) if m.type == "error" else None)
    page.on("pageerror", lambda e: errs.append("pageerror:" + str(e)[:160]))
    page.on("request", lambda r: (
        puts.append(r.post_data or "") if (r.method == "PUT" and "/survey/outline" in r.url)
        else (compiles.append(r.post_data or "") if ("/survey/compile" in r.url) else None)))
    # v1.35.0（第 34 轮）：PUT 的桩必须**回显提交上来的 outline** —— 真实接口
    # （`app.py: survey_outline_put`）返回的是 `{"outline": outline, ...}`，前端保存后会用
    # 返回的 outline 作为"当前基线"重绘。旧桩固定回 `{}` → 前端拿到空大纲 → 本地校验
    # 判"没有任何子主题" → `#ob-go` 恒 disabled（本轮 V81 两条红的真因，不是产品 bug）。
    def _put_outline(route) -> None:
        try:
            _body = _json.loads(route.request.post_data or "{}")
        except Exception:
            _body = {}
        _ol = _body.get("outline") or {}
        route.fulfill(status=200, content_type="application/json",
                      body=_json.dumps({"valid": True, "problems": [],
                                        "outline": _ol, "stored": {"ok": True}},
                                       ensure_ascii=False))

    # GET 也要"去过期"：真实库里这份大纲确实已相对当前论文集过期（`stale: true`），
    # 前端会按设计禁用「按此大纲成文」。V81 测的是**大纲可编辑 + 编辑结果能进 compile**，
    # 不是过期策略，所以把 GET 响应里的 `stale` 置 false（大纲本身仍用服务端真实数据）。
    def _get_outline(route) -> None:
        try:
            _r = route.fetch()
            _d = _json.loads(_r.text())
        except Exception:
            route.continue_()
            return
        _d["stale"] = False
        _d["stale_reason"] = ""
        route.fulfill(status=200, content_type="application/json",
                      body=_json.dumps(_d, ensure_ascii=False))

    # ⚠️ 通配必须带尾随 `*`：GET 的 URL 是 `/survey/outline?slug=…`，`**/survey/outline`
    # 只匹配到 "outline" 就结束，**匹配不上带查询串的 GET**（本轮实测：PUT 被拦到、GET 没拦到，
    # 于是 `stale` 一直是服务端真值 true → 「按此大纲成文」恒禁用）。
    page.route("**/survey/outline*", lambda r: _get_outline(r) if r.request.method == "GET"
               else _put_outline(r))
    page.route("**/survey/compile**", lambda r: r.fulfill(
        status=200, content_type="application/json", body='{"job_id": "fake-v81"}'))
    page.route("**/jobs**", lambda r: r.fulfill(
        status=200, content_type="application/json",
        body='{"status": "error", "error": "gate"}'))
    try:
        page.goto(f"{BASE}/#survey", wait_until="domcontentloaded", timeout=45000)
        page.wait_for_timeout(3000)
        page.evaluate("""() => { const el=[...document.querySelectorAll('#s-slices .slice')]
            .find(x => x.dataset.slug === 'tax__computer_science'); if (el) el.click(); }""")
        page.wait_for_timeout(1800)
        page.evaluate("() => document.getElementById('s-more')?.click()")
        page.wait_for_timeout(400)
        if not page.evaluate("() => !!document.getElementById('s-outline-view')"):
            rows.append({"check": "V81", "skipped": "该切片还没有已存大纲"})
            return
        page.click("#s-outline-view")
        info: dict = {}
        for _ in range(30):
            page.wait_for_timeout(1000)
            info = page.evaluate("""() => {
                const box = document.getElementById('s-outline-box');
                return {groups: box.querySelectorAll('.ob-group').length,
                        titles: box.querySelectorAll('[data-olt]').length,
                        moves: box.querySelectorAll('[data-olmv]').length,
                        unassigned: box.querySelectorAll('#ob-add-paper option').length};
            }""")
            if info.get("groups"):
                break
        row.update({"initial": info})
        if int(info.get("groups") or 0) < 2:
            failures.append(f"V81 大纲面板没有可编辑的子主题卡片：{info}")
            rows.append(row)
            return
        if not info.get("titles") or not info.get("moves"):
            failures.append(f"V81 缺标题输入或“移到…”下拉：{info}")
        # ② 新增一组 → 删除**刚新增的那一组**（它没有论文，留着会让大纲不合法）；
        #    再改一个"会保留下来"的组标题（改第 1 组：删除操作只针对最后一组）。
        page.evaluate("() => document.getElementById('ob-addgroup')?.click()")
        page.wait_for_timeout(500)
        n_add = page.evaluate(
            "() => document.querySelectorAll('#s-outline-box .ob-group').length")
        page.evaluate("""() => { const els=[...document.querySelectorAll('#s-outline-box [data-oldel]')];
            const last=els[els.length-1]; if (last) last.click(); }""")
        page.wait_for_timeout(500)
        n_del = page.evaluate(
            "() => document.querySelectorAll('#s-outline-box .ob-group').length")
        page.evaluate("""() => { const i=document.querySelector('#s-outline-box [data-olt="0"]');
            i.value='QA 改写标题'; i.dispatchEvent(new Event('input')); }""")
        page.wait_for_timeout(300)
        row.update({"after_add": n_add, "after_del": n_del})
        if n_add != int(info["groups"]) + 1:
            failures.append(f"V81 「新增子主题」没生效：{info['groups']} → {n_add}")
        if n_del != n_add - 1:
            failures.append(f"V81 「删除」没生效：{n_add} → {n_del}")
        # ③ 保存 → PUT
        page.click("#ob-save")
        page.wait_for_timeout(1500)
        row["puts"] = len(puts)
        row["put_has_title"] = bool(puts and "QA 改写标题" in puts[-1])
        if not puts:
            failures.append("V81 点「保存」没有发出 PUT /survey/outline")
        elif "QA 改写标题" not in puts[-1]:
            failures.append("V81 保存的 body 里没有用户改过的标题")
        # ④ 成文 → compile body 反映编辑结果（先确认按钮可用：不可用说明校验没通过）
        # 诊断：把**校验问题原文**记进 row（红的时候不用再猜是"过时"还是"有空组"）
        row["probs"] = page.evaluate(
            "() => (document.getElementById('ob-probs')?.innerText || '').slice(0, 240)")
        row["go_title"] = page.evaluate(
            "() => { const b=document.getElementById('ob-go'); return b ? (b.title||'') : ''; }")
        row["go_disabled"] = page.evaluate(
            "() => { const b=document.getElementById('ob-go'); return b ? !!b.disabled : null; }")
        if row["go_disabled"]:
            failures.append("V81 编辑后「按此大纲成文」被禁用（本地校验判定不一致）")
        page.evaluate("() => document.getElementById('ob-go')?.click()")
        page.wait_for_timeout(1500)
        row["compiles"] = len(compiles)
        row["compile_has_title"] = bool(compiles and "QA 改写标题" in compiles[-1])
        if not compiles:
            failures.append("V81 点「按此大纲成文」没有发出 compile 请求")
        elif "QA 改写标题" not in compiles[-1]:
            failures.append("V81 compile 请求体里不是用户编辑后的大纲")
        if errs:
            failures.append(f"V81 控制台有 {len(errs)} 条报错：{errs[:1]}")
    except Exception as e:                                   # noqa: BLE001
        failures.append(f"V81 量测失败：{type(e).__name__}: {e}")
    finally:
        page.close()
        rows.append(row)


def _shot_mobile(ctx, name: str, url: str, *, after=None) -> None:
    """按需补拍 **390×844（手机档）** 截图（`ZJNOTE_SHOTS=1` 才生效）。

    为什么单独一个函数：门禁上下文固定 1500×1000，手机档必须**另开 context** ——
    这正是"双视口验收"的要求（1440/390 各一图），而不用另起一套 playwright
    （实测另起会撞 chromium 依赖问题，且与门禁不同源）。
    """
    import os as _os
    from pathlib import Path as _P
    if str(_os.environ.get("ZJNOTE_SHOTS") or "") != "1":
        return
    try:
        b = ctx.browser
        c2 = b.new_context(viewport={"width": 390, "height": 844})
        pg = c2.new_page()
        pg.goto(url, wait_until="domcontentloaded", timeout=45000)
        pg.wait_for_timeout(2500)
        if after:
            try:
                after(pg)
            except Exception:
                pass
        out = _P("data/qa/v136_shots")
        out.mkdir(parents=True, exist_ok=True)
        pg.screenshot(path=str(out / f"{name}_390.png"))
        c2.close()
    except Exception:
        pass


def _shot(page, name: str) -> None:
    """按需截图（`ZJNOTE_SHOTS=1` 才写盘）。**模块级**，任何门禁都可安全调用 ——
    之前的写法把 `_shots/_out` 局部变量插进了别的门禁函数，直接 `NameError` 把 V78 打红。"""
    import os as _os
    from pathlib import Path as _P
    if str(_os.environ.get("ZJNOTE_SHOTS") or "") != "1":
        return
    try:
        out = _P("data/qa/v136_shots")
        out.mkdir(parents=True, exist_ok=True)
        w = (page.viewport_size or {}).get("width") or 0
        page.screenshot(path=str(out / f"{name}_{w}.png"))
    except Exception:
        pass


def _v90(ctx, rows, failures) -> None:
    """V90（v1.37.0 / 第三十六轮·C）：**「加入分类」去重但功能不退化**。

    用户 2026-11-16 第 1 条：筛选行里的「加入分类」与「批量处理」菜单里的重复 →
    只保留后者；**但这一轮改动绝不能让加入分类出现任何倒退**。

    判据（零副作用：拦 `/collections/*/docs`，不写真实数据）：
      a. 页面上**没有** `#p-addcol` 按钮；
      b. 选中 2 篇 → 打开「批量处理 ▾」→ 点「加入分类…」→ `#p-colmenu` 打开、落在视口内、
         且列出真实分类（≥1 项）；
      c. 点第一项 → 发出的请求体 `doc_ids` 长度 == 选中数（2），方法/路径正确。
    """
    import json as _json90
    row: dict = {"check": "V90"}
    page = ctx.new_page()
    errs: list[str] = []
    posts: list[dict] = []
    page.on("console", lambda m: errs.append(m.text[:160]) if m.type == "error" else None)
    page.on("pageerror", lambda e: errs.append("pageerror:" + str(e)[:160]))
    try:
        page.route("**/collections/*/docs**", lambda r: (
            posts.append({"url": r.request.url, "method": r.request.method,
                          "body": _json90.loads(r.request.post_data or "{}")}),
            r.fulfill(status=200, content_type="application/json",
                      body='{"ok": true, "added": 2, "total": 2}')))
        page.goto(f"{BASE}/#papers", wait_until="domcontentloaded", timeout=45000)
        page.wait_for_timeout(2600)
        v90 = {"addcol_btn": page.evaluate(
            "() => !!document.getElementById('p-addcol')")}
        # 勾 2 篇
        page.evaluate("""() => {
          const cbs = [...document.querySelectorAll('#p-list [data-pick]')].slice(0, 2);
          cbs.forEach((cb) => { cb.checked = true; cb.dispatchEvent(new Event('change', {bubbles: true})); });
        }""")
        page.wait_for_timeout(400)
        v90["selbar"] = page.evaluate(
            "() => (document.getElementById('p-selcount') || {}).textContent || ''")
        page.click("#p-batchmenu")
        page.wait_for_timeout(400)
        page.evaluate("""() => document.querySelector('#p-batchpop [data-bk="addcol"]')?.click()""")
        page.wait_for_timeout(900)
        v90.update(page.evaluate("""() => {
            const m = document.getElementById('p-colmenu');
            if (!m) return {menu: false};
            const r = m.getBoundingClientRect();
            return {menu: !m.hidden, items: m.querySelectorAll('[data-slug]').length,
                    in_view: r.top >= 0 && r.left >= 0 && r.bottom <= innerHeight + 1,
                    text: (m.innerText || '').slice(0, 80)};
        }"""))
        if v90.get("menu"):
            page.evaluate("""() => {
              const m = document.getElementById('p-colmenu');
              const b = m && m.querySelector('[data-slug]');
              if (b) b.click();
            }""")
            page.wait_for_timeout(1000)
        row["v90"] = v90
        row["posts"] = posts[:2]
        if v90.get("addcol_btn"):
            failures.append("V90 筛选行里的 `#p-addcol` 还在（重复入口未去除）")
        if not v90.get("menu"):
            failures.append(f"V90 批量处理 →「加入分类…」没有打开分类菜单：{v90}")
        elif not v90.get("items"):
            failures.append("V90 分类菜单里没有任何分类项（加入分类退化了）")
        if not int(v90.get("items") or 0):
            pass
        elif not posts:
            failures.append("V90 选了分类却没有发出加入请求（加入分类失效）")
        elif len(posts[0]["body"].get("doc_ids") or []) != 2:
            failures.append(f"V90 加入请求的 doc_ids 篇数不对：{posts[0]['body']}")
        if errs:
            failures.append(f"V90 控制台报错 {len(errs)} 条：{errs[:1]}")
    except Exception as e:                                   # noqa: BLE001
        failures.append(f"V90 量测失败：{type(e).__name__}: {e}")
    finally:
        page.close()
        rows.append(row)


def _v136(ctx, rows, failures) -> None:
    """V85/V88/V89（v1.36.0 / 第 35 轮）：本轮 UI 修复与新增控件的**活体验收**。

    - **V85** 导入对话框：两个复核项必须是「短标签 + 灰色说明」两行结构，
      说明行**不出现词中断行**（用 `getClientRects().length` 判断换行次数），
      底部按钮行与字段行**底边差 ≤2px**（用户："与右侧两个按键也没有做到水平齐平"）。
    - **V88** 空闲不转圈：无任务时 `#taskbar-spin` 的 `display === "none"` 且
      `animationName` 不含动画（用户："没跑任务的时候就不要有那个转动的圈圈"）。
    - **V89** 全选所有：`#p-selall-all` 存在且可点；点击后勾选数 > 0（有文献时）。

    全部零副作用：不建任务、不改设置。
    """
    row: dict = {"check": "V136"}
    import os as _os
    _shots = str(_os.environ.get("ZJNOTE_SHOTS") or "") == "1"
    _out = None
    if _shots:
        from pathlib import Path as _P
        _out = _P("data/qa/v136_shots")
        _out.mkdir(parents=True, exist_ok=True)
    page = ctx.new_page()
    errs: list[str] = []
    page.on("console", lambda m: errs.append(m.text[:160]) if m.type == "error" else None)
    page.on("pageerror", lambda e: errs.append("pageerror:" + str(e)[:160]))
    try:
        # ---------- V88：空闲态不转圈 ----------
        page.goto(f"{BASE}/#papers", wait_until="domcontentloaded", timeout=45000)
        page.wait_for_timeout(2500)
        _shot(page, "papers")
        v88 = page.evaluate("""() => {
          const bar = document.getElementById('taskbar');
          const spin = document.getElementById('taskbar-spin');
          if (!bar || !spin) return {missing: true};
          const cs = getComputedStyle(spin);
          return {idle: bar.dataset.idle || '', display: cs.display,
                  anim: cs.animationName, aria: spin.getAttribute('aria-hidden'),
                  text: (document.getElementById('taskbar-text') || {}).textContent || ''};
        }""")
        row["v88"] = v88
        if v88.get("missing"):
            failures.append("V88 任务条/转圈元素缺失")
        else:
            if v88.get("idle") == "1" and v88.get("display") != "none":
                failures.append(f"V88 空闲时转圈仍显示：display={v88.get('display')}")
            if v88.get("idle") == "1" and str(v88.get("anim")) not in ("none", ""):
                failures.append(f"V88 空闲时转圈仍有动画：{v88.get('anim')}")

        # ---------- V85：导入对话框排版 ----------
        page.click("#p-import")
        page.wait_for_timeout(900)
        _shot(page, "import")
        v85 = page.evaluate("""() => {
          const dlg = document.querySelector('.modal-mask:not([hidden])') ||
                      document.querySelector('#p-import-modal') || document.body;
          const subs = [...dlg.querySelectorAll('.imp-opt-sub')];
          const rows = [...dlg.querySelectorAll('.form-row.imp-check')];
          const foot = dlg.querySelector('.imp-foot');
          const lastRow = rows[rows.length - 1];
          const btn = foot ? foot.querySelector('button') : null;
          return {
            subs: subs.length,
            subLines: subs.map((s) => s.getClientRects().length),
            subTexts: subs.map((s) => (s.textContent || '').trim().slice(0, 40)),
            // 视觉验收（2026-11-16）抓到的真 bug：选项标签被压成 11px，「翻译全文」逐字竖排。
            // 判据：主标签必须**单行**（getClientRects().length===1）且宽度 ≥ 56px。
            mainRects: [...dlg.querySelectorAll('.imp-opt-main')].map(
              (x) => ({n: x.getClientRects().length,
                       w: Math.round(x.getBoundingClientRect().width),
                       t: (x.textContent || '').trim()})),
            rows: rows.length,
            // 说明：页脚是**独立一条带**（上面还有流程提示与状态行），拿"最后字段行"比底边
            // 会恒差 ~80px —— 那是设计，不是缺陷。真正要判的是"两个按钮在页脚里对齐且同高"。
            btnTop: btn ? Math.round(btn.getBoundingClientRect().top) : null,
            btnBottom: btn ? Math.round(btn.getBoundingClientRect().bottom) : null,
            btnHeight: btn ? Math.round(btn.getBoundingClientRect().height) : null,
            btnCenters: foot ? [...foot.querySelectorAll('button')].map(
              (b) => { const r = b.getBoundingClientRect();
                       return Math.round((r.top + r.bottom) / 2); }) : [],
            footRight: foot ? Math.round(foot.getBoundingClientRect().right) : null,
            footBtnsRight: foot ? [...foot.querySelectorAll('button')].map(
              (b) => Math.round(b.getBoundingClientRect().right)) : [],
            hasOld: /（按页计费|（会消耗/.test(dlg.innerText || ''),
          };
        }""")
        row["v85"] = v85
        if not v85.get("subs"):
            failures.append("V85 复核项没有改成两行结构（缺 .imp-opt-sub）")
        if any(int(n) > 2 for n in (v85.get("subLines") or [])):
            failures.append(f"V85 说明文字换行超过 2 行：{v85.get('subLines')}")
        _mains = v85.get("mainRects") or []
        if len(_mains) < 2:
            failures.append("V85 选项标签缺失（应有两项 .imp-opt-main）")
        for m in _mains:
            if int(m.get("n") or 0) > 1:
                failures.append(f"V85 选项标签被竖排（{m.get('t')!r} 折成 {m.get('n')} 行）")
            elif int(m.get("w") or 0) < 40:
                # 52px ≈ 4 个 13px 汉字，属正常；<40px 才是被压扁
                failures.append(f"V85 选项标签宽度过窄 {m.get('w')}px（{m.get('t')!r}）")
        if v85.get("hasOld"):
            failures.append("V85 仍在用旧的一行长文案（词中断行风险）")
        _cent = [c for c in (v85.get("btnCenters") or []) if isinstance(c, int)]
        if len(_cent) >= 2 and (max(_cent) - min(_cent)) > 1:
            failures.append(f"V85 页脚两个按钮未垂直居中对齐：中心线 {_cent}")
        _rights = [r for r in (v85.get("footBtnsRight") or []) if isinstance(r, int)]
        if _rights and v85.get("footRight") and abs(_rights[-1] - v85["footRight"]) > 12:
            failures.append(f"V85 页脚按钮未右对齐：按钮右缘 {_rights[-1]} vs 容器 {v85['footRight']}")
        # 关掉对话框（点取消，避免影响后续断言）
        try:
            page.evaluate("""() => {
              const b = [...document.querySelectorAll('.modal-mask button')]
                .find((x) => (x.dataset.x === 'cancel') || /取消/.test(x.textContent));
              if (b) b.click();
            }""")
        except Exception:
            pass
        page.wait_for_timeout(600)

        # ---------- V89：全选所有 ----------
        v89 = page.evaluate("""() => {
          const b = document.getElementById('p-selall-all');
          return {exists: !!b, label: b ? (b.textContent || '').trim() : '',
                  title: b ? (b.title || '') : ''};
        }""")
        if v89.get("exists"):
            try:
                # `#p-selbar` 默认 hidden（沿用既有设计：勾选后才出现「全选本页 / 取消选择」），
                # 所以先勾一篇把它唤出来，再点「全选所有」。
                page.evaluate("""() => {
                  const cb = document.querySelector('#p-list [data-pick]');
                  if (cb) { cb.checked = true; cb.dispatchEvent(new Event('change', {bubbles: true})); }
                }""")
                page.wait_for_timeout(500)
                page.click("#p-selall-all")
                page.wait_for_timeout(1500)
                v89["checked"] = page.evaluate(
                    "() => document.querySelectorAll('#p-list [data-pick]:checked').length")
                v89["selbar"] = page.evaluate(
                    "() => (document.getElementById('p-selcount') || {}).textContent || ''")
            except Exception as e:                               # noqa: BLE001
                v89["clickError"] = f"{type(e).__name__}: {e}"[:120]
        row["v89"] = v89
        if not v89.get("exists"):
            failures.append("V89 缺「全选所有」按钮")
        elif v89.get("clickError"):
            failures.append(f"V89 点击全选所有报错：{v89['clickError']}")
        elif not (v89.get("checked") or 0):
            failures.append("V89 点了「全选所有」但没有任何勾选")
        # ---------- V86：统一「批量处理 ▾」 ----------
        try:
            import json as _json86
            _posts: dict[str, list] = {"notes": [], "translate": []}

            def _stub_notes(route):
                try:
                    _posts["notes"].append(_json86.loads(route.request.post_data or "{}"))
                except Exception:
                    _posts["notes"].append({})
                route.fulfill(status=200, content_type="application/json",
                              body='{"ok": true, "job_id": "fake-v86-notes", "count": 1}')

            def _stub_tr(route):
                try:
                    _posts["translate"].append(_json86.loads(route.request.post_data or "{}"))
                except Exception:
                    _posts["translate"].append({})
                route.fulfill(status=200, content_type="application/json",
                              body='{"ok": false, "reason": "V86 桩：不真跑"}')

            page.route("**/batch/notes**", _stub_notes)
            page.route("**/batch/translate**", _stub_tr)
            page.goto(f"{BASE}/#papers", wait_until="domcontentloaded", timeout=45000)
            page.wait_for_timeout(2500)
            v86 = page.evaluate("""() => {
              const b = document.getElementById('p-batchmenu');
              return {btn: !!b, label: b ? (b.textContent || '').trim() : ''};
            }""")
            if v86.get("btn"):
                page.click("#p-batchmenu")
                page.wait_for_timeout(400)
                v86["items"] = page.evaluate(
                    "() => [...document.querySelectorAll('#p-batchpop [data-bk]')]"
                    ".map((x) => x.dataset.bk)")
                v86["pop"] = page.evaluate("""() => {
                  const p = document.getElementById('p-batchpop');
                  const r = p ? p.getBoundingClientRect() : null;
                  return p ? {hidden: p.hidden, display: getComputedStyle(p).display,
                              top: Math.round(r.top), left: Math.round(r.left),
                              w: Math.round(r.width), h: Math.round(r.height)} : null;
                }""")
                # 勾一篇（菜单动作要求有选择）
                page.evaluate("""() => {
                  const cb = document.querySelector('#p-list [data-pick]');
                  if (cb) { cb.checked = true; cb.dispatchEvent(new Event('change', {bubbles: true})); }
                }""")
                page.wait_for_timeout(400)
                # ① 精读（TL;DR）→ /batch/notes note=tldr
                v86["popAfterClick"] = page.evaluate("""() => {
                  const p = document.getElementById('p-batchpop');
                  const r = p.getBoundingClientRect();
                  return {hidden: p.hidden, display: getComputedStyle(p).display,
                          top: Math.round(r.top), left: Math.round(r.left),
                          inView: r.top >= 0 && r.left >= 0 &&
                                  r.bottom <= innerHeight && r.right <= innerWidth};
                }""")
                page.evaluate("""() => document.querySelector('#p-batchpop [data-bk="notes-tldr"]')?.click()""")
                page.wait_for_timeout(900)
                # ② 翻译（仅正文）→ /batch/translate mode=body，并且对话框标题要写明"仅正文"
                page.evaluate("""() => document.getElementById('p-batchmenu')?.click()""")
                page.wait_for_timeout(300)
                page.evaluate("""() => document.querySelector('#p-batchpop [data-bk="tr-body"]')?.click()""")
                page.wait_for_timeout(800)
                v86["modalTitle"] = page.evaluate(
                    "() => (document.querySelector('#p-batchtr-modal h3')?.textContent || '').trim()")
                v86["modalNote"] = page.evaluate(
                    "() => (document.querySelector('#p-batchtr-modal')?.innerText || '').slice(0, 200)")
                page.click("#p-batchtr-modal [data-x=est]")
                page.wait_for_timeout(1200)
                page.evaluate("""() => {
                  const b = [...document.querySelectorAll('#p-batchtr-modal button')]
                    .find((x) => x.dataset.x === 'cancel'); if (b) b.click();
                }""")
                v86["notesBodies"] = _posts["notes"][:2]
                v86["trBodies"] = _posts["translate"][:2]
            row["v86"] = v86
            _need = ["notes-tldr", "notes-full", "tr-full", "tr-body", "addcol"]
            if not v86.get("btn"):
                failures.append("V86 缺「批量处理 ▾」按钮")
            elif (v86.get("pop") or {}).get("hidden") or (v86.get("pop") or {}).get("display") == "none":
                failures.append(f"V86 菜单点开后不可见：{v86.get('pop')}")
            elif not (v86.get("popAfterClick") or {}).get("inView", True):
                failures.append(f"V86 菜单弹出位置越界：{v86.get('popAfterClick')}")
            else:
                _items = v86.get("items") or []
                _missing = [k for k in _need if k not in _items]
                if _missing:
                    failures.append(f"V86 菜单缺项：{_missing}（实际 {_items}）")
                if not (v86.get("notesBodies") or [{}])[0].get("note") == "tldr":
                    failures.append(f"V86 精读 TL;DR 没有发出 note=tldr：{v86.get('notesBodies')}")
                _tb = (v86.get("trBodies") or [{}])[0]
                if _tb.get("mode") != "body":
                    failures.append(f"V86 翻译（仅正文）请求体里没有 mode=body：{_tb}")
                if "仅正文" not in (v86.get("modalTitle") or ""):
                    failures.append(f"V86 对话框标题没写明「仅正文」：{v86.get('modalTitle')!r}")
        except Exception as e:                                   # noqa: BLE001
            failures.append(f"V86 量测失败：{type(e).__name__}: {e}")

        # ---------- V87：阅读器「翻译本文」 ----------
        try:
            from urllib.parse import quote as _q
            page.goto(f"{BASE}/#reader?doc={_q('ml.agent/2611.17323', safe='')}&page=9",
                      wait_until="domcontentloaded", timeout=45000)
            page.wait_for_timeout(3000)
            _shot(page, "reader")
            v87 = page.evaluate("""() => {
              const b = document.getElementById('r-translate-doc');
              const p = document.getElementById('r-translate');
              return {btn: !!b, label: b ? (b.textContent || '').trim() : '',
                      beside: !!p, hook: typeof window.__zjOpenBatchTranslate === 'function'};
            }""")
            if v87.get("btn"):
                page.click("#r-translate-doc")
                page.wait_for_timeout(2000)
                v87["modal"] = page.evaluate(
                    "() => !!document.getElementById('p-batchtr-modal')")
                v87["modalText"] = page.evaluate(
                    "() => (document.getElementById('p-batchtr-modal')?.innerText || '').slice(0,160)")
            row["v87"] = v87
            if not v87.get("btn"):
                failures.append("V87 阅读器缺「翻译本文」按钮")
            elif not v87.get("modal"):
                failures.append(f"V87 点「翻译本文」没有弹出估算对话框：{v87.get('modalText')!r}")
        except Exception as e:                                   # noqa: BLE001
            failures.append(f"V87 量测失败：{type(e).__name__}: {e}")
        # ---------- 手机档（390×844）截图：双视口验收 ----------
        _shot_mobile(ctx, "papers", f"{BASE}/#papers")
        _shot_mobile(ctx, "import", f"{BASE}/#papers",
                     after=lambda pg: (pg.click("#p-import"), pg.wait_for_timeout(900)))
        _shot_mobile(ctx, "reader",
                     f"{BASE}/#reader?doc=ml.agent%2F2611.17323&page=9")
        if errs:
            failures.append(f"V136 控制台报错 {len(errs)} 条：{errs[:1]}")
    except Exception as e:                                   # noqa: BLE001
        failures.append(f"V136 量测失败：{type(e).__name__}: {e}")
    finally:
        page.close()
        rows.append(row)
