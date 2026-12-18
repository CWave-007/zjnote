"""R52 集成：**真实 OFC 模板 PDF** 在临时库里的导入结果（离线核验模式）。

为什么用真 PDF 而不是构造样本：这批 PDF 的 `/Title` 是模板占位串、`/Author` 是出版商、
首页文字层正常、首页 byline 可抽——正是"各种论文"里最难的一类。fixture 采用
"运行时从 `papers/optics*/` 取样，缺失则 skip"（用户已确认，仓库不塞大文件）。

断言（修复前全部失败，修复后必须全过）：
  · 标题不是模板占位串，且是首页真标题；
  · 作者非空（来源 page1）；
  · meta_status 不为 pending（元数据完整）；
  · doc_id 不含 `conference-title`；
  · 文件名兜底：当首页 text 与 /Title 都不可用时，从 `Tu2D.2_<标题>.pdf` 取标题。
"""
from __future__ import annotations

import glob
import json
import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

TEMPLATE = "Conference title, upper and lower case, bolded, 18 point type, centered"


def _sample_pdf() -> Path | None:
    for pat in ("papers/optics*/**/paper.pdf",):
        for p in sorted(glob.glob(str(ROOT / pat), recursive=True)):
            try:
                import pdfplumber
                with pdfplumber.open(p) as doc:
                    md = doc.metadata or {}
                if "conference title" in str(md.get("Title") or "").lower():
                    return Path(p)
            except Exception:                                    # noqa: BLE001
                continue
    return None


def _settings(tmp: Path):
    from zjnote.config import load_settings
    from zjnote.core import store
    tmp.mkdir(parents=True, exist_ok=True)
    (tmp / "zjnote.json").write_text(json.dumps({"ingest": {"verify": False}}), encoding="utf-8")
    s = load_settings(tmp, ignore_env=True)
    c = store.connect(s)
    store.migrate(s, c)
    c.close()
    return s


def _import(s, pdf: Path, tmp: Path) -> tuple[dict, dict]:
    from zjnote.ingest import import_ as I
    r = I.import_pdf(s, pdf, domain="optics.coherent", note="none", translate=False)
    metas = list((tmp / "papers").glob("*/*/meta.json"))
    assert metas, "meta.json 未生成"
    return r, json.loads(metas[0].read_text(encoding="utf-8"))


def test_ofc_template_pdf_gets_real_title_and_authors(tmp_path):
    src = _sample_pdf()
    if src is None:
        pytest.skip("仓库内没有 OFC 模板 PDF（papers/optics*）")
    s = _settings(tmp_path / "lib")
    r, meta = _import(s, src, tmp_path / "lib")
    assert meta["title"] and meta["title"].lower() != TEMPLATE.lower()
    assert "conference title" not in meta["id"]
    assert meta.get("authors"), "作者应来自首页 byline（authors_source=page1）"
    assert str(meta.get("authors_source") or "") in ("page1", "pdf", "bib")
    assert str(meta.get("meta_status") or "") != "pending", meta.get("meta_incomplete")
    assert r.get("ok") is True and r.get("partial") is False


def test_filename_fallback_when_pdf_text_and_meta_unusable(tmp_path, monkeypatch):
    src = _sample_pdf()
    if src is None:
        pytest.skip("仓库内没有 OFC 模板 PDF（papers/optics*）")
    from zjnote.ingest import titlefix as T
    monkeypatch.setattr(T, "extract_title", lambda _p: "")
    monkeypatch.setattr(T, "meta_title", lambda _p: "")
    filename = "Tu2D.2_3D Hybrid Bonded EIC-PIC Integration and Packaging.pdf"
    pdf = tmp_path / filename
    shutil.copy2(src, pdf)
    s = _settings(tmp_path / "lib2")
    r, meta = _import(s, pdf, tmp_path / "lib2")
    assert meta["title"] == "3D Hybrid Bonded EIC-PIC Integration and Packaging"
    assert "conference-title" not in meta["id"]
