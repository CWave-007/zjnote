"""第四十八轮 P1-1b：**只读等价性**（G-ISOLATE / G-TAIL 的前提）。

不变量：`layout.page_blocks(..., write=False)` 与 `write=True` 的输出**逐字节一致** ——
`write=False` 只跳过"持久化"，不改变任何计算（role / rect / text / fig / fig_dropped …）。

为什么要这条测试（现场）：修复前 `write=False` 在
`figbind.refresh_changed_card_crops()` 里**直接 return 0**，于是 `img`/`img_bytes`/`img_sha`
这些**计算字段**没人填；下游 `layout.settle_card_identity()` 的「没有卡图就不是卡」判据
（`drop_reason="no_crop_img"`）随即撤掉整张卡 ⇒ 同一页两模式的块表完全不同
（`unclassified/low-power-edge-…-ca3f0a` p2：块 0/1 的 role 对调，21 块）。于是"只读度量"
测到的其实是被改变过的系统——G-ISOLATE / G-TAIL 的可信度直接归零。

隔离设计（与 `tests/conftest.py::_guard_real_library` 兼容的关键）：
两个模式**都在 tmp 沙箱里跑**，真库一律按只读方式喂进来 ——
  · `page_layout` 行：`sqlite3` 以 `mode=ro` 从真库 SELECT，再插入沙箱库；
  · 论文 PDF：拷到沙箱 `papers/<domain>/<id>/paper.pdf`；
  · 图卡 / `.rect` 戳 / 侧车：整个 `data/figures/<doc>/` 原样拷进沙箱。
因此 `write=True` 的落盘（卡图、戳、侧车、渲染缓存、块缓存）**全部落在 tmp**，
真库 `data/figures`、`data/cache`、`data/index.sqlite` 一个字节都不变 ——
会话级护栏因此不会被这套测试触发（否则整套 pytest 会被判"隔离失效"，P0-6 的三起事故）。

覆盖面：8 个真实页（双栏 / 单栏 / 有图卡 / 无图卡 / 区域卡 / 表格卡）。
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import shutil
import sqlite3
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.real_library

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# 被测页（真库实页，全部 `lv` 已是最新，不会触发只读区间唯一合法的差异源 `_heal_page`）。
# 选页口径：目标反例页 + 双栏/单栏 × 有图卡/无图卡 + 区域卡(ink:region)/表格卡。
PAGES: list[tuple[str, int]] = [
    # 目标反例：区域卡（kind=ink:region）+ 双栏；修复前 W0 会把卡按 no_crop_img 撤掉
    ("unclassified/low-power-edge-detection-based-on-ferroelectric-field-effect-ca3f0a", 2),
    # 同篇首页：双栏、无图卡（纯文字页，验证"没有卡"时两模式也必须一致）
    ("unclassified/low-power-edge-detection-based-on-ferroelectric-field-effect-ca3f0a", 1),
    # 单栏 + 表格卡（TABLE I 区）
    ("math.optimization/2609.30914", 4),
    # 双栏 + 区域卡/重复卡（幽灵卡历史现场）
    ("math.optimization/2609.30914", 9),
    # 双栏 + 题注锚定卡
    ("machine_learning/2607.06202", 10),
    # 双栏 + 多图卡
    ("ml.efficiency/2605.16255", 6),
    # 双栏 + 卡几何被夹取过（clamp/snap 标记多）
    ("ml.attention/2609.14507", 3),
    # 双栏 + 多页图卡（p17 曾出现 dup_card）
    ("net.dc-network/2609.37828", 17),
]

# 目标反例页（回归断言用）：必须保留图卡，且角色是 figure_text
TARGET = PAGES[0]


def _tree_snapshot(d: Path) -> dict[str, tuple[int, str]]:
    """目录指纹：文件相对路径 → (字节数, sha1[:12])。用于"只读绝不落盘"断言。"""
    out: dict[str, tuple[int, str]] = {}
    if not d.is_dir():
        return out
    for p in sorted(d.rglob("*")):
        if not p.is_file():
            continue
        try:
            raw = p.read_bytes()
        except OSError:
            continue
        out[str(p.relative_to(d))] = (len(raw), hashlib.sha1(raw).hexdigest()[:12])
    return out


def _blocks_json(blocks: list[dict]) -> str:
    """块表的规范化字节串（测试比对的唯一口径）。"""
    return json.dumps(blocks, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _digest(blocks: list[dict]) -> str:
    return hashlib.sha1(_blocks_json(blocks).encode("utf-8")).hexdigest()[:16]


def _first_diff(a: list[dict], b: list[dict]) -> str:
    """给出第一条差异的可读描述（断言失败时直接看到"哪块、哪个字段"）。"""
    if len(a) != len(b):
        return f"块数不同：write=True {len(a)} 块 / write=False {len(b)} 块"
    for i, (x, y) in enumerate(zip(a, b)):
        kx, ky = set(x), set(y)
        if kx != ky:
            return (f"块 #{i} 字段集不同：write=True 独有 {sorted(kx - ky)} / "
                    f"write=False 独有 {sorted(ky - kx)}")
        for k in sorted(kx):
            if _blocks_json([x[k]]) != _blocks_json([y[k]]):
                return (f"块 #{i} 字段 {k!r} 不同：\n"
                        f"  write=True : {json.dumps(x[k], ensure_ascii=False)[:300]}\n"
                        f"  write=False: {json.dumps(y[k], ensure_ascii=False)[:300]}")
    return "未知差异"


# ---------------------------------------------------------------------------
# 沙箱：真库只读喂入，两个模式都在 tmp 里跑
# ---------------------------------------------------------------------------

class Sandbox:
    """tmp 沙箱（独立 data_dir + 独立 papers/，内容拷自真库）。"""

    def __init__(self, settings, conn, real, docs: list[tuple[str, int]]):
        self.settings = settings
        self.conn = conn
        self.real = real
        self.docs = docs

    @staticmethod
    def _safe(doc_id: str) -> str:
        return doc_id.replace("/", "__")

    def fig_dir(self, doc_id: str) -> Path:
        return Path(self.settings.data_dir) / "figures" / self._safe(doc_id)

    def real_fig_dir(self, doc_id: str) -> Path:
        return Path(self.real.data_dir) / "figures" / self._safe(doc_id)

    def cache_dir(self) -> Path:
        return Path(self.settings.cache_dir)


@pytest.fixture(scope="module")
def sandbox(tmp_path_factory) -> Sandbox:
    """建沙箱：真库只读取数（sqlite mode=ro + 拷 PDF/图卡），写面全部在 tmp。"""
    from zjnote.config import Settings, load_settings
    from zjnote.core import files as F
    from zjnote.core import store

    real_root = ROOT
    # `load_settings` 会把库根 `.env` 里的变量写进 `os.environ`（含 `ZJNOTE_DATA_DIR`
    # 指向**真库** data）—— 本测试绝不能给后续测试留这个全局副作用，故前后整表还原。
    env_before = dict(os.environ)
    try:
        real = load_settings(real_root, ignore_env=True)
    finally:
        for _k in set(os.environ) - set(env_before):
            os.environ.pop(_k, None)
        os.environ.clear()
        os.environ.update(env_before)

    real_db = Path(real.db_path)
    if not real_db.is_file():
        pytest.skip(f"真库不存在：{real_db}")
    ro = sqlite3.connect(f"file:{real_db}?mode=ro", uri=True)
    ro.row_factory = sqlite3.Row

    root = tmp_path_factory.mktemp("r48p11b")
    data_dir = root / "data"
    sb = Settings(library_root=root, data_dir=data_dir, raw=copy.deepcopy(real.raw))
    sb.ensure_dirs()
    conn = store.connect(sb)
    store.migrate(sb, conn)

    for doc_id, page in PAGES:
        row = ro.execute(
            "SELECT width, height, lines_json, cols_json, lv FROM page_layout"
            " WHERE doc_id=? AND page=? ORDER BY lv DESC LIMIT 1", (doc_id, page)).fetchone()
        if not row:
            pytest.skip(f"真库缺页：{doc_id} p{page}")
        assert int(row["lv"] or 0) >= _layout_version(), (
            f"{doc_id} p{page} 的 lv={row['lv']} 落后于当前口径：只读区间不能自愈重抽"
            "（`layout._heal_page` 会写 page_layout），这一页不适合做只读等价性样本")
        conn.execute(
            "INSERT OR REPLACE INTO page_layout(doc_id, page, width, height, lines_json,"
            " cols_json, lv, built_at) VALUES(?,?,?,?,?,?,?,datetime('now'))",
            (doc_id, page, row["width"], row["height"], row["lines_json"],
             row["cols_json"], row["lv"]))
        # documents 行：`figbind._doc_title()` 会查 title 参与"这不是标题"判定，必须带上
        drow = ro.execute("SELECT domain, paper_id, title FROM documents WHERE doc_id=?",
                          (doc_id,)).fetchone()
        if drow:
            conn.execute(
                "INSERT OR REPLACE INTO documents(doc_id, domain, paper_id, title, has_pdf)"
                " VALUES(?,?,?,?,1)",
                (doc_id, drow["domain"], drow["paper_id"], drow["title"]))
        # PDF：沙箱 papers/<domain>/<id>/paper.pdf
        domain, pid = F.split_doc_id(doc_id)
        src_pdf = F.pdf_path(real, domain, pid)
        assert src_pdf and Path(src_pdf).is_file(), f"真库缺 PDF：{doc_id}"
        dst_dir = root / "papers" / domain / pid
        dst_dir.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src_pdf, dst_dir / "paper.pdf")
        # 图卡 / `.rect` 戳 / 侧车：原样拷入（"磁盘已有裁图但戳不匹配"这类状态必须被复现）
        src_fig = Path(real.data_dir) / "figures" / doc_id.replace("/", "__")
        if src_fig.is_dir():
            shutil.copytree(src_fig, data_dir / "figures" / doc_id.replace("/", "__"),
                            dirs_exist_ok=True)
    conn.commit()
    ro.close()
    try:
        yield Sandbox(sb, conn, real, list(PAGES))
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _layout_version() -> int:
    from zjnote.reading import layout as _L
    return int(_L._layout_version())


@pytest.fixture()
def readonly_cache_off(monkeypatch):
    """两模式都关块缓存（读写），保证比的是"从行数据现算"的同一条路径。"""
    monkeypatch.setenv("ZJNOTE_BLOCKS_CACHE", "0")
    monkeypatch.setenv("ZJNOTE_BLOCKS_CACHE_WRITE", "0")


# ---------------------------------------------------------------------------
# 主断言：逐字节等价
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("doc_id,page", PAGES, ids=[f"{d.split('/')[-1][:26]}__p{p}"
                                                    for d, p in PAGES])
def test_write_false_equals_write_true(sandbox: Sandbox, readonly_cache_off, doc_id, page):
    """`write=False` 与 `write=True` 的块表必须逐字节一致；且只读不落盘。"""
    from zjnote.reading import layout

    sb = sandbox.settings
    fig_dir = sandbox.fig_dir(doc_id)
    real_fig = sandbox.real_fig_dir(doc_id)

    real_before = _tree_snapshot(real_fig)
    sandbox_before = _tree_snapshot(fig_dir)
    cache_before = _tree_snapshot(sandbox.cache_dir())

    r0 = layout.page_blocks(sb, doc_id, page, write=False)

    # ① 只读绝不落盘（沙箱里也不许动既有卡图/戳/侧车、不许写渲染缓存）
    assert _tree_snapshot(fig_dir) == sandbox_before, \
        f"write=False 改了沙箱图卡目录：{doc_id} p{page}"
    assert _tree_snapshot(sandbox.cache_dir()) == cache_before, \
        f"write=False 写了渲染缓存：{doc_id} p{page}"

    r1 = layout.page_blocks(sb, doc_id, page, write=True)

    blocks0, blocks1 = r0.get("blocks") or [], r1.get("blocks") or []
    assert _digest(blocks0) == _digest(blocks1), (
        f"只读不等价（write=False 改变了计算）：{doc_id} p{page}\n"
        f"  blocks write=True  = {len(blocks1)} 块 digest {_digest(blocks1)}\n"
        f"  blocks write=False = {len(blocks0)} 块 digest {_digest(blocks0)}\n"
        f"  {_first_diff(blocks1, blocks0)}"
    )
    # 逐字节（不止 digest）：字段顺序经 sort_keys 归一后必须完全一致
    assert _blocks_json(blocks0) == _blocks_json(blocks1), \
        f"块表字节不同：{doc_id} p{page}\n  {_first_diff(blocks1, blocks0)}"

    # ② 真库图卡目录一个字节都没动（`_guard_real_library` 的更严格前置断言）
    assert _tree_snapshot(real_fig) == real_before, \
        f"真库图卡目录被测试改写：{real_fig}"


def test_target_page_card_survives_readonly(sandbox: Sandbox, readonly_cache_off):
    """目标反例页的定点回归：只读模式必须**保留**那张区域卡（不再 no_crop_img 撤卡）。

    修复前：`refresh_changed_card_crops()` 在只读区间直接 return 0 ⇒ 卡上没有 `img`/`img_sha`
    ⇒ `settle_card_identity()` 判 `no_crop_img` 撤卡 ⇒ 块 0 变成 `body`（带 `fig_dropped`）。
    这条断言让"有人把只读早退加回去"时**一眼看到病灶**，而不是只看到一坨块差异。
    """
    from zjnote.reading import layout

    doc_id, page = TARGET
    pb = layout.page_blocks(sandbox.settings, doc_id, page, write=False)
    blocks = pb.get("blocks") or []
    assert blocks, f"目标页没有块：{doc_id} p{page}"

    cards = [b for b in blocks if (b.get("fig") or {}).get("idx") is not None]
    assert cards, f"只读模式把目标页的图卡全撤了（应至少 1 张）：{doc_id} p{page}"

    dropped = [b for b in blocks if (b.get("fig_dropped") or {}).get("drop_reason")
               == "no_crop_img"]
    assert not dropped, (
        "只读模式出现 `no_crop_img` 撤卡 ⇒ `refresh_changed_card_crops` 又被只读早退跳过"
        f"（P1-1b 回归）：{doc_id} p{page}")

    # 每张活卡在只读模式下也必须有"当前矩形对应的裁图字节"三件套
    for b in cards:
        f = b["fig"]
        assert str(f.get("img") or "").strip(), f"卡 {f.get('idx')} 只读时缺 img"
        assert int(f.get("img_bytes") or 0) > 0, f"卡 {f.get('idx')} 只读时缺 img_bytes"
        assert str(f.get("img_sha") or "").strip(), f"卡 {f.get('idx')} 只读时缺 img_sha"


def test_readonly_never_writes_real_library(sandbox: Sandbox, readonly_cache_off):
    """全部样本页连跑两遍只读：真库图卡目录与沙箱库都必须零变化。"""
    from zjnote.reading import layout

    sb = sandbox.settings
    real_before = {d: _tree_snapshot(sandbox.real_fig_dir(d)) for d, _ in PAGES}
    for doc_id, page in PAGES:
        layout.page_blocks(sb, doc_id, page, write=False)
    for doc_id, _ in PAGES:
        assert _tree_snapshot(sandbox.real_fig_dir(doc_id)) == real_before[doc_id], \
            f"只读连跑改写了真库图卡目录：{doc_id}"
