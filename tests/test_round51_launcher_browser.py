"""R51 回归：start.bat 在 WSL 开发目录打不开网页（两处根因）。

现场（2026-12-10，用户）：双击 `X:\\Library\\start.bat` → 控制台显示 READY，但浏览器从不出现
（offline zip 的启动器正常）。根因两条，均在此固化：

1. `start.sh` 的 `open_browser()` 把 `sensible-browser` 排在 `cmd.exe` 之前。本机装了
   `sensible-browser` 但**没有图形会话**，它退出码 0 却不打开任何窗口 → `&& return 0` 提前返回，
   Windows 浏览器永远不被调用。
2. `--boot` 路径在**后台子 shell**里开浏览器后立刻 `exit 0`；`wsl bash -c …` 结束时进程树被回收，
   `cmd.exe /c start` 往往还没跑完 → 什么都不开。修法：由 **Windows 侧 start.bat 在 READY 后自己开**，
   并给 start.sh 传 `--no-open`。

另：`start.bat` 里 UTF-8 中文 `rem` 注释会让 cmd 的行解析错乱（复现：下一条 rem 被当命令执行，
报"不是内部或外部命令"）——`.bat` 必须保持 ASCII。
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_start_bat_is_ascii_only():
    raw = (ROOT / "start.bat").read_bytes()
    bad = [(i, b) for i, b in enumerate(raw) if b > 127]
    assert not bad, f"start.bat 含非 ASCII 字节（cmd 会解析错乱）：前 5 个 {bad[:5]}"


def test_start_bat_opens_browser_after_ready_on_windows_side():
    s = (ROOT / "start.bat").read_text(encoding="utf-8", errors="replace")
    assert 'set "NOOPENARG=--no-open"' in s, "boot 分支必须给 start.sh 传 --no-open（避免重复/无效开）"
    boot = s[s.index(":BOOT"):] if ":BOOT" in s else s
    idx_ready = s.index("if not defined READY goto BOOT_FAILED")
    idx_open = s.index("call :OPEN_URL", idx_ready)
    assert idx_open > idx_ready, "READY 之后必须由 Windows 侧调用 :OPEN_URL"
    # 端口必须从 READY 的 `port=NNNN` 解析（不是 pid/version）
    assert 'for /f "tokens=2" %%p in ("!READY!")' in s


def test_start_sh_prefers_windows_interop_before_headless_openers():
    s = (ROOT / "start.sh").read_text(encoding="utf-8")
    body = s[s.index("open_browser() {"):]
    body = body[: body.index("\n}\n") + 3]
    # 只看**代码行**（注释里也会提到这些名字，不能拿 find() 裸比）
    i_cmd = body.index("if command -v cmd.exe")
    i_pwsh = body.index("if command -v powershell.exe")
    i_sensible = body.index("for opener in wslview xdg-open sensible-browser")
    assert i_cmd < i_sensible, "cmd.exe 必须在 sensible-browser 之前（headless 下后者退出码 0 却不弹窗）"
    assert i_pwsh < i_sensible
    # GUI opener 只在有图形会话时尝试
    assert "DISPLAY" in body and "WAYLAND_DISPLAY" in body
