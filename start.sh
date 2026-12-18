#!/usr/bin/env bash
# zjnote 启动器（WSL / Linux）
#
# 设计原则：**先把服务起稳、等到健康检查通过，再开浏览器**。
#   ./start.sh                 启动（自动选空闲端口；浏览器尽力打开）
#   ./start.sh --check         只做环境自检，不起服务（给 start.bat / 排障用）
#   ./start.sh --port 8790     指定端口（被别的程序占用 → 明确报错，不再换号起第二个实例）
#   ./start.sh --boot          一次调用跑完整条启动链（版本比对+复用/起服务+等就绪+开浏览器）
#   ./start.sh --no-browser    不尝试打开浏览器（等同 env ZJNOTE_NO_BROWSER=1）
#   ./start.sh --scan-all      复用扫描扩到 8788–8830 全段（默认只扫 .port + 8788–8792）
#   ./start.sh --stop          停掉本目录启动的服务
#   ./start.sh --version       打印本地代码版本（启动器比对用）
#   ./start.sh --health-version 打印正在运行的服务版本（无服务则退出 1）
set -uo pipefail

SELF_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SELF_DIR" || exit 1

# 本地密钥/环境变量（.env 已在 .gitignore；双击 start.bat 时没有 shell 可 export）
if [ -f "$SELF_DIR/.env" ]; then
  set -a
  # shellcheck disable=SC1091
  . "$SELF_DIR/.env" >/dev/null 2>&1 || true
  set +a
fi

PORT=""
DAEMON=0
LOG_ON=0
# 第 50 轮（B1-05）：`ZJNOTE_NO_BROWSER=1` 必须对 `--boot` 生效。
# 旧实现只认 `--no-browser` 参数、完全不读 env ⇒ Windows/脚本侧设了也照开浏览器（实测 ~6s）。
NO_BROWSER="${ZJNOTE_NO_BROWSER:-0}"
case "${NO_BROWSER}" in 1|true|TRUE|yes|YES) NO_BROWSER=1 ;; *) NO_BROWSER=0 ;; esac
SCAN_ALL="${ZJNOTE_SCAN_ALL:-0}"
case "${SCAN_ALL}" in 1|true|TRUE|yes|YES) SCAN_ALL=1 ;; *) SCAN_ALL=0 ;; esac
CHECK_ONLY=0
STOP_ONLY=0
VER_ONLY=0
HEALTH_VER_ONLY=0
PRINT_PORTS=0
while [ $# -gt 0 ]; do
  case "$1" in
    --port) PORT="${2:-}"; shift 2 ;;
    --port=*) PORT="${1#*=}"; shift ;;
    --no-browser) NO_BROWSER=1; shift ;;
    # 第 50 轮（B1-05）：复用扫描默认只扫 `.port` + 8788–8792（剪枝：实测全段 43 个端口 ≈3.9s）；
    # 需要找"跑在非常用段"的实例时显式开全段（或 env ZJNOTE_SCAN_ALL=1）。
    --scan-all) SCAN_ALL=1; shift ;;
    # 仅供测试/排障：只打印复用扫描的候选端口（不 spawn python、不起服务）。
    --print-ports) PRINT_PORTS=1; shift ;;
    --check) CHECK_ONLY=1; shift ;;
    --stop) STOP_ONLY=1; shift ;;
    # v1.34.0（第 33 轮·P4）：给 Windows 启动器做"**新旧版本识别**"用（只读、不起服务）。
    # 事故背景：启动器只探"/health 通不通"，于是**旧版本 daemon 会被静默复用** ——
    # 用户看到的是"功能倒退"（页面还是旧代码）。
    --version) VER_ONLY=1; shift ;;
    --health-version) HEALTH_VER_ONLY=1; shift ;;
    --foreground) shift ;;
    # v1.29.0（P8）：Windows 侧用隐藏窗口起服务（`start-hidden.vbs`），
    # 控制台看不见了，输出必须落盘，否则出问题无从排查。
    --log) LOG_ON=1; shift ;;
    # v1.29.0（P8）：**daemon 模式**——起服务后立刻返回（Windows 启动器用它把窗口隐藏）。
    # 必须真脱离会话（`setsid`），否则发起进程一退出，服务就被一起带走（实测过两次）。
    --daemon) DAEMON=1; LOG_ON=1; NO_BROWSER=1; shift ;;
    # 第四十五轮（P0）：分阶段计时。打开后每个阶段打印 `[trace] +Xs <stage>`，
    # 同时落 data/logs/start-trace-<ts>.log —— 没有它就无法判断"双击后那几分钟花在哪"。
    --trace) TRACE=1; shift ;;
    # 第四十五轮（P0）：**一次调用跑完整条启动链**（版本比对+起服务+等就绪+开浏览器），
    # 供 start.bat 用。旧实现要在 Windows 侧串 4–6 次 `wsl.exe`（单次 0.8s 起）。
    --boot) BOOT=1; DAEMON=1; LOG_ON=1; shift ;;
    --no-open) NO_OPEN=1; shift ;;
    -h|--help) sed -n '2,13p' "$0"; exit 0 ;;
    *) echo "未知参数：$1（--help 看用法）"; exit 2 ;;
  esac
