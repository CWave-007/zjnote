#!/usr/bin/env python3
"""细水长流式验收编排：一道门一道门地跑，门间留白，结果落盘可续跑。

背景（v1.13.0，用户反馈）：验收脚本把无头 Chrome 用得过于集中，CPU 顶不住。
本脚本把"一次性全跑"拆成：**串行 + 门间停顿 + 每门落盘 + 断点续跑**，配合
`zjnote.qa.render` 里的全局节拍（`ZJ_CHROME_GAP`，两次 Chrome 启动强制间隔）与
profile 复用，构成完整的低占用验收。

用法：
    python3 scripts/qa_accept.py                 # 跑全部门（已通过的门跳过）
    python3 scripts/qa_accept.py --only ui,reader --force
    python3 scripts/qa_accept.py --list
    python3 scripts/qa_accept.py --gap 30 --chrome-gap 3.5

产物：
    data/qa/accept/<version>/<gate>.json   每道门的原始输出 + 退出码 + 耗时
    data/qa/accept/<version>/summary.json 汇总（首尾时间、通过情况）
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PY = sys.executable

# 顺序即执行顺序：先零成本的结构门，再吃 Chrome 的重门，最后跑 UI 门（最重）。
GATES: list[tuple[str, list[str]]] = [
    ("pytest", [PY, "-m", "pytest", "-q"]),
    ("tasks", [PY, "-m", "zjnote", "qa", "tasks"]),
    ("web", [PY, "-m", "zjnote", "qa", "web"]),
    ("para", [PY, "-m", "zjnote", "qa", "para"]),
    ("gold", [PY, "-m", "zjnote", "qa", "gold"]),
    ("release", [PY, "-m", "zjnote", "qa", "release"]),
    ("reader", [PY, "-m", "zjnote", "qa", "reader"]),
    ("ui", [PY, "-m", "zjnote", "qa", "ui"]),
]


def _version() -> str:
    try:
        import zjnote  # noqa: WPS433
        return str(zjnote.__version__)
    except Exception:
        return "dev"


def _outdir(version: str) -> Path:
    d = ROOT / "data" / "qa" / "accept" / version
    d.mkdir(parents=True, exist_ok=True)
    return d


def _env(chrome_gap: float) -> dict:
    env = dict(os.environ)
    env.setdefault("PYTHONPATH", f"{ROOT / '.pylibs'}:{ROOT}")
    env["ZJ_CHROME_GAP"] = f"{chrome_gap}"
    env["PYTHONUNBUFFERED"] = "1"
    # 低优先级：把 Linux 侧门禁进程让给交互使用（Chrome 是 Windows 进程，另由节拍控制）
    return env


def _passed(path: Path) -> bool:
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return False
    if d.get("rc") not in (0, None):
        return False
    return bool(d.get("pass")) if "pass" in d else True


def _summary(outdir: Path) -> dict:
    rows = []
    for name, _ in GATES:
        f = outdir / f"{name}.json"
        if not f.exists():
            rows.append({"gate": name, "state": "missing"})
            continue
        d = json.loads(f.read_text(encoding="utf-8"))
        rows.append({"gate": name, "state": "pass" if _passed(f) else "fail",
                     "rc": d.get("rc"), "seconds": d.get("seconds"),
                     "at": d.get("at")})
    ok = all(r["state"] == "pass" for r in rows)
    return {"version": outdir.name, "pass": ok, "gates": rows,
            "updated": time.strftime("%Y-%m-%d %H:%M:%S")}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default="", help="逗号分隔的门名，缺省=全部")
    ap.add_argument("--force", action="store_true", help="已通过的门也重跑")
    ap.add_argument("--gap", type=float, default=20.0, help="门与门之间停顿（秒）")
    ap.add_argument("--chrome-gap", type=float, default=3.0,
                    help="两次 Chrome 启动的最小间隔（秒，传给 ZJ_CHROME_GAP）")
    ap.add_argument("--list", action="store_true")
    a = ap.parse_args()

    if a.list:
        print("\n".join(f"{n}\t{' '.join(c)}" for n, c in GATES))
        return 0

    only = {s.strip() for s in a.only.split(",") if s.strip()}
    version = _version()
    outdir = _outdir(version)
    env = _env(a.chrome_gap)
    print(f"[accept] version={version} out={outdir} gates={only or 'all'} "
          f"gap={a.gap}s chrome_gap={a.chrome_gap}s", flush=True)

    first = True
    failures: list[str] = []
    for name, cmd in GATES:
        if only and name not in only:
            continue
        f = outdir / f"{name}.json"
        if not a.force and f.exists() and _passed(f):
            print(f"[accept] {name}: 已通过，跳过（--force 可重跑）", flush=True)
            continue
        if not first and a.gap > 0:
            print(f"[accept] 停顿 {a.gap:.0f}s 让 CPU 回落…", flush=True)
            time.sleep(a.gap)
        first = False
        print(f"[accept] {name}: 开始 {time.strftime('%H:%M:%S')}", flush=True)
        t0 = time.time()
        p = subprocess.run(cmd, cwd=str(ROOT), env=env, capture_output=True, text=True)
        secs = round(time.time() - t0, 1)
        out, err = p.stdout or "", p.stderr or ""
        # 各门自己的 JSON 结果夹在 stdout 里；尽量抽出判据（门脚本格式不统一，失败也不影响落盘）
        try:
            body = json.loads(out[out.index("{"):out.rindex("}") + 1])
        except Exception:
            body = {"raw_tail": out[-4000:]}
        rec = {"gate": name, "rc": p.returncode, "seconds": secs,
               "at": time.strftime("%Y-%m-%d %H:%M:%S"),
               "cmd": cmd, "result": body,
               "stderr_tail": err[-2000:]}
        if isinstance(body, dict) and "pass" in body:
            rec["pass"] = bool(body["pass"])
        elif p.returncode == 0 and "failures" in (body if isinstance(body, dict) else {}):
            rec["pass"] = not body.get("failures")
        else:
            rec["pass"] = p.returncode == 0
        f.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
        state = "PASS" if rec["pass"] else "FAIL"
        print(f"[accept] {name}: {state} rc={p.returncode} {secs}s", flush=True)
        if not rec["pass"]:
            failures.append(name)
    summ = _summary(outdir)
    (outdir / "summary.json").write_text(json.dumps(summ, ensure_ascii=False, indent=2),
                                         encoding="utf-8")
    print(json.dumps(summ, ensure_ascii=False, indent=2), flush=True)
    return 0 if not failures and summ["pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
