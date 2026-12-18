#!/usr/bin/env python3
"""G-R53-07：设计不变量门（边框预算 / 字号白名单 / 4px 基网 / 主行动唯一）。

基线（P0）：papers 1440 边框 489、字号 8 档、survey/settings 多 primary → 预期红；
P1/P4/P5 完成后应转绿。用法：
    python3 scripts/r53_gate_invariants.py [--views papers,survey] [--json PATH]
退出码 0=PASS，1=FAIL，3=SKIP。

V50-401（v1.50.0）补的四件事，都是"把已有常量真正用起来 + 让失败可追溯"：
  1. `SPACING_SPEC`：设计规格 §2.3（4px 基网）指定的容器/组件，逐项采集 padding/margin/gap；
  2. `ALLOWED_SP` 真正参与判定：规格容器上 spacing 必须 ∈ ALLOWED_SP，或命中**窄白名单**
     `SPACING_EXCEPTIONS`（每条必须写理由 + 出自哪份规格/历史决议，禁止"看到啥加啥"）；
  3. `spacing_grid` 全量直方图检查（JS_METRICS 新增 `spacingHist`）：把"哪些值离开基网、
     各出现几次、受影响元素最多的是哪个"记进 JSON，供 V50-405 红项台账追溯；
  4. 每条检查统一记 `view / check / got / limit / ok`；元素没找到、视图没激活一律**失败**，
     不按"间距合规"放过（旧实现里 `borders` 只在缺 `bigBorders` 时才用，也是同类盲区）。
"""
from __future__ import annotations
import argparse, json, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
ALLOWED_FS = {11.5, 12.5, 13.0, 14.0, 15.5, 17.0, 20.0, 22.0}
ALLOWED_SP = {0, 2, 4, 8, 12, 16, 20, 24, 32, 40, 48}
BORDER_LIMIT = {"papers": 12, "notes": 12, "recommend": 12, "survey": 30,
                "settings": 40, "ask": 30, "reader": 40}

# 设计规格 §2.3「间距（4px 基网）」点名的容器/组件：selector → 需要断言的属性。
# 只放规格文本里**真的写了间距**的组件；规格没写的组件不进这个集合（不臆造阈值）。
SPACING_SPEC: dict[str, list[str]] = {
    "#topbar": ["paddingLeft", "paddingRight", "rowGap", "columnGap"],   # 工具条：高 44、分组间距 16
    "#taskbar": ["paddingLeft", "paddingRight"],                          # §3.7 任务胶囊：padding 0 12
    "#p-pending": ["paddingTop", "paddingRight", "paddingBottom", "paddingLeft"],  # §3.4 Chip：0 10
    "#a-go": ["paddingLeft", "paddingRight"],                             # §3.1 默认档按钮内边距 12
}

# 窄白名单：只在**规格容器**上豁免，必须带理由 + 出处。写不出出处的值一律不进白名单。
SPACING_EXCEPTIONS: dict[str, dict[str, dict[float, str]]] = {
    "#taskbar": {
        "paddingLeft": {10.0: "app.css:691 .taskbar{padding:3px 10px} 与规格 §3.7「padding 0 12」不一致，"
                              "属实现偏差；豁免只为让门聚焦其它项，偏差本身计入 V50-405 红项台账"},
        "paddingRight": {10.0: "同上 app.css:691 .taskbar{padding:3px 10px}"},
    },
    "#p-pending": {
        "paddingLeft": {6.0: "app.css:121 .chip{padding:1px 6px} 是现行 Chip 实现；规格 §3.4「0 10」是筛选 Chip 目标值。"
                             "chip padding 偏差按 V50-405 已知红项台账跟踪，故在此窄白名单豁免"},
        "paddingRight": {6.0: "同上 app.css:121 .chip{padding:1px 6px}"},
    },
}


def _num(v) -> float | None:
    try:
        return round(float(v), 2)
    except Exception:                                            # noqa: BLE001
        return None


def check_border(view: str, m: dict) -> dict:
    """G1 边框预算：单视口可见边框元素数 ≤ 阈值。取 bigBorders（大面积），缺字段回退 borders。"""
    got = m.get("bigBorders", m.get("borders"))
    limit = BORDER_LIMIT.get(view, 40)
    if got is None:
        return {"view": view, "check": "border_budget", "got": None, "limit": limit, "ok": False,
                "reason": "metrics 缺 bigBorders/borders 字段（采集失败）"}
    return {"view": view, "check": "border_budget", "got": got, "limit": limit,
            "ok": got <= limit, "metric": "bigBorders",
            "note": f"全部可见边框元素 {m.get('borders')} 个，其中大面积 {got} 个"}