done

TRACE="${TRACE:-${ZJNOTE_TRACE:-0}}"
BOOT="${BOOT:-0}"
NO_OPEN="${NO_OPEN:-0}"
_T0="$(date +%s%N 2>/dev/null || echo 0)"
_trace_file=""
t() {
  [ "$TRACE" = "1" ] || return 0
  local now ms
  now="$(date +%s%N 2>/dev/null || echo 0)"
  if [ "$_T0" != "0" ] && [ "$now" != "0" ]; then
    ms=$(( (now - _T0) / 1000000 ))
  else
    ms=0
  fi
  printf '[trace] +%sms %s\n' "$ms" "$1"
  if [ -n "$_trace_file" ]; then printf '[trace] +%sms %s\n' "$ms" "$1" >> "$_trace_file"; fi
}

DATA_DIR="${ZJNOTE_DATA_DIR:-$SELF_DIR/data}"

# --log：把这次启动的全部输出（自检 + 服务日志）落到 data/logs/server-YYYYMMDD.log。
# 隐藏窗口启动时这是**唯一的**排障入口，所以放在参数解析之后、任何输出之前。
if [ "${LOG_ON:-0}" = "1" ] || [ "${ZJNOTE_LOG:-0}" = "1" ]; then
  mkdir -p "$DATA_DIR/logs" 2>/dev/null || true
  LOGFILE="$DATA_DIR/logs/server-$(date +%Y%m%d).log"
  exec > >(tee -a "$LOGFILE") 2>&1
  printf '\n===== %s 启动（pid %s）=====\n' "$(date '+%F %T')" "$$"
fi
if [ "$TRACE" = "1" ]; then
  mkdir -p "$DATA_DIR/logs" 2>/dev/null || true
  _trace_file="$DATA_DIR/logs/start-trace-$(date +%Y%m%d-%H%M%S).log"
  printf '===== %s trace（pid %s）=====\n' "$(date '+%F %T')" "$$" > "$_trace_file" 2>/dev/null || true
fi
t "parse-args（port=${PORT:-auto} daemon=$DAEMON boot=$BOOT）"

PORT_FILE="$DATA_DIR/.port"
PID_FILE="$DATA_DIR/.server.pid"

# ===== 第 50 轮（B1-05）：端口候选集 + **单一 health probe 实现** =====
# 旧代码有 4 份几乎重复的 python probe（--health-version / boot 复用扫描 / ready 轮询 / port_free），
# 每个端口 spawn 一个 python，43 个端口 × 0.35s ≈ 3.9s；ready 轮询还是 `sleep 1` 粒度。
# 现在统一成 `zj_probe` 一个脚本 + 子命令：扫描**并发**、就绪轮询 200ms、端口探测一次 python。
_zj_narrow_ports="8788 8789 8790 8791 8792"

# 剪枝候选：`.port` 记的端口 → 8788–8792 惯用段（顺序即优先级，已去重）。
_ports_pruned() {
  local p seen=" "
  if [ -f "$PORT_FILE" ]; then
    p="$(tr -dc '0-9' < "$PORT_FILE" 2>/dev/null)"
    case "$p" in ''|*[!0-9]*) ;; *) printf '%s\n' "$p"; seen="$seen$p " ;; esac
  fi
  for p in $_zj_narrow_ports; do
    case "$seen" in *" $p "*) ;; *) printf '%s\n' "$p"; seen="$seen$p " ;; esac
  done
}

reuse_candidates() {
  # 复用扫描的候选端口，**顺序即优先级**：
  #   ① 显式 --port（用户点名的最优先）② data/.port（上次用的；旧行为要求复用前先看它）
  #   ③ 8788–8792 惯用段 ④ 只有 --scan-all / ZJNOTE_SCAN_ALL=1 才追加全段 8788–8830
  local p seen=" "
  case "${PORT:-}" in
    ''|*[!0-9]*) ;;
    *) printf '%s\n' "$PORT"; seen="$seen$PORT " ;;
  esac
  if [ -f "$PORT_FILE" ]; then
    p="$(tr -dc '0-9' < "$PORT_FILE" 2>/dev/null)"
    case "$p" in
      ''|*[!0-9]*) ;;
      *) case "$seen" in *" $p "*) ;; *) printf '%s\n' "$p"; seen="$seen$p " ;; esac ;;
    esac
  fi
  for p in $_zj_narrow_ports; do
    case "$seen" in *" $p "*) ;; *) printf '%s\n' "$p"; seen="$seen$p " ;; esac
  done
  if [ "${SCAN_ALL:-0}" = "1" ]; then
    for p in $(seq 8788 8830); do
      case "$seen" in *" $p "*) ;; *) printf '%s\n' "$p"; seen="$seen$p " ;; esac
    done
  fi
}

