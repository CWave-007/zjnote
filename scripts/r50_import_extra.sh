#!/usr/bin/env bash
# 追加 worker（c/d）：同上产品路径，与 a/b 并行，吃满 provider 余量（当前 429 <2%）
set -u
cd <repo>
export PYTHONPATH=<repo>:<repo>/.pylibs
LOG=.work/r50/logs/new100-progress.log
worker() {
  local tag="$1"; local list="$2"; local n=0 ok=0 fail=0
  local plog=".work/r50/logs/new100-${tag}.jsonl"
  while IFS= read -r id; do
    [ -z "$id" ] && continue
    n=$((n+1))
    if python3 - <<PY
import sqlite3,sys
c=sqlite3.connect('file:data/index.sqlite?mode=ro',uri=True)
r=c.execute("select 1 from documents where arxiv like ?", ("$id%",)).fetchone()
sys.exit(0 if r else 1)
PY
    then echo "[$(date +%H:%M:%S)] $tag skip $id" >> "$LOG"; continue; fi
    out=$(timeout 2400 python3 -m zjnote ingest arxiv "$id" --domain auto --note tldr --translate --json 2>&1); rc=$?
    echo "$out" | tail -c 1200 | tr '\n' ' ' > /tmp/out-${tag}.txt
    echo "{\"w\":\"$tag\",\"id\":\"$id\",\"rc\":$rc,\"out\":\"$(cat /tmp/out-${tag}.txt | sed 's/"/\\"/g')\"}" >> "$plog"
    echo "[$(date +%H:%M:%S)] $tag #$n $id rc=$rc" >> "$LOG"
    [ $rc -eq 0 ] && ok=$((ok+1)) || fail=$((fail+1))
  done < "$list"
  echo "[$(date -Is)] $tag done ok=$ok fail=$fail" >> "$LOG"
}
worker c .work/r50/logs/new100-c.txt &
worker d .work/r50/logs/new100-d.txt &
wait
echo "[$(date -Is)] extra workers done" >> "$LOG"
