#!/usr/bin/env python3
"""R53：真实视口浏览器量测台（Playwright Chromium + 本地系统库）。

为什么不用 Windows Chrome：无头 Chrome 最小窗口宽 500px，`--window-size=390` 只裁图不改布局
（实测 innerWidth=500），390/768 证据会失真。本模块用 Playwright 真 viewport（已在本机打通）。

职责：截图 / 计算样式 / 元素越界 / 键盘序列 / 控制台错误 / 关键指标。
不写产品、不改业务；输出统一 JSON，供 r53 门禁与证据使用。

用法：
    python3 scripts/r53_browser.py shot --view papers --width 390 --out .work/r53/screens/papers-390.png
    python3 scripts/r53_browser.py measure --views papers,settings --widths 390,768,1440,1920 --json out.json
    python3 scripts/r53_browser.py keyboard --view papers --json out.json
    python3 scripts/r53_browser.py capture --outdir .work/r53/baseline2
可用 `--port` 指定服务端口（默认 8788）。浏览器/系统库不可用时输出 `{"skipped": ...}` 并退出 3。
"""
from __future__ import annotations
import argparse, json, os, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
WORK = ROOT / ".work" / "r53"
BASE = "http://127.0.0.1:8788"


def _prepare() -> tuple[bool, str]:
    try:
        import r53_bootstrap as boot
    except Exception as e:                                       # noqa: BLE001
        return False, f"bootstrap import 失败：{e}"
    res = boot.prepare() if not boot.ready() else {"ok": True, "libdir": boot.libdir()}
    if not res.get("ok"):
        return False, str(res.get("reason") or res)
    ld = res["libdir"]
    cur = os.environ.get("LD_LIBRARY_PATH", "")
    if ld not in cur.split(":"):
        os.environ["LD_LIBRARY_PATH"] = ld + ((":" + cur) if cur else "")
    try:
        from playwright.sync_api import sync_playwright  # noqa: F401
    except Exception as e:                                       # noqa: BLE001
        return False, f"playwright 不可用：{type(e).__name__}: {e}"
    return True, ld


JS_METRICS = r"""
() => {
  const vis = el => { const r = el.getBoundingClientRect(); const s = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden'; };
  const all = [...document.querySelectorAll('body *')].filter(vis);
  let borders = 0, bigBorders = 0; const rads = {}; const fss = {};
  // V50-401：spacing 直方图（像素值 → 出现次数），供 G3 间距基网按"越界值反查元素"诊断。
  // 只加字段：不影响 borders/bigBorders/fontSizes/primaries 等既有门的判据。
  const sp = {paddingTop: {}, paddingRight: {}, paddingBottom: {}, paddingLeft: {},
              marginTop: {}, marginRight: {}, marginBottom: {}, marginLeft: {},
              rowGap: {}, columnGap: {}};
  const spx = v => { const f = parseFloat(v); return isFinite(f) ? Math.round(f * 100) / 100 : null; };
  for (const el of all) {
    const s = getComputedStyle(el); const r = el.getBoundingClientRect();
    const hasBox = parseFloat(s.borderTopWidth) > 0 || parseFloat(s.borderLeftWidth) > 0
      || parseFloat(s.borderRightWidth) > 0;
    if (parseFloat(s.borderTopWidth) > 0 || parseFloat(s.borderLeftWidth) > 0) borders++;
    if (hasBox && r.width * r.height > 20000) bigBorders++;
    rads[s.borderRadius] = (rads[s.borderRadius] || 0) + 1;
    fss[s.fontSize] = (fss[s.fontSize] || 0) + 1;
    for (const p in sp) {
      const raw = s[p];
      if (raw === 'normal' || raw === '') continue;
      const n = spx(raw);
      if (n === null) continue;
      const k = String(n);
      sp[p][k] = (sp[p][k] || 0) + 1;
    }
  }
  const vw = innerWidth, vh = innerHeight;
  const inScroller = (el) => {
    let p = el.parentElement;
    while (p && p !== document.body) {
      const s = getComputedStyle(p);
      if (/(auto|scroll)/.test(s.overflowX)) return true;
      p = p.parentElement;
    }
    return false;
  };
  const out = [];
  for (const el of all) {
    const r = el.getBoundingClientRect();
    if ((r.right > vw + 1 || r.left < -1) && !inScroller(el)) out.push({tag: el.tagName, id: el.id,
      cls: String(el.className).slice(0, 50), left: Math.round(r.left),
      right: Math.round(r.right), w: Math.round(r.width)});
  }
  return {innerWidth, innerHeight, scrollWidth: document.documentElement.scrollWidth,
    clientWidth: document.documentElement.clientWidth,
    rootOverflow: document.documentElement.scrollWidth > document.documentElement.clientWidth + 1,
    borders, bigBorders, radii: rads, fontSizes: fss, spacingHist: sp,
    buttons: [...document.querySelectorAll('button')].filter(vis).length,
    primaries: [...document.querySelectorAll('button.primary')].filter(vis).length,
    topPrimaries: [...document.querySelectorAll('button.primary')].filter(vis)
      .filter(el => !el.closest('.card, .rail, .list')).length,
    overflowElements: out.slice(0, 80), overflowCount: out.length};
}
"""

