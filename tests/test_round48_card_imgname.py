"""P1-10c：卡图文件名不变量 `fig["img"] == p<page>_<idx>.png` 的单测。

背景（`.work/r48/analysis/p1-10b-tails.md` §1 根因 + `.work/r48/evidence/p1-10b-imgname-census.json`）：
`layout.normalize_card_idx()` 在**卡图已渲染之后**把 `fig.idx` 从区域编号（100/300/1…）
归一到 `0..N-1`，却不重渲卡图、也不改 `fig["img"]` ⇒ 磁盘上仍叫 `p<page>_<old>.png`。
后果：W34 按当前 idx 取 `p<page>_<idx>.rect` 戳会拿到**另一张卡**的矩形；前端按 idx 取图 404。
全库 1,722 张卡 / 394 篇命中（P1-10b 普查）。

本文件断言的**修复语义**（`layout.repair_card_img_names`）：
  ① 旧文件存在、名字属于本页、`.rect` 戳就是该卡矩形 → 纯改名（PNG + 戳一起搬，不重渲）；
  ② 旧文件不存在 / 戳不符 / 名字被多卡共用 → 按当前矩形重渲（方案 B 兜底）；
  ③ 同页互换（A 的新名正是 B 的旧名）必须**两步改名**，不许互相覆盖；
  ④ 正常页（已满足不变量）**零写入**；只读区间**零写入**；idx 重复的页**不动数据**；
  ⑤ 热缓存路径（`page_blocks` 命中 `blocks_json` 缓存）也要修，并把修好的 `img` 回写缓存。
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from zjnote.config import Settings
from zjnote.reading import layout


# ---------------------------------------------------------------------------
# 构造工具
# ---------------------------------------------------------------------------

def _mk_settings(tmp_path: Path) -> Settings:
    root = tmp_path / "lib"
    data = root / "data"
    s = Settings(library_root=root, data_dir=data, raw={})
    s.ensure_dirs()
    return s


def _figdir(settings: Settings, doc_id: str) -> Path:
    d = Path(settings.data_dir) / "figures" / doc_id.replace("/", "__")
    d.mkdir(parents=True, exist_ok=True)
    return d


def _rect(x0: float, y0: float, x1: float, y1: float) -> dict:
    return {"x0": x0, "y0": y0, "x1": x1, "y1": y1}


def _stamp_sig(rect: dict) -> str:
    """与 `figures.crop_region` 写 `.rect` 的序列化**同口径**（sort_keys、四键）。"""
    return json.dumps({k: rect.get(k) for k in ("x0", "y0", "x1", "y1")}, sort_keys=True)


def _put_card(settings: Settings, doc_id: str, page: int, *, name: str, rect: dict,
              content: bytes, stamp_rect: dict | None = None) -> Path:
    """在 `data/figures/<doc>/` 造一张卡图 + `.rect` 戳（模拟绑定期渲染的产物）。"""
    d = _figdir(settings, doc_id)
    png = d / name
    png.write_bytes(content)
    sig_rect = rect if stamp_rect is None else stamp_rect
    png.with_suffix(".rect").write_text(_stamp_sig(sig_rect), encoding="utf-8")
    return png


def _card(idx: int, img: str, rect: dict, block_id: str = "b1") -> dict:
    return {
        "block_id": block_id,
        "role": "caption",
        "unit": "figure",           # `settle_card_identity` ①：unit != figure 的块不是卡
        "text": "Figure 1: test caption",
        "rect": {"x0": rect["x0"], "y0": rect["y0"] - 0.02,
                 "x1": rect["x1"], "y1": rect["y0"]},
        "line_ids": [0, 1],
        "fig": {"idx": idx, "img": img, "img_sha": "deadbeef",
                "x0": rect["x0"], "y0": rect["y0"],
                "x1": rect["x1"], "y1": rect["y1"]},
    }


def _snapshot(d: Path) -> dict[str, tuple[int, int]]:
    """目录指纹（文件名 → (mtime_ns, size)），用于断言"零写入"。"""
    out: dict[str, tuple[int, int]] = {}
    for p in sorted(d.glob("*")):
        st = p.stat()
        out[p.name] = (st.st_mtime_ns, st.st_size)
    return out


# ---------------------------------------------------------------------------
# ① 纯改名：内容与戳原样搬到新 idx 名
# ---------------------------------------------------------------------------

def test_rename_old_idx_to_new_idx(tmp_path: Path) -> None:
    # 前置条件显式化（R48 P6 复核）：块缓存写开关/只读态都可能被别的用例残留影响，
    # 默认容器里这两项应为"开/非只读"，否则本用例测不到"热路径回写"这个行为。
    import os as _os
    for _k in ("ZJNOTE_BLOCKS_CACHE", "ZJNOTE_BLOCKS_CACHE_WRITE"):
        _os.environ.pop(_k, None)
    from zjnote.reading import _writes as _w
    _w._local.depth = 0
    assert layout._blocks_cache_write_enabled(), "前置：块缓存写必须开启"
    assert not _w.readonly_active(), "前置：不得处于只读区间"
    s = _mk_settings(tmp_path)
    doc, page = "hpc.heterogeneous/2610.14280", 3
    rect = _rect(0.1, 0.2, 0.9, 0.42)
    _put_card(s, doc, page, name="p3_100.png", rect=rect, content=b"OLD-CROP")
    blocks = [_card(0, "p3_100.png", rect)]

    rep = layout.repair_card_img_names(s, doc, page, blocks)

    assert rep["renamed"] == 1 and rep["rendered"] == 0, rep
    d = _figdir(s, doc)
    assert (d / "p3_0.png").read_bytes() == b"OLD-CROP"          # 内容零改动
    assert (d / "p3_0.rect").read_text(encoding="utf-8") == _stamp_sig(rect)
    assert not (d / "p3_100.png").exists()                     # 旧名搬走，不留双份
    f = blocks[0]["fig"]
    assert f["img"] == "p3_0.png"                              # **不变量**
    assert f["img_bytes"] == len(b"OLD-CROP")
    assert f["img_sha"] == hashlib.sha1(b"OLD-CROP").hexdigest()[:8]


# ---------------------------------------------------------------------------
# ③ 同页互换：两步改名，谁都不许覆盖谁
# ---------------------------------------------------------------------------

def test_same_page_swap_uses_two_step_rename(tmp_path: Path) -> None:
    s = _mk_settings(tmp_path)
    doc, page = "networks/2605.20982", 6
    rect_a = _rect(0.1, 0.1, 0.5, 0.3)      # 归一后 idx=1，当前文件名 p6_0.png
    rect_b = _rect(0.55, 0.1, 0.95, 0.3)    # 归一后 idx=0，当前文件名 p6_1.png
    _put_card(s, doc, page, name="p6_0.png", rect=rect_a, content=b"CARD-A")
    _put_card(s, doc, page, name="p6_1.png", rect=rect_b, content=b"CARD-B")
    a = _card(1, "p6_0.png", rect_a, block_id="b3")
    b = _card(0, "p6_1.png", rect_b, block_id="b13")
    blocks = [a, b]

    rep = layout.repair_card_img_names(s, doc, page, blocks)

    assert rep["renamed"] == 2 and rep["rendered"] == 0 and rep["errors"] == [], rep
    d = _figdir(s, doc)
    assert (d / "p6_1.png").read_bytes() == b"CARD-A"          # A 落到 idx=1 的名字
    assert (d / "p6_0.png").read_bytes() == b"CARD-B"          # B 落到 idx=0 的名字
    assert (d / "p6_1.rect").read_text(encoding="utf-8") == _stamp_sig(rect_a)
    assert (d / "p6_0.rect").read_text(encoding="utf-8") == _stamp_sig(rect_b)
    assert a["fig"]["img"] == "p6_1.png" and b["fig"]["img"] == "p6_0.png"
    # 内容 sha 也是各自卡的（改名不改内容 ⇒ 只刷名字，sha 按磁盘重算仍一致）
    assert a["fig"]["img_sha"] == hashlib.sha1(b"CARD-A").hexdigest()[:8]
    assert b["fig"]["img_sha"] == hashlib.sha1(b"CARD-B").hexdigest()[:8]


def test_target_name_with_stale_garbage_is_overwritten(tmp_path: Path) -> None:
    """目标名下残留的陈旧图（不属于本页任何卡）要被原子的 `os.replace` 覆盖。"""
    s = _mk_settings(tmp_path)
    doc, page = "hpc.heterogeneous/2610.14280", 8
    rect = _rect(0.1, 0.1, 0.9, 0.4)
    _put_card(s, doc, page, name="p8_300.png", rect=rect, content=b"REAL-CROP")
    _put_card(s, doc, page, name="p8_2.png", rect=rect, content=b"STALE-GARBAGE")
    blocks = [_card(2, "p8_300.png", rect)]

    rep = layout.repair_card_img_names(s, doc, page, blocks)

    assert rep["renamed"] == 1, rep
    assert (_figdir(s, doc) / "p8_2.png").read_bytes() == b"REAL-CROP"
    assert blocks[0]["fig"]["img"] == "p8_2.png"


# ---------------------------------------------------------------------------
# ② 重渲兜底：戳与当前矩形不符（几何规则在渲染之后又改过）
# ---------------------------------------------------------------------------

def test_stamp_mismatch_rerenders_with_current_rect(tmp_path: Path, monkeypatch) -> None:
    s = _mk_settings(tmp_path)
    doc, page = "ml.efficiency/2610.25551", 4
    new_rect = _rect(0.12, 0.2, 0.88, 0.45)
    old_rect = _rect(0.1, 0.1, 0.9, 0.4)
    _put_card(s, doc, page, name="p4_101.png", rect=old_rect, content=b"OLD-RENDER")
    blocks = [_card(1, "p4_101.png", new_rect)]
    calls: list[tuple] = []

    from zjnote.reading import figures as figs

    def fake_crop_region(settings, doc_id, page_, idx, rect, **kw):
        calls.append((doc_id, int(page_), int(idx), dict(rect)))
        d = _figdir(settings, doc_id)
        out = d / f"p{int(page_)}_{int(idx)}.png"
        out.write_bytes(b"RERENDERED")
        out.with_suffix(".rect").write_text(_stamp_sig(rect), encoding="utf-8")
        return out

    monkeypatch.setattr(figs, "crop_region", fake_crop_region)

    rep = layout.repair_card_img_names(s, doc, page, blocks)

    assert rep["rendered"] == 1 and rep["renamed"] == 0, rep
    assert calls == [(doc, page, 1, new_rect)], calls
    d = _figdir(s, doc)
    assert (d / "p4_1.png").read_bytes() == b"RERENDERED"
    assert (d / "p4_1.rect").read_text(encoding="utf-8") == _stamp_sig(new_rect)
    assert blocks[0]["fig"]["img"] == "p4_1.png"


def test_name_ok_but_stamp_mismatch_rerenders_in_place(tmp_path: Path, monkeypatch) -> None:
    """名字已对但 `.rect` 戳是**别的矩形** ⇒ 内容是旧的，必须按当前矩形原地重渲。"""
    s = _mk_settings(tmp_path)
    doc, page = "ml.efficiency/2610.25551", 5
    rect = _rect(0.1, 0.15, 0.9, 0.40)
    _put_card(s, doc, page, name="p5_0.png", rect=_rect(0.1, 0.10, 0.9, 0.35),
              content=b"STALE-OLD-RECT")
    blocks = [_card(0, "p5_0.png", rect)]
    from zjnote.reading import figures as figs

    monkeypatch.setattr(figs, "crop_region", lambda *a, **k: (
        (_figdir(s, doc) / "p5_0.png").write_bytes(b"FRESH"),
        (_figdir(s, doc) / "p5_0.png").with_suffix(".rect").write_text(
            _stamp_sig(rect), encoding="utf-8"),
        _figdir(s, doc) / "p5_0.png")[2])

    rep = layout.repair_card_img_names(s, doc, page, blocks)

    assert rep["rendered"] == 1 and rep["renamed"] == 0, rep
    d = _figdir(s, doc)
    assert (d / "p5_0.png").read_bytes() == b"FRESH"
    assert (d / "p5_0.rect").read_text(encoding="utf-8") == _stamp_sig(rect)
    assert blocks[0]["fig"]["img"] == "p5_0.png"      # 名字没变，只是内容/戳被修好


def test_missing_old_file_rerenders(tmp_path: Path, monkeypatch) -> None:
    s = _mk_settings(tmp_path)
    doc, page = "hpc.heterogeneous/2610.14280", 9
    rect = _rect(0.1, 0.1, 0.9, 0.3)
    _figdir(s, doc)                                    # 旧图根本不存在
    blocks = [_card(2, "p9_300.png", rect)]
    from zjnote.reading import figures as figs

    monkeypatch.setattr(figs, "crop_region", lambda *a, **k: (
        (_figdir(s, doc) / f"p{int(a[2])}_{int(a[3])}.png").write_bytes(b"NEW"),
        _figdir(s, doc) / f"p{int(a[2])}_{int(a[3])}.png")[1])

    rep = layout.repair_card_img_names(s, doc, page, blocks)

    assert rep["rendered"] == 1, rep
    assert blocks[0]["fig"]["img"] == "p9_2.png"
    assert (_figdir(s, doc) / "p9_2.png").read_bytes() == b"NEW"


# ---------------------------------------------------------------------------
# ④ 正常页零写入 / 只读区间零写入 / idx 重复不动数据
# ---------------------------------------------------------------------------

def test_normal_page_is_zero_write(tmp_path: Path, monkeypatch) -> None:
    s = _mk_settings(tmp_path)
    doc, page = "hpc.heterogeneous/2610.14280", 12
    rect = _rect(0.1, 0.1, 0.9, 0.3)
    _put_card(s, doc, page, name="p12_0.png", rect=rect, content=b"OK-CROP")
    blocks = [_card(0, "p12_0.png", rect)]
    before = _snapshot(_figdir(s, doc))

    from zjnote.reading import figures as figs
    monkeypatch.setattr(figs, "crop_region", lambda *a, **k: pytest.fail("正常页不该重渲"))

    rep = layout.repair_card_img_names(s, doc, page, blocks)

    assert (rep["checked"], rep["ok"], rep["renamed"], rep["rendered"],
            rep["aligned"], rep["errors"]) == (1, 1, 0, 0, 0, []), rep
    assert _snapshot(_figdir(s, doc)) == before, "正常页必须零写入（文件集合/mtime/size 全不变）"


def test_readonly_interval_is_zero_write(tmp_path: Path) -> None:
    """P1-1 隔离：只读区间连"改名"都不许做（`_writes.readonly_active()` 必须被尊重）。"""
    s = _mk_settings(tmp_path)
    doc, page = "hpc.heterogeneous/2610.14280", 3
    rect = _rect(0.1, 0.2, 0.9, 0.42)
    _put_card(s, doc, page, name="p3_100.png", rect=rect, content=b"OLD")
    blocks = [_card(0, "p3_100.png", rect)]
    before = _snapshot(_figdir(s, doc))

    from zjnote.reading import _writes
    with _writes.readonly():
        rep = layout.repair_card_img_names(s, doc, page, blocks)

    assert rep["renamed"] == 0 and rep["rendered"] == 0, rep
    # 只读区间：**一个文件都不搬**（隔离契约），但内存里把 `img` 名对齐到不变量
    # ——`write=False` 与 `write=True` 的块内容必须逐字节等价（P1-1 契约）
    assert rep.get("aligned") == 1, rep
    assert blocks[0]["fig"]["img"] == "p3_0.png"
    assert _snapshot(_figdir(s, doc)) == before


def test_duplicate_target_idx_left_untouched_and_reported(tmp_path: Path) -> None:
    """idx 重复（两卡同 r0）时改名/重渲都会指错图 ⇒ 不动数据，显式上报（W34 继续红）。"""
    s = _mk_settings(tmp_path)
    doc, page = "hpc.heterogeneous/2610.14280", 8
    ra = _rect(0.1, 0.1, 0.5, 0.3)
    rb = _rect(0.55, 0.1, 0.95, 0.3)
    _put_card(s, doc, page, name="p8_100.png", rect=ra, content=b"A")
    _put_card(s, doc, page, name="p8_101.png", rect=rb, content=b"B")
    blocks = [_card(0, "p8_100.png", ra, block_id="b1"),
              _card(0, "p8_101.png", rb, block_id="b2")]
    before = _snapshot(_figdir(s, doc))

    rep = layout.repair_card_img_names(s, doc, page, blocks)

    assert rep["renamed"] == 0 and rep["rendered"] == 0, rep
    assert rep["errors"], "idx 重复必须显式上报，不许静默跳过"
    assert _snapshot(_figdir(s, doc)) == before
    assert blocks[0]["fig"]["img"] == "p8_100.png"
    assert blocks[1]["fig"]["img"] == "p8_101.png"


# ---------------------------------------------------------------------------
# ⑤ 热缓存路径：`page_blocks` 命中 blocks_json 也要修 + 回写（不变量在热路径成立）
# ---------------------------------------------------------------------------

def _prepare_cache_row(settings: Settings, doc_id: str, page: int, blocks: list[dict],
                       *, lines: list[dict] | None = None) -> str:
    """插一条**签名有效**的 `page_layout` 行，让 `page_blocks` 走热缓存路径。"""
    from zjnote.core import store

    conn = store.connect(settings)
    store.migrate(settings, conn)
    lines = lines or []
    cols = None
    conn.execute(
        "INSERT OR REPLACE INTO page_layout(doc_id, page, width, height, lines_json,"
        " cols_json, lv, built_at) VALUES(?,?,?,?,?,?,?,datetime('now'))",
        (doc_id, page, 612.0, 792.0, json.dumps(lines), None,
         layout._layout_version()))
    conn.commit()
    row = conn.execute(
        "SELECT width, height, lines_json, cols_json, lv FROM page_layout"
        " WHERE doc_id=? AND page=? ORDER BY lv DESC LIMIT 1", (doc_id, page)).fetchone()
    sig = layout._blocks_sig(row, lines, cols)
    conn.execute(
        "UPDATE page_layout SET blocks_json=? WHERE doc_id=? AND page=?",
        (json.dumps({"_sig": sig, "pages": 3, "cont_in": False, "blocks": blocks},
                    ensure_ascii=False), doc_id, page))
    conn.commit()
    conn.close()
    return sig


def _persist_blocks(settings: Settings, doc_id: str, page: int, blocks: list[dict]) -> None:
    """把（已修好的）blocks 回写 `page_layout.blocks_json`（保留原 `_sig`）——模拟修复脚本/热路径。"""
    import sqlite3

    conn = sqlite3.connect(str(Path(settings.data_dir) / "index.sqlite"))
    try:
        raw = conn.execute("SELECT blocks_json FROM page_layout WHERE doc_id=? AND page=?",
                           (doc_id, page)).fetchone()[0]
        payload = json.loads(raw)
        payload["blocks"] = blocks
        conn.execute("UPDATE page_layout SET blocks_json=? WHERE doc_id=? AND page=?",
                     (json.dumps(payload, ensure_ascii=False), doc_id, page))
        conn.commit()
    finally:
        conn.close()


def test_cache_hit_path_repairs_and_persists(tmp_path: Path) -> None:
    s = _mk_settings(tmp_path)
    doc, page = "hpc.heterogeneous/2610.14280", 3
    rect = _rect(0.1, 0.2, 0.9, 0.42)
    _put_card(s, doc, page, name="p3_100.png", rect=rect, content=b"OLD-CROP")
    blocks = [_card(0, "p3_100.png", rect)]
    _prepare_cache_row(s, doc, page, blocks)

    pb = layout.page_blocks(s, doc, page)
    assert pb.get("cached_blocks") is True, "本用例必须命中热缓存路径"
    f = [b for b in pb["blocks"] if b.get("fig")][0]["fig"]
    assert f["img"] == "p3_0.png", "热缓存路径也必须把不变量修好"
    assert (_figdir(s, doc) / "p3_0.png").is_file()

    # 修完立刻回写 blocks_json ⇒ 下一次命中不再重复搬文件（幂等，且数据面自洽）
    import sqlite3
    conn = sqlite3.connect(str(Path(s.data_dir) / "index.sqlite"))
    try:
        raw = conn.execute("SELECT blocks_json FROM page_layout WHERE doc_id=? AND page=?",
                           (doc, page)).fetchone()[0]
    finally:
        conn.close()
    cached = json.loads(raw)
    img = [b for b in cached["blocks"] if b.get("fig")][0]["fig"]["img"]
    assert img == "p3_0.png", (
        "热路径修好的 img 必须回写缓存（否则每次命中都重做）"
        f"；诊断：write_enabled={layout._blocks_cache_write_enabled()} "
        f"readonly={_w.readonly_active()} blocks_json={raw[:200]}")
    assert cached["_sig"] == json.loads(raw)["_sig"]        # 签名保持不变（缓存仍有效）
    mtime = (_figdir(s, doc) / "p3_0.png").stat().st_mtime_ns
    pb2 = layout.page_blocks(s, doc, page)
    assert [b for b in pb2["blocks"] if b.get("fig")][0]["fig"]["img"] == "p3_0.png"
    assert (_figdir(s, doc) / "p3_0.png").stat().st_mtime_ns == mtime, "第二次命中不该再搬文件"


# ---------------------------------------------------------------------------
# 全库普查函数（W34b 门的量测体）：违规计数归零
# ---------------------------------------------------------------------------

def test_census_counts_then_zero_after_repair(tmp_path: Path) -> None:
    s = _mk_settings(tmp_path)
    doc_ok, doc_bad = "hpc.heterogeneous/2610.14280", "networks/2605.20982"
    r_ok = _rect(0.1, 0.1, 0.9, 0.3)
    r_bad = _rect(0.1, 0.2, 0.9, 0.4)
    _put_card(s, doc_ok, 1, name="p1_0.png", rect=r_ok, content=b"OK")
    _put_card(s, doc_bad, 6, name="p6_100.png", rect=r_bad, content=b"BAD")
    _prepare_cache_row(s, doc_ok, 1, [_card(0, "p1_0.png", r_ok)])
    _prepare_cache_row(s, doc_bad, 6, [_card(1, "p6_100.png", r_bad)])

    c0 = layout.census_card_img_names(s, full=True)
    assert c0["n_violations"] == 1, c0
    assert c0["violations"][0]["doc_id"] == doc_bad
    assert c0["violations"][0]["kind"] == "name"

    blocks = [_card(1, "p6_100.png", r_bad)]
    assert layout.repair_card_img_names(s, doc_bad, 6, blocks)["renamed"] == 1
    # 回写缓存（模拟修复脚本/热路径的行为）
    import sqlite3
    conn = sqlite3.connect(str(Path(s.data_dir) / "index.sqlite"))
    try:
        raw = conn.execute("SELECT blocks_json FROM page_layout WHERE doc_id=? AND page=?",
                           (doc_bad, 6)).fetchone()[0]
        payload = json.loads(raw)
        payload["blocks"] = blocks
        conn.execute("UPDATE page_layout SET blocks_json=? WHERE doc_id=? AND page=?",
                     (json.dumps(payload, ensure_ascii=False), doc_bad, 6))
        conn.commit()
    finally:
        conn.close()

    c1 = layout.census_card_img_names(s, full=True)
    assert c1["n_violations"] == 0, c1
    assert c1["cards"] == 2 and c1["pages_scanned"] == 2


# ---------------------------------------------------------------------------
# ⑥ 机制开关：`ZJNOTE_CARDIMG_REPAIR=0` = 只报告不搬文件（lead 裁决 / G-ISOLATE）
# ---------------------------------------------------------------------------

def test_env_switch_off_reports_but_never_moves(tmp_path: Path, monkeypatch) -> None:
    """开关关闭时：读路径修复**一个文件都不搬**，但 census（W34b 的量测体）照样报违规。"""
    s = _mk_settings(tmp_path)
    doc, page = "hpc.heterogeneous/2610.14280", 3
    rect = _rect(0.1, 0.2, 0.9, 0.42)
    _put_card(s, doc, page, name="p3_100.png", rect=rect, content=b"OLD")
    blocks = [_card(0, "p3_100.png", rect)]
    _prepare_cache_row(s, doc, page, blocks)
    before = _snapshot(_figdir(s, doc))

    monkeypatch.setenv("ZJNOTE_CARDIMG_REPAIR", "0")
    assert layout.cardimg_repair_enabled() is False
    rep = layout.repair_card_img_names(s, doc, page, blocks)
    assert rep["renamed"] == 0 and rep["rendered"] == 0, rep
    assert _snapshot(_figdir(s, doc)) == before, "开关关闭时不许搬任何文件"
    assert blocks[0]["fig"]["img"] == "p3_100.png"            # 内存里也不动
    # **只报告**：普查仍能看见违规（W34b 阈值 0 会红）
    cns = layout.census_card_img_names(s, full=True)
    assert cns["n_violations"] == 1 and cns["violations"][0]["kind"] == "name", cns

    monkeypatch.setenv("ZJNOTE_CARDIMG_REPAIR", "1")
    assert layout.cardimg_repair_enabled() is True
    rep2 = layout.repair_card_img_names(s, doc, page, blocks)
    assert rep2["renamed"] == 1, rep2
    assert blocks[0]["fig"]["img"] == "p3_0.png"
    _persist_blocks(s, doc, page, blocks)      # 回写缓存（正式路径由 page_blocks 热路径做）
    assert layout.census_card_img_names(s, full=True)["n_violations"] == 0
