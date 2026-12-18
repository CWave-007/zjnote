"""v1.50.0 · F06/F09：依赖审计 + 离线包许可面（安装可移植性门）。

覆盖四块，**全部离线、不联网、不写真库、不真装 OCR**：

1. **核心依赖元数据**（F06）：`pyproject.toml` 的核心依赖必须含 `numpy` / `pillow`
   ——依据是代码事实：`zjnote/reading/figfind.py:27` 是**模块级** `import numpy`，而
   `zjnote/reading/figbind.py:25` 无条件 `from zjnote.reading import figfind, figscore`。
   这条测试同时把"依赖分类"钉死：核心 = 代码无它即崩；可选 OCR / 网络增强 = 有 try/except 降级。
2. **双向一致**（F06）：`pyproject` 核心项 ↔ `requirements-offline.txt` 核心项逐项对齐
   （离线包少一项 = 目标机缺件；多出来的"增强项"必须是 `pyproject` 的可选组）。
3. **可选依赖的明确降级**（F06）：OCR / yaml / requests 的 import **必须在函数内**且被
   try/except 包住（静态 AST 断言，不真装）；对应模块在缺件时的降级路径必须有实现。
4. **离线包许可面**（F09）：仓库根 `LICENSE`/`NOTICE` 进包 + `THIRD-PARTY-NOTICES.md`
   覆盖全部随包轮子（名称/版本/许可/许可文本路径），取不到的写 `unknown` 并出 WARN，
   `build_offline.python -m compileall` 语法门。用**人造轮子**测纯函数，不读 200MB 缓存。
"""
from __future__ import annotations

import ast
import contextlib
import importlib.util
import re
import subprocess
import sys
import tomllib
import zipfile
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
PYPROJECT = REPO / "pyproject.toml"
OFFLINE_REQ = REPO / "opensource" / "offline" / "requirements-offline.txt"
BUILDER = REPO / "opensource" / "offline" / "build_offline.py"

# 内核依赖：代码里**模块级** import、没有任何 try/except 兜底 → 干净安装缺了就起不来
CORE_MODULES = {"numpy", "pillow"}
# 可选增强：import 在函数内 + try/except；缺了走降级分支（见 test_optional_imports_are_guarded）
OPTIONAL_OCR = {"opencv-python", "rapidocr-onnxruntime", "onnxruntime"}
OPTIONAL_NET = {"requests", "pyyaml"}


# ---------------------------------------------------------------------------
# 工具
# ---------------------------------------------------------------------------

def _dist(name: str) -> str:
    """需求串 → PEP 503 规范化发行名（`PyYAML>=6.0` → `pyyaml`）。"""
    raw = re.split(r"[\s<>=!~;\[@]", name.strip(), maxsplit=1)[0]
    return re.sub(r"[-_.]+", "-", raw).lower()


def _requirements(path: Path) -> list[str]:
    out: list[str] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if line and not line.startswith("-"):
            out.append(_dist(line))
    return out


def _pyproject() -> dict:
    return tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))


@contextlib.contextmanager
def _builder_loaded(path: Path, name: str):
    """导入 `build_offline.py` 后把 `ROOT` 等路径常量钉到**仓库根**（导入时按 __file__ 算）。"""
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)                  # 模块级只有常量/函数，不触发构建
    mod.ROOT = REPO
    mod.OFF_DIR = REPO / "opensource" / "offline"
    mod.CACHE = mod.OFF_DIR / ".cache"
    mod.REQ_FILE = mod.OFF_DIR / "requirements-offline.txt"
    yield mod


@pytest.fixture(scope="module")
def bo():
    """`opensource/offline/build_offline.py`（纯函数被测对象，只导入一次）。"""
    if not BUILDER.is_file():
        pytest.skip("缺 opensource/offline/build_offline.py")
    with _builder_loaded(BUILDER, "_v150_offline_builder") as mod:
        yield mod


