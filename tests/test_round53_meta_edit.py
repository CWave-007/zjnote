"""第五十三轮 / B2-04：元数据编辑 API（PATCH /api/v1/paper/meta）+ 列表/详情字段 + UI 静态接线。

钉住 task-58 的验收清单（全部离线、tmp 库，绝不碰用户真库）：

1. **白名单面**：12 个可编辑字段全部可写；未知键（含嵌套 `fields` 里的未知键、重复字段）
   → 400，且不写任何数据；
2. **校验**：空标题、非字符串标题、非法 `doc_type`/`meta_status`、年份越界/非整数、
   `authors` 类型错、没有可编辑字段 → 400；
3. **原子写 + 未编辑字段逐字节不变**：`meta.json` 走 tmp+replace，沿用原缩进/末尾换行；
   只改一行的测试逐行比对，改动的行必须只包含被编辑字段；
4. **审计落盘**：`data/audit/meta-edit-*.jsonl` 有谁/何时/before/after/changes；失败也留痕；
5. **只读拒绝**：`create_app(readonly=True)` 与 `_writes.readonly()` 区间 → 403，零写入、零审计；
6. **dry-run**：只回 before/after，零字节写、零审计；
7. **派生即时刷新**：DB `documents` 行 / meta 检索块 / `cite.render_one()` / `ref.bib` /
   `/api/v1/papers` 列表全部立刻看到新值；
8. **页覆盖不被冲掉**：B2-06 的 `pages_total/pages_indexed/partial_pages` 在编辑后保持原值
   （`INSERT OR REPLACE` 会丢列，编辑通道必须还原）；
9. **并发不丢字段**：两次 PATCH 并发（读写串行）后两个字段都在，审计 ≥2 行；
10. **列表/详情只增字段**：`doc_type/meta_status/publisher/...` + `doc_type`/`meta_status`
    筛选（"待补"）可用；unknown 保底仍可检索、引用仍是 `@misc`。
"""
from __future__ import annotations

import json
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from zjnote.core import cite      # noqa: E402
from zjnote.core import store     # noqa: E402
from zjnote.rag import index as idx  # noqa: E402

DOMAIN = "test.metaedit"
FIELDS = ("title", "authors", "year", "venue", "doi", "arxiv",
          "doc_type", "meta_status", "publisher", "isbn", "degree", "advisor")


# ---------------------------------------------------------------------------
# 夹具：tmp 库 + 文档行（生产口径：meta.json indent=1 + 末尾换行）
# ---------------------------------------------------------------------------

@pytest.fixture()
def lib(tmp_path, monkeypatch):
    """最小 tmp 库（不依赖 conftest 的 PAPERS，样本字段自控）。"""
    root = tmp_path / "lib"
    (root / "papers").mkdir(parents=True, exist_ok=True)
    (root / "zjnote.json").write_text("{}", encoding="utf-8")
    monkeypatch.setenv("ZJNOTE_HOME", str(root))
    monkeypatch.setenv("ZJNOTE_DATA_DIR", str(root / "data"))
    from zjnote.config import load_settings
    s = load_settings(root)
    conn = store.connect(s)
    store.migrate(s, conn)
    conn.close()
    cite._CACHE.clear()
    yield s
    cite._CACHE.clear()


def _put(s, pid: str, meta: dict, *, note: str = "", ref_bib: str = "") -> str:
    d = s.papers_dir / DOMAIN / pid
    d.mkdir(parents=True, exist_ok=True)
    m = {"id": pid, "domain": DOMAIN}
    m.update(meta)
    (d / "meta.json").write_text(json.dumps(m, ensure_ascii=False, indent=1) + "\n",
                                 encoding="utf-8")
    if note:
        (d / "note.md").write_text(note, encoding="utf-8")
    if ref_bib:
        (d / "ref.bib").write_text(ref_bib, encoding="utf-8")
    did = f"{DOMAIN}/{pid}"
    idx.index_document(s, did, with_pdf=False)
    return did


def _client(s, *, readonly: bool = False):
    from fastapi.testclient import TestClient
    from zjnote.api.app import create_app
    return TestClient(create_app(s, readonly=readonly))


def _meta(s, pid: str) -> dict:
    return json.loads((s.papers_dir / DOMAIN / pid / "meta.json").read_text(encoding="utf-8"))


