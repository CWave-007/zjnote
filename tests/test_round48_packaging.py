"""R48-P1-0：打包可运行性（发布阻断级）回归测试。

覆盖三件事：
  1. **门类数据随包**：`taxo_path()` 落在包内 `zjnote/data/`、`load()` 真能加载；
     缺件时抛带修复提示的 `TaxonomyDataMissing`（不静默返回空树）；
  2. **打包声明**：`pyproject.toml` 的 package-data / data-files 与 `MANIFEST.in` 真的
     带上了 `zjnote/data/*.yaml` 与仓库根 `web/`（这两处曾同时漏掉 → 干净 clone 即坏）；
  3. **前端定位**：`web_dir()` 的解析顺序（env → 仓库根 → sys.prefix → sysconfig → 分布元数据）、
     缺前端时返回 None + 带修复提示的降级文案（API 可用、GUI 404，不许 crash）。

只用 monkeypatch 造目录，不碰用户真实库、不联网、不依赖 app.py（app.py 由别的改动占用）。
"""
from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

from zjnote import webdir
from zjnote.ingest import taxonomy

REPO = Path(__file__).resolve().parent.parent


def _make_web(d: Path) -> Path:
    """造一个"最小完整前端目录"（命中判据是含 index.html）。"""
    d.mkdir(parents=True, exist_ok=True)
    (d / "index.html").write_text("<!doctype html><title>stub</title>", encoding="utf-8")
    return d


def _isolate_web_candidates(monkeypatch, tmp_path: Path) -> None:
    """把 web_dir() 的 5 个来源全部指到不存在的空目录（测试降级/顺序用）。"""
    monkeypatch.delenv(webdir.ENV_WEB_DIR, raising=False)
    monkeypatch.setattr(webdir, "_repo_root", lambda: tmp_path / "no-src")
    monkeypatch.setattr(webdir.sys, "prefix", str(tmp_path / "no-prefix"))
    monkeypatch.setattr(webdir.sysconfig, "get_path", lambda name: str(tmp_path / "no-data"))
    monkeypatch.setattr(webdir, "_metadata_web_dir", lambda: None)


# ------------------------------------------------------------------ 1. 门类数据
def test_taxonomy_resolves_into_package_data():
    """taxonomy.yaml 必须能从包数据定位（主仓布局：`zjnote/data/taxonomy.yaml`）。"""
    path = taxonomy.taxo_path()
    assert path is not None and path.is_file(), f"taxo_path() 没找到文件：{path}"
    pkg_data = Path(taxonomy.__file__).resolve().parent.parent / "data" / "taxonomy.yaml"
    assert path.resolve() == pkg_data.resolve(), f"应落在包内 data/，实际 {path}"
    tree = taxonomy.load()
    assert tree.get("disciplines"), "门类树为空（发布阻断：data 没随包）"
    assert len(tree["disciplines"]) >= 10


def test_taxonomy_missing_raises_with_fix_hint(monkeypatch):
    """缺件必须**明确报错 + 修复提示**（旧实现是裸 FileNotFoundError / 静默空树）。"""
    taxonomy.load.cache_clear()
    monkeypatch.setenv("ZJNOTE_TAXONOMY", "/nonexistent/r48/taxonomy.yaml")
    try:
        with pytest.raises(taxonomy.TaxonomyDataMissing) as ei:
            taxonomy.taxo_path()
        msg = str(ei.value)
        assert "taxonomy.yaml" in msg
        assert "ZJNOTE_TAXONOMY" in msg, "应指出是环境变量指错"
        assert "修复" in msg and "pip install" in msg
        assert taxonomy.taxo_path(strict=False) is None
        with pytest.raises(taxonomy.TaxonomyDataMissing):
            taxonomy.load()
    finally:
        monkeypatch.delenv("ZJNOTE_TAXONOMY", raising=False)
        taxonomy.load.cache_clear()


def test_taxo_path_literal_kept_for_opensource_patch_anchor():
    """`TAXO_PATH` 字面量是 `opensource/repos.yml` 的 patch `find` 锚点，不能改。"""
    src = Path(taxonomy.__file__).read_text(encoding="utf-8")
    assert 'TAXO_PATH = Path(__file__).resolve().parent.parent / "data" / "taxonomy.yaml"' in src


# ------------------------------------------------------------ 2. 打包声明
def test_pyproject_ships_taxonomy_and_web():
    conf = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))
    pkg_data = conf["tool"]["setuptools"]["package-data"]["zjnote"]
    assert any(p.endswith("data/*.yaml") for p in pkg_data), f"package-data 漏 taxonomy：{pkg_data}"

    data_files = conf["tool"]["setuptools"]["data-files"]
    assert data_files["share/zjnote/web"] == ["web/index.html"]
    patterns = [p for group in data_files.values() for p in group]
    assert "web/index.html" in patterns
    assert "web/css/*.css" in patterns
    assert "web/js/*.js" in patterns
    assert "web/js/reader/*.js" in patterns


