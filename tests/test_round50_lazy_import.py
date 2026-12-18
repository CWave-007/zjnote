"""R50 B1-06：重依赖**懒导入**回归钉（`import zjnote.api.app` 不再拖 fastapi / 重库）。

背景与证据（`.work/r50/analysis/b1-06-lazy-import.md`、`.work/r50/evidence/b1-06-*.txt`）：
WSL/9p 上 `import zjnote.api.app` 实测热 2.2 s、冷 ~8 s，其中 **1.7 s 是 fastapi**
（fastapi 0.16x 起经 `fastapi.telemetry` 无条件导入 opentelemetry，实测 0.35 s），
而模块级真正需要的只有 zjnote 自己的轻模块（~0.3 s）。改法：fastapi 的三行 import
从模块级移进 `create_app()`；模块级 helper `_err()` 单独懒导入 `JSONResponse`。

本文件钉五件事：
  ① `import zjnote.api.app` 时 **fastapi 与全部重库都不在 sys.modules**（回归防线）；
  ② 首次使用后**加载成功**（`create_app()` / `_err()` / 阅读渲染层 pypdfium2 / 入库 pdfplumber）；
  ③ 懒导入失败 = **显式 `ModuleNotFoundError`**（不是运行期 `NameError`，也不被静默降级）；
  ④ 行为等价：路由数量级与 `/api/v1/health` 仍在、`_err` 返回结构不变；
  ⑤ `serve` 的启动期并行预载只在 Linux 开、可被 `ZJNOTE_NO_PREFETCH=1` 关掉、reload 不开
     （Windows 不退化），且预载失败绝不影响真实导入路径。

为什么用子进程：① 探测 `sys.modules` 必须在**干净的**解释器里（pytest 进程已导入大量模块）；
② `create_app()` 要指向沙箱 home，不能碰用户真库。子进程统一 `ZJNOTE_HOME` → tmp_path。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PYLIBS = ROOT / ".pylibs"

# "首个请求才需要"的重依赖：`import app` 时一个都不许在 sys.modules 里。
HEAVY = (
    "fastapi", "starlette", "pydantic", "opentelemetry", "uvicorn",
    "cv2", "onnxruntime", "rapidocr_onnxruntime", "pdfplumber", "pypdfium2",
    "sklearn", "torch", "fitz", "numpy", "PIL", "requests", "google",
)


def _run_py(code: str, *, home: Path | None = None, extra_env: dict | None = None) -> dict:
    """在干净子进程里跑 `code`，只认 `RESULT {...}` 那一行的 JSON。"""
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join([str(ROOT), str(PYLIBS)])
    env.pop("ZJNOTE_WEB_DIR", None)
    env.pop("ZJNOTE_NO_PREFETCH", None)
    if home is not None:
        env["ZJNOTE_HOME"] = str(home)
        env["ZJNOTE_DATA_DIR"] = str(home / "data")
    if extra_env:
        env.update(extra_env)
    cp = subprocess.run([sys.executable, "-c", code], cwd=str(ROOT), env=env,
                        capture_output=True, text=True, timeout=180)
    assert cp.returncode == 0, (
        f"子进程失败 rc={cp.returncode}\n--- STDOUT ---\n{cp.stdout}\n--- STDERR ---\n{cp.stderr}")
    out: dict = {}
    for line in cp.stdout.splitlines():
        if line.startswith("RESULT "):
            out.update(json.loads(line[len("RESULT "):]))
    assert out, f"子进程没输出 RESULT 行\n{cp.stdout}\n{cp.stderr}"
    return out


# ---------------------------------------------------------------------------
# ① import app 不加载重模块
# ---------------------------------------------------------------------------

def test_import_app_loads_no_heavy_modules():
    r = _run_py(
        "import json, sys\n"
        "import zjnote.api.app\n"
        f"names = {HEAVY!r}\n"
        "print('RESULT ' + json.dumps({\n"
        "    'loaded': [n for n in names if n in sys.modules],\n"
        "    'n_modules': len(sys.modules)}))\n"
    )
    assert r["loaded"] == [], (
        "`import zjnote.api.app` 不应该加载重模块，实际加载了：" + repr(r["loaded"]))
    # 量级口径：旧实现 383 个模块（fastapi+otel 拖进来的），现在应只有 1xx；
    # 不钉死数字，只钉量级——防止有人把 fastapi/otel 搬回模块级
    assert r["n_modules"] < 250, f"模块数异常膨胀：{r['n_modules']}"


def test_app_source_has_no_module_level_fastapi_import():
    """静态钉子：fastapi 只能在 `create_app()` / 模块级 helper **函数体内**导入。"""
    src = (ROOT / "zjnote/api/app.py").read_text(encoding="utf-8")
    for line in src.splitlines():
        assert not line.startswith("import fastapi"), f"模块级 import fastapi：{line!r}"
        assert not line.startswith("from fastapi"), f"模块级 from fastapi：{line!r}"
    body = src.split("def create_app(", 1)[1]
    assert "    from fastapi import Body, FastAPI, Query, Request, Response" in body, \
        "create_app 内缺 fastapi 懒导入（懒导入点是 B1-06 的性能契约）"
    err_fn = src.split("def _err(", 1)[1].split("\ndef ", 1)[0]
    assert "from fastapi.responses import JSONResponse" in err_fn, \
        "模块级 helper `_err` 必须自己懒导入 JSONResponse"


# ---------------------------------------------------------------------------
# ② 首次使用后加载成功
# ---------------------------------------------------------------------------

def test_first_use_create_app_loads_fastapi(tmp_path):
    r = _run_py(
        "import json, sys\n"
        "import zjnote.api.app as A\n"
        "before = 'fastapi' in sys.modules\n"
        "app = A.create_app()\n"
        "paths = [str(getattr(rt, 'path', '')) for rt in app.routes]\n"
        # OpenAPI 生成是「字符串注解能否解析」的敏感路径：fastapi 名不在模块级时，
        # `request: Request` 会退化成 ForwardRef 字段 → 这里会炸（实测过）。
        "spec = app.openapi()\n"
        "spec_paths = sorted(spec.get('paths') or {})\n"
        "print('RESULT ' + json.dumps({\n"
        "    'before': before, 'after': 'fastapi' in sys.modules,\n"
        "    'routes': len(app.routes), 'openapi_paths': len(spec_paths),\n"
        "    'has_health': any(p.endswith('/health') for p in paths),\n"
        "    'has_papers': any(p.endswith('/papers') for p in paths),\n"
        "    'spec_has_upload': '/api/v1/import/upload' in spec_paths,\n"
        "    'spec_has_shutdown': '/api/v1/shutdown' in spec_paths}))\n",
        home=tmp_path,
    )
    assert r["before"] is False, "import 阶段就加载了 fastapi（懒导入被回退）"
    assert r["after"] is True, "create_app() 首次使用后 fastapi 未加载"
    assert r["routes"] >= 100, f"路由数异常：{r['routes']}"
    assert r["has_health"] is True, "健康路由缺失"
    assert r["has_papers"] is True, "文献池路由缺失"
    assert r["openapi_paths"] >= 80, f"OpenAPI 路径数异常：{r['openapi_paths']}"
    assert r["spec_has_upload"] is True, \
        "OpenAPI 缺 /api/v1/import/upload —— 字符串注解没解析（Request/Response 名不可见）"
    assert r["spec_has_shutdown"] is True, \
        "OpenAPI 缺 /api/v1/shutdown —— `request: Request` 注解没解析"


def test_first_use_module_helper_err_lazily_imports_jsonresponse():
    r = _run_py(
        "import json, sys\n"
        "import zjnote.api.app as A\n"
        "before = 'fastapi' in sys.modules\n"
        "resp = A._err('boom', 'hint-x')\n"
        "print('RESULT ' + json.dumps({\n"
        "    'before': before, 'after': 'fastapi' in sys.modules,\n"
        "    'code': resp.status_code, 'body': json.loads(resp.body)}))\n"
    )
    assert r["before"] is False
    assert r["after"] is True, "_err() 首次调用后 fastapi 未加载（懒导入失效）"
    assert r["code"] == 400
    assert r["body"] == {"error": "boom", "hint": "hint-x"}, \
        f"_err 返回结构变了：{r['body']}"


def test_first_use_reader_and_ingest_heavy_deps(tmp_path):
    """阅读渲染层（pypdfium2）与入库元数据（pdfplumber）的懒导入点：首次用到才加载、且成功。"""
    from conftest import make_pdf

    pdf = make_pdf(["Lazy Import Probe", "Author: N/A"], tmp_path / "probe.pdf")
    r = _run_py(
        "import json, os, sys\n"
        "from pathlib import Path\n"
        "import zjnote.api.app\n"
        "pre = {m: (m in sys.modules) for m in ('pypdfium2', 'pdfplumber')}\n"
        "from zjnote.config import load_settings\n"
        "from zjnote.reading import render\n"
        "after_module = ('pypdfium2' in sys.modules)\n"
        "err = ''\n"
        "try:\n"
        "    render.page_image(load_settings(), 'nolib/nodoc', 1)   # PDF 不存在 → 显式 FileNotFoundError\n"
        "except FileNotFoundError:\n"
        "    err = 'FileNotFoundError'\n"
        "after_call = ('pypdfium2' in sys.modules)\n"
        "from zjnote.ingest import authors\n"
        "mid = ('pdfplumber' in sys.modules)\n"
        "res = authors.from_pdf_meta(Path(os.environ['B1_06_PDF']))\n"
        "after_ingest = ('pdfplumber' in sys.modules)\n"
        "print('RESULT ' + json.dumps({\n"
        "    'pre': pre, 'after_module': after_module, 'err': err, 'after_call': after_call,\n"
        "    'mid': mid, 'after_ingest': after_ingest,\n"
        "    'meta_result_type': type(res).__name__}))\n",
        home=tmp_path,
        extra_env={"B1_06_PDF": str(pdf)},
    )
    assert r["pre"] == {"pypdfium2": False, "pdfplumber": False}, \
        f"import app 就加载了重库：{r['pre']}"
    assert r["after_module"] is False, "仅 import 渲染模块就加载了 pypdfium2（应是函数内懒导入）"
    assert r["err"] == "FileNotFoundError", f"渲染入口的错误类型变了：{r['err']}"
    assert r["after_call"] is True, "render.page_image() 首次调用后 pypdfium2 仍未加载"
    assert r["mid"] is False, "仅 import 入库模块就加载了 pdfplumber（应是函数内懒导入）"
    assert r["after_ingest"] is True, "from_pdf_meta() 首次调用后 pdfplumber 仍未加载"
    assert r["meta_result_type"] == "list"


# ---------------------------------------------------------------------------
# ③ 懒导入失败必须显式（不许 NameError / 静默）
# ---------------------------------------------------------------------------

def test_lazy_import_failure_is_explicit_module_not_found(tmp_path):
    r = _run_py(
        "import importlib.abc, json, sys\n"
        "class _BlockFastapi(importlib.abc.MetaPathFinder):\n"
        "    def find_spec(self, name, path=None, target=None):\n"
        "        if name == 'fastapi' or name.startswith('fastapi.'):\n"
        "            raise ModuleNotFoundError(\"No module named 'fastapi'\", name='fastapi')\n"
        "        return None\n"
        "sys.meta_path.insert(0, _BlockFastapi())\n"
        "import zjnote.api.app as A\n"
        "kind = ''\n"
        "msg = ''\n"
        "try:\n"
        "    A.create_app()\n"
        "    kind = 'NO-ERROR'\n"
        "except ModuleNotFoundError as e:\n"
        "    kind, msg = 'ModuleNotFoundError', str(e)\n"
        "except NameError as e:\n"
        "    kind, msg = 'NameError', str(e)\n"
        "print('RESULT ' + json.dumps({'kind': kind, 'msg': msg}))\n",
        home=tmp_path,
    )
    assert r["kind"] == "ModuleNotFoundError", (
        f"懒导入失败的类型不对（{r['kind']}）：必须显式 ModuleNotFoundError，"
        "不许 NameError / 静默降级")
    assert "fastapi" in r["msg"], f"错误信息没点名 fastapi：{r['msg']!r}"


# ---------------------------------------------------------------------------
# ⑤ serve 启动期并行预载的开关语义（只在 Linux、可关、reload 不开）
# ---------------------------------------------------------------------------

def test_serve_prefetch_gate(monkeypatch):
    from zjnote.api import cli as api_cli

    monkeypatch.delenv("ZJNOTE_NO_PREFETCH", raising=False)
    monkeypatch.setattr(api_cli.sys, "platform", "win32")
    assert api_cli._prefetch_enabled(False) is False, "Windows 必须不开预载（不退化）"
    monkeypatch.setattr(api_cli.sys, "platform", "linux")
    assert api_cli._prefetch_enabled(False) is True
    assert api_cli._prefetch_enabled(True) is False, "--reload 不该开预载（子进程重新导入）"
    monkeypatch.setenv("ZJNOTE_NO_PREFETCH", "1")
    assert api_cli._prefetch_enabled(False) is False, "ZJNOTE_NO_PREFETCH=1 必须能关"


def test_serve_prefetch_is_best_effort():
    """预载只做 import：不存在的模块也只吞在自己的线程里，调用方拿不到异常。"""
    from zjnote.api import cli as api_cli

    orig = api_cli._PREFETCH_GROUPS
    api_cli._PREFETCH_GROUPS = (("no_such_module_b1_06",),)
    try:
        ths = api_cli._prefetch_start()
        for t in ths:
            t.join(timeout=20)
    finally:
        api_cli._PREFETCH_GROUPS = orig
    assert ths and all(not t.is_alive() for t in ths)


def test_serve_wires_app_object_into_uvicorn(monkeypatch):
    """`_serve` 在 reload=False 时把 **app 对象**（而不是导入字符串）交给 uvicorn。"""
    from zjnote.api import cli as api_cli
    from zjnote.api import app as app_mod

    calls: dict = {}

    class _FakeUvicorn:
        @staticmethod
        def run(*a, **kw):
            calls["run"] = (a, kw)

    class _FakeSettings:
        server = {"host": "127.0.0.1", "port": 18771}
        library_root = "/tmp/nowhere"

    class _Args:
        host = None
        port = None
        reload = False
        open = False

    sentinel = object()

    def _fake_create_app(settings=None, **kw):
        calls["create_app"] = {"settings": settings, "kw": kw}
        return sentinel

    monkeypatch.setattr(api_cli, "load_settings", lambda: _FakeSettings())
    monkeypatch.setenv("ZJNOTE_NO_PREFETCH", "1")
    monkeypatch.setattr(app_mod, "create_app", _fake_create_app)
    monkeypatch.setitem(sys.modules, "uvicorn", _FakeUvicorn)

    assert api_cli._serve(_Args()) == 0
    assert "create_app" in calls, "未调用 create_app"
    assert calls["create_app"]["settings"] is not None, \
        "_serve 应把已加载的 settings 传给 create_app（少读一次配置）"
    args, kwargs = calls["run"]
    assert args and args[0] is sentinel, "reload=False 时应传 app 对象（不是导入字符串）"
    assert kwargs.get("reload") in (None, False)
    assert kwargs.get("port") == 18771