def _row(s, did: str) -> dict:
    conn = store.connect(s)
    try:
        r = conn.execute("SELECT * FROM documents WHERE doc_id=?", (did,)).fetchone()
        return dict(r) if r else {}
    finally:
        conn.close()


def _audit_files(s) -> list[Path]:
    d = Path(s.data_dir) / "audit"
    return sorted(d.glob("meta-edit-*.jsonl")) if d.is_dir() else []


def _audit_lines(s) -> list[dict]:
    out = []
    for f in _audit_files(s):
        out += [json.loads(x) for x in f.read_text(encoding="utf-8").splitlines() if x.strip()]
    return out


BASE = {"title": "Co-Packaged Optics Engine", "authors": ["Wei Chen", "Li Zhang"],
        "year": 2024, "venue": "OFC 2024", "doi": "10.1364/OFC.2024.M1A.1",
        "bibkey": "chen2024cpo", "status": "read", "tags": ["cpo"], "added": "2026-10-20"}


# ---------------------------------------------------------------------------
# ① 白名单全字段 + ② 未知键拒绝
# ---------------------------------------------------------------------------

def test_patch_all_whitelisted_fields(lib):
    did = _put(lib, "p1", BASE)
    c = _client(lib)
    payload = {"doc_id": did, "title": "Co-Packaged Optics Engine v2",
               "authors": "Wei Chen; Li Zhang; Hao Wang", "year": 2025,
               "venue": "JLT", "doi": "10.1109/JLT.2025.1", "arxiv": "2501.00002",
               "doc_type": "thesis", "meta_status": "pending", "publisher": "某大学出版社",
               "isbn": "978-7-100-00000-0", "degree": "博士", "advisor": "张伟"}
    r = c.patch("/api/v1/paper/meta", json=payload)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is True and body["dry_run"] is False
    assert set(body["changed"]) == set(FIELDS)
    assert body["before"]["title"] == "Co-Packaged Optics Engine"
    assert body["after"]["title"] == "Co-Packaged Optics Engine v2"
    m = _meta(lib, "p1")
    assert m["title"] == "Co-Packaged Optics Engine v2"
    assert m["authors"] == ["Wei Chen", "Li Zhang", "Hao Wang"]      # 字符串形态被拆成数组
    assert m["year"] == 2025 and m["doc_type"] == "thesis"
    assert m["meta_status"] == "pending" and m["advisor"] == "张伟"
    # 未编辑的用户字段一个都不能少（只 set 不删）
    assert m["status"] == "read" and m["tags"] == ["cpo"] and m["bibkey"] == "chen2024cpo"
    # DB 行同步（列表/检索看到的同一份真源）
    row = _row(lib, did)
    assert row["title"] == "Co-Packaged Optics Engine v2"
    assert json.loads(row["authors_json"]) == ["Wei Chen", "Li Zhang", "Hao Wang"]
    assert row["doc_type"] == "thesis" and row["meta_status"] == "pending"
    assert json.loads(row["meta_json"])["advisor"] == "张伟"


def test_unknown_keys_rejected_400(lib):
    did = _put(lib, "p1", BASE)
    c = _client(lib)
    before = (lib.papers_dir / DOMAIN / "p1" / "meta.json").read_bytes()
    cases = [
        {"doc_id": did, "status": "read"},                       # 只读/用户字段不可写
        {"doc_id": did, "fields": {"nope": 1}},                  # 嵌套未知键
        {"doc_id": did, "title": "X", "fields": {"title": "Y"}},  # 顶层+fields 重复
        {"doc_id": did, "pdf_path": "/tmp/x"},                   # 派生列不可写
    ]
    for payload in cases:
        r = c.patch("/api/v1/paper/meta", json=payload)
        assert r.status_code == 400, (payload, r.text)
        assert "error" in r.json()
    assert (lib.papers_dir / DOMAIN / "p1" / "meta.json").read_bytes() == before
    assert _audit_files(lib) == []


# ---------------------------------------------------------------------------
# ② 校验
# ---------------------------------------------------------------------------