# 唯一的 health/端口 probe 实现（python 侧脚本，stdin 传入；$@ 是子命令参数）。
#   zj_probe alive   <port>                  健康且 ok → 0
#   zj_probe scan    <timeout> <port>...     并发探，按给定顺序打印首个命中 "version port build"
#   zj_probe wait    <port> <pid|-> <secs>   200ms 粒度等到就绪；成功打印耗时毫秒；2=进程已退出
#   zj_probe free    <port>                  端口可 bind → 0
#   zj_probe firstfree <port>...             打印第一个可 bind 的端口（一次 python 扫全候选）
zj_probe() {
  "$PY" - "$@" <<'PYPROBE'
import json
import os
import socket
import sys
import time

BASE = "http://127.0.0.1:{}/api/v1/health"
BASE_READY = "http://127.0.0.1:{}/api/v1/ready"


def health(port, timeout):
    # 惰性 import：free/firstfree/classify 是热路径（--check、pick_port），不该为 urllib 付启动税
    import urllib.request
    # v1.54.0：优先轻量 /ready（不做 COUNT/预算，避免与 FTS 预热争用导致 90s 未就绪）；
    # 旧服务端没有 /ready（404）时回退 /health，兼容存量实例。
    for _tpl in (BASE_READY, BASE):
        try:
            with urllib.request.urlopen(_tpl.format(port), timeout=timeout) as r:
                d = json.loads(r.read().decode("utf-8", "replace"))
        except Exception:
            continue
        if isinstance(d, dict) and d.get("ok"):
            return d
    return None


def bindable(port):
    s = socket.socket()
    try:
        # 必须带 SO_REUSEADDR（uvicorn 会设它）：刚停过服务时端口可能还在 TIME_WAIT。
        try:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        except OSError:
            pass
        s.bind(("127.0.0.1", int(port)))
        return True
    except OSError:
        return False
    finally:
        s.close()


def cmd_alive(argv):
    return 0 if health(int(argv[0]), 1.5) else 1


def cmd_scan(argv):
    from concurrent.futures import ThreadPoolExecutor
    timeout = float(argv[0])
    ports = [int(x) for x in argv[1:]]
    if not ports:
        return 1
    hits = {}
    with ThreadPoolExecutor(max_workers=min(16, len(ports))) as ex:
        futs = [(p, ex.submit(health, p, timeout)) for p in ports]
        for p, f in futs:
            try:
                hits[p] = f.result()
            except Exception:
                hits[p] = None
    for p in ports:                       # 按传入顺序（=优先级）取首个命中
        d = hits.get(p)
        if d is not None:
            print("%s %d %s" % (str(d.get("version") or ""), p, str(d.get("build") or "")))
            return 0
    return 1


def cmd_wait(argv):
    port = int(argv[0])
    pid = 0 if (len(argv) < 2 or argv[1] in ("-", "", "0")) else int(argv[1])
    timeout = float(argv[2]) if len(argv) > 2 else 90.0
    t0 = time.monotonic()
    while True:
        if health(port, 0.3):
            print(int((time.monotonic() - t0) * 1000))
            return 0
        if pid:
            try:
                os.kill(pid, 0)
            except OSError:
                print(int((time.monotonic() - t0) * 1000))
                return 2
        if time.monotonic() - t0 >= timeout:
            print(int((time.monotonic() - t0) * 1000))
            return 1
        time.sleep(0.2)                   # 第 50 轮：200ms 粒度（旧实现 sleep 1）


def cmd_classify(argv):
    """0 = 活着且是 zjnote；1 = 空闲可 bind；2 = 被别的程序占着。一次进程判完，省两次 spawn。"""
    port = int(argv[0])
    if health(port, 1.0):
        return 0
    if bindable(port):
        return 1
    return 2


def cmd_free(argv):
    return 0 if bindable(int(argv[0])) else 1


def cmd_firstfree(argv):
    for p in argv:
        if bindable(int(p)):
            print(p)
            return 0
    return 1


CMDS = {"alive": cmd_alive, "scan": cmd_scan, "wait": cmd_wait, "classify": cmd_classify,
        "free": cmd_free, "firstfree": cmd_firstfree}
if len(sys.argv) < 2 or sys.argv[1] not in CMDS:
    sys.stderr.write("zj_probe: unknown mode\n")
    sys.exit(64)
sys.exit(CMDS[sys.argv[1]](sys.argv[2:]))
PYPROBE
}

# 仅供测试/排障：只打印复用扫描的候选端口（复用_candidates 是"单实例复用"的关键，
# 所以给它一个不 spawn python、不起服务的可断言出口）。放在这里可以完全不依赖 PY/依赖。
if [ "${PRINT_PORTS:-0}" = "1" ]; then
  reuse_candidates
  exit 0
fi

say()  { printf '%s\n' "$*"; }
ok()   { printf '  \033[32m✓\033[0m %s\n' "$*"; }
bad()  { printf '  \033[31m✗\033[0m %s\n' "$*"; }
warn() { printf '  \033[33m!\033[0m %s\n' "$*"; }

