"""V50-401/402/403：R53 验收工具盲区修复的单元测试（纯离线，不需要浏览器/服务）。

覆盖三层：
  1. **纯逻辑**（始终运行）：invariants 的 spacing/字体/边框/主行动判定，contract 的几何签名；
  2. **脚本契约**（始终运行）：`node`/`python` 之外的静态检查——脚本无不可达代码、CLI `--help` 可用；
  3. **真实浏览器**（服务 + Playwright 都可用才跑，否则显式 SKIP 并写原因）：
     注入越界元素门变红、移除后恢复；未就绪视图给可诊断失败而不是假绿。

约定：SKIP 必须在 reason 里写清"缺什么"，禁止把环境缺失伪装成 PASS。
"""
from __future__ import annotations

import json
import subprocess
import sys
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

import r53_gate_contract as GC          # noqa: E402
import r53_gate_invariants as GI        # noqa: E402

BASE = ROOT / "tests" / "golden" / "r53" / "contract-baseline.json"


# ---------------------------------------------------------------------------
# 环境探针（SKIP 用；只在真跑浏览器时才 import playwright）
# ---------------------------------------------------------------------------

def _service_up(port: int = 8788) -> tuple[bool, str]:
    try:
        urllib.request.urlopen(f"http://127.0.0.1:{port}/api/v1/health", timeout=2).read(1)
        return True, ""
    except Exception as e:                                       # noqa: BLE001
        return False, f"本地服务未运行（127.0.0.1:{port}）：{type(e).__name__}"


def _browser_up() -> tuple[bool, str]:
    try:
        import r53_browser as B
    except Exception as e:                                       # noqa: BLE001
        return False, f"r53_browser 导入失败：{e}"
    try:
        with B.Browser(8788) as b:                               # 真起一次浏览器
            b.page.goto("about:blank")
        return True, ""
    except RuntimeError as e:
        return False, str(e)                                     # BROWSER_SKIPPED: …
    except Exception as e:                                       # noqa: BLE001
        return False, f"浏览器启动失败：{type(e).__name__}: {e}"


def _require_browser():
    ok, why = _service_up()
    if not ok:
        pytest.skip(f"SKIP：{why}")
    ok, why = _browser_up()
    if not ok:
        pytest.skip(f"SKIP：{why}")


# ---------------------------------------------------------------------------
# V50-401 · invariants：四类检查各一个通过例 + 一个失败例
# ---------------------------------------------------------------------------

def _metrics(big_borders=1, borders=5, font_sizes=None, top_primaries=1, primaries=1,
             spacing_hist=None):
    fs = {"14px": 30, "12.5px": 8, "15.5px": 2} if font_sizes is None else font_sizes
    return {"borders": borders, "bigBorders": big_borders, "fontSizes": fs,
            "primaries": primaries, "topPrimaries": top_primaries,
            "spacingHist": spacing_hist if spacing_hist is not None
            else {"paddingTop": {"0": 10, "16": 3}, "rowGap": {"8": 4}}}


def test_border_pass_and_fail():
    assert GI.check_border("papers", _metrics(big_borders=3))["ok"] is True
    bad = GI.check_border("papers", _metrics(big_borders=99))
    assert bad["ok"] is False and bad["got"] == 99 and bad["limit"] == GI.BORDER_LIMIT["papers"]
    # 采集失败（字段缺失）必须是失败，不能当 0 放过
    miss = GI.check_border("papers", {})
    assert miss["ok"] is False and miss["got"] is None and "字段" in miss["reason"]


def test_font_whitelist_pass_and_fail():
    assert GI.check_font("papers", _metrics(font_sizes={"14px": 3, "11.5px": 1}))["ok"] is True
    bad = GI.check_font("papers", _metrics(font_sizes={"14px": 3, "12px": 2}))
    assert bad["ok"] is False and bad["bad"] == {"12px": 2}
    # 12px 是设置页 tox-in 输入框的真实偏差（web/js/settings.js:325），白名单里确实没有
    assert 12.0 not in GI.ALLOWED_FS


def test_primary_unique_pass_and_fail():
    assert GI.check_primary("survey", _metrics(top_primaries=1))["ok"] is True
    bad = GI.check_primary("survey", _metrics(top_primaries=2))
    assert bad["ok"] is False and bad["got"] == 2 and bad["limit"] == 1


