#!/usr/bin/env python3
"""R53 交互门禁（v1.51.0 / P5 · V51-505）：**动作后的 UI 状态机 + 后端副作用**。

为什么要有它：现有 R53 静态门（`r53_gate_invariants/responsive/token/contract`）只查
静态 DOM/几何，查不出"点完之后"的错。用户实测的低级错误正是这一类：
**文献池多选 → 批量处理 → 翻译（仅正文）→ 后台已开始，但确认框不消失、勾选状态不清空。**

做法（全部在**临时库**上跑，不碰用户真库、不烧模型）：
  ① 在本脚本内造一个临时知识库（`--home`，默认 `.work/v151/P5/gate-home`）：
     44 篇合成 PDF（6 篇 2 页 + 38 篇 1 页）、`zjnote.json` 只配一个**指向死端口**的
     `fake` 来源（任何真实 LLM 调用都会立刻失败，绝不产生费用）；
  ② `python3 -m zjnote serve --host 127.0.0.1 --port <free>` 起临时服务（或 `--base-url` 复用已启动的服务）；
  ③ 用 `scripts/r53_browser.py` 的 `Browser`（Playwright Chromium 真 viewport）逐场景驱动
     **真实点击/输入**，网络层用 `page.route` 做场景级桩（成功 / 409 / 慢响应 / 断网 / 任务状态），
     读/写分离：只读接口走真服务，破坏性动作（删除、provider 删除等）要么走桩、要么取消路径；
  ④ 每个场景断言：动作已触发（请求计数/按钮态）、modal 数量归零或按契约保留、selection 计数、
     按钮恢复、后端 task/job 副作用（能查 API 就查）、无未捕获 JS 错误；失败/通过都截图。

**服务或浏览器不可用时显式 SKIP（退出码 3），绝不伪造成 PASS。**
用法：
    python3 scripts/r53_gate_interactions.py --json .work/v151/P5/gate-result.json
    python3 scripts/r53_gate_interactions.py --base-url http://127.0.0.1:8788 --no-spawn
    python3 scripts/r53_gate_interactions.py --keep-home --verbose     # 排障
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import traceback
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORK = ROOT / ".work" / "v151" / "P5"
DEFAULT_JSON = WORK / "gate-result.json"
SHOTS = WORK / "shots"
SKIP_EXIT = 3

# 各视图就绪后的最小断言目标。只在场景里用，别当"静态门"。
PAPERS_CARDS = "#p-list .card"


# ============================================================================
# 场景清单（静态契约：tests/test_v151_interactions.py 按 id/group 断言覆盖）
# ============================================================================
SCENARIOS: list[dict] = []


def scenario(group: str, sid: str, title: str):
    def deco(fn):
        SCENARIOS.append({"id": sid, "group": group, "title": title, "fn": fn})
        return fn
    return deco


class ScenarioFail(AssertionError):
    """场景内断言失败（带用户可读原因）。"""


class ScenarioSkip(Exception):
    """场景显式 SKIP（例：依赖尚未落地的 P4 能力），必须带原因。"""


def skip_result(reason: str) -> dict:
    """门禁整体 SKIP 的返回体：**不含 ok/pass 字段**，避免被当成 PASS 消费。"""
    return {"gate": "G-R53-INTERACTIONS", "version": "v1.51.0-P5",
            "status": "skip", "supported": False, "reason": str(reason),
            "scenarios": [], "summary": {"total": 0, "pass": 0, "fail": 0,
                                         "known": 0, "skip": 0},
            "at": time.strftime("%Y-%m-%dT%H:%M:%S")}


def is_skip(res: dict) -> bool:
    return bool(res) and res.get("status") == "skip"


def result_payload(rows: list[dict], *, skipped=None, meta=None) -> dict:
    total = len(rows)
    passed = sum(1 for r in rows if r.get("status") == "pass")
    failed = sum(1 for r in rows if r.get("status") == "fail")
    known = sum(1 for r in rows if r.get("status") == "known")
    skipped_n = sum(1 for r in rows if r.get("status") == "skip")
    ok = failed == 0 and skipped is None
    return {"gate": "G-R53-INTERACTIONS", "version": "v1.51.0-P5",
            "status": "pass" if ok else "fail",
            "ok": ok,
            "summary": {"ok": ok, "total": total, "pass": passed, "fail": failed,
                        "known": known, "skip": skipped_n},
            "scenarios": rows, "skipped": skipped, "meta": meta or {},
            "at": time.strftime("%Y-%m-%dT%H:%M:%S")}


# ============================================================================
# 浏览器侧上下文：真实点击 + 场景级网络桩 + 断言/证据收集
# ============================================================================
# 允许出现的控制台错误（都是"故意打死端口/故意断网"造成的资源错误，不是产品 JS 错误）
CONSOLE_WHITELIST = [
    re.compile(r"favicon"),
    re.compile(r"Failed to load resource", re.I),
    re.compile(r"net::ERR_", re.I),
    re.compile(r"ERR_CONNECTION_REFUSED", re.I),
    re.compile(r"ERR_FAILED", re.I),
]


class Ctx:
    def __init__(self, browser, base: str):
        self.b = browser
        self.page = browser.page
        self.base = base
        self.checks: list[dict] = []
        self.stubs: list = []
        self.requests: list[dict] = []
        self.dialogs: list[str] = []
        self.dialog_mode = "dismiss"
        self.dialog_text = ""
        self.shot_dir = SHOTS
        self.page.on("dialog", self._on_dialog)
        self.page.route("**/api/v1/**", self._on_route)
        try:
            browser.ctx.grant_permissions(["clipboard-read", "clipboard-write"],
                                          origin=base)
        except Exception:                                    # noqa: BLE001 权限不可用不阻塞
            pass

    # ------------------------------------------------------------ 桩/网络
    def _on_dialog(self, dialog):
        self.dialogs.append(str(getattr(dialog, "message", "")))
        try:
            if self.dialog_mode == "accept":
                dialog.accept(self.dialog_text)
            else:
                dialog.dismiss()
        except Exception:                                    # noqa: BLE001 对话框已被处理
            pass

    def _on_route(self, route):
        req = route.request
        url = req.url
        if "/api/v1/" not in url:
            return route.continue_()
        path = "/" + url.split("/api/v1/", 1)[1].split("?")[0]
        body = None
        try:
            raw = req.post_data
            body = json.loads(raw) if raw else None
        except Exception:                                    # noqa: BLE001 非 JSON 体
            body = None
        entry = {"path": path, "method": req.method, "body": body, "ts": time.time()}
        self.requests.append(entry)
        # 页面的 presence 心跳/告别由**门禁自己吞掉**：真实服务收到 `bye` 会退出（设计如此：
        # 关网页=停服务）。门禁每个场景都要整页重载，不能让它把服务带走（外部 --base-url 同理）。
        if path == "/presence":
            return route.fulfill(status=200, content_type="application/json", body="{}")
        for pred, handler in list(self.stubs):
            try:
                if pred(path, req.method, body):
                    return handler(route)
            except Exception as e:                            # noqa: BLE001 桩自身异常要暴露
                self.checks.append({"name": "stub_handler", "ok": False,
                                    "detail": f"{path}: {type(e).__name__}: {e}"})
        return route.continue_()

    def stub_json(self, path: str, method: str = "GET", payload=None, *,
                  when=None, status: int = 200, delay: float = 0.0):
        """满足响应（payload 可为 dict 或 callable(body)->dict）。"""
        def pred(p, m, b):
            return p == path and m == method and (when is None or when(b))
        def handler(route):
            if delay:
                time.sleep(delay)
            data = payload() if callable(payload) else (payload if payload is not None else {})
            route.fulfill(status=status, content_type="application/json",
                          body=json.dumps(data, ensure_ascii=False))
        self.stubs.append((pred, handler))

    def stub_prefix(self, prefix: str, method: str = "GET", payload=None, *, when=None):
        def pred(p, m, b):
            return p.startswith(prefix) and m == method and (when is None or when(b))
        def handler(route):
            data = payload(route.request) if callable(payload) else (payload if payload is not None else {})
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps(data, ensure_ascii=False))
        self.stubs.append((pred, handler))

    def stub_continue(self, path: str, method: str = "POST", *, when=None, delay: float = 0.0):
        """延迟后放行到真实后端（用来测"慢响应"）。"""
        def pred(p, m, b):
            return p == path and m == method and (when is None or when(b))
        def handler(route):
            if delay:
                time.sleep(delay)
            route.continue_()
        self.stubs.append((pred, handler))

    def stub_abort(self, path: str, method: str = "POST", *, when=None):
        def pred(p, m, b):
            return p == path and m == method and (when is None or when(b))
        def handler(route):
            route.abort("failed")
        self.stubs.append((pred, handler))

    def clear_stubs(self):
        self.stubs.clear()

    def mark_requests(self) -> int:
        return len(self.requests)

    def requests_since(self, mark: int, path: str, method: str | None = None) -> list[dict]:
        return [r for r in self.requests[mark:]
                if r["path"] == path and (method is None or r["method"] == method)]

    def count_requests(self, path: str, method: str | None = None) -> int:
        return len([r for r in self.requests
                    if r["path"] == path and (method is None or r["method"] == method)])

    def start_requests(self, mark: int) -> list[dict]:
        """批量翻译的"真启动"请求（排除 dry_run 估算）。"""
        return [r for r in self.requests_since(mark, "/batch/translate", "POST")
                if not (isinstance(r.get("body"), dict) and r["body"].get("dry_run"))]

    # ------------------------------------------------------------ 断言
    def require(self, cond, msg: str):
        ok = bool(cond)
        self.checks.append({"name": msg, "ok": ok})
        if not ok:
            raise ScenarioFail(msg)
        return True

    def skip(self, reason: str):
        raise ScenarioSkip(reason)

    # ------------------------------------------------------------ 等待/读取
    def goto(self, view: str, *, fresh: bool = True, wait_view: bool = True):
        # **每次都用唯一查询串强制真整页加载**：只改 hash 不会重载 JS，上一场景的模块状态
        # （state.sel / modal / 任务条）会漏到下一场景，门禁就会互相污染（实测选择计数残留 44）。
        self._nav = getattr(self, "_nav", 0) + 1
        target = f"{self.base}/?gate={self._nav}#{view}"
        self.page.goto(target, wait_until="domcontentloaded")
        if wait_view:
            r = self.b.wait_for_view(view.split("?")[0], timeout=25.0)
            if not r.get("ok"):
                raise ScenarioFail(f"视图 {view} 未就绪：{r.get('state')} / {r.get('reason')}")
        return self

    def wait_js(self, expr: str, timeout: float = 15.0):
        try:
            self.page.wait_for_function(expr, timeout=int(timeout * 1000))
            return True
        except Exception:                                    # noqa: BLE001
            return False

    def wait(self, cond, msg: str, timeout: float = 15.0, poll: float = 0.12):
        t0 = time.monotonic()
        last = None
        while time.monotonic() - t0 < timeout:
            try:
                ok = cond()
            except Exception as e:                           # noqa: BLE001 条件里的瞬时异常
                last = f"{type(e).__name__}: {e}"
                ok = False
            if ok:
                return True
            self.page.wait_for_timeout(int(poll * 1000))
        raise ScenarioFail(f"{msg}（等待 {timeout:.0f}s 超时{('；最后错误：' + last) if last else ''}）")

    def wait_selector(self, sel: str, timeout: float = 15.0, state: str = "visible"):
        try:
            self.page.wait_for_selector(sel, state=state, timeout=int(timeout * 1000))
            return True
        except Exception:                                    # noqa: BLE001
            raise ScenarioFail(f"等不到元素 {sel}（state={state}，{timeout:.0f}s）")

    def wait_detached(self, sel: str, timeout: float = 20.0):
        try:
            self.page.wait_for_selector(sel, state="detached", timeout=int(timeout * 1000))
            return True
        except Exception:                                    # noqa: BLE001
            raise ScenarioFail(f"元素未消失：{sel}（{timeout:.0f}s）")

    def js(self, expr: str, arg=None):
        if arg is None:
            return self.page.evaluate(expr)
        return self.page.evaluate(expr, arg)

    def count(self, sel: str) -> int:
        return self.page.locator(sel).count()

    def visible(self, sel: str) -> bool:
        loc = self.page.locator(sel)
        return loc.count() > 0 and loc.first.is_visible()

    def text(self, sel: str) -> str:
        loc = self.page.locator(sel)
        return (loc.first.inner_text() if loc.count() else "") or ""

    def toast_text(self) -> str:
        return self.text("#toast")

    def wait_toast(self, needle: str, timeout: float = 8.0) -> bool:
        self.wait(lambda: needle in self.toast_text(),
                  f"toast 未出现「{needle}」", timeout=timeout)
        return True

    # ------------------------------------------------------------ 统一动作
    def modal_count(self) -> int:
        """页面上**可见**的模态数量（`.modal-mask` 被移除/隐藏的都不算）。

        注意：`.modal-mask` 是 `position:fixed`，`offsetParent` 恒为 null —— 不能用它判可见性
        （旧判据会把所有模态都当不存在，等于门禁自欺）。
        """
        return self.js("""() => [...document.querySelectorAll('.modal-mask')].filter((m) => {
            if (m.hidden) return false;
            const s = getComputedStyle(m); const r = m.getBoundingClientRect();
            return s.display !== 'none' && s.visibility !== 'hidden'
                   && r.width > 0 && r.height > 0;
        }).length""")

    def sel_count(self) -> int:
        return self.js("""() => {
            const e = document.getElementById('p-selcount');
            return e ? (parseInt(String(e.textContent || '').replace(/[^0-9]/g, ''), 10) || 0) : 0;
        }""")

    def selbar_hidden(self) -> bool:
        return self.js("() => !!document.getElementById('p-selbar').hidden")

    def cards(self) -> int:
        return self.count(PAPERS_CARDS)

    def open_papers(self):
        self.goto("papers")
        self.wait(lambda: self.cards() > 0, "文献池列表未渲染出卡片", timeout=25)
        return self

    def select_cards(self, n: int):
        for i in range(n):
            self.page.locator(PAPERS_CARDS).nth(i).locator(".pick input").check()
        self.wait(lambda: self.sel_count() == n,
                  f"勾选 {n} 篇后选择条计数未更新（实测 {self.sel_count()}）", timeout=6)

    def open_batch_menu(self):
        self.page.click("#p-batchmenu")
        self.wait(lambda: not self.js("() => !!document.getElementById('p-batchpop').hidden"),
                  "批量处理菜单未展开", timeout=6)

    def open_batch_translate(self, key: str = "tr-body"):
        self.open_batch_menu()
        self.page.click(f'#p-batchpop [data-bk="{key}"]')
        self.wait_selector("#p-batchtr-modal", timeout=10)
        return self.page.locator("#p-batchtr-modal")

    def wait_estimate(self):
        self.wait_js("""() => {
            const w = document.getElementById('p-batchtr-modal');
            if (!w) return true;
            const go = w.querySelector('[data-x="go"]');
            const out = w.querySelector('#bt-out');
            const t = (out && (out.textContent || '')) || '';
            return (go && !go.disabled) || /拒绝启动|估算失败/.test(t);
        }""", timeout=40)

    def plan_ok(self) -> bool:
        return self.js("""() => {
            const w = document.getElementById('p-batchtr-modal'); if (!w) return false;
            const go = w.querySelector('[data-x="go"]'); return !!go && !go.disabled;
        }""")

    def api_get(self, path: str) -> dict:
        url = f"{self.base}/api/v1{path}"
        with urllib.request.urlopen(url, timeout=10) as r:
            return json.loads(r.read().decode("utf-8"))

    def api_post(self, path: str, body: dict) -> dict:
        """直接打后端（旁路页面路由桩）：用来**造前置数据**与核对后端副作用。"""
        url = f"{self.base}/api/v1{path}"
        req = urllib.request.Request(
            url, data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers={"content-type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.loads(r.read().decode("utf-8"))

    def mark_console(self) -> int:
        return len(self.b.console_errors)

    def console_errors_since(self, mark: int) -> list[str]:
        out = []
        for e in self.b.console_errors[mark:]:
            if any(p.search(e) for p in CONSOLE_WHITELIST):
                continue
            out.append(e)
        return out

    def shot(self, name: str) -> str:
        p = self.shot_dir / f"{name}.png"
        try:
            self.b.shot(str(p))
        except Exception:                                    # noqa: BLE001 截图失败不判红
            return ""
        return str(p.relative_to(ROOT))


# 场景取库里的固定文档（按标题里嵌入的 P5DOC 标记找；不依赖排序）
def _doc_id_by_title(ctx: Ctx, needle: str) -> str:
    d = ctx.api_get("/papers?q=&page=1&per=100")
    for it in d.get("items") or []:
        if needle in str(it.get("title") or ""):
            return it["doc_id"]
    raise ScenarioFail(f"临时库里找不到标题含 {needle!r} 的文献")


def _plan_ok_payload(docs: int = 3, pages: int = 6) -> dict:
    return {"ok": True, "reason": "",
            "est": {"tokens": 4321, "block_prompt_tokens": 167, "out_ratio": 0.27,
                    "safety": 1.35, "basis": "doc_sidecar"},
            "totals": {"docs": docs, "docs_with_work": docs, "pages_total": pages,
                       "pages_planned": pages},
            "cap_tokens": 1200000, "force": False}


def _plan_bad_payload(reason: str = "预算已超限，拒绝启动：daily 超限") -> dict:
    return {"ok": False, "reason": reason, "est": {"tokens": 999999},
            "totals": {"docs": 3, "docs_with_work": 0, "pages_total": 6, "pages_planned": 0},
            "cap_tokens": 100, "force": False}


# ============================================================================
# ① 文献池：选择 / 批量动作 / modal 生命周期
# ============================================================================
@scenario("papers", "papers_list_ready", "文献池：列表渲染、计数、分页、选择条初始态")
def sc_papers_list_ready(ctx: Ctx):
    ctx.open_papers()
    ctx.require(ctx.cards() == 40, f"第 1 页应 40 张卡片，实测 {ctx.cards()}")
    ctx.require("共 44 篇" in ctx.text("#p-count"), f"计数文案不对：{ctx.text('#p-count')!r}")
    ctx.require("第 1 / 2 页" in ctx.text("#p-page"), f"分页文案不对：{ctx.text('#p-page')!r}")
    ctx.require(ctx.selbar_hidden(), "初始状态选择条必须隐藏")
    ctx.require(ctx.sel_count() == 0, "初始选择计数必须为 0")


@scenario("papers", "papers_select_one", "文献池：勾选单篇 → 选择条出现、计数 1、删除入口可见")
def sc_papers_select_one(ctx: Ctx):
    ctx.open_papers()
    ctx.select_cards(1)
    ctx.require(not ctx.selbar_hidden(), "勾选后选择条必须出现")
    ctx.require(ctx.sel_count() == 1, f"选择计数应为 1，实测 {ctx.sel_count()}")
    ctx.require(ctx.visible("#p-seldel"), "勾选后「删除所选」必须出现")
    ctx.require("已选 1 篇" in ctx.text("#p-selcount"), f"计数文案不对：{ctx.text('#p-selcount')!r}")
    ctx.require(ctx.count(f"{PAPERS_CARDS}.selected") == 1, "卡片应带 selected 视觉态")


@scenario("papers", "papers_select_page_all", "文献池：全选本页 → 计数=本页篇数")
def sc_papers_select_page_all(ctx: Ctx):
    ctx.open_papers()
    n = ctx.cards()
    ctx.select_cards(1)                 # 选择条只在有勾选后出现（真实交互顺序）
    ctx.page.click("#p-selall")
    ctx.wait(lambda: ctx.sel_count() == n, f"全选本页后计数应为 {n}", timeout=6)
    ctx.require(ctx.sel_count() == n, f"全选本页计数不对：{ctx.sel_count()}")
    ctx.require(str(n) in ctx.text("#p-seldel"), f"删除按钮应显示篇数：{ctx.text('#p-seldel')!r}")


@scenario("papers", "papers_select_all_all", "文献池：全选所有（跨页）→ 计数=总数、按钮复位")
def sc_papers_select_all_all(ctx: Ctx):
    ctx.open_papers()
    total = ctx.api_get("/papers?q=&page=1&per=100").get("total")
    ctx.select_cards(1)                 # 先让选择条可见
    ctx.page.click("#p-selall-all")
    ctx.wait(lambda: ctx.sel_count() == total, f"全选所有后计数应为 {total}", timeout=20)
    ctx.require(ctx.sel_count() == total, f"全选所有计数不对：{ctx.sel_count()} != {total}")
    ctx.require(ctx.text("#p-selall-all").strip() == "全选所有", "全选按钮文案必须复位")
    ctx.require(ctx.js("() => document.getElementById('p-selall-all').disabled") is False,
                "全选按钮必须恢复可用")


@scenario("papers", "papers_select_all_filtered",
          "文献池：筛选后「全选所有」只选当前筛选命中的文献（不是整库）")
def sc_papers_select_all_filtered(ctx: Ctx):
    ctx.open_papers()
    ctx.page.fill("#p-q", "P5DOC M0")
    ctx.wait(lambda: ctx.cards() == 9, f"筛选 P5DOC M0 应命中 9 篇，实测 {ctx.cards()}", timeout=15)
    ctx.select_cards(1)                       # 先勾 1 篇让选择条出现
    ctx.page.click("#p-selall-all")
    ctx.wait(lambda: ctx.sel_count() == 9, f"筛选全选应只选 9 篇（当前筛选），实测 {ctx.sel_count()}",
             timeout=15)
    ctx.require(ctx.sel_count() == 9, f"筛选全选计数不对：{ctx.sel_count()} != 9")
    ctx.require("9" in ctx.text("#p-seldel"), f"删除按钮应显示 9 篇：{ctx.text('#p-seldel')!r}")
    ctx.require(ctx.text("#p-selall-all").strip() == "全选所有", "全选按钮文案必须复位")


@scenario("papers", "papers_select_none", "文献池：取消选择 → 计数归零、选择条隐藏、卡片态清除")
def sc_papers_select_none(ctx: Ctx):
    ctx.open_papers()
    ctx.select_cards(2)
    ctx.page.click("#p-selnone")
    ctx.wait(lambda: ctx.sel_count() == 0, "取消选择后计数应归零", timeout=6)
    ctx.require(ctx.selbar_hidden(), "取消选择后选择条必须隐藏")
    ctx.require(ctx.count(f"{PAPERS_CARDS}.selected") == 0, "卡片 selected 态必须清除")
    checked = ctx.js("""() => [...document.querySelectorAll('#p-list .pick input')]
                          .filter((x) => x.checked).length""")
    ctx.require(checked == 0, "复选框必须全部取消")


@scenario("papers", "papers_selection_survives_filter", "文献池：筛选后选择状态保留、选择条计数不变")
def sc_papers_selection_survives_filter(ctx: Ctx):
    ctx.open_papers()
    ctx.select_cards(2)
    before = ctx.sel_count()
    ctx.page.fill("#p-q", "P5DOC1")
    ctx.wait(lambda: ctx.cards() <= 1, "筛选后列表未收敛到 1 篇", timeout=15)
    ctx.require(ctx.sel_count() == before, f"筛选后选择计数应保持 {before}，实测 {ctx.sel_count()}")
    ctx.require(not ctx.selbar_hidden(), "筛选后选择条仍应可见")
    ctx.page.fill("#p-q", "")
    ctx.wait(lambda: ctx.cards() == 40, "清空筛选后列表未恢复", timeout=15)


@scenario("papers", "papers_selection_survives_page", "文献池：翻页后选择状态保留、回到第 1 页勾选仍在")
def sc_papers_selection_survives_page(ctx: Ctx):
    ctx.open_papers()
    first_id = ctx.page.locator(PAPERS_CARDS).nth(0).get_attribute("data-doc")
    ctx.select_cards(1)
    ctx.page.click("#p-next")
    ctx.wait(lambda: "第 2 / 2 页" in ctx.text("#p-page"), "未翻到第 2 页", timeout=12)
    ctx.require(ctx.sel_count() == 1, f"翻页后选择计数应保留 1，实测 {ctx.sel_count()}")
    ctx.page.click("#p-prev")
    ctx.wait(lambda: "第 1 / 2 页" in ctx.text("#p-page"), "未回到第 1 页", timeout=12)
    checked = ctx.page.locator(f'{PAPERS_CARDS}[data-doc="{first_id}"] .pick input').is_checked()
    ctx.require(checked, "回到第 1 页后原勾选的文献仍应勾着")


@scenario("papers", "papers_batch_translate_success",
          "批量翻译成功：立即关窗 + 清勾选 + 刷新选择条/列表 + 任务条刷新 + 后端任务出现")
def sc_papers_batch_translate_success(ctx: Ctx):
    ctx.open_papers()
    ctx.select_cards(3)
    jobs_before = len(ctx.api_get("/jobs").get("jobs") or [])
    mark = ctx.mark_requests()
    ctx.open_batch_translate("tr-body")
    ctx.wait_estimate()
    ctx.require(ctx.plan_ok(), "估算通过后「开始翻译」必须可点")
    ctx.page.click('#p-batchtr-modal [data-x="go"]')
    ctx.wait_detached("#p-batchtr-modal", timeout=40)
    ctx.require(ctx.modal_count() == 0, "成功后页面上不得残留任何模态")
    ctx.require(ctx.sel_count() == 0, f"成功后勾选必须清空，实测 {ctx.sel_count()}")
    ctx.require(ctx.selbar_hidden(), "成功后选择条必须隐藏")
    ctx.require(ctx.count(f"{PAPERS_CARDS}.selected") == 0, "成功后卡片选中态必须清掉")
    ctx.require("已开始" in ctx.toast_text(), f"成功后应提示已开始，实测 {ctx.toast_text()!r}")
    ctx.require(len(ctx.requests_since(mark, "/jobs", "GET")) >= 1,
                "成功后必须立刻刷新任务条（GET /jobs）")
    jobs = ctx.api_get("/jobs").get("jobs") or []
    names = [str(j.get("name") or "") for j in jobs]
    ctx.require(any("batch_translate" in n for n in names),
                f"后端应真的建了 batch_translate 任务，实测 {names[-6:]}")


@scenario("papers", "papers_batch_translate_cancel", "批量翻译取消：关窗但不清勾选、不提交任务")
def sc_papers_batch_translate_cancel(ctx: Ctx):
    ctx.open_papers()
    ctx.select_cards(2)
    mark = ctx.mark_requests()
    ctx.open_batch_translate("tr-body")
    ctx.wait_estimate()
    ctx.page.click('#p-batchtr-modal [data-x="cancel"]')
    ctx.wait_detached("#p-batchtr-modal", timeout=10)
    ctx.require(ctx.sel_count() == 2, f"取消（未提交）不得清空勾选，实测 {ctx.sel_count()}")
    ctx.require(not ctx.selbar_hidden(), "取消后选择条应保留")
    ctx.require(len(ctx.start_requests(mark)) == 0, "取消路径不得发出启动请求")


@scenario("papers", "papers_batch_translate_409", "批量翻译 409：保留 modal + 原样显示拒绝理由 + 开始按钮禁用 + 勾选保留")
def sc_papers_batch_translate_409(ctx: Ctx):
    ctx.open_papers()
    ctx.select_cards(2)
    plan_bad = _plan_bad_payload("估算 9,999,999 token，超过单次批量上限 100")
    ctx.stub_json("/batch/translate", "POST", _plan_ok_payload(),
                  when=lambda b: isinstance(b, dict) and b.get("dry_run"))
    ctx.stub_json("/batch/translate", "POST", plan_bad, status=409,
                  when=lambda b: isinstance(b, dict) and not b.get("dry_run"))
    mark = ctx.mark_requests()
    ctx.open_batch_translate("tr-body")
    ctx.wait_estimate()
    ctx.require(ctx.plan_ok(), "估算桩返回 ok 后开始按钮应可点")
    ctx.page.click('#p-batchtr-modal [data-x="go"]')
    ctx.wait(lambda: "拒绝启动" in ctx.text("#bt-out") or "超过单次批量上限" in ctx.text("#bt-out"),
             "409 后 modal 内应显示拒绝理由", timeout=12)
    ctx.require(ctx.count("#p-batchtr-modal") == 1, "409 必须保留 modal（让用户看到理由）")
    body = ctx.text("#bt-out")
    ctx.require("超过单次批量上限" in body, f"拒绝理由未原样展示：{body[:160]!r}")
    ctx.require(ctx.js("() => document.querySelector('#p-batchtr-modal [data-x=\"go\"]').disabled"),
                "拒绝后「开始翻译」必须禁用")
    ctx.require(ctx.sel_count() == 2, "409 未提交任务，勾选必须保留")
    ctx.require(len(ctx.start_requests(mark)) == 1, "只应发出一次启动请求")
    ctx.require("启动失败" in ctx.toast_text() or "预算" in ctx.toast_text(),
                f"409 应有失败 toast，实测 {ctx.toast_text()!r}")


@scenario("papers", "papers_batch_translate_slow_double_click",
          "批量翻译慢响应 + 双击：在途按钮 busy、只发一次请求、完成后关窗清勾选")
def sc_papers_batch_translate_slow_double_click(ctx: Ctx):
    ctx.open_papers()
    ctx.select_cards(3)
    ctx.stub_json("/batch/translate", "POST", _plan_ok_payload(),
                  when=lambda b: isinstance(b, dict) and b.get("dry_run"))
    ctx.stub_continue("/batch/translate", "POST", delay=1.2,
                      when=lambda b: isinstance(b, dict) and not b.get("dry_run"))
    mark = ctx.mark_requests()
    ctx.open_batch_translate("tr-body")
    ctx.wait_estimate()
    ctx.require(ctx.plan_ok(), "估算通过后开始按钮应可点")
    # 同一轮事件里连点两次（模拟用户双击），并用 MutationObserver 记录 busy 态是否真的出现过
    ctx.js("""() => {
        window.__busySeen = false;
        const b = document.querySelector('#p-batchtr-modal [data-x="go"]');
        const obs = new MutationObserver(() => {
            if (b.disabled && String(b.textContent || '').includes('提交中')) window.__busySeen = true;
        });
        obs.observe(b, {attributes: true, childList: true, subtree: true, characterData: true});
        b.click(); b.click();
    }""")
    ctx.wait_detached("#p-batchtr-modal", timeout=60)
    ctx.require(ctx.js("() => window.__busySeen === true"),
                "在途期间按钮必须显示「提交中…」且 disabled（防双击）")
    starts = ctx.start_requests(mark)
    ctx.require(len(starts) == 1, f"双击只许发一次启动请求，实测 {len(starts)}")
    ctx.require(ctx.sel_count() == 0, "完成后勾选必须清空")
    ctx.require(ctx.count(f"{PAPERS_CARDS}.selected") == 0, "完成后卡片选中态必须清掉")
    jobs = ctx.api_get("/jobs").get("jobs") or []
    ctx.require(any("batch_translate" in str(j.get("name") or "") for j in jobs),
                "慢响应场景的后端任务应真的建立")


@scenario("papers", "papers_batch_translate_timeout",
          "批量翻译网络失败/超时：保留 modal + 原因 + 恢复提示 + 按钮复位可重试 + 勾选保留")
def sc_papers_batch_translate_timeout(ctx: Ctx):
    ctx.open_papers()
    ctx.select_cards(2)
    jobs_before = len(ctx.api_get("/jobs").get("jobs") or [])
    ctx.stub_json("/batch/translate", "POST", _plan_ok_payload(),
                  when=lambda b: isinstance(b, dict) and b.get("dry_run"))
    ctx.stub_abort("/batch/translate", "POST",
                   when=lambda b: isinstance(b, dict) and not b.get("dry_run"))
    ctx.open_batch_translate("tr-body")
    ctx.wait_estimate()
    ctx.require(ctx.plan_ok(), "估算通过后开始按钮应可点")
    ctx.page.click('#p-batchtr-modal [data-x="go"]')
    ctx.wait(lambda: "启动失败" in ctx.text("#bt-out"), "失败后 modal 内应显示原因", timeout=20)
    ctx.require(ctx.count("#p-batchtr-modal") == 1, "失败必须保留 modal（不静默关窗）")
    out = ctx.text("#bt-out")
    ctx.require("启动失败" in out, f"失败原因未显示在 modal 内：{out[:160]!r}")
    ctx.require("重试" in out or "任务条" in out, f"应给用户恢复路径：{out[:200]!r}")
    ctx.require(ctx.js("() => !document.querySelector('#p-batchtr-modal [data-x=\"go\"]').disabled"),
                "失败后开始按钮必须复位可重试")
    ctx.require(ctx.text('#p-batchtr-modal [data-x="go"]').strip() == "开始翻译",
                "失败后按钮文案必须复位为「开始翻译」")
    ctx.require(ctx.sel_count() == 2, "失败未提交任务，勾选必须保留")
    ctx.require(len(ctx.api_get("/jobs").get("jobs") or []) == jobs_before,
                "被断网的启动请求不得在后端产生任务")


@scenario("papers", "papers_batch_translate_estimate_refused",
          "批量翻译估算拒绝：modal 显示理由 + 开始禁用 + 点击不发请求")
def sc_papers_batch_translate_estimate_refused(ctx: Ctx):
    ctx.open_papers()
    ctx.select_cards(2)
    ctx.stub_json("/batch/translate", "POST", _plan_bad_payload("没有需要翻译的页"),
                  when=lambda b: isinstance(b, dict) and b.get("dry_run"))
    mark = ctx.mark_requests()
    ctx.open_batch_translate("tr-body")
    ctx.wait(lambda: "拒绝启动" in ctx.text("#bt-out"),
             "估算拒绝后 modal 内应显示「拒绝启动」理由", timeout=20)
    ctx.require(ctx.js("() => document.querySelector('#p-batchtr-modal [data-x=\"go\"]').disabled"),
                "估算拒绝后「开始翻译」必须禁用")
    ctx.js("() => { const b = document.querySelector('#p-batchtr-modal [data-x=\"go\"]'); if (b) b.click(); }")
    ctx.page.wait_for_timeout(500)
    ctx.require(len(ctx.start_requests(mark)) == 0, "估算未通过时点击开始不得发出启动请求")
    ctx.require(ctx.sel_count() == 2, "估算拒绝未提交任务，勾选必须保留")


@scenario("papers", "papers_batch_notes_success",
          "批量精读提交成功：菜单关闭 + 清勾选 + 刷新选择条 + 任务条刷新 + 只发一次")
def sc_papers_batch_notes_success(ctx: Ctx):
    ctx.open_papers()
    ctx.select_cards(2)
    ctx.stub_json("/batch/notes", "POST", {"ok": True, "job_id": "job-stub-notes",
                                           "count": 2, "note": "tldr"})
    mark = ctx.mark_requests()
    ctx.open_batch_menu()
    ctx.page.click('#p-batchpop [data-bk="notes-tldr"]')
    ctx.wait(lambda: ctx.sel_count() == 0, "批量精读提交成功后勾选应清空", timeout=10)
    ctx.require(ctx.js("() => !!document.getElementById('p-batchpop').hidden"), "提交后菜单必须关闭")
    posts = ctx.requests_since(mark, "/batch/notes", "POST")
    ctx.require(len(posts) == 1, f"批量精读只许发一次请求，实测 {len(posts)}")
    ctx.require("已排队" in ctx.toast_text(), f"应提示已排队，实测 {ctx.toast_text()!r}")
    ctx.require(len(ctx.requests_since(mark, "/jobs", "GET")) >= 1, "提交成功后必须刷新任务条")
    ctx.require(ctx.selbar_hidden(), "选择条必须隐藏")


@scenario("papers", "papers_batch_delete_cancel",
          "批量删除取消：二次确认取消后不删任何文献、勾选保留")
def sc_papers_batch_delete_cancel(ctx: Ctx):
    ctx.open_papers()
    ctx.select_cards(2)
    mark = ctx.mark_requests()
    ctx.dialog_mode = "dismiss"                      # 原生确认框 → 取消
    ctx.page.click("#p-seldel")
    ctx.wait(lambda: len(ctx.dialogs) >= 1, "批量删除应弹二次确认框", timeout=15)
    ctx.page.wait_for_timeout(800)
    deletes = [r for r in ctx.requests[mark:] if r["method"] == "DELETE"]
    ctx.require(len(deletes) == 0, f"取消后不得发出删除请求，实测 {len(deletes)}")
    ctx.require(ctx.sel_count() == 2, f"取消删除后勾选必须保留，实测 {ctx.sel_count()}")
    ctx.require(not ctx.selbar_hidden(), "取消删除后选择条应保留")


@scenario("papers", "papers_import_modal_open_close",
          "导入 modal：打开可见、开始按钮禁用、取消同步关窗、不误发网络请求")
def sc_papers_import_modal_open_close(ctx: Ctx):
    ctx.open_papers()
    mark = ctx.mark_requests()
    ctx.page.click("#p-import")
    ctx.wait_selector("#import-mask:not([hidden])", timeout=8)
    ctx.require(ctx.visible("#import-mask .modal"), "导入 modal 必须可见")
    ctx.require(ctx.js("() => document.querySelector('#import-mask [data-x=\"ok\"]').disabled"),
                "没有文件时「开始导入」必须禁用")
    ctx.require(len([r for r in ctx.requests[mark:] if r["method"] in ("POST", "PUT", "DELETE")]) == 0,
                "打开导入弹窗不得误发写请求")
    ctx.page.click('#import-mask [data-x="cancel"]')
    ctx.wait(lambda: ctx.js("() => !!document.getElementById('import-mask').hidden"),
             "取消后导入 modal 必须关闭", timeout=8)
    ctx.require(ctx.js("() => !!document.getElementById('import-mask').hidden"), "导入 modal 未关闭")
    ctx.require(ctx.text("#imp-status").strip() == "", "关窗后状态行必须清空")
    ctx.require(ctx.js("() => document.querySelector('#import-mask [data-x=\"ok\"]').disabled"),
                "关窗后「开始导入」必须回到禁用态")


@scenario("papers", "papers_detail_drawer", "文献详情抽屉：打开有内容、右上角 × 关闭、点外部也关")
def sc_papers_detail_drawer(ctx: Ctx):
    ctx.open_papers()
    ctx.page.locator(PAPERS_CARDS).nth(0).locator('[data-act="detail"]').click()
    ctx.wait_selector("#p-detail:not([hidden])", timeout=15)
    ctx.wait(lambda: len(ctx.text("#p-detail h3")) > 0, "详情抽屉未渲染标题", timeout=15)
    ctx.require(ctx.visible("#p-detail .dz-x"), "详情抽屉必须有右上角关闭按钮")
    ctx.page.click("#p-detail .dz-x")
    ctx.wait(lambda: ctx.js("() => !!document.getElementById('p-detail').hidden"),
             "点 × 后详情抽屉必须关闭", timeout=8)
    # 再开一次，点外部关闭
    ctx.page.locator(PAPERS_CARDS).nth(1).locator('[data-act="detail"]').click()
    ctx.wait_selector("#p-detail:not([hidden])", timeout=15)
    ctx.page.click("#p-count")
    ctx.wait(lambda: ctx.js("() => !!document.getElementById('p-detail').hidden"),
             "点抽屉外部后必须关闭", timeout=8)


@scenario("papers", "papers_cite_menu", "文献引用菜单：打开 5 种格式、点外部关闭、点条目复制后关闭")
def sc_papers_cite_menu(ctx: Ctx):
    ctx.open_papers()
    card = ctx.page.locator(PAPERS_CARDS).nth(0)
    card.locator('[data-act="cite"]').click()
    menu = card.locator("[data-citemenu]")
    ctx.wait(lambda: menu.count() > 0 and menu.first.is_visible(),
             "引用菜单未打开", timeout=10)
    ctx.require(card.locator("[data-citemenu] [data-cite]").count() == 5,
                f"引用菜单应有 5 种格式，实测 {card.locator('[data-citemenu] [data-cite]').count()}")
    ctx.page.click("#p-count")
    ctx.wait(lambda: card.locator("[data-citemenu]").first.get_attribute("hidden") is not None,
             "点外部后引用菜单必须关闭", timeout=8)
    card.locator('[data-act="cite"]').click()
    ctx.wait(lambda: card.locator("[data-citemenu] [data-cite]").count() == 5,
             "引用菜单未重新打开", timeout=10)
    card.locator("[data-citemenu] [data-cite]").nth(0).click()
    ctx.wait(lambda: card.locator("[data-citemenu]").first.get_attribute("hidden") is not None,
             "点复制项后引用菜单必须关闭", timeout=8)
    ctx.wait(lambda: ctx.toast_text().strip() != "", "复制动作应有 toast 反馈（成功或降级说明）",
             timeout=6)


@scenario("papers", "papers_reader_entry", "文献池 → 打开阅读器 → 返回文献池（read 入口闭环）")
def sc_papers_reader_entry(ctx: Ctx):
    ctx.open_papers()
    ctx.page.locator(PAPERS_CARDS).nth(0).locator('[data-act="read"]').click()
    ctx.wait(lambda: ctx.js("() => { const v = document.getElementById('view-reader');"
                            " return !!v && v.classList.contains('active'); }"),
             "点「打开阅读器」未进入阅读器视图", timeout=25)
    ctx.require(ctx.text("#r-doc").strip() != "" or ctx.js(
        "() => (document.getElementById('r-doc').value || '') !== ''"),
        "阅读器未选中任何文献")
    ctx.page.click("#r-back")
    ctx.wait(lambda: ctx.js("() => { const v = document.getElementById('view-papers');"
                            " return !!v && v.classList.contains('active'); }"),
             "返回按钮未回到文献池", timeout=15)


# ============================================================================
# ② 阅读器：页导航 / 翻译本文 modal / 更多菜单
# ============================================================================
def _open_reader(ctx: Ctx, needle: str = "P5DOC1"):
    doc = _doc_id_by_title(ctx, needle)
    ctx.page.evaluate("(d) => window.zjnote.openReader(d, 1)", doc)
    ctx.wait(lambda: ctx.js("() => { const v = document.getElementById('view-reader');"
                            " return !!v && v.classList.contains('active'); }"),
             "阅读器视图未激活", timeout=25)
    return doc


@scenario("reader", "reader_page_nav", "阅读器：页导航（下一页/上一页页码变化、边界不越界）")
def sc_reader_page_nav(ctx: Ctx):
    ctx.open_papers()
    _open_reader(ctx)
    ctx.wait(lambda: "1 / 2" in ctx.text("#r-pageno"), f"页码未就绪：{ctx.text('#r-pageno')!r}", timeout=25)
    ctx.page.click("#r-next")
    ctx.wait(lambda: "2 / 2" in ctx.text("#r-pageno"), f"下一页失败：{ctx.text('#r-pageno')!r}", timeout=15)
    ctx.require("2 / 2" in ctx.text("#r-pageno"), f"第 2 页页码不对：{ctx.text('#r-pageno')!r}")
    ctx.page.click("#r-next")                       # 已在最后一页：不得越界
    ctx.page.wait_for_timeout(400)
    ctx.require("2 / 2" in ctx.text("#r-pageno"), f"最后一页再点下一页越界了：{ctx.text('#r-pageno')!r}")
    ctx.page.click("#r-prev")
    ctx.wait(lambda: "1 / 2" in ctx.text("#r-pageno"), f"上一页失败：{ctx.text('#r-pageno')!r}", timeout=15)


@scenario("reader", "reader_translate_doc_success",
          "阅读器「翻译本文」成功：modal 关闭、任务条刷新、勾选不残留")
def sc_reader_translate_doc_success(ctx: Ctx):
    ctx.open_papers()
    _open_reader(ctx)
    ctx.stub_json("/batch/translate", "POST", _plan_ok_payload(),
                  when=lambda b: isinstance(b, dict) and b.get("dry_run"))
    ctx.stub_json("/batch/translate", "POST",
                  {"ok": True, "job_id": "job-stub-reader", "est": {"tokens": 100},
                   "totals": {"pages_planned": 2}},
                  when=lambda b: isinstance(b, dict) and not b.get("dry_run"))
    mark = ctx.mark_requests()
    ctx.page.click("#r-translate-doc")
    ctx.wait_selector("#p-batchtr-modal", timeout=12)
    ctx.wait_estimate()
    ctx.require(ctx.plan_ok(), "阅读器「翻译本文」估算后开始按钮应可点")
    ctx.page.click('#p-batchtr-modal [data-x="go"]')
    ctx.wait_detached("#p-batchtr-modal", timeout=20)
    ctx.require(ctx.modal_count() == 0, "成功后阅读器里不得残留模态")
    ctx.require("已开始" in ctx.toast_text(), f"应提示已开始，实测 {ctx.toast_text()!r}")
    ctx.require(len(ctx.requests_since(mark, "/jobs", "GET")) >= 1, "成功后必须刷新任务条")
    ctx.require(ctx.sel_count() == 0, "阅读器批量翻译不得在文献池留下勾选")


@scenario("reader", "reader_translate_doc_cancel", "阅读器「翻译本文」取消：关窗、不提交任务")
def sc_reader_translate_doc_cancel(ctx: Ctx):
    ctx.open_papers()
    _open_reader(ctx)
    mark = ctx.mark_requests()
    ctx.page.click("#r-translate-doc")
    ctx.wait_selector("#p-batchtr-modal", timeout=12)
    ctx.wait_estimate()
    ctx.page.click('#p-batchtr-modal [data-x="cancel"]')
    ctx.wait_detached("#p-batchtr-modal", timeout=10)
    ctx.require(ctx.modal_count() == 0, "取消后不得残留模态")
    ctx.require(len(ctx.start_requests(mark)) == 0, "取消路径不得发出启动请求")


@scenario("reader", "reader_note_save",
          "阅读器段落「笔记」：保存成功 toast + 按钮复位；取消不写库")
def sc_reader_note_save(ctx: Ctx):
    ctx.open_papers()
    _open_reader(ctx)
    ready = ctx.wait_js("""() => document.querySelectorAll('#r-rail .par [data-act="note"]').length > 0""",
                        timeout=25)
    if not ready:                             # 首屏偶发还没出段落：翻一页再回来触发重绘
        ctx.page.click("#r-next")
        ctx.page.wait_for_timeout(1200)
        ctx.page.click("#r-prev")
        ready = ctx.wait_js("""() => document.querySelectorAll('#r-rail .par [data-act="note"]').length > 0""",
                            timeout=20)
    ctx.require(ready, "阅读器段落动作「笔记」按钮未渲染")
    ctx.require(ctx.js("""() => !document.querySelector('#r-rail .par [data-act="note"]').disabled"""),
                "「笔记」按钮初始必须可点")
    ctx.stub_json("/notes", "POST", {"ok": True, "note_id": "note-stub-1"})
    mark = ctx.mark_requests()
    text_in = "P5 阅读器笔记：保存按钮状态验证"
    ctx.dialog_mode = "accept"
    ctx.dialog_text = text_in
    btn = ctx.page.locator('#r-rail .par [data-act="note"]').first
    btn.click()
    ctx.wait(lambda: len(ctx.dialogs) >= 1, "点「笔记」应弹输入框", timeout=8)
    ctx.wait(lambda: len(ctx.requests_since(mark, "/notes", "POST")) >= 1,
             "保存笔记未发出 POST /notes", timeout=10)
    ctx.wait(lambda: "笔记已保存" in ctx.toast_text(), f"应提示保存成功，实测 {ctx.toast_text()!r}",
             timeout=10)
    posts = ctx.requests_since(mark, "/notes", "POST")
    ctx.require(len(posts) == 1, f"单次保存只许发一次请求，实测 {len(posts)}")
    body = posts[0].get("body") or {}
    ctx.require(body.get("content") == text_in, f"笔记内容未透传：{body.get('content')!r}")
    ctx.require(ctx.js("""() => !document.querySelector('#r-rail .par [data-act="note"]').disabled"""),
                "保存后「笔记」按钮必须恢复可点")
    # 取消路径：不写库、不报错、按钮仍可点
    ctx.dialog_mode = "dismiss"
    n_dialogs = len(ctx.dialogs)
    btn.click()
    ctx.wait(lambda: len(ctx.dialogs) > n_dialogs, "取消路径应再次弹输入框", timeout=8)
    ctx.page.wait_for_timeout(500)
    ctx.require(len(ctx.requests_since(mark, "/notes", "POST")) == 1, "取消后不得再发保存请求")
    ctx.require(ctx.js("""() => !document.querySelector('#r-rail .par [data-act="note"]').disabled"""),
                "取消后「笔记」按钮仍应可点")


@scenario("reader", "reader_more_menu_modal", "阅读器「更多」菜单：快捷键弹窗打开/关闭、菜单自收起")
def sc_reader_more_menu_modal(ctx: Ctx):
    ctx.open_papers()
    _open_reader(ctx)
    ctx.page.click("#r-more")
    ctx.wait(lambda: not ctx.js("() => !!document.getElementById('r-more-menu').hidden"),
             "阅读器「更多」菜单未打开", timeout=8)
    ctx.page.click('#r-more-menu [data-act="help"]')
    ctx.wait(lambda: ctx.modal_count() >= 1, "快捷键弹窗未出现", timeout=10)
    ctx.require(ctx.js("() => !!document.getElementById('r-more-menu').hidden"),
                "打开弹窗后「更多」菜单必须收起")
    ctx.page.click('.modal-mask:not([hidden]) [data-x="ok"]')
    ctx.wait(lambda: ctx.modal_count() == 0, "关闭后模态数量必须归零", timeout=10)


# ============================================================================
# ③ 问答 / 综述
# ============================================================================
def _goto_ask(ctx: Ctx):
    ctx.goto("ask")
    ctx.wait_selector("#a-q", timeout=15)


@scenario("ask", "ask_send_job", "问答：发送 → 后台任务 → 答案渲染（不残留 spinner/错误）")
def sc_ask_send_job(ctx: Ctx):
    doc = "optical-interconnect/p1"          # 种子库里固定存在的双页夹具（P5DOC1）
    answer = {"answer": "STUB 答案：共封装光学的功耗优势来自近距离驱动。", "refused": False,
              "confidence": "中",
              "claims": [{"text": "STUB 论断：CPO 省掉长距离电链路",
                          "anchor_strength": "strong",
                          "sources": [{"n": 1, "doc_id": doc, "page": 1,
                                       "char_start": 0, "char_end": 40,
                                       "title": "P5DOC1 Load-Balanced MoE Routing for LLM Serving",
                                       "quote": "STUB 引用原文", "source_type": "body"}]}],
              "evidence": [], "queries": ["CPO 功耗"],
              "usage": {"profile": "fake", "model": "fake-model", "thinking": "off"},
              "stats": {"claims": 1, "strong": 1, "weak": 0},
              "timings_ms": {"total": 12}, "unanswered": ""}
    ctx.stub_json("/ask", "POST", {"job_id": "job-ask-1"})
    ctx.stub_json("/jobs/job-ask-1", "GET",
                  {"job_id": "job-ask-1", "status": "done", "name": "ask",
                   "result": {"answer": answer}, "progress": []})
    _goto_ask(ctx)
    mark = ctx.mark_requests()
    ctx.page.fill("#a-q", "CPO 的功耗优势是什么？")
    ctx.page.click("#a-go")
    ctx.wait(lambda: len(ctx.requests_since(mark, "/ask", "POST")) >= 1,
             "点提问后必须发出 /ask 请求", timeout=10)
    ctx.wait(lambda: ctx.count("#a-out .claim") >= 1, "答案未渲染（缺少 .claim 论断块）", timeout=20)
    ctx.require(len(ctx.requests_since(mark, "/ask", "POST")) == 1,
                f"单次提问只许发一次请求，实测 {len(ctx.requests_since(mark, '/ask', 'POST'))}")
    ctx.require("STUB 论断" in ctx.text("#a-out"), f"论断正文必须渲染：{ctx.text('#a-out')[:160]!r}")
    ctx.require(ctx.count("#a-out .claim .cit[data-doc]") == 1, "引用角标必须可点（data-doc）")
    ctx.require("置信度" in ctx.text("#a-out"), "答案头必须显示置信度")


@scenario("ask", "ask_error", "问答错误：服务端 500 → 错误分型可见、按钮仍可用、不吞异常")
def sc_ask_error(ctx: Ctx):
    ctx.stub_json("/ask", "POST", {"error": "stub 服务端错误"}, status=500)
    _goto_ask(ctx)
    ctx.page.fill("#a-q", "这条会失败的问题")
    ctx.page.click("#a-go")
    ctx.wait(lambda: "问答失败" in ctx.text("#a-out"), "服务端错误未在 #a-out 显示", timeout=15)
    ctx.require("服务端错误" in ctx.text("#a-out"), f"错误分型不对：{ctx.text('#a-out')[:160]!r}")
    ctx.require(ctx.js("() => !document.getElementById('a-go').disabled"), "出错后提问按钮必须仍可用")
    ctx.require("前端错误" not in ctx.text("#a-out") or "网络" in ctx.text("#a-out"),
                "HTTP 500 不应被误报成前端错误")


@scenario("ask", "ask_empty_guard", "问答空输入：不发请求、给明确提示")
def sc_ask_empty_guard(ctx: Ctx):
    _goto_ask(ctx)
    mark = ctx.mark_requests()
    ctx.page.fill("#a-q", "")
    ctx.page.click("#a-go")
    ctx.wait_toast("请输入问题", timeout=6)
    ctx.require(len(ctx.requests_since(mark, "/ask", "POST")) == 0, "空输入不得发出提问请求")


_SURVEY_SLICE = {"slug": "p5-slice", "title": "P5 合成切片", "kind": "col",
                 "papers_cnt": 3, "runs": 0}


def _goto_survey(ctx: Ctx):
    ctx.stub_json("/surveys", "GET", {"slices": [_SURVEY_SLICE]})
    ctx.stub_json("/survey/churn", "GET", {"slices": []})
    # 该合成切片"还没有版本"：真实后端会回 404，这里显式桩住（不依赖临时库的 survey 表）
    ctx.stub_json("/survey", "GET", {"error": "该切片还没有版本: p5-slice",
                                     "hint": "点击「生成」"}, status=404)
    ctx.stub_json("/survey/runs", "GET", {"slug": "p5-slice", "runs": [], "pinned": 0,
                                          "pin_limit": 4, "keep": 5})
    ctx.stub_json("/survey/proposals", "GET", {"slug": "p5-slice", "proposals": []})
    ctx.stub_json("/survey/outline", "GET", {"slug": "p5-slice", "outline": None})
    ctx.stub_json("/survey/advice", "GET", {"advices": [], "items": []})
    ctx.goto("survey")
    ctx.wait(lambda: ctx.count("#s-slices .slice") >= 1, "综述切片列表未渲染", timeout=20)
    ctx.page.click('#s-slices .slice[data-slug="p5-slice"]')
    ctx.page.wait_for_timeout(600)


@scenario("survey", "survey_start_compile", "综述：启动编译成功 → 按钮复位、结果提示")
def sc_survey_start_compile(ctx: Ctx):
    _goto_survey(ctx)
    ctx.stub_json("/survey/compile", "POST", {"job_id": "job-survey-1"})
    ctx.stub_json("/jobs/job-survey-1", "GET",
                  {"job_id": "job-survey-1", "status": "done", "name": "survey_compile",
                   "result": {"run": {"run_id": "p5-run-001"},
                              "metrics": {"citations": 3, "out_of_whitelist": 0}}})
    mark = ctx.mark_requests()
    ctx.page.click("#s-compile")
    ctx.wait(lambda: len(ctx.requests_since(mark, "/survey/compile", "POST")) >= 1,
             "点「生成新版本」未发出编译请求", timeout=10)
    ctx.wait(lambda: "已生成" in ctx.toast_text(), f"编译成功应按结果提示，实测 {ctx.toast_text()!r}",
             timeout=20)
    ctx.wait(lambda: ctx.js("() => !document.getElementById('s-compile').disabled"),
             "编译结束后按钮必须恢复可用", timeout=10)
    ctx.require(ctx.text("#s-compile").strip() == "生成新版本", "编译结束后按钮文案必须复位")
    ctx.require(len(ctx.requests_since(mark, "/survey/compile", "POST")) == 1,
                "连点保护：只许发一次编译请求")


@scenario("survey", "survey_compile_error", "综述：编译失败 → 明确错误提示、按钮复位可重试")
def sc_survey_compile_error(ctx: Ctx):
    _goto_survey(ctx)
    ctx.stub_json("/survey/compile", "POST", {"job_id": "job-survey-2"})
    ctx.stub_json("/jobs/job-survey-2", "GET",
                  {"job_id": "job-survey-2", "status": "error", "name": "survey_compile",
                   "error": "stub 编译失败：模型不可用", "result": {}})
    ctx.page.click("#s-compile")
    ctx.wait(lambda: "编译失败" in ctx.toast_text(), f"失败应 toast 原因，实测 {ctx.toast_text()!r}",
             timeout=20)
    ctx.wait(lambda: ctx.js("() => !document.getElementById('s-compile').disabled"),
             "失败后按钮必须复位可重试", timeout=10)
    ctx.require(ctx.text("#s-compile").strip() == "生成新版本", "失败后按钮文案必须复位")


# ============================================================================
# ④ 笔记 / 推荐
# ============================================================================
@scenario("notes", "notes_filter_and_count", "笔记：列表计数与筛选联动（输入即过滤）")
def sc_notes_filter_and_count(ctx: Ctx):
    # 前置：直接在临时库造 2 条笔记（不依赖阅读器交互），让"计数/筛选"有真实数据可判
    for i in (1, 2):
        ctx.api_post("/notes", {"doc_id": f"optical-interconnect/p{i}", "kind": "excerpt",
                                "content": f"P5 夹具笔记 {i}", "page": 1,
                                "char_start": 0, "char_end": 20, "quote": f"夹具摘录 {i}"})
    ctx.goto("notes")
    ctx.wait(lambda: "/" in ctx.text("#n-count"), "笔记计数未渲染", timeout=20)
    ctx.wait(lambda: "2 / 2" in ctx.text("#n-count"), f"应有 2 条笔记，实测 {ctx.text('#n-count')!r}",
             timeout=15)
    ctx.require("2 / 2" in ctx.text("#n-count"), f"笔记计数不对：{ctx.text('#n-count')!r}")
    ctx.require(ctx.count("#n-list .card") == 2, f"列表应渲染 2 条，实测 {ctx.count('#n-list .card')}")
    ctx.page.fill("#n-filter", "zzz-不存在的内容-zzz")
    ctx.wait(lambda: "0 / 2" in ctx.text("#n-count"), f"筛选后计数未归零：{ctx.text('#n-count')!r}",
             timeout=10)
    ctx.require(ctx.count("#n-list .card") == 0, "筛选无命中时列表应为空")
    ctx.page.fill("#n-filter", "P5 夹具笔记 1")
    ctx.wait(lambda: "1 / 2" in ctx.text("#n-count"), f"筛选命中数不对：{ctx.text('#n-count')!r}",
             timeout=10)
    ctx.page.fill("#n-filter", "")
    ctx.wait(lambda: "2 / 2" in ctx.text("#n-count"), "清空筛选后计数未恢复", timeout=10)


@scenario("notes", "notes_sync", "笔记：从 md 回读按钮 → 有反馈、列表刷新、按钮可用")
def sc_notes_sync(ctx: Ctx):
    ctx.goto("notes")
    ctx.wait_selector("#n-sync", timeout=15)
    mark = ctx.mark_requests()
    ctx.page.click("#n-sync")
    ctx.wait(lambda: len(ctx.requests_since(mark, "/notes/sync", "POST")) >= 1,
             "点「从 md 回读」未发出同步请求", timeout=10)
    ctx.wait(lambda: "回读完成" in ctx.toast_text() or "回读失败" in ctx.toast_text(),
             f"回读应有结果反馈，实测 {ctx.toast_text()!r}", timeout=25)
    ctx.require("回读完成" in ctx.toast_text(), f"回读失败：{ctx.toast_text()!r}")
    ctx.require(ctx.js("() => !document.getElementById('n-sync').disabled"), "回读后按钮必须可用")


@scenario("recommend", "recommend_run_start", "推荐：启动生成 → 任务提交、失败有原因、按钮可重试")
def sc_recommend_run_start(ctx: Ctx):
    ctx.goto("recommend")
    ctx.stub_json("/recommend/run", "POST", {"job_id": "job-rec-1"})
    ctx.stub_json("/jobs/job-rec-1", "GET",
                  {"job_id": "job-rec-1", "status": "error", "name": "recommend",
                   "error": "stub 推荐失败：无候选", "result": {}})
    mark = ctx.mark_requests()
    ctx.page.click("#rec-run")
    ctx.wait(lambda: len(ctx.requests_since(mark, "/recommend/run", "POST")) >= 1,
             "点「生成今日推荐」未发出启动请求", timeout=10)
    ctx.wait(lambda: "生成失败" in ctx.toast_text(), f"失败应 toast 原因，实测 {ctx.toast_text()!r}",
             timeout=25)
    ctx.require(ctx.js("() => !document.getElementById('rec-run').disabled"), "失败后按钮必须可再次点击")
    ctx.require(len(ctx.requests_since(mark, "/recommend/run", "POST")) == 1,
                "单次点击只许发一次推荐请求")


@scenario("recommend", "recommend_history_drawer", "推荐：历史抽屉打开/关闭")
def sc_recommend_history_drawer(ctx: Ctx):
    ctx.goto("recommend")
    ctx.stub_json("/recommend/history", "GET", {"items": [
        {"day": "2026-12-13", "count": 3, "at": "2026-12-13T08:00:00"},
        {"day": "2026-12-12", "count": 2, "at": "2026-12-12T08:00:00"},
    ]})
    ctx.stub_prefix("/recommend/history/", "GET", {"day": "2026-12-13", "markdown": "stub",
                                                    "items": []})
    ctx.page.click("#rec-hist")
    ctx.wait(lambda: ctx.js("() => !!document.getElementById('rec-hist')")
             and not ctx.js("() => !!document.getElementById('rec-drawer').hidden"),
             "推荐历史抽屉未打开", timeout=15)
    ctx.require(ctx.visible("#rec-drawer"), "历史抽屉必须可见")
    ctx.require(ctx.visible("#rec-drawer .dz-x"), "历史抽屉必须有右上角关闭按钮")
    ctx.page.click("#rec-drawer .dz-x")
    ctx.wait(lambda: ctx.js("() => !!document.getElementById('rec-drawer').hidden"),
             "点 × 后历史抽屉必须关闭", timeout=8)


# ============================================================================
# ⑤ 设置：provider 表单 / 路由 / 预算（**不执行真实删除**，P4 写域）
# ============================================================================
def _goto_settings(ctx: Ctx):
    # 设置页加载后会自动探测"未检测"的来源：默认桩掉，避免每个场景都真打死端口。
    # 需要测"测试连接成功"的场景先自己加桩（列表里先匹配先生效）。
    ctx.stub_json("/providers/fake/check", "POST", {"ok": False, "error": "stub 未连通"})
    ctx.goto("settings")
    ctx.wait(lambda: ctx.count("#set-provider-list .prov") >= 1, "设置页来源列表未渲染", timeout=25)
    ctx.wait_selector("#set-provider-form #pf-save", timeout=20)


def _settings_get(ctx: Ctx) -> dict:
    return ctx.api_get("/settings")


def _select_provider(ctx: Ctx, profile: str = "fake"):
    loc = ctx.page.locator(f'#set-provider-list .prov[data-p="{profile}"]')
    if loc.count() == 0:
        ctx.skip(f"临时库没有来源 {profile}，本场景不适用")
    loc.first.click()
    ctx.wait_selector("#set-provider-form #pf-save", timeout=15)
    return profile


@scenario("settings", "settings_provider_save", "设置：provider 表单保存 → 请求发出、成功提示")
def sc_settings_provider_save(ctx: Ctx):
    _goto_settings(ctx)
    profile = _select_provider(ctx, "fake")
    before = _settings_get(ctx).get("providers") or []
    ctx.require(any(p["profile"] == profile for p in before), "来源列表里应有 fake")
    mark = ctx.mark_requests()
    ctx.page.click("#pf-save")
    ctx.wait(lambda: len(ctx.requests_since(mark, f"/providers/{profile}", "PUT")) >= 1,
             "点「保存」未发出 provider 保存请求", timeout=10)
    ctx.wait(lambda: "已保存" in ctx.toast_text(), f"保存成功应提示，实测 {ctx.toast_text()!r}",
             timeout=15)
    after = _settings_get(ctx).get("providers") or []
    ctx.require(any(x["profile"] == profile for x in after),
                "保存后来源列表必须仍然存在（不得写坏配置）")
    ctx.require(len(ctx.requests_since(mark, f"/providers/{profile}", "PUT")) == 1,
                "单次保存只许发一次请求")


@scenario("settings", "settings_provider_test", "设置：测试连接 → ✓/✗ 结果可见、可一键写回模型列表")
def sc_settings_provider_test(ctx: Ctx):
    # 先注册"成功"桩：桩按注册顺序先匹配先生效，`_goto_settings` 的兜底桩（失败）在其后
    ctx.stub_json("/providers/fake/check", "POST",
                  {"ok": True, "latency_ms": 12, "count": 1, "models": ["fake-model"]})
    ctx.stub_json("/providers/fake", "PUT", {"ok": True})
    _goto_settings(ctx)
    profile = _select_provider(ctx, "fake")
    ctx.require(profile == "fake", "应选中合成来源 fake")
    ctx.page.click("#pf-test")
    ctx.wait(lambda: "✓" in ctx.text("#pf-test-out"), f"测试结果未显示：{ctx.text('#pf-test-out')!r}",
             timeout=15)
    ctx.require("12 ms" in ctx.text("#pf-test-out") or "ms" in ctx.text("#pf-test-out"),
                f"测试结果应含延迟：{ctx.text('#pf-test-out')!r}")
    ctx.require(ctx.visible("#pf-use-models"), "发现模型后应出现「用这 N 个模型更新配置」")
    mark = ctx.mark_requests()
    ctx.page.click("#pf-use-models")
    ctx.wait(lambda: len(ctx.requests_since(mark, f"/providers/{profile}", "PUT")) >= 1,
             "点「用这 N 个模型更新配置」未写回", timeout=10)
    ctx.wait(lambda: "已更新" in ctx.toast_text(), f"写回后应提示，实测 {ctx.toast_text()!r}", timeout=10)


@scenario("settings", "settings_provider_clear_key", "设置：清除密钥按钮存在，取消路径不写配置")
def sc_settings_provider_clear_key(ctx: Ctx):
    _goto_settings(ctx)
    _select_provider(ctx, "fake")
    if not ctx.visible("#pf-clear"):
        ctx.skip("该临时库来源没有可清除的密钥（has_key=false），本场景不适用")
    mark = ctx.mark_requests()
    ctx.dialog_mode = "dismiss"                     # 取消清除
    ctx.page.click("#pf-clear")
    ctx.wait(lambda: len(ctx.dialogs) >= 1, "清除密钥应弹二次确认", timeout=8)
    ctx.page.wait_for_timeout(600)
    puts = [r for r in ctx.requests[mark:] if r["method"] == "PUT"]
    ctx.require(len(puts) == 0, f"取消清除不得写配置，实测 {len(puts)} 次 PUT")
    ctx.require(ctx.visible("#pf-clear"), "取消后「清除密钥」按钮应仍在")
    ctx.require(any("API Key" in d for d in ctx.dialogs), f"确认文案应说明清除密钥：{ctx.dialogs}")


@scenario("settings", "settings_provider_delete_button",
          "设置：provider 删除按钮存在/可调用/取消不写配置（P4 已落地，禁止 SKIP）")
def sc_settings_provider_delete_button(ctx: Ctx):
    _goto_settings(ctx)
    n = ctx.count("[data-provider-delete]")
    ctx.require(n > 0, "设置页缺少来源删除按钮 [data-provider-delete]（V51-402）")
    btn = ctx.page.locator("[data-provider-delete]").first
    ctx.require(btn.is_visible(), "删除按钮存在但不可见")
    ctx.require(btn.is_enabled(), "删除按钮存在但不可点")
    # 只断言"可调用"：点击后必须弹二次确认（不真删）
    mark = ctx.mark_requests()
    ctx.dialog_mode = "dismiss"
    btn.click()
    ctx.wait(lambda: len(ctx.dialogs) >= 1, "点删除未弹二次确认", timeout=8)
    ctx.page.wait_for_timeout(500)
    ctx.require(len([r for r in ctx.requests[mark:] if r["method"] == "DELETE"]) == 0,
                "取消删除后不得发出 DELETE 请求")


@scenario("settings", "settings_routes_save", "设置：任务路由保存 → 脏标记出现/保存后清零、请求发出")
def sc_settings_routes_save(ctx: Ctx):
    _goto_settings(ctx)
    ctx.wait_selector("#set-routes-save", timeout=20)
    sel = ctx.page.locator('#set-routes select[data-k="thinking"]').first
    cur = sel.input_value()
    target = next((o.get_attribute("value") for o in sel.locator("option").all()
                   if o.get_attribute("value") != cur), None)
    if target is None:
        ctx.skip("该临时库路由只有一种思考档位，无法制造改动")
    sel.select_option(target)
    ctx.wait(lambda: not ctx.js("() => !!document.getElementById('set-routes-dirty').hidden"),
             "改动路由后必须出现「有未保存改动」标记", timeout=8)
    mark = ctx.mark_requests()
    ctx.page.click("#set-routes-save")
    ctx.wait(lambda: len(ctx.requests_since(mark, "/settings", "PUT")) >= 1,
             "点「保存路由」未发出 PUT /settings", timeout=10)
    ctx.wait(lambda: ctx.js("() => !!document.getElementById('set-routes-dirty').hidden"),
             "保存成功后脏标记必须清零", timeout=15)
    ctx.wait(lambda: "已保存" in ctx.toast_text(), f"保存路由应提示，实测 {ctx.toast_text()!r}", timeout=10)


@scenario("settings", "settings_budget_save", "设置：用量上限保存 → 请求发出、成功提示、不写坏配置")
def sc_settings_budget_save(ctx: Ctx):
    _goto_settings(ctx)
    ctx.wait_selector("#bd-save", timeout=20)
    before = (_settings_get(ctx).get("budget") or {})
    mark = ctx.mark_requests()
    ctx.page.click("#bd-save")
    ctx.wait(lambda: len(ctx.requests_since(mark, "/settings", "PUT")) >= 1,
             "点「保存用量上限」未发出 PUT /settings", timeout=10)
    ctx.wait(lambda: "上限已保存" in ctx.toast_text() or "不限制" in ctx.toast_text(),
             f"预算保存应有反馈，实测 {ctx.toast_text()!r}", timeout=10)
    after = (_settings_get(ctx).get("budget") or {})
    ctx.require("daily_tokens" in after, "保存后预算配置必须仍有 daily_tokens 字段（不得写坏）")
    if before.get("daily_tokens"):
        ctx.require(int(after.get("daily_tokens") or 0) == int(before.get("daily_tokens") or 0),
                    "未改动数值时保存不得改变每日上限")


@scenario("settings", "settings_scope_toggle", "设置：翻译范围开关 → 立即保存、状态行更新")
def sc_settings_scope_toggle(ctx: Ctx):
    _goto_settings(ctx)
    ctx.wait_selector("#set-skip-refs", timeout=20)
    before = bool(ctx.js("() => document.getElementById('set-skip-refs').checked"))
    mark = ctx.mark_requests()
    ctx.page.click("#set-skip-refs")
    ctx.wait(lambda: len(ctx.requests_since(mark, "/settings", "PUT")) >= 1,
             "切换翻译范围未保存", timeout=10)
    ctx.wait(lambda: "翻译范围已更新" in ctx.toast_text() or "已保存" in ctx.text("#set-scope-state"),
             "切换后应有保存反馈", timeout=10)
    now = bool(ctx.js("() => document.getElementById('set-skip-refs').checked"))
    ctx.require(now != before, "开关状态未变化")
    # 还原，避免污染后续场景
    ctx.page.click("#set-skip-refs")
    ctx.wait(lambda: bool(ctx.js("() => document.getElementById('set-skip-refs').checked")) == before,
             "还原翻译范围失败", timeout=10)


# ============================================================================
# ⑥ 任务条：暂停/继续/重试/终态文案（桩造任务状态；后端副作用由既有 jobs 测试覆盖）
# ============================================================================
def _job(**kw) -> dict:
    base = {"job_id": "job-x", "name": "batch_translate", "name_zh": "批量翻译",
            "status": "running", "progress_done": 2, "progress_total": 6,
            "progress_unit": "页", "created_at": "2026-12-14T10:00:00",
            "last_progress_at": time.strftime("%Y-%m-%dT%H:%M:%S"), "ack_failed": 0}
    base.update(kw)
    return base


def _open_taskbar(ctx: Ctx):
    ctx.wait(lambda: ctx.visible("#taskbar"), "任务条入口不可见", timeout=20)
    ctx.page.click("#taskbar")
    ctx.wait(lambda: not ctx.js("() => !!document.getElementById('taskpop').hidden"),
             "任务条面板未展开", timeout=10)


@scenario("taskbar", "taskbar_live_actions", "任务条：进行中任务 → 详情 → 暂停 → 出现「继续」")
def sc_taskbar_live_actions(ctx: Ctx):
    job = _job(job_id="job-live-1")
    ctx.stub_json("/jobs", "GET", lambda: {"jobs": [job]})
    ctx.stub_json("/jobs/job-live-1", "GET", lambda: job)

    def on_pause(route):
        job["status"] = "paused"
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps({"ok": True, "status": "paused"}))
    ctx.stubs.append((lambda p, m, b: p == "/jobs/job-live-1/pause" and m == "POST", on_pause))
    ctx.goto("papers")                                   # 任何视图都常驻任务条
    ctx.wait(lambda: "批量翻译中" in ctx.text("#taskbar-text"),
             f"任务条应显示进行中进度，实测 {ctx.text('#taskbar-text')!r}", timeout=25)
    _open_taskbar(ctx)
    ctx.wait(lambda: ctx.count('#taskpop .jb[data-j="job-live-1"]') == 1,
             "任务列表里没有进行中任务", timeout=10)
    ctx.page.click('#taskpop .jb[data-j="job-live-1"]')
    ctx.wait(lambda: ctx.count('#taskpop [data-act="pause"]') == 1, "任务详情缺「暂停」按钮", timeout=10)
    ctx.require(ctx.count('#taskpop [data-act="cancel"]') == 1, "进行中任务必须有「撤销」")
    ctx.require("进行中" in ctx.text("#taskpop"), "详情应显示「进行中」状态")
    ctx.dialog_mode = "accept"
    ctx.page.click('#taskpop [data-act="pause"]')
    ctx.wait(lambda: len(ctx.dialogs) >= 1, "暂停应弹确认框", timeout=8)
    ctx.wait(lambda: ctx.count('#taskpop [data-act="resume"]') == 1,
             "暂停后详情应出现「继续」按钮", timeout=15)
    ctx.require("已暂停" in ctx.text("#taskpop"), f"暂停后状态文案不对：{ctx.text('#taskpop')[:160]!r}")
    ctx.require("已请求暂停" in ctx.toast_text() or "暂停" in ctx.toast_text(),
                f"暂停操作应有提示，实测 {ctx.toast_text()!r}")


@scenario("taskbar", "taskbar_paused_resume_retry", "任务条：已暂停任务 → 继续 → 回到进行中；失败任务 → 重试")
def sc_taskbar_paused_resume_retry(ctx: Ctx):
    paused = _job(job_id="job-paused-1", status="paused")
    failed = _job(job_id="job-failed-1", status="error", name="survey_compile",
                  name_zh="综述编译", error="stub 失败：模型不可用")

    def list_payload(_req=None):
        return {"jobs": [paused, failed]}

    ctx.stub_json("/jobs", "GET", list_payload)
    ctx.stub_json("/jobs/job-paused-1", "GET", lambda: paused)
    ctx.stub_json("/jobs/job-failed-1", "GET", lambda: failed)

    def on_resume(route):
        paused["status"] = "running"
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps({"ok": True, "status": "running"}))
    ctx.stubs.append((lambda p, m, b: p == "/jobs/job-paused-1/resume" and m == "POST", on_resume))

    def on_retry(route):
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps({"ok": True, "job_id": "job-retry-1"}))
    ctx.stubs.append((lambda p, m, b: p == "/jobs/job-failed-1/retry" and m == "POST", on_retry))

    ctx.goto("papers")
    ctx.wait(lambda: "已暂停" in ctx.text("#taskbar-text") or "后台任务" in ctx.text("#taskbar-text"),
             f"任务条应显示任务，实测 {ctx.text('#taskbar-text')!r}", timeout=25)
    _open_taskbar(ctx)
    ctx.page.click('#taskpop .jb[data-j="job-paused-1"]')
    ctx.wait(lambda: ctx.count('#taskpop [data-act="resume"]') == 1, "已暂停任务缺「继续」", timeout=10)
    ctx.require(ctx.count('#taskpop [data-act="retry"]') == 1, "已暂停任务应可「重试」")
    ctx.page.click('#taskpop [data-act="resume"]')
    ctx.wait(lambda: "已继续" in ctx.toast_text(), f"继续后应提示，实测 {ctx.toast_text()!r}", timeout=15)
    ctx.wait(lambda: ctx.count('#taskpop [data-act="pause"]') == 1, "继续后详情应回到「暂停」态", timeout=15)
    # 失败任务 → 重试（详情页没有"返回列表"：重进页面拿干净任务条）
    ctx.goto("papers")
    _open_taskbar(ctx)
    ctx.wait(lambda: ctx.count('#taskpop .jb[data-j="job-failed-1"]') == 1,
             "失败任务未在任务列表出现", timeout=12)
    ctx.page.click('#taskpop .jb[data-j="job-failed-1"]')
    ctx.wait(lambda: ctx.count('#taskpop [data-act="retry"]') == 1, "失败任务缺「重试」", timeout=10)
    ctx.dialog_mode = "accept"
    ctx.page.click('#taskpop [data-act="retry"]')
    ctx.wait(lambda: len(ctx.dialogs) >= 1, "重试应弹确认框", timeout=8)
    ctx.wait(lambda: "已重新提交" in ctx.toast_text(), f"重试应提示，实测 {ctx.toast_text()!r}",
             timeout=15)


@scenario("taskbar", "taskbar_terminal_text", "任务条：终态任务文案与「已结束」占位按钮（不可撤销）")
def sc_taskbar_terminal_text(ctx: Ctx):
    done = _job(job_id="job-done-1", status="done", name="import", name_zh="批量入库",
                progress_done=3, progress_total=3, result={"ok": 3})
    timeout = _job(job_id="job-timeout-1", status="timeout", name="recommend",
                   name_zh="推荐", error="stub 超时")
    ctx.stub_json("/jobs", "GET", lambda: {"jobs": [done, timeout]})
    ctx.stub_json("/jobs/job-timeout-1", "GET", lambda: timeout)
    ctx.stub_json("/jobs/job-done-1", "GET", lambda: done)
    ctx.goto("papers")
    ctx.wait(lambda: "任务历史" in ctx.text("#taskbar-text") or "任务" in ctx.text("#taskbar-text"),
             f"任务条未就绪，实测 {ctx.text('#taskbar-text')!r}", timeout=25)
    _open_taskbar(ctx)
    ctx.wait(lambda: ctx.count('#taskpop .jb[data-j="job-timeout-1"]') == 1,
             "超时任务未出现在失败分区", timeout=10)
    ctx.page.click('#taskpop .jb[data-j="job-timeout-1"]')
    ctx.wait(lambda: ctx.count('#taskpop [data-act="cancel"]') == 1,
             "终态任务必须保留撤销占位按钮", timeout=10)
    cancel = ctx.page.locator('#taskpop [data-act="cancel"]')
    ctx.require(cancel.is_disabled(), "终态任务的撤销按钮必须 disabled")
    ctx.require("已结束" in cancel.inner_text(), f"终态撤销占位文案应为「已结束」，实测 {cancel.inner_text()!r}")
    ctx.require("已超时" in ctx.text("#taskpop") or "超时" in ctx.text("#taskpop"),
                f"终态详情应显示状态文案：{ctx.text('#taskpop')[:160]!r}")


# ============================================================================
# 临时库种子 / 服务 / 浏览器 / 主流程
# ============================================================================
def _make_pdf(lines_per_page: list[list[str]], path: Path) -> None:
    """写一个合法的多页 PDF（每页若干行文本）。"""
    objs: list[bytes] = []

    def add(body: str) -> int:
        objs.append(body.encode("latin-1"))
        return len(objs)

    font = add("<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    page_ids: list[int] = []
    for lines in lines_per_page:
        cmds = ["BT", "/F1 11 Tf", "72 760 Td"]
        for i, ln in enumerate(lines):
            e = ln.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)")
            if i:
                cmds.append("0 -15 Td")
            cmds.append(f"({e}) Tj")
        cmds.append("ET")
        stream = "\n".join(cmds)
        content = add(f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream")
        page_ids.append(add(
            "<< /Type /Page /Parent %d 0 R /MediaBox [0 0 612 792] /Contents %d 0 R "
            "/Resources << /Font << /F1 %d 0 R >> >> >>" % (0, content, font)))   # Parent 占位
    pages_obj = add("")                                              # 先占位，回填 Kids
    for pid in page_ids:
        objs[pid - 1] = (objs[pid - 1].decode("latin-1")
                         .replace("<< /Type /Page /Parent 0 0 R",
                                  f"<< /Type /Page /Parent {pages_obj} 0 R")
                         .encode("latin-1"))
    objs[pages_obj - 1] = ("<< /Type /Pages /Kids ["
                           + " ".join(f"{p} 0 R" for p in page_ids)
                           + f"] /Count {len(page_ids)} >>").encode("latin-1")
    catalog = add(f"<< /Type /Catalog /Pages {pages_obj} 0 R >>")
    out = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for i, body in enumerate(objs, start=1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs)+1}\n".encode() + b"0000000000 65535 f \n"
    for off in offsets[1:]:
        out += f"{off:010d} 00000 n \n".encode()
    out += (f"trailer\n<< /Size {len(objs)+1} /Root {catalog} 0 R >>\n"
            f"startxref\n{xref}\n%%EOF\n").encode()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(bytes(out))


RICHS = [
    ("p1", "optical-interconnect", "P5DOC1 Load-Balanced MoE Routing for LLM Serving"),
    ("p2", "model-perf", "P5DOC2 Sparse Attention Kernel Optimization"),
    ("p3", "optical-interconnect", "P5DOC3 Photonic Interconnect for AIDC"),
    ("p4", "model-perf", "P5DOC4 KV Cache Compression Survey"),
    ("p5", "optical-interconnect", "P5DOC5 Co-Packaged Optics Power Budget"),
    ("p6", "model-perf", "P5DOC6 Speculative Decoding Latency Analysis"),
]


def _seed_library(home: Path) -> dict:
    """造临时知识库（44 篇合成 PDF）+ 配置（假来源/死端口）+ 索引。"""
    sys.path.insert(0, str(ROOT / ".pylibs"))
    sys.path.insert(0, str(ROOT))
    root = home / "lib"
    for idx in range(1, 39):                                  # 38 篇单页
        dom = "optical-interconnect" if idx % 2 else "model-perf"
        pid = f"m{idx:02d}"
        pdir = root / "papers" / dom / pid
        pdir.mkdir(parents=True, exist_ok=True)
        title = f"P5DOC M{idx:02d} Synthetic Fixture Paper"
        (pdir / "meta.json").write_text(json.dumps({
            "doc_id": f"{dom}/{pid}", "title": title, "authors": ["A B"],
            "year": 2025, "venue": "arXiv", "domain": dom}, ensure_ascii=False, indent=2),
            encoding="utf-8")
        (pdir / "note.md").write_text(f"# {title}\n\n合成夹具，用于交互门禁。\n", encoding="utf-8")
        _make_pdf([[title, "Abstract: synthetic fixture for interaction gate.",
                    "We use this document only for UI state-machine checks."]], pdir / "paper.pdf")
    for pid, dom, title in RICHS:                             # 6 篇双页
        pdir = root / "papers" / dom / pid
        pdir.mkdir(parents=True, exist_ok=True)
        (pdir / "meta.json").write_text(json.dumps({
            "doc_id": f"{dom}/{pid}", "title": title, "authors": ["Hao Wang"],
            "year": 2025, "venue": "arXiv", "domain": dom}, ensure_ascii=False, indent=2),
            encoding="utf-8")
        (pdir / "note.md").write_text(f"# {title}\n\n合成夹具（双页）。\n", encoding="utf-8")
        _make_pdf([[title, "Abstract: synthetic two-page fixture.",
                    "First page body text for reader navigation tests."],
                   ["Second page of the synthetic fixture.",
                    "Reader page navigation should reach this page."]], pdir / "paper.pdf")
    (root / "domains").mkdir(parents=True, exist_ok=True)
    (root / "domains" / "registry.md").write_text(
        "| slug | 全称 | 别名 | 建立 |\n|---|---|---|---|\n"
        "| `optical-interconnect` | 光互连 | cpo | 2026-10-14 |\n"
        "| `model-perf` | 模型性能 | moe | 2026-10-14 |\n", encoding="utf-8")
    (root / "notes" / "surveys").mkdir(parents=True, exist_ok=True)
    (root / "zjnote.json").write_text(json.dumps({
        "providers": {"fake": {
            "base_url": "http://127.0.0.1:1/v1", "api_key_ref": "env:FAKE_KEY",
            "enabled": True, "models": {"fake-model": {"json": True, "vision": True}},
            "pricing": {"in_miss": 1, "in_hit": 0.1, "out": 2}}},
        "routes": {k: {"profile": "fake", "model": "fake-model", "thinking": "off"}
                   for k in ("translate", "ask", "query_rewrite", "rerank", "verify_claim",
                             "survey_compile", "notes_gen", "qa_judge", "figure_ocr",
                             "recommend")},
        "budget": {"daily_usd": 100, "monthly_usd": 1000,
                   "daily_tokens": 3000000, "monthly_tokens": 60000000},
    }, ensure_ascii=False), encoding="utf-8")
    os.environ["ZJNOTE_HOME"] = str(root)
    os.environ["ZJNOTE_DATA_DIR"] = str(root / "data")
    os.environ["FAKE_KEY"] = "test-key"
    from zjnote.config import load_settings
    from zjnote.core import store
    s = load_settings(root)
    conn = store.connect(s)
    store.migrate(s, conn)
    conn.close()
    from zjnote.rag import index
    stats = index.build(s, rebuild=True, workers=2)
    return {"home": str(home), "docs": stats.get("documents"), "pages": stats.get("pages"),
            "pdf_fail": stats.get("pdf_fail"), "warnings": stats.get("warnings", [])[:5]}


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _health(base: str, timeout: float = 2.0) -> bool:
    try:
        with urllib.request.urlopen(base.rstrip("/") + "/api/v1/health", timeout=timeout) as r:
            return r.status == 200
    except Exception:                                        # noqa: BLE001
        return False


def _wait_health(base: str, timeout: float) -> bool:
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        if _health(base):
            return True
        time.sleep(0.4)
    return False


def _spawn_server(port: int, home: Path, log_path: Path) -> subprocess.Popen:
    env = dict(os.environ)
    pylibs = str(ROOT / ".pylibs")
    env["PYTHONPATH"] = pylibs + os.pathsep + str(ROOT) + (
        os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env["ZJNOTE_HOME"] = str(home / "lib")
    env["ZJNOTE_DATA_DIR"] = str(home / "lib" / "data")
    env["FAKE_KEY"] = "test-key"
    env["ZJNOTE_STAY"] = "1"          # 别因页面 presence 告别而退出：门禁每场景都整页重载
    env["PYTHONUNBUFFERED"] = "1"
    log = open(log_path, "w", encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, "-m", "zjnote", "serve", "--host", "127.0.0.1", "--port", str(port)],
        cwd=str(ROOT), env=env, stdout=log, stderr=subprocess.STDOUT)
    proc._zjnote_log = log                                  # type: ignore[attr-defined]
    return proc


def _stop_server(proc) -> None:
    if proc is None:
        return
    try:
        proc.terminate()
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()
    except Exception:                                        # noqa: BLE001
        pass
    log = getattr(proc, "_zjnote_log", None)
    if log:
        try:
            log.close()
        except Exception:                                    # noqa: BLE001
            pass


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def _run_one(ctx: Ctx, sc: dict) -> dict:
    row = {"id": sc["id"], "group": sc["group"], "title": sc["title"],
           "status": "fail", "checks": [], "duration_ms": 0, "shot": "", "reason": ""}
    ctx.checks = []
    ctx.clear_stubs()
    ctx.dialog_mode = "dismiss"
    ctx.dialog_text = ""
    ctx.dialogs.clear()
    c_mark = ctx.mark_console()
    r_mark = ctx.mark_requests()
    t0 = time.monotonic()
    try:
        sc["fn"](ctx)
        row["status"] = "pass"
    except ScenarioSkip as e:
        row["status"] = "skip"
        row["reason"] = str(e)
    except ScenarioFail as e:
        row["status"] = "fail"
        row["reason"] = str(e)
    except Exception as e:                                   # noqa: BLE001 场景代码异常=门禁红
        row["status"] = "fail"
        row["reason"] = f"{type(e).__name__}: {e}"
        row["traceback"] = traceback.format_exc()[-1200:]
    finally:
        errs = ctx.console_errors_since(c_mark)
        if errs and row["status"] == "pass":
            row["status"] = "fail"
            row["reason"] = "存在未捕获 JS 错误：" + " | ".join(errs[:3])
        row["console_errors"] = errs[:8]
        row["requests"] = {"total": len(ctx.requests) - r_mark,
                           "writes": len([r for r in ctx.requests[r_mark:]
                                          if r["method"] in ("POST", "PUT", "DELETE", "PATCH")])}
        row["request_log"] = [(r["method"], r["path"]) for r in ctx.requests[r_mark:]][:40]
        row["duration_ms"] = int((time.monotonic() - t0) * 1000)
        row["checks"] = ctx.checks
        ctx.shot_dir.mkdir(parents=True, exist_ok=True)
        row["shot"] = ctx.shot(sc["id"])
        try:
            ctx.js("() => { const t = document.getElementById('toast'); if (t) t.textContent = ''; }")
        except Exception:                                    # noqa: BLE001
            pass
    return row


def _prepare_browser(port: int):
    sys.path.insert(0, str(ROOT / "scripts"))
    from r53_browser import Browser                            # noqa: WPS433 延迟导入（缺环境时要能 SKIP）
    b = Browser(port)
    b.__enter__()                                             # RuntimeError 由调用方转 SKIP
    return b


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="R53 交互门禁（v1.51.0 / P5）")
    ap.add_argument("--json", default=str(DEFAULT_JSON), help="结果 JSON 输出路径")
    ap.add_argument("--base-url", default="", help="复用已启动的服务（默认自起临时库服务）")
    ap.add_argument("--no-spawn", action="store_true", help="配合 --base-url：不自己起服务")
    ap.add_argument("--port", type=int, default=0, help="自起服务端口（默认随机空闲端口）")
    ap.add_argument("--home", default=str(WORK / "gate-home"), help="临时库目录")
    ap.add_argument("--keep-home", action="store_true", help="保留临时库（排障用）")
    ap.add_argument("--probe-timeout", type=float, default=8.0, help="外部服务探活超时（秒）")
    ap.add_argument("--only", default="", help="只跑匹配 id 的子集（逗号分隔子串）")
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args(argv)

    out_json = Path(args.json)
    if not out_json.is_absolute():
        out_json = (ROOT / out_json).resolve() if not str(out_json).startswith(".work") \
            else (ROOT / out_json)
    t_start = time.time()
    meta = {"started": time.strftime("%Y-%m-%dT%H:%M:%S"), "only": args.only,
            "base_url": args.base_url, "scenarios_declared": len(SCENARIOS)}

    # ---------------- ① 服务（自起临时库 / 复用外部）
    proc = None
    home = Path(args.home)
    try:
        if args.base_url:
            base = args.base_url.rstrip("/")
            if not _wait_health(base, args.probe_timeout):
                res = skip_result(f"服务不可用：{base} 探活失败（--base-url 指向的服务没起来）")
                _write_json(out_json, res)
                print(f"[SKIP] {res['reason']}")
                return SKIP_EXIT
            meta["service"] = "external"
        else:
            if not args.no_spawn:
                if home.exists():
                    shutil.rmtree(home, ignore_errors=True)
                home.mkdir(parents=True, exist_ok=True)
                try:
                    seed = _seed_library(home)
                except Exception as e:                       # noqa: BLE001 依赖缺失 → SKIP（不伪绿）
                    res = skip_result(f"临时库准备失败（缺 zjnote 依赖/索引不可用）："
                                      f"{type(e).__name__}: {e}")
                    _write_json(out_json, res)
                    print(f"[SKIP] {res['reason']}")
                    return SKIP_EXIT
                meta["seed"] = seed
                port = args.port or _free_port()
                base = f"http://127.0.0.1:{port}"
                log_path = WORK / "server.log"
                WORK.mkdir(parents=True, exist_ok=True)
                proc = _spawn_server(port, home, log_path)
                if not _wait_health(base, 120):
                    tail = ""
                    try:
                        tail = log_path.read_text(encoding="utf-8", errors="replace")[-1500:]
                    except Exception:                        # noqa: BLE001
                        pass
                    res = skip_result(f"临时服务未就绪（120s 内 /api/v1/health 不通）；"
                                      f"服务日志尾部：{tail[-500:]}")
                    _write_json(out_json, res)
                    print(f"[SKIP] {res['reason']}")
                    return SKIP_EXIT
                meta["service"] = f"spawned:{port}"
            else:
                res = skip_result("--no-spawn 但未提供 --base-url：没有可用服务")
                _write_json(out_json, res)
                print(f"[SKIP] {res['reason']}")
                return SKIP_EXIT

        # ---------------- ② 浏览器
        try:
            browser = _prepare_browser(int(base.rsplit(":", 1)[-1]))
        except RuntimeError as e:
            res = skip_result(f"浏览器不可用（Playwright/系统库缺失）：{e}")
            res["meta"] = meta
            _write_json(out_json, res)
            print(f"[SKIP] {res['reason']}")
            return SKIP_EXIT
        except Exception as e:                               # noqa: BLE001
            res = skip_result(f"浏览器启动失败：{type(e).__name__}: {e}")
            res["meta"] = meta
            _write_json(out_json, res)
            print(f"[SKIP] {res['reason']}")
            return SKIP_EXIT

        # ---------------- ③ 跑场景
        rows: list[dict] = []
        try:
            ctx = Ctx(browser, base)
            selected = SCENARIOS
            if args.only:
                needles = [s.strip() for s in args.only.split(",") if s.strip()]
                selected = [s for s in SCENARIOS
                            if any(n == s["group"] or n in s["id"] for n in needles)]
            total = len(selected)
            for i, sc in enumerate(selected, 1):
                row = _run_one(ctx, sc)
                rows.append(row)
                if args.verbose or row["status"] != "pass":
                    extra = f" · {row['reason']}" if row.get("reason") else ""
                    print(f"[{i:02d}/{total}] {row['status'].upper():4s} {row['id']} "
                          f"({row['duration_ms']} ms){extra}")
                else:
                    print(f"[{i:02d}/{total}] pass {row['id']} ({row['duration_ms']} ms)")
        finally:
            try:
                browser.__exit__(None, None, None)
            except Exception:                                # noqa: BLE001
                pass
        meta["duration_s"] = round(time.time() - t_start, 1)
        res = result_payload(rows, meta=meta)
        _write_json(out_json, res)
        s = res["summary"]
        print(f"\n交互门禁：{s['pass']}/{s['total']} 通过 · 失败 {s['fail']} · "
              f"SKIP {s['skip']} · 用时 {meta['duration_s']}s → {out_json}")
        if s["fail"]:
            print("失败场景：")
            for r in rows:
                if r["status"] == "fail":
                    print(f"  - {r['id']}: {r.get('reason', '')}")
        return 0 if res["ok"] else 1
    finally:
        _stop_server(proc)
        if proc is not None and not args.keep_home:
            shutil.rmtree(home, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
