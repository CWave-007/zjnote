"""第四十八轮 P1-9b：**脚本隔离守卫**回归（`scripts/_guard.py` + `scripts/r48_scripts_audit.py`）。

## 钉住什么

用户红线："脚本默认不得写真实库；不许破坏用户数据"。`scripts/` 有 186 个历史脚本，
靠自觉守不住，所以 P1-9b 把口径做成机制，本文件逐条钉住：

1. **读真实库允许**（脚本体检/审计的日常用法不能被拦住）；
2. **写真实库默认拒绝**，异常里必须给出修法（`--allow-real` / `ZJNOTE_ALLOW_REAL_WRITES=1`）；
3. **显式授权放行**：`--allow-real` 或环境变量；**隔离副本自动放行**（`ZJNOTE_HOME=tmp`）；
4. **只读连接强制 ro**：`sqlite_ro()` 在库不存在时抛错（绝不静默新建空库），
   打开后任何写语句都必须被 SQLite 拒绝；
5. **静态门禁能红也能绿**：`scan_source/classify` 对构造的坏样本必须报出三类违规，
   对当前 `scripts/` 必须 0 违规（改前基线 61 条，见 `.work/r48/analysis/p1-scripts-isolation.md`）。

全部用 tmp 库 / 纯字符串样本，**不碰用户真库**。
"""
from __future__ import annotations

import importlib.util
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT / "scripts"


# ---------------------------------------------------------------------------
# 载入被测模块（scripts/ 不是包，用 importlib 直接按文件加载）
# ---------------------------------------------------------------------------

def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS_DIR / filename)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def guard():
    return _load("_r48_script_guard", "_guard.py")


@pytest.fixture(scope="module")
def audit():
    return _load("_r48_scripts_audit", "r48_scripts_audit.py")


@pytest.fixture()
def isolated_home(tmp_path, monkeypatch):
    """把"当前库根"指到 tmp 副本（等价全仓的 `ZJNOTE_HOME=/tmp/copy` 演练口径）。"""
    home = tmp_path / "libcopy"
    (home / "data").mkdir(parents=True)
    monkeypatch.setenv("ZJNOTE_HOME", str(home))
    monkeypatch.delenv("ZJNOTE_ALLOW_REAL_WRITES", raising=False)
    return home


@pytest.fixture()
def real_mode(monkeypatch):
    """未设 `ZJNOTE_HOME` ⇒ 当前库根 == 用户真实库（只做门禁判定，不写真库）。"""
    monkeypatch.delenv("ZJNOTE_HOME", raising=False)
    monkeypatch.delenv("ZJNOTE_ALLOW_REAL_WRITES", raising=False)
    return ROOT


@pytest.fixture()
def tmp_db(tmp_path):
    p = tmp_path / "index.sqlite"
    c = sqlite3.connect(p)
    c.execute("CREATE TABLE t (a INTEGER)")
    c.execute("INSERT INTO t VALUES (1)")
    c.commit()
    c.close()
    return p


# ---------------------------------------------------------------------------
# 1) 读真实库：允许
# ---------------------------------------------------------------------------

def test_read_real_library_allowed(guard, real_mode):
    """只读用途（write=False）不拦：脚本体检照旧读真实库。"""
    s = guard.settings_for_script("p1_test_read")
    assert Path(s.library_root).resolve() == ROOT
    assert guard.is_real_library() is True


def test_gate_no_write_is_noop(guard, real_mode):
    """write=False 连门禁都不需要授权。"""
    assert guard.gate_write("p1_test_noop", write=False) is False


# ---------------------------------------------------------------------------
# 2) 写真实库：默认拒绝（异常里必须有修法）
# ---------------------------------------------------------------------------

def test_write_real_library_denied(guard, real_mode):
    with pytest.raises(guard.RealWriteDenied) as ei:
        guard.settings_for_script("p1_test_write", write=True)
    msg = str(ei.value)
    assert "--allow-real" in msg, "异常必须告诉用户怎么放行"
    assert "ZJNOTE_ALLOW_REAL_WRITES" in msg
    assert "dry-run" in msg