def _spacing(overrides=None):
    """按 SPACING_SPEC 造一份全合规采集结果，overrides 里按 (sel, prop) 覆盖。"""
    out = {}
    for sel, props in GI.SPACING_SPEC.items():
        vals = {p: 16 for p in props}
        vals.update({p: 0 for p in props if p in ("paddingTop", "paddingBottom")})
        for (s, p), v in (overrides or {}).items():
            if s == sel:
                vals[p] = v
        out[sel] = {"display": "flex" if "Rap" in "".join(props) else "block", "values": vals}
    return out


def test_spacing_grid_pass_and_fail():
    ok_rows = GI.check_spacing("papers", _spacing())
    assert ok_rows and all(r["ok"] for r in ok_rows), [r for r in ok_rows if not r["ok"]]
    # 16 在基网里（0,2,4,8,12,16,20,24,32,40,48）
    assert GI.check_spacing("papers", _spacing({("#topbar", "rowGap"): 16}))[0]["got"] == 16

    bad_rows = GI.check_spacing("papers", _spacing({("#topbar", "rowGap"): 7}))
    fails = [r for r in bad_rows if not r["ok"]]
    assert len(fails) == 1 and fails[0]["sel"] == "#topbar" and fails[0]["got"] == 7
    assert fails[0]["limit"] == sorted(GI.ALLOWED_SP)
    assert "基网" in fails[0]["reason"]


def test_spacing_whitelist_requires_reason_and_is_narrow():
    # #taskbar padding 10 有白名单条目（理由非空）→ 通过且标 exempt
    rows = GI.check_spacing("papers", _spacing({("#taskbar", "paddingLeft"): 10}))
    row = next(r for r in rows if r["sel"] == "#taskbar" and r["prop"] == "paddingLeft")
    assert row["ok"] is True and row.get("exempt") is True and row["reason"].strip()
    # 未列入白名单的任意值一律失败——白名单不是"看到啥加啥"
    rows = GI.check_spacing("papers", _spacing({("#taskbar", "paddingLeft"): 13}))
    row = next(r for r in rows if r["sel"] == "#taskbar" and r["prop"] == "paddingLeft")
    assert row["ok"] is False
    # 每条白名单都必须有非空理由（防止空条目悄悄放过）
    for sel, props in GI.SPACING_EXCEPTIONS.items():
        assert sel in GI.SPACING_SPEC, f"白名单选择器 {sel} 不在规格集合里"
        for prop, vals in props.items():
            assert prop in GI.SPACING_SPEC[sel], f"{sel}.{prop} 不在被断言的属性里"
            for v, why in vals.items():
                assert isinstance(why, str) and len(why.strip()) >= 6, f"{sel}.{prop}={v} 缺理由"


def test_spacing_missing_element_is_failure_not_zero():
    sp = _spacing()
    sp["#taskbar"] = {"missing": "hidden", "reason": "元素存在但不可见"}
    rows = GI.check_spacing("papers", sp)
    fails = [r for r in rows if not r["ok"]]
    assert fails and all(r["sel"] == "#taskbar" for r in fails)
    assert all("采集缺失" in r["reason"] for r in fails)
    # not_found = 该视图没有这个组件 → n/a，不计失败（但必须有理由）
    sp2 = _spacing()
    sp2["#taskbar"] = {"missing": "not_found", "reason": "本视图无此组件"}
    na = [r for r in GI.check_spacing("papers", sp2) if r["sel"] == "#taskbar"]
    assert na and all(r["ok"] and r.get("na") and r["reason"] for r in na)


def test_spacing_hist_is_informational_only():
    good = GI.check_spacing_hist("papers", _metrics(spacing_hist={"paddingTop": {"0": 3, "16": 2}}))
    assert good["ok"] is True and good["informational"] is True
    off = GI.check_spacing_hist("papers", _metrics(spacing_hist={"paddingTop": {"7": 9, "0": 3}}))
    assert off["ok"] is False and off["informational"] is True
    assert off["got"]["paddingTop"]["off_grid_values"] == {"7": 9}