if [ "$STOP_ONLY" = "1" ]; then
  # v1.30.0（P0）：**停止不能只看 pid 文件**。实测：多次 `--daemon`（含测试）会把 pid 文件覆盖成
  # 某个已经退出的 pid，于是 `--stop` 报"已停止"而**旧进程仍然占着 8788** ——
  # 用户看到的现象就是"改了代码像没生效""重启才恢复""还有后台任务在跑"（本机实测曾同时残留 4 个）。
  # 现在按三条线索找：① pid 文件；② **端口占用者**（`data/.port` 里记的那个端口）；
  # ③ 本目录起的所有 `zjnote serve`（按 /proc/<pid>/cwd 判定，避免误杀别人的进程）。
  _stopped_any=0
  _pids=""
  [ -f "$PID_FILE" ] && _pids="$(cat "$PID_FILE" 2>/dev/null)"
  if [ -f "$PORT_FILE" ]; then
    _port="$(cat "$PORT_FILE" 2>/dev/null)"
    if [ -n "$_port" ] && command -v ss >/dev/null 2>&1; then
      _pids="$_pids $(ss -ltnp 2>/dev/null | grep ":$_port " | sed -n 's/.*pid=\([0-9]*\).*/\1/p')"
    fi
  fi
  # 直接读 /proc（**不用 `ps | grep`**：实测 grep 的模式串会匹配到调用者自己的命令行，
  # 于是 `--stop` 把自己也杀了 —— 真踩过一次）。
  # v1.31.0（第 30 轮）：**去掉 PPid==1 这条限制**。实测（2026-11-13）本机同时残留 3 个
  # `zjnote serve`（8788/8789/8791），它们的 PPid 是 1083/121194 —— 都是"父 shell 还活着"的
  # 非孤儿进程，于是旧规则**一个都没杀到**，`--stop` 报"已停止"而 8788 上仍是旧代码：
  # 这正是"改了代码像没生效 / 浏览器连的是老进程"的机制性来源。
  # 现在的判据是 **cmdline + cwd**（都能精确归属到本目录），再用"祖先链"排除自己：
  # 把自己和所有祖先 pid 放进白名单，绝不误杀调用者 shell。
  _skip=" $$ "
  _cur="$$"
  while [ -n "$_cur" ] && [ "$_cur" != "0" ] && [ "$_cur" != "1" ]; do
    _cur="$(awk '{print $4}' "/proc/$_cur/stat" 2>/dev/null)"
    [ -z "$_cur" ] && break
    _skip="$_skip$_cur "
  done
  _self_real="$(readlink -f "$SELF_DIR" 2>/dev/null || printf '%s' "$SELF_DIR")"
  for _d in /proc/[0-9]*; do
    _p="${_d#/proc/}"
    case "$_skip" in *" $_p "*) continue ;; esac
    _cl="$(tr '\0' ' ' < "$_d/cmdline" 2>/dev/null)"
    case "$_cl" in *"-m zjnote serve"*) ;; *) continue ;; esac
    case "$_cl" in *python*) ;; *) continue ;; esac
    _cwd="$(readlink -f "$_d/cwd" 2>/dev/null)"
    if [ "$_cwd" = "$_self_real" ] || [ "$_cwd" = "$SELF_DIR" ]; then
      _pids="$_pids $_p"
    fi
  done
  for _p in $(printf '%s\n' $_pids | sort -u); do
    if [ -n "$_p" ] && kill "$_p" 2>/dev/null; then
      say "已停止（pid $_p）"; _stopped_any=1
    fi
  done
  sleep 1
  for _p in $(printf '%s\n' $_pids | sort -u); do
    [ -n "$_p" ] && kill -0 "$_p" 2>/dev/null && kill -9 "$_p" 2>/dev/null
  done
  rm -f "$PID_FILE"
  [ "$_stopped_any" = "1" ] || say "没有找到本目录启动的服务"
  exit 0
fi

export PYTHONPATH="$SELF_DIR:${ZJNOTE_DEPS_DIR:-$SELF_DIR/.pylibs}${PYTHONPATH:+:$PYTHONPATH}"
export ZJNOTE_HOME="$SELF_DIR"

PY=""
pick_python() {
  for c in python3 python3.13 python3.12 python3.11 python; do
    if command -v "$c" >/dev/null 2>&1; then
      if "$c" -c 'import sys; raise SystemExit(0 if sys.version_info>=(3,11) else 1)' 2>/dev/null; then
        PY="$c"; return 0
      fi
    fi
  done
  return 1
}

# v1.34.0（P4）：**只读查询**分支必须放在 `PY` 解析之后（否则 `PY` 未绑定，脚本直接报错退出）。
if ! pick_python >/dev/null 2>&1; then
  [ "$VER_ONLY" = "1" ] && { echo "unknown"; exit 0; }
  [ "$HEALTH_VER_ONLY" = "1" ] && exit 1
fi

if [ "$VER_ONLY" = "1" ]; then
  "$PY" -c 'import zjnote; print(zjnote.__version__)' 2>/dev/null || echo "unknown"
  exit 0
fi

