"""第四十五轮（数据保护）：图区裁剪的类型归一化 + "识别失败不许写空侧车"。

现场（2026-11-25）：刷新 W60 的 8 页时，`ml.serving/…cloudmatrix384` 的 p11/p17/p29
打印 `裁图失败 … TypeError: unsupported operand type(s) for -: 'str' and 'int'`
（`crop_png` 里的 `page - 1` 拿到了字符串页码），`_analyze_region` 按"这张图没内容"
返回 None ⇒ 整页 regions=0 ⇒ 侧车被覆盖成 `regions:0, texts:0`，**图内文字静默消失**。

两条约束在此落成测试：
1. `crop_png` 入口把 `page` 收 int、`rect` 四坐标收 float —— 传字符串也能裁；
2. 版面**确实有图卡**却一条也没识别出来时，**拒绝**用空结果覆盖非空侧车
   （版面本来无图卡的"撤卡"路径仍照旧写空，不许把这条正确路径一起堵死）。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


class _FakeBitmap:
    def to_pil(self):
        from PIL import Image
        return Image.new("RGB", (200, 300), (255, 255, 255))


class _FakePage:
    def render(self, scale=1.0):
        assert float(scale) > 0
        return _FakeBitmap()


class _FakePdf:
    """最小 pypdfium2 替身：只记录收到的页索引（`page - 1` 就在调用方算）。"""

    last_index: list[int] = []

    def __init__(self, path):  # noqa: D107
        self.path = path
        _FakePdf.last_index = []

    def __getitem__(self, i):
        _FakePdf.last_index.append(i)
        return _FakePage()

    def close(self):
        pass


def _patch_pdfium(monkeypatch):
    import pypdfium2
    monkeypatch.setattr(pypdfium2, "PdfDocument", _FakePdf)


def test_crop_png_coerces_str_page_and_rect(tmp_path, monkeypatch):
    """字符串页码/字符串坐标不得再抛 TypeError（原样复现现场输入）。"""
    from zjnote.reading import render as R

    _patch_pdfium(monkeypatch)
    monkeypatch.setattr(R.F, "pdf_path", lambda *a, **k: Path("/tmp/fake.pdf"))
    s = SimpleNamespace(data_dir=tmp_path / "data")

    png = R.crop_png(s, "ml.serving/demo", "11",            # ← 现场：页码是字符串
                     {"x0": "0.1", "y0": "0.2", "x1": "0.9", "y1": "0.8"},
                     dpi=150)
    assert isinstance(png, bytes) and png[:4] == b"\x89PNG"
    assert _FakePdf.last_index == [10], _FakePdf.last_index   # 11 - 1，且是 int 运算


def _fake_settings(tmp_path):
    return SimpleNamespace(data_dir=tmp_path / "data")


def _seed_sidecar(s, doc_id: str, page: int, *, texts: int = 2) -> Path:
    from zjnote.reading import figures as F
    p = F._sidecar_path(s, doc_id, page, "zh")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({
        "doc_id": doc_id, "page": page, "target": "zh", "stage": "translated",
        "regions": [{"region_id": "r0", "rect": {"x0": 0.1, "y0": 0.1, "x1": 0.5, "y1": 0.5},
                     "texts": [{"source": f"L{i}", "target": f"译{i}"} for i in range(texts)]}],
        "stats": {"regions": 1, "texts": texts, "translated": texts, "untranslated": 0},
    }, ensure_ascii=False), encoding="utf-8")
    return p


def test_analyze_page_refuses_empty_overwrite(tmp_path, monkeypatch):
    """有图卡 + 识别 0 条 ⇒ 侧车必须原样保留（数据不许被静默抹掉）。"""
    from zjnote.reading import figures as F

    s = _fake_settings(tmp_path)
    doc, page = "ml.serving/demo", 11
    side = _seed_sidecar(s, doc, page, texts=2)
    before = side.read_text(encoding="utf-8")

    monkeypatch.setattr(F, "_page_figure_rects",
                        lambda *a, **k: [(0, {"x0": 0.1, "y0": 0.1, "x1": 0.9, "y1": 0.9,
                                              "reason": "vector"})])
    monkeypatch.setattr(F, "_words_in_region", lambda *a, **k: [])
    monkeypatch.setattr(F, "_analyze_region", lambda *a, **k: None)   # ← 模拟裁图失败
    # "裁图失败"必然带出渲染/OCR 侧异常，这里让它们保持静默（守卫才是被测对象）
    monkeypatch.setattr(F, "mark_merged_texts", lambda *a, **k: 0)
    monkeypatch.setattr(F, "mark_empty_boxes", lambda *a, **k: 0)

    out = F.analyze_page(s, None, doc, page, target="zh", force=True, translate=True)

    assert side.read_text(encoding="utf-8") == before, "非空侧车被空结果覆盖了（数据丢失）"
    assert [r["region_id"] for r in out["regions"]] == ["r0"]         # 返回值与磁盘一致
    assert out["stats"]["texts"] == 2


def test_analyze_page_writes_empty_when_page_has_no_cards(tmp_path, monkeypatch):
    """版面本来无图卡（撤卡/真无图页）时**允许**写空 —— 不许把正确清空路径堵死。"""
    from zjnote.reading import figures as F

    s = _fake_settings(tmp_path)
    doc, page = "ml.serving/demo", 12
    side = _seed_sidecar(s, doc, page, texts=2)

    monkeypatch.setattr(F, "_page_figure_rects", lambda *a, **k: [])
    monkeypatch.setattr(F, "_words_in_region", lambda *a, **k: [])
    monkeypatch.setattr(F, "_analyze_region", lambda *a, **k: None)
    monkeypatch.setattr(F, "mark_merged_texts", lambda *a, **k: 0)
    monkeypatch.setattr(F, "mark_empty_boxes", lambda *a, **k: 0)

    out = F.analyze_page(s, None, doc, page, target="zh", force=True, translate=True)

    d = json.loads(side.read_text(encoding="utf-8"))
    assert d["regions"] == [] and out["regions"] == []
    assert d["stats"]["texts"] == 0


def test_tails_t10_flags_lying_stats(tmp_path):
    """T10 判据：`stats` 与内容不一致必须被抓出来（11-20 那批 133 页的形态）。"""
    from zjnote.qa.tails import fig_sidecar_stats_mismatch

    d = tmp_path / "data" / "figures" / "d__x"
    d.mkdir(parents=True)
    (d / "p1.zh.json").write_text(json.dumps({
        "doc_id": "d/x", "page": 1,
        "regions": [{"region_id": "r0", "texts": [{"source": "A", "target": "甲"}]}],
        "stats": {"regions": 1, "texts": 1}}), encoding="utf-8")
    (d / "p2.zh.json").write_text(json.dumps({
        "doc_id": "d/x", "page": 2, "regions": [],
        "stats": {"regions": 1, "texts": 44}}), encoding="utf-8")

    bad, lying, n = fig_sidecar_stats_mismatch(SimpleNamespace(data_dir=tmp_path / "data"))
    assert n == 2 and len(bad) == 1 and lying == 1
    assert "p2" in bad[0]