def test_manifest_in_covers_web_and_package_data():
    body = (REPO / "MANIFEST.in").read_text(encoding="utf-8")
    assert "recursive-include zjnote/data *.yaml" in body
    assert "web/index.html" in body
    assert "recursive-include web/js *.js" in body
    # 发布物要干净（J-06）：备份文件不许随包
    assert "*.bak" in body


# ---------------------------------------------------------- 3. 前端目录定位
def test_web_dir_in_repo_checkout(monkeypatch):
    """源码仓库开发态：仍然解析到仓库根 `web/`（不因健壮化改动而回归）。"""
    monkeypatch.delenv(webdir.ENV_WEB_DIR, raising=False)
    found = webdir.web_dir()
    assert found is not None and (found / "index.html").is_file()
    assert found.resolve() == (REPO / "web").resolve()


def test_web_dir_env_override_wins(monkeypatch, tmp_path):
    env_web = _make_web(tmp_path / "custom-web")
    monkeypatch.setenv(webdir.ENV_WEB_DIR, str(env_web))
    assert webdir.web_dir() == env_web


def test_web_dir_repo_beats_installed_prefix(monkeypatch, tmp_path):
    """顺序：仓库根 `web/` 优先于 `sys.prefix/share/zjnote/web`。"""
    monkeypatch.delenv(webdir.ENV_WEB_DIR, raising=False)
    repo_web = _make_web(tmp_path / "repo" / "web")
    monkeypatch.setattr(webdir, "_repo_root", lambda: repo_web.parent)
    prefix_web = _make_web(tmp_path / "venv" / "share" / "zjnote" / "web")
    monkeypatch.setattr(webdir.sys, "prefix", str(prefix_web.parents[2]))
    monkeypatch.setattr(webdir.sysconfig, "get_path", lambda name: str(tmp_path / "no-data"))
    assert webdir.web_dir() == repo_web


def test_web_dir_installed_prefix_when_no_repo(monkeypatch, tmp_path):
    """安装态：`sys.prefix/share/zjnote/web`（`pip install .` 的 data-files 落点）可命中。"""
    monkeypatch.delenv(webdir.ENV_WEB_DIR, raising=False)
    monkeypatch.setattr(webdir, "_repo_root", lambda: tmp_path / "no-src")
    prefix_web = _make_web(tmp_path / "venv" / "share" / "zjnote" / "web")
    monkeypatch.setattr(webdir.sys, "prefix", str(prefix_web.parents[2]))
    monkeypatch.setattr(webdir.sysconfig, "get_path", lambda name: str(tmp_path / "no-data"))
    monkeypatch.setattr(webdir, "_metadata_web_dir", lambda: None)
    assert webdir.web_dir() == prefix_web


def test_web_dir_metadata_fallback_when_nothing_else(monkeypatch, tmp_path):
    """`--target` / 自定义前缀：前四条不命中时由分布元数据兜底。"""
    _isolate_web_candidates(monkeypatch, tmp_path)
    meta_web = _make_web(tmp_path / "target" / "share" / "zjnote" / "web")
    monkeypatch.setattr(webdir, "_metadata_web_dir", lambda: meta_web)
    assert webdir.web_dir() == meta_web


def test_metadata_web_dir_from_dist_root(monkeypatch, tmp_path):
    """`_metadata_web_dir()` 真的能从分布根往上找到 `<root>/share/zjnote/web`
    （覆盖 `pip install --target`：Python 3.14 的 `files` 会滤掉带 `..` 的 RECORD 条目）。"""

    class _FakeDist:
        def __init__(self, root: Path):
            self._root = root

        def locate_file(self, path):  # noqa: ANN001
            return self._root / str(path)

        @property
        def files(self):
            return []

    target = tmp_path / "target"
    web = _make_web(target / "share" / "zjnote" / "web")
    monkeypatch.setattr(webdir._md, "distribution", lambda name: _FakeDist(target))
    assert webdir._metadata_web_dir() == web


def test_web_dir_missing_degrades_not_crashes(monkeypatch, tmp_path):
    """找不到前端：返回 None + 带修复提示的文案（API 仍可起服务，GUI 404）。"""
    _isolate_web_candidates(monkeypatch, tmp_path)
    assert webdir.web_dir() is None
    reason = webdir.web_dir_reason()
    assert "GUI" in reason and "404" in reason
    assert webdir.ENV_WEB_DIR in reason
    assert "share/zjnote/web" in reason
    assert "修复" in reason
    # 半个前端（只有目录没有 index.html）不算命中
    (tmp_path / "half-web").mkdir()
    monkeypatch.setenv(webdir.ENV_WEB_DIR, str(tmp_path / "half-web"))
    assert webdir.web_dir() is None