JS_SPACING = r"""
(spec) => {
  // V50-401：按设计规格（§2.3 间距 4px 基网）逐项采集 padding/margin/gap。
  // spec = [[selector, [props...]], ...]；selector 未命中/不可见时给明确缺失原因，不静默当 0。
  // **必须在激活视图内取元素**：非激活 `.view` 仍留在 DOM 里（只切 display），全局
  // `querySelector(".chip")` 会命中隐藏视图里的残留节点 → 尺寸 0 被误判为"元素缺失"。
  // 因此 selector 先按 `#view-<active>` 作用域找，找不到再退回"全局 + 可见性过滤"。
  const px = v => { const f = parseFloat(v); return isFinite(f) ? Math.round(f * 100) / 100 : null; };
  const visible = el => {
    if (!el) return null;
    const r = el.getBoundingClientRect();
    const cs = getComputedStyle(el);
    if (r.width > 0 && r.height > 0 && cs.display !== "none" && cs.visibility !== "hidden") return el;
    return null;
  };
  const activeView = (document.querySelector(".view.active") || {}).id || "";
  const out = {};
  for (const [sel, props] of spec) {
    let el = null;
    if (activeView) el = visible(document.querySelector("#" + activeView + " " + sel));
    let scope = activeView ? "active_view" : "document";
    if (!el) { el = visible(document.querySelector(sel)); scope = "document"; }
    if (!el) {
      // 只在**当前视图作用域**判缺失：别处视图里的同名节点与本视图无关，
      // 拿它当"hidden 失败"会把每个视图都染红（旧版全站 querySelector 的坑）。
      let scopeEl = document.querySelector((activeView ? "#" + activeView + " " : "") + sel);
      let elsewhere = null;
      if (!scopeEl && activeView) {
        elsewhere = [...document.querySelectorAll(sel)]
          .map(e => (e.closest(".view") || {}).id || "")
          .filter(id => id && id !== activeView)[0] || "document";
      }
      out[sel] = scopeEl
        ? {missing: "hidden", reason: "本视图内元素存在但不可见（display/visibility/尺寸为 0）"}
        : {missing: "not_found",
           reason: elsewhere ? "本视图无此组件（别处视图 " + elsewhere + " 有）" : "全站无匹配元素"};
      continue;
    }
    const cs = getComputedStyle(el);
    const vals = {};
    for (const p of props) {
      const raw = cs[p];
      if (raw === "normal" || raw === "") { vals[p] = null; continue; }   // normal = 无 gap
      vals[p] = px(raw);
    }
    out[sel] = {display: cs.display, scope: scope, values: vals};
  }
  return out;
}
"""

JS_READY = r"""
(view) => {
  // V50-402：条件就绪探针。三种可判定结果：not_active（视图未激活）、ready（稳定）、error（明确错误态）。
  // 稳定性用 DOM 规模抖动判定（html 长度 + 可见文本长度），避免"骨架刚换成数据"就抢拍。
  const root = document.getElementById("view-" + view);
  if (!root) return {state: "error", reason: "视图不存在：缺少 #view-" + view, size: 0};
  const active = root.classList.contains("active") && root.offsetParent !== null;
  if (!active) return {state: "not_active", reason: "目标视图未激活（.view.active 或不可见）", size: 0};
  const visEl = e => e.offsetParent !== null;
  const busyEls = [...root.querySelectorAll('[aria-busy="true"], .ui-skel')].filter(visEl);
  const errEls = [...root.querySelectorAll(".empty.is-error, .err-block, [data-err]")].filter(visEl);
  const errText = errEls.map(e => (e.textContent || "").trim().slice(0, 120)).filter(Boolean);
  const size = (root.innerHTML || "").length + (root.innerText || "").trim().length;
  return {state: "ready", active: true, busy: busyEls.length, errors: errText,
          textLen: (root.innerText || "").trim().length,
          idle: root.querySelectorAll("[data-idle='1'], .empty.is-idle, .ui-state--idle").length,
          size: size};
}
"""

