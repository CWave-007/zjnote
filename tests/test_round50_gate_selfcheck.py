"""R50-B1-11（MC-12 H1–H4）：门禁自检加固的判定单测。

覆盖四条**假绿**根治，全部离线（/tmp 门 + tmp outdir，不碰真库、不跑真门）：

  H1 rc 与 pass 双校验：门输出 `{"pass": true, "}` 但进程 rc=1 → 必须判红并打印两者；
     逆向（`pass=false` 但 rc=0）同样 fail-closed 判红；
  H2 缓存键 = 版本 + 代码指纹 + 缓存规格：指纹不符 / 旧产物缺字段 → **必须重跑**，命中时打印复用原因；
  H3 需外部输入的门（G-PERF/G-BROWSER）：无服务/版本不符 → 显式 SKIP 并点名，不写成 pass；
  H4 G-BROWSER 启动前校验 `/api/v1/health.version == zjnote.__version__`；
  G-GATE-SELF 自检门：人造"rc=1+pass=true"门与"旧缓存 pass 门"断言 accept 判红，正常门判绿。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

import zjnote
from zjnote.qa import accept, browser

PY = sys.executable

_FAKE_GATE = r'''
import json, os, sys
with open(os.environ["ZJ_TEST_GATE_COUNTER"], "a", encoding="utf-8") as fh:
    fh.write("1")
mode = os.environ.get("ZJ_TEST_GATE_MODE", "ok")
if mode == "skip":
    print(json.dumps({"pass": True, "skipped": True, "reason": "人造 skip 门：需外部输入"}))
    sys.exit(0)
if mode == "pass-rc1":
    print(json.dumps({"pass": True}))
    sys.exit(1)
if mode == "fail-rc0":
    print(json.dumps({"pass": False}))
    sys.exit(0)
print(json.dumps({"pass": True}))
sys.exit(0)
'''


@pytest.fixture()
def quiet(monkeypatch):
    """隔离宿主副作用：不因负载/`.work` 回收/重试停等影响判定。"""
    from zjnote.qa import resource as qres
    from zjnote.qa import workgc

    monkeypatch.setattr(qres, "wait_for_room", lambda **_kw: (True, ""))
    monkeypatch.setattr(workgc, "sweep", lambda *_a, **_kw: {"skipped": "test"})
    monkeypatch.setattr(accept.time, "sleep", lambda _s: None)


@pytest.fixture()
def fake_gate(tmp_path: Path, monkeypatch):
    """造一个人造门：模式由 env 控制，执行次数写进 counter 文件。"""
    script = tmp_path / "fake_gate.py"
    script.write_text(_FAKE_GATE, encoding="utf-8")
    counter = tmp_path / "counter.txt"
    monkeypatch.setenv("ZJ_TEST_GATE_COUNTER", str(counter))
    monkeypatch.setenv("ZJ_TEST_GATE_MODE", "ok")

    def runs() -> int:
        return len(counter.read_text(encoding="utf-8")) if counter.is_file() else 0

    return {"cmd": [PY, str(script)], "counter": counter, "runs": runs,
            "set_mode": lambda m: monkeypatch.setenv("ZJ_TEST_GATE_MODE", m)}


def _run(tmp_path: Path, gate: dict, *, force: bool, out: Path | None = None) -> dict:
    return accept.run(subset="demo", gates=[("fake", gate["cmd"])], force=force,
                      gap=0.0, chrome_gap=0.0, outdir=out or (tmp_path / "out"),
                      gate_timeout=60.0, sweep_work=False, retry_delay=0.0)


# --------------------------------------------------------------------------- #
# H2：代码指纹 / 缓存键
# --------------------------------------------------------------------------- #

def test_code_fingerprint_format_and_stability():
    fp1 = accept._code_fingerprint()
    fp2 = accept._code_fingerprint()
    assert fp1 == fp2
    assert fp1.startswith("git:") or fp1.startswith("sha256:")
    if fp1.startswith("git:"):
        assert len(fp1.split(":", 1)[1]) >= 7


def test_code_fingerprint_falls_back_without_git(tmp_path: Path):
    """无 git（公开仓/离线包形态）→ 用 __init__.py + api/app.py 的 sha256。"""
    root = tmp_path / "nogit"
    (root / "zjnote" / "api").mkdir(parents=True)
    (root / "zjnote" / "__init__.py").write_text('__version__ = "0.0.1"\n', encoding="utf-8")
    (root / "zjnote" / "api" / "app.py").write_text("# api\n", encoding="utf-8")
    fp = accept._code_fingerprint(root)
    assert fp.startswith("sha256:")
    before = fp
    (root / "zjnote" / "api" / "app.py").write_text("# api changed\n", encoding="utf-8")
    assert accept._code_fingerprint(root) != before, "代码变了指纹必须变"


def test_cache_key_is_version_plus_fingerprint_plus_schema():
    key = accept._cache_key()
    assert key["version"] == str(zjnote.__version__)
    assert key["code_fp"] == accept._code_fingerprint()
    assert key["schema"] == accept.CACHE_SCHEMA


def test_cache_reuse_requires_exact_key():
    key = accept._cache_key()
    good = {"pass": True, "version": key["version"], "code_fp": key["code_fp"],
            "cache_schema": key["schema"]}
    assert accept._cache_reuse_reason(good, key), "完全匹配应复用并给出原因"
    bad = [
        dict(good, code_fp="git:0000000000000000000000000000000000000000"),
        dict(good, version="0.0.1"),
        dict(good, cache_schema=accept.CACHE_SCHEMA - 1),
        {k: v for k, v in good.items() if k != "code_fp"},       # 旧产物缺字段
        dict(good, skipped=True),
        dict(good, **{"pass": False}),
        {"pass": False, "version": key["version"], "code_fp": key["code_fp"],
         "cache_schema": key["schema"]},
    ]
    for cached in bad:
        assert accept._cache_reuse_reason(cached, key) is None, cached


# --------------------------------------------------------------------------- #
# H1：rc 与 pass 双校验（子进程门）
# --------------------------------------------------------------------------- #

def _sub(name: str, cmd: list[str]) -> dict:
    return accept._run_subprocess_gate(name, cmd, dict(__import__("os").environ), 60.0,
                                       retry_delay=0.0)


def test_gate_pass_true_rc1_is_red_and_prints_both(fake_gate, capsys):
    fake_gate["set_mode"]("pass-rc1")
    rec = _sub("fake", fake_gate["cmd"])
    out = capsys.readouterr().out
    assert rec["rc"] == 1
    assert rec["pass"] is False, "pass=true 压过 rc=1 = 假绿，必须判红"
    assert rec["pass_rc_conflict"] == {"stated_pass": True, "rc": 1}
    assert "pass=True" in out and "rc=1" in out, "必须把两者都打印出来"


def test_gate_honest_pass_is_green(fake_gate):
    rec = _sub("fake", fake_gate["cmd"])
    assert rec["rc"] == 0 and rec["pass"] is True
    assert "pass_rc_conflict" not in rec


def test_gate_pass_false_rc0_is_fail_closed(fake_gate):
    fake_gate["set_mode"]("fail-rc0")
    rec = _sub("fake", fake_gate["cmd"])
    assert rec["pass"] is False
    assert rec["pass_rc_conflict"] == {"stated_pass": False, "rc": 0}


def test_gate_skip_is_named_not_pass(fake_gate):
    fake_gate["set_mode"]("skip")
    rec = _sub("fake", fake_gate["cmd"])
    assert rec["skipped"] is True
    assert rec["pass"] is False, "skip 不得写成 pass"
    assert rec["skip_reason"] == "人造 skip 门：需外部输入"


# --------------------------------------------------------------------------- #
# H2：走真编排——旧缓存/指纹不符必须重跑
# --------------------------------------------------------------------------- #

def test_stale_code_fp_forces_rerun_and_judges_red(tmp_path, fake_gate, quiet, capsys):
    out = tmp_path / "out"
    s1 = _run(tmp_path, fake_gate, force=True, out=out)
    assert s1["pass"] is True
    cached = json.loads((out / "fake.json").read_text(encoding="utf-8"))
    assert cached["code_fp"] == accept._code_fingerprint()

    # 门已变红，但把缓存里的指纹改坏（等价"代码已变、旧 pass 不可信"）
    fake_gate["set_mode"]("pass-rc1")
    cached.update({"pass": True, "skipped": False,
                   "code_fp": "git:0000000000000000000000000000000000000000"})
    (out / "fake.json").write_text(json.dumps(cached), encoding="utf-8")
    capsys.readouterr()
    s2 = _run(tmp_path, fake_gate, force=False, out=out)
    emitted = capsys.readouterr().out
    assert "强制重跑" in emitted, "指纹不符必须打印并重跑"
    assert s2["pass"] is False
    assert s2["gates"][0]["state"] == "fail"
    rec = json.loads((out / "fake.json").read_text(encoding="utf-8"))
    assert rec["pass"] is False and rec["pass_rc_conflict"]
    assert rec["code_fp"] == accept._code_fingerprint(), "重跑后必须写回当前指纹"


def test_legacy_pass_cache_without_code_fp_is_rerun(tmp_path, fake_gate, quiet, capsys):
    """旧产物（R50 之前只按版本号缓存）没有 code_fp → 一律不信任、必须重跑。"""
    out = tmp_path / "out"
    out.mkdir(parents=True)
    (out / "fake.json").write_text(
        json.dumps({"gate": "fake", "pass": True, "rc": 0}), encoding="utf-8")
    capsys.readouterr()
    s = _run(tmp_path, fake_gate, force=False, out=out)
    emitted = capsys.readouterr().out
    assert "强制重跑" in emitted
    assert fake_gate["runs"]() == 1, "旧缓存不得复用（必须真的执行门）"
    assert s["pass"] is True


def test_cache_hit_prints_reason_and_skips_execution(tmp_path, fake_gate, quiet, capsys):
    out = tmp_path / "out"
    _run(tmp_path, fake_gate, force=True, out=out)
    assert fake_gate["runs"]() == 1
    capsys.readouterr()
    s2 = _run(tmp_path, fake_gate, force=False, out=out)
    emitted = capsys.readouterr().out
    assert "缓存命中" in emitted and "code_fp=" in emitted, "命中时必须打印复用原因"
    assert s2["cache_reused"] and s2["cache_reused"][0]["gate"] == "fake"
    assert fake_gate["runs"]() == 1, "缓存命中不该再执行门"


def test_skip_gate_is_not_cached_as_pass(tmp_path, fake_gate, quiet):
    out = tmp_path / "out"
    fake_gate["set_mode"]("skip")
    s1 = _run(tmp_path, fake_gate, force=False, out=out)
    rec = json.loads((out / "fake.json").read_text(encoding="utf-8"))
    assert rec["pass"] is False and rec["skipped"] is True
    assert s1["gates"][0]["state"] == "skip"
    assert s1["skipped"][0]["gate"] == "fake"
    assert "人造 skip 门" in s1["gates"][0]["skip_reason"]
    # 第二轮：skip 不参与缓存 → 必须重新执行
    _run(tmp_path, fake_gate, force=False, out=out)
    assert fake_gate["runs"]() == 2, "skip 产物不得被当成通过缓存复用"


# --------------------------------------------------------------------------- #
# G-GATE-SELF 自检门
# --------------------------------------------------------------------------- #

def test_gate_self_is_in_demo_subset():
    names = [n for n, _s in accept.FULL]
    demo = [n for n, _s in accept.DEMO]
    assert "gate_self" in names and "gate_self" in demo


def test_gate_self_check_passes(tmp_path, quiet):
    body = accept._gate_self_check(env=dict(__import__("os").environ),
                                   gate_timeout=60.0, outdir=tmp_path)
    assert body["pass"] is True, body
    got = {c["name"] for c in body["checks"]}
    assert {"honest_gate_green", "cache_key_recorded", "cache_hit_prints_reason",
            "stale_cache_must_rerun_and_red", "skip_named_not_pass",
            "reversed_mismatch_fail_closed"} <= got


# --------------------------------------------------------------------------- #
# H3：需外部输入的门——无服务/版本不符 → 显式 SKIP 点名
# --------------------------------------------------------------------------- #

def _baseline(tmp_path: Path) -> Path:
    p = tmp_path / "baseline.json"
    p.write_text("{}", encoding="utf-8")
    return p


def test_perf_gate_skips_named_when_service_unreachable(monkeypatch, tmp_path):
    monkeypatch.setattr(accept, "PERF_BASELINE", _baseline(tmp_path))

    def boom(**_kw):
        raise OSError("connection refused")

    monkeypatch.setattr(accept, "_service_health", boom)
    body = accept._perf_gate(env=dict(__import__("os").environ), gate_timeout=10.0,
                             outdir=tmp_path)
    assert body["skipped"] is True and body["pass"] is False
    assert "服务不可达" in body["skip_reason"] and "G-PERF" in body["skip_reason"]


def test_perf_gate_skips_named_on_version_mismatch(monkeypatch, tmp_path):
    monkeypatch.setattr(accept, "PERF_BASELINE", _baseline(tmp_path))
    monkeypatch.setattr(accept, "_service_health", lambda **_kw: {"version": "0.0.0-old"})
    body = accept._perf_gate(env=dict(__import__("os").environ), gate_timeout=10.0,
                             outdir=tmp_path)
    assert body["skipped"] is True and body["pass"] is False
    assert "0.0.0-old" in body["skip_reason"] and accept._version() in body["skip_reason"]


def test_perf_gate_skips_named_on_script_rc3(monkeypatch, tmp_path):
    monkeypatch.setattr(accept, "PERF_BASELINE", _baseline(tmp_path))
    monkeypatch.setattr(accept, "_service_health",
                        lambda **_kw: {"version": accept._version()})

    class _P:
        returncode = 3
        stdout = ""
        stderr = "服务不可达"

    monkeypatch.setattr(accept.subprocess, "run", lambda *_a, **_kw: _P())
    body = accept._perf_gate(env=dict(__import__("os").environ), gate_timeout=10.0,
                             outdir=tmp_path)
    assert body["skipped"] is True and body["pass"] is False
    assert "rc=3" in body["skip_reason"] and "服务" in body["skip_reason"]


def test_summary_records_named_skip_not_pass(tmp_path, quiet, monkeypatch):
    monkeypatch.setattr(accept, "PERF_BASELINE", tmp_path / "no-baseline.json")
    out = tmp_path / "out"
    s = accept.run(subset="release", gates=[("perf", "_perf_gate")], force=True,
                   gap=0.0, outdir=out, gate_timeout=10.0, sweep_work=False)
    # 无正式基线 → skip；无服务 → 也 skip；无论哪条，都必须**点名**且不写成 pass
    rec = json.loads((out / "perf.json").read_text(encoding="utf-8"))
    assert rec["skipped"] is True and rec["pass"] is False
    assert rec["skip_reason"]
    row = s["gates"][0]
    assert row["state"] == "skip" and row["skip_reason"]
    assert s["skipped"][0]["gate"] == "perf"
    assert all(g["state"] != "pass" for g in s["gates"])


# --------------------------------------------------------------------------- #
# H4：G-BROWSER 启动前版本校验
# --------------------------------------------------------------------------- #

def test_browser_skips_when_service_unreachable(monkeypatch):
    def boom():
        raise OSError("Connection refused")

    monkeypatch.setattr(browser, "_health", boom)
    skip = browser.service_version_skip()
    assert skip and skip["skipped"] is True and skip["pass"] is False
    assert "服务不可达" in skip["skip_reason"] and "G-BROWSER" in skip["skip_reason"]


def test_browser_skips_on_version_mismatch(monkeypatch):
    monkeypatch.setattr(browser, "_health", lambda: {"version": "0.0.1-old"})
    skip = browser.service_version_skip()
    assert skip and skip["skipped"] is True
    assert "0.0.1-old" in skip["skip_reason"]
    assert str(zjnote.__version__) in skip["skip_reason"]


def test_browser_precheck_ok_when_version_matches(monkeypatch):
    monkeypatch.setattr(browser, "_health", lambda: {"version": str(zjnote.__version__)})
    assert browser.service_version_skip() is None


def test_browser_run_returns_named_skip_before_playwright(monkeypatch, tmp_path):
    """前置不满足时 run() 直接返回点名 skip（不 import playwright、不判绿）。"""
    monkeypatch.setattr(browser, "_health", lambda: {"version": "0.0.1-old"})
    r = browser.run(object())
    assert r["skipped"] is True and r["pass"] is False
    assert r["skip_reason"] and r["rows"] == [] and r["failures"] == []


# --------------------------------------------------------------------------- #
# H1+H2 交叉：缓存里的 pass/rc 也必须自洽；`--only` 跨子集点名
# --------------------------------------------------------------------------- #

def test_cached_pass_with_rc1_is_not_reused(tmp_path, fake_gate, quiet, capsys):
    """改造前落盘的 rc=1+pass=true 产物带齐缓存键也不能被复用（否则缓存本身成了假绿通道）。"""
    out = tmp_path / "out"
    out.mkdir(parents=True)
    key = accept._cache_key()
    (out / "fake.json").write_text(json.dumps({
        "gate": "fake", "pass": True, "rc": 1,
        "version": key["version"], "code_fp": key["code_fp"],
        "cache_schema": key["schema"]}), encoding="utf-8")
    capsys.readouterr()
    s = _run(tmp_path, fake_gate, force=False, out=out)
    emitted = capsys.readouterr().out
    assert "pass=True" in emitted and "rc=1" in emitted, "缓存里的 rc/pass 冲突必须被点名"
    assert fake_gate["runs"]() == 1, "冲突缓存不得复用（必须重跑门）"
    assert s["pass"] is True, "重跑后按真实门结果判定"


def test_only_can_name_gate_outside_current_subset(tmp_path, fake_gate, quiet, monkeypatch):
    """默认 demo 子集下 `--only pkg/perf` 必须能点名到 release 里的门（否则验收脚本永远红）。"""
    demo = [("alpha", [PY, "-c", 'print(\'{"pass": true}\')'])]
    release = demo + [("beta", fake_gate["cmd"])]
    monkeypatch.setattr(accept, "DEMO", demo)
    monkeypatch.setattr(accept, "SUBSETS",
                        {"demo": demo, "full": demo, "release": release})
    monkeypatch.setattr(accept, "FULL", demo)
    s = accept.run(subset="demo", only={"beta"}, force=True, gap=0.0,
                   outdir=tmp_path / "out2", gate_timeout=60.0, sweep_work=False,
                   retry_delay=0.0)
    assert [g["gate"] for g in s["gates"]] == ["beta"]
    assert s["pass"] is True and s["failures"] == []


def test_only_partially_matched_is_red_and_names_missing(tmp_path, quiet, monkeypatch):
    """`--only pkg,ux` 里 ux 不存在时不得静默忽略（旧实现只在"全不匹配"时才红）。"""
    demo = [("alpha", [PY, "-c", 'print(\'{"pass": true}\')'])]
    monkeypatch.setattr(accept, "DEMO", demo)
    monkeypatch.setattr(accept, "FULL", demo)
    monkeypatch.setattr(accept, "SUBSETS",
                        {"demo": demo, "full": demo, "release": demo})
    s = accept.run(subset="demo", only={"alpha", "no_such_gate"}, force=True, gap=0.0,
                   outdir=tmp_path / "out3", gate_timeout=60.0, sweep_work=False)
    assert s["pass"] is False
    assert any("no_such_gate" in f for f in s["failures"]), s["failures"]