def test_invariants_unready_view_never_green():
    """V50-402 联检：视图未就绪时 invariants 的每条检查都必须是失败并带诊断。"""
    ok, why = _service_up()
    if not ok:
        pytest.skip(f"SKIP：{why}")
    res = GI.run(["papers"], 8788, timeout=0.001)     # 超时设到极小 → 必然未就绪
    assert "skipped" in res or res.get("ok") is False
    assert res.get("skipped"), "超时 0.001s 仍报就绪，说明就绪判定没生效"


# ---------------------------------------------------------------------------
# V50-402 · wait_for_view 条件等待（真实浏览器）
# ---------------------------------------------------------------------------

def test_wait_for_view_ready_and_diagnostics():
    _require_browser()
    import r53_browser as B
    with B.Browser(8788) as b:
        b.viewport(390, 844)
        b.goto("papers", 300)
        r = b.wait_for_view("papers", timeout=15)
        assert r["ok"] is True and r["state"] == "ready", r
        assert set(r) >= {"view", "ok", "state", "polls", "elapsed_ms", "timeout_ms", "reason"}
        assert b.page.evaluate("innerWidth") == 390, "390 档视口未生效"
        # 不存在的视图：必须明确失败并说清原因（不是静默假绿）
        b.goto("no-such-view", 200)
        bad = b.wait_for_view("no-such-view", timeout=2)
        assert bad["ok"] is False and bad["state"] == "error"
        assert "不存在" in bad["reason"] or "未激活" in bad["reason"]


def test_overflow_gate_red_when_injected_then_green():
    """自证：注入越界元素 → 门变红；移除后恢复。"""
    _require_browser()
    import r53_gate_responsive as GR
    row = GR.check_width("papers", 390, 8788, timeout=15)
    assert row["ok"] is True, row["failures"]
    assert row["innerWidth"] == 390

    import r53_browser as B
    with B.Browser(8788, 390, 844) as b:
        b.viewport(390, 844)
        b.goto("papers", 300)
        assert b.wait_for_view("papers", timeout=15)["ok"] is True
        before = b.page.evaluate(GR.JS_OVERFLOW)
        assert before["rootOverflow"] is False and before["rootLevelCount"] == 0, before
        b.page.evaluate("""() => {
          const d = document.createElement('div');
          d.id = '__injected_overflow';
          d.style.cssText = 'position:fixed;left:0;top:0;width:1200px;height:8px;background:red';
          document.body.appendChild(d);
        }""")
        b.page.wait_for_timeout(150)
        after = b.page.evaluate(GR.JS_OVERFLOW)
        assert after["rootOverflow"] is True, "注入 1200px 宽元素后根级仍判定无溢出"
        assert after["rootLevelCount"] >= 1
        b.page.evaluate("() => document.getElementById('__injected_overflow')?.remove()")
        b.page.wait_for_timeout(150)
        restored = b.page.evaluate(GR.JS_OVERFLOW)
        assert restored["rootOverflow"] is False and restored["rootLevelCount"] == 0


def test_inner_scroll_counted_separately_from_root_overflow():
    """合法内层横向滚动：计入 innerScroll，不算根级溢出/元素越界。"""
    _require_browser()
    import r53_gate_responsive as GR
    import r53_browser as B
    with B.Browser(8788, 390, 844) as b:
        b.viewport(390, 844)
        b.goto("papers", 300)
        assert b.wait_for_view("papers", timeout=15)["ok"] is True
        b.page.evaluate("""() => {
          const box = document.createElement('div');
          box.id = '__inner_scroll';
          box.style.cssText = 'overflow-x:auto;width:200px';
          const inner = document.createElement('div');
          inner.style.cssText = 'width:600px;height:10px';
          box.appendChild(inner); document.body.appendChild(box);
        }""")
        b.page.wait_for_timeout(150)
        m = b.page.evaluate(GR.JS_OVERFLOW)
        assert m["rootOverflow"] is False, "内层滚动容器不应把根级顶出横向滚动条"
        assert m["rootLevelCount"] == 0, m["rootLevel"]
        assert m["innerScrollCount"] >= 1
        assert any(e["scroller"]["id"] == "__inner_scroll" for e in m["innerScroll"])
        b.page.evaluate("() => document.getElementById('__inner_scroll')?.remove()")