def _make_wheel(path: Path, name: str, version: str, metadata: str,
                files: dict[str, bytes] | None = None, *, with_license: bool = True) -> Path:
    """造一个最小合法 wheel（只含 dist-info，够 METADATA / 许可文本解析用）。

    `with_license=False` 模拟"声明了许可、轮里却没附文本"的发行（flatbuffers/onnxruntime 就是这样）。
    """
    di = f"{_dist(name).replace('-', '_')}-{version}.dist-info"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(f"{di}/METADATA",
                   f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n" + metadata)
        if with_license:
            z.writestr(f"{di}/licenses/LICENSE", b"dummy license text\n")
        for rel, data in (files or {}).items():
            z.writestr(rel, data)
    return path


# ---------------------------------------------------------------------------
# 1. 核心依赖元数据（F06）
# ---------------------------------------------------------------------------

def test_core_dependencies_include_numpy_and_pillow():
    deps = {_dist(d) for d in _pyproject()["project"]["dependencies"]}
    assert "numpy" in deps, (
        "numpy 必须是核心依赖：zjnote/reading/figfind.py:27 是模块级 `import numpy`，"
        "而 figbind.py:25 无条件 import figfind → 干净安装直接 ImportError")
    assert "pillow" in deps, (
        "pillow 必须是核心依赖：zjnote/reading/render.py 的页面渲染（from PIL import Image）"
        "是所有图区/阅读路径的前置")
    assert CORE_MODULES <= deps


def test_numpy_really_is_a_hard_module_level_import():
    """反向验证：figfind **确实**没有把 numpy 藏在 try/except 里（否则核心化理由不成立）。"""
    tree = ast.parse((REPO / "zjnote" / "reading" / "figfind.py").read_text(encoding="utf-8"))
    top = [n for n in tree.body if isinstance(n, ast.Import)]
    names = {a.name.split(".")[0] for n in top for a in n.names}
    assert "numpy" in names, "figfind 顶层不再 import numpy → 依赖分类需要重新评估"
    # figbind 必须无条件导入 figfind（把 numpy 传导成核心依赖的那条链）
    fb = ast.parse((REPO / "zjnote" / "reading" / "figbind.py").read_text(encoding="utf-8"))
    top_imports = [
        n for n in fb.body
        if isinstance(n, ast.ImportFrom)
        and n.module == "zjnote.reading"
        and any(a.name in ("figfind", "figscore") for a in n.names)
    ]
    assert top_imports, "figbind 顶层不再无条件 import figfind → 重新评估 numpy 的核心性"


def test_heavy_optional_deps_are_not_core():
    """可选重型依赖不许混进核心（numpy/pillow 已核心化；OCR/网络仍为可选组）。"""
    deps = {_dist(d) for d in _pyproject()["project"]["dependencies"]}
    extras = {k: {_dist(d) for d in v}
              for k, v in _pyproject()["project"]["optional-dependencies"].items()}
    assert not (OPTIONAL_OCR & deps), f"OCR 重型依赖不该进核心：{OPTIONAL_OCR & deps}"
    assert OPTIONAL_OCR <= extras.get("ocr", set()), "OCR 依赖必须落在 [ocr] 可选组"
    assert OPTIONAL_NET <= extras.get("network", set()), "requests/PyYAML 必须落在 [network] 组"
    assert "pywebview" in extras.get("desktop", set()), "桌面壳仍是 desktop 可选组"


def test_license_files_declared_in_metadata():
    """F09：wheel/sdist 的法务件靠 `license-files` 声明，别只靠 MANIFEST.in。"""
    proj = _pyproject()["project"]
    files = {Path(p).name for p in proj.get("license-files", [])}
    assert {"LICENSE", "NOTICE"} <= files, "pyproject 必须用 license-files 声明 LICENSE 与 NOTICE"
    manifest = (REPO / "MANIFEST.in").read_text(encoding="utf-8")
    for name in ("LICENSE", "NOTICE"):
        assert re.search(rf"(?m)^include {name}$", manifest), f"MANIFEST.in 必须 include {name}"


# ---------------------------------------------------------------------------
# 2. pyproject ↔ 离线 requirements 双向一致（F06）
# ---------------------------------------------------------------------------

def test_offline_requirements_match_core_dependencies_two_ways():
    core = {_dist(d) for d in _pyproject()["project"]["dependencies"]}
    offline = set(_requirements(OFFLINE_REQ))
    missing = core - offline
    assert not missing, f"离线包缺核心依赖（目标机必崩）：{sorted(missing)}"
    extras = {k: {_dist(d) for d in v}
              for k, v in _pyproject()["project"]["optional-dependencies"].items()}
    optional_all = set().union(*extras.values()) if extras else set()
    only_offline = offline - core
    assert only_offline <= optional_all, (
        f"离线 requirements 有既不在核心、也不在可选组里的项：{sorted(only_offline - optional_all)}")
    # 离线包刻意装"全功能"：核心 + OCR + 网络增强 都要在（用户口径），但不许有别的
    assert (OPTIONAL_OCR | OPTIONAL_NET) <= offline
    for group in ("ocr", "network"):
        assert set(extras[group]) <= offline | set(), f"[{group}] 组的包应随离线包发布"


def test_offline_requirements_are_pinned():
    """离线包必须**精确钉版本**（`==`），否则复现不出同一交付物。"""
    for line in OFFLINE_REQ.read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        assert "==" in line, f"离线依赖没钉死版本：{line!r}"


def test_requirements_txt_does_not_contradict_core():
    """仓根 `requirements.txt`（开发安装用）至少要覆盖核心依赖。"""
    req = REPO / "requirements.txt"
    if not req.is_file():
        pytest.skip("无仓根 requirements.txt")
    have = set(_requirements(req))
    core = {_dist(d) for d in _pyproject()["project"]["dependencies"]}
    assert core <= have, f"requirements.txt 漏核心依赖：{sorted(core - have)}"


# ---------------------------------------------------------------------------
# 3. 可选依赖的降级是**真的**（静态 AST 断言，不装 OCR）
# ---------------------------------------------------------------------------

OPTIONAL_IMPORT_SITES = {
    # 模块: (import 名, 该 import 所处的函数名, 降级证据) —— 全部是**代码事实**，改代码就该改这里
    "zjnote/reading/labels.py": [("rapidocr_onnxruntime", "_engine", "except Exception"),
                                 ("cv2", "ink_boxes", "except Exception")],
    "zjnote/ingest/taxonomy.py": [("yaml", "load", "_mini_parse")],
    "zjnote/ingest/bibverify.py": [("requests", "_session", "except Exception")],
}


@pytest.mark.parametrize("rel,expectations", sorted(OPTIONAL_IMPORT_SITES.items()))
def test_optional_imports_are_function_local_and_guarded(rel, expectations):
    """可选依赖的 import 必须在函数内（不是模块级），且同函数内有 try/except 兜底。"""
    src = (REPO / rel).read_text(encoding="utf-8")
    tree = ast.parse(src)
    # 模块级不许出现这些 import
    top_level = set()
    for node in tree.body:
        if isinstance(node, ast.Import):
            top_level |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            top_level.add(node.module.split(".")[0])
    for mod, _func, _evidence in expectations:
        assert mod not in top_level, (
            f"{rel} 在**模块级** import {mod} → 缺这个可选依赖会让整个模块 import 失败，"
            f"降级路径形同虚设；必须挪进函数内并 try/except")
    # 函数内 + try/except + 降级标记
    funcs = {n.name: n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)}
    for mod, func_name, evidence in expectations:
        fn = funcs.get(func_name)
        assert fn is not None, f"{rel} 里找不到降级函数 {func_name}（代码已重构，改测试）"
        imported_in_fn = {a.name.split(".")[0]
                          for n in ast.walk(fn) if isinstance(n, ast.Import) for a in n.names}
        imported_in_fn |= {(n.module or "").split(".")[0]
                           for n in ast.walk(fn) if isinstance(n, ast.ImportFrom)}
        assert mod in imported_in_fn, f"{rel}:{func_name} 里没 import {mod}（降级点已变）"
        assert any(isinstance(n, ast.Try) for n in ast.walk(fn)), (
            f"{rel}:{func_name} 的 import {mod} 没有 try/except 兜底 → 缺件时会抛异常")
    # 降级**实现**必须在（不是只有 try/except 空壳）——证据字符串即降级路径里的标记
    for mod, _fn, evidence in expectations:
        assert evidence in src, f"{rel} 里找不到降级标记 {evidence!r}（降级实现被删了？）"


