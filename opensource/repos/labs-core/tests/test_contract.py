"""labs-core 契约测试：独立安装后必须成立的**行为**契约。

判据（每条都是可判定的）：
  1. 主仓 `zjnote` **不可导入**（证明本仓不靠主仓活着）；
  2. 配置解析：库根/数据目录按 ZJNOTE_HOME 与显式 root 生效，`ensure_dirs()` 真建目录；
  3. 存储：迁移可重复执行（幂等）、表齐全、设置项读写、`stats()` 结构稳定；
  4. 真源文件：原子写、doc_id 规范、note 小节切分、标注 md 往返；
  5. 引用格式化：gbt7714/apa/ieee 三种样式的**黄金字符串**（与主仓 v1.44.28 实测输出逐字一致）；
  6. memo：TTL 缓存命中/失效。

黄金值来源：主仓 zjnote v1.44.28 在同样 fixture 上的实测输出，签入本文件作为回归门。
"""
from __future__ import annotations

import importlib.util
import json
import pathlib
import sys

import pytest

from fixtures import make_settings, make_library, insert_doc, DEMO_META


def test_main_repo_not_importable():
    """本仓必须能脱离主仓工作：zjnote 不在解释器里。"""
    assert importlib.util.find_spec("zjnote") is None, "测试环境里存在主仓 zjnote，独立性验证无效"


def test_version_is_set():
    import labs_core
    assert labs_core.__version__.count(".") == 2


def test_settings_root_and_ensure_dirs(tmp_path):
    from labs_core.config import load_settings
    root = make_library(tmp_path, name="libA")
    s = load_settings(root=root)
    assert pathlib.Path(s.library_root) == root
    assert pathlib.Path(s.data_dir).parent == root
    s.ensure_dirs()
    assert pathlib.Path(s.data_dir).is_dir()


def test_settings_default_root_follows_env(tmp_path, monkeypatch):
    from labs_core.config import load_settings
    root = make_library(tmp_path, name="libB")
    monkeypatch.setenv("ZJNOTE_HOME", str(root))
    s = load_settings()
    assert pathlib.Path(s.library_root) == root


def test_migrate_is_idempotent(tmp_path):
    s, conn = make_settings(tmp_path)
    from labs_core import store
    first = store.applied_versions(conn)
    assert first, "迁移后应有版本记录"
    again = store.migrate(s, conn)
    assert again == [], f"二次迁移不应有新版本，实际 {again}"
    assert store.applied_versions(conn) == first
    for t in ("documents", "chunks", "page_layout"):
        assert store.table_exists(conn, t), t


def test_set_get_setting(tmp_path):
    s, conn = make_settings(tmp_path)
    from labs_core import store
    assert store.get_setting(conn, "nope", "dft") == "dft"
    store.set_setting(conn, "k", {"a": 1})
    assert store.get_setting(conn, "k") == {"a": 1}


def test_stats_shape(tmp_path):
    s, conn = make_settings(tmp_path)
    from labs_core import store
    st = store.stats(conn)
    assert isinstance(st, dict) and st, "stats 不能为空"


def test_atomic_write_and_doc_id(tmp_path):
    from labs_core import files
    root = make_library(tmp_path, name="libC")
    p = root / "notes" / "x.md"
    files.atomic_write(p, "# 标题\n\n正文\n")
    assert p.read_text(encoding="utf-8").endswith("正文\n")
    did = files.doc_id("ml.serving", "demo-paper")
    assert did == "ml.serving/demo-paper"
    assert files.split_doc_id(did) == ("ml.serving", "demo-paper")


def test_note_sections():
    from labs_core import files
    txt = "# 笔记\n\n前言\n\n## 一句话\nA 是 B。\n\n## 方法\n先 X 再 Y。\n"
    secs = files.note_sections(txt)
    assert secs["一句话"] == "A 是 B。"
    assert files.section(txt, ["方法"]) == "先 X 再 Y。"
    assert files.clean_section("a\n\nb") == "a b"


def test_annotations_roundtrip():
    from labs_core import files
    entries = [{"kind": "note", "created_at": "2026-01-02T03:04:05", "content": "第一条笔记",
                "note_id": "n1"},
               {"kind": "excerpt", "created_at": "2026-01-02T03:05:00", "page": 7,
                "quote": "quoted line", "content": "摘录感想", "note_id": "n2"}]
    md = files.render_annotations(entries)
    back = files.parse_annotations(md)
    assert [e["kind"] for e in back] == ["note", "excerpt"]
    assert back[1]["page"] == 7 and "quoted line" in (back[1].get("quote") or "")
    assert "摘录感想" in back[1]["content"]


GOLD = {
    "gbt7714": "Zhang W, Silva A, Mori K. Efficient Serving of Large Language Models with Paged "
               "Attention[J]. Proceedings of the 2024 ACM Symposium on Systems. "
               "doi: 10.1145/1234567.7654321.",
    "apa": "Zhang, Wei, Silva, Ana, Mori, Kenji. Efficient Serving of Large Language Models with "
           "Paged Attention[J]. Proceedings of the 2024 ACM Symposium on Systems. "
           "doi: 10.1145/1234567.7654321.",
    "ieee": 'W. Zhang, A. Silva, and K. Mori, "Efficient Serving of Large Language Models with '
            'Paged Attention," Proceedings of the 2024 ACM Symposium on Systems, 2024, '
            "doi: 10.1145/1234567.7654321.",
}


@pytest.mark.parametrize("style", sorted(GOLD))
def test_cite_golden(tmp_path, style):
    s, conn = make_settings(tmp_path)
    from labs_core import cite
    doc = insert_doc(conn, s)
    assert cite.render_one(s, doc, style=style) == GOLD[style]


def test_cite_render_list(tmp_path):
    s, conn = make_settings(tmp_path)
    from labs_core import cite
    doc = insert_doc(conn, s)
    out = cite.render(s, [doc])
    assert out == [GOLD["gbt7714"]]


def test_name_split():
    from labs_core import cite
    assert cite.split_name("Wei Zhang") == ("Zhang", "Wei")
    assert cite.split_name("张伟") == ("张伟", "")


def test_memo_ttl_and_invalidate():
    from labs_core import memo
    hits = {"n": 0}

    def fn():
        hits["n"] += 1
        return hits["n"]

    memo.invalidate()
    assert memo.get("k1", 60, fn) == 1
    assert memo.get("k1", 60, fn) == 1, "TTL 内必须命中缓存"
    memo.invalidate("k")
    assert memo.get("k1", 60, fn) == 2, "失效后必须重算"
    memo.seed("k2", 42)
    assert memo.peek("k2") == 42


def test_settings_store_roundtrip(tmp_path, monkeypatch):
    root = make_library(tmp_path, name="libD")
    monkeypatch.setenv("ZJNOTE_HOME", str(root))
    from labs_core import settings_store
    settings_store.invalidate()
    cfg = settings_store.read_config()
    assert "providers" in cfg, "默认配置必须带 providers"
    cfg2 = dict(cfg)
    cfg2["_probe"] = {"v": 1}
    settings_store.write_config(cfg2)
    on_disk = json.loads((root / "zjnote.json").read_text(encoding="utf-8"))
    assert on_disk["_probe"] == {"v": 1}
    settings_store.invalidate()
    assert settings_store.read_config()["_probe"] == {"v": 1}
