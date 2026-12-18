"""serve 子命令：启动本地服务 / 桌面窗口。"""
from __future__ import annotations

import sys

from zjnote.config import load_settings


def register(sub) -> None:
    p = sub.add_parser("serve", help="启动本地 Web 工作台")
    p.add_argument("--host", default=None)
    p.add_argument("--port", type=int, default=None)
    p.add_argument("--reload", action="store_true", help="改代码自动重载（开发用）")
    p.add_argument("--open", action="store_true", help="启动后自动打开浏览器")
    p.add_argument("--allow-remote", action="store_true",
                   help="允许绑定非回环地址（默认拒绝；局域网/公网暴露需自担风险并配置防火墙）")
    p.set_defaults(func=_serve)

    d = sub.add_parser("desktop", help="以桌面窗口启动（pywebview）")
    d.add_argument("--port", type=int, default=None)
    d.set_defaults(func=_desktop)

    api = sub.add_parser("api", help="导出 OpenAPI 契约")
    api.add_argument("--out", default="")
    api.set_defaults(func=_openapi)


# ---------------------------------------------------------------------------
# 启动期并行预载（B1-06，v1.47.0）
#
# 为什么（实测口径见 .work/r50/evidence/b1-06-*.txt）：
#   服务就绪 = 解释器 + CLI 导入 + uvicorn 导入 + `import zjnote.api.app` + `create_app` +
#   事件循环/协议导入。WSL 的 /mnt/e（9p）上 import 的**墙钟**时间约 3/4 花在文件系统等待：
#   `import fastapi` 实测 1.7 s 而进程 CPU 只有 0.6 s；`import uvicorn` 0.5 s。
#   这些 import 树彼此基本不相交（uvicorn 走 click/h11，fastapi 走 pydantic/starlette/
#   opentelemetry），所以让后台线程预载，主线程照常建 app，能把这段等待整体藏掉。
#   health 就绪的 BEFORE/AFTER 中位数见 .work/r50/analysis/b1-06-importtime.md。
#
# 纪律：
#   · 只**预载**、不缓存结果：真正的导入仍由正常路径（cli / create_app）执行。预载失败一律忽略，
#     因此既不会吞掉真实错误，也不会把"模块缺失"提前变成别的错误；缺依赖仍在原位置显式抛出。
#   · 只在 Linux/WSL 开：Windows 原生 import 已 ~0.44 s，后台线程反而有 GIL 争用风险（B1-06 要求
#     不退化 Windows）。`ZJNOTE_NO_PREFETCH=1` 可关（排障/基准对照用）。
#   · `--reload` 不开（子进程会重新导入，父进程的预载白费）。
_PREFETCH_GROUPS: tuple[tuple[str, ...], ...] = (
    # uvicorn 自身 + 它的可选加速件（uvloop/httptools 在 Server.run 里才导入，正好一起预载）
    ("uvicorn", "uvloop", "httptools", "h11"),
    # fastapi 的依赖子树（fastapi 0.16x 经 telemetry 无条件导入 opentelemetry）
    ("pydantic", "pydantic.v1.dataclasses", "anyio", "starlette", "opentelemetry"),
)


def _prefetch_enabled(reload: bool) -> bool:
    import os

    if reload:
        return False
    if os.environ.get("ZJNOTE_NO_PREFETCH"):
        return False
    return sys.platform.startswith("linux")


def _prefetch_start() -> list:
    """起预载线程，返回线程列表（由调用方 join）。任何异常都不允许冒出来。"""
    import importlib
    import threading

    def _run(group: tuple[str, ...]) -> None:
        for name in group:
            try:
                importlib.import_module(name)
            except BaseException:        # noqa: BLE001 —— 预载失败不影响真实导入路径
                return

    ths = []
    for group in _PREFETCH_GROUPS:
        t = threading.Thread(target=_run, args=(group,), name="prefetch-import",
                             daemon=True)
        t.start()
        ths.append(t)
    return ths


def _is_loopback(host: str) -> bool:
    h = str(host or "").strip().lower()
    return h in ("127.0.0.1", "localhost", "::1", "0:0:0:0:0:0:0:1")


def _serve(args) -> int:
    s = load_settings()
    host = args.host or s.server.get("host", "127.0.0.1")
    port = args.port or int(s.server.get("port", 8788))
    # v1.50.0（F11）：默认只允许回环。非回环必须显式 --allow-remote，
    # 且启动日志明确提示“无鉴权、局域网可访问全部读写端点”。
    if not _is_loopback(host) and not bool(getattr(args, "allow_remote", False)):
        print(
            f"[拒绝] 绑定 {host} 需要显式 --allow-remote：\n"
            "        该服务没有内置鉴权，局域网/公网可读写你的文献库。\n"
            "        仅本机使用请用 --host 127.0.0.1（默认）。",
            file=sys.stderr,
        )
        return 2
    if not _is_loopback(host):
        print(
            f"[安全警告] 正在绑定非回环地址 {host}（--allow-remote 已开启）："
            "服务无内置鉴权，请只在可信网络使用并配防火墙。",
            file=sys.stderr,
        )
    print(f"zjnote 工作台: http://{host}:{port}/  （库: {s.library_root}）")
    print("按 Ctrl+C 停止。")
    if getattr(args, "open", False):
        import threading
        import webbrowser
        threading.Timer(1.5, lambda: webbrowser.open(f"http://{host}:{port}/")).start()
    reload = bool(getattr(args, "reload", False))
    if reload:
        # reload 必须给 uvicorn 导入字符串（它要在子进程里重新导入）
        import uvicorn
        uvicorn.run("zjnote.api.app:app", host=host, port=port, reload=True, log_level="info")
        return 0
    # 预载与「导入 app 模块 + 建 app」重叠；create_app 里的 fastapi 导入会命中已预载的子模块
    ths = _prefetch_start() if _prefetch_enabled(reload) else []
    from zjnote.api.app import create_app
    app = create_app(s)
    for t in ths:
        t.join(timeout=15)
    import uvicorn
    uvicorn.run(app, host=host, port=port, log_level="info")
    return 0


def _desktop(args) -> int:
    try:
        import webview
    except ImportError:
        print("未安装 pywebview：pip install pywebview（或使用 zjnote serve 走浏览器）",
              file=sys.stderr)
        return 2
    import threading

    import uvicorn

    s = load_settings()
    port = args.port or int(s.server.get("port", 8788))
    url = f"http://127.0.0.1:{port}/"

    def run_server():
        uvicorn.run("zjnote.api.app:app", host="127.0.0.1", port=port, log_level="warning")

    t = threading.Thread(target=run_server, daemon=True)
    t.start()
    webview.create_window("zjnote · 本地科研工作台", url, width=1440, height=920,
                          min_size=(980, 640))
    webview.start()
    return 0


def _openapi(args) -> int:
    import json

    from zjnote.api.app import create_app
    spec = create_app(load_settings()).openapi()
    text = json.dumps(spec, ensure_ascii=False, indent=1)
    if args.out:
        from pathlib import Path
        Path(args.out).write_text(text, encoding="utf-8")
        n = len(spec.get("paths") or {})
        print(f"已导出 {n} 条路径 → {args.out}")
    else:
        print(text)
    return 0
