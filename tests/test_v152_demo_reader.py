"""v1.52.0：demo 阅读器完整能力（术语/图内文字/渲染随包 + 构建/校验 + 种子开关）。"""
from __future__ import annotations

import json
from pathlib import Path

import pytest


@pytest.fixture()
def bo():
    import importlib.util
    import sys
    root = Path(__file__).resolve().parent.parent
    path = root / "opensource" / "offline" / "build_offline.py"
    spec = importlib.util.spec_from_file_location("build_offline_v152", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["build_offline_v152"] = mod
    spec.loader.exec_module(mod)
    return mod


def _demo_manifest():
    root = Path(__file__).resolve().parent.parent
    return json.loads((root / "opensource" / "offline" / "demo" / "sidecar-manifest.json").read_text(encoding="utf-8"))


def test_demo_sidecars_present_and_manifest_complete():
    root = Path(__file__).resolve().parent.parent
    demo = root / "opensource" / "offline" / "demo"
    man = _demo_manifest()
    assert man["schema"] == "zjnote-demo-sidecars/1"
    assert len(man["files"]) >= 150
    g = man["glossary"]
    assert g["ml.attention__1706.03762"]["terms"] == 38
    assert g["ml.agent__2309.16609"]["terms"] == 37
    assert g["machine_learning__2412.19437"]["terms"] == 39
    fp = man["figure_pages"]
    assert fp["ml.attention__1706.03762"]["text_pages"] == [3, 4, 13, 14, 15]
    assert fp["ml.agent__2309.16609"]["text_pages"] == [3, 5, 6, 13, 59]
    # v1.53.0：DeepSeek 15 个图页全部有图卡与可译图内文字（含 p49–52 Figure 9 续页）
    assert fp["machine_learning__2412.19437"]["text_pages"] == [1, 7, 10, 12, 13, 15, 16, 23, 28, 47, 49, 50, 51, 52, 53]
    assert fp["machine_learning__2412.19437"]["no_text"] == []
    for rel in man["files"]:
        p = demo / rel["path"]
        assert p.is_file(), rel["path"]
        import hashlib
        assert hashlib.sha256(p.read_bytes()).hexdigest() == rel["sha256"], rel["path"]
    # 逐图卡页 stage 必须 translated；无文字页允许空 regions（不伪造）
    for safe, info in fp.items():
        for pg in info["text_pages"]:
            d = json.loads((demo / "data" / "figures" / safe / f"p{pg}.zh.json").read_text(encoding="utf-8"))
            assert d.get("stage") == "translated", (safe, pg, d.get("stage"))
            assert any(str(t.get("target") or "").strip()
                       for r in (d.get("regions") or []) for t in (r.get("texts") or [])), (safe, pg)
        for pg in info["no_text"]:
            d = json.loads((demo / "data" / "figures" / safe / f"p{pg}.zh.json").read_text(encoding="utf-8"))
            assert not any((r.get("texts") or []) for r in (d.get("regions") or [])), (safe, pg)
    # render 缓存与 glossary 文件齐全
    for safe in man["render"]:
        assert list((demo / "data" / "render" / safe).glob("*.png")), safe
        assert list((demo / "data" / "figures" / safe).glob("p*.zh.json")), safe


def test_build_seeds_copies_reader_sidecars(bo, tmp_path):
    pkg = tmp_path / "pkg"
    r = bo.build_seeds(pkg)
    assert r["mode"] == "demo" and r["papers"] == 3 and r["translation_pages"] == 127
    assert r.get("sidecar_files", 0) >= 150, r
    lib = pkg / "library"
    assert (lib / "data" / "glossary" / "ml.agent__2309.16609.json").is_file()
    assert (lib / "data" / "figures" / "ml.attention__1706.03762" / "p59.zh.json").is_file() is False
    assert (lib / "data" / "figures" / "ml.agent__2309.16609" / "p59.zh.json").is_file()
    assert (lib / "data" / "render" / "machine_learning__2412.19437" / "p1@130.png").is_file()
    cfg = json.loads((lib / "zjnote.json").read_text(encoding="utf-8"))
    tr = cfg.get("translate") or {}
    assert tr.get("doc_terms") is True and tr.get("doc_terms_wait") is True
    assert tr.get("figure_enabled") is True
    assert bo.demo_seed_payload_problems(pkg) == []


def test_verify_catches_missing_reader_sidecar(bo, tmp_path):
    pkg = tmp_path / "pkg"
    bo.build_seeds(pkg)
    lib = pkg / "library"
    (lib / "data" / "glossary" / "ml.attention__1706.03762.json").unlink()
    probs = bo.demo_seed_payload_problems(pkg)
    assert any("术语表" in p or "sidecar" in p for p in probs), probs


def test_verify_catches_missing_figure_text(bo, tmp_path):
    pkg = tmp_path / "pkg"
    bo.build_seeds(pkg)
    lib = pkg / "library"
    (lib / "data" / "figures" / "ml.agent__2309.16609" / "p59.zh.json").unlink()
    probs = bo.demo_seed_payload_problems(pkg)
    assert probs, "缺图内文字 sidecar 必须校验失败"