JS_COMPUTED = r"""
(sels) => {
  const pick = (el) => {
    const s = getComputedStyle(el); const r = el.getBoundingClientRect();
    return {fontSize: s.fontSize, lineHeight: s.lineHeight, color: s.color,
      backgroundColor: s.backgroundColor, borderTopWidth: s.borderTopWidth,
      borderLeftWidth: s.borderLeftWidth, borderRadius: s.borderRadius,
      padding: s.padding, margin: s.margin, width: Math.round(r.width),
      height: Math.round(r.height), x: Math.round(r.x), y: Math.round(r.y),
      display: s.display, opacity: s.opacity, outlineWidth: s.outlineWidth,
      outlineStyle: s.outlineStyle};
  };
  const out = {};
  for (const sel of sels) {
    const el = document.querySelector(sel);
    out[sel] = el ? pick(el) : null;
  }
  return out;
}
"""

JS_BG = r"""
(sel) => {
  let el = document.querySelector(sel);
  if (!el) return null;
  while (el) {
    const bg = getComputedStyle(el).backgroundColor;
    if (bg && bg !== 'rgba(0, 0, 0, 0)' && bg !== 'transparent') return bg;
    el = el.parentElement;
  }
  return 'rgb(255, 255, 255)';
}
"""

JS_TAB = r"""
(n) => {
  const out = [];
  for (let i = 0; i < n; i++) {
    out.push(document.activeElement ? {
      tag: document.activeElement.tagName, id: document.activeElement.id,
      cls: String(document.activeElement.className).slice(0, 40),
      text: (document.activeElement.textContent || '').trim().slice(0, 20),
      outline: getComputedStyle(document.activeElement).outlineWidth + ' ' +
               getComputedStyle(document.activeElement).outlineStyle
    } : null);
  }
  return out;
}
"""


def _parse_rgb(s: str):
    try:
        nums = s[s.index("(") + 1:s.index(")")].replace(" ", "").split(",")
        return tuple(float(x) for x in nums[:3])
    except Exception:                                            # noqa: BLE001
        return (255, 255, 255)


def _lum(rgb) -> float:
    def f(c):
        c = c / 255.0
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    return 0.2126 * f(rgb[0]) + 0.7152 * f(rgb[1]) + 0.0722 * f(rgb[2])


def contrast(fg: str, bg: str) -> float:
    l1, l2 = _lum(_parse_rgb(fg)), _lum(_parse_rgb(bg))
    a, b = max(l1, l2), min(l1, l2)
    return round((a + 0.05) / (b + 0.05), 2)


