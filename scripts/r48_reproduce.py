#!/usr/bin/env python3
"""第四十八轮 P1-11b · G-REPRO 可复现门（一条命令 + 证据 JSON）。

背景：v1.45.1 的"九类快照一致 / 127 页指纹零漂移"证据链隔天必红（N-01）。
根因是快照把"动态状态量"（今日用量、jobs 残留、跨日日期、库计数）固进了 digest（已由 P0-2 修），
以及"证据链只有人肉跑的五条命令、没有可对比的机读证据"。本脚本把"可复现"固化成：

    python3 scripts/r48_reproduce.py --quick            # 日常/CI：快照双跑 + 指纹 check
    python3 scripts/r48_reproduce.py                    # 全量（多跑 G1 pytest + 发布面状态）
    python3 scripts/r48_reproduce.py --baseline <上次 repro.json>   # 两次运行的可复现对比

编排，不复制逻辑
----------------
本脚本**不实现**任何快照/指纹算法，只以子进程调用既有脚本并解析其 JSON/退出码：

  ① G1  `pytest tests -q -o addopts=""`                        （--quick / --skip-pytest 跳过）
  ② G2  `scripts/round47_snapshot.py --check` **跑两次**        （两次 digest 必须相同 = 确定性）
  ③ G3  `scripts/fingerprint.py --check <fp baseline>`          （127 页行为指纹 vs R47 基线）
  ④     `scripts/r48_release_audit.py --json --no-write`        （发布面状态，只记录不判红）
  ⑤     环境指纹（Python/OS/依赖版本/库规模/当前时间/9p 标志）

可复现判据（`--baseline` 对比时）
--------------------------------
* **阻断（blocking）**：G2 九类 digest、G2 双跑确定性、G3 指纹 digest/pages、G1 pass/fail 状态、
  环境稳定面（Python/OS/挂载类型/依赖版本/仓库根）——任一不同即"不可复现"，exit 1；
* **不阻断（soft，只列出）**：pytest 计数（加了测试就会变，这是"代码变了"不是"不可复现"）、
  库规模/时间/负载（库状态本就会变）、发布面 PASS/WARN/FAIL 计数（P0/P1 正在改）、git HEAD。
  这条分级是 N-01 的教训：把"库状态/测试数"当阻断条件就会隔天必红。

产物：`.work/r48/evidence/repro-<ts>.json`（结构化证据）+ `repro-<ts>.md`（人读摘要）
      + `repro-<ts>.log`（各步原始输出）

退出码：``0`` = 可复现（全绿）/ ``1`` = 不可复现（有阻断差异）/ ``2`` = 证据不完整或脚本自身异常。
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EVIDENCE_DIR = ROOT / ".work" / "r48" / "evidence"
SCHEMA = "zjnote.r48-repro/1"
GATE = "G-REPRO"

SNAPSHOT = "scripts/round47_snapshot.py"
FINGERPRINT = "scripts/fingerprint.py"
RELEASE_AUDIT = "scripts/r48_release_audit.py"
MANIFEST = "tests/golden/round47/MANIFEST.json"
FP_BASELINE = ".work/os_deploy/fp_r47_final.json"
SNAP_WORK = Path("/tmp/zjnote-r48-repro")

DEFAULT_TIMEOUTS = {"pytest": 1800, "snapshot": 1200, "fingerprint": 2400, "audit": 300}

# 环境稳定面里"允许变化"的键（换内核/换机器不算不可复现，属于环境告警）
ENV_SOFT_KEYS = {"os.release"}


# --------------------------------------------------------------------------- #
# 纯函数（tests/test_round48_repro.py 直接单测，无 I/O）
# --------------------------------------------------------------------------- #

_SNAP_SECTION = re.compile(
    r"^\[snap\]\s+(S\d+\w*)\s+(\w+)\s+n=\s*(\d+)\s+digest=(\S+)\s+\(([\d.]+)s\)\s*$")
_SNAP_CHECK_OK = re.compile(r"^([✓✗])\s+(S\d+\w*)\s+(\w+)：一致（(\d+) 项）")
_SNAP_CHECK_BAD = re.compile(
    r"^([✓✗])\s+(S\d+\w*)\s+(\w+)：digest 不同（基线 (\S+) / 现在 (\S+)）")
_SNAP_CHECK_MISSING = re.compile(r"^✗\s+缺基线：(.+)$")
_SNAP_TOTAL = re.compile(r"^\[snap\]\s+总耗时\s+([\d.]+)s")
_SNAP_SUMMARY_OK = re.compile(r"^全部一致\s*$")
_SNAP_SUMMARY_BAD = re.compile(r"^(\d+)\s+类不一致\s*$")

# pytest 汇总行："1 failed, 519 passed, 2 warnings in 12.34s"
_PYTEST_KEYS = ("passed", "failed", "skipped", "xfailed", "xpassed", "deselected", "warnings")


def parse_pytest_output(text: str) -> dict:
    """解析 `pytest -q` 输出 → {"counts": {...}, "collected": int|None, "failed_collect": bool}。"""
    counts: dict[str, int] = {}
    for key in _PYTEST_KEYS:
        m = re.search(rf"(\d+)\s+{key}\b", text)
        if m:
            counts[key] = int(m.group(1))
    m = re.search(r"(\d+)\s+errors?\b", text)
    if m:
        counts["errors"] = int(m.group(1))
    collected = None
    m = re.search(r"collected\s+(\d+)\s+items?", text)
    if m:
        collected = int(m.group(1))
    if collected is None:
        m = re.search(r"(\d+)\s+passed", text)     # 兼容没有 "collected" 行的输出
        if m:
            collected = int(m.group(1))
    return {"counts": counts, "collected": collected,
            "failed_collect": bool(re.search(r"errors?\s+during collection", text))}


def parse_snapshot_output(text: str) -> dict:
    """解析 `round47_snapshot.py --check` 的 stdout。

    返回 {"sections": {name: {kind,count,digest,elapsed_s}},
          "checks": {name: {ok, baseline_digest, current_digest}},
          "summary": {ok: bool|None, bad: int|None},
          "missing_baselines": [...], "elapsed_s": float|None}
    """
    sections: dict[str, dict] = {}
    checks: dict[str, dict] = {}
    missing: list[str] = []
    summary: dict = {"ok": None, "bad": None}
    elapsed = None
    for line in text.splitlines():
        line = line.strip()
        m = _SNAP_SECTION.match(line)
        if m:
            kind, name, n, digest, sec = m.groups()
            sections[name] = {"kind": kind, "count": int(n), "digest": digest,
                              "elapsed_s": float(sec)}
            continue
        m = _SNAP_CHECK_OK.match(line)
        if m:
            flag, _kind, name, _n = m.groups()
            checks[name] = {"ok": flag == "✓", "baseline_digest": None, "current_digest": None}
            continue
        m = _SNAP_CHECK_BAD.match(line)
        if m:
            flag, _kind, name, base_d, cur_d = m.groups()
            checks[name] = {"ok": False, "baseline_digest": base_d, "current_digest": cur_d}
            continue
        m = _SNAP_CHECK_MISSING.match(line)
        if m:
            missing.append(m.group(1).strip())
            continue
        m = _SNAP_TOTAL.match(line)
        if m:
            elapsed = float(m.group(1))
            continue
        if _SNAP_SUMMARY_OK.match(line):
            summary = {"ok": True, "bad": 0}
            continue
        m = _SNAP_SUMMARY_BAD.match(line)
        if m:
            summary = {"ok": False, "bad": int(m.group(1))}
    return {"sections": sections, "checks": checks,
            "summary": summary, "missing_baselines": missing, "elapsed_s": elapsed}


def _flatten(obj: dict, prefix: str = "") -> dict:
    """把嵌套 dict 摊平成 {"a.b.c": 值}（用于环境稳定面逐键比对；列表按 JSON 串比较）。"""
    out: dict = {}
    for k, v in (obj or {}).items():
        key = f"{prefix}{k}"
        if isinstance(v, dict):
            out.update(_flatten(v, f"{key}."))
        elif isinstance(v, list):
            out[key] = json.dumps(v, ensure_ascii=False, sort_keys=True)
        else:
            out[key] = v
    return out


def _diff(sev: str, key: str, baseline, current, why: str) -> dict:
    return {"severity": sev, "key": key, "baseline": baseline, "current": current, "why": why}


def _section_digests(steps: dict) -> dict:
    """把 snapshot.runs[i].sections 摊平成 {"run0.s1_layout": digest, ...}。"""
    out: dict = {}
    snap = (steps or {}).get("snapshot") or {}
    for idx, run in enumerate(snap.get("runs") or []):
        for name, item in ((run or {}).get("sections") or {}).items():
            out[f"run{idx}.{name}"] = (item or {}).get("digest")
    return out


def compare_runs(baseline: dict, current: dict) -> dict:
    """纯函数：对比两次 repro 证据（"可复现对比"）。

    返回 {"ok": bool, "blocking": [...], "soft": [...], "compared": [...]}。
    `blocking` 非空即 exit 1；`soft` 只列出不判红（见模块 docstring 的判据）。
    """
    b = baseline.get("steps") or {}
    c = current.get("steps") or {}
    blocking: list[dict] = []
    soft: list[dict] = []

    # ---- ① G1 pytest ----
    pb, pc = b.get("pytest") or {}, c.get("pytest") or {}
    sb, sc = pb.get("status"), pc.get("status")
    if sb and sc:
        if sb == "skipped" or sc == "skipped":
            if sb != sc:
                soft.append(_diff("soft", "pytest.status", sb, sc, "运行模式不同（一快一全），非不可复现"))
        elif sb != sc:
            blocking.append(_diff("blocking", "pytest.status", sb, sc, "G1 通过/失败状态变化"))
    cb, cc = pb.get("counts") or {}, pc.get("counts") or {}
    for key in sorted(set(cb) | set(cc)):
        if cb.get(key) != cc.get(key):
            soft.append(_diff("soft", f"pytest.counts.{key}", cb.get(key), cc.get(key),
                              "测试数变化 = 代码/测试变了，不是不可复现（N-01 教训）"))

    # ---- ② G2 快照双跑 + 九类 digest ----
    snb, snc = b.get("snapshot") or {}, c.get("snapshot") or {}
    if snb.get("status") and snc.get("status") and snb.get("status") != snc.get("status"):
        blocking.append(_diff("blocking", "snapshot.status", snb.get("status"), snc.get("status"),
                              "G2 快照结论变化"))
    for key in ("deterministic", "all_match_golden"):
        if snb.get(key) != snc.get(key):
            blocking.append(_diff("blocking", f"snapshot.{key}", snb.get(key), snc.get(key),
                                  "G2 确定性/基线一致性变化"))
    db, dc = _section_digests(b), _section_digests(c)
    for key in sorted(set(db) | set(dc)):
        if db.get(key) != dc.get(key):
            blocking.append(_diff("blocking", f"snapshot.{key}", db.get(key), dc.get(key),
                                  "九类快照 digest 变化 → 快照不可复现"))

    # ---- ③ G3 行为指纹 ----
    fb, fc = b.get("fingerprint") or {}, c.get("fingerprint") or {}
    for key in ("digest", "pages"):
        if fb.get(key) != fc.get(key):
            blocking.append(_diff("blocking", f"fingerprint.{key}", fb.get(key), fc.get(key),
                                  "127 页指纹变化 → 行为不可复现"))
    if fb.get("status") and fc.get("status") and fb.get("status") != fc.get("status"):
        if "skipped" in (fb.get("status"), fc.get("status")):
            soft.append(_diff("soft", "fingerprint.status", fb.get("status"), fc.get("status"),
                              "一次运行跳过了指纹检查"))
        else:
            blocking.append(_diff("blocking", "fingerprint.status", fb.get("status"),
                                  fc.get("status"), "G3 指纹结论变化"))

    # ---- ④ 发布面审计（只记录，不判红）----
    ab = ((b.get("release_audit") or {}).get("summary") or {})
    ac = ((c.get("release_audit") or {}).get("summary") or {})
    for key in sorted(set(ab) | set(ac)):
        if ab.get(key) != ac.get(key):
            soft.append(_diff("soft", f"release_audit.summary.{key}", ab.get(key), ac.get(key),
                              "发布面状态变化（P0/P1 正在改），不判红"))

    # ---- ⑤ 环境指纹：稳定面阻断 / 易变面只列出 ----
    eb = ((b.get("env") or {}).get("stable")) or {}
    ec = ((c.get("env") or {}).get("stable")) or {}
    flat_b, flat_c = _flatten(eb), _flatten(ec)
    for key in sorted(set(flat_b) | set(flat_c)):
        if flat_b.get(key) == flat_c.get(key):
            continue
        sev = "soft" if key in ENV_SOFT_KEYS else "blocking"
        why = ("内核/OS 版本变化，环境告警" if sev == "soft"
               else "环境稳定面变化（Python/OS/依赖/挂载/仓库根）→ 不是同一运行环境")
        (blocking if sev == "blocking" else soft).append(
            _diff(sev, f"env.stable.{key}", flat_b.get(key), flat_c.get(key), why))
    for area in ("volatile", "code"):
        fa = _flatten((b.get("env") or {}).get(area) or {})
        fc2 = _flatten((c.get("env") or {}).get(area) or {})
        for key in sorted(set(fa) | set(fc2)):
            if fa.get(key) != fc2.get(key):
                soft.append(_diff("soft", f"env.{area}.{key}", fa.get(key), fc2.get(key),
                                  "库规模/时间/负载/代码 HEAD 本就会变"))

    # ---- 模式差异（quick vs full）----
    if baseline.get("mode") != current.get("mode"):
        soft.append(_diff("soft", "mode", baseline.get("mode"), current.get("mode"),
                          "一快一全，步骤集合不同"))
    if not current.get("complete", True) or not baseline.get("complete", True):
        soft.append(_diff("soft", "complete", baseline.get("complete"), current.get("complete"),
                          "上一次/本次证据不完整（有步骤被显式跳过或失败）"))

    return {"ok": not blocking, "blocking": blocking, "soft": soft,
            "compared": ["pytest", "snapshot", "fingerprint", "release_audit", "env"]}


def build_verdict(steps: dict) -> dict:
    """纯函数：单次运行的判定（不给 --baseline 时用）。

    G1/G2/G3 任一不通过 → blocking；显式跳过（--skip-*）→ 记录 incomplete；
    发布面审计只记录；环境指纹恒定通过。
    """
    blocking: list[dict] = []
    soft: list[dict] = []
    incomplete: list[str] = []

    pytest_ = steps.get("pytest") or {}
    if pytest_.get("status") == "fail":
        blocking.append(_diff("blocking", "pytest.status", "pass", "fail", "G1 pytest 红"))
    elif pytest_.get("status") == "skipped" and pytest_.get("skip_reason") not in ("quick",):
        incomplete.append("pytest")

    snap = steps.get("snapshot") or {}
    if snap.get("status") == "pass":
        if not snap.get("deterministic"):
            blocking.append(_diff("blocking", "snapshot.deterministic", True, False,
                                  "快照连跑两次 digest 不同 → 快照自身不确定"))
        if not snap.get("all_match_golden"):
            blocking.append(_diff("blocking", "snapshot.all_match_golden", True, False,
                                  "快照与 golden 基线不一致"))
        changed = snap.get("changed_sections") or []
        if changed:
            blocking.append(_diff("blocking", "snapshot.changed_sections", [], changed,
                                  "九类快照有类不一致"))
    elif snap.get("status") == "fail":
        blocking.append(_diff("blocking", "snapshot.status", "pass", snap.get("status"),
                              "G2 快照门红"))
    elif snap.get("status") == "skipped":
        incomplete.append("snapshot")

    fp = steps.get("fingerprint") or {}
    if fp.get("status") == "fail":
        blocking.append(_diff("blocking", "fingerprint.status", "pass", "fail", "G3 指纹漂移"))
    elif fp.get("status") == "skipped":
        incomplete.append("fingerprint")

    audit = steps.get("release_audit") or {}
    if audit.get("status") == "recorded" and (audit.get("summary") or {}).get("fail"):
        soft.append(_diff("soft", "release_audit.summary.fail", 0,
                          (audit.get("summary") or {}).get("fail"),
                          "发布面仍有 FAIL（P0/P1 未完），本门只记录不判红"))

    return {"ok": not blocking and not incomplete, "blocking": blocking, "soft": soft,
            "incomplete": incomplete}


# --------------------------------------------------------------------------- #
# 环境指纹（I/O，但只读、秒级）
# --------------------------------------------------------------------------- #

def _mount_info(path: Path) -> dict:
    """找 path 所在挂载点的 fstype（9p 是 WSL 访问 /mnt/e 的判据）。"""
    best = {"point": "", "type": "unknown"}
    try:
        with open("/proc/mounts", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                parts = line.split()
                if len(parts) < 3:
                    continue
                point, fstype = parts[1], parts[2]
                if str(path).startswith(point) and len(point) >= len(best["point"]):
                    best = {"point": point, "type": fstype}
    except OSError:
        pass
    return best


def _declared_deps() -> list[str]:
    try:
        import tomllib
        data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 - 环境指纹不允许因解析失败而中断
        return []
    project = data.get("project") or {}
    raw = list(project.get("dependencies") or [])
    for group in (project.get("optional-dependencies") or {}).values():
        raw += list(group or [])
    names: list[str] = []
    for spec in raw:
        name = re.split(r"[<>=!~;\[\s]", str(spec).strip(), maxsplit=1)[0].strip()
        if name and name not in names:
            names.append(name)
    return names


def _installed_versions(names: list[str]) -> dict:
    import importlib.metadata as md
    pylibs = str(ROOT / ".pylibs")
    added = False
    if pylibs not in sys.path:
        sys.path.insert(0, pylibs)
        added = True
    out: dict = {}
    try:
        for name in names:
            try:
                out[name] = md.version(name)
            except Exception:  # noqa: BLE001
                out[name] = None
    finally:
        if added:
            try:
                sys.path.remove(pylibs)
            except ValueError:
                pass
    return out


def _library_scale() -> dict:
    """库规模：只读 index.sqlite 的计数（9p 上 count 很快；失败不中断）。"""
    db = ROOT / "data" / "index.sqlite"
    if not db.exists():
        return {"error": "data/index.sqlite 不存在"}
    import sqlite3
    out: dict = {}
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=5)
        try:
            for table in ("documents", "page_layout", "chunks", "notes"):
                try:
                    out[table] = con.execute(f"select count(*) from {table}").fetchone()[0]
                except Exception:  # noqa: BLE001
                    out[table] = None
        finally:
            con.close()
    except Exception as exc:  # noqa: BLE001
        return {"error": f"{type(exc).__name__}: {exc}"}
    try:
        out["index_sqlite_mb"] = round(db.stat().st_size / 1024 / 1024, 1)
    except OSError:
        pass
    return out


def _git_info() -> dict:
    out: dict = {}
    for key, cmd in (("head", ["git", "rev-parse", "--short", "HEAD"]),
                     ("branch", ["git", "rev-parse", "--abbrev-ref", "HEAD"]),
                     ("dirty_files", ["git", "status", "--porcelain"])):
        try:
            proc = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True,
                                  encoding="utf-8", errors="replace", timeout=30)
            if key == "dirty_files":
                out[key] = len([ln for ln in proc.stdout.splitlines() if ln.strip()])
            else:
                out[key] = proc.stdout.strip() or None
        except Exception:  # noqa: BLE001
            out[key] = None
    return out


def _utc_offset_min(when: datetime) -> int | None:
    """本地时区相对 UTC 的分钟偏移（None 表示取不到）。"""
    offset = when.utcoffset()
    return None if offset is None else int(offset.total_seconds() // 60)


def collect_env() -> dict:
    mount = _mount_info(ROOT)
    stable = {
        "root": str(ROOT),
        "python": {
            "version": platform.python_version(),
            "implementation": platform.python_implementation(),
            "executable": sys.executable,
        },
        "os": {
            "system": platform.system(),
            "release": platform.release(),
            "machine": platform.machine(),
        },
        "mount": {"point": mount["point"], "type": mount["type"], "is_9p": mount["type"] == "9p"},
        "deps": _installed_versions(_declared_deps()),
    }
    now = datetime.now().astimezone()
    try:
        loadavg = [round(x, 2) for x in os.getloadavg()]
    except OSError:
        loadavg = None
    volatile = {
        "now": now.isoformat(timespec="seconds"),
        "tzname": now.tzname(),
        "utc_offset_min": _utc_offset_min(now),
        "loadavg": loadavg,
        "library": _library_scale(),
    }
    return {"stable": stable, "volatile": volatile, "code": _git_info()}


# --------------------------------------------------------------------------- #
# 子进程编排
# --------------------------------------------------------------------------- #

class StepLog:
    """收集各步原始输出，最后统一落 `.log`（不在 stdout 刷屏）。"""

    def __init__(self) -> None:
        self.chunks: list[str] = []

    def add(self, title: str, cmd: list[str], run: dict) -> None:
        self.chunks.append("=" * 78)
        self.chunks.append(f"$ {' '.join(cmd)}   (exit={run.get('returncode')}, "
                           f"{run.get('duration_s')}s)")
        self.chunks.append("-" * 78)
        self.chunks.append(run.get("stdout") or "")
        if run.get("stderr"):
            self.chunks.append("--- stderr ---")
            self.chunks.append(run["stderr"])
        self.chunks.append("")

    def text(self) -> str:
        return "\n".join(self.chunks)


def run_cmd(cmd: list[str], timeout: int) -> dict:
    t0 = time.time()
    try:
        proc = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=timeout)
        return {"returncode": proc.returncode, "stdout": proc.stdout or "",
                "stderr": proc.stderr or "", "timed_out": False,
                "duration_s": round(time.time() - t0, 1)}
    except subprocess.TimeoutExpired as exc:
        out = exc.stdout if isinstance(exc.stdout, str) else (exc.stdout or b"").decode(
            "utf-8", "replace")
        err = exc.stderr if isinstance(exc.stderr, str) else (exc.stderr or b"").decode(
            "utf-8", "replace")
        return {"returncode": 124, "stdout": out or "", "stderr": (err or "") + f"\n超时 {timeout}s",
                "timed_out": True, "duration_s": round(time.time() - t0, 1)}
    except Exception as exc:  # noqa: BLE001 - 编排层必须给出可读原因
        return {"returncode": 127, "stdout": "", "stderr": f"{type(exc).__name__}: {exc}",
                "timed_out": False, "duration_s": round(time.time() - t0, 1)}


def step_pytest(mode: str, skip: bool, timeout: int, log: StepLog) -> dict:
    if skip:
        return {"status": "skipped", "skip_reason": "flag", "counts": {}, "collected": None}
    if mode == "quick":
        return {"status": "skipped", "skip_reason": "quick", "counts": {}, "collected": None}
    cmd = [sys.executable, "-m", "pytest", "tests", "-q", "-o", "addopts="]
    run = run_cmd(cmd, timeout)
    log.add("G1 pytest", cmd, run)
    parsed = parse_pytest_output(run["stdout"] + "\n" + run["stderr"])
    ok = run["returncode"] == 0 and parsed["counts"].get("failed", 0) == 0 \
        and parsed["counts"].get("errors", 0) == 0
    return {"status": "pass" if ok else "fail", "returncode": run["returncode"],
            "counts": parsed["counts"], "collected": parsed["collected"],
            "timed_out": run["timed_out"], "duration_s": run["duration_s"], "command": cmd}


def step_snapshot(ts: str, timeout: int, log: StepLog) -> dict:
    runs: list[dict] = []
    for idx in (1, 2):
        out_dir = SNAP_WORK / ts / f"snap-run{idx}"
        cmd = [sys.executable, SNAPSHOT, "--check", "--out", str(out_dir)]
        run = run_cmd(cmd, timeout)
        log.add(f"G2 snapshot run{idx}", cmd, run)
        parsed = parse_snapshot_output(run["stdout"])
        for name, item in parsed["sections"].items():
            chk = parsed["checks"].get(name) or {}
            item["ok"] = chk.get("ok")
        runs.append({"returncode": run["returncode"], "timed_out": run["timed_out"],
                     "duration_s": run["duration_s"], "sections": parsed["sections"],
                     "checks": parsed["checks"], "summary": parsed["summary"],
                     "missing_baselines": parsed["missing_baselines"],
                     "elapsed_s": parsed["elapsed_s"]})
    digests = [{k: v.get("digest") for k, v in (run.get("sections") or {}).items()}
               for run in runs]
    deterministic = bool(digests[0]) and digests[0] == digests[1]
    all_match = all(run["returncode"] == 0 for run in runs) and \
        all((run.get("summary") or {}).get("ok") is not False for run in runs)
    changed = sorted({name for run in runs
                      for name, item in (run.get("sections") or {}).items()
                      if item.get("ok") is False})
    if not digests[0]:
        status = "error"
    elif deterministic and all_match:
        status = "pass"
    else:
        status = "fail"
    return {"status": status, "deterministic": deterministic,
            "all_match_golden": all_match, "runs": runs,
            "changed_sections": changed,
            "baseline_digests": _manifest_digests(),
            "command": [sys.executable, SNAPSHOT, "--check", "--out", "<tmp>/snap-run{1,2}"]}


def _manifest_digests() -> dict:
    """从 MANIFEST 读九类 baseline digest（只读数据，不复制快照逻辑）。"""
    try:
        doc = json.loads((ROOT / MANIFEST).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {name: (sec or {}).get("digest")
            for name, sec in (doc.get("sections") or {}).items()}


def step_fingerprint(ts: str, baseline: str, timeout: int, log: StepLog) -> dict:
    out_path = SNAP_WORK / ts / "fp-check.json"
    cmd = [sys.executable, FINGERPRINT, "--check", "--baseline", str(baseline),
           "--out", str(out_path)]
    run = run_cmd(cmd, timeout)
    log.add("G3 fingerprint", cmd, run)
    cur: dict = {}
    try:
        cur = json.loads(Path(out_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cur = {}
    base: dict = {}
    try:
        base = json.loads((ROOT / baseline if not os.path.isabs(str(baseline))
                           else Path(baseline)).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        base = {}
    status = "pass" if run["returncode"] == 0 else ("fail" if run["returncode"] == 1 else "error")
    return {"status": status, "returncode": run["returncode"],
            "digest": cur.get("digest"), "baseline_digest": base.get("digest"),
            "pages": cur.get("pages"), "baseline_pages": base.get("pages"),
            "changed_pages": sum(1 for k in (cur.get("items") or {})
                                 if (cur.get("items") or {}).get(k)
                                 != (base.get("items") or {}).get(k)),
            "timed_out": run["timed_out"], "duration_s": run["duration_s"],
            "baseline": str(baseline), "command": cmd}


def step_release_audit(ts: str, mode: str, skip: bool, timeout: int, log: StepLog) -> dict:
    if skip:
        return {"status": "skipped", "skip_reason": "flag"}
    if mode == "quick":
        return {"status": "skipped", "skip_reason": "quick"}
    cmd = [sys.executable, RELEASE_AUDIT, "--json", "--no-write"]
    run = run_cmd(cmd, timeout)
    log.add("release audit", cmd, run)
    doc: dict = {}
    try:
        doc = json.loads(run["stdout"])
    except (ValueError, TypeError):
        doc = {}
    return {"status": "recorded" if doc else "unparsed", "returncode": run["returncode"],
            "summary": doc.get("summary") or {},
            "baseline": {k: (doc.get("baseline") or {}).get(k)
                         for k in ("version", "tag", "head", "branch")},
            "duration_s": run["duration_s"], "command": cmd}


# --------------------------------------------------------------------------- #
# 组装 / 渲染
# --------------------------------------------------------------------------- #

def _resolve_repro_verdict(doc: dict, comparison: dict | None) -> dict:
    """单次判定 + 两次对比 → 最终 verdict。"""
    verdict = doc.get("verdict") or {}
    blocking = list(verdict.get("blocking") or [])
    soft = list(verdict.get("soft") or [])
    incomplete = list(verdict.get("incomplete") or [])
    if comparison is not None:
        blocking += comparison.get("blocking") or []
        soft += comparison.get("soft") or []
        ok = not blocking and not incomplete
    else:
        ok = not blocking and not incomplete
    return {"ok": ok, "blocking": blocking, "soft": soft, "incomplete": incomplete,
            "complete": not incomplete}


def print_summary(doc: dict, comparison: dict | None = None, path: str | None = None) -> None:
    steps = doc.get("steps") or {}
    print("=" * 78)
    print(f"G-REPRO 可复现门（{doc.get('mode')}）  {doc.get('started_at')}")
    print("=" * 78)
    py = steps.get("pytest") or {}
    print(f"① G1 pytest        {py.get('status', '?'):8s} "
          f"{py.get('counts') or ''} {('%.1fs' % py['duration_s']) if py.get('duration_s') else ''}")
    sn = steps.get("snapshot") or {}
    secs = len((sn.get("runs") or [{}])[0].get("sections") or {}) if sn.get("runs") else 0
    print(f"② G2 快照双跑      {sn.get('status', '?'):8s} determinism={sn.get('deterministic')} "
          f"golden={sn.get('all_match_golden')} {secs}/9 类")
    if sn.get("changed_sections"):
        print(f"   不一致的类：{', '.join(sn['changed_sections'])}")
    fp = steps.get("fingerprint") or {}
    print(f"③ G3 行为指纹      {fp.get('status', '?'):8s} digest={fp.get('digest')} "
          f"({fp.get('pages')}/{fp.get('baseline_pages')} 页)")
    au = steps.get("release_audit") or {}
    if au.get("summary"):
        s = au["summary"]
        print(f"④ 发布面审计       recorded  PASS {s.get('pass')} / WARN {s.get('warn')} / "
              f"FAIL {s.get('fail')}（不判红）")
    else:
        print(f"④ 发布面审计       {au.get('status', '?')}")
    env = steps.get("env") or {}
    stab = env.get("stable") or {}
    print(f"⑤ 环境指纹         python {stab.get('python', {}).get('version')} | "
          f"{stab.get('mount', {}).get('type')} @ {stab.get('mount', {}).get('point')}")
    print("-" * 78)
    if comparison is not None:
        print(f"两次运行对比：阻断差异 {len(comparison.get('blocking') or [])} 项 / "
              f"非阻断 {len(comparison.get('soft') or [])} 项")
        for d in (comparison.get("blocking") or [])[:10]:
            print(f"  ✗ {d['key']}：基线 {d['baseline']} / 现在 {d['current']}  ({d['why']})")
    verdict = doc.get("verdict") or {}
    for d in verdict.get("blocking") or []:
        print(f"  ✗ {d['key']}：{d['why']}（{d['baseline']} → {d['current']}）")
    if verdict.get("incomplete"):
        print(f"  ？证据不完整，被跳过：{', '.join(verdict['incomplete'])}（待补采）")
    if verdict.get("ok"):
        print("结论：可复现 ✓（G1/G2/G3 全绿，快照双跑一致，指纹零漂移）")
    elif verdict.get("incomplete"):
        print("结论：不可判定 —— 证据不完整，待补采后重跑")
    else:
        print("结论：不可复现 ✗（见上方阻断差异）")
    if path:
        print(f"证据：{path}")


def render_markdown(doc: dict) -> str:
    steps = doc.get("steps") or {}
    verdict = doc.get("verdict") or {}
    cmp_ = doc.get("comparison")
    env = steps.get("env") or {}
    stab = env.get("stable") or {}
    py = steps.get("pytest") or {}
    sn = steps.get("snapshot") or {}
    fp = steps.get("fingerprint") or {}
    au = steps.get("release_audit") or {}
    lines = [f"# G-REPRO 可复现证据（{doc.get('mode')}）", ""]
    lines.append(f"- 开始/结束：`{doc.get('started_at')}` → `{doc.get('finished_at')}`"
                 f"（{doc.get('duration_s')}s）")
    lines.append(f"- 结论：**{'可复现 ✓' if verdict.get('ok') else ('不可判定 ？' if verdict.get('incomplete') else '不可复现 ✗')}**")
    lines.append(f"- 证据 JSON：`{doc.get('artifacts', {}).get('json')}`")
    lines.append("")
    lines.append("## 步骤")
    lines.append("")
    lines.append("| 步骤 | 状态 | 关键量 | 说明 |")
    lines.append("|---|---|---|---|")
    lines.append(f"| ① G1 pytest | {py.get('status')} | {py.get('counts') or '—'} | "
                 f"{'--quick 跳过' if py.get('skip_reason') else ''} |")
    lines.append(f"| ② G2 快照双跑 | {sn.get('status')} | deterministic={sn.get('deterministic')}, "
                 f"golden={sn.get('all_match_golden')} | 两次 digest 相同才可复现 |")
    lines.append(f"| ③ G3 行为指纹 | {fp.get('status')} | digest=`{fp.get('digest')}` "
                 f"({fp.get('pages')} 页) | vs `{fp.get('baseline')}` |")
    if au.get("summary"):
        s = au["summary"]
        lines.append(f"| ④ 发布面审计 | recorded | PASS {s.get('pass')} / WARN {s.get('warn')} / "
                     f"FAIL {s.get('fail')} | 只记录不判红 |")
    else:
        lines.append(f"| ④ 发布面审计 | {au.get('status')} | — | 只记录不判红 |")
    lines.append(f"| ⑤ 环境指纹 | ok | python {stab.get('python', {}).get('version')} / "
                 f"{stab.get('mount', {}).get('type')} | 稳定面参与阻断比对 |")
    lines.append("")
    lines.append("## 判据")
    lines.append("")
    lines.append("阻断（任一不同即不可复现）：G2 九类 digest、G2 双跑确定性、G3 指纹 digest/pages、"
                 "G1 pass/fail、环境稳定面（Python/OS/依赖/挂载/仓库根）。")
    lines.append("")
    lines.append("非阻断（只列出）：pytest 计数、库规模/时间/负载、发布面审计计数、git HEAD。"
                 "理由：测试数会因新增测试而变、库状态本就会变——把这两类当阻断条件就是 N-01 的"
                 "\"隔天必红\"。")
    lines.append("")
    if cmp_ is not None:
        lines.append("## 两次运行对比")
        lines.append("")
        lines.append(f"- 阻断差异：{len(cmp_.get('blocking') or [])} 项")
        for d in cmp_.get("blocking") or []:
            lines.append(f"  - ✗ `{d['key']}`：基线 `{d['baseline']}` ≠ 现在 `{d['current']}`（{d['why']}）")
        lines.append(f"- 非阻断差异：{len(cmp_.get('soft') or [])} 项")
        for d in (cmp_.get("soft") or [])[:30]:
            lines.append(f"  - `{d['key']}`：基线 `{d['baseline']}` → 现在 `{d['current']}`")
        lines.append("")
    if verdict.get("incomplete"):
        lines.append("## 待补采")
        lines.append("")
        lines.append("被显式跳过的步骤：" + ", ".join(verdict["incomplete"]))
        lines.append("")
    lines.append("## 复跑命令")
    lines.append("")
    lines.append("```bash")
    lines.append("cd <repo>")
    lines.append("python3 scripts/r48_reproduce.py --quick      # 日常/CI（快照双跑 + 指纹）")
    lines.append("python3 scripts/r48_reproduce.py              # 全量（+ pytest + 发布面审计）")
    lines.append("python3 scripts/r48_reproduce.py --baseline <上次 repro-*.json>   # 两次对比")
    lines.append("```")
    lines.append("")
    return "\n".join(lines)


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="第四十八轮 G-REPRO 可复现门（编排既有脚本，不复制逻辑）",
        epilog="退出码：0=可复现 / 1=不可复现 / 2=证据不完整或脚本自身异常")
    ap.add_argument("--quick", action="store_true",
                    help="日常/CI：只跑 G2 快照双跑 + G3 指纹（不跑 pytest，不跑发布面审计）")
    ap.add_argument("--baseline", default="", help="既有 repro JSON，做两次运行的可复现对比")
    ap.add_argument("--fp-baseline", default=FP_BASELINE,
                    help=f"指纹基线（默认 {FP_BASELINE}）")
    ap.add_argument("--out", default="", help="证据 JSON 路径（默认 .work/r48/evidence/repro-<ts>.json）")
    ap.add_argument("--timeout-mult", type=float, default=1.0,
                    help="各步子进程超时倍数（9p/门禁繁忙时可调大，默认 1.0）")
    ap.add_argument("--skip-pytest", action="store_true", help="跳过 G1（证据将不完整）")
    ap.add_argument("--skip-snapshot", action="store_true", help="跳过 G2（证据将不完整）")
    ap.add_argument("--skip-fingerprint", action="store_true", help="跳过 G3（证据将不完整）")
    ap.add_argument("--skip-audit", action="store_true", help="跳过发布面审计（记录项，可跳）")
    ap.add_argument("--dry-run", action="store_true", help="只打印执行计划与命令，不跑子进程")
    ap.add_argument("--no-write", action="store_true", help="不落盘（只打印）")
    ap.add_argument("--json", action="store_true", help="把证据 JSON 打到 stdout")
    args = ap.parse_args(argv)

    mode = "quick" if args.quick else "full"
    now = datetime.now().astimezone()
    ts = now.strftime("%Y%m%dT%H%M%S")
    out_json = Path(args.out) if args.out else EVIDENCE_DIR / f"repro-{ts}.json"
    log_path = out_json.with_suffix(".log")
    md_path = out_json.with_suffix(".md")
    timeouts = {k: int(v * args.timeout_mult) for k, v in DEFAULT_TIMEOUTS.items()}

    plan = [
        ("① G1 pytest", [sys.executable, "-m", "pytest", "tests", "-q", "-o", "addopts="],
         args.skip_pytest or mode == "quick"),
        ("② G2 快照双跑", [sys.executable, SNAPSHOT, "--check"], args.skip_snapshot),
        ("③ G3 指纹", [sys.executable, FINGERPRINT, "--check", "--baseline", args.fp_baseline],
         args.skip_fingerprint),
        ("④ 发布面审计", [sys.executable, RELEASE_AUDIT, "--json", "--no-write"],
         args.skip_audit or mode == "quick"),
        ("⑤ 环境指纹", ["<in-process>"], False),
    ]
    if args.dry_run:
        print("G-REPRO 执行计划（--dry-run，不跑子进程）")
        print(f"  模式：{mode}；超时倍数：{args.timeout_mult}；证据：{out_json}")
        for title, cmd, skipped in plan:
            flag = "SKIP" if skipped else "RUN "
            print(f"  [{flag}] {title}: {' '.join(cmd)}")
        if args.baseline:
            print(f"  [对比] 基线：{args.baseline}")
        print(f"  [基线] MANIFEST：{MANIFEST}；指纹基线：{args.fp_baseline}")
        return 0

    log = StepLog()
    doc: dict = {
        "schema": SCHEMA, "gate": GATE, "mode": mode, "root": str(ROOT),
        "started_at": now.isoformat(timespec="seconds"),
        "steps": {},
    }
    t0 = time.time()
    try:
        doc["steps"]["pytest"] = step_pytest(mode, args.skip_pytest, timeouts["pytest"], log)
        if args.skip_snapshot:
            doc["steps"]["snapshot"] = {"status": "skipped", "skip_reason": "flag",
                                        "deterministic": None, "all_match_golden": None,
                                        "runs": [], "changed_sections": []}
        else:
            doc["steps"]["snapshot"] = step_snapshot(ts, timeouts["snapshot"], log)
        doc["steps"]["fingerprint"] = (
            {"status": "skipped", "skip_reason": "flag"}
            if args.skip_fingerprint else
            step_fingerprint(ts, args.fp_baseline, timeouts["fingerprint"], log))
        doc["steps"]["release_audit"] = step_release_audit(
            ts, mode, args.skip_audit, timeouts["audit"], log)
        env = collect_env()
        env["status"] = "ok"
        doc["steps"]["env"] = env
    except Exception as exc:  # noqa: BLE001
        print(f"[repro] 脚本自身异常：{type(exc).__name__}: {exc}", file=sys.stderr)
        return 2

    finished = datetime.now().astimezone()
    doc["finished_at"] = finished.isoformat(timespec="seconds")
    doc["duration_s"] = round(time.time() - t0, 1)
    doc["verdict"] = build_verdict(doc["steps"])

    comparison = None
    if args.baseline:
        base_path = Path(args.baseline)
        if not base_path.is_absolute():
            base_path = ROOT / base_path
        try:
            baseline_doc = json.loads(base_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            print(f"[repro] 基线不可读：{base_path}（{type(exc).__name__}: {exc}）", file=sys.stderr)
            return 2
        comparison = compare_runs(baseline_doc, doc)
        doc["comparison"] = {"baseline": str(base_path), **comparison}
        doc["verdict"] = _resolve_repro_verdict(doc, comparison)
        doc["verdict"]["complete"] = not (doc["verdict"].get("incomplete") or [])
    else:
        doc["verdict"] = _resolve_repro_verdict(doc, None)

    doc["artifacts"] = {"json": str(out_json), "log": str(log_path), "md": str(md_path)}
    try:
        doc["steps"]["env"]["code"] = _git_info()      # 收尾时补一次（跑测试后 HEAD 可能变）
    except Exception:  # noqa: BLE001
        pass

    if not args.no_write:
        _write(out_json, json.dumps(doc, ensure_ascii=False, indent=1) + "\n")
        _write(log_path, log.text())
        _write(md_path, render_markdown(doc))

    print_summary(doc, comparison, None if args.no_write else str(out_json))
    if args.json:
        print(json.dumps(doc, ensure_ascii=False, indent=1))

    verdict = doc["verdict"]
    if verdict.get("incomplete"):
        return 2
    return 0 if verdict.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