def test_validation_errors(lib):
    did = _put(lib, "p1", BASE)
    c = _client(lib)
    bad = [
        {"doc_id": did, "title": "   "},            # 空标题
        {"doc_id": did, "title": 123},              # 非字符串
        {"doc_id": did, "doc_type": "journal"},     # 枚举外
        {"doc_id": did, "meta_status": "ok"},       # 枚举外
        {"doc_id": did, "year": 1200},              # 越界（<1800）
        {"doc_id": did, "year": 2999},              # 越界（>2100）
        {"doc_id": did, "year": "abc"},             # 非整数
        {"doc_id": did, "authors": {"a": 1}},       # 类型错
        {"doc_id": did, "fields": {"authors": [["nested"]]}},   # 元素类型错
        {"doc_id": did},                            # 没有可编辑字段
        {"title": "缺 doc_id"},
    ]
    for payload in bad:
        r = c.patch("/api/v1/paper/meta", json=payload)
        assert r.status_code == 400, (payload, r.status_code, r.text)
    assert _meta(lib, "p1")["title"] == BASE["title"]
    assert _audit_files(lib) == []
    # 合法边界：年份 1800/2100 都能写
    for y in (1800, 2100):
        r = c.patch("/api/v1/paper/meta", json={"doc_id": did, "year": y})
        assert r.status_code == 200, r.text


def test_missing_doc_404(lib):
    c = _client(lib)
    r = c.patch("/api/v1/paper/meta", json={"doc_id": f"{DOMAIN}/nope", "title": "x"})
    assert r.status_code == 404


# ---------------------------------------------------------------------------
# ③ 原子写 / 未编辑字段逐字节不变 / ⑤ 审计
# ---------------------------------------------------------------------------

def test_untouched_fields_byte_identical(lib):
    did = _put(lib, "p1", BASE, note="## TL;DR\n笔记正文\n")
    c = _client(lib)
    mp = lib.papers_dir / DOMAIN / "p1" / "meta.json"
    before = mp.read_text(encoding="utf-8")
    r = c.patch("/api/v1/paper/meta", json={"doc_id": did, "title": "Renamed Engine"})
    assert r.status_code == 200, r.text
    after = mp.read_text(encoding="utf-8")
    b_lines, a_lines = before.splitlines(), after.splitlines()
    gone = [ln for ln in b_lines if ln not in a_lines]
    new = [ln for ln in a_lines if ln not in b_lines]
    # 只允许 title 那一行变；缩进（indent=1）与末尾换行必须沿用
    assert all("title" in ln for ln in gone), f"被改的不止 title：{gone}"
    assert all("title" in ln for ln in new), f"新增行不止 title：{new}"
    assert before.endswith("\n") and after.endswith("\n")
    assert len(b_lines) == len(a_lines)
    assert ' "title": "Renamed Engine",' in a_lines


def test_audit_lands_with_before_after(lib):
    did = _put(lib, "p1", BASE)
    c = _client(lib)
    r = c.patch("/api/v1/paper/meta", json={"doc_id": did, "year": 2023})
    assert r.status_code == 200, r.text
    body = r.json()
    files = _audit_files(lib)
    assert len(files) == 1, f"审计文件应落盘：{files}"
    assert str(files[0]).endswith(".jsonl")
    rec = json.loads(files[0].read_text(encoding="utf-8").splitlines()[0])
    assert rec["doc_id"] == did
    assert rec["before"]["year"] == 2024 and rec["after"]["year"] == 2023
    assert rec["changes"] == ["year"]
    assert rec["at"] and "actor" in rec and "client" in rec
    assert body["audit"] == str(files[0])


# ---------------------------------------------------------------------------
# ④ dry-run / 只读拒绝
# ---------------------------------------------------------------------------

def test_dry_run_zero_write(lib):
    did = _put(lib, "p1", BASE)
    c = _client(lib)
    mp = lib.papers_dir / DOMAIN / "p1" / "meta.json"
    before = mp.read_bytes()
    row_before = _row(lib, did)
    r = c.patch("/api/v1/paper/meta", json={"doc_id": did, "title": "Dry Run Title",
                                            "dry_run": True})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["dry_run"] is True
    assert body["changed"] == ["title"]
    assert body["after"]["title"] == "Dry Run Title"
    assert body["audit"] == ""
    assert mp.read_bytes() == before
    assert _row(lib, did) == row_before
    assert _audit_files(lib) == []


