"""第四十三轮回归：`zjnote survey repair-md` 必须**正文与清单一起补**（D32）。

第四十二轮末次门禁就是在这里红的：
`repair_missing_markdown()` 只重建 `.md`，`survey_runs` 的 `.json` 侧车仍是缺失状态，
而 `qa tasks` 的 W56 判据是 `path.with_suffix(".json").is_file()` ⇒ 综述版本"正文能看、
门禁判红"。用户的原话是"这种半成品尾巴不要留下"，所以这条测试直钉三件事：

1. md 缺、json 缺 ⇒ 两个都补（json 字段全部来自数据库行，标 `backfilled`）；
2. md 在、json 缺（更隐蔽的那种）⇒ 只补 json，且**不动**已有正文；
3. 再跑一次**什么都不写**（幂等），`--dry-run` 不落盘。

全部在 `tmp_path` 里造最小库，绝不碰真库（第四十二轮 D31 的教训：破坏性/写操作只在副本）。
"""
from __future__ import annotations

import json
import sqlite3

import pytest


@pytest.fixture()
def lib(tmp_path, monkeypatch):
    """最小库：一条 `survey_runs` 行 + 可选择性地预置 md/json 文件。"""
    root = tmp_path / "lib"
    (root / "data").mkdir(parents=True)
    (root / "notes" / "surveys" / "history" / "demo").mkdir(parents=True)
    (root / "zjnote.json").write_text("{}", encoding="utf-8")
    monkeypatch.setenv("ZJNOTE_HOME", str(root))
    monkeypatch.delenv("ZJNOTE_DATA_DIR", raising=False)
    from zjnote.config import load_settings
    s = load_settings(root=root, ignore_env=True)
    from zjnote.core import store
    conn = store.connect(s)
    store.migrate(s, conn)
    sections = {"intro": "引言正文", "body": "主体正文"}
    md = root / "notes" / "surveys" / "history" / "demo" / "v001-20260101T000000-flash.md"
    conn.execute(
        "INSERT INTO survey_runs(run_id, slug, seq, mode, profile, model, prompt_version,"
        " spec_hash, input_fingerprint, status, chosen, pinned, parent_run, sections_json,"
        " metrics_json, problems_json, tokens_in, tokens_out, cost_usd, path, created_at,"
        " doc_ids_json, paper_keys_json)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,1,0,?,?,?,?,?,?,?,?,?,?,?)",
        ("demo#v001", "demo", 1, "full", "deepseek-official", "deepseek-flash", "2026-11-04.1",
         "hash-spec", "hash-input", "ok", None,
         json.dumps(sections, ensure_ascii=False), json.dumps({"words": 8}), "[]",
         10, 20, 0.0, str(md), "2026-01-01T00:00:00", json.dumps(["d1"]), json.dumps(["k1"])))
    conn.commit()
    conn.close()
    return {"settings": s, "md": md, "sections": sections, "root": root}


def _sidecar(md):
    return md.with_suffix(".json")


def test_repair_rebuilds_markdown_and_manifest(lib):
    """md + json 都缺 ⇒ 一次调用两个都补回来，且 json 字段来自数据库行。"""
    from zjnote.survey import runs as R

    assert not lib["md"].exists() and not _sidecar(lib["md"]).exists()
    rep = R.repair_missing_markdown(lib["settings"])

    assert [x["run_id"] for x in rep["rebuilt"]] == ["demo#v001"]
    assert [x["run_id"] for x in rep["manifests"]] == ["demo#v001"]
    assert lib["md"].is_file() and _sidecar(lib["md"]).is_file()

    man = json.loads(_sidecar(lib["md"]).read_text(encoding="utf-8"))
    assert man["run_id"] == "demo#v001" and man["seq"] == 1
    assert man["backfilled"] is True and man["manifest_schema"] == 1
    assert man["sections"] == lib["sections"]          # 正文分节来自 DB，不是猜的
    assert man["paper_keys"] == ["k1"] and man["doc_ids"] == ["d1"]
    assert man["info"] is None and man["allowed"] is None   # 库里没有 → null，不编造
    assert rep["errors"] == []


def test_repair_fills_manifest_when_markdown_exists(lib):
    """md 在、json 缺（更隐蔽）⇒ 补清单，且**不动**已有正文（逐字节）。"""
    from zjnote.survey import runs as R

    lib["md"].parent.mkdir(parents=True, exist_ok=True)
    lib["md"].write_text("---\nid: survey-demo\ntitle: 演示综述\n---\n\n已有正文\n", encoding="utf-8")
    before = lib["md"].read_bytes()

    rep = R.repair_missing_markdown(lib["settings"])

    assert rep["rebuilt"] == []                       # 正文没动
    assert [x["run_id"] for x in rep["manifests"]] == ["demo#v001"]
    assert lib["md"].read_bytes() == before
    man = json.loads(_sidecar(lib["md"]).read_text(encoding="utf-8"))
    assert man["title"] == "演示综述"                 # 从 frontmatter 取回，不是留空


def test_repair_is_idempotent_and_dry_run_writes_nothing(lib):
    """再跑一次不写任何东西；`--dry-run` 只列计划。"""
    from zjnote.survey import runs as R

    plan = R.repair_missing_markdown(lib["settings"], dry_run=True)
    assert plan["to_rebuild"] == ["demo#v001"]
    assert not lib["md"].exists() and not _sidecar(lib["md"]).exists()

    R.repair_missing_markdown(lib["settings"])
    again = R.repair_missing_markdown(lib["settings"])
    assert again["rebuilt"] == [] and again["manifests"] == []
    assert again["to_rebuild"] == [] and again["errors"] == []


def test_repair_skips_tombstones(lib):
    """`status` 是 missing/pruned 的版本按设计没有文件，不能被"修"出来。"""
    from zjnote.survey import runs as R
    from zjnote.core import store

    conn = store.connect(lib["settings"])
    conn.execute("UPDATE survey_runs SET status='missing' WHERE run_id='demo#v001'")
    conn.commit()
    conn.close()

    rep = R.repair_missing_markdown(lib["settings"])
    assert rep["rebuilt"] == [] and rep["manifests"] == []
    assert not lib["md"].exists() and not _sidecar(lib["md"]).exists()