def test_gate_write_real_library_denied(guard, real_mode):
    with pytest.raises(guard.RealWriteDenied):
        guard.gate_write("p1_test_write2", write=True)


# ---------------------------------------------------------------------------
# 3) 显式授权 / 隔离副本：放行
# ---------------------------------------------------------------------------

def test_allow_real_flag_passes(guard, real_mode):
    """`--allow-real` 是单脚本级别的显式授权。"""
    s = guard.settings_for_script("p1_test_allow", write=True, allow_real=True)
    assert Path(s.library_root).resolve() == ROOT


def test_env_switch_passes(guard, real_mode, monkeypatch):
    """`ZJNOTE_ALLOW_REAL_WRITES=1`：批量演练/CI 的整体授权。"""
    monkeypatch.setenv("ZJNOTE_ALLOW_REAL_WRITES", "1")
    assert guard.env_allows_real() is True
    guard.gate_write("p1_test_env", write=True)


def test_isolated_copy_allows_write(guard, isolated_home):
    """隔离副本（`ZJNOTE_HOME` 指到别处）不是真库 ⇒ 写副本免授权。"""
    assert guard.is_real_library() is False
    s = guard.settings_for_script("p1_test_copy", write=True)
    assert Path(s.library_root).resolve() == isolated_home.resolve()


def test_add_allow_real_flag(guard):
    """`add_allow_real()` 给 argparse 挂上 `--allow-real`，且默认 False。"""
    import argparse

    ap = argparse.ArgumentParser()
    guard.add_allow_real(ap)
    guard.add_apply(ap)
    a = ap.parse_args([])
    assert a.allow_real is False and a.apply is False
    b = ap.parse_args(["--allow-real", "--apply"])
    assert b.allow_real is True and b.apply is True


# ---------------------------------------------------------------------------
# 4) 只读连接：强制 ro、缺失即抛错
# ---------------------------------------------------------------------------

def test_sqlite_ro_is_readonly(guard, tmp_db):
    conn = guard.sqlite_ro(tmp_db)
    try:
        assert conn.execute("SELECT a FROM t").fetchone()[0] == 1
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            conn.execute("DELETE FROM t")
    finally:
        conn.close()


def test_sqlite_ro_missing_raises(guard, tmp_path):
    """库不存在必须显式报错（旧脚本裸 connect 会静默建一个空库，排在排障坑里）。"""
    with pytest.raises(FileNotFoundError):
        guard.sqlite_ro(tmp_path / "nope.sqlite")


def _make_db(path: Path) -> Path:
    c = sqlite3.connect(path)
    c.execute("CREATE TABLE t (a INTEGER)")
    c.commit()
    c.close()
    return path


def test_sqlite_rw_denied_on_real(guard, real_mode, tmp_path):
    """RW 连接必须过同一道写门禁：真库模式下默认拒绝。"""
    db = _make_db(tmp_path / "w.sqlite")
    with pytest.raises(guard.RealWriteDenied):
        guard.sqlite_rw(db, script="p1_test_rw")


def test_sqlite_rw_works_in_copy(guard, isolated_home, tmp_path):
    """隔离副本里放行：`write=True` 真的能写。"""
    db = _make_db(tmp_path / "w.sqlite")
    conn = guard.sqlite_rw(db, script="p1_test_rw")
    try:
        conn.execute("INSERT INTO t VALUES (7)")
        conn.commit()
        assert conn.execute("SELECT COUNT(*) FROM t").fetchone()[0] == 1
    finally:
        conn.close()


def test_sqlite_rw_allow_real(guard, real_mode, tmp_path):
    """`--allow-real` 显式授权后，真库模式也放行。"""
    db = _make_db(tmp_path / "w2.sqlite")
    conn = guard.sqlite_rw(db, script="p1_test_rw", allow_real=True)
    conn.close()


# ---------------------------------------------------------------------------
# 5) 静态门禁：能红、能绿、能出 JSON
# ---------------------------------------------------------------------------

