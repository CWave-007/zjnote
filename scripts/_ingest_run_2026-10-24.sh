#!/bin/bash
# D1+D2' 真实入库 v3（批量预拉取 + 429 长冷却 + exclusions 并集）。外层 stdout 完全重定向。
set -u
cd <repo>/scripts
EXC="exclusions.txt"
{
echo "=== D1 zip1 start $(date '+%H:%M:%S') ==="
python3 ingest_daily.py --zip "<repo>/new/每日文献检索与精读汇总_2026-10-23 15_35_06.zip" --brief --on-dup enrich --exclusions "$EXC" 2>&1
echo "=== D1 rc=$? $(date '+%H:%M:%S') ==="
echo "=== D2' zip2 start $(date '+%H:%M:%S') ==="
python3 ingest_daily.py --zip "<repo>/new/每日文献检索与精读汇总_2026-10-24 18_42_06.zip" --brief --on-dup enrich --exclusions "$EXC" 2>&1
echo "=== D2' rc=$? $(date '+%H:%M:%S') ==="
echo "RUN DONE $(date '+%H:%M:%S')"
} >>/tmp/opencode/ingest_run4.log 2>&1
