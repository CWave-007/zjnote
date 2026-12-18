#!/usr/bin/env python3
"""R53：为 Playwright Chromium 准备系统库（本机 WSL 缺 libnspr4/libnss3/libasound2）。

为什么需要：Windows Chrome 无头最小窗口宽 500px，无法做真实 390/768 视口；
Playwright 自带 Chromium 可真实设置 viewport，但本机缺 3 个系统库。
本脚本**不改产品依赖、不装系统包**：下载 .deb → 解压到 `.work/r53/syslibs/root`，
供 `scripts/r53_browser.py` 设置 LD_LIBRARY_PATH。

用法：
    python3 scripts/r53_bootstrap.py            # 准备（幂等；已有则 no-op）
    python3 scripts/r53_bootstrap.py --check    # 只检查
退出码：0=可用；2=不可用（缺库且下载失败/无网络）——调用方应显式 SKIP，不得当作 PASS。
"""
from __future__ import annotations
import argparse, json, os, shutil, subprocess, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORK = ROOT / ".work" / "r53"
ROOTDIR = WORK / "syslibs" / "root"
DEBDIR = WORK / "debs"
LIBDIR = ROOTDIR / "usr" / "lib" / "x86_64-linux-gnu"
NEED = ("libnspr4.so", "libnss3.so", "libasound.so.2")
PKGS = ("libnspr4", "libnss3", "libasound2t64")


def libdir() -> str:
    return str(LIBDIR)


def ready() -> bool:
    return all((LIBDIR / n).exists() for n in NEED)


def _extract(deb: Path) -> None:
    subprocess.run(["dpkg-deb", "-x", str(deb), str(ROOTDIR)], check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def prepare() -> dict:
    if ready():
        return {"ok": True, "cached": True, "libdir": libdir()}
    DEBDIR.mkdir(parents=True, exist_ok=True)
    ROOTDIR.mkdir(parents=True, exist_ok=True)
    debs = sorted(DEBDIR.glob("*.deb"))
    if len(debs) < len(PKGS):
        try:
            subprocess.run(["apt-get", "download", *PKGS], cwd=str(DEBDIR), check=True,
                           stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=180)
        except Exception as e:                                  # noqa: BLE001
            return {"ok": False, "reason": f"apt-get download 失败：{type(e).__name__}: {e}",
                    "hint": "联网后重跑，或把 3 个 .deb 放进 .work/r53/debs/", "libdir": libdir()}
        debs = sorted(DEBDIR.glob("*.deb"))
    try:
        for deb in debs:
            _extract(deb)
    except Exception as e:                                      # noqa: BLE001
        return {"ok": False, "reason": f"dpkg-deb 解压失败：{type(e).__name__}: {e}",
                "libdir": libdir()}
    return {"ok": ready(), "cached": False, "libdir": libdir(),
            "missing": [n for n in NEED if not (LIBDIR / n).exists()]}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args()
    res = {"ready": ready(), "libdir": libdir()}
    if not a.check:
        res = prepare()
    print(json.dumps(res, ensure_ascii=False, indent=1))
    return 0 if res.get("ok") or res.get("ready") else 2


if __name__ == "__main__":
    raise SystemExit(main())
