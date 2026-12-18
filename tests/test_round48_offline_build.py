"""R48-P5：离线包构建器加固（白名单 / 版本一致 / 密钥扫描 / 探针 schema）纯函数单测。

覆盖四块（全部离线、不碰真库、不联网）：
  1. **打包白名单**（P0-5 J-06 的根治）：`*.bak*`（含 v1.45.1 混入的 `.bak-p2b`）、
     `*.tmp`/`*.orig`/`*~`、`__pycache__/**`、`*.pyc`、`.env`/`secrets.json`/`*.sqlite`/`*.pem`
     一律不进包；`.sql`/`.bin`/`.mjs`/`web/vendor` 等真资产必须留在白名单里（防静默丢件）。
  2. **包内一致性断言**：VERSION == 主仓 `__version__` == 包内 `zjnote/__init__.py`；
     README 不滞后（V-04 类）；CHANGELOG 有该版本条目（V-03 类）；种子
     `library/zjnote.json` 的 providers/routes 为空；明文 `sk-` 命中即拦。
  3. **`--verify` 集成**：用最小人造包跑通"通过 + 混入 .bak 后失败"两个方向
     （不重建 200MB 大包，也不会写 /mnt/e）。
  4. **probe-full 报告 schema**：`zjnote-offline-probe/1` 的必填字段/计数自洽性，
     以及 `--strict` 下 SKIP 计失败的语义。
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
BUILDER = REPO / "opensource" / "offline" / "build_offline.py"
PROBE = REPO / "opensource" / "offline" / "probes" / "probe-full.py"


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def bo():
    return _load(BUILDER, "_r48_offline_builder")


@pytest.fixture(scope="module")
def probe():
    return _load(PROBE, "_r48_probe_full")


# ---------------------------------------------------------------------------
# 1. 打包白名单
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("rel", [
    "zjnote/api/app.py",
    "zjnote/data/taxonomy.yaml",
    "zjnote/reading/glossary_dict.json",
    "zjnote/reading/figure_vocab.bin",
    "zjnote/core/migrations/0001_init.sql",
    "web/index.html",
    "web/js/app.js",
    "web/vendor/pdfjs/pdf.min.mjs",
    "web/css/app.css",
    "web/vendor/pdfjs/LICENSE",
])
def test_whitelist_keeps_real_assets(bo, rel):
    """白名单不能误杀真资产（丢件和混入杂物同样是发布事故）。"""
    assert bo.is_payload_path(rel), f"{rel} 被错误剔除：{bo.payload_violation(rel)}"


@pytest.mark.parametrize("rel", [
    "zjnote/data/taxonomy.yaml.bak-p2b",     # ← v1.45.1 实际混入的那个（J-06）
    "zjnote/data/taxonomy.yaml.bak",
    "zjnote/data/taxonomy.yaml.bak.1",
    "zjnote/config.py.orig",
    "zjnote/config.py.rej",
    "zjnote/api/app.py.tmp",
    "zjnote/api/app.py~",
    "zjnote/__pycache__/app.cpython-312.pyc",
    "zjnote/api/__pycache__/app.cpython-314.pyc",
    "web/js/app.js.pyc",
    "web/.env",
    "web/.env.local",
    "web/secrets.json",
    "zjnote/data/x.sqlite3",
    "zjnote/data/x.db",
    "zjnote/certs/x.pem",
    "zjnote/certs/x.key",
    "zjnote/gold/grounding.json",            # 开发期评测夹具，不随包（旧行为保留）
    "zjnote/notes.docx",                      # 扩展名不在白名单
])
def test_whitelist_rejects_junk(bo, rel):
    assert not bo.is_payload_path(rel), f"{rel} 不该进包"
    assert bo.payload_violation(rel)


def test_whitelist_rejects_outside_roots(bo):
    assert not bo.is_payload_path("README.md")
    assert "不在白名单根" in bo.payload_violation("README.md")


def test_iter_payload_files_drops_backups(bo, tmp_path):
    """真实文件树里放一个 .bak（复现 J-06 场景），必须被剔除且原因可读。"""
    (tmp_path / "zjnote" / "data").mkdir(parents=True)
    (tmp_path / "zjnote" / "data" / "taxonomy.yaml").write_text("root: x\n", encoding="utf-8")
    (tmp_path / "zjnote" / "data" / "taxonomy.yaml.bak-p2b").write_text("old\n", encoding="utf-8")
    (tmp_path / "zjnote" / "__pycache__").mkdir()
    (tmp_path / "zjnote" / "__pycache__" / "x.pyc").write_bytes(b"\x00")
    (tmp_path / "web").mkdir()
    (tmp_path / "web" / "index.html").write_text("<html></html>", encoding="utf-8")
    keep, dropped = bo.iter_payload_files(tmp_path)
    kept = {p.relative_to(tmp_path).as_posix() for p in keep}
    assert kept == {"zjnote/data/taxonomy.yaml", "web/index.html"}
    reasons = dict(dropped)
    assert "zjnote/data/taxonomy.yaml.bak-p2b" in reasons
    assert reasons["zjnote/data/taxonomy.yaml.bak-p2b"] == "备份/临时/字节码/密钥类文件名"
    assert "zjnote/__pycache__/x.pyc" in reasons


def test_copy_code_excludes_backup_and_ships_docs(bo, tmp_path, monkeypatch):
    """`copy_code()`（构建实际走的路径）不拷 .bak，但拷包级文档。"""
    src = tmp_path / "src"
    (src / "zjnote").mkdir(parents=True)
    (src / "zjnote" / "__init__.py").write_text('__version__ = "1.2.3"\n', encoding="utf-8")
    (src / "zjnote" / "taxonomy.yaml.bak-p2b").write_text("old\n", encoding="utf-8")
    (src / "web").mkdir()
    (src / "web" / "index.html").write_text("<html></html>", encoding="utf-8")
    for name in ("README.md", "CHANGELOG.md", "requirements.txt", "pyproject.toml"):
        (src / name).write_text(f"# {name}\n", encoding="utf-8")
    req = tmp_path / "requirements-offline.txt"
    req.write_text("fastapi==0.0.1\n", encoding="utf-8")
    monkeypatch.setattr(bo, "ROOT", src)
    monkeypatch.setattr(bo, "REQ_FILE", req)
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    counts = bo.copy_code(pkg)
    assert counts["dropped"] == 1
    assert (pkg / "zjnote" / "__init__.py").is_file()
    assert not (pkg / "zjnote" / "taxonomy.yaml.bak-p2b").exists()
    assert (pkg / "README.md").is_file() and (pkg / "CHANGELOG.md").is_file()
    assert (pkg / "requirements-offline.txt").read_text(encoding="utf-8") == "fastapi==0.0.1\n"


# ---------------------------------------------------------------------------
# 2. 包内卫生 / 白名单两向
# ---------------------------------------------------------------------------

def test_hygiene_violations_catches_zip_style_paths(bo):
    names = [
        "zjnote-v1.45.1-offline/VERSION",
        "zjnote-v1.45.1-offline/zjnote/data/taxonomy.yaml.bak-p2b",   # J-06 原案
        "zjnote-v1.45.1-offline/zjnote/__pycache__/app.pyc",
        "zjnote-v1.45.1-offline/library/.env",
        "zjnote-v1.45.1-offline/library/x.sqlite",
        "zjnote-v1.45.1-offline/scripts/probe-full.py",
        "zjnote-v1.45.1-offline/停止系统.bat",
    ]
    bad = bo.hygiene_violations(names)
    assert "zjnote-v1.45.1-offline/zjnote/data/taxonomy.yaml.bak-p2b" in bad
    assert "zjnote-v1.45.1-offline/zjnote/__pycache__/app.pyc" in bad
    assert "zjnote-v1.45.1-offline/library/.env" in bad
    assert "zjnote-v1.45.1-offline/library/x.sqlite" in bad
    assert "zjnote-v1.45.1-offline/VERSION" not in bad
    assert "zjnote-v1.45.1-offline/scripts/probe-full.py" not in bad


def test_non_whitelisted_payload(bo):
    names = ["zjnote/api/app.py", "zjnote/data/taxonomy.yaml.bak-p2b",
             "web/index.html", "library/zjnote.json", "runtime/python.exe"]
    bad = bo.non_whitelisted_payload(names)
    assert bad == ["zjnote/data/taxonomy.yaml.bak-p2b"]


def test_assert_package_clean_raises_on_backup(bo, tmp_path):
    pkg = tmp_path / "pkg"
    (pkg / "zjnote").mkdir(parents=True)
    (pkg / "zjnote" / "x.py").write_text("x = 1\n", encoding="utf-8")
    bo.assert_package_clean(pkg)                     # 干净包：不抛
    (pkg / "zjnote" / "x.py.bak").write_text("old\n", encoding="utf-8")
    with pytest.raises(SystemExit) as ei:
        bo.assert_package_clean(pkg)
    assert "J-06" in str(ei.value)


# ---------------------------------------------------------------------------
# 3. 版本一致性
# ---------------------------------------------------------------------------

def test_parse_version_block(bo):
    info = bo.parse_version_block("v1.45.1\nzjnote 1.45.1\npython 3.12.10 (embedded, win_amd64)\n"
                                  "built 2026-12-02T20:29:55\n")
    assert info["version"] == "1.45.1"
    assert info["package_version"] == "1.45.1"
    assert info["built"].startswith("2026-12-02")


def test_version_problems_pass(bo):
    text = "v1.45.1\nzjnote 1.45.1\n"
    init = '__version__ = "1.45.1"\n'
    assert bo.version_problems(text, init, main_version="1.45.1") == []


def test_version_problems_detects_all_three_ways(bo):
    text = "v1.44.0\nzjnote 1.45.0\n"
    init = '__version__ = "1.45.1"\n'
    probs = bo.version_problems(text, init, main_version="1.45.1")
    joined = " | ".join(probs)
    assert "与主仓 __version__=1.45.1 不一致" in joined
    assert "内部不一致" in joined
    assert "包内 zjnote/__init__.py 版本 1.45.1 != VERSION 1.44.0" in joined


def test_version_problems_missing_fields(bo):
    probs = bo.version_problems("garbage\n", "", main_version="1.45.1")
    assert any("首行不是 vX.Y.Z" in p for p in probs)
    assert any("读不到 __version__" in p for p in probs)


def test_read_main_version_matches_repo(bo):
    """主仓版本真源可读（否则构建/校验都失去参照）。"""
    ver = bo.read_main_version()
    assert ver and ver.count(".") == 2


def test_readme_version_lag_is_failure(bo):
    """README 对外第一屏写旧版本 = 发布审计 V-04 类，必须 FAIL。"""
    probs, warns = bo.doc_version_issues("README.md", "# x\n> **版本**：v1.42.1\n", "1.45.1")
    assert any("V-04" in p for p in probs)
    assert not warns


def test_readme_devline_is_only_warning(bo):
    """README 写"当前开发线 v1.4x"（高于包版本）只是注记，不该阻断发布。"""
    probs, warns = bo.doc_version_issues(
        "README.md", "# x\n> 当前开发线为 **v1.46.x**（发布时统一升号）\n", "1.45.1")
    assert probs == []
    assert warns


def test_readme_without_version_is_warning(bo):
    probs, warns = bo.doc_version_issues("README.md", "# x\n无版本块\n", "1.45.1")
    assert probs == [] and warns


def test_changelog_requires_package_version(bo):
    probs, _ = bo.doc_version_issues(
        "CHANGELOG.md", "## v1.46.x（开发中）\n## v1.45.0 — x\n", "1.45.1", kind="changelog")
    assert any("缺 v1.45.1 条目" in p for p in probs)


def test_changelog_ok(bo):
    probs, warns = bo.doc_version_issues(
        "CHANGELOG.md", "## v1.46.x（开发中）\n## v1.45.1 — x\n", "1.45.1", kind="changelog")
    assert probs == [] and warns == []


# ---------------------------------------------------------------------------
# 4. 种子配置 / 密钥 / 轮子
# ---------------------------------------------------------------------------

def test_seed_config_empty_ok(bo):
    assert bo.seed_config_problems("library/zjnote.json", {"providers": {}, "routes": {}}) == []


@pytest.mark.parametrize("obj", [
    {"providers": {"deepseek-official": {"api_key_ref": "env:DEEPSEEK_API_KEY"}}},
    {"routes": {"translate": {"profile": "deepseek-official"}}},
    [],
])
def test_seed_config_rejects_key_refs(bo, obj):
    assert bo.seed_config_problems("library/zjnote.json", obj)


def test_secret_hits_detects_plaintext_key(bo):
    hits = bo.secret_hits("library/zjnote.json",
                          '{"api_key": "' + 'sk-' + 'abcdefghijklmnopqrstuvwxyz123456' + '"}')
    assert hits
    assert any("明文 API Key" in h or "密钥字段被填了值" in h for h in hits)


def test_secret_hits_allows_refs_and_placeholders(bo):
    assert bo.secret_hits("library/zjnote.json", '{"api_key_ref": "env:DEEPSEEK_API_KEY"}') == []
    assert bo.secret_hits("library/zjnote.json", '{"api_key": ""}') == []
    assert bo.secret_hits("README-安装向导.txt", "在设置页填 sk-xxx 即可") == []


def test_secret_scan_scope_skips_app_code(bo):
    names = ["zjnote/config.py", "web/js/app.js", "library/zjnote.json",
             "library/papers/a/b/meta.json", "MANIFEST.md"]
    targets = bo.secret_scan_targets(names)
    assert "zjnote/config.py" not in targets
    assert "web/js/app.js" not in targets
    assert "library/zjnote.json" in targets
    assert "library/papers/a/b/meta.json" in targets


def test_wheel_problems(bo):
    ok = [f"wheels/pkg{i}-1.0-cp312-cp312-win_amd64.whl" for i in range(20)]
    ok.append("wheels/pure-1.0-py3-none-any.whl")
    assert bo.wheel_problems(ok) == []
    assert any("数量异常" in p for p in bo.wheel_problems(ok[:10]))
    assert any("平台不对" in p for p in bo.wheel_problems(
        [f"wheels/p{i}-1.0-cp312-cp312-linux_x86_64.whl" for i in range(20)]))


# ---------------------------------------------------------------------------
# 5. --verify 集成（最小人造包；不重建大包、不写 /mnt/e）
# ---------------------------------------------------------------------------

def _sha256(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _make_fake_package(root: Path, *, version: str) -> Path:
    pkg = root / f"zjnote-{version}-offline"
    files: dict[str, bytes] = {
        "VERSION": f"v{version}\nzjnote {version}\npython 3.12.10 (embedded, win_amd64)\n"
                   f"built 2026-01-01T00:00:00\n".encode(),
        "README-安装向导.txt": "安装向导\n".encode(),
        "requirements-offline.txt": "fastapi==0.0.1\n".encode(),
        "run.bat": b"@echo off\n",
        "停止系统.bat": b"@echo off\n",
        "runtime/python.exe": b"MZ",                 # 只要存在（内容不校验）
        "zjnote/__init__.py": f'__version__ = "{version}"\n'.encode(),
        "zjnote/data/taxonomy.yaml": b"disciplines: []\n",
        "web/index.html": b"<!doctype html><html></html>",
        "library/zjnote.json": json.dumps(
            {"version": 1, "providers": {}, "routes": {}}).encode(),
        "library/README-种子库.txt": "种子库\n".encode(),
        # v1.53.9：离线包必须带种子分类（col--demo 的来源）；这里给最小合法 manifest
        "library/seed-collections.json": json.dumps({
            "schema": "zjnote-seed-collections/1",
            "collections": [{"slug": "demo", "name": "演示综述 · 3 篇",
                             "note": "n", "prompt": "p", "doc_ids": ["demo/paper1"]}],
        }, ensure_ascii=False).encode(),
        "scripts/win-verify.ps1": b"# verify\n",
        "scripts/wait_ready.py": b"# wait\n",
        "scripts/probe-full.py": b"# probe\n",
        "README.md": b"# zjnote\n",
        # v1.50.0 · F09 许可面：二进制再分发必须带法务件（`--verify` 现在是硬门）
        "LICENSE": (REPO / "LICENSE").read_bytes(),
        "LICENSE-AGPL-3.0-or-later.txt": (REPO / "LICENSE-AGPL-3.0-or-later.txt").read_bytes(),
        "NOTICE": (REPO / "NOTICE").read_bytes(),
        "SOURCE-OFFER.md": (REPO / "SOURCE-OFFER.md").read_bytes(),
        "THIRD-PARTY-NOTICES.md": (
            "# THIRD-PARTY-NOTICES\n- 信息来源：**构建过程不联网**\n\n"
            "## 1. Python 轮子\n\n| 发行名 | 版本 | 许可 | 许可文本路径 |\n|---|---|---|---|\n"
            + "".join(f"| pkg{i} | 1.0 | MIT | `licenses/pkg{i}-1.0/` |\n" for i in range(20))
        ).encode(),
    }
    files["library/papers/demo/paper1/meta.json"] = b'{"id": "paper1"}'
    for i in range(20):
        files[f"wheels/pkg{i}-1.0-cp312-cp312-win_amd64.whl"] = b"whl"
    for rel, data in files.items():
        f = pkg / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(data)
    rows = [f"| {rel} | {len(data)} | {_sha256(data)} |" for rel, data in sorted(files.items())]
    (pkg / "MANIFEST.md").write_text(
        "# MANIFEST — zjnote offline\n\n## 文件清单（sha256）\n\n| 路径 | 字节 | sha256 |\n"
        "|---|---|---|\n" + "\n".join(rows) + "\n", encoding="utf-8")
    return pkg


def test_verify_minimal_package_passes(bo, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(bo, "ROOT", tmp_path / "main-repo")
    main = tmp_path / "main-repo"
    (main / "zjnote").mkdir(parents=True)
    version = "1.45.1"
    (main / "zjnote" / "__init__.py").write_text(f'__version__ = "{version}"\n', encoding="utf-8")
    pkg = _make_fake_package(tmp_path, version=version)
    rc = bo.verify(pkg)
    out = capsys.readouterr().out
    assert rc == 0, out
    assert "校验通过" in out


def test_verify_flags_backup_file(bo, tmp_path, monkeypatch, capsys):
    """J-06 回归：混入 .bak-p2b 的人造包必须被 `--verify` 判失败。"""
    main = tmp_path / "main-repo"
    (main / "zjnote").mkdir(parents=True)
    version = "1.45.1"
    (main / "zjnote" / "__init__.py").write_text(f'__version__ = "{version}"\n', encoding="utf-8")
    monkeypatch.setattr(bo, "ROOT", main)
    pkg = _make_fake_package(tmp_path, version=version)
    (pkg / "zjnote" / "data" / "taxonomy.yaml.bak-p2b").write_bytes(b"old\n")
    rc = bo.verify(pkg)
    out = capsys.readouterr().out
    assert rc == 1
    assert "J-06" in out and "taxonomy.yaml.bak-p2b" in out


def test_verify_flags_version_mismatch(bo, tmp_path, monkeypatch, capsys):
    main = tmp_path / "main-repo"
    (main / "zjnote").mkdir(parents=True)
    (main / "zjnote" / "__init__.py").write_text('__version__ = "1.45.1"\n', encoding="utf-8")
    monkeypatch.setattr(bo, "ROOT", main)
    pkg = _make_fake_package(tmp_path, version="1.44.0")
    rc = bo.verify(pkg)
    out = capsys.readouterr().out
    assert rc == 1
    assert "与主仓 __version__=1.45.1 不一致" in out


def test_verify_flags_seed_config_and_secret(bo, tmp_path, monkeypatch, capsys):
    main = tmp_path / "main-repo"
    (main / "zjnote").mkdir(parents=True)
    version = "1.45.1"
    (main / "zjnote" / "__init__.py").write_text(f'__version__ = "{version}"\n', encoding="utf-8")
    monkeypatch.setattr(bo, "ROOT", main)
    pkg = _make_fake_package(tmp_path, version=version)
    (pkg / "library" / "zjnote.json").write_text(json.dumps({
        "version": 1,
        "providers": {"deepseek-official": {"api_key_ref": "env:DEEPSEEK_API_KEY"}},
        "routes": {},
    }), encoding="utf-8")
    rc = bo.verify(pkg)
    out = capsys.readouterr().out
    assert rc == 1
    assert "providers 非空" in out


# ---------------------------------------------------------------------------
# 6. probe-full：随包、报告 schema、strict 语义
# ---------------------------------------------------------------------------

def test_probe_ships_with_package(bo, tmp_path):
    """构建器必须把探针拷进 `scripts/`（否则真机没法复现全功能）。"""
    assert PROBE.is_file(), "缺少 opensource/offline/probes/probe-full.py"
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    bo.build_scripts(pkg)
    shipped = pkg / "scripts" / "probe-full.py"
    assert shipped.is_file()
    assert shipped.read_bytes() == PROBE.read_bytes()
    ps1 = (pkg / "scripts" / "win-verify.ps1").read_text(encoding="utf-8-sig")
    assert "probe-full.py" in ps1, "win-verify.ps1 没调用全功能探针"


def test_probe_report_schema_ok(probe):
    items = [
        probe.new_item("env.python", "env", probe.PASS, "CPython 3.12.10", 5),
        probe.new_item("deps.import.fastapi", "deps", probe.PASS, "import fastapi ok", 3),
        probe.new_item("llm.ask", "llm", probe.SKIP, "未配置 Key", 0),
    ]
    report = probe.build_report(items, package=probe.package_meta(Path("/tmp/pkg")),
                                with_llm=False, strict=False)
    assert probe.validate_report(report) == []
    assert report["schema"] == "zjnote-offline-probe/1"
    assert report["summary"] == {"total": 3, "pass": 2, "fail": 0, "skip": 1, "ok": True}


def test_probe_strict_counts_skip_as_failure(probe):
    items = [probe.new_item("llm.ask", "llm", probe.SKIP, "未配置 Key", 0)]
    loose = probe.build_report(items, package=probe.package_meta(Path("/tmp/pkg")),
                               with_llm=False, strict=False)
    strict = probe.build_report(items, package=probe.package_meta(Path("/tmp/pkg")),
                                with_llm=False, strict=True)
    assert loose["summary"]["ok"] is True
    assert strict["summary"]["ok"] is False


@pytest.mark.parametrize("mutate", [
    lambda r: r.pop("schema"),
    lambda r: r.__setitem__("schema", "x/0"),
    lambda r: r["items"][0].__setitem__("status", "MAYBE"),
    lambda r: r["items"][0].__setitem__("group", "unknown-group"),
    lambda r: r["items"][0].__setitem__("ms", -1),
    lambda r: r["items"].append(dict(r["items"][0])),          # id 重复
    lambda r: r["summary"].__setitem__("total", 99),
    lambda r: r["mode"].__setitem__("strict", "yes"),
])
def test_probe_report_schema_rejects_bad(probe, mutate):
    items = [probe.new_item("env.python", "env", probe.PASS, "ok", 1)]
    report = probe.build_report(items, package=probe.package_meta(Path("/tmp/pkg")),
                                with_llm=True, strict=False)
    mutate(report)
    assert probe.validate_report(report), "非法报告没被 schema 拦住"


def test_probe_required_modules_and_flags(probe):
    """无 Key 段的 12 个依赖清单与三种运行模式（--with-llm/--strict/--check-report）在源里。"""
    assert len(probe.REQUIRED_MODULES) == 12
    src = PROBE.read_text(encoding="utf-8")
    for flag in ("--with-llm", "--strict", "--check-report", "--no-serve", "--report"):
        assert flag in src, f"探针缺参数 {flag}"
    for marker in ("未配置密钥", "鉴权失败"):
        assert marker in src, f"探针缺降级文案片段 {marker}"


def test_probe_ui_degrade_texts_detected(probe, tmp_path):
    (tmp_path / "web" / "js").mkdir(parents=True)
    (tmp_path / "web" / "js" / "settings.js").write_text("const x = '未配置密钥';", encoding="utf-8")
    (tmp_path / "web" / "js" / "ask.js").write_text("'鉴权失败（密钥无效/未配置）'", encoding="utf-8")
    assert probe.ui_degrade_problems(tmp_path) == []
    (tmp_path / "web" / "js" / "ask.js").write_text("没有任何降级文案", encoding="utf-8")
    problems = probe.ui_degrade_problems(tmp_path)
    assert any("ask.js" in p for p in problems)


def test_probe_make_no_key_home(probe, tmp_path):
    """有 Key 机器上复现"无 Key 降级"：隔离库必须只有一篇论文 + 空 provider 配置。"""
    root = tmp_path / "pkg"
    paper = root / "library" / "papers" / "ml.serving" / "demo"
    paper.mkdir(parents=True)
    (paper / "paper.pdf").write_bytes(b"%PDF-1.4 stub")
    (paper / "meta.json").write_text('{"id": "demo"}', encoding="utf-8")
    home, doc = probe.make_no_key_home(root)
    assert doc == "ml.serving/demo"
    assert (home / "zjnote.json").is_file()
    cfg = json.loads((home / "zjnote.json").read_text(encoding="utf-8"))
    assert cfg["providers"] == {} and cfg["routes"] == {}
    assert list((home / "papers" / "ml.serving" / "demo").iterdir())


def test_probe_no_key_env_strips_secrets(probe, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-x")
    monkeypatch.setenv("ZJNOTE_DATA_DIR", "/tmp/real-data")
    env = probe._no_key_env()
    for k in probe.KEY_ENV_VARS:
        assert k not in env, f"无 Key 隔离环境没剥掉 {k}"


def test_probe_write_and_check_report_roundtrip(probe, tmp_path):
    items = [probe.new_item("env.python", "env", probe.PASS, "ok", 2)]
    report = probe.build_report(items, package=probe.package_meta(Path("/tmp/pkg")),
                                with_llm=False, strict=False)
    path = probe.write_report(report, tmp_path)
    assert path.is_file() and path.name.startswith("diag-offline-")
    assert probe.validate_report(probe.read_json_report(path)) == []
