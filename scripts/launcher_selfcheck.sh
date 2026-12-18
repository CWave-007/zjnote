#!/usr/bin/env bash
# 启动器自检（v1.34.0 / 第 33 轮·P4）：把"关窗即停服 / 单实例 / 版本一致"变成可复跑的检查。
#
# 为什么需要：用户报"start.bat 说启动成功，但 zjnote 服务一直不消失"，而这类问题
# 在 Windows 双击场景里没法用 pytest 复现。这里把**可自动判定的部分**固化：
#   ① `--stop` 之后：0 个 `zjnote serve` 进程、0 个监听 8788–8830；
#   ② `--daemon` 之后：**恰好 1 个**进程，且 `/health` 的 version == 本地代码版本；
#   ③ 前台模式（`--no-browser`）被 SIGTERM 之后：服务随之退出（模拟"关窗"）。
#
# 用法：bash scripts/launcher_selfcheck.sh
# 退出码：0 = 全部通过；1 = 有断言失败（逐条打印）。
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT" || exit 1

fail=0
note() { printf '%s\n' "$*"; }
ok()   { printf '  \033[32m✓\033[0m %s\n' "$*"; }
bad()  { printf '  \033[31m✗\033[0m %s\n' "$*"; fail=1; }

count_serve() { ps -eo cmd | grep -c "[z]jnote serve" || true; }
zjnote_up() {
  # **只认 zjnote**：8788–8830 里"有监听"不等于"有 zjnote"
  # （本机实测 8799 是用户自己的 maas_proxy，按监听数判定会假红）。
  ./start.sh --health-version >/dev/null 2>&1 && echo 1 || echo 0
}

note "== ① stop 之后应当干干净净 =="
./start.sh --stop >/dev/null 2>&1
sleep 2
s=$(count_serve); u=$(zjnote_up)
[ "$s" = "0" ] && ok "没有 zjnote serve 进程" || bad "仍有 $s 个 zjnote serve 进程"
[ "$u" = "0" ] && ok "端口段里没有 zjnote 在应答" || bad "仍有 zjnote 在应答（健康检查通过）"

note "== ② daemon 之后应当恰好 1 个、且版本一致 =="
./start.sh --daemon >/dev/null 2>&1
sleep 10
s=$(count_serve)
[ "$s" = "1" ] && ok "恰好 1 个进程" || bad "进程数 $s（应为 1）"
LOCAL="$(./start.sh --version)"
HEALTH="$(./start.sh --health-version | awk '{print $1}')"
[ -n "$HEALTH" ] && ok "健康检查可读：$HEALTH" || bad "健康检查读不到（服务没起来？）"
[ "$LOCAL" = "$HEALTH" ] && ok "本地版本 == 运行版本（$LOCAL）" || bad "版本不一致：本地 $LOCAL / 运行 $HEALTH"

note "== ③ 前台模式被终止后服务应随之退出（等价于关窗）=="
./start.sh --stop >/dev/null 2>&1
sleep 2
./start.sh --no-browser >/tmp/zjnote_fg_selfcheck.log 2>&1 &
FG_PID=$!
for _ in $(seq 1 40); do
  sleep 1
  [ -n "$(./start.sh --health-version)" ] && break
done
if [ -z "$(./start.sh --health-version)" ]; then
  bad "前台模式 40s 内没起来（看 /tmp/zjnote_fg_selfcheck.log）"
else
  ok "前台模式已就绪（pid $FG_PID）"
  kill -TERM "$FG_PID" 2>/dev/null
  sleep 4
  s=$(count_serve)
  [ "$s" = "0" ] && ok "终止启动器后服务已退出（关窗即停服）" || bad "终止启动器后仍有 $s 个进程（会出现孤儿进程）"
fi

note "== 收尾：不留后台进程 =="
./start.sh --stop >/dev/null 2>&1 || true
sleep 2
s=$(count_serve)
[ "$s" = "0" ] && ok "收尾干净" || bad "收尾仍有 $s 个进程"

note ""
if [ "$fail" = "0" ]; then
  note "启动器自检：全部通过"
else
  note "启动器自检：有失败项（见上）"
fi
exit "$fail"
