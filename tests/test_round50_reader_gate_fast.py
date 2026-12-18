"""R50-B4-10：reader 门 `--fast` 有界模式（结构门全量、渲染/刷新有界）。

背景：9p 慢盘上 reader 门全量（11 页 LLM 刷新 + 16 页 Chrome）>40min，会 timeout 成假红。
`--fast` 只跳过 LLM 侧车刷新（翻译质量由 translate/gold 门用真 LLM 覆盖）并把渲染页数收敛到
1 页/篇；G1–G8 结构断言仍是全量——**不许**在 fast 模式下关闭任何结构检查。
"""
from __future__ import annotations

import inspect
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_fast_flag_is_wired_into_accept_gate():
    text = (ROOT / "zjnote" / "qa" / "accept.py").read_text(encoding="utf-8")
    assert 'qa", "reader", "--fast"' in text, "accept 的 reader 门必须走有界模式"


def test_fast_only_skips_llm_refresh_and_bounds_render():
    src = (ROOT / "zjnote" / "qa" / "reader_gate.py").read_text(encoding="utf-8")
    assert "skip_llm_refresh" in src
    assert "_SkipRefresh" in src
    # 结构门不允许被 fast 关掉：G1/G2/G3/G5/G7 的检查文本仍在同一函数里
    for kw in ("G1", "G2", "G3", "G5", "G7"):
        assert kw in src
    # 渲染有界：fast 下 samples/v12_pages 被截断
    assert "samples = samples[:1]" in src
    assert "v12_pages = [(_fix_doc(\"dc-network/2609.30914\"), 1)" in src


def test_fast_gate_runs_and_writes_json(tmp_path):
    """端到端：--fast 必须在有界时间内跑完并把结果写进 data/qa/reader-gate.json。

    没有服务/Chrome 时本用例跳过（不伪装通过）。
    """
    import os
    import pytest
    if os.environ.get("ZJNOTE_R50_E2E") != "1":
        pytest.skip("默认跳过：reader --fast 端到端会写真库 data/qa/reader-gate.json（由 lead 手工跑门，"
                    "设 ZJNOTE_R50_E2E=1 才在隔离库上重放）")
    env = dict(os.environ)
    env["PYTHONPATH"] = f"{ROOT}:{ROOT/'.pylibs'}"
    # 服务在跑且 Chrome 可用才跑（否则显式 skip）
    import urllib.request
    try:
        urllib.request.urlopen("http://127.0.0.1:8788/api/v1/health", timeout=2).read()
    except Exception:
        import pytest
        pytest.skip("服务未在 8788 运行（reader --fast 的渲染门需要服务；CI 里显式跳过）")
    from zjnote.qa import chromepath
    if not getattr(chromepath, "chrome_ok", lambda: False)():
        pytest.skip("本机无 Windows Chrome")
    r = subprocess.run([sys.executable, "-m", "zjnote", "qa", "reader", "--fast"],
                       cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=900)
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    out = json.loads((ROOT / "data" / "qa" / "reader-gate.json").read_text(encoding="utf-8"))
    assert out.get("pass") is True
    assert out.get("failures") == []