def test_inner_width_recorded_and_asserted():
    """每一档都记录真实 innerWidth，并断言它等于请求宽度（390 尤其：不许用裁图冒充窄屏）。"""
    _require_browser()
    import r53_gate_responsive as GR
    for w in (390, 391):
        row = GR.check_width("papers", w, 8788, timeout=15)
        assert row["innerWidth"] == w, f"请求 {w} 实测 {row['innerWidth']}：视口未生效"
        assert row["ok"] is True, row["failures"]
    assert GR.check_width("papers", 390, 8788, timeout=15)["width"] == 390


def test_width_mismatch_branch_is_reachable():
    """模拟"浏览器把 390 报成 500"（旧 Windows Chrome 裁图冒充窄屏）：必须判失败。

    直接替换 metrics 来源，不依赖真浏览器行为——这条保证失败分支本身是活的，
    不会因为"真浏览器总是忠实"而变成永远走不到的死代码。
    """
    import r53_gate_responsive as GR

    class _FakePage:
        def evaluate(self, js):
            return 500                     # 谎报内宽

    class _FakeBrowser:
        def __init__(self, *a, **k):
            self.page = _FakePage()

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def viewport(self, w, h):
            pass

        def goto(self, v, ms):
            pass

        def wait_for_view(self, v, timeout=20):
            return {"ok": True, "state": "ready", "reason": "ok"}

    orig = getattr(GR, "Browser", None)
    import r53_browser
    r53_browser.Browser = _FakeBrowser
    try:
        row = GR.check_width("papers", 390, 8788, timeout=1)
    finally:
        if orig is None:
            r53_browser.Browser = orig
        else:
            r53_browser.Browser = orig
    assert row["ok"] is False
    assert row["innerWidth"] == 500
    assert row["failures"][0]["kind"] == "inner_width_mismatch"
    assert row["failures"][0]["limit"] == 390


# ---------------------------------------------------------------------------
# V50-403 · contract 几何签名
# ---------------------------------------------------------------------------

def _box(**geom):
    base = {"#r-canvas": [14, 168, 300, 150], "#r-pagebox": [14, 168, 721, 150],
            "#r-overlay": [14, 168, 721, 150], "#r-textlayer": [14, 168, 721, 150],
            "#pane-pdf": [0, 154, 749, 746], "#pane-text": [755, 154, 685, 746],
            "#r-rail": [756, 197, 684, 687], "#r-figures": [756, 884, 684, 16],
            "#r-split": [749, 154, 6, 746], "#r-clip": [0, 154, 749, 746]}
    base.update(geom)
    return base


def test_geom_sig_matches_documented_policy():
    g = _box()
    assert GC.geom_sig("#r-canvas", g)["sig"] == [14, 168 - 154, 300, 150]
    assert GC.geom_sig("#pane-pdf", g)["sig"] == [0, 749]
    # 不可达分支已删除：普通容器永远只回 [x, w]，不会退化成 [x, w, h]
    assert len(GC.geom_sig("#pane-pdf", g)["sig"]) == 2


def test_geom_identical_and_container_y_h_tolerance():
    a = _box()
    assert GC.diff_geom("reader", a, json.loads(json.dumps(a))) == []
    # 工具条收敛：整页 y 一起上移（clip 与 inset 同步）→ 相对偏移不变 → 不算漂移
    b = {k: [v[0], v[1] - 8, v[2], v[3]] for k, v in a.items()}
    assert GC.diff_geom("reader", a, b) == []
    # 普通容器高度伸缩不锁 → 不算漂移
    c = dict(a, **{"#r-clip": [0, 154, 749, 700]})
    assert GC.diff_geom("reader", a, c) == []


def test_geom_inset_relative_y_change_is_drift():
    a = _box()
    b = dict(a, **{"#r-canvas": [14, 178, 300, 150]})       # inset 单独下移 10，clip 不动
    diffs = GC.diff_geom("reader", a, b)
    assert [d["kind"] for d in diffs] == ["geom_changed"] and diffs[0]["sel"] == "#r-canvas"
    assert diffs[0]["sig_before"] == [14, 14, 300, 150] and diffs[0]["sig_after"] == [14, 24, 300, 150]


