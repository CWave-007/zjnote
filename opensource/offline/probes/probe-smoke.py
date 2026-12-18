"""开发期冒烟探针：在**真 Windows** 上验证离线包"解压即用"的每一层（不需要装 Python）。

用法（在解压后的包根执行，Windows 侧）：
    runtime\\python.exe -X utf8 scripts\\probe-smoke.py

它与 `win-verify.ps1` 的分工：本文件是纯 Python、可在任何 shell 里跑，输出逐项 PASS/FAIL，
用于**构建方**回归；`win-verify.ps1` 是给用户的自检（含 PowerShell 环境信息）。
不进 zip 也行；需要进 zip 时由构建器复制到 `scripts/`。
"""
import json
import os
import pathlib
import socket
import subprocess
import sys
import time
import urllib.request

root = pathlib.Path(__file__).resolve().parent.parent      # 包根（scripts/ 的上一级）
os.environ["ZJNOTE_HOME"] = str(root / "library")
ok = fail = 0


def say(cond, name, detail=""):
    global ok, fail
    if cond:
        ok += 1
    else:
        fail += 1
    print(("[PASS] " if cond else "[FAIL] ") + name + (": " + str(detail) if detail else ""), flush=True)


say(sys.version_info[:2] == (3, 12), "嵌入式 Python 版本", sys.version.split()[0])
mods = ["fastapi", "uvicorn", "pdfplumber", "pypdfium2", "pypdf", "numpy", "PIL", "cv2",
        "yaml", "requests", "onnxruntime", "rapidocr_onnxruntime"]
for m in mods:
    try:
        __import__(m)
        say(True, "import " + m, "ok")
    except Exception as e:
        say(False, "import " + m, f"{type(e).__name__}: {e}")

import zjnote
say(True, "zjnote 版本", zjnote.__version__)
from zjnote.config import load_settings
from zjnote.core import store
s = load_settings()
s.ensure_dirs()
say(pathlib.Path(s.library_root) == root / "library", "库根指向包内 library/", s.library_root)

r = subprocess.run([sys.executable, "-m", "zjnote", "index", "build"], text=True, capture_output=True)
say(r.returncode == 0, "建索引", ((r.stdout or "") + (r.stderr or "")).strip().splitlines()[-1:] or "")
c = store.connect(s)
ndocs = c.execute("select count(*) from documents").fetchone()[0]
nchunks = c.execute("select count(*) from chunks").fetchone()[0]
say(ndocs >= 3, "文档数", ndocs)
say(nchunks > 0, "块数", nchunks)

from zjnote.rag import retrieve
hits = retrieve.search(s, "paged attention kv cache", limit=3)
say(bool(hits), "检索命中", [(h["doc_id"], h.get("page")) for h in hits[:2]])

from zjnote.reading import layout as L
pb = L.page_blocks(s, "ml.serving/demo-paged-attention", 1)
say(bool(pb.get("blocks")), "版面块", f"{len(pb.get('blocks') or [])} 块")
from zjnote.reading import render
png = render.page_png(s, "ml.serving/demo-paged-attention", 1)
say(png[:8] == b"\x89PNG\r\n\x1a\n", "渲染 PNG", f"{len(png)} 字节")

# OCR：可用性 + 真跑一次（内置 OCR 是用户明确要求的能力，必须验到"能识别"）
from zjnote.reading import labels
say(isinstance(labels.ocr_available(), bool), "OCR 可用性探测", labels.ocr_available())
try:
    boxes = labels.ocr_boxes(png, min_h=0)
    say(bool(boxes), "OCR 真跑（识别框数）", len(boxes))
except Exception as e:
    say(False, "OCR 真跑", f"{type(e).__name__}: {e}")

port_s = socket.socket()
port_s.bind(("127.0.0.1", 0))
port = port_s.getsockname()[1]
port_s.close()
proc = subprocess.Popen([sys.executable, "-m", "zjnote", "serve", "--port", str(port)],
                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
url = f"http://127.0.0.1:{port}/api/v1/health"
body = {}
ready = False
for _ in range(90):
    try:
        with urllib.request.urlopen(url, timeout=2) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        if resp.status == 200:
            ready = True
            break
    except Exception:
        time.sleep(1)
say(ready, "服务健康检查", url)
if ready:
    say(body.get("version") == zjnote.__version__, "health.version", body.get("version"))
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/v1/papers", timeout=15) as resp:
        papers = json.loads(resp.read().decode("utf-8"))
    items = papers.get("items") or papers.get("papers") or []
    say(bool(items), "文献池 API", f"{len(items)} 条")
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=15) as resp:
        html = resp.read().decode("utf-8", "replace")
    say("<html" in html.lower(), "前端首页", f"{len(html)} 字节")
proc.terminate()
try:
    proc.wait(timeout=10)
except Exception:
    proc.kill()
say(True, "服务已停止", "")
print(f"\n结论：通过 {ok} 项，失败 {fail} 项", flush=True)
sys.exit(0 if fail == 0 else 1)
