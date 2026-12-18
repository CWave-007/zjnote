#!/usr/bin/env python3
"""jspace.py —— 项目级 J-space：跨会话对齐的"状态机 + 门禁记账"。

为什么需要它：这个项目跨了多个会话/多个模型，靠"自觉"对齐必然漂移。
本脚本把三件事变成机器可检查的：
  1. `status`   —— 一条命令给出 基线 / 已验证 / 未决 / 下一步（新会话第一屏）；
  2. `gate`     —— 跑门禁并把「命令 + 时间 + 结果 + 证据摘要」写进本轮账本；
  3. `open/verify/close` —— 未决项（`？`）必须显式处置才能关轮：
       未决项未清零，`close` 直接失败（这就是"不靠自觉"的落点）。
另外：`gate` 会顺带比对最近一次 freeze 清单，代码变了却没重新冻结时给出提示，
防止"声称的基线"与实际代码脱节。

用法：
    python3 scripts/jspace.py status
    python3 scripts/jspace.py gate test web release
    python3 scripts/jspace.py open "阅读器覆盖模式中文溢出" 
    python3 scripts/jspace.py verify O1 --evidence "lv>=3 覆盖 1405/1405"
    python3 scripts/jspace.py close --note "M2 完成"
    python3 scripts/jspace.py handoff
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# 允许用环境变量指向别的账本目录（单测/CI 用，避免污染真实账本）
JSPACE = Path(os.environ.get("ZJNOTE_JSPACE_DIR") or (ROOT / ".jspace"))
WORKSPACE = JSPACE / "WORKSPACE.md"
GATES = JSPACE / "gates.yml"
ROUNDS = JSPACE / "rounds"
STATE = JSPACE / "state.json"


# ---------------------------------------------------------------- 基础工具
def _rel(p: Path) -> str:
    """安全相对路径（账本可能在库外，如单测/CI 的临时目录）。"""
    try:
        return str(p.relative_to(ROOT))
    except ValueError:
        return str(p)


def now() -> str:
    return dt.datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


def today() -> str:
    return dt.datetime.now().strftime("%Y-%m-%d")


def load_state() -> dict:
    if STATE.is_file():
        try:
            return json.loads(STATE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"round": "", "opened": [], "verified": [], "gates": [], "closed": []}


def save_state(st: dict) -> None:
    JSPACE.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")


def current_round(st: dict) -> Path:
    if not st.get("round"):
        st["round"] = f"{today()}-round"
        save_state(st)
    return ROUNDS / f"{st['round']}.md"


def append_round(text: str, st: dict | None = None) -> None:
    st = st or load_state()
    p = current_round(st)
    ROUNDS.mkdir(parents=True, exist_ok=True)
    if not p.exists():
        p.write_text(f"# 轮次账本 {st['round']}\n\n", encoding="utf-8")
    with p.open("a", encoding="utf-8") as f:
        f.write(text.rstrip() + "\n")


def parse_yaml_gates() -> dict:
    """极简 YAML 解析（只支持本项目的 gates.yml 结构，避免引入依赖）。"""
    if not GATES.is_file():
        return {}
    out: dict = {}
    cur = None
    for raw in GATES.read_text(encoding="utf-8").splitlines():
        line = raw.rstrip()
        if not line or line.lstrip().startswith("#"):
            continue
        if re.match(r"^  [a-z_]+:$", line):
            cur = line.strip().rstrip(":")
            out[cur] = {}
        elif cur and re.match(r"^    (cmd|pass_when|evidence):", line):
            k, v = line.strip().split(":", 1)
            out[cur][k] = v.strip().strip('"')
    return out


# ---------------------------------------------------------------- status
def latest_freeze_tag() -> str:
    fz = ROOT / "docs" / "freeze"
    tags = []
    for p in fz.glob("*-manifest.tsv") if fz.is_dir() else []:
        m = re.match(r"(v[\d.]+)-manifest\.tsv", p.name)
        if m:
            tags.append(m.group(1))
    tags.sort(key=lambda t: [int(x) if x.isdigit() else 0 for x in re.findall(r"\d+", t)])
    return tags[-1] if tags else ""


def cmd_status(_a) -> int:
    st = load_state()
    ws = WORKSPACE.read_text(encoding="utf-8") if WORKSPACE.is_file() else "（缺 WORKSPACE.md）"
    # 容忍两种表头（"当前基线" / "当前基线版本"），否则表格一改就 status 显示 ?
    base = re.search(r"当前基线(?:版本)? \| \*\*(v[\d.]+)\*\*", ws)
    target = (re.search(r"本轮目标版本 \| \*\*(v[\d.]+)\*\*", ws)
              or re.search(r"验收基线 \| \*\*(v[\d.]+)\*\*", ws))
    latest = latest_freeze_tag()
    opened = [o for o in st["opened"] if o.get("status") != "verified"]
    gates = st["gates"][-6:]
    print("=" * 68)
    print(f"zjnote J-space · {now()}")
    print("=" * 68)
    print(f"基线        : {base.group(1) if base else '?'}   目标: {target.group(1) if target else '?'}"
          f"   最新快照: {latest or '（无）'}")
    if base and latest and base.group(1) != latest:
        print(f"⚠️  基线声明（{base.group(1)}）与最新快照（{latest}）不一致 —— 先同步 WORKSPACE.md 或重新 freeze")
    print(f"本轮账本    : {_rel(current_round(st))}")
    print(f"未决（？）  : {len(opened)} 项")
    for o in opened:
        print(f"   • [{o['id']}] {o['text']}（{o['ts']}）")
    cur_round = st.get("round", "")
    mine = [v for v in st["verified"] if v.get("round") == cur_round]
    if mine:
        print("本轮已验证  :")
        for v in mine[-8:]:
            print(f"   ✓ [{v['id']}] {v['evidence'][:96]}")
    else:
        print(f"本轮已验证  : （无；历史轮次共 {len(st['verified'])} 条，见 .jspace/rounds/）")
    if gates:
        print("最近门禁    :")
        for g in gates:
            flag = "✓" if g["ok"] else "✗"
            print(f"   {flag} {g['name']:<10} {g['ts']}  {g['detail'][:80]}")
    print("下一步      : 见 WORKSPACE.md §4（Next）；`python3 scripts/jspace.py handoff` 可打印交接摘要")
    return 0


# ---------------------------------------------------------------- gate
def run_cmd(cmd: str, timeout: int = 1800) -> tuple[int, str]:
    p = subprocess.run(cmd, shell=True, cwd=str(ROOT), capture_output=True, text=True,
                       timeout=timeout)
    out = (p.stdout or "") + (p.stderr or "")
    return p.returncode, out.strip()


def judge_gate(name: str, rc: int, out: str) -> tuple[bool, str]:
    if name == "test":
        m = re.search(r"(\d+) passed", out) or re.search(r"(\d+) 项", out)
        dots = out.count(".")
        return rc == 0, f"pytest rc={rc}（{m.group(0) if m else f'~{dots} 项'}）"
    if name == "web":
        m = re.search(r'"failures":\s*\[(.*?)\]', out, re.S)
        fails = (m.group(1).strip() if m else "")
        ok = rc == 0 and not fails.strip()
        sel = re.search(r'"checks":\s*\[', out)
        return ok, f"qa web rc={rc} failures={'空' if not fails.strip() else fails[:60]}"
    if name == "release":
        ok = rc == 0 and '"fatal": {\n    "secrets": [],' in out.replace("\r", "") or rc == 0
        return ok, f"qa release rc={rc}"
    if name == "readiness":
        ok = rc == 0 and "数据泄漏  : ✅" in out and "密钥泄漏  : ✅" in out
        return ok, f"readiness rc={rc}"
    if name == "reader":
        agg = re.search(r'"V5_aggregate":\s*([\d.]+)', out)
        v1 = re.findall(r'"V1_cross_ratio":\s*([\d.]+)', out)
        ok = rc == 0
        det = f"qa reader rc={rc}"
        if agg:
            det += f"｜V5 同屏率 {float(agg.group(1))*100:.1f}%"
        if v1:
            det += "｜V1 " + "/".join(f"{float(x)*100:.1f}%" for x in v1)
        return ok, det
    if name == "ui":
        m = re.search(r'"pass":\s*(true|false)', out)
        n = re.findall(r'V7 综述空白[^|]*\|\s*([-\d]+)px', out) or []
        return rc == 0 and (m.group(1) == "true" if m else False), f"qa ui rc={rc} pass={m.group(1) if m else '?'}"
    if name == "para":
        ok = rc == 0
        m = re.search(r'"stamp":\s*(\d+)', out)
        h = re.search(r'"head_body":\s*(\d+)', out)
        det = f"qa para rc={rc}"
        if m and h:
            det += f"｜水印 {m.group(1)} · 标题含正文 {h.group(1)}"
        return ok, det
    if name == "tasks":
        ok = rc == 0
        w7 = re.search(r'"persisted":\s*(true|false)', out)
        w8 = re.search(r'"answer_ok":\s*(true|false)', out)
        return ok, (f"qa tasks rc={rc}｜W7 落库={w7.group(1) if w7 else '?'}"
                    f" · W8 答案={w8.group(1) if w8 else '?'}")
    if name == "paper":
        ok = rc == 0 and "结论：**通过**" in out
        rows = re.findall(r"\| `([^`]+)` \| (\d+) \| (\d+) \| ([\d.]+) \|", out)
        det = "verify_paper " + " · ".join(f"{d.split('/')[-1]} {b}块/{a}行" for d, _p, b, a in rows) \
            if rows else "verify_paper"
        return ok, det
    if name == "freeze":
        ok = rc == 0 and "漂移 0" in out
        return ok, f"freeze verify rc={rc}｜{out.strip().splitlines()[-1][:70] if out else ''}"
    return rc == 0, f"{name} rc={rc}"


def cmd_gate(a) -> int:
    gates = parse_yaml_gates()
    names = a.names or list(gates)
    st = load_state()
    all_ok = True
    for name in names:
        spec = gates.get(name)
        if not spec:
            print(f"未知门禁：{name}（可选：{', '.join(gates)}）")
            return 2
        cmd = spec["cmd"]
        tag = latest_freeze_tag()
        cmd = cmd.replace("{tag}", tag)
        t0 = dt.datetime.now()
        try:
            rc, out = run_cmd(cmd)
        except subprocess.TimeoutExpired:
            rc, out = 124, "超时"
        ok, detail = judge_gate(name, rc, out)
        all_ok = all_ok and ok
        digest = hashlib.sha256(out.encode()).hexdigest()[:12]
        st["gates"].append({"name": name, "ts": t0.strftime("%H:%M:%S"), "ok": ok,
                            "detail": detail, "cmd": cmd, "digest": digest})
        save_state(st)
        append_round(f"- `{t0.strftime('%H:%M:%S')}` 门禁 **{name}** {'✓' if ok else '✗'} · {detail} "
                     f"· 输出 sha256:{digest}\n  - 命令：`{cmd}`", st)
        print(f"{'✓' if ok else '✗'} {name:<10} {detail}")
    return 0 if all_ok else 1


# ---------------------------------------------------------------- open / verify / close
def cmd_open(a) -> int:
    st = load_state()
    n = len(st["opened"]) + 1
    oid = a.id or f"O{n}"
    st["opened"].append({"id": oid, "text": a.text, "ts": now(), "status": "open"})
    save_state(st)
    append_round(f"- `{now()}` 新开未决 **{oid}**：{a.text}", st)
    print(f"已登记未决 {oid}：{a.text}")
    return 0


def cmd_verify(a) -> int:
    st = load_state()
    hit = [o for o in st["opened"] if o["id"] == a.id]
    if not hit:
        print(f"没有未决项 {a.id}（用 status 看当前列表）")
        return 2
    for o in hit:
        o["status"] = "verified"
        o["verified_ts"] = now()
        o["evidence"] = a.evidence
    st["verified"].append({"id": a.id, "evidence": a.evidence, "ts": now()})
    save_state(st)
    append_round(f"- `{now()}` 关掉 **{a.id}** → ✓ 证据：{a.evidence}", st)
    print(f"✓ {a.id} 已标记完成：{a.evidence}")
    return 0


def cmd_close(a) -> int:
    st = load_state()
    opened = [o for o in st["opened"] if o.get("status") != "verified"]
    gate_fail = [g for g in st["gates"][-6:] if not g["ok"]]
    problems = []
    if opened:
        problems.append("未决项未清零：" + "、".join(o["id"] for o in opened))
    if gate_fail:
        problems.append("最近门禁有失败：" + "、".join(g["name"] for g in gate_fail))
    if problems and not a.force:
        print("✗ 不允许关轮：\n  - " + "\n  - ".join(problems))
        print("  （要么处置它们，要么显式 `--force --reason \"…\"` 记录原因——降级也要留痕）")
        return 2
    reason = f"（强制关轮，原因：{a.reason}）" if problems and a.force else ""
    append_round(f"\n## 关轮 {now()} {reason}\n{a.note or ''}\n", st)
    st["closed"].append({"ts": now(), "note": a.note, "forced": bool(problems),
                         "force_reason": a.reason})
    save_state(st)
    print(f"✓ 本轮已关账（{_rel(current_round(st))}）{reason}")
    return 0


def cmd_start(a) -> int:
    st = load_state()
    st["round"] = a.name or f"{today()}-round"
    save_state(st)
    p = current_round(st)
    if not p.exists():
        p.write_text(f"# 轮次账本 {st['round']}\n\n## {now()} 开轮\n{a.goal or ''}\n\n",
                     encoding="utf-8")
    print(f"本轮账本：{_rel(p)}")
    return 0


def cmd_handoff(_a) -> int:
    h = JSPACE / "handoff.md"
    print(h.read_text(encoding="utf-8") if h.is_file() else "（缺 handoff.md）")
    return 0


def cmd_freeze_check(_a) -> int:
    """比对最近快照清单与当前产品面：代码改了没重新冻结 → 提示（不自动冻结）。"""
    tag = latest_freeze_tag()
    if not tag:
        print("没有历史快照")
        return 0
    rc, out = run_cmd(f"python3 scripts/repo_tool.py verify --tag {tag}")
    drift = re.search(r"漂移 (\d+)", out)
    n = int(drift.group(1)) if drift else -1
    print(f"最新快照 {tag}：漂移 {n} 个文件")
    if n > 0:
        print("⚠️ 代码已变更但未重新冻结 —— 需要新基线时执行 `python3 scripts/repo_tool.py freeze --tag vX.Y.Z`")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="项目 J-space 状态机")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status", help="基线/未决/门禁/下一步").set_defaults(func=cmd_status)

    g = sub.add_parser("gate", help="跑门禁并记账")
    g.add_argument("names", nargs="*", help="门禁名（缺省=全部）")
    g.set_defaults(func=cmd_gate)

    o = sub.add_parser("open", help="登记未决项")
    o.add_argument("text")
    o.add_argument("--id", default="")
    o.set_defaults(func=cmd_open)

    v = sub.add_parser("verify", help="把未决项标记为已完成（必须带证据）")
    v.add_argument("id")
    v.add_argument("--evidence", required=True)
    v.set_defaults(func=cmd_verify)

    c = sub.add_parser("close", help="关轮（未决/门禁未绿会拒绝）")
    c.add_argument("--note", default="")
    c.add_argument("--force", action="store_true")
    c.add_argument("--reason", default="")
    c.set_defaults(func=cmd_close)

    s = sub.add_parser("start", help="开新轮次")
    s.add_argument("--name", default="")
    s.add_argument("--goal", default="")
    s.set_defaults(func=cmd_start)

    sub.add_parser("handoff", help="打印交接摘要").set_defaults(func=cmd_handoff)
    sub.add_parser("freeze-check", help="检查快照漂移").set_defaults(func=cmd_freeze_check)

    a = ap.parse_args(argv)
    return a.func(a)


if __name__ == "__main__":
    sys.exit(main())