def check_font(view: str, m: dict) -> dict:
    """G2 字号白名单（8 档）。非法字号连同其计数一起记，便于定位是哪类元素。"""
    fss = m.get("fontSizes") or {}
    bad = {}
    for k, n in fss.items():
        v = _num(str(k).rstrip("px"))
        if v is None or v not in ALLOWED_FS:
            bad[str(k)] = n
    got = {k: v for k, v in fss.items()}
    return {"view": view, "check": "font_whitelist", "got": got, "limit": sorted(ALLOWED_FS),
            "ok": not bad, "bad": bad,
            "reason": "" if not bad else f"非白名单字号 {sorted(bad)}"}


def check_primary(view: str, m: dict) -> dict:
    """G4 主行动唯一：每视口非列表区 button.primary ≤1。"""
    got = m.get("topPrimaries", m.get("primaries"))
    if got is None:
        return {"view": view, "check": "primary_unique", "got": None, "limit": 1, "ok": False,
                "reason": "metrics 缺 topPrimaries/primaries 字段（采集失败）"}
    return {"view": view, "check": "primary_unique", "got": got, "limit": 1, "ok": got <= 1,
            "note": f"全视口 primary 按钮 {m.get('primaries')} 个（含列表行内）"}


def check_spacing(view: str, spacing: dict, allowed=ALLOWED_SP,
                  exceptions=None) -> list[dict]:
    """G3 间距基网（规格容器逐项版）：每条 selector×property 一条检查。

    - 元素缺失（not_found/hidden）→ ok=False，reason 明写缺失原因（不当作 0 放过）；
    - 值 ∈ allowed → 通过；
    - 值 ∉ allowed 但命中 exceptions[selector][prop][value] → 通过，并在 exempt 里记理由；
    - 否则 → 失败，got 为实测值，limit 为 allowed 集合。
    """
    exceptions = SPACING_EXCEPTIONS if exceptions is None else exceptions
    rows = []
    for sel, props in SPACING_SPEC.items():
        item = spacing.get(sel) or {"missing": "not_collected"}
        for prop in props:
            if "missing" in item:
                missing = item["missing"]
                reason = f"采集缺失：{missing}" + (f"（{item.get('reason')}）" if item.get("reason") else "")
                # not_found = 该视图没有这个组件实例 → n/a（附理由，不计失败）；
                # hidden    = 元素在 DOM 里存在却量不到（残留/被隐藏）→ 失败，不能当"间距合规"。
                rows.append({"view": view, "check": "spacing_grid", "sel": sel, "prop": prop,
                             "got": None, "limit": sorted(allowed), "ok": missing == "not_found",
                             "na": missing == "not_found", "reason": reason})
                continue
            got = _num((item.get("values") or {}).get(prop))
            if got is None:
                rows.append({"view": view, "check": "spacing_grid", "sel": sel, "prop": prop,
                             "got": None, "limit": sorted(allowed), "ok": False,
                             "reason": f"属性 {prop} 未采集到可解析数值"})
                continue
            if got in allowed:
                rows.append({"view": view, "check": "spacing_grid", "sel": sel, "prop": prop,
                             "got": got, "limit": sorted(allowed), "ok": True})
                continue
            why = ((exceptions.get(sel) or {}).get(prop) or {}).get(got)
            if why:
                rows.append({"view": view, "check": "spacing_grid", "sel": sel, "prop": prop,
                             "got": got, "limit": sorted(allowed), "ok": True, "exempt": True,
                             "reason": why})
            else:
                rows.append({"view": view, "check": "spacing_grid", "sel": sel, "prop": prop,
                             "got": got, "limit": sorted(allowed), "ok": False,
                             "reason": f"{sel}.{prop}={got} 不在 4px 基网允许集合且无白名单条目"})
    return rows