def test_readonly_app_rejects_403(lib):
    did = _put(lib, "p1", BASE)
    mp = lib.papers_dir / DOMAIN / "p1" / "meta.json"
    before = mp.read_bytes()
    row_before = _row(lib, did)
    c = _client(lib, readonly=True)
    r = c.patch("/api/v1/paper/meta", json={"doc_id": did, "title": "Nope"})
    assert r.status_code == 403, r.text
    assert "只读" in r.json()["error"]
    assert mp.read_bytes() == before
    assert _row(lib, did) == row_before
    assert _audit_files(lib) == []


# ---------------------------------------------------------------------------
# ⑦ 派生即时刷新 / ⑧ 页覆盖保留
# ---------------------------------------------------------------------------

def test_derived_refresh_immediate(lib):
    did = _put(lib, "p1", BASE, note="## TL;DR\n旧笔记\n",
               ref_bib="@article{chen2024cpo,\n  title = {Co-Packaged Optics Engine}\n}\n")
    c = _client(lib)
    old_cite = c.get("/api/v1/doc/citations", params={"doc_id": did, "style": "gbt7714"}).json()
    assert "Co-Packaged Optics Engine" in old_cite["citations"]["gbt7714"]
    r = c.patch("/api/v1/paper/meta",
                json={"doc_id": did, "title": "Optical Engine Rebuilt",
                      "authors": ["Wei Chen", "Li Zhang", "Hao Wang"]})
    assert r.status_code == 200, r.text
    body = r.json()
    # ① 列表立刻看到新标题
    items = c.get("/api/v1/papers").json()["items"]
    hit = [x for x in items if x["doc_id"] == did]
    assert hit and hit[0]["title"] == "Optical Engine Rebuilt"
    # ② DB 行
    row = _row(lib, did)
    assert row["title"] == "Optical Engine Rebuilt"
    # ③ meta 检索块：新标题在、旧标题不在（source_type='meta'）
    conn = store.connect(lib)
    try:
        texts = [x["text"] for x in conn.execute(
            "SELECT text FROM chunks WHERE doc_id=? AND source_type='meta'", (did,))]
    finally:
        conn.close()
    joined = "\n".join(texts)
    assert "Optical Engine Rebuilt" in joined
    assert "Co-Packaged Optics Engine" not in joined
    # ④ 引用（且引用缓存必须被清掉，否则还是旧标题）
    cite_now = c.get("/api/v1/doc/citations", params={"doc_id": did, "style": "gbt7714"}).json()
    assert "Optical Engine Rebuilt" in cite_now["citations"]["gbt7714"]
    assert "Wang H" in cite_now["citations"]["gbt7714"]      # GB/T 作者=姓+首字母
    # ⑤ ref.bib 已被原子重写（存在才重写，内容取新真源）
    bib = (lib.papers_dir / DOMAIN / "p1" / "ref.bib").read_text(encoding="utf-8")
    assert "Optical Engine Rebuilt" in bib and "Wang, H" in bib
    assert body["refreshed"]["ref_bib"] is True
    assert body["refreshed"]["meta_chunks"] >= 1


def test_page_coverage_not_wiped(lib):
    did = _put(lib, "p1", BASE)
    from zjnote.rag import index as _idx
    conn = store.connect(lib)
    try:
        _idx.write_page_coverage(conn, did, {"pages_total": 88, "pages_indexed": 88,
                                             "partial_pages": []})
        conn.commit()
    finally:
        conn.close()
    c = _client(lib)
    r = c.patch("/api/v1/paper/meta", json={"doc_id": did, "title": "Renamed"})
    assert r.status_code == 200, r.text
    assert r.json()["refreshed"]["page_coverage_preserved"] is True
    row = _row(lib, did)
    assert row["pages_total"] == 88 and row["pages_indexed"] == 88
    assert json.loads(row["partial_pages"] or "[]") == []


# ---------------------------------------------------------------------------
# ⑨ 并发：两次 PATCH 不丢字段（last-write-wins 可接受，但要审计）
# ---------------------------------------------------------------------------

