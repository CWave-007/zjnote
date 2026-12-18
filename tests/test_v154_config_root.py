"""v1.54.0：load_settings(root=str) 兼容（Windows 探针 meta.import-template-pdf 暴露）。"""
from __future__ import annotations


def test_load_settings_accepts_str_root(tmp_path):
    from zjnote.config import load_settings
    s = load_settings(str(tmp_path), ignore_env=True)
    assert s.library_root.resolve() == tmp_path.resolve()
    assert str(s.data_dir).startswith(str(tmp_path.resolve()))


def test_load_settings_accepts_path_root(tmp_path):
    from zjnote.config import load_settings
    s = load_settings(tmp_path, ignore_env=True)
    assert s.library_root.resolve() == tmp_path.resolve()