class Browser:
    def __init__(self, port: int = 8788, width: int = 1440, height: int = 900):
        self.base = f"http://127.0.0.1:{port}"
        self.width, self.height = width, height
        self._pw = None; self._browser = None; self.ctx = None; self.page = None
        self.console_errors: list[str] = []

    def __enter__(self):
        ok, info = _prepare()
        if not ok:
            raise RuntimeError(f"BROWSER_SKIPPED: {info}")
        from playwright.sync_api import sync_playwright
        self._pw = sync_playwright().start()
        self._browser = self._pw.chromium.launch(args=["--no-sandbox"])
        self.ctx = self._browser.new_context(viewport={"width": self.width, "height": self.height},
                                             device_scale_factor=1)
        self.page = self.ctx.new_page()
        self.page.on("console", self._on_console)
        self.page.on("pageerror", lambda e: self.console_errors.append(f"pageerror: {e}"))
        return self

    def _on_console(self, msg):
        if msg.type == "error":
            self.console_errors.append(msg.text)

    def __exit__(self, *exc):
        try:
            if self.ctx: self.ctx.close()
            if self._browser: self._browser.close()
        finally:
            if self._pw: self._pw.stop()

    def viewport(self, w: int, h: int):
        self.width, self.height = w, h
        self.page.set_viewport_size({"width": w, "height": h})

    def goto(self, view: str = "papers", wait_ms: int = 2600):
        self.page.goto(f"{self.base}/#{view}", wait_until="domcontentloaded")
        self.page.wait_for_timeout(wait_ms)
        return self

    def wait_for_view(self, view: str, timeout: float = 20.0, settle_ms: int = 400,
                      poll_ms: int = 100) -> dict:
        """V50-402：条件等待目标视图**激活且就绪**，返回可读诊断（不假绿）。

        判据（全部由页面内侦察给出，不在 Python 侧猜）：
          1. `#view-<view>` 存在且 `.view.active` 且元素可见 —— 否则 `ok=False/not_active`；
          2. 可见 `[aria-busy=true] / .ui-skel` 清零 —— 仍在骨架阶段则继续等；
          3. DOM 规模（html+文本长度）连续 `settle_ms` 不变 —— 防止"骨架刚换数据"抢拍；
          4. 命中可见 `.empty.is-error` 等错误态 —— 立即返回 `ok=False/error`，不等满超时。
        超时返回 `ok=False/state=timeout` 并附最后一次侦察快照。调用方必须把 `ok=False`
        记为失败（可标 SKIP + 原因），**不得继续 metrics 后当作 PASS**。

        参数：view 视图名（可用 `reader?doc=…` 形式，取 `?` 前部分作视图 id）；
              timeout 总超时秒；settle_ms 稳定窗口毫秒；poll_ms 轮询间隔毫秒。
        """
        import time
        v = view.split("?", 1)[0]
        t0 = time.monotonic()
        deadline = t0 + max(0.1, float(timeout))
        last = None
        stable_since = None
        last_size = None
        polls = 0
        result = {"view": v, "ok": False, "state": "timeout", "polls": 0, "elapsed_ms": 0,
                  "timeout_ms": int(timeout * 1000), "settle_ms": settle_ms, "last": None}
        while True:
            polls += 1
            try:
                snap = self.page.evaluate(JS_READY, v)
            except Exception as e:                                # noqa: BLE001  页面句柄失效等
                result.update({"state": "evaluate_error", "detail": f"{type(e).__name__}: {e}"})
                break
            last = snap
            state = snap.get("state")
            if state in ("not_active", "error"):
                result.update({"state": state, "detail": snap.get("reason") or snap.get("errors")})
                break
            if snap.get("busy"):
                stable_since, last_size = None, None
            else:
                size = snap.get("size")
                if size != last_size:
                    last_size, stable_since = size, time.monotonic()
                elif stable_since is not None and (time.monotonic() - stable_since) * 1000 >= settle_ms:
                    result.update({"ok": True, "state": "ready"})
                    break
            if time.monotonic() >= deadline:
                result.update({"state": "timeout",
                               "detail": f"{int(timeout * 1000)}ms 内未就绪"
                                         f"（busy={snap.get('busy')}, 规模仍在变化）"})
                break
            self.page.wait_for_timeout(poll_ms)
        result["polls"] = polls
        result["elapsed_ms"] = int((time.monotonic() - t0) * 1000)
        result["last"] = last
        result["reason"] = result.get("detail") or ("视图激活且数据就绪" if result["ok"] else "")
        return result

    def shot(self, path: str, full: bool = False):
        p = Path(path); p.parent.mkdir(parents=True, exist_ok=True)
        self.page.screenshot(path=str(p), full_page=full)
        return str(p)

    def metrics(self) -> dict:
        return self.page.evaluate(JS_METRICS)

    def spacing(self, spec: list) -> dict:
        """V50-401：按 `[[selector, [props...]], ...]` 采集 computed spacing。

        未命中/不可见返回 `{"missing": ...}` 而不是 0，避免"元素没找到"被当成"间距合规"。
        """
        return self.page.evaluate(JS_SPACING, spec)

    def computed(self, sels: list[str]) -> dict:
        return self.page.evaluate(JS_COMPUTED, sels)

    def bg(self, sel: str) -> str | None:
        return self.page.evaluate(JS_BG, sel)

    def contrast(self, sel: str) -> dict | None:
        c = self.computed([sel]).get(sel)
        bg = self.bg(sel)
        if not c or not bg:
            return None
        return {"sel": sel, "fg": c["color"], "bg": bg,
                "ratio": contrast(c["color"], bg), "fontSize": c["fontSize"]}

    def tab_sequence(self, n: int = 12) -> list:
        seq = []
        for _ in range(n):
            self.page.keyboard.press("Tab")
            self.page.wait_for_timeout(60)
            seq.extend(self.page.evaluate(JS_TAB, 1))
        return seq


