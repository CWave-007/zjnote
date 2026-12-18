#!/usr/bin/env bash
# serve_guard.sh —— zjnote 本地服务探活与自动重启（v1.23.0，R22-①）
#
# 为什么需要（用户第 1 条"系统好像不是很稳定"的一部分）：
#   本机 `python3 -m zjnote serve` 是裸 nohup 起的，没有监督。一旦进程被外部杀掉
#   （被别的会话/系统清理、OOM、误 `pkill`），浏览器看到的就是"连不上本地服务"，
#   在用户眼里等价于"系统坏了"。这个脚本只做一件事：探活，连续失败就重启，并滚日志。
#
# 用法：
#   scripts/serve_guard.sh                 # 前台守护（CTRL+C 停止）
#   nohup scripts/serve_guard.sh > /dev/null 2>&1 &   # 后台守护
#   scripts/serve_guard.sh --status        # 只看当前状态
# 参数：--port 8788 --interval 10 --fails 3 --log-max-mb 20
#
# 设计约束（避免"守护程序自己成为故障源"）：
#   · 只用 curl + pgrep + kill，不引入新依赖；
#   · **探活失败不立刻重启**（默认连续 3 次、间隔 10 s ≈ 30 s），避免"服务正在启动"被误杀；
#   · 重启前先确认端口是否已被别的进程占用：占用但不健康 → 记录并**不**强杀非 zjnote 进程；
#   · 日志超限滚动（保留 1 份 .1），防止长期运行把 data/ 撑大；
#   · 所有动作写 data/qa/serve_guard.log，可审计。

set -u

PORT=8788
INTERVAL=10
FAILS=3
LOG_MAX_MB=20
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SERVE_LOG="$ROOT/data/qa/serve.log"
GUARD_LOG="$ROOT/data/qa/serve_guard.log"
PIDFILE="$ROOT/data/qa/serve_guard.pid"

for arg in "$@"; do
  case "$arg" in
    --status) PORT="${2:-$PORT}"; ACTION=status ;;
    --port=*) PORT="${arg#*=}" ;;
    --interval=*) INTERVAL="${arg#*=}" ;;
    --fails=*) FAILS="${arg#*=}" ;;
    --log-max-mb=*) LOG_MAX_MB="${arg#*=}" ;;
  esac
done
ACTION="${ACTION:-run}"

mkdir -p "$ROOT/data/qa"
log() { printf '[%s] %s\n' "$(date '+%F %T')" "$*" >> "$GUARD_LOG"; }

healthy() {
  curl -fsS --max-time 5 "http://127.0.0.1:${PORT}/api/v1/health" > /dev/null 2>&1
}

server_pids() { pgrep -f "python3 -m zjnote serve --port ${PORT}" || true; }

rotate() {
  local mb
  mb=$(( $(stat -c%s "$SERVE_LOG" 2>/dev/null || echo 0) / 1048576 ))
  if [ "$mb" -ge "$LOG_MAX_MB" ]; then
    mv -f "$SERVE_LOG" "$SERVE_LOG.1" 2>/dev/null || true
    log "已滚动日志（${mb}MB → serve.log.1）"
  fi
}

start_server() {
  rotate
  ( cd "$ROOT" && PYTHONPATH="$ROOT/.pylibs" nohup python3 -m zjnote serve --port "$PORT" \
      >> "$SERVE_LOG" 2>&1 & )
  local i
  for i in $(seq 1 30); do
    sleep 1
    if healthy; then
      log "服务已启动（${i}s 内探活成功，port=${PORT}）"
      return 0
    fi
  done
  log "服务启动后 30s 内仍探活失败，等下一轮"
  return 1
}

case "$ACTION" in
  status)
    if healthy; then
      echo "healthy  port=$PORT  pid=$(server_pids | tr '\n' ' ')"
      exit 0
    fi
    echo "unhealthy port=$PORT  pid=$(server_pids | tr '\n' ' ')"
    exit 1
    ;;
esac

# 单实例：**用目录做锁**（mkdir 是原子的；pidfile 有"读-写竞态"，实测能起两个守护，
# 两个守护互相当成"不健康"去杀对方的服务，反而制造故障）。
LOCKDIR="$ROOT/data/qa/.serve_guard.lock"
if ! mkdir "$LOCKDIR" 2>/dev/null; then
  holder="$(cat "$LOCKDIR/pid" 2>/dev/null || echo '?')"
  if [ "$holder" != "?" ] && kill -0 "$holder" 2>/dev/null; then
    echo "已有守护进程在跑（pid=$holder）；如需重启先 kill $holder" >&2
    exit 1
  fi
  log "发现陈旧锁（pid=$holder 已不在），接管"
  rm -rf "$LOCKDIR"
  mkdir "$LOCKDIR" 2>/dev/null || { echo "无法获取锁：$LOCKDIR" >&2; exit 1; }
fi
echo $$ > "$LOCKDIR/pid"
echo $$ > "$PIDFILE"
cleanup() { log "守护进程收到退出信号，停止"; rm -rf "$LOCKDIR"; rm -f "$PIDFILE"; exit 0; }
trap cleanup INT TERM
log "守护启动：port=$PORT interval=${INTERVAL}s fails=$FAILS root=$ROOT"

bad=0
while true; do
  if healthy; then
    [ "$bad" -gt 0 ] && log "探活恢复正常（失败计数清 0）"
    bad=0
  else
    bad=$((bad + 1))
    log "探活失败 ${bad}/${FAILS}"
    if [ "$bad" -ge "$FAILS" ]; then
      pids="$(server_pids | tr '\n' ' ')"
      if [ -n "${pids// /}" ]; then
        log "进程在但探活失败，先停止：pid=${pids}"
        kill $pids 2>/dev/null || true
        sleep 3
        pids2="$(server_pids | tr '\n' ' ')"
        [ -n "${pids2// /}" ] && { kill -9 $pids2 2>/dev/null || true; sleep 1; }
      fi
      start_server || true
      bad=0
    fi
  fi
  sleep "$INTERVAL"
done