@pytest.mark.parametrize("sel", ["#r-canvas", "#r-pagebox", "#pane-text", "#r-clip"])
def test_geom_x_w_h_change_is_drift(sel):
    a = _box()
    b = json.loads(json.dumps(a))
    b[sel][0] += 2                                  # x 变
    assert [d["kind"] for d in GC.diff_geom("reader", a, b)] == ["geom_changed"]
    b = json.loads(json.dumps(a))
    b[sel][2] -= 10                                 # w 变
    assert [d["kind"] for d in GC.diff_geom("reader", a, b)] == ["geom_changed"]
    if sel in GC.INSET_SELECTORS:
        b = json.loads(json.dumps(a))
        b[sel][3] += 10                             # h 变（inset 元素 h 硬锁）
        assert [d["kind"] for d in GC.diff_geom("reader", a, b)] == ["geom_changed"]


def test_geom_clip_missing_is_clear_failure():
    a = _box()
    b = json.loads(json.dumps(a))
    b["#r-clip"] = None
    diffs = GC.diff_geom("reader", a, b)
    kinds = {d["kind"] for d in diffs}
    assert "geom_clip_missing" in kinds, diffs
    assert any(d["sel"] == "#r-canvas" and "裁剪区" in d["reason"] for d in diffs)
    # 单测直接验签名函数：无 clip 时 inset 元素不再静默按普通容器算
    sig = GC.geom_sig("#r-canvas", b)
    assert sig["ok"] is False and sig["kind"] == "geom_clip_missing" and sig["reason"]


def test_geom_missing_field_is_failure():
    a = _box()
    b = json.loads(json.dumps(a))
    b["#r-canvas"] = [14, 168, None, 150]
    d = GC.diff_geom("reader", a, b)
    assert [x["kind"] for x in d] == ["geom_missing_field"]
    assert "不完整" in d[0]["reason"]


def test_geom_selector_added_and_removed():
    a = _box()
    b = json.loads(json.dumps(a))
    b.pop("#r-figures")
    b["#r-new-probe"] = [1, 2, 3, 4]
    diffs = {d["sel"]: d["kind"] for d in GC.diff_geom("reader", a, b)}
    assert diffs == {"#r-figures": "geom_sel_missing", "#r-new-probe": "geom_sel_missing"}


def test_contract_baseline_geometry_matches_policy():
    """真实基线几何应当能按新策略签名（不产生"缺 clip/缺字段"这类内部矛盾）。"""
    A = json.loads(BASE.read_text(encoding="utf-8"))
    reader = A["reader"]["geom"]
    for sel in GC.INSET_SELECTORS:
        sig = GC.geom_sig(sel, reader)
        assert sig["ok"] is True, sig
        assert len(sig["sig"]) == 4
    assert GC.geom_sig("#pane-text", reader)["sig"] == [755, 685]
    # 基线自身与自身比较必须零差异（门不会对着基线误报）
    assert GC.diff_all(A, A) == []


# ---------------------------------------------------------------------------
# 脚本自检（离线）：无不可达代码、CLI 可用
# ---------------------------------------------------------------------------

def test_no_unreachable_return_in_contract_gate():
    """旧缺陷：`_geom_sig` 里 `return [g[0], g[2]]` 后面还有一条永远执行不到的 return。"""
    src = (SCRIPTS / "r53_gate_contract.py").read_text(encoding="utf-8")
    assert "return [g[0], g[2], g[3]]" not in src
    assert "_geom_sig" not in src, "不可达的 _geom_sig 已被 geom_sig 取代"


@pytest.mark.parametrize("script", ["r53_gate_invariants.py", "r53_gate_responsive.py",
                                    "r53_gate_contract.py", "r53_browser.py"])
def test_scripts_compile_and_help(script):
    p = SCRIPTS / script
    assert subprocess.run([sys.executable, "-m", "py_compile", str(p)]).returncode == 0
    tc = subprocess.run([sys.executable, str(p), "--help"], capture_output=True, text=True)
    assert tc.returncode == 0, tc.stderr
    assert "usage" in tc.stdout.lower()