def test_two_patches_no_lost_fields(lib):
    did = _put(lib, "p1", BASE)
    bar = threading.Barrier(2)
    errs: list[Exception] = []
    c1, c2 = _client(lib), _client(lib)      # client 在主线创建（别让两个线程同时跑启动段）

    def _go(c, payload: dict):
        try:
            bar.wait(timeout=10)
            r = c.patch("/api/v1/paper/meta", json=payload)
            assert r.status_code == 200, r.text
        except Exception as e:                                   # noqa: BLE001
            errs.append(e)

    t1 = threading.Thread(target=_go, args=(c1, {"doc_id": did, "title": "Thread Title"}))
    t2 = threading.Thread(target=_go, args=(c2, {"doc_id": did, "venue": "Thread Venue"}))
    t1.start(); t2.start(); t1.join(30); t2.join(30)
    assert not errs, errs
    m = _meta(lib, "p1")
    assert m["title"] == "Thread Title"
    assert m["venue"] == "Thread Venue"          # 后写者不能把先写者的字段吞掉
    lines = _audit_lines(lib)
    assert len(lines) >= 2, f"两次 PATCH 应各留一行审计：{lines}"
    assert {x["doc_id"] for x in lines} == {did}


# ---------------------------------------------------------------------------
# ⑩ 列表/详情只增字段 + 筛选；unknown 保底
# ---------------------------------------------------------------------------

def _seed_types(lib):
    ids = {}
    ids["paper"] = _put(lib, "paper01", {"title": "A Paper On Optics", "authors": ["A B"],
                                         "year": 2024, "venue": "OFC", "bibkey": "ab2024",
                                         "doc_type": "paper", "meta_status": "confirmed"})
    ids["thesis"] = _put(lib, "thesis01", {"title": "硅基调制器研究", "authors": ["李明"],
                                           "year": 2022, "school": "东南大学",
                                           "degree": "硕士", "advisor": "张伟",
                                           "bibkey": "liming2022",
                                           "doc_type": "thesis", "meta_status": "confirmed"})
    ids["book"] = _put(lib, "book01", {"title": "Silicon Photonics Design",
                                       "authors": ["Lukas Chrostowski"], "year": 2015,
                                       "publisher": "Cambridge University Press",
                                       "isbn": "978-1-107-08045-2", "bibkey": "chro2015",
                                       "doc_type": "book", "meta_status": "confirmed"})
    ids["report"] = _put(lib, "report01", {"title": "Optical Interconnect Report 2025",
                                           "authors": ["Zhejiang Lab"], "year": 2025,
                                           "publisher": "Zhejiang Lab", "bibkey": "zj2025",
                                           "doc_type": "report", "meta_status": "confirmed"})
    ids["unknown"] = _put(lib, "unknown01", {"title": "zeolite specimen scan notes",
                                             "authors": [], "year": None,
                                             "bibkey": "unk2026", "doc_type": "unknown",
                                             "meta_status": "pending"})
    return ids


def test_list_detail_fields_and_filters(lib):
    ids = _seed_types(lib)
    c = _client(lib)
    items = {x["doc_id"]: x for x in c.get("/api/v1/papers").json()["items"]}
    assert len(items) == len(ids)
    assert items[ids["paper"]]["doc_type"] == "paper"
    assert items[ids["thesis"]]["degree"] == "硕士"
    assert items[ids["thesis"]]["advisor"] == "张伟"
    assert items[ids["book"]]["publisher"] == "Cambridge University Press"
    assert items[ids["book"]]["isbn"] == "978-1-107-08045-2"
    # 待补筛选（meta_status=pending）
    r = c.get("/api/v1/papers", params={"meta_status": "pending"})
    pend = r.json()["items"]
    assert [x["doc_id"] for x in pend] == [ids["unknown"]]
    # 类型筛选
    r = c.get("/api/v1/papers", params={"doc_type": "thesis"})
    assert [x["doc_id"] for x in r.json()["items"]] == [ids["thesis"]]
    r = c.get("/api/v1/papers", params={"doc_type": "unknown"})
    assert ids["unknown"] in [x["doc_id"] for x in r.json()["items"]]
    # 详情：只增字段 + 可编辑面描述
    d = c.get("/api/v1/paper", params={"doc_id": ids["thesis"]}).json()
    assert d["doc_type"] == "thesis" and d["meta_status"] == "confirmed"
    assert d["degree"] == "硕士" and d["advisor"] == "张伟"
    assert set(d["meta_edit"]["fields"]) == set(FIELDS)
    assert "paper" in d["meta_edit"]["doc_types"] and "pending" in d["meta_edit"]["meta_statuses"]
    # unknown 保底：引用仍是 @misc、不含被禁兜底串
    cite.render_one(lib, ids["unknown"], "bibtex")   # 预热
    bib = cite.render_one(lib, ids["unknown"], "bibtex")
    assert bib.startswith("@misc")
    assert "arXiv preprint" not in bib