if [ "$HEALTH_VER_ONLY" = "1" ]; then
  # 读 `.port`/候选端口 → 打印**正在运行的那个服务**的版本（没有服务则退出 1）
  #
  # ⚠️ v1.34.0（P4）实测坑：`data/.port` 会与真实监听**不一致**（本机实测文件写 8789、
  # 实际服务在 8788 —— 一次"端口被占→自动换号"之后就再没人回写）。只信 `.port` 会让
  # 启动器误判"没有服务在跑"，进而起第二个 daemon。所以这里探的是**候选端口集合**
  # （`.port` + 8788–8792；`--scan-all` 全段），不是只看 `.port`。
  # 第 50 轮（B1-05）：**复用 zj_probe scan**（与 --boot 复用扫描/就绪轮询同一实现），
  # 不再各写一份 python probe；并发探测，43 个端口 ≈0.4s（旧串行 1.5s/端口）。
  _hv_ports="$(reuse_candidates 2>/dev/null)" || _hv_ports=""
  [ -n "$_hv_ports" ] || exit 1
  # shellcheck disable=SC2086
  _hv="$(zj_probe scan 0.35 $_hv_ports 2>/dev/null)" || exit 1
  [ -n "${_hv%% *}" ] || exit 1        # 没有 version 字段 ⇒ 不是 zjnote（或太旧）
  # 空格分隔：Windows 侧 `for /f "tokens=1,2,3"` 直接吃（cmd 对制表符很挑）
  printf '%s\n' "$_hv"
  exit 0
fi

deps_ok() {
  "$PY" - >/dev/null 2>&1 <<'PYCHK'
import importlib
for m in ("fastapi", "uvicorn", "pdfplumber", "pypdfium2", "pypdf"):
    importlib.import_module(m)
PYCHK
}

# 第 50 轮（B1-05）：这两个薄封装只是 zj_probe 的别名 —— 全脚本**只有一份** health/端口
# probe 实现（旧实现这里各写一份 python heredoc，每个端口 spawn 一个 python）。
port_free()  { zj_probe free  "$1" >/dev/null 2>&1; }
port_alive() { zj_probe alive "$1" >/dev/null 2>&1; }

say "zjnote 启动器"
say "  目录：$SELF_DIR"

if ! pick_python; then
  bad "找不到 Python 3.11+（试过 python3/python3.11/3.12/3.13）"
  say "  → WSL 里执行：sudo apt install -y python3 python3-venv"
  exit 3
fi
ok "Python $("$PY" -c 'import platform;print(platform.python_version())' 2>/dev/null)  ($PY)"
t "pick-python（$PY）"

_deps_dir="${ZJNOTE_DEPS_DIR:-$SELF_DIR/.pylibs}"
_stamp="$_deps_dir/.deps-stamp"
_want_stamp="$( (cat "$SELF_DIR/requirements.txt" 2>/dev/null; "$PY" -V 2>&1) | sha1sum 2>/dev/null | cut -c1-16)"
if [ -f "$_stamp" ] && [ "$(cat "$_stamp" 2>/dev/null)" = "$_want_stamp" ] && [ -d "$_deps_dir" ]; then
  ok "运行依赖就绪（戳记命中，跳过导入探测）"
  t "deps-check（戳记命中）"
  _deps_fast=1
fi
if [ "${_deps_fast:-0}" != "1" ] && { [ ! -d "$_deps_dir" ] || ! deps_ok; }; then
  warn "运行依赖未就绪，正在安装到 .pylibs（首次约 1–2 分钟，请勿关闭窗口）…"
  if ! "$PY" -m pip install -q --disable-pip-version-check --upgrade --target "$_deps_dir" -r requirements.txt; then
    bad "依赖安装失败"
    say "  → 可手动执行：$PY -m pip install --target $_deps_dir -r requirements.txt"
    exit 4
  fi
  deps_ok || { bad "依赖装完仍无法导入，请检查 .pylibs"; exit 4; }
fi
ok "运行依赖就绪"
printf '%s' "$_want_stamp" > "$_stamp" 2>/dev/null || true
t "deps-check（目录 $_deps_dir）"

if [ ! -d "$SELF_DIR/papers" ]; then
  warn "没找到 papers/ 目录——启动后界面会是空的"
fi
if [ -z "${DEEPSEEK_API_KEY:-}" ]; then
  warn "未设置 DEEPSEEK_API_KEY：浏览/检索/笔记可用；AI 问答·翻译·综述不可用"
fi

pick_port() {
  local want="${1:-}" freeport="" cands
  if [ -n "$want" ] && port_free "$want"; then printf '%s' "$want"; return 0; fi
  [ -n "$want" ] && warn "端口 $want 被占用，自动换端口" >&2
  # 第 50 轮：先扫剪枝候选（`.port` → 8788–8792），不够再按需扩到 8788–8830。
  # 一次 python 里按顺序 bind 探测（旧写法每端口 spawn 一个 python，43 段 ≈1.7s）。
  cands="$(_ports_pruned) $(seq 8788 8830)"
  # shellcheck disable=SC2086
  freeport="$(zj_probe firstfree $cands 2>/dev/null)" || return 1
  [ -n "$freeport" ] || return 1
  printf '%s' "$freeport"
}

if [ "$CHECK_ONLY" = "1" ]; then
  TMP_PORT="$(pick_port "$PORT" 2>/dev/null)" || { bad "8788–8830 无空闲端口"; exit 5; }
  ok "端口可用：$TMP_PORT"
  # v1.43.1（D38）：**配置体检**。用户遇到过"双击后一切正常，但设置页两个来源都写着（已停用）"——
  # 启动器当时只查 Python/依赖/端口，从不看"有没有可用来源"。这里补上，缺什么就直说。
  "$PY" - "$TMP_PORT" <<'PYCFG' 2>/dev/null || true
