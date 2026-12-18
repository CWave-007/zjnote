"""B1-13 CLI 入口瘦身回归测试（task-53）。

验收口径（对应 `.work/r50/analysis/b1-13-cli-lazy.md`）：
1. **`--version` 路径零重导入**：`python -m zjnote --version` 只加载 `zjnote` + `zjnote.cli`，
   不加载 `zjnote.qa.accept` / 各重子命令模块 / `zjnote.config`；
2. **`serve` 入口同样不拖重模块**：`serve --help` 只多导入 `zjnote.api.cli`，不导入
   `zjnote.api.app`（B1-06 的懒加载链路不许被 CLI 入口破功）；
3. **轻量占位 parser 与全量真实注册的顶层帮助/用法逐字相同**（占位表漂移会在这里红）；
4. **所有子命令（递归）`--help` 可解析**，且每个重子命令组被"物化"后其帮助与全量版逐字相同；
5. `qa accept --subset` 的 choices 与 `zjnote.qa.accept.SUBSETS` 一致（静态声明不许漂移）；
6. **懒导入失败显式报错**（点名模块 + 原因，退出码 1，不静默丢命令、不退化成 NameError）；
7. 时间预算回归哨兵：`--version` 3 次中位 < 0.30 s（旧 eager 实现实测 0.31–0.35 s，
   新实现 0.07 s；阈值落在旧实现必红的区间，同时给本机负载留 ≥2× 余量）。

全部用例离线、只读：只跑 `--version` / `--help`，不建服务、不读写真库。
"""
from __future__ import annotations

import argparse
import contextlib
import importlib
import io
import os
import statistics
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]

# `--version` 路径上**不许出现**的模块（重子命令组 + 它们拖进来的重依赖）
_FORBIDDEN_ON_VERSION = (
    "zjnote.qa.accept",
    "zjnote.qa.cli",
    "zjnote.api.cli",
    "zjnote.core.cli",
    "zjnote.rag.cli",
    "zjnote.ingest.cli",
    "zjnote.survey.cli",
    "zjnote.notes.cli",
    "zjnote.reading.cli",
    "zjnote.recommend.cli",
    "zjnote.collect",
    "zjnote.core.store",
    "zjnote.core.files",
    "zjnote.config",
)


def _run_py(code: str, timeout: float = 180.0) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env.setdefault("PYTHONPATH", str(REPO))
    return subprocess.run([sys.executable, "-c", code], cwd=str(REPO), env=env,
                          capture_output=True, text=True, timeout=timeout)


@pytest.fixture(autouse=True)
def _isolate_home(tmp_path, monkeypatch):
    """本文件的子进程/进程内 CLI 一律指向临时 home：结构上不可能写用户真库。

    （只跑 `--version` / `--help`，本不该写库；这条是给"将来有人加了一条会走
    load_settings 的用例"兜底，避免把真库隔离护栏踩红。）
    """
    monkeypatch.setenv("ZJNOTE_HOME", str(tmp_path / "zj-home"))


def _modules_after_main(argv: list[str]) -> tuple[set[str], str]:
    """在独立进程里跑 `zjnote.cli.main(argv)`，返回该进程加载过的 zjnote 模块集合与 stdout。"""
    code = (
        "import sys\n"
        "from zjnote.cli import main\n"
        "try:\n"
        "    main(" + repr(list(argv)) + ")\n"
        "except SystemExit:\n"
        "    pass\n"
        "mods = sorted(m for m in sys.modules if m.startswith('zjnote'))\n"
        "print('__MODULES__' + ','.join(mods))\n"
    )
    r = _run_py(code)
    assert r.returncode == 0, f"子进程失败: {r.returncode}\nstdout={r.stdout}\nstderr={r.stderr}"
    mods_line = next(ln for ln in r.stdout.splitlines() if ln.startswith("__MODULES__"))
    return set(mods_line[len("__MODULES__"):].split(",")), r.stdout


# ---------------------------------------------------------------------------
# 1) --version / serve 入口：模块面
# ---------------------------------------------------------------------------

