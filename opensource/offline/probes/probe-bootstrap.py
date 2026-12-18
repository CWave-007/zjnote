"""开发期探针：模拟 `run.bat` 的首次环境准备（解 pip 轮子 → 离线装依赖），可单独重跑。

用法（Windows 侧，包根）：runtime\\python.exe -X utf8 scripts\\probe-bootstrap.py
"""
import glob
import pathlib
import subprocess
import sys
import time
import zipfile

root = pathlib.Path(__file__).resolve().parent.parent
deps = root / "deps"
deps.mkdir(exist_ok=True)
sys.path.insert(0, str(deps))
pips = sorted(glob.glob(str(root / "wheels" / "pip-*.whl")))
if pips and not (deps / "pip").is_dir():
    zipfile.ZipFile(pips[0]).extractall(deps)
    print("pip 已解进 deps/", flush=True)
t0 = time.time()
r = subprocess.run([sys.executable, "-m", "pip", "install", "--no-index",
                    "--find-links", str(root / "wheels"), "--target", str(deps),
                    "--disable-pip-version-check", "-q",
                    "-r", str(root / "requirements-offline.txt")])
print(f"bootstrap rc={r.returncode} {time.time() - t0:.1f}s", flush=True)
sys.exit(r.returncode)
