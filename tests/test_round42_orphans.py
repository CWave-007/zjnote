"""第四十二轮回归：孤儿目录体检 + 设置写入的**逐层合并**（D24/D27/D29）。

两条都是"静默数据损坏"类问题：
- 孤儿目录：磁盘有 paper.pdf、库里没有行 ⇒ W44 红，用户"磁盘有、界面无"；
- 设置浅合并：保存一次设置页，就把表单没渲染的同级键删掉（`routes.ask.max_tokens`、
  `translate.doc_terms`），而**经 API 读回来的值是默认值**，所以看不出丢过。
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest


@pytest.fixture()
def lib(tmp_path, monkeypatch):
    """最小库：一个合法 PDF + 一个孤儿目录。"""
    root = tmp_path / "lib"
    (root / "papers" / "unclassified" / "orphan").mkdir(parents=True)
    (root / "data").mkdir(parents=True)
    # `repair.orphans()` 只看"有没有文件、多大"，不解析内容 ⇒ 不需要真 PDF 夹具
    # （`register_orphans` 的**真登记**路径才需要可解析 PDF，这里只验 dry-run 计划）。
    (root / "papers" / "unclassified" / "orphan" / "paper.pdf").write_bytes(
        b"%PDF-1.4\n" + b"0" * 512)
    (root / "papers" / "unclassified" / "orphan" / "meta.json").write_text(
        json.dumps({"id": "orphan", "title": "Orphan probe", "arxiv": ""}), encoding="utf-8")
    (root / "zjnote.json").write_text("{}", encoding="utf-8")
    monkeypatch.setenv("ZJNOTE_HOME", str(root))
    monkeypatch.delenv("ZJNOTE_DATA_DIR", raising=False)
    from zjnote.config import load_settings
    s = load_settings(root=root, ignore_env=True)
    from zjnote.core import store
    conn = store.connect(s)
    store.migrate(s, conn)          # 建表（最小库也要有 documents 表才谈得上"库里有行"）
    conn.commit()
    conn.close()
    return s


def test_orphans_finds_dir_with_pdf_but_no_row(lib):
    from zjnote.ingest import repair
    rep = repair.orphans(lib)
    ids = [x["doc_id"] for x in rep["items"]]
    assert "unclassified/orphan" in ids, rep
    item = next(x for x in rep["items"] if x["doc_id"] == "unclassified/orphan")
    assert item["bytes"] > 0 and not item["duplicate_of"]


def test_register_orphans_dry_run_does_not_touch_library(lib):
    from zjnote.ingest import repair
    before = repair.orphans(lib)["count"]
    plan = repair.register_orphans(lib, dry_run=True)
    assert plan["dry_run"] is True
    assert "unclassified/orphan" in plan["to_register"]
    assert repair.orphans(lib)["count"] == before, "dry-run 不许改库"


def test_settings_merge_preserves_sibling_keys():
    """`PUT /settings` 的合并语义：表单没渲染的同级键必须保留（D29）。

    直接测模块级 `_merge_section()` —— 不用 TestClient，避免 `settings_store` 的路径
    解析把请求写到真库配置上（那正是本轮另一条教训）。
    """
    from zjnote.api.app import _merge_section
    cfg = {"routes": {"ask": {"profile": "p", "model": "m", "thinking": "low",
                              "max_tokens": 3000}},
           "translate": {"skip_refs": True, "doc_terms": True}}
    out = _merge_section(cfg["routes"], {"ask": {"profile": "p", "model": "m",
                                                "thinking": "high"}})
    assert out["ask"]["max_tokens"] == 3000, "同级键被浅合并吃掉了"
    assert out["ask"]["thinking"] == "high", "提交的键必须生效"
    out2 = _merge_section(cfg["translate"], {"skip_refs": False})
    assert out2["doc_terms"] is True, "translate 段的 doc_terms 被吃掉了"
    assert out2["skip_refs"] is False