def test_version_path_loads_no_heavy_modules():
    mods, out = _modules_after_main(["--version"])
    assert "zjnote 1.46.0" in out or "zjnote " in out
    assert "zjnote.cli" in mods
    leaked = sorted(m for m in _FORBIDDEN_ON_VERSION if m in mods)
    assert not leaked, f"--version 路径泄漏了重模块: {leaked}（应为子命令内懒导入）"
    # 只有包本身 + cli（argparse 声明），不该有别的 zjnote 子模块
    assert mods <= {"zjnote", "zjnote.cli"}, f"意外加载: {sorted(mods)}"


def test_serve_entry_does_not_import_api_app():
    mods, out = _modules_after_main(["serve", "--help"])
    assert "usage: zjnote serve" in out
    assert "zjnote.api.cli" in mods, "serve 必须真实注册（否则 --help 是占位版）"
    assert "zjnote.api.app" not in mods, "serve 入口不许提前导入 app（B1-06 懒加载被破坏）"
    # 其它组的模块仍应是懒的
    for m in ("zjnote.qa.cli", "zjnote.qa.accept", "zjnote.rag.cli", "zjnote.collect"):
        assert m not in mods, f"serve 路径意外导入了 {m}"


def test_local_command_only_loads_config_when_executed():
    """本文件内的轻量子命令不触发重模块；`doctor` 会用到 settings（config 注入）但同样不碰组模块。"""
    mods, out = _modules_after_main(["figures", "--help"])
    assert "usage: zjnote figures" in out
    for m in ("zjnote.qa.cli", "zjnote.api.cli", "zjnote.rag.cli", "zjnote.collect"):
        assert m not in mods


# ---------------------------------------------------------------------------
# 2) 占位 parser 与全量真实注册：帮助逐字一致
# ---------------------------------------------------------------------------

def test_placeholder_help_equals_full_registration():
    from zjnote.cli import build_parser

    light = build_parser(materialize=set())   # 只挂占位，零重导入
    full = build_parser()                     # materialize=None → 全量真实注册（旧行为）

    assert light.format_help() == full.format_help(), "顶层 --help 与旧版不一致（占位表漂移）"
    assert light.format_usage() == full.format_usage(), "usage/候选列表与旧版不一致"

    def top_choices(p):
        for a in p._actions:
            if isinstance(a, argparse._SubParsersAction):
                return list(a.choices)
        return []

    assert top_choices(light) == top_choices(full)


def test_build_parser_default_still_full_for_compat():
    """`build_parser()` 无参调用保持旧语义（全量注册），外部直接调用者不受影响。"""
    from zjnote.cli import build_parser

    full = build_parser()
    qa = None
    for a in full._actions:
        if isinstance(a, argparse._SubParsersAction):
            qa = a.choices["qa"]
    assert qa is not None
    subs = [c for act in qa._actions if isinstance(act, argparse._SubParsersAction)
            for c in act.choices]
    assert "accept" in subs, "build_parser() 默认必须全量注册 qa 的子命令"


def test_placeholder_table_matches_real_registration():
    """`_LAZY_GROUPS` 里的 (命令名, help) 必须与各模块 register() 实际声明的完全一致。"""
    from zjnote import cli as C

    seen: dict[str, str] = {}
    for mod, cmds in C._LAZY_GROUPS:
        scratch = argparse.ArgumentParser(prog="zjnote")
        sub = scratch.add_subparsers(dest="cmd", required=True)
        importlib.import_module(mod).register(sub)
        real: list[tuple[str, str]] = []
        for a in scratch._actions:
            if isinstance(a, argparse._SubParsersAction):
                helps = {ca.dest: ca.help for ca in a._choices_actions}
                real = [(name, helps.get(name)) for name in a.choices]
        assert real == list(cmds), (
            f"{mod} 的占位表与真实 register() 不一致：\n  表={list(cmds)}\n  实={real}")
        for name, _ in cmds:
            assert name not in seen, f"命令名重复: {name}"
            seen[name] = mod
    assert seen == C._CMD_MODULE, "_CMD_MODULE（argv→模块）映射与 _LAZY_GROUPS 不一致"


