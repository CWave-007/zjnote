"""R53 工具自检：契约对比、视觉 diff、真实视口浏览器台（缺环境则显式 skip）。"""
from __future__ import annotations
import json, subprocess, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_contract_compare_detects_and_passes(tmp_path):
    sys.path.insert(0, str(ROOT / "scripts"))
    import r53_contract as C
    a = {"papers": {"ids": ["a", "b"], "probes": ["__x"], "reqs": ["/api/v1/papers"],
                    "attrs": {"data-view": ["papers"]}, "geom": {"#topbar": [0, 0, 10, 10]}}}
    b = json.loads(json.dumps(a))
    p1 = tmp_path / "a.json"; p2 = tmp_path / "b.json"; p3 = tmp_path / "c.json"
    p1.write_text(json.dumps(a), encoding="utf-8")
    p2.write_text(json.dumps(b), encoding="utf-8")
    assert C.cmp(str(p1), str(p2)) == 0
    b["papers"]["ids"].append("new")
    p3.write_text(json.dumps(b), encoding="utf-8")
    assert C.cmp(str(p1), str(p3)) == 1


def test_visual_diff_same_and_changed(tmp_path):
    from PIL import Image
    sys.path.insert(0, str(ROOT / "scripts"))
    import r53_visual_diff as D
    p = tmp_path / "a.png"; q = tmp_path / "b.png"
    im = Image.new("RGB", (20, 20), "white"); im.save(p); im.save(q)
    r = D.diff(str(p), str(q), {})
    assert r["ok"] and r["pairs"][0]["ratio"] == 0
    Image.new("RGB", (20, 20), "black").save(q)
    assert D.diff(str(p), str(q), {})["ok"] is False
    assert D.diff(str(p), str(q), {"default": 1.0})["ok"] is True


def test_browser_true_viewport_or_skip():
    sys.path.insert(0, str(ROOT / "scripts"))
    # 没有本地服务时 Playwright 的 goto 会抛 PlaywrightError（不是 RuntimeError），
    # 旧实现只接 RuntimeError -> 无服务环境把"工具自检"误报成红。先显式探活，缺环境 skip。
    import urllib.request
    try:
        urllib.request.urlopen("http://127.0.0.1:8788/api/v1/health", timeout=2).read(1)
    except Exception as e:                                     # noqa: BLE001
        import pytest
        pytest.skip(f"本地服务未运行：{type(e).__name__}")
    try:
        from r53_browser import Browser
        with Browser() as b:
            b.viewport(390, 844)
            b.goto("papers", 600)
            assert b.page.evaluate("innerWidth") == 390
    except RuntimeError as e:
        import pytest
        pytest.skip(str(e))