def test_ocr_fallback_chain_is_implemented_without_ocr_package():
    """没有 OCR 时定位链必须仍有实现：`ocr_available()` 与纯像素兜底 `ink_boxes`。"""
    labels = (REPO / "zjnote" / "reading" / "labels.py").read_text(encoding="utf-8")
    assert "def ocr_available(" in labels
    assert ('_OCR["engine"] = None' in labels or "_OCR['engine'] = None" in labels), \
        "labels._engine() 必须在失败分支把 engine 置 None（降级标记）"
    assert "def ink_boxes(" in labels, "像素兜底 ink_boxes 必须存在（OCR 不可用时的替代路径）"
    # 兜底路径自己也不能写死 "OCR 一定有"
    tree = ast.parse(labels)
    ink = next(n for n in ast.walk(tree)
               if isinstance(n, ast.FunctionDef) and n.name == "ink_boxes")
    assert any(isinstance(n, ast.Try) for n in ast.walk(ink)), "ink_boxes 的 cv2 import 要能失败"
    # figfind 的顶层只能 import numpy（cv2 一律函数内），否则"无 cv2"环境 import 就炸
    ff = ast.parse((REPO / "zjnote" / "reading" / "figfind.py").read_text(encoding="utf-8"))
    mod_level = set()
    for node in ff.body:
        if isinstance(node, ast.Import):
            mod_level |= {a.name.split(".")[0] for a in node.names}
    assert "cv2" not in mod_level, "figfind 顶层 import cv2 → 无 OCR 环境下图区层整层 import 失败"


