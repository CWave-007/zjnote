"""R52：元数据"占位/模板串"通用判据（不是 per-venue 特例）。

真实现场（2026-12-10）：OFC 2026 模板 PDF 的 `/Title` =
"Conference title, upper and lower case, bolded, 18 point type, centered"，
旧 `sane_meta_title` 接受它 → `best_title` 优先用 /Title → 标题/ doc_id / 分类全被污染；
而同一份 PDF 的首页文字能抽出真标题、首页 byline 能抽出 8 位作者（2 处都没被用上）。
"""
from __future__ import annotations

import pytest

from zjnote.ingest import titlefix as T

OFC_TEMPLATE = "Conference title, upper and lower case, bolded, 18 point type, centered"


def test_placeholder_recognized_for_common_template_phrases():
    for s in (OFC_TEMPLATE, "Insert title here", "Paper title", "Author names and affiliations",
              "Abstract", "Keywords", "Type your title"):
        assert T.is_placeholder(s), s


def test_placeholder_does_not_eat_real_titles():
    # 真实标题里出现 centered/bolded 这类普通词不应误判
    for s in ("A centered study of bolded claims",
              "One-to-Ten Multicast of Self-injection Locking Laser with Sub-kHz Linewidth",
              "3D Hybrid Bonded EIC-PIC Integration and Packaging Technologies"):
        assert not T.is_placeholder(s), s


def test_sane_meta_title_rejects_placeholder():
    assert T.sane_meta_title(OFC_TEMPLATE) == ""
    assert T.sane_meta_title("Insert title here") == ""


def test_best_title_skips_placeholder_meta_and_uses_text(monkeypatch):
    monkeypatch.setattr(T, "meta_title", lambda _p: OFC_TEMPLATE)
    monkeypatch.setattr(T, "extract_title", lambda _p: "The Real Paper Title From First Page")
    assert T.best_title("", "x.pdf") == ("The Real Paper Title From First Page", "text")


def test_filename_title_generic_fallbacks():
    assert T.filename_title("Tu2D.2 3D Hybrid Bonded EIC-PIC Integration.pdf") \
        == "3D Hybrid Bonded EIC-PIC Integration"
    assert T.filename_title("M2E.4_One-to-Ten Multicast of Self-injection Locking Laser.pdf") \
        .startswith("One-to-Ten Multicast")
    # 纯编号/无意义文件名 → 不返回（交给 stem/人工）
    assert T.filename_title("2612.12345v1.pdf") == ""
    assert T.filename_title("paper.pdf") == ""


# ---- R52：作者清洗的"机构名"过滤（回填 byline 兜底时会带进单位行） ----
def test_org_names_are_not_authors():
    from zjnote.ingest.metadata import clean_authors, is_noise_author
    assert is_noise_author("Alibaba Cloud")
    assert is_noise_author("Xi'an Jiaotong University")
    assert is_noise_author("Peng Cheng Laboratory")
    assert is_noise_author("阿里云智能集团 网络研发")
    assert not is_noise_author("Weiyang Wang")
    assert not is_noise_author("Qingxu Li")
    kept, warns = clean_authors(["Xizheng Wang", "Alibaba Cloud", "Qingxu Li"])
    assert kept == ["Xizheng Wang", "Qingxu Li"] and warns