def test_edit_then_filters_consistent(lib):
    ids = _seed_types(lib)
    c = _client(lib)
    r = c.patch("/api/v1/paper/meta", json={"doc_id": ids["unknown"], "meta_status": "confirmed",
                                            "title": "zeolite specimen scan notes (fixed)"})
    assert r.status_code == 200, r.text
    assert c.get("/api/v1/papers", params={"meta_status": "pending"}).json()["total"] == 0
    # 详情立刻一致
    d = c.get("/api/v1/paper", params={"doc_id": ids["unknown"]}).json()
    assert d["meta_status"] == "confirmed"
    assert d["meta"]["title"] == "zeolite specimen scan notes (fixed)"


# ---------------------------------------------------------------------------
# UI 静态接线（最小断言；完整结构门见 `zjnote qa web`）
# ---------------------------------------------------------------------------

def test_ui_wiring_static(tmp_path, monkeypatch):
    web = Path(__file__).resolve().parents[1] / "web"
    js = (web / "js" / "papers.js").read_text(encoding="utf-8")
    api_js = (web / "js" / "api.js").read_text(encoding="utf-8")
    html = (web / "index.html").read_text(encoding="utf-8")
    # 表单（基础/出版/学位 三组）与保存按钮
    for token in ("d-meta-box", "d-meta-form", "d-m-save", "d-m-title", "d-m-authors",
                  "d-m-doctype", "d-m-metastatus", "d-m-publisher", "d-m-isbn",
                  "d-m-degree", "d-m-advisor"):
        assert f'"{token}"' in js, f"详情表单缺 {token}"
    # 卡片/详情入口 + 类型/待补徽标 + 待补筛选
    assert 'data-act="meta"' in js and "编辑元数据" in js
    assert "DOC_TYPE_LABEL" in js and "pendingBadge" in js
    assert 'id="p-pending"' in html and 'id="p-doctype"' in html
    # API 客户端：PATCH 端点存在且传 doc_type/meta_status
    assert "paperMetaEdit" in api_js and '"/paper/meta"' in api_js
    assert "doc_type=" in api_js and "meta_status=" in api_js
    # 前端引用的 PATCH 路径必须是 OpenAPI 里真的存在的端点（tmp 库 + readonly，不碰真库）
    root = tmp_path / "lib"
    (root / "papers").mkdir(parents=True, exist_ok=True)
    (root / "zjnote.json").write_text("{}", encoding="utf-8")
    monkeypatch.setenv("ZJNOTE_HOME", str(root))
    monkeypatch.setenv("ZJNOTE_DATA_DIR", str(root / "data"))
    from zjnote.api.app import create_app
    from zjnote.config import load_settings
    paths = create_app(load_settings(root), readonly=True).openapi().get("paths") or {}
    assert "/api/v1/paper/meta" in paths
    assert "patch" in {k.lower() for k in paths["/api/v1/paper/meta"]}


def test_list_query_keeps_covering_index_invariant():
    """性能不变量：`/api/v1/papers` 的**全表主查询**必须留在 0016 覆盖索引上。

    真库实测（`.work/r50/evidence/b2-metaedit-real.json`）：把 `doc_type/meta_status` 放进
    全表 SELECT → 3.4 ms 变 195 ms；再叠 `json_extract(meta_json,...)` → ~210 ms
    （`idx_documents_list` 不再覆盖）。B2-04 的字段**只给当前页**补（PK 查找 0.7 ms）。
    这条静态断言防止以后"顺手加字段"把文献池首屏弄慢。
    """
    src = (Path(__file__).resolve().parents[1] / "zjnote" / "api" / "app.py").read_text(
        encoding="utf-8")
    i = src.index('def papers(q: str = ""')
    j = src.index('@app.get("/api/v1/doc/citations")', i)
    body = src[i:j]
    main = body[body.index("SELECT doc_id, domain, paper_id"):]
    main = main[:main.index("fetchall()")]
    assert "meta_json" not in main, "主查询不许读 meta_json（会让覆盖索引失效）"
    assert "json_extract" not in main, "主查询不许对 meta_json 做 json_extract"
    # 当前页补字段必须用 PK 查找（doc_id IN (...)）——不能退化成全表
    assert "WHERE doc_id IN (" in body