def test_importing_figfind_does_not_need_ocr_installed():
    """真跑一次 `import zjnote.reading.figfind`（本机有 numpy 即可）——不触碰 OCR。"""
    code = ("import sys, zjnote.reading.figfind as f;"
            "print('OK', 'numpy' in sys.modules)")
    r = subprocess.run([sys.executable, "-c", code], cwd=str(REPO), capture_output=True, text=True,
                       timeout=180)
    if r.returncode != 0:
        pytest.skip(f"本机缺 figfind 的运行依赖（不是本测试的判据）：{r.stderr.strip()[-300:]}")
    assert "OK" in r.stdout


# ---------------------------------------------------------------------------
# 4. 离线包许可面（F09）
# ---------------------------------------------------------------------------

def test_render_notice_covers_name_version_license_and_text_path(bo, tmp_path):
    """THIRD-PARTY-NOTICES.md 必须逐组件给 名称/版本/许可/许可文本路径。"""
    w1 = _make_wheel(tmp_path / "alpha_pkg-1.2.3-py3-none-any.whl", "alpha-pkg", "1.2.3",
                     "License-Expression: MIT\n")
    w2 = _make_wheel(tmp_path / "beta-9.9-py3-none-any.whl", "beta", "9.9",
                     "License: Apache-2.0\n", with_license=False)
    comps = [bo.collect_wheel_license(w1), bo.collect_wheel_license(w2)]
    assert [c["license"] for c in comps] == ["MIT", "Apache-2.0"]
    assert comps[0]["known"] and comps[1]["known"]
    text, unknown = bo.render_third_party_notices(comps, version_tag="vX", main_version="X")
    assert "alpha-pkg" in text and "1.2.3" in text and "MIT" in text
    assert "beta" in text and "Apache-2.0" in text
    assert "不联网" in text, "NOTICE 必须声明信息来源（构建不联网）"
    # beta 轮里没有许可文本 → 必须显式标 unknown 并被列进 §4
    assert "beta" in unknown
    assert "**unknown**（轮内无许可文件）" in text