def test_no_cli_module_missing_from_lazy_table():
    """仓库里所有带 `register()` 的子命令模块都必须在 `_LAZY_GROUPS` 里。

    新加一个 `zjnote/xxx/cli.py` 却忘了登记 → 该组会从 `zjnote --help` 里**静默消失**
    （占位表没它）。这条测试把"忘了登记"变成红。
    """
    from zjnote import cli as C

    def has_register(path: Path) -> bool:
        try:
            src = path.read_text(encoding="utf-8")
        except OSError:                                      # pragma: no cover
            return False
        return "def register(" in src

    found: set[str] = set()
    for path in sorted((REPO / "zjnote").rglob("cli.py")):
        if not has_register(path):
            continue
        rel = path.relative_to(REPO).with_suffix("")
        found.add(".".join(rel.parts))
    # 顶层模块（非包内 cli.py，如 zjnote/collect.py）单独扫
    for path in sorted((REPO / "zjnote").glob("*.py")):
        if path.name == "cli.py" or not has_register(path):
            continue
        found.add(f"zjnote.{path.stem}")

    missing = sorted(found - set(C._ALL_COMMAND_MODULES))
    assert not missing, f"这些带 register() 的子命令模块没登记进 _LAZY_GROUPS: {missing}"


# ---------------------------------------------------------------------------
# 3) 所有子命令 --help 可解析（argparse 递归）+ 物化后帮助逐字一致
# ---------------------------------------------------------------------------

def _walk_paths(parser):
    """递归产出 (命令路径 list, 该级 subparser)。"""
    for act in parser._actions:
        if not isinstance(act, argparse._SubParsersAction):
            continue
        for name, child in act.choices.items():
            path = [name]
            yield path, child
            for subpath, subparser in _walk_paths(child):
                yield path + subpath, subparser


def test_all_subcommands_help_parseable_recursively():
    from zjnote.cli import build_parser

    parser = build_parser()
    paths = list(_walk_paths(parser))
    assert len(paths) >= 50, f"子命令递归枚举行数异常少: {len(paths)}"
    missing = []
    for path, _ in paths:
        buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(buf):
                parser.parse_args([*path, "--help"])
        except SystemExit as e:
            if e.code not in (0, None):
                missing.append((path, f"rc={e.code}"))
            elif "usage:" not in buf.getvalue():
                missing.append((path, "无 usage 输出"))
        else:                                               # pragma: no cover
            missing.append((path, "未触发 --help 退出"))
    assert not missing, f"以下子命令 --help 不可解析: {missing[:10]}"


def test_each_lazy_group_materializes_to_full_help():
    """轻量 parser 只物化某个组时，该组各子命令帮助必须与全量注册逐字相同。"""
    from zjnote import cli as C

    full = C.build_parser()

    def sub_of(p, name):
        for a in p._actions:
            if isinstance(a, argparse._SubParsersAction):
                return a.choices.get(name)
        return None

    for mod, cmds in C._LAZY_GROUPS:
        light = C.build_parser(materialize={mod})
        assert light.format_usage() == full.format_usage(), f"{mod}: usage 变了"
        for name, _ in cmds:
            lp, fp = sub_of(light, name), sub_of(full, name)
            assert lp is not None and fp is not None, f"{mod}: 缺子命令 {name}"
            assert lp.format_help() == fp.format_help(), f"{mod} {name}: 帮助与全量注册不一致"


# ---------------------------------------------------------------------------
# 4) 未知命令 / 缺参：候选列表仍来自占位表（旧行为不变）
# ---------------------------------------------------------------------------

def test_unknown_command_lists_all_choices():
    from zjnote import cli as C

    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        with pytest.raises(SystemExit) as ei:
            C.main(["bogus-cmd"])
    assert ei.value.code == 2
    text = err.getvalue()
    assert "invalid choice" in text
    for name in ("doctor", "qa", "serve", "collections", "index", "cache"):
        assert name in text, f"候选列表缺少 {name}（占位表不完整）"


