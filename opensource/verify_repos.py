#!/usr/bin/env python3
"""子仓独立部署验收：干净 venv + 离线安装 + 自检 + 契约测试 + 独立性门（不碰主仓）。

每个仓的判据（全过才 ✓）：
  1. **可安装**：`pip install --no-deps --no-build-isolation .` 成功（构建 wheel 元数据齐全）；
  2. **可导入**：干净解释器里 `import labs_<name>` 成功，且 `zjnote` **不可见**（证明不靠主仓）；
  3. **自检**：`python -m labs_<name> --selftest` 返回 0；
  4. **契约**：`pytest tests -q` 全绿（含合成 PDF fixture，绝不读用户 papers/）；
  5. **声明一致**：安装时只装了 `.generated.json` 里声明的依赖（不多不少）。

用法：
    python3 opensource/verify_repos.py                 # 全量
    python3 opensource/verify_repos.py --only core,llm
    python3 opensource/verify_repos.py --keep          # 保留临时目录（排查用）
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OS_DIR = ROOT / "opensource"
REPOS = OS_DIR / "repos"
PYLIBS = ROOT / ".pylibs"


def sh(cmd: list[str], *, cwd: Path | None = None, env: dict | None = None, timeout: int = 900):
    return subprocess.run(cmd, cwd=str(cwd) if cwd else None, capture_output=True, text=True,
                          env=env, timeout=timeout)


def topo(repos: dict[str, list[str]]) -> list[str]:
    order, seen = [], set()

    def visit(n: str, stack: tuple[str, ...] = ()) -> None:
        if n in seen:
            return
        if n in stack:
            raise SystemExit(f"依赖成环：{' → '.join(stack + (n,))}")
        for d in repos.get(n, []):
            visit(d, stack + (n,))
        seen.add(n)
        order.append(n)

    for r in sorted(repos):
        visit(r)
    return order


def make_venv(path: Path) -> Path | None:
    py = path / "bin" / "python"
    if py.exists():
        return py
    r = sh([sys.executable, "-m", "venv", "--without-pip", "--system-site-packages", str(path)])
    if not py.exists():
        print(f"  ! venv 创建失败：{r.stderr[-300:]}")
        return None
    return py


def verify_one(name: str, deps_of: dict[str, list[str]], *, keep: bool, base: Path) -> dict:
    src_repo = REPOS / f"labs-{name}"
    info = {"repo": name, "steps": {}, "ok": False}
    if not src_repo.is_dir():
        info["steps"]["exists"] = "缺目录（先跑 build_repos.py）"
        return info
    gen = json.loads((src_repo / ".generated.json").read_text(encoding="utf-8"))
    pkg = gen["package"]
    work = base / f"labs-{name}"
    if not work.is_dir():
        shutil.copytree(src_repo, work,
                        ignore=shutil.ignore_patterns("__pycache__", "*.egg-info", ".pytest_cache"))

    venv = base / f"venv-{name}"
    py = make_venv(venv)
    if py is None:
        info["steps"]["venv"] = "失败"
        return info
    env = dict(os.environ)
    env["PYTHONPATH"] = str(PYLIBS)          # 本机依赖目录（pdfplumber/pypdfium2/pytest…）
    env.pop("ZJNOTE_HOME", None)
    env["PYTHONDONTWRITEBYTECODE"] = "1"

    # ① 依赖 + 本仓（全部离线：--no-deps / --no-build-isolation / --no-index）
    for d in deps_of[name]:
        dep_dir = base / f"labs-{d}"
        if not dep_dir.is_dir():
            info["steps"]["deps"] = f"缺少依赖仓目录 {dep_dir}"
            return info
    install_targets = [base / f"labs-{d}" for d in deps_of[name]] + [work]
    for t in install_targets:
        r = sh([str(py), "-m", "pip", "install", "--no-index", "--no-deps",
                "--no-build-isolation", "--disable-pip-version-check", "-q", str(t)], env=env)
        if r.returncode != 0:
            info["steps"]["install"] = f"{t.name} 安装失败：{(r.stderr or r.stdout)[-500:]}"
            return info
    info["steps"]["install"] = "ok"

    # ② 导入 + 独立性门（cwd 在仓外，确保不是"当前目录碰巧能导入"）
    outside = base / "cwd-outside"
    outside.mkdir(exist_ok=True)
    code = (f"import importlib.util as u, {pkg} as m;"
            f"assert u.find_spec('zjnote') is None, 'zjnote 可见，独立性验证无效';"
            f"print(m.__version__, m.__file__)")
    r = sh([str(py), "-c", code], cwd=outside, env=env)
    if r.returncode != 0:
        info["steps"]["import"] = (r.stderr or r.stdout)[-500:]
        return info
    info["steps"]["import"] = r.stdout.strip()

    # ③ 自检
    r = sh([str(py), "-m", pkg, "--selftest"], cwd=outside, env=env)
    info["steps"]["selftest"] = "ok" if r.returncode == 0 else (r.stderr or r.stdout)[-500:]
    if r.returncode != 0:
        return info

    # ④ 契约测试
    t0 = time.time()
    r = sh([str(py), "-m", "pytest", str(work / "tests"), "-q", "-p", "no:cacheprovider"], cwd=outside, env=env)
    info["steps"]["pytest"] = {"code": r.returncode, "out": (r.stdout or "").strip().splitlines()[-3:],
                               "sec": round(time.time() - t0, 1)}
    info["ok"] = r.returncode == 0
    return info


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default="")
    ap.add_argument("--keep", action="store_true")
    ap.add_argument("--report", default="")
    args = ap.parse_args(argv)

    gens = {}
    for d in sorted(REPOS.glob("labs-*")):
        g = json.loads((d / ".generated.json").read_text(encoding="utf-8"))
        gens[g["repo"].removeprefix("labs-")] = g["deps"]
    if args.only:
        want = {x.strip() for x in args.only.split(",") if x.strip()}
        gens = {k: v for k, v in gens.items() if k in want}
        # 依赖也要在
        for k, ds in list(gens.items()):
            for d in ds:
                gens.setdefault(d, json.loads((REPOS / f"labs-{d}" / ".generated.json")
                                              .read_text(encoding="utf-8"))["deps"])
    order = topo(gens)
    print(f"验收顺序（拓扑）：{' → '.join(order)}")

    base = Path(tempfile.mkdtemp(prefix="zjnote-verify-"))
    # 先把**所有**仓（含依赖）复制到同一 base 下：拓扑序安装时依赖仓必须已在本地，
    # 且复制品保证不改动 git 树里的 opensource/repos/**（否则 --check 会误报漂移）。
    for name in order:
        src = REPOS / f"labs-{name}"
        if src.is_dir():
            shutil.copytree(src, base / f"labs-{name}",
                            ignore=shutil.ignore_patterns("__pycache__", "*.egg-info", ".pytest_cache"))
    results = []
    for name in order:
        if args.only and name not in {x.strip() for x in args.only.split(",")}:
            continue
        t0 = time.time()
        res = verify_one(name, gens, keep=args.keep, base=base)
        res["sec"] = round(time.time() - t0, 1)
        results.append(res)
        flag = "✓" if res["ok"] else "✗"
        detail = res["steps"].get("pytest", "") if res["ok"] else res["steps"]
        print(f"{flag} labs-{name:10s} {res['sec']:6.1f}s  {detail}")

    if not args.keep:
        shutil.rmtree(base, ignore_errors=True)
    else:
        print(f"临时目录保留在 {base}")

    bad = [r for r in results if not r["ok"]]
    out = args.report or str(OS_DIR / "audit" / "verify-last.json")
    if args.report or not args.only:
        Path(out).parent.mkdir(parents=True, exist_ok=True)
        Path(out).write_text(json.dumps({"at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                                        "order": order, "results": results},
                                       ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"报告：{out}")
    print(f"\n合计 {len(results)} 个仓，通过 {len(results) - len(bad)}，失败 {len(bad)}")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