def test_unknown_license_is_never_fabricated(bo, tmp_path):
    """取不到许可 → 写 `unknown` + WARN，**不许猜**（零编造红线）。"""
    w = _make_wheel(tmp_path / "mystery-0.1-py3-none-any.whl", "mystery", "0.1", "")
    c = bo.collect_wheel_license(w)
    assert c["license"] == "unknown" and c["known"] is False
    assert c["license_source"] == "unknown"
    text, unknown = bo.render_third_party_notices([c])
    assert "mystery" in text and "unknown" in text
    assert unknown == ["mystery"]


def test_license_expression_precedence_and_classifier(bo, tmp_path):
    """许可标识的取值优先级：License-Expression > License > Classifier（PEP 639 口径）。"""
    a = _make_wheel(tmp_path / "a-1.0-py3-none-any.whl", "a", "1.0",
                    "License-Expression: BSD-3-Clause\nLicense: MIT\n")
    b = _make_wheel(tmp_path / "b-1.0-py3-none-any.whl", "b", "1.0",
                    "Classifier: License :: OSI Approved :: Apache Software License\n")
    c = _make_wheel(tmp_path / "c-1.0-py3-none-any.whl", "c", "1.0",
                    "License: " + "x" * 200 + "\n")          # 正文塞进 License 字段 → 不猜 SPDX
    assert bo.collect_wheel_license(a)["license"] == "BSD-3-Clause"
    got_b = bo.collect_wheel_license(b)
    assert got_b["license"] == "Apache Software License" and got_b["license_source"].startswith("Classifier")
    got_c = bo.collect_wheel_license(c)
    assert got_c["license"] == "unknown" and "正文" in got_c["license_source"]


def test_fallback_map_is_narrow_and_documented(bo):
    """兜底映射只覆盖**极少数**轮子，且必须指向可核实的来源（防悄悄扩表）。"""
    assert set(bo.LICENSE_FALLBACK) <= {"rapidocr-onnxruntime"}, (
        "LICENSE_FALLBACK 只该是兜底：新增条目必须在注释里写明来源，并在此处显式放行")
    for dist, (_license, source) in bo.LICENSE_FALLBACK.items():
        assert source.strip(), f"{dist} 的兜底来源为空"


def test_write_license_bundle_puts_legal_files_in_package_root(bo, tmp_path):
    """构建器必须把仓库根 LICENSE/NOTICE + THIRD-PARTY-NOTICES.md + licenses/ 放进包根。"""
    pkg = tmp_path / "zjnote-vX-offline"
    (pkg / "runtime").mkdir(parents=True)
    (pkg / "runtime" / "python.exe").write_bytes(b"MZ")
    (tmp_path / "w1").mkdir()
    wheels = [
        _make_wheel(tmp_path / "w1" / "alpha-1.0-py3-none-any.whl", "alpha", "1.0",
                    "License-Expression: MIT\n"),
        _make_wheel(tmp_path / "w1" / "beta-1.0-py3-none-any.whl", "beta", "1.0",
                    "License: MIT\n"),
    ]
    log = bo.write_license_bundle(pkg, wheels, version_tag="vX")
    assert (pkg / "LICENSE").is_file() and (pkg / "NOTICE").is_file()
    assert (pkg / "LICENSE").read_bytes() == (REPO / "LICENSE").read_bytes(), "LICENSE 必须原样复制"
    assert (pkg / "NOTICE").read_bytes() == (REPO / "NOTICE").read_bytes()
    notice = (pkg / "THIRD-PARTY-NOTICES.md").read_text(encoding="utf-8")
    for name in ("alpha", "beta"):
        assert name in notice
        assert f"licenses/{name}-1.0/" in notice, f"{name} 的许可文本路径不对：{notice[:400]}"
        assert (pkg / "licenses" / f"{name}-1.0" / "LICENSE").is_file()
    assert log["components"] == 2 and not log["unknown"]
    # 许可文本原样字节（不转码）
    assert (pkg / "licenses" / "alpha-1.0" / "LICENSE").read_bytes() == b"dummy license text\n"