import json, sys
from pathlib import Path
own_port = sys.argv[1]
root = Path.cwd()
cfg = {}
for cand in (root / "zjnote.json",):
    if cand.is_file():
        try:
            cfg = json.loads(cand.read_text(encoding="utf-8"))
        except Exception:
            print("  ! zjnote.json 解析失败（配置可能被写坏）")
provs = cfg.get("providers") or {}
if not provs:
    print("  ! 没有配置任何模型来源（providers 为空）")
else:
    enabled = [k for k, v in provs.items() if (v or {}).get("enabled")]
    for k, v in provs.items():
        base = str((v or {}).get("base_url") or "")
        if not (v or {}).get("enabled"):
            print(f"  - 来源 {k} 处于停用状态（设置页会显示「已停用」）")
        if base and str(own_port) in base and "127.0.0.1" in base:
            print(f"  ! 来源 {k} 的 base_url 指向本机 {own_port}（指向服务自己，必然连不上）：{base}")
    if not enabled:
        print("  ! 所有模型来源都已停用 —— 问答/翻译会用不了（设置页勾选「启用」并保存）")
    else:
        print(f"  ✓ 可用来源：{', '.join(enabled)}")
PYCFG
  ok "自检通过（本机可用 ./start.sh 启动）"
  exit 0
fi

