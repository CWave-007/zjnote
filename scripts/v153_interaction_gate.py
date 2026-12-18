#!/usr/bin/env python3
"""v1.53.0 交互门：任务弹层“返回列表”状态机 + 关闭/重开/Esc/报告返回/操作后返回。

用 Playwright 真浏览器 + 路由 mock 的 jobs API（不依赖真实任务/不写库）：
  · 打开任务条 → 列表 → 点详情 →「返回列表」必须回到列表（旧根因：detail 设了但 sig 未清，
    返回时 pollTasks 因 sig 未变跳过重绘，详情 DOM 残留）；
  · 报告 → 返回列表；
  · 外部点击关闭 → 重开必须是列表（不能残留旧详情）；
  · Esc 关闭；
  · 详情中 ack → 回列表；撤销确认后 → 回列表（dialog 自动接受）。
用法：python3 scripts/v153_interaction_gate.py --port 18901 [--out .work/v153/interaction.json]
"""
from __future__ import annotations
import argparse, json, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from r53_browser import Browser

RUN = {"job_id": "j-run", "name": "demo", "name_zh": "演示任务", "status": "running",
       "progress_done": 1, "progress_total": 3, "progress_msg": "处理中",
       "started_at": "2026-12-15T10:00:00", "progress_unit": "页"}
DONE = {"job_id": "j-done", "name": "demo_done", "name_zh": "已完成任务", "status": "done",
        "progress_done": 3, "progress_total": 3, "progress_msg": "完成",
        "started_at": "2026-12-15T09:00:00", "finished_at": "2026-12-15T09:01:00",
        "progress_unit": "页", "result": {"docs": 1, "pages": 3}}
FAIL = {"job_id": "j-fail", "name": "demo_fail", "name_zh": "失败任务", "status": "error",
        "progress_done": 1, "progress_total": 3, "progress_msg": "出错", "error": "boom",
        "started_at": "2026-12-15T08:00:00", "finished_at": "2026-12-15T08:01:00"}

def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=18901)
    ap.add_argument("--out", default=str(ROOT / ".work/v153/interaction.json"))
    a = ap.parse_args(argv)
    res = {"ok": False, "checks": {}}
    with Browser(port=a.port) as b:
        pg = b.page; pg.set_viewport_size({"width": 1440, "height": 1000})
        pg.on("dialog", lambda d: d.accept())
        jobs = [RUN, DONE, FAIL]
        pg.route("**/api/v1/jobs", lambda r: r.fulfill(status=200, content_type="application/json", body=json.dumps({"jobs": jobs})))
        pg.route("**/api/v1/jobs/j-*", lambda r: r.fulfill(status=200, content_type="application/json",
                 body=json.dumps(next(j for j in jobs if j["job_id"] in r.request.url))))
        pg.route("**/api/v1/jobs/j-*/ack", lambda r: r.fulfill(status=200, content_type="application/json", body='{"ok":true}'))
        pg.route("**/api/v1/jobs/j-*/cancel", lambda r: r.fulfill(status=200, content_type="application/json", body='{"ok":true,"queued":false}'))
        pg.goto(f"http://127.0.0.1:{a.port}/#papers", wait_until="domcontentloaded")
        pg.wait_for_timeout(2500)
        def rows(): return pg.locator("#taskpop .jb[data-j]").count()
        def detail(): return "td-sec" in pg.locator("#taskpop").inner_html()
        def hidden(): return pg.locator("#taskpop").get_attribute("hidden") is not None
        pg.locator("#taskbar").click(); pg.wait_for_timeout(700)
        res["checks"]["list_open"] = rows() >= 3
        pg.locator('#taskpop .jb[data-j="j-run"]').first.click(); pg.wait_for_timeout(900)
        res["checks"]["detail_open"] = detail()
        pg.locator('#taskpop [data-act="back"]').first.click(); pg.wait_for_timeout(700)
        res["checks"]["back_to_list"] = rows() >= 3 and not detail()
        pg.locator('#taskpop .jb[data-j="j-done"]').first.click(); pg.wait_for_timeout(900)
        res["checks"]["report_open"] = "返回列表" in pg.locator("#taskpop").inner_text()
        pg.locator('#taskpop [data-act="back"]').first.click(); pg.wait_for_timeout(700)
        res["checks"]["report_back"] = rows() >= 3 and not detail()
        # 外部关闭 → 重开
        pg.locator('#taskpop .jb[data-j="j-run"]').first.click(); pg.wait_for_timeout(700)
        pg.mouse.click(20, 400); pg.wait_for_timeout(300)
        res["checks"]["outside_hide"] = hidden()
        pg.locator("#taskbar").click(); pg.wait_for_timeout(700)
        res["checks"]["reopen_list"] = rows() >= 3 and not detail()
        # Esc
        pg.locator('#taskpop .jb[data-j="j-run"]').first.click(); pg.wait_for_timeout(700)
        pg.keyboard.press("Escape"); pg.wait_for_timeout(300)
        res["checks"]["esc_hide"] = hidden()
        # ack → 回列表
        pg.locator("#taskbar").click(); pg.wait_for_timeout(600)
        pg.locator('#taskpop .jb[data-j="j-fail"]').first.click(); pg.wait_for_timeout(800)
        ack = pg.locator('#taskpop [data-act="ack"]')
        if ack.count():
            ack.first.click(); pg.wait_for_timeout(900)
            res["checks"]["ack_back"] = rows() >= 3 and not detail()
        else:
            res["checks"]["ack_back"] = False
        # cancel → 回列表（dialog 自动接受）
        pg.locator('#taskpop .jb[data-j="j-run"]').first.click(); pg.wait_for_timeout(700)
        can = pg.locator('#taskpop [data-act="cancel"]')
        if can.count():
            can.first.click(); pg.wait_for_timeout(1600)
            res["checks"]["cancel_back"] = rows() >= 3 and not detail()
        else:
            res["checks"]["cancel_back"] = False
        res["console_errors"] = list(b.console_errors)
        res["ok"] = all(res["checks"].values()) and not b.console_errors
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(res, ensure_ascii=False, indent=1))
    return 0 if res["ok"] else 2

if __name__ == "__main__":
    raise SystemExit(main())
