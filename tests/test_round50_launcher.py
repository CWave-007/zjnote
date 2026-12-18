"""第 50 轮 B1-05 启动器测试：端口候选集 / env 生效 / 复用顺序（静态 + 纯函数）。

覆盖（对应 task-40 验收 ①–⑤）：
  ① 端口候选集：默认只扫 `.port` + 8788–8792；`--scan-all` / `ZJNOTE_SCAN_ALL=1` 才扫全段；
     候选顺序 = 复用优先级（显式 `--port` → `.port` → 惯例段），且去重；
  ② env 生效：`ZJNOTE_NO_BROWSER=1` 被读入 `NO_BROWSER`，`--boot` 的浏览器打开被它守住；
  ③ 单实例 + 并行：复用扫描**无条件**先跑（不再被 `[ -z "$PORT" ]` 短路）；
     浏览器后台并行（在 READY 之前发起、不阻塞）；ready 轮询 200ms 粒度、保留超时变量；
  ④ 去重复 probe：全脚本只有**一份** health probe（旧实现有 4 份 python heredoc）；
  ⑤ 回归红线：`--stop` / `READY` 格式 / 版本比对 token 仍在（qa 门禁 W77-a / W79-f 认它们）。

设计约束：**不起服务、不碰真库**。
  · 候选集用例把 `start.sh` **复制到 tmp_path** 再跑 `--print-ports`：真仓库里有 `.env`
    （它会覆盖 `ZJNOTE_DATA_DIR`），复制后目录里没有 `.env`，env 隔离才成立；
  · 需要真 daemon 的端到端验证不在本文件（在 `.work/r50/scripts/verify_b1_05_launcher.sh`
    的沙箱里跑，证据 `.work/r50/evidence/b1-05-launcher.txt`），避免 pytest 变慢/变脆。
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
START_SH = ROOT / "start.sh"
SRC = START_SH.read_text(encoding="utf-8")

NARROW = [8788, 8789, 8790, 8791, 8792]
FULL = list(range(8788, 8831))


# ---------------------------------------------------------------------------
# 候选集：真跑 start.sh --print-ports（纯 shell，不 spawn python、不起服务）
# ---------------------------------------------------------------------------

def _candidates(tmp_path: Path, *args: str, data_port: int | None = None,
                env_extra: dict[str, str] | None = None) -> list[int]:
    lib = tmp_path / "lib"
    lib.mkdir(parents=True, exist_ok=True)
    sh = lib / "start.sh"
    sh.write_text(SRC, encoding="utf-8")          # 复制：目录里没有 .env ⇒ env 隔离成立
    data = tmp_path / "data"
    data.mkdir(parents=True, exist_ok=True)
    if data_port is not None:
        (data / ".port").write_text(f"{data_port}\n", encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if not k.startswith("ZJNOTE_")}
    env["ZJNOTE_DATA_DIR"] = str(data)
    env.update(env_extra or {})
    r = subprocess.run(["bash", str(sh), "--print-ports", *args],
                       cwd=str(lib), env=env, capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, f"--print-ports 失败：{r.stderr}"
    return [int(x) for x in r.stdout.split()]


def test_default_candidates_are_narrow_pruned(tmp_path: Path) -> None:
    """默认只扫 8788–8792（5 个）：43 个端口 × 0.35s ≈3.9s 的扫描被剪掉。"""
    assert _candidates(tmp_path) == NARROW


def test_port_file_candidate_comes_first(tmp_path: Path) -> None:
    """`data/.port` 记的端口排在候选集最前（复用前先看它）。"""
    ports = _candidates(tmp_path, data_port=8891)
    assert ports[0] == 8891
    assert ports[1:] == NARROW
    assert len(ports) == len(set(ports))


def test_port_file_in_narrow_is_deduped(tmp_path: Path) -> None:
    """`.port` 落在惯例段内时不重复出现（候选集必须唯一，且 `.port` 仍在最前）。"""
    ports = _candidates(tmp_path, data_port=8790)
    assert sorted(ports) == NARROW
    assert ports[0] == 8790
    assert len(ports) == len(set(ports))


def test_explicit_port_candidate_comes_first(tmp_path: Path) -> None:
    """显式 `--port` 优先于 `.port`（用户点名的最优先），且去重。"""
    ports = _candidates(tmp_path, "--port", "8899", data_port=8891)
    assert ports[:2] == [8899, 8891]
    assert len(ports) == len(set(ports))


def test_scan_all_flag_extends_full_range(tmp_path: Path) -> None:
    """`--scan-all` 才追加 8788–8830 全段（顺序仍是惯例段在前）。"""
    ports = _candidates(tmp_path, "--scan-all", data_port=8891)
    assert ports[0] == 8891
    assert set(ports) == set(FULL) | {8891}
    assert ports[1:] == FULL


def test_scan_all_env_extends_full_range(tmp_path: Path) -> None:
    """env `ZJNOTE_SCAN_ALL=1` 等价于 `--scan-all`（脚本/Windows 侧不必改命令行）。"""
    ports = _candidates(tmp_path, env_extra={"ZJNOTE_SCAN_ALL": "1"})
    assert ports == FULL


# ---------------------------------------------------------------------------
# 静态断言：env 生效 / 复用顺序 / 并行 / 单一 probe
# ---------------------------------------------------------------------------

def _boot_block() -> str:
    i = SRC.index('if [ "$BOOT" = "1" ]; then')
    j = SRC.index('CHOSEN="$(pick_port "$PORT")"', i)
    return SRC[i:j]


def _daemon_block() -> str:
    i = SRC.index('WAIT_S="${ZJNOTE_READY_TIMEOUT')
    j = SRC.index('warn "改为前台启动', i)
    return SRC[i:j]


def test_no_browser_env_is_read() -> None:
    """`ZJNOTE_NO_BROWSER=1` 必须被读进 NO_BROWSER（旧实现完全不读 env）。"""
    assert 'NO_BROWSER="${ZJNOTE_NO_BROWSER:-0}"' in SRC
    # 1/true/yes 都算开（Windows 侧可能传 "TRUE"）
    assert "1|true|TRUE|yes|YES) NO_BROWSER=1" in SRC


def test_boot_path_guards_browser_with_env_and_flag() -> None:
    """`--boot` 的浏览器打开必须同时被 NO_BROWSER（env/--no-browser）与 --no-open 守住。"""
    i = SRC.index("open_browser_bg() {")
    j = SRC.index("reuse_scan() {", i)
    body = SRC[i:j]
    assert '[ "${NO_OPEN:-0}" = "1" ] && return 0' in body
    assert '[ "${NO_BROWSER:-0}" = "1" ] && return 0' in body
    # 显式端口复用 / 无端口复用 / 新起实例三条路径都必须走 open_browser_bg
    assert SRC.count("open_browser_bg") >= 4      # 定义 1 + 调用 3
    # 不允许再出现"串行 open_browser ||" 的老写法
    assert "open_browser ||" not in SRC


def test_reuse_scan_runs_unconditionally() -> None:
    """复用扫描不再被 `[ -z "$PORT" ]` 短路（MC-11 实测：带 --port 会起第二个实例）。"""
    assert 'if [ "$BOOT" = "1" ] && [ -z "${PORT:-}" ]; then' not in SRC
    block = _boot_block()
    assert "reuse_scan" in block                  # 无显式端口：无条件扫
    assert 'if [ -n "${PORT:-}" ]; then' in block  # 显式端口：先定性该端口
    # 显式端口被"别的程序"占用时明确报错，绝不换号起第二个 daemon
    assert "已被**其他程序**占用" in block
    assert "exit 6" in block
    # 版本比对（先停旧再起新）语义保留：qa 门禁 W77-a/W79-f 认这三个 token
    for token in ("_found_ver", "_my_ver", 'start.sh" --stop'):
        assert token in block


def test_single_health_probe_implementation() -> None:
    """全脚本只有一份 health probe（旧实现有 4 份 python heredoc ≈43×0.35s 的主因）。"""
    assert SRC.count("urllib.request.urlopen") == 1
    # 只剩依赖检查那一处 PYCHK heredoc；旧的 port_free / port_alive probe 已删
    assert SRC.count("<<'PYCHK'") == 1
    assert "def probe(port" not in SRC
    assert 'port_free()  { zj_probe free  "$1"' in SRC
    assert 'port_alive() { zj_probe alive "$1"' in SRC
    # 显式端口定性一次判完（zjnote/空闲/被别占），不再 alive+free+free 三次 spawn
    assert '"classify": cmd_classify' in SRC
    assert "_explicit_free=1" in SRC
    # --health-version 与复用扫描/就绪轮询复用同一个 zj_probe scan
    assert "_hv=\"$(zj_probe scan 0.35 $_hv_ports" in SRC
    assert "zj_probe scan 0.35 $ports" in SRC


def test_ready_poll_granularity_and_timeout() -> None:
    """ready 轮询 ≤200ms 粒度；`ZJNOTE_READY_TIMEOUT` 仍生效；不再 sleep 1 轮询。"""
    assert "time.sleep(0.2)" in SRC               # probe 侧 200ms 粒度
    assert "sleep 1\n  done" not in SRC            # 旧的 while+sleep 1 轮询已删
    # 后台 boot 与前台 watcher 共用同一条就绪轮询
    assert SRC.count('zj_probe wait "$CHOSEN"') == 2
    block = _daemon_block()
    assert 'WAIT_S="${ZJNOTE_READY_TIMEOUT:-90}"' in block
    assert "zj_probe wait" in block
    assert "daemon-ready" in block
    # 旧实现在 daemon-ready 处串行开浏览器（阻塞 READY）；现在必须后台
    assert "open_browser_bg" in block
    assert "open_browser ||" not in block


def test_browser_issued_before_ready_and_backgrounded() -> None:
    """浏览器在 READY **之前**发起且后台化（不阻塞 READY，失败不影响退出码）。"""
    block = _daemon_block()
    assert block.index("open_browser_bg") < block.index("ZJNOTE_READY version=")
    i = SRC.index("open_browser_bg() {")
    j = SRC.index("reuse_scan() {", i)
    body = SRC[i:j]
    assert "</dev/null >/dev/null 2>&1 &" in body  # 三个 fd 都断掉（start.bat for /f 读 READY）
    assert "browser-issued" in body                # trace 阶段名（NO_BROWSER 时不应出现）
    assert "disown" in body


def test_ready_line_format_and_gate_tokens() -> None:
    """READY 单行格式与 qa 门禁依赖的 token 不变（start.bat 用 tokens=2,3,4,5 解析）。"""
    assert SRC.count("ZJNOTE_READY version=%s port=%s pid=%s url=%s") == 3
    assert SRC.count("reused=1") >= 2
    for token in ("PORT_FILE", "open_browser", "--boot)", "--stop)", "_found_ver", "_my_ver"):
        assert token in SRC, token
    # --stop / 前台清理语义保留
    assert 'kill -TERM "$SERVER"' in SRC
    assert 'bash "$SELF_DIR/start.sh" --stop' in SRC


def test_help_lists_scan_all_and_env() -> None:
    """help 段必须写明 `--scan-all` 与 ZJNOTE_NO_BROWSER（避免"有开关没人知道"）。"""
    # -h 打印的是源文件第 2–13 行（与 sed 行号保持一致）
    head = "\n".join(SRC.splitlines()[1:13])
    assert "--scan-all" in head
    assert "ZJNOTE_NO_BROWSER=1" in head
    assert "--boot" in head


@pytest.mark.parametrize("path", ["start.sh"])
def test_shell_syntax(path: str) -> None:
    """语法门：`bash -n`（改坏引号/heredoc 时立刻红）。"""
    r = subprocess.run(["bash", "-n", str(ROOT / path)], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