# ===== 第 50 轮（B1-05）：**单实例复用** + 浏览器后台并行 =====
# 旧行为（MC-11 实测缺陷）：`--boot` 的复用扫描被 `[ -z "$PORT" ]` 短路 ⇒ 带 `--port` 时
# **跳过复用扫描**，端口被占就自动换号再起**第二个实例**（实测：8891 存活时又起了 8788，
# 两个 daemon 同时活，浏览器可能连到另一个）。现在：
#   · 复用扫描**无条件先跑**（`.port` + 8788–8792；`--scan-all` 才扫 8788–8830 全段）；
#     命中同版本 → 复用，不再起第二个实例；
#   · 显式 `--port` 收紧语义：该端口是 zjnote（同版本）→ 复用；被**别的程序**占着 →
#     明确报错（exit 6），**绝不换号**；该端口空闲 → 尊重用户指定（门禁/性能探针要"指定端口起新实例"）。
open_browser() {
  [ "${NO_BROWSER:-0}" = "1" ] && return 0
  # 第 51 轮（用户现场："双击 start.bat 只出 READY，网页没打开"）：
  # **WSL 里必须优先走 Windows interop**（cmd.exe start / PowerShell Start-Process）。
  # 旧顺序把 `sensible-browser` 排在前面：本机装了它（无图形会话），它**退出码 0 却没开任何窗口**，
  # 函数就 `&& return 0` 提前返回 —— 浏览器永远不出现。图形会话（WSLg）用 wslview/xdg-open 才可靠；
  # 判据是 `$DISPLAY/$WAYLAND_DISPLAY` 是否存在，而不是"命令存在"。
  if command -v cmd.exe >/dev/null 2>&1; then
    cmd.exe /c start "" "$URL" >/dev/null 2>&1 && return 0
  fi
  if command -v powershell.exe >/dev/null 2>&1; then
    powershell.exe -NoProfile -Command "Start-Process '$URL'" >/dev/null 2>&1 && return 0
  fi
  if [ -n "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ]; then
    for opener in wslview xdg-open sensible-browser; do
      if command -v "$opener" >/dev/null 2>&1; then
        "$opener" "$URL" >/dev/null 2>&1 && return 0
      fi
    done
  fi
  "$PY" -c 'import sys,webbrowser; webbrowser.open(sys.argv[1])' "$URL" >/dev/null 2>&1 || true
}

open_browser_bg() {
  # 第 50 轮：浏览器**后台并行**打开 —— 不阻塞 ZJNOTE_READY，失败也不影响退出码。
  # 旧实现串行调用 opener（WSL 里 `cmd.exe start` 最坏 ~6s），READY 被一起拖慢。
  # 三个 fd 全部重定向，避免后台子进程占着 stdout 管道（start.bat 用 for /f 读 READY）。
  [ "${NO_OPEN:-0}" = "1" ] && return 0
  [ "${NO_BROWSER:-0}" = "1" ] && return 0
  [ -n "${URL:-}" ] || return 0
  ( open_browser ) </dev/null >/dev/null 2>&1 &
  disown 2>/dev/null || true
  t "browser-issued（后台）"
  return 0
}

reuse_scan() {
  local ports
  ports="$(reuse_candidates)" || return 1
  [ -n "$ports" ] || return 1
  # 并发探测（旧的串行扫描 43 × 0.35s ≈3.9s）
  # shellcheck disable=SC2086
  zj_probe scan 0.35 $ports 2>/dev/null
}

if [ "$BOOT" = "1" ]; then
  _found=""; _found_ver=""; _found_build="" ; _hit=""; _explicit_free=0
  if [ -n "${PORT:-}" ]; then
    # ① 显式端口：先定性（zjnote？别的程序？空闲？）—— 一次 classify 判完，不猜、不换号
    zj_probe classify "$PORT" >/dev/null 2>&1
    _port_state=$?
    case "$_port_state" in
      0)
        _hit="$(zj_probe scan 1.0 "$PORT" 2>/dev/null)" || _hit=""
        _found_ver="${_hit%% *}"
        _found="$PORT"
        t "reuse-scan（显式端口 $PORT 命中，version=${_found_ver:-?}）"
        ;;
      1)
        _explicit_free=1
        t "reuse-scan（显式端口 $PORT 空闲 → 按指定端口起新实例）"
        ;;
      *)
        bad "端口 $PORT 已被**其他程序**占用（不是 zjnote）"
        say "  → 换个端口：./start.sh --port 8790   或看谁占着：ss -ltnp | grep :$PORT"
        say "  → 第 50 轮起**不再自动换号**：旧行为会起第二个 daemon，浏览器可能连到另一个"
        exit 6
        ;;
    esac
  else
    # ② 无显式端口：**无条件**先扫（旧实现在这里被 `[ -z "$PORT" ]` 短路）
    _hit="$(reuse_scan)" || _hit=""
    if [ -n "$_hit" ]; then
      _found_ver="${_hit%% *}"
      _rest="${_hit#* }"
      _found="${_rest%% *}"
      _found_build="${_hit##* }"
      t "reuse-scan（命中端口 $_found，version=${_found_ver:-?}）"
    else
      t "reuse-scan（候选端口无已有实例）"
    fi
  fi
  if [ -n "$_found" ]; then
    # ===== 第四十七轮（v1.45.1）语义保留：复用前**必须比版本** =====
    # 旧行为：扫到活着的实例就直接复用 —— 哪怕跑的是**旧代码**；而 READY 行里的
    # `version=` 是本地代码的版本，于是"复用了旧进程"看起来像"新版已生效"
    # （用户 2026-11-15 的现场："改完代码像没生效"）。这里先取运行实例自报的版本，
    # 与本仓库版本不一致就先 `--stop` 掉再起新的，并如实打印。
    _my_ver="$( "$PY" -c 'import zjnote;print(zjnote.__version__)' 2>/dev/null || echo unknown)"
    if [ -n "$_found_ver" ] && [ -n "$_my_ver" ] && [ "$_found_ver" != "$_my_ver" ]; then
      say ""
      say "  检测到**旧版本**实例（端口 $_found 是 $_found_ver，本目录是 $_my_ver）→ 先停掉它再起新版本"
      bash "$SELF_DIR/start.sh" --stop >/dev/null 2>&1 || true
      sleep 1
      _found=""                    # 落回"起新实例"分支
      t "stale-restart（$_found_ver → $_my_ver）"
    fi
  fi
  if [ -n "$_found" ]; then
    _url="http://127.0.0.1:$_found/"
    printf '%s\n' "$_found" > "$PORT_FILE" 2>/dev/null || true
    say ""
    say "  已有 zjnote 在运行（端口 $_found），直接复用： $_url"
    URL="$_url"
    t "reuse-existing（$_found）"
    open_browser_bg                 # 后台并行：不阻塞 READY，失败不影响退出码
    _ver="${_found_ver:-$("$PY" -c 'import zjnote; print(zjnote.__version__)' 2>/dev/null || echo unknown)}"
    _pid="$(cat "$PID_FILE" 2>/dev/null || echo 0)"
    printf 'ZJNOTE_READY version=%s port=%s pid=%s url=%s reused=1\n' "$_ver" "$_found" "$_pid" "$_url"
    t "boot-done（reuse）"
    exit 0
  fi
fi

if [ "${_explicit_free:-0}" = "1" ]; then
  CHOSEN="$PORT"                 # 显式端口刚由 classify 确认空闲，不再重复 parse python
else
  CHOSEN="$(pick_port "$PORT")" || { bad "8788–8830 之间没有空闲端口"; exit 5; }
fi
mkdir -p "$DATA_DIR"
printf '%s\n' "$CHOSEN" > "$PORT_FILE"
ok "端口 $CHOSEN（已写入 $PORT_FILE）"
t "pick-port（$CHOSEN）"

URL="http://127.0.0.1:$CHOSEN/"

if port_alive "$CHOSEN"; then
  say ""
  say "  该端口已有 zjnote 在运行，直接使用： $URL"
  t "reuse-running-server"
  open_browser_bg                 # 第 50 轮：后台并行，不阻塞 READY
  if [ "$BOOT" = "1" ]; then
    _ver="$("$PY" -c 'import zjnote; print(zjnote.__version__)' 2>/dev/null || echo unknown)"
    _pid="$(cat "$PID_FILE" 2>/dev/null || echo 0)"
    printf 'ZJNOTE_READY version=%s port=%s pid=%s url=%s reused=1\n' "$_ver" "$CHOSEN" "$_pid" "$URL"
    t "boot-done（reuse）"
  fi
  exit 0
fi


