"""qa_tax_move_e2e.py —— **手动改分类全链路**端到端验证（第四十五轮 P2 事故后补的）。

## 为什么要有它

2026-11-26 用户现场：把两篇论文改到电气工程子分类、点"保存分类"后，分类没变、且两篇
**再也打不开**（`论文不存在: ml.efficiency/…`）。根因是"目录搬了、库里没搬"（已修，见 v1.44.23）。
用户的质问是"全链路可用性没验证就交付了吗" —— 所以这条链必须有**可重复执行**的验证：

    列表搜索 → 打开详情抽屉 → 选门类/方向 → 点"保存分类" → 迁移 → 列表刷新 → 阅读器能打开

本脚本用真实浏览器（Playwright）走 UI（不是直接打 API），并在每一步之后用 API 复核、
最后**把文献迁回原处**（幂等，不污染库）。

## 用法

    PYTHONPATH=<repo>/.pylibs:<repo> python3 scripts/qa_tax_move_e2e.py \
        --doc ee.drives/fea-based-mathematical-modeling-and-simulation-for-ipmsm-dri-d725c5 \
        --to ee.machines --back ee.drives

退出码 0 = 全过；1 = 有失败（失败项逐条打印）。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

BASE = "http://127.0.0.1:8788"


def _api(path: str) -> dict:
    with urllib.request.urlopen(BASE + path, timeout=30) as r:
        return json.loads(r.read().decode("utf-8"))


def _tax_topics() -> list[dict]:
    try:
        return _api("/api/v1/taxonomy").get("topics") or []
    except Exception:
        return []


def _wait_tax(doc_id: str, want: str, timeout: float = 20.0) -> dict:
    """轮询等 `doc_tax.topic == want`（迁移与分类写入是两个事务，中间有窗口）。"""
    t0 = time.time()
    last = None
    while time.time() - t0 < timeout:
        try:
            p = _paper(doc_id)
            last = p
            if (p.get("tax") or {}).get("topic") == want and p.get("has_pdf"):
                return p
        except Exception:
            last = None
        time.sleep(0.5)
    return last or {}


def _paper(doc_id: str) -> dict:
    return _api("/api/v1/paper?doc_id=" + urllib.parse.quote(doc_id, safe=""))


def main(argv=None) -> int:
    global BASE
    ap = argparse.ArgumentParser()
    ap.add_argument("--doc", required=True, help="起始 doc_id")
    ap.add_argument("--to", required=True, help="要迁到的方向 slug（如 ee.machines）")
    ap.add_argument("--back", default="", help="迁回的方向 slug（留空则不迁回）")
    ap.add_argument("--query", default="", help="列表搜索词（默认取标题前 6 个词）")
    ap.add_argument("--base", default=BASE)
    a = ap.parse_args(argv)
    BASE = a.base

    os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(Path.home() / ".cache" / "ms-playwright"))
    # Chromium 的 .so 由项目自带的 vendor 目录提供（与 `zjnote/qa/browser.py` 同一套），
    # 否则会 `libnspr4.so: cannot open shared object file`。
    try:
        from zjnote.config import load_settings
        from zjnote.qa.browser import _ensure_libs
        _ld, _err = _ensure_libs(load_settings())
        if _ld:
            os.environ["LD_LIBRARY_PATH"] = _ld + (":" + os.environ["LD_LIBRARY_PATH"]
                                                   if os.environ.get("LD_LIBRARY_PATH") else "")
    except Exception as _e:                                       # noqa: BLE001
        print(f"[warn] 系统库准备失败：{type(_e).__name__}: {_e}")
    from playwright.sync_api import sync_playwright

    fails: list[str] = []
    steps: list[dict] = []
    before = _paper(a.doc)
    title = str((before.get("meta") or {}).get("title") or "")
    query = a.query or " ".join(title.split()[:6])
    steps.append({"step": "api.before", "doc": a.doc,
                  "tax": (before.get("tax") or {}).get("topic"), "title": title[:50]})
    if not title:
        print("拿不到标题，无法在列表里定位")
        return 1

    def _move_via_ui(page, doc_id: str, target: str) -> dict:
        """在 UI 上完成一次"选方向 + 保存分类"，返回 {toast, new_doc, ok}。"""
        page.goto(BASE + "/#papers", wait_until="domcontentloaded", timeout=45000)
        try:
            page.reload(wait_until="domcontentloaded", timeout=45000)   # hash-only 跳转不重载
        except Exception:
            pass
        page.wait_for_selector("#p-q", timeout=45000)
        page.fill("#p-q", query)
        page.wait_for_selector("#p-list .card", timeout=45000)
        time.sleep(0.6)                       # 防抖 320ms + 渲染
        # 找到包含目标标题的卡片的"详情"按钮
        clicked = page.evaluate("""(q) => {
            const cards = [...document.querySelectorAll('#p-list .card')];
            const hit = cards.find(c => (c.textContent || '').toLowerCase()
                                        .includes(q.toLowerCase()));
            if (!hit) return false;
            const b = hit.querySelector("[data-act='detail']");
            if (!b) return false;
            b.click();
            return true;
        }""", query)
        if not clicked:
            return {"ok": False, "error": f"列表里找不到含 {query!r} 的卡片"}
        page.wait_for_selector("#p-detail .dz-x", timeout=45000)
        # 把 taxonomy 注入页面上下文（方向 → 门类归属）
        page.evaluate("""(rows) => { window.__taxTopics = rows; }""", _tax_topics())
        # 门类 → 方向（两级选择器）
        disc = page.evaluate("""(slug) => {
            const sel = document.querySelector('#d-tax-disc');
            // 方向 → 门类 的归属由 `/api/v1/taxonomy` 给出；下拉的 option.value 是门类 slug
            const t = (window.__taxTopics || []).find(x => x.slug === slug);
            const want = t ? t.discipline : null;
            const opt = [...sel.options].find(o => o.value && (want ? o.value === want : true)
                                                       && o.value === want);
            const fallback = opt || [...sel.options].find(o => o.value === slug.split('.')[0]);
            if (!fallback) return null;
            sel.value = fallback.value;
            sel.dispatchEvent(new Event('change', {bubbles: true}));
            return fallback.value;
        }""", target)
        if not disc:
            return {"ok": False, "error": f"门类下拉里没有覆盖 {target} 的选项"}
        time.sleep(0.3)
        ok_opt = page.evaluate("""(slug) => {
            const sel = document.querySelector('#d-tax');
            const has = [...sel.options].some(o => o.value === slug);
            if (has) { sel.value = slug; }
            return has;
        }""", target)
        if not ok_opt:
            return {"ok": False, "error": f"方向下拉里没有 {target}"}
        page.click("#d-tax-save")
        toast = None
        for _ in range(24):                    # 最多等 ~6s，抓第一次出现的那条
            t = page.evaluate("() => { const e = document.querySelector('#toast');"
                              " return e ? {text: (e.textContent || '').trim(),"
                              " on: e.classList.contains('on')} : null; }")
            if t and t.get("text"):
                toast = t
                break
            time.sleep(0.25)
        return {"ok": True, "disc": disc, "toast": toast}

    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            ctx = browser.new_context(viewport={"width": 1500, "height": 1000})
            page = ctx.new_page()
            errs: list[str] = []
            page.on("console", lambda m: errs.append(m.text) if m.type == "error" else None)
            page.on("pageerror", lambda e: errs.append(f"pageerror: {e}"))

            # ① 正向迁移
            r1 = _move_via_ui(page, a.doc, a.to)
            steps.append({"step": "ui.move", "to": a.to, **r1})
            if not r1.get("ok"):
                fails.append(f"UI 迁移失败：{r1.get('error')}")
            else:
                t1 = (r1.get("toast") or {}).get("text") or ""
                if "已迁到" not in t1:
                    fails.append(f"迁移后没有成功提示（toast={t1[:60]!r}）")
                new_id = f"{a.to}/{a.doc.split('/', 1)[1]}"
                p1 = _wait_tax(new_id, a.to)
                if not p1:
                    fails.append("新 doc_id 打不开（20s 内没有就绪）")
                if p1:
                    steps.append({"step": "api.after_move", "doc": new_id,
                                  "tax": (p1.get("tax") or {}).get("topic"),
                                  "has_pdf": p1.get("has_pdf")})
                    if (p1.get("tax") or {}).get("topic") != a.to:
                        fails.append(f"迁移后 doc_tax.topic={((p1.get('tax') or {}).get('topic'))}，应为 {a.to}")
                    if not p1.get("has_pdf"):
                        fails.append("迁移后 has_pdf 为 False（pdf_path 指不到文件）")
                # 阅读器：直接打开新 doc_id
                page.goto(BASE + "/#read/" + urllib.parse.quote(new_id, safe="/"), wait_until="domcontentloaded",
                          timeout=45000)
                time.sleep(1.2)
                reader_ok = page.evaluate("() => !!document.querySelector('#r-body, #reader, .reader')")
                steps.append({"step": "reader.open", "doc": new_id, "ok": reader_ok})
                if not reader_ok:
                    fails.append("迁移后阅读器打不开（找不到阅读区）")

                # ② 迁回（幂等，恢复库的原状）
                if a.back:
                    r2 = _move_via_ui(page, new_id, a.back)
                    steps.append({"step": "ui.move_back", "to": a.back, **r2})
                    back_id = f"{a.back}/{a.doc.split('/', 1)[1]}"
                    try:
                        p2 = _wait_tax(back_id, a.back)
                        steps.append({"step": "api.after_back", "doc": back_id,
                                      "tax": (p2.get("tax") or {}).get("topic"),
                                      "has_pdf": p2.get("has_pdf")})
                        if (p2.get("tax") or {}).get("topic") != a.back:
                            fails.append("迁回后 doc_tax 不对")
                        if not p2.get("has_pdf"):
                            fails.append("迁回后 has_pdf 为 False")
                    except Exception as e:                        # noqa: BLE001
                        fails.append(f"迁回后打不开：{type(e).__name__}: {e}")
            if errs:
                fails.append(f"控制台 {len(errs)} 条报错：{errs[:2]}")
            browser.close()
    except Exception as e:                                        # noqa: BLE001
        fails.append(f"浏览器流程异常：{type(e).__name__}: {e}")

    print(json.dumps({"pass": not fails, "steps": steps, "failures": fails},
                     ensure_ascii=False, indent=1))
    return 0 if not fails else 1


if __name__ == "__main__":
    raise SystemExit(main())