BAD_SOURCE = '''
import sqlite3
from zjnote.config import load_settings

def main():
    s = load_settings()                       # 无参 → 真库
    conn = sqlite3.connect(str(s.data_dir / "index.sqlite"))   # 可写连接
    conn.execute("UPDATE documents SET venue='x' WHERE doc_id='a'")  # 内容写入
    (s.papers_dir / "a" / "meta.json").write_text("{}")              # 内容写入
    conn.commit()
    return 0
'''

GOOD_SOURCE = '''
import _guard

def main():
    s = _guard.settings_for_script("good", write=False)
    conn = _guard.sqlite_ro(s.data_dir / "index.sqlite")
    return 0
'''


def test_scan_detects_all_three_kinds(audit):
    ev = audit.scan_source(BAD_SOURCE)
    kinds = {v["kind"] for v in audit.classify("bad.py", ev)}
    assert kinds == {"writable_sqlite", "real_loader_write", "default_apply"}, kinds


def test_scan_clean_source_passes(audit):
    ev = audit.scan_source(GOOD_SOURCE)
    assert audit.classify("good.py", ev) == []


def test_audit_json_shape(audit, tmp_path):
    out = tmp_path / "audit.json"
    rc = audit.main(["--json", str(out)])
    assert out.is_file()
    import json

    d = json.loads(out.read_text(encoding="utf-8"))
    assert d["counts"]["files_scanned"] > 100, "应扫到 scripts/ 全量"
    assert rc == 0, f"scripts/ 仍有违规：{d['violations'][:5]}"


def test_audit_cli_exit_zero():
    """作为门禁的对外契约：当前工作区必须 0 违规（exit 0）。"""
    r = subprocess.run([sys.executable, str(SCRIPTS_DIR / "r48_scripts_audit.py")],
                       capture_output=True, text=True, timeout=180)
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]


# ---------------------------------------------------------------------------
# 6) 迁移后的脚本：--help 可用、新增开关在位、默认 dry-run
# ---------------------------------------------------------------------------

MIGRATED = ["blocks_rebuild.py", "figs_rebuild.py", "blocks_prewarm.py",
            "library_sweep.py", "repair_moved_docs.py", "backfill_authors.py",
            "terms_backfill.py", "cleanup_after_rehome.py", "rehome_finish.py"]


