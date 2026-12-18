"""第四十五轮 P2（D-3）：手动跨学科迁移（改分类必须同时搬目录与 doc_id）。

用户报告的原话是"手动分类只能指向库内已有领域"。根因：`set_manual` 只写 `doc_tax`，
**不动目录**，于是选了新学科后文件还留在旧目录、旧领域看起来"什么都没变"。
本测试在隔离库里造一篇论文，手动改到 `ee.machines`，验证：
目录迁移、旧目录消失、`documents`/`doc_tax`/`meta.json` 三处一致、返回值带新 doc_id。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def test_manual_cross_discipline_migration():
    home = Path(tempfile.mkdtemp(prefix="zj_mig_"))
    (home / "papers").mkdir()
    (home / "data").mkdir()
    old = os.environ.get("ZJNOTE_HOME")
    os.environ["ZJNOTE_HOME"] = str(home)
    try:
        from zjnote.config import load_settings
        from zjnote.core import store
        from zjnote.ingest import classify as C

        # ⚠ 必须 `ignore_env=True` + 显式 root：项目里的 `load_settings()` 会
        # `load_dotenv()` 把**真库**的 `ZJNOTE_DATA_DIR` 写进 os.environ，
        # 于是"临时 home + 真 data"混用 —— 这正是本测试第一次跑挂在
        # `moved=False`（源目录不存在）的原因（与 v1.24.0 R23-E 记录的是同一个坑）。
        s = load_settings(home, ignore_env=True)
        store.migrate(s)
        dom, pid = "ml.efficiency", "mig-test-0001"
        d = Path(s.papers_dir) / dom / pid
        d.mkdir(parents=True)
        (d / "paper.pdf").write_bytes(b"%PDF-1.4 fake")
        (d / "meta.json").write_text(json.dumps(
            {"id": pid, "type": "paper", "title": "Migration Test Paper",
             "authors": ["A B"], "domain": dom}, ensure_ascii=False), encoding="utf-8")
        did = f"{dom}/{pid}"
        c = store.connect(s)
        c.execute(
            "INSERT OR REPLACE INTO documents(doc_id,domain,paper_id,title,authors_json,status,"
            "tags_json,added,has_pdf,has_note,meta_json,pdf_path,note_path,updated_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (did, dom, pid, "Migration Test Paper", "[]", "unread", "[]", "2026-11-25", 1, 0,
             "{}", str(d / "paper.pdf"), "", "x"))
        c.commit()
        c.close()

        r = C.set_manual(s, did, topic="ee.machines")
        assert r.get("ok") and r.get("moved") is True, r
        newid = r["doc_id"]
        assert newid == f"ee.machines/{pid}", newid
        newdir = Path(s.papers_dir) / "ee.machines" / pid
        assert newdir.is_dir() and not d.exists()

        c = store.connect(s)
        row = c.execute("SELECT doc_id, domain FROM documents WHERE paper_id=?", (pid,)).fetchone()
        assert tuple(row) == (newid, "ee.machines"), row
        trow = c.execute("SELECT topic, discipline, field, source FROM doc_tax WHERE doc_id=?",
                         (newid,)).fetchone()
        assert tuple(trow) == ("ee.machines", "electrical", "machines", "manual"), trow
        c.close()
        meta = json.loads((newdir / "meta.json").read_text(encoding="utf-8"))
        assert meta.get("domain") == "ee.machines"
        assert (meta.get("tax") or {}).get("topic") == "ee.machines"
    finally:
        if old is None:
            os.environ.pop("ZJNOTE_HOME", None)
        else:
            os.environ["ZJNOTE_HOME"] = old