if [ "${DAEMON:-0}" = "1" ]; then
  # ---- daemon 模式：脱离会话起服务，立刻返回（Windows 启动器隐藏窗口用）----
  mkdir -p "$DATA_DIR/logs" 2>/dev/null || true
  DLOG="$DATA_DIR/logs/server-$(date +%Y%m%d).log"
  say ""
  say "  工作台地址：$URL"
  say "  日志：$DLOG"
  say "  停止：./start.sh --stop  或  stop.bat"
  setsid nohup "$PY" -m zjnote serve --host 127.0.0.1 --port "$CHOSEN" \
    >>"$DLOG" 2>&1 &
  DPID=$!
  printf '%s\n' "$DPID" > "$PID_FILE"

  # v1.43.1（D38）：后台模式不再"说一句 started 就退出"。
  # 用户实测：Windows 双击 start.bat 后屏幕只停在 started hidden，网页永远不弹出来。
  # 真因是"起没起来"没有任何人验：daemon 若在 WSL 实例回收 / 端口 / 依赖任一处死掉，
  # 启动器却已经打印成功并退出。现在这里**自己等到健康检查通过**才算成功；
  # 等不到就打印日志尾巴，并**退回前台**（前台进程活在本调用里，客户端不退出，
  # WSL 不会回收实例 ⇒ 页面一定能打开）。
  WAIT_S="${ZJNOTE_READY_TIMEOUT:-90}"
  # 第 50 轮：就绪轮询托管给 zj_probe wait —— **200ms 粒度**（旧实现 `sleep 1` 粒度，
  # 最多白等 1s），且不再每轮 spawn 一个 python。0=就绪 / 1=超时 / 2=进程已退出。
  _wait_ms="$(zj_probe wait "$CHOSEN" "$DPID" "$WAIT_S" 2>/dev/null)"
  _wait_rc=$?
  if [ "$_wait_rc" = "0" ]; then
    ok "服务就绪（pid $DPID，耗时 ${_wait_ms}ms）"
    t "daemon-ready（${_wait_ms}ms）"
    if [ "$BOOT" = "1" ]; then
      # boot 模式：浏览器**后台并行**打开（不阻塞 READY；失败不影响退出码），
      # 然后打印一行机器可读的 READY 供 start.bat 直接读走。
      open_browser_bg
      _ver="$("$PY" -c 'import zjnote; print(zjnote.__version__)' 2>/dev/null || echo unknown)"
      printf 'ZJNOTE_READY version=%s port=%s pid=%s url=%s\n' "$_ver" "$CHOSEN" "$DPID" "$URL"
      t "boot-done"
    fi
    exit 0
  fi
  if [ "$_wait_rc" = "2" ]; then
    warn "后台进程已退出（pid $DPID）"
  else
    warn "后台启动未就绪（等待 ${WAIT_S}s）"
  fi
  warn "——日志最后 12 行："
  tail -12 "$DLOG" 2>/dev/null | sed 's/^/    /'
  warn "改为前台启动（关掉本窗口即停止服务）"
fi

say ""
say "  工作台地址：$URL"
say "  停止：在这个窗口按 Ctrl+C"
say ""


# 关键：后台等健康检查通过，**通过之后**才开浏览器
# 第 50 轮：改用 zj_probe wait（与 --boot 同一条就绪轮询实现，200ms 粒度），
# 不再每轮 spawn 一个 python、也不再整秒 sleep。
(
  if zj_probe wait "$CHOSEN" - 120 >/dev/null 2>&1; then
    printf '  \033[32m✓\033[0m 服务就绪：%s\n' "$URL"
    [ "${NO_OPEN:-0}" = "1" ] || open_browser
    exit 0
  fi
  printf '  \033[33m!\033[0m 120 秒内未通过健康检查，请看上面的报错\n'
) &
WATCHER=$!

cleanup() {
  # daemon 模式下 pid 文件归那个脱离会话的进程所有，前台**不许**删
  [ "${DAEMON:-0}" = "1" ] || rm -f "$PID_FILE"
  kill "${WATCHER:-0}" 2>/dev/null || true
  # v1.34.0（第 33 轮·P4）**真 bug 修复**：旧 cleanup 只删 pid 文件与 watcher，
  # **不停服务进程**。于是"关窗 / Ctrl+C / kill 启动器"之后 `zjnote serve` 会变成孤儿
  # —— 正是用户说的"zjnote 服务依旧没有消失"。自检脚本实测复现（终止启动器后仍剩 1 个进程）。
  if [ -n "${SERVER:-}" ] && kill -0 "$SERVER" 2>/dev/null; then
    kill -TERM "$SERVER" 2>/dev/null || true
    for _ in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20; do
      kill -0 "$SERVER" 2>/dev/null || break
      sleep 0.2
    done
    kill -9 "$SERVER" 2>/dev/null || true
  fi
}
trap cleanup EXIT INT TERM

"$PY" -m zjnote serve --host 127.0.0.1 --port "$CHOSEN" &
SERVER=$!
printf '%s\n' "$SERVER" > "$PID_FILE"
wait "$SERVER"
RC=$?
say ""
say "服务已退出（code=$RC）"
exit "$RC"