# ---------------------------------------------------------------------------
# 5) qa accept --subset choices 与 accept.SUBSETS 一致
# ---------------------------------------------------------------------------

def test_qa_accept_subset_choices_match_accept_subsets():
    from zjnote import cli as C
    from zjnote.qa import accept as acc
    from zjnote.qa import cli as qa_cli

    assert tuple(sorted(acc.SUBSETS)) == qa_cli._ACCEPT_SUBSETS, (
        f"qa/cli.py 静态 choices {qa_cli._ACCEPT_SUBSETS} 与 accept.SUBSETS "
        f"{tuple(sorted(acc.SUBSETS))} 不一致")

    parser = C.build_parser(materialize={"zjnote.qa.cli"})
    for a in parser._actions:
        if isinstance(a, argparse._SubParsersAction):
            qa = a.choices["qa"]
    acc_p = next(c for act in qa._actions if isinstance(act, argparse._SubParsersAction)
                 for name, c in act.choices.items() if name == "accept")
    action = next(a for a in acc_p._actions if a.dest == "subset")
    assert tuple(action.choices) == tuple(qa_cli._ACCEPT_SUBSETS)


# ---------------------------------------------------------------------------
# 6) 懒导入失败：显式报错（不静默、不 NameError）
# ---------------------------------------------------------------------------

def test_lazy_import_failure_is_explicit(monkeypatch, capsys):
    from zjnote import cli as C

    real_import = importlib.import_module

    def fake_import(name, *a, **kw):
        if name == "zjnote.qa.cli":
            raise ImportError("模拟：qa 子模块不可用")
        return real_import(name, *a, **kw)

    monkeypatch.setattr(importlib, "import_module", fake_import)
    rc = C.main(["qa", "--help"])           # 必须回到 main 层给出显式错误
    cap = capsys.readouterr()
    assert rc == 1, f"懒导入失败应返回 1（显式错误），实际 {rc}"
    assert "zjnote.qa.cli" in cap.err and "加载失败" in cap.err, (
        f"错误信息没点名模块/原因: {cap.err!r}")


def test_register_failure_is_explicit(monkeypatch):
    from zjnote import cli as C

    class _Boom:
        @staticmethod
        def register(_sub):
            raise RuntimeError("模拟：register() 崩了")

    real_import = importlib.import_module
    monkeypatch.setattr(importlib, "import_module",
                        lambda name, *a, **kw: _Boom if name == "zjnote.collect"
                        else real_import(name, *a, **kw))
    with pytest.raises(C.CommandImportError) as ei:
        C.build_parser(materialize={"zjnote.collect"})
    assert "zjnote.collect" in str(ei.value) and "注册失败" in str(ei.value)


# ---------------------------------------------------------------------------
# 7) 时间预算哨兵（--version ≤0.15 s 目标；这里用 0.30 s 防回归，旧实现必红）
# ---------------------------------------------------------------------------

def _loadavg() -> float:
    try:
        return os.getloadavg()[0]
    except OSError:                                          # pragma: no cover
        return 0.0


@pytest.mark.skipif(_loadavg() > 6.0, reason="本机负载高（其它 agent 在跑测试），时间哨兵跳过避免假红")
def test_version_wall_time_budget():
    """3 次取中位 < 0.30 s（旧 eager 实现 0.31–0.35 s，新实现 ~0.07 s）。"""
    times = []
    for _ in range(3):
        t0 = time.perf_counter()
        r = _run_py("from zjnote.cli import main\n"
                    "try:\n"
                    "    main(['--version'])\n"
                    "except SystemExit:\n"
                    "    pass\n")
        times.append(time.perf_counter() - t0)
        assert r.returncode == 0
    med = statistics.median(times)
    assert med < 0.30, f"--version 中位 {med*1000:.0f} ms 超预算（旧 eager 实现也会红）"