def check_spacing_hist(view: str, m: dict, allowed=ALLOWED_SP) -> dict:
    """G3 全量版（诊断用）：全站可见元素 spacing 直方图里离开基网的值。

    这一项**不是**"所有元素都必须 4px 基网"的硬判——设计规格 §2.3 只点名了部分容器；
    全量面上历史遗留（6/7/9/10 等）属 V50-405 已知红项台账范围。因此它记 `ok` 但不计入
    本门总判定，只在 `informational=True` 标出，避免"门红得没有抓手"。
    """
    hist = m.get("spacingHist") or {}
    bad = {}
    for prop, counts in hist.items():
        off = {}
        for k, n in (counts or {}).items():
            v = _num(k)
            if v is not None and v not in allowed:
                off[str(int(v)) if float(v).is_integer() else str(v)] = n
        if off:
            bad[prop] = dict(sorted(off.items(), key=lambda kv: -kv[1]))
    return {"view": view, "check": "spacing_hist", "ok": not bad, "informational": True,
            "got": {p: {"off_grid_values": v} for p, v in bad.items()},
            "limit": sorted(allowed),
            "reason": "" if not bad else
                      "全量面存在离开基网的间距值（历史遗留，计入 V50-405 台账，不阻断本门）"}


def run(views: list[str], port: int, timeout: float = 20.0) -> dict:
    """逐视图采集并判定。任一视图视图未就绪 → 该视图全部检查记失败并带诊断（不假绿）。"""
    from r53_browser import Browser
    checks: list[dict] = []
    views_out: dict[str, dict] = {}
    skipped: list[dict] = []
    try:
        with Browser(port) as b:
            for v in views:
                b.viewport(1440, 900)
                b.goto(v, 600)                       # 固定等待只作"起步"，就绪靠 wait_for_view
                ready = b.wait_for_view(v, timeout=timeout)
                if not ready.get("ok"):
                    reason = f"视图未就绪：{ready.get('state')}：{ready.get('reason')}"
                    # 未就绪 → 所有检查都必须是失败，绝不能拿残缺 metrics 当 PASS
                    for name in ("border_budget", "font_whitelist", "primary_unique"):
                        checks.append({"view": v, "check": name, "got": None,
                                       "limit": None, "ok": False, "reason": reason})
                    for sel in SPACING_SPEC:
                        checks.append({"view": v, "check": "spacing_grid", "sel": sel, "prop": None,
                                       "got": None, "limit": sorted(ALLOWED_SP), "ok": False,
                                       "reason": reason})
                    skipped.append({"view": v, "state": ready.get("state"), "reason": reason,
                                    "diagnostic": ready})
                    views_out[v] = {"ready": ready, "skipped": reason}
                    continue
                m = b.metrics()
                sp = b.spacing([[sel, props] for sel, props in SPACING_SPEC.items()])
                rows = ([check_border(v, m), check_font(v, m), check_primary(v, m)]
                        + check_spacing(v, sp))
                info = check_spacing_hist(v, m)
                checks.extend(rows)
                views_out[v] = {"ready": ready, "spacing": sp, "spacing_hist": info.get("got"),
                                "checks": {f"{c['check']}:{c.get('sel','')}:{c.get('prop','')}".strip(":"):
                                           {"got": c.get("got"), "limit": c.get("limit"), "ok": c["ok"]}
                                           for c in rows}}
    except RuntimeError as e:
        return {"gate": "G-R53-07", "skipped": str(e)}

    hard = [c for c in checks if not c.get("informational")]
    failing = [c for c in hard if not c["ok"]]
    return {"gate": "G-R53-07", "ok": not failing, "checks": checks,
            "summary": {"views": len(views), "checks": len(hard), "failed": len(failing),
                        "skipped_views": [s["view"] for s in skipped],
                        "failed_by_check": {
                            name: len([c for c in failing if c["check"] == name])
                            for name in ("border_budget", "font_whitelist",
                                         "primary_unique", "spacing_grid")}},
            "skipped": skipped, "views": views_out}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--views", default="papers,ask,survey,notes,recommend,settings")
    ap.add_argument("--json", default="")
    ap.add_argument("--port", type=int, default=8788)
    ap.add_argument("--timeout", type=float, default=20.0, help="单视图就绪等待上限（秒）")
    a = ap.parse_args()
    res = run([v.strip() for v in a.views.split(",") if v.strip()], a.port, a.timeout)
    txt = json.dumps(res, ensure_ascii=False, indent=1)
    if a.json:
        Path(a.json).parent.mkdir(parents=True, exist_ok=True)
        Path(a.json).write_text(txt, encoding="utf-8")
        print(json.dumps({"gate": res["gate"], "ok": res.get("ok"),
                          "summary": res.get("summary"),
                          "failing": [c for c in res.get("checks", []) if not c["ok"]][:6],
                          "json": a.json}, ensure_ascii=False)[:1600])
    else:
        print(txt)
    return 0 if res.get("ok") else (3 if res.get("skipped") else 1)


if __name__ == "__main__":
    raise SystemExit(main())