@pytest.mark.parametrize("name", MIGRATED)
def test_migrated_script_help(name):
    r = subprocess.run([sys.executable, str(SCRIPTS_DIR / name), "--help"],
                       capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, f"{name} --help 失败：{r.stderr[-800:]}"
    assert "--allow-real" in r.stdout, f"{name} 缺 --allow-real"


@pytest.mark.parametrize("name", ["blocks_rebuild.py", "figs_rebuild.py", "blocks_prewarm.py",
                                  "terms_backfill.py", "cleanup_after_rehome.py",
                                  "rehome_finish.py"])
def test_migrated_script_declares_apply(name):
    """"默认就写"的脚本必须显式声明 `--apply`（默认 dry-run）。"""
    src = (SCRIPTS_DIR / name).read_text(encoding="utf-8")
    assert "--apply" in src and "dry-run" in src


def test_guard_import_style_compiles():
    """迁移过的脚本必须仍可编译（批量改动最容易出的错）。"""
    rc = subprocess.run([sys.executable, "-m", "py_compile", *[str(SCRIPTS_DIR / n) for n in MIGRATED]],
                        capture_output=True, text=True, timeout=180)
    assert rc.returncode == 0, rc.stderr[-1500:]


# ---------------------------------------------------------------------------
# 7) "dry-run 零写入"判据（2026-12-07 事故后新增）
#    —— 事故：HEAD 旧版 rehome_finish / fix_published_falsepos 在**无 --apply**时直接写
#       papers/**/meta.json（52 个文件）。本组测试同时钉住静态判据与运行时行为。
# ---------------------------------------------------------------------------

DRY_RUN_BAD_SOURCE = """
import argparse
import _guard
from zjnote.config import load_settings

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    _guard.add_allow_real(ap)
    a = ap.parse_args()
    _guard.gate_write("bad", write=a.apply, allow_real=a.allow_real)
    s = load_settings()
    (s.papers_dir / "x" / "meta.json").write_text("{}")   # ← 不受 apply 挡：dry-run 也写
    return 0
"""


def test_dry_run_content_write_detected(audit):
    """静态判据：`--apply` 存在但写入不在 apply 分支内 → 必须报 dry_run_content_write。"""
    ev = audit.scan_source(DRY_RUN_BAD_SOURCE)
    kinds = {v["kind"] for v in audit.classify("bad_dry.py", ev)}
    assert "dry_run_content_write" in kinds, kinds


# 事故基线修订：`f3b48a4`（initial open-source snapshot / v1.34.0，**P1-9b 之前**）。
# 为什么写死修订号而不是用 `HEAD`：本测例的原意是"**事故版**（无 `_guard`、默认就写）必须被
# 门禁判红"。P1-9b 的修复已经进了 HEAD（`53e65c2` 起 `rehome_finish.py` /
# `fix_published_falsepos.py` 已含 `import _guard` + `--allow-real`）⇒ "HEAD = 事故版"的前提
# 失效，测例恒红（预存在红，非任何后续改动引入；lead 用 v1.46.0 基线包同样复现）。
# 现在改成**固定修订 + 双向断言**，既不放过判据失效（①会红），也不误伤修复后的脚本（②会红）：
#   ① 事故修订 `f3b48a4` → `default_apply` 必须命中；
#   ② 当前 HEAD（修复后）→ 不得再命中任何隔离类别（有人把脚本写回"默认就写"立刻变红）。
INCIDENT_REV = "f3b48a4"
GUARDED_REV = "HEAD"


def _git_show(repo, rev: str, path: str) -> str | None:
    import subprocess as sp
    r = sp.run(["git", "-C", str(repo), "show", f"{rev}:{path}"],
               capture_output=True, text=True)
    return r.stdout if r.returncode == 0 else None


def test_incident_scripts_would_now_fail_audit(audit, tmp_path):
    """事故回归：**事故版** `rehome_finish.py` / `fix_published_falsepos.py`（默认就写）必须被判红；
    修复后的当前 HEAD 版必须不再被判红（双向，判据既不能失效也不能误伤）。"""
    for name in ("rehome_finish.py", "fix_published_falsepos.py"):
        old_src = _git_show(ROOT, INCIDENT_REV, f"scripts/{name}")
        if old_src is None:                         # 非 git 环境/浅克隆：跳过（不静默通过）
            pytest.skip(f"取不到 {INCIDENT_REV}:scripts/{name}")
        kinds = {v["kind"] for v in audit.classify(name, audit.scan_source(old_src))}
        assert "default_apply" in kinds, (
            f"{name} 事故版（{INCIDENT_REV}）「无开关即写」未被判据捕获：{kinds}")

        cur_src = _git_show(ROOT, GUARDED_REV, f"scripts/{name}")
        if cur_src is None:
            pytest.skip(f"取不到 {GUARDED_REV}:scripts/{name}")
        cur_kinds = {v["kind"] for v in audit.classify(name, audit.scan_source(cur_src))}
        assert not cur_kinds, (
            f"{name} 当前 HEAD 版已被 _guard 修好，却仍被判隔离违规：{sorted(cur_kinds)}"
            "（判据误伤 or 脚本被写回默认就写）")


@pytest.fixture()
def tiny_library(tmp_path, monkeypatch):
    """最小可跑库：1 篇文献 + 侧车目录 + 真 schema（用 zjnote 的迁移建表）。"""
    import json as _json

    lib = tmp_path / "lib"
    pdir = lib / "papers" / "ml" / "p1"
    pdir.mkdir(parents=True)
    (lib / "data").mkdir()
    (lib / "data" / "translations" / "ml__p1").mkdir(parents=True)
    (lib / "data" / "figures" / "ml__p1").mkdir(parents=True)
    (pdir / "meta.json").write_text(_json.dumps({
        "id": "p1", "domain": "ml", "title": "Fake Paper",
        "venue": "arXiv", "venue_preprint": "arXiv",
        # 故意给一个"published 误判"样本：dry-run 绝不能把它改掉
        "published": {"status": "published", "venue": "junk venue 123"},
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    (pdir / "note.md").write_text("# Fake Paper\n", encoding="utf-8")

    monkeypatch.setenv("ZJNOTE_HOME", str(lib))
    monkeypatch.delenv("ZJNOTE_ALLOW_REAL_WRITES", raising=False)
    monkeypatch.syspath_prepend(str(ROOT))
    monkeypatch.syspath_prepend(str(ROOT / ".pylibs"))
    from zjnote.config import load_settings
    from zjnote.core import store

    s = load_settings()
    store.migrate(s, store.connect(s))
    return lib


def _fingerprint_content(lib: Path) -> dict:
    """内容指纹：papers/** 与 data/{translations,figures}/** 的 (size, sha256) + 索引表计数。"""
    import hashlib
    import sqlite3

    out: dict[str, object] = {}
    for sub in ("papers", "data/translations", "data/figures"):
        base = lib / sub
        if not base.is_dir():
            continue
        for f in sorted(base.rglob("*")):
            if f.is_file():
                out[str(f.relative_to(lib))] = (f.stat().st_size,
                                                hashlib.sha256(f.read_bytes()).hexdigest()[:16])
    db = lib / "data" / "index.sqlite"
    if db.is_file():
        c = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        try:
            for t in ("documents", "chunks", "page_layout", "notes", "survey_runs"):
                try:
                    out[f"sqlite:{t}"] = c.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                except sqlite3.Error:
                    pass
        finally:
            c.close()
    return out


@pytest.mark.parametrize("name", ["rehome_finish.py", "fix_published_falsepos.py",
                                  "cleanup_after_rehome.py", "sync_index_from_meta.py"])
def test_dry_run_writes_nothing(tiny_library, name):
    """运行时判据：默认（dry-run）跑完，库内**内容零变化**（文件 + 索引行）。"""
    env = {"ZJNOTE_HOME": str(tiny_library),
           "PYTHONPATH": f"{ROOT}:{ROOT / '.pylibs'}",
           "PATH": "/usr/bin:/bin"}
    before = _fingerprint_content(tiny_library)
    r = subprocess.run([sys.executable, str(SCRIPTS_DIR / name)],
                       capture_output=True, text=True, timeout=300, env=env, cwd=str(ROOT))
    after = _fingerprint_content(tiny_library)
    assert before == after, (
        f"{name} 在 dry-run 下改写了内容！差异："
        + str([k for k in set(before) | set(after) if before.get(k) != after.get(k)])[:800]
        + f"\nstdout={r.stdout[-600:]}\nstderr={r.stderr[-600:]}")
    assert r.returncode in (0, 1), f"{name} 崩溃：{r.stderr[-800:]}"


@pytest.mark.slow
@pytest.mark.skipif(__import__("os").environ.get("R48_DRYRUN_PROBE") != "1",
                    reason="慢测：需要 R48_DRYRUN_PROBE=1（会在 /tmp 复制索引库并逐个跑 dry-run）")
def test_dryrun_probe_cli(tmp_path):
    """全量 dry-run 零写入探针（审计 CLI 的 `--dryrun-probe`；改前/改后都可复跑）。"""
    r = subprocess.run([sys.executable, str(SCRIPTS_DIR / "r48_scripts_audit.py"),
                        "--dryrun-probe", "--probe-home", str(tmp_path / "scriptcopy")],
                       capture_output=True, text=True, timeout=1800)
    assert r.returncode == 0, r.stdout[-4000:] + r.stderr[-2000:]


def test_apply_refused_on_real_without_allow(tiny_library):
    """`--apply` 但库根=真实库且无 --allow-real ⇒ 立刻拒绝（未授权不得写）。"""
    env = {"PYTHONPATH": f"{ROOT}:{ROOT / '.pylibs'}", "PATH": "/usr/bin:/bin"}
    r = subprocess.run([sys.executable, str(SCRIPTS_DIR / "rehome_finish.py"), "--apply"],
                       capture_output=True, text=True, timeout=120, env=env, cwd=str(ROOT))
    assert r.returncode != 0
    assert "RealWriteDenied" in (r.stderr or ""), r.stderr[-800:]
