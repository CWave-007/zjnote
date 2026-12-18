"""R48-P1-11c：`qa accept` 硬门接线 + pytest 门内嵌 G-ISOLATE 的判定单测。

覆盖点（全部离线 tmp 库/临时目录，不碰真库、不跑重门）：
  1. 门清单：silent/publish/tails 进 demo+full；repro/perf/pkg 只在 release；旧 `qa tails` 门改名
     `qa_tails` 不与 G-TAIL 同名；`--only` 选择器与未知 subset 的报错；
  2. G-ISOLATE：干净=pass、写 data/ =fail、改 `zjnote.json` 字节 =fail（W36 事故同型）、
     sqlite 变化 =fail、白名单（wal/shm/logs）不误报、缺真库=skipped 且理由点名；
  3. pytest 门的红绿两态**走真实编排**（`accept.run`，命令用 `python -c` 代替 pytest）：
     门内不写库 → 门绿；门内写库/改配置 → 门红 + summary.failures 点名 G-ISOLATE；
  4. 判定口径：skip（无性能基线）**不算通过证据也不算红**，但 fail/missing 仍然整轮红；
  5. G-PKG：缺 taxonomy/web 的最小项目 → 门必须红（真实 `pip wheel`，~3 s）。
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
from pathlib import Path

import pytest

from zjnote.qa import accept

PY = sys.executable


# --------------------------------------------------------------------------- #
# 夹具：确定性 tmp 库（结构对齐 zjnote 真库：papers/ + data/ + sqlite + 配置文件）
# --------------------------------------------------------------------------- #

def _mk_lib(root: Path, *, config: str = '{"routes":{"ask":"probe-profile"}}') -> Path:
    (root / "papers" / "optics" / "p1").mkdir(parents=True)
    (root / "papers" / "optics" / "p1" / "meta.json").write_text('{"a": 1}', encoding="utf-8")
    (root / "papers" / "optics" / "p1" / "paper.pdf").write_bytes(b"%PDF-1.4")
    for sub in ("data/translations", "data/figures", "data/logs"):
        (root / sub).mkdir(parents=True)
    (root / "zjnote.json").write_text(config, encoding="utf-8")
    (root / "secrets.json").write_text('{"api_key": "x"}', encoding="utf-8")
    db = root / "data" / "index.sqlite"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE documents(x)")
    conn.execute("INSERT INTO documents VALUES (1)")
    conn.commit()
    conn.close()
    return db


@pytest.fixture()
def lib(tmp_path: Path):
    root = tmp_path / "library"
    root.mkdir()
    db = _mk_lib(root)
    return root, db


@pytest.fixture()
def no_room(monkeypatch):
    """测试里不因宿主机负载/`.work` 回收而产生副作用（只保留被测逻辑）。"""
    from zjnote.qa import resource as qres
    from zjnote.qa import workgc

    monkeypatch.setattr(qres, "wait_for_room", lambda **_kw: (True, ""))
    monkeypatch.setattr(workgc, "sweep", lambda *_a, **_kw: {"skipped": "test"})
    # 失败重试前的 45 s 停等在单测里没有意义（判定逻辑与 sleep 无关）
    monkeypatch.setattr(accept.time, "sleep", lambda _s: None)


def _patch_registry(monkeypatch, gates: list) -> None:
    monkeypatch.setattr(accept, "FULL", gates)
    monkeypatch.setattr(accept, "DEMO", gates)
    monkeypatch.setattr(accept, "SUBSETS",
                        {"demo": gates, "full": gates, "release": gates})


def _run_accept(monkeypatch, tmp_path: Path, gates: list, lib_root: Path, db: Path,
                only: set[str], no_room, *, force: bool = True) -> dict:
    _patch_registry(monkeypatch, gates)
    return accept.run(subset="full", only=only, force=force, gap=0.0,
                      outdir=tmp_path / "accept-out", gate_timeout=120.0,
                      iso_root=lib_root, iso_db=db)


# --------------------------------------------------------------------------- #
# 1. 门清单 / 选择器
# --------------------------------------------------------------------------- #

def test_full_registry_contains_three_light_hard_gates():
    names = [n for n, _s in accept.FULL]
    for gate in ("silent", "publish", "tails"):
        assert gate in names, f"{gate} 必须进 FULL（qa accept 的默认门池）"
    # 旧 `zjnote qa tails` 门已改名，避免与 G-TAIL 同名互相覆盖 tails.json
    assert "qa_tails" in names
    assert names.count("tails") == 1
    assert len(names) == len(set(names)), "门名不许重复（产物按门名落盘，重名会互相覆盖）"


def test_demo_keeps_light_hard_gates_but_drops_gold():
    demo = [n for n, _s in accept.DEMO]
    assert "gold" not in demo
    for gate in ("silent", "publish", "tails"):
        assert gate in demo, "默认子集(demo)也必须能 `--only silent,publish,tails` 选中"
    assert [n for n, _s in accept.FULL if n != "gold"] == demo


def test_release_is_full_plus_three_heavy_gates():
    full = [n for n, _s in accept.FULL]
    rel = [n for n, _s in accept.SUBSETS["release"]]
    assert rel[:len(full)] == full
    assert rel[len(full):] == ["repro", "perf", "pkg"]
    for heavy in ("repro", "perf", "pkg"):
        assert heavy not in full, "重门不许进 full/demo（日常验收会被拖慢）"


def test_select_gates_unknown_subset_raises():
    with pytest.raises(ValueError):
        accept._select_gates("nope")


# --------------------------------------------------------------------------- #
# 2. G-ISOLATE 两态（核心判定）
# --------------------------------------------------------------------------- #

def test_isolation_clean_library_is_pass(lib):
    import time
    root, db = lib
    before = accept.isolate_begin(root, db)
    assert before["state"] == "ok"
    time.sleep(0.01)
    after = accept.isolate_finish(before)
    assert after["state"] == "pass"
    assert after["changes"] == []
    assert after["checked"]["configs"] == ["zjnote.json", "secrets.json"], \
        "配置文件字节哨兵必须包含 zjnote.json / secrets.json（W36 事故面）"


def test_isolation_detects_test_writing_data_dir(lib):
    root, db = lib
    before = accept.isolate_begin(root, db)
    (root / "data" / "translations" / "polluted.json").write_text("{}", encoding="utf-8")
    after = accept.isolate_finish(before)
    assert after["state"] == "fail"
    assert any("data/translations" in c for c in after["changes"])


def test_isolation_detects_config_bytes_change_w36(lib):
    """W36 事故同型：门内把 `zjnote.json` 的 routes.ask 留成 probe-profile。"""
    root, db = lib
    before = accept.isolate_begin(root, db)
    original = json.loads((root / "zjnote.json").read_text(encoding="utf-8"))
    polluted = dict(original, routes={"ask": "probe-profile"})
    (root / "zjnote.json").write_text(json.dumps(polluted), encoding="utf-8")
    after = accept.isolate_finish(before)
    assert after["state"] == "fail"
    assert any("configs.zjnote.json" in c for c in after["changes"]), after["changes"]


def test_isolation_detects_sqlite_change(lib):
    root, db = lib
    before = accept.isolate_begin(root, db)
    conn = sqlite3.connect(db)
    conn.execute("INSERT INTO documents VALUES (2)")
    conn.commit()
    conn.close()
    after = accept.isolate_finish(before)
    assert after["state"] == "fail"
    assert any("sqlite" in c for c in after["changes"]), after["changes"]


def test_isolation_whitelists_wal_shm_logs(lib):
    root, db = lib
    before = accept.isolate_begin(root, db)
    (root / "data" / "index.sqlite-wal").write_bytes(b"wal")
    (root / "data" / "index.sqlite-shm").write_bytes(b"shm")
    (root / "data" / "logs" / "run.log").write_text("log", encoding="utf-8")
    after = accept.isolate_finish(before)
    assert after["state"] == "pass", after["changes"]


def test_isolation_skips_and_names_reason_without_real_library(tmp_path: Path):
    before = accept.isolate_begin(tmp_path, None)
    assert before["state"] == "skipped"
    assert "缺真库" in before["reason"]
    after = accept.isolate_finish(before)
    assert after["state"] == "skipped"
    assert "缺真库" in after["reason"]


# --------------------------------------------------------------------------- #
# 3. pytest 门内嵌 G-ISOLATE 的红绿两态（走真实 accept.run 编排）
# --------------------------------------------------------------------------- #

_OK_CMD = [PY, "-c", "print('{\"pass\": true}')"]


def test_pytest_gate_green_when_gate_does_not_touch_library(
        monkeypatch, tmp_path, lib, no_room):
    root, db = lib
    summary = _run_accept(monkeypatch, tmp_path, [("pytest", _OK_CMD)], root, db,
                          {"pytest"}, no_room)
    rec = json.loads((tmp_path / "accept-out" / "pytest.json").read_text(encoding="utf-8"))
    assert rec["pass"] is True
    assert rec["isolation"]["state"] == "pass"
    assert summary["pass"] is True, summary
    row = next(g for g in summary["gates"] if g["gate"] == "pytest")
    assert row["state"] == "pass" and row["isolation"] == "pass"


def test_pytest_gate_red_when_gate_writes_real_library(
        monkeypatch, tmp_path, lib, no_room):
    """门内写 data/ → 门必须红，并在 failures 里点名 G-ISOLATE（不是只降级为告警）。"""
    root, db = lib
    target = root / "data" / "translations" / "leak.json"
    cmd = [PY, "-c", f"import pathlib; pathlib.Path({str(target)!r}).write_text('{{}}')"]
    summary = _run_accept(monkeypatch, tmp_path, [("pytest", cmd)], root, db,
                          {"pytest"}, no_room)
    rec = json.loads((tmp_path / "accept-out" / "pytest.json").read_text(encoding="utf-8"))
    assert rec["pass"] is False
    assert rec["isolation"]["state"] == "fail"
    assert summary["pass"] is False
    assert any("G-ISOLATE" in f for f in summary["failures"]), summary["failures"]


def test_pytest_gate_red_when_gate_rewrites_config(monkeypatch, tmp_path, lib, no_room):
    """W36 事故同型：门内改 `zjnote.json` 字节 → 即使路径不在 data/ 也红。"""
    root, db = lib
    cfg = root / "zjnote.json"
    cmd = [PY, "-c",
           f"import pathlib; pathlib.Path({str(cfg)!r}).write_text('{{\"routes\": {{}}}}')"]
    summary = _run_accept(monkeypatch, tmp_path, [("pytest", cmd)], root, db,
                          {"pytest"}, no_room)
    rec = json.loads((tmp_path / "accept-out" / "pytest.json").read_text(encoding="utf-8"))
    assert rec["isolation"]["state"] == "fail"
    assert rec["pass"] is False
    assert any("G-ISOLATE" in f for f in summary["failures"])


def test_only_unmatched_gate_is_red(monkeypatch, tmp_path, lib, no_room):
    root, db = lib
    summary = _run_accept(monkeypatch, tmp_path, [("pytest", _OK_CMD)], root, db,
                          {"no_such_gate"}, no_room)
    assert summary["pass"] is False
    assert any("未匹配任何门" in f for f in summary["failures"])


# --------------------------------------------------------------------------- #
# 4. 判定口径：skip 不判红但必须可见
# --------------------------------------------------------------------------- #

def test_perf_gate_skips_when_baseline_missing(monkeypatch, tmp_path):
    monkeypatch.setattr(accept, "PERF_BASELINE", tmp_path / "no-baseline.json")
    body = accept._perf_gate(env=dict(os.environ), gate_timeout=10.0, outdir=tmp_path)
    assert body["skipped"] is True
    assert body["pass"] is True            # skip 不是 fail…
    assert "无正式性能基线" in body["skip_reason"]   # …但必须点名理由


def test_summary_skip_is_visible_but_not_red(monkeypatch, tmp_path, lib, no_room):
    root, db = lib
    monkeypatch.setattr(accept, "PERF_BASELINE", tmp_path / "no-baseline.json")
    summary = _run_accept(monkeypatch, tmp_path, [("perf", "_perf_gate")], root, db,
                          {"perf"}, no_room)
    assert summary["pass"] is True
    assert summary["skipped"][0]["gate"] == "perf"
    row = next(g for g in summary["gates"] if g["gate"] == "perf")
    assert row["state"] == "skip" and row["skip_reason"]


def test_skipped_gate_is_not_cached_as_pass(monkeypatch, tmp_path, lib, no_room, capsys):
    """上一轮"基线缺失 → skip"不能被下一轮当成"已通过"缓存掉（否则补采基线后永远不量测）。"""
    root, db = lib
    monkeypatch.setattr(accept, "PERF_BASELINE", tmp_path / "no-baseline.json")
    gates = [("perf", "_perf_gate")]
    _patch_registry(monkeypatch, gates)
    out = tmp_path / "accept-out"
    s1 = accept.run(subset="full", only={"perf"}, force=False, gap=0.0, outdir=out,
                    gate_timeout=30.0, iso_root=root, iso_db=db)
    capsys.readouterr()
    s2 = accept.run(subset="full", only={"perf"}, force=False, gap=0.0, outdir=out,
                    gate_timeout=30.0, iso_root=root, iso_db=db)
    emitted = capsys.readouterr().out
    assert "已通过，跳过" not in emitted, "skip 结果被当成通过缓存了"
    assert s1["gates"][0]["state"] == "skip" and s2["gates"][0]["state"] == "skip"


def test_summary_fail_gate_still_red(monkeypatch, tmp_path, lib, no_room):
    root, db = lib
    failed = [PY, "-c", "import sys; print('{\"pass\": false}'); sys.exit(1)"]
    summary = _run_accept(monkeypatch, tmp_path, [("pytest", failed)], root, db,
                          {"pytest"}, no_room)
    assert summary["pass"] is False
    assert "pytest" in summary["failures"] or any("pytest" in f for f in summary["failures"])


# --------------------------------------------------------------------------- #
# 5. G-PKG：资产缺失时必须红（真实 pip wheel 一个最小项目）
# --------------------------------------------------------------------------- #

def _mk_min_project(root: Path, *, with_web: bool = False) -> None:
    (root / "zjnote" / "data").mkdir(parents=True)
    (root / "zjnote" / "__init__.py").write_text('__version__ = "0.0.1"\n', encoding="utf-8")
    (root / "pyproject.toml").write_text(
        "[build-system]\n"
        'requires = ["setuptools>=69"]\n'
        'build-backend = "setuptools.build_meta"\n\n'
        "[project]\n"
        'name = "zjnote"\n'
        'version = "0.0.1"\n'
        'requires-python = ">=3.11"\n\n'
        "[tool.setuptools.packages.find]\n"
        'include = ["zjnote*"]\n\n'
        "[tool.setuptools.package-data]\n"
        'zjnote = ["data/*.yaml"]\n',
        encoding="utf-8",
    )
    if with_web:      # 只补 taxonomy，故意不补 web → 仍必须红
        (root / "zjnote" / "data" / "taxonomy.yaml").write_text("version: 1\n", encoding="utf-8")


def test_pkg_gate_red_when_wheel_missing_assets(monkeypatch, tmp_path):
    proj = tmp_path / "minproj"
    proj.mkdir()
    _mk_min_project(proj)
    monkeypatch.setattr(accept, "ROOT", proj)
    body = accept._pkg_gate(env=dict(os.environ), gate_timeout=180.0, outdir=tmp_path)
    assert body["pass"] is False
    failed = {c["name"] for c in body["checks"] if not c["ok"]}
    assert "wheel_asset:taxonomy.yaml" in failed
    assert "wheel_asset:index.html" in failed
    assert not any(c["name"] == "exception" for c in body["checks"])


def test_pkg_gate_red_when_web_missing_but_taxonomy_present(monkeypatch, tmp_path):
    proj = tmp_path / "minproj2"
    proj.mkdir()
    _mk_min_project(proj, with_web=True)
    monkeypatch.setattr(accept, "ROOT", proj)
    body = accept._pkg_gate(env=dict(os.environ), gate_timeout=180.0, outdir=tmp_path)
    assert body["pass"] is False
    failed = {c["name"] for c in body["checks"] if not c["ok"]}
    assert "wheel_asset:index.html" in failed
    assert "wheel_asset:taxonomy.yaml" not in failed


def test_pkg_required_assets_cover_p1_0_release_blockers():
    joined = " ".join(accept.PKG_REQUIRED)
    assert "zjnote/data/taxonomy.yaml" in joined       # P1-0：漏 package-data → 分类全废
    assert "share/zjnote/web/index.html" in joined     # P1-0：web/ 没进 data-files → GUI 404
    assert accept.PKG_MIN_WEB_FILES >= 20
