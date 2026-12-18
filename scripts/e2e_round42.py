#!/usr/bin/env python3
"""第四十二轮总控：**一条命令**复跑整轮测试（发布素质要求 §7.4）。

    python3 scripts/e2e_round42.py --all            # 契约 + 对账 + 性能闸门 + 发布素质
    python3 scripts/e2e_round42.py --all --soak     # 再加 90 min 持久性（挂机）
    python3 scripts/e2e_round42.py --contract --unsafe --base http://127.0.0.1:8797

设计原则：
1. **每一步都是一个独立脚本**，本文件只做编排与汇总，不复制逻辑（避免两套口径漂移）；
2. 每步的产物落在 `data/qa/round42/`，最后汇总成 `summary.json` + `summary.md`；
3. 任一步 FAIL 不中断后续步骤（要看到全景），但**最终退出码为 1**。

步骤与产物：

| 步骤 | 脚本 | 产物 |
|---|---|---|
| 契约全量 | `scripts/e2e_contract.py` | `contract*.json` |
| 往返对账 | `scripts/roundtrip_check.py` | `roundtrip.json` |
| 性能闸门 | `scripts/perf_battery.py --gate-paired` | `gate-*.json` |
| 持久性 | `scripts/soak_test.py` | `soak.json` |
| 发布素质 | `scripts/release_quality.py` | `release-quality.json` |
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
QA = ROOT / "data" / "qa" / "round42"
PY = sys.executable


def run(name: str, cmd: list[str], *, timeout: float = 5400.0) -> dict:
    t0 = time.time()
    print(f"\n=== {name} ===\n$ {' '.join(cmd)}", flush=True)
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        rc, out, err = p.returncode, p.stdout, p.stderr
    except subprocess.TimeoutExpired as e:
        rc, out, err = 124, (e.stdout or ""), f"timeout {timeout}s"
    tail = "\n".join((out or "").strip().splitlines()[-18:])
    print(tail, flush=True)
    if rc != 0 and err:
        print("--- stderr ---", flush=True)
        print("\n".join((err or "").strip().splitlines()[-12:]), flush=True)
    return {"step": name, "cmd": cmd, "rc": rc, "seconds": round(time.time() - t0, 1),
            "tail": tail, "stderr_tail": "\n".join((err or "").strip().splitlines()[-12:])}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="第四十二轮总控")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--contract", action="store_true")
    ap.add_argument("--controls", action="store_true", help="L2 控件全量（需要 Playwright/Chromium）")
    ap.add_argument("--roundtrip", action="store_true")
    ap.add_argument("--perf", action="store_true")
    ap.add_argument("--reader", action="store_true", help="L4 阅读器 8 任务×6 类文档（Playwright）")
    ap.add_argument("--soak", action="store_true", help="90 min 持久性（挂机）")
    ap.add_argument("--quality", action="store_true")
    ap.add_argument("--unsafe", action="store_true", help="契约跑写端点（必须指向临时库副本）")
    ap.add_argument("--allow-llm", action="store_true", help="契约连调模型的端点也跑")
    ap.add_argument("--base", default="http://127.0.0.1:8788")
    ap.add_argument("--temp-base", default="http://127.0.0.1:8797", help="临时库副本服务")
    ap.add_argument("--base-arm", default="http://127.0.0.1:8796", help="v1.41.1 基线服务")
    ap.add_argument("--soak-minutes", type=float, default=90.0)
    a = ap.parse_args(argv)
    do_all = a.all or not any([a.contract, a.controls, a.reader, a.roundtrip,
                               a.perf, a.soak, a.quality])
    steps: list[dict] = []
    QA.mkdir(parents=True, exist_ok=True)

    if do_all or a.contract:
        cmd = [PY, str(ROOT / "scripts" / "e2e_contract.py"), "--base",
               a.temp_base if a.unsafe else a.base,
               "--out", str(QA / ("contract-unsafe.json" if a.unsafe else "contract.json"))]
        if a.unsafe:
            cmd.append("--unsafe")
        if a.allow_llm:
            cmd.append("--allow-llm")
        steps.append(run("L1 契约全量", cmd))

    if do_all or a.controls:
        steps.append(run("L2 控件全量",
                         [PY, str(ROOT / "scripts" / "ui_controls.py"),
                          "--base", a.temp_base,
                          "--out", str(QA / "controls.json")], timeout=2400))

    if do_all or a.reader:
        steps.append(run("L4 阅读器逐任务",
                         [PY, str(ROOT / "scripts" / "reader_tasks.py"),
                          "--base", a.temp_base,
                          "--out", str(QA / "perf" / "reader-tasks.json")], timeout=2400))

    if do_all or a.roundtrip:
        steps.append(run("L3 往返对账",
                         [PY, str(ROOT / "scripts" / "roundtrip_check.py"),
                          "--out", str(QA / "roundtrip.json")], timeout=1800))

    if do_all or a.perf:
        steps.append(run("L4 性能闸门（配对三态）",
                         [PY, str(ROOT / "scripts" / "perf_battery.py"), "--gate-paired",
                          "ab-1411-vs-head", "aa-cand"], timeout=1800))

    if a.soak:
        steps.append(run("L5 持久性 soak",
                         [PY, str(ROOT / "scripts" / "soak_test.py"), "--base", a.temp_base,
                          "--minutes", str(a.soak_minutes), "--out", str(QA / "soak.json")],
                         timeout=a.soak_minutes * 60 + 900))

    if do_all or a.quality:
        steps.append(run("L6 发布素质",
                         [PY, str(ROOT / "scripts" / "release_quality.py"),
                          "--base", a.temp_base, "--allow-write",
                          "--out", str(QA / "release-quality.json")], timeout=1800))

    summary = {"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "steps": steps,
               "failed": [s["step"] for s in steps if s["rc"] != 0]}
    (QA / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1),
                                     encoding="utf-8")
    md = ["# 第四十二轮测试汇总", "", f"生成时间：{summary['at']}", "",
          "| 步骤 | 退出码 | 耗时(s) |", "|---|---|---|"]
    for s in steps:
        md.append(f"| {s['step']} | {s['rc']} | {s['seconds']} |")
    md += ["", "## 各步末段输出", ""]
    for s in steps:
        md += [f"### {s['step']}（rc={s['rc']}）", "", "```", s["tail"], "```", ""]
    (QA / "summary.md").write_text("\n".join(md), encoding="utf-8")
    print("\n==== 汇总 ====")
    for s in steps:
        print(f"  {'✓' if s['rc'] == 0 else '✗'} {s['step']}  (rc={s['rc']}, {s['seconds']}s)")
    print(f"→ {QA / 'summary.md'}")
    return 0 if not summary["failed"] else 1


if __name__ == "__main__":
    sys.exit(main())
