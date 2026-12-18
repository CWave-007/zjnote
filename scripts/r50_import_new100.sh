#!/usr/bin/env bash
# R50-B6：新论文 100 篇复现性验证（产品 CLI + zjnote 配置路由=nanhuinfer）
# 前置：等 .work/r50/logs/rebuild-ALL-DONE（存量重建全部完成）
# 并发 2 个 worker（避免 SQLite 写锁互抢与 provider 限流），逐篇 JSON 日志，可断点续跑。
set -u
cd <repo>
export PYTHONPATH=<repo>:<repo>/.pylibs
IDS=.work/r50/logs/new-papers-50.txt
DONE=.work/r50/logs/new100-ALL-DONE
LOG=.work/r50/logs/new100-progress.log
: > "$LOG"
echo "[$(date -Is)] 等待存量重建完成标记…" >> "$LOG"
while [ ! -f .work/r50/logs/rebuild-ALL-DONE ]; do sleep 60; done
echo "[$(date -Is)] 开始导入 50 篇（2 workers；nanhuinfer 并发上限低，先稳后快）" >> "$LOG"

worker() {
  local tag="$1"; local list="$2"
  local plog=".work/r50/logs/new100-${tag}.jsonl"
  local n=0 ok=0 fail=0
  while IFS= read -r id; do
    [ -z "$id" ] && continue
    n=$((n+1))
    if python3 - <<PY
import sqlite3,sys
c=sqlite3.connect('file:data/index.sqlite?mode=ro',uri=True)
r=c.execute("select 1 from documents where arxiv like ?", ("$id%",)).fetchone()
sys.exit(0 if r else 1)
PY
    then
      echo "{\"w\":\"$tag\",\"id\":\"$id\",\"skip\":\"already_in_library\"}" >> "$plog"
      echo "[$(date +%H:%M:%S)] $tag skip $id (已在库)" >> "$LOG"
      continue
    fi
    out=$(timeout 2400 python3 -m zjnote ingest arxiv "$id" --domain auto --note tldr --translate --json 2>&1)
    rc=$?
    echo "$out" | tail -c 1200 | tr '\n' ' ' > /tmp/out-${tag}.txt
    echo "{\"w\":\"$tag\",\"id\":\"$id\",\"rc\":$rc,\"out\":\"$(cat /tmp/out-${tag}.txt | sed 's/"/\\"/g')\"}" >> "$plog"
    echo "[$(date +%H:%M:%S)] $tag #$n $id rc=$rc" >> "$LOG"
    if [ $rc -eq 0 ]; then ok=$((ok+1)); else fail=$((fail+1)); fi
  done < "$list"
  echo "[$(date -Is)] $tag done ok=$ok fail=$fail" >> "$LOG"
}

# 2 workers（各 25 篇）：单进程 gate=4，两进程 8 在飞已接近 nanhuinfer 上限；
# 一旦出现 429，脚本可断点续跑（已完成篇按库内 arxiv 过滤）。
head -n 25 "$IDS" > .work/r50/logs/new50-a.txt
tail -n +26 "$IDS" > .work/r50/logs/new50-b.txt
worker a .work/r50/logs/new50-a.txt &
worker b .work/r50/logs/new50-b.txt &
wait
echo "[$(date -Is)] 50 篇导入结束" >> "$LOG"
touch "$DONE"