def cmd_shot(a) -> int:
    try:
        with Browser(a.port, a.width, a.height) as b:
            b.goto(a.view, a.wait)
            p = b.shot(a.out)
            print(json.dumps({"ok": True, "png": p, "innerWidth": b.page.evaluate("innerWidth")},
                             ensure_ascii=False))
            return 0
    except RuntimeError as e:
        print(json.dumps({"skipped": str(e)}, ensure_ascii=False)); return 3


def cmd_measure(a) -> int:
    views = [v.strip() for v in a.views.split(",") if v.strip()]
    widths = [int(w) for w in a.widths.split(",")]
    out = {"views": {}, "console_errors": []}
    try:
        with Browser(a.port) as b:
            for v in views:
                out["views"][v] = {}
                for w in widths:
                    b.viewport(w, 844 if w < 800 else 900)
                    b.goto(v, a.wait)
                    out["views"][v][str(w)] = b.metrics()
            out["console_errors"] = b.console_errors
    except RuntimeError as e:
        print(json.dumps({"skipped": str(e)}, ensure_ascii=False)); return 3
    txt = json.dumps(out, ensure_ascii=False, indent=1)
    if a.json:
        Path(a.json).parent.mkdir(parents=True, exist_ok=True)
        Path(a.json).write_text(txt, encoding="utf-8")
    print(txt if not a.json else json.dumps({"ok": True, "json": a.json}, ensure_ascii=False))
    return 0


def cmd_keyboard(a) -> int:
    try:
        with Browser(a.port) as b:
            b.goto(a.view, a.wait)
            seq = b.tab_sequence(a.n)
            out = {"view": a.view, "tabs": seq, "console_errors": b.console_errors}
    except RuntimeError as e:
        print(json.dumps({"skipped": str(e)}, ensure_ascii=False)); return 3
    txt = json.dumps(out, ensure_ascii=False, indent=1)
    if a.json:
        Path(a.json).parent.mkdir(parents=True, exist_ok=True)
        Path(a.json).write_text(txt, encoding="utf-8")
        print(json.dumps({"ok": True, "json": a.json}, ensure_ascii=False))
    else:
        print(txt)
    return 0


def cmd_capture(a) -> int:
    views = ["papers", "ask", "survey", "notes", "recommend", "settings"]
    widths = [1920, 1440, 768, 390]
    outdir = Path(a.outdir); outdir.mkdir(parents=True, exist_ok=True)
    n = 0
    try:
        with Browser(a.port) as b:
            for v in views:
                for w in widths:
                    b.viewport(w, 844 if w < 800 else (1080 if w >= 1900 else 900))
                    b.goto(v, a.wait)
                    b.shot(outdir / f"{v}-{w}-main.png")
                    n += 1
                    if v == "papers" and w == 1440:
                        b.computed([])
    except RuntimeError as e:
        print(json.dumps({"skipped": str(e)}, ensure_ascii=False)); return 3
    print(json.dumps({"ok": True, "count": n, "dir": str(outdir)}, ensure_ascii=False))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8788)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("shot"); s.add_argument("--view", default="papers")
    s.add_argument("--width", type=int, default=1440); s.add_argument("--height", type=int, default=900)
    s.add_argument("--out", required=True); s.add_argument("--wait", type=int, default=2600)
    s.set_defaults(fn=cmd_shot)
    m = sub.add_parser("measure"); m.add_argument("--views", default="papers")
    m.add_argument("--widths", default="390,768,1440,1920")
    m.add_argument("--json", default=""); m.add_argument("--wait", type=int, default=2600)
    m.set_defaults(fn=cmd_measure)
    k = sub.add_parser("keyboard"); k.add_argument("--view", default="papers")
    k.add_argument("--n", type=int, default=12); k.add_argument("--json", default="")
    k.add_argument("--wait", type=int, default=2600); k.set_defaults(fn=cmd_keyboard)
    c = sub.add_parser("capture"); c.add_argument("--outdir", required=True)
    c.add_argument("--wait", type=int, default=2600); c.set_defaults(fn=cmd_capture)
    a = ap.parse_args()
    return a.fn(a)


if __name__ == "__main__":
    raise SystemExit(main())
