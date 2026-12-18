#!/usr/bin/env python3
"""固定截图流水线：重试 + 固定窗口 + 产物校验（解决无头截图时好时坏）。

用法：python3 scripts/shot.py <tag> <hash-url>
产物：.work/shots/<tag>.png（必须 >50KB，否则视为失败）
"""
import subprocess, sys, time
from pathlib import Path



def shot(tag: str, url: str, *, width=1600, height=1200, tries=3) -> Path:
    """单张截图。**必须**经 `zjnote.qa.render.chrome_slot`：并发起多个 headless Chrome
    会把整台机器拖到 100%（2026-10-30 实测把 WSL 拖崩两次）。"""
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / ".pylibs"))
    from zjnote.qa import render as _render

    out = Path(f".work/shots/{tag}.png")
    for _ in range(tries):
        out.unlink(missing_ok=True)
        prof = _render._prep_profile(_render.SHARED_PROF)   # v1.13.0：复用 profile + 全局节拍
        cmd = [*_render._base_args(),
               f"--user-data-dir={prof}", f"--window-size={width},{height}",
               "--virtual-time-budget=14000",
               f"--screenshot=X:\\Library\\.work\\shots\\{tag}.png",
               f"http://127.0.0.1:8788/{url}"]
        try:
            with _render.chrome_slot(what=f"shot:{tag}"):
                subprocess.run(cmd, capture_output=True, timeout=90)
        except (TimeoutError, subprocess.TimeoutExpired):
            time.sleep(1.5)
            continue
        if out.exists() and out.stat().st_size > 50_000:
            return out
        time.sleep(1.5)
    raise SystemExit(f"截图失败：{tag}")


if __name__ == "__main__":
    tag, url = sys.argv[1], sys.argv[2]
    p = shot(tag, url)
    print(f"{p} {p.stat().st_size} bytes")