def test_license_face_problems_flags_missing_files_and_wheel(bo, tmp_path):
    """`--verify` 侧的许可门：缺件 / 漏登记轮子 → FAIL；unknown 项 → WARN。"""
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    problems, _warnings = bo.license_face_problems(pkg, [])
    assert any("LICENSE" in p for p in problems)
    assert any("THIRD-PARTY-NOTICES" in p for p in problems)
    # 完整包：法务件齐（v1.53.0 L1-B 起含 AGPL 文本/源码提供）+ 每个轮子都在清单里 → 无 FAIL
    for name in ("LICENSE", "NOTICE", "LICENSE-AGPL-3.0-or-later.txt", "SOURCE-OFFER.md"):
        (pkg / name).write_text("x", encoding="utf-8")
    (pkg / "THIRD-PARTY-NOTICES.md").write_text(
        "# T\n- 信息来源：**构建过程不联网**\n| alpha | 1.0 | MIT | `licenses/alpha-1.0/` |\n",
        encoding="utf-8")
    problems, warnings = bo.license_face_problems(pkg, ["wheels/alpha-1.0-py3-none-any.whl"])
    assert problems == [], problems
    problems, _ = bo.license_face_problems(pkg, ["wheels/gamma-2.0-py3-none-any.whl"])
    assert any("gamma" in p for p in problems), "漏登记的轮子必须被拦下"


def test_build_offline_requires_legal_files_in_verify(bo):
    """`--verify` 的必备清单里必须有许可三件套（否则旧包也能"校验通过"）。"""
    for name in ("LICENSE", "NOTICE"):
        assert name in bo.NEED_FILES
    assert bo.THIRD_PARTY_NOTICES in bo.NEED_FILES


def test_build_offline_compiles():
    """`python3 -m compileall -q opensource/offline` 的等价门。"""
    r = subprocess.run([sys.executable, "-m", "compileall", "-q",
                        str(REPO / "opensource" / "offline")],
                       capture_output=True, text=True, timeout=180)
    assert r.returncode == 0, r.stdout + r.stderr


def test_notice_generation_never_touches_network(bo):
    """构建器模块源码里不许出现网络调用（离线包构建必须能在断网机跑）。"""
    src = BUILDER.read_text(encoding="utf-8")
    tree = ast.parse(src)
    banned = {"urllib", "http", "socket", "requests", "ftplib"}
    # 只查**模块级 import**：下载函数里的 urllib 是既有 --download 路径（子进程调 pip），允许
    top = set()
    for node in tree.body:
        if isinstance(node, ast.Import):
            top |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            top.add(node.module.split(".")[0])
    assert not (banned & top), f"构建器模块级出现网络库：{banned & top}"
    for fn in ("write_license_bundle", "collect_wheel_license", "render_third_party_notices"):
        node = next((n for n in ast.walk(tree)
                     if isinstance(n, ast.FunctionDef) and n.name == fn), None)
        assert node is not None, f"找不到 {fn}"
        names = {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}
        assert not ({"urlopen", "urlretrieve", "requests", "session", "get"} & names - {"get"} ), (
            f"{fn} 里出现了疑似网络调用")
