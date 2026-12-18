"""第四十八轮 P1-6：用户数据「不可逆操作」防线（数据安全）。

覆盖三件事（对应扫描 C 的 C-03 / C-09 与 F-04/F-07/F-12）：

A. **综述版本批量清理**（`survey/runs.py::cleanup_runs` ← `POST /survey/runs/cleanup`）
   —— 全库最危险的数据入口：旧实现一次 POST 就按 keep=5 删掉其余全部历史版本，
   无 confirm / 无 dry-run / 无审计、被删版本不留副本。本文件锁死：
     · dry_run 只回影响清单，文件与 DB **零变化**；
     · 缺 confirm → 拒绝（HTTP 400）并回同一份清单；
     · 真删**先写审计再删**（`data/audit/survey_deletions.jsonl`），审计写不进去就中止；
     · 审计字段（时间/run_id/路径/大小/pin/current/调用来源）齐全。

B. **`translate=false` / 只识别 / 只读路径不得覆盖已译 sidecar**（扫描 C-09：旧防护只有
   图内文字一个闭包）。矩阵逐条走一遍，断言 sidecar **字节不变**：
     · 图内文字：缓存命中、force 重算、readonly(persist=False)、直接写函数；
     · 正文译文：只读区间、LLM 全失败（旧实现会把整页中文冲成空）；
     · 只读读路径（`load_overrides` / `GET /doc/translation`）。

C. **删除 / 迁移失败即全撤**（F-04：旧实现只回滚目录不回滚 DB）：
   `move_paper` 的 DB 失败、后置校验失败两条路径都断言 **文件 + meta 字节 + DB 双向一致**；
   文献删除的 impact / dry_run 断言零副作用。

全部用例都在 tmp 库（conftest 的 `library`/`settings` fixture，`ZJNOTE_HOME` 指向 tmp）里跑，
**不碰用户真库**；审计日志同样落在 tmp 库的 `data/audit/` 下。
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from zjnote.core import store                      # noqa: E402
from zjnote.ingest import relocate as rel          # noqa: E402
from zjnote.ingest import remove as remove_mod     # noqa: E402
from zjnote.reading import _writes                 # noqa: E402
from zjnote.reading import figures as figures      # noqa: E402
from zjnote.reading import layout as layout_mod    # noqa: E402
from zjnote.reading import translate as translate  # noqa: E402
from zjnote.survey import runs as runs             # noqa: E402

DOC = "optical-interconnect/2024-chen-cpo-engine"


# ---------------------------------------------------------------------------
# 公共工具
# ---------------------------------------------------------------------------

def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _tree(root: Path) -> dict[str, tuple[int, int, str]]:
    """目录指纹：相对路径 → (size, mtime_ns, sha256)。用来断言"零变化"。"""
    out: dict[str, tuple[int, int, str]] = {}
    for p in sorted(root.rglob("*")):
        if p.is_file():
            st = p.stat()
            out[str(p.relative_to(root))] = (st.st_size, st.st_mtime_ns, _sha(p))
    return out


def _audit_lines(settings) -> list[dict]:
    p = runs.audit_log_path(settings)
    if not p.is_file():
        return []
    return [json.loads(ln) for ln in p.read_text(encoding="utf-8").splitlines() if ln.strip()]


def _mk_run(settings, slug: str, seq: int, *, chosen: bool = False,
            pinned: bool = False, mode: str = "full") -> str:
    """造一个版本行 + 真实 md 文件（与 test_round21 同口径；不经过 `save()` 的 prune）。"""
    rid = f"{slug}-v{seq:03d}"
    d = runs._dir(settings, slug)
    p = d / f"{rid}.md"
    p.write_text(f"# v{seq}\n\n内容 {seq}\n", encoding="utf-8")
    (d / f"{rid}.json").write_text(json.dumps({"run_id": rid, "seq": seq},
                                              ensure_ascii=False), encoding="utf-8")
    conn = store.connect(settings)
    try:
        conn.execute(
            "INSERT INTO survey_runs(run_id, slug, seq, path, mode, created_at, metrics_json,"
            " chosen, pinned, status) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (rid, slug, seq, str(p), mode, f"2026-11-05T09:{seq:02d}:00",
             json.dumps({"score": 50 + seq}), 1 if chosen else 0, 1 if pinned else 0, "ok"))
        conn.commit()
    finally:
        conn.close()
    runs._forget_run_files()
    return rid


@pytest.fixture()
def gslug(settings) -> str:
    """独立的合成切片（绝不与别的测试共用 slug）。"""
    slug = "qa--p16"
    conn = store.connect(settings)
    try:
        conn.execute("INSERT OR REPLACE INTO survey_slices(slug, kind, domain, title,"
                     " papers_cnt, stale) VALUES(?,?,?,?,?,0)",
                     (slug, "tax", "qa", "P1-6 数据安全切片", 3))
        conn.commit()
    finally:
        conn.close()
    return slug


def _doc_files(settings, doc_id: str) -> list[Path]:
    """一篇文献在磁盘上的全部位置（papers 目录 + 两类侧车目录）。"""
    domain, pid = doc_id.split("/", 1)
    safe = doc_id.replace("/", "__")
    out = [settings.papers_dir / domain / pid]
    for base in ("translations", "figures"):
        out.append(Path(settings.data_dir) / base / safe)
    return out


def _insert_doc_row(settings, doc_id: str, *, pdf: str, title: str = "Co-Packaged Optics") -> None:
    """建最小 `documents` 行（move/remove 的影响清单与 DB 更新都要读它）。"""
    domain, pid = doc_id.split("/", 1)
    conn = store.connect(settings)
    try:
        conn.execute(
            "INSERT OR REPLACE INTO documents(doc_id, domain, paper_id, title, authors_json,"
            " pdf_path, native_ref, meta_json, has_pdf, has_note)"
            " VALUES(?,?,?,?,?,?,?,?,?,?)",
            (doc_id, domain, pid, title, "[]", pdf, str(Path(pdf).parent),
             json.dumps({"title": title, "domain": domain}, ensure_ascii=False), 1, 0))
        conn.commit()
    finally:
        conn.close()


def _db_rows(settings, doc_id: str) -> dict[str, int]:
    conn = store.connect(settings)
    try:
        out = {}
        for tbl in ("documents", "chunks", "page_layout", "page_tables", "doc_tax",
                    "notes", "collection_docs"):
            try:
                out[tbl] = int(conn.execute(
                    f"SELECT COUNT(*) FROM {tbl} WHERE doc_id=?", (doc_id,)).fetchone()[0])
            except Exception:                                   # noqa: BLE001
                out[tbl] = -1
        return out
    finally:
        conn.close()


# ===========================================================================
# A. 综述版本清理：dry-run / confirm / 审计日志
# ===========================================================================

def test_cleanup_dry_run_lists_impact_and_writes_nothing(settings, gslug):
    """`dry_run` 只回影响清单（run_id/路径/大小/pin/current），文件与 DB 零变化、不写审计。"""
    ids = [_mk_run(settings, gslug, i) for i in range(1, 9)]
    hist = Path(settings.surveys_history_dir) / gslug
    before_files = _tree(hist)
    before_audit = runs.audit_log_path(settings).is_file()

    r = runs.cleanup_runs(settings, gslug, dry_run=True)
    assert r["ok"] is True and r["dry_run"] is True
    victims = r["would_remove"]
    assert sorted(v["run_id"] for v in victims) == ids[:3], "影响清单应为最老的 3 版"
    assert r["removed"] == [] and len(r["kept"]) == 5
    for v in victims:
        # 每条必须给够"用户能判断"的字段
        assert v["run_id"] and v["path"] and str(Path(v["path"]).name)
        assert v["size_bytes"] >= 0 and len(v["files"]) == 2
        assert v["pinned"] is False and v["chosen"] is False
        assert v["created_at"]
    assert r["total_bytes"] == sum(v["size_bytes"] for v in victims)
    # 零变化：文件指纹 + 审计文件都未动
    assert _tree(hist) == before_files, "dry_run 改动了磁盘上的版本文件"
    assert runs.get_run(settings, ids[0]) is not None, "dry_run 动了数据库"
    assert runs.audit_log_path(settings).is_file() is before_audit, "dry_run 不该写审计日志"


def test_cleanup_dry_run_flags_pinned_and_chosen(settings, gslug):
    """影响清单里的 `pinned`/`chosen` 标记是真的（不豁免时才进清单）。"""
    ids = [_mk_run(settings, gslug, i) for i in range(1, 9)]   # 8 版 ⇒ 最近 5 版之外是 v3/v2/v1
    conn = store.connect(settings)
    try:
        conn.execute("UPDATE survey_runs SET pinned=1 WHERE run_id=?", (ids[0],))
        conn.execute("UPDATE survey_runs SET chosen=1 WHERE run_id=?", (ids[1],))
        conn.commit()
    finally:
        conn.close()
    # 豁免：置顶/当前不进清单
    r1 = runs.cleanup_runs(settings, gslug, dry_run=True)
    got = {v["run_id"] for v in r1["would_remove"]}
    assert ids[0] not in got and ids[1] not in got
    # 不豁免（keep_pinned=False / keep_chosen=False）：进清单且标记为真
    r2 = runs.cleanup_runs(settings, gslug, dry_run=True,
                           keep_pinned=False, keep_chosen=False)
    flags = {v["run_id"]: (v["pinned"], v["chosen"]) for v in r2["would_remove"]}
    assert flags.get(ids[0]) == (True, False)
    assert flags.get(ids[1]) == (False, True)
    # 两次 dry_run 都不许动文件
    for rid in ids:
        assert Path(str(runs.get_run(settings, rid)["path"])).is_file()


def test_cleanup_without_confirm_is_refused(settings, gslug):
    """缺 confirm → 拒绝删除，回影响清单 + hint（HTTP 层据此回 400）。"""
    ids = [_mk_run(settings, gslug, i) for i in range(1, 9)]
    hist = Path(settings.surveys_history_dir) / gslug
    before = _tree(hist)
    r = runs.cleanup_runs(settings, gslug, confirm=False)
    assert r["ok"] is False and r["need_confirm"] is True
    assert "confirm" in r["error"] and r["hint"]
    assert sorted(v["run_id"] for v in r["would_remove"]) == ids[:3]
    assert _tree(hist) == before and runs.get_run(settings, ids[0]) is not None
    assert _audit_lines(settings) == [], "被拒绝的清理不该产生审计记录"


def test_cleanup_confirm_deletes_and_audits_before_delete(settings, gslug, monkeypatch):
    """真删：**每条 intent 都必须先落审计再删**；删完再追加 cleanup_done。"""
    ids = [_mk_run(settings, gslug, i) for i in range(1, 9)]
    hist = Path(settings.surveys_history_dir) / gslug
    victims = ids[:3]
    due = {rid: (hist / f"{rid}.md").stat().st_size + (hist / f"{rid}.json").stat().st_size
           for rid in victims}
    kept_before = {rid: _tree(hist)[f"{rid}.md"] for rid in ids[3:]}

    seen: list[tuple[str, str]] = []
    real_delete = runs.delete_run

    def spy(settings_, run_id, **kw):
        # 删除动作发生的那一刻，审计里必须**已经有**这一条 intent（先留痕再删）
        p = runs.audit_log_path(settings_)
        seen.append((run_id, p.read_text(encoding="utf-8") if p.is_file() else ""))
        return real_delete(settings_, run_id, **kw)

    monkeypatch.setattr(runs, "delete_run", spy)
    r = runs.cleanup_runs(settings, gslug, confirm=True,
                          actor="pytest:test_cleanup_confirm_deletes_and_audits_before_delete")
    assert r["ok"] is True, r
    assert sorted(r["removed"]) == victims and len(r["kept"]) == 5
    assert r["audit_log"] == str(runs.audit_log_path(settings))

    # ① 先写审计再删：每个删除调用点上都已能看到自己的 intent 行
    #    （调用顺序 = `_cleanup_plan` 的顺序，按 seq 升序即最老的先删；只断集合不锁顺序更稳）
    assert sorted(rid for rid, _ in seen) == sorted(victims)
    for rid, text in seen:
        assert rid in text and "survey_delete_intent" in text, f"{rid} 删除前没有审计记录"
        assert due[rid] == next(v["size_bytes"] for v in
                                _audit_lines(settings) if v.get("run_id") == rid)

    # ② 文件与 DB：victims 消失、sentinel 保留版本一个字节都没动
    for rid in victims:
        assert not (hist / f"{rid}.md").exists()
        assert not (hist / f"{rid}.json").exists()
        assert runs.get_run(settings, rid) is None
    after = _tree(hist)
    for rid, sig in kept_before.items():
        assert after.get(f"{rid}.md") == sig, f"保留版本 {rid} 被动了"

    # ③ 审计字段齐全（时间/run_id/path/size/pin/current/调用来源）
    intents = [x for x in _audit_lines(settings) if x["event"] == "survey_delete_intent"]
    assert len(intents) == len(victims) and all(x["op"] == "cleanup" for x in intents)
    for x in intents:
        assert x["at"] and x["run_id"] and x["path"]
        assert isinstance(x["size_bytes"], int) and x["size_bytes"] > 0
        assert x["pinned"] is False and x["chosen"] is False
        assert x["actor"].startswith("pytest:")
        assert len(x["files"]) == 2
    done = [x for x in _audit_lines(settings) if x["event"] == "cleanup_done"]
    assert len(done) == 1 and sorted(done[0]["removed"]) == victims


def test_cleanup_aborts_when_audit_write_fails(settings, gslug, monkeypatch):
    """**无审计不删除**：审计日志写不进去 ⇒ 一个文件都不许删。"""
    ids = [_mk_run(settings, gslug, i) for i in range(1, 9)]
    hist = Path(settings.surveys_history_dir) / gslug
    before = _tree(hist)

    def boom(settings_, records):
        raise OSError("disk full (simulated)")

    monkeypatch.setattr(runs, "_append_audit", boom)
    r = runs.cleanup_runs(settings, gslug, confirm=True)
    assert r["ok"] is False and r.get("audit_failed") is True
    assert "审计" in r["error"]
    assert _tree(hist) == before, "审计失败后仍然删了文件"
    for rid in ids[:3]:
        assert runs.get_run(settings, rid) is not None


def test_delete_run_writes_audit(settings, gslug):
    """单删（DELETE /survey/runs/{id}）同样留痕。"""
    rid = _mk_run(settings, gslug, 1)
    path = Path(str(runs.get_run(settings, rid)["path"]))
    r = runs.delete_run(settings, rid, force=True, actor="pytest:delete_run")
    assert r["ok"] is True and not path.exists()
    lines = _audit_lines(settings)
    assert [x["event"] for x in lines] == ["survey_delete_intent", "survey_delete_result"]
    assert lines[0]["run_id"] == rid and lines[0]["actor"] == "pytest:delete_run"
    assert lines[1]["ok"] is True


def test_cleanup_api_requires_confirm_400(settings, gslug):
    """HTTP 层：dry_run 回清单；缺 confirm 回 400 + 清单 + hint；confirm 才真删。"""
    from fastapi.testclient import TestClient
    from zjnote.api.app import create_app

    ids = [_mk_run(settings, gslug, i) for i in range(1, 9)]
    hist = Path(settings.surveys_history_dir) / gslug
    before = _tree(hist)
    client = TestClient(create_app(settings, readonly=True))

    # ① dry_run → 200 + 影响清单，零变化
    r = client.post("/api/v1/survey/runs/cleanup",
                    json={"slug": gslug, "keep": 5, "dry_run": True})
    assert r.status_code == 200, r.text[:300]
    body = r.json()
    assert sorted(v["run_id"] for v in body["would_remove"]) == ids[:3]
    assert _tree(hist) == before

    # ② 缺 confirm → 400 + 同一份清单 + hint，零变化
    r = client.post("/api/v1/survey/runs/cleanup", json={"slug": gslug, "keep": 5})
    assert r.status_code == 400, r.text[:300]
    body = r.json()
    assert body.get("need_confirm") is True and body.get("hint")
    assert sorted(v["run_id"] for v in body["would_remove"]) == ids[:3]
    assert _tree(hist) == before and runs.audit_log_path(settings).is_file() is False

    # ③ confirm=true → 200 + 真删 + 审计
    r = client.post("/api/v1/survey/runs/cleanup",
                    json={"slug": gslug, "keep": 5, "confirm": True})
    assert r.status_code == 200, r.text[:300]
    body = r.json()
    assert sorted(body["removed"]) == ids[:3] and len(body["kept"]) == 5
    assert runs.audit_log_path(settings).is_file()
    for rid in ids[:3]:
        assert runs.get_run(settings, rid) is None


# ===========================================================================
# B. `translate=false` / 只识别 / 只读 → 已译 sidecar 字节不变（C-09 矩阵）
# ===========================================================================

_FIG_RECT = {"x0": 0.10, "y0": 0.20, "x1": 0.90, "y1": 0.80}
_FIG_SOURCE = "GPU throughput"
_FIG_TARGET = "GPU 吞吐"


def _patch_fig_pipeline(monkeypatch) -> None:
    """把图内文字的 OCR/渲染/版面换成确定性桩：测的是**写盘开关**，不是识别算法。"""
    monkeypatch.setattr(layout_mod, "page_blocks", lambda *a, **k: {"blocks": []})
    monkeypatch.setattr(figures, "_page_figure_rects",
                        lambda s, d, p: [(0, dict(_FIG_RECT))])
    monkeypatch.setattr(figures, "_words_in_region", lambda *a, **k: [])
    monkeypatch.setattr(figures, "_analyze_region", lambda *a, **k: {
        "region_id": "r0", "rect": dict(_FIG_RECT), "reason": "figure",
        "crop_rect": dict(_FIG_RECT), "stage": "recognized",
        "texts": [{"source": _FIG_SOURCE, "target": "",
                   "box_page": [0.12, 0.22, 0.40, 0.26]}],
    })


def _mk_translated_fig_sidecar(settings, *, with_sig: bool = True) -> Path:
    """构造一份**已译**的图内文字侧车（stage=translated，有中文）。"""
    sig = figures.page_sidecar_sig(settings, DOC, 1)[0] if with_sig else "stale-sig"
    path = figures._sidecar_path(settings, DOC, 1, "zh")
    path.parent.mkdir(parents=True, exist_ok=True)
    figures.write_sidecar(path, {
        "doc_id": DOC, "page": 1, "target": "zh",
        "regions_sig": sig, "snap_version": figures._SNAP_VERSION,
        "stage": "translated",
        "regions": [{
            "region_id": "r0", "rect": dict(_FIG_RECT), "crop_rect": dict(_FIG_RECT),
            "reason": "figure", "crop_dpi": 200, "crop_sha": "abc123",
            "untranslated": 0, "kind_counts": {"prose": 1},
            "texts": [{"source": _FIG_SOURCE, "target": _FIG_TARGET,
                       "box_page": [0.12, 0.22, 0.40, 0.26]}],
        }],
        "stats": {"regions": 1, "texts": 1, "translated": 1, "untranslated": 0},
    })
    return path


def test_matrix_fig_translate_false_cache_hit_keeps_bytes(settings, monkeypatch):
    """① 只识别 + 缓存命中（签名新鲜）：已译侧车**字节不变**。"""
    _patch_fig_pipeline(monkeypatch)
    path = _mk_translated_fig_sidecar(settings)
    before = _sha(path)
    out = figures.analyze_page(settings, None, DOC, 1, translate=False)
    assert _sha(path) == before, "translate=false 的缓存命中路径改写了已译侧车"
    # 译文仍在返回值里（只改内存、不写盘）
    texts = [t for r in out["regions"] for t in r.get("texts") or []]
    assert any(t.get("target") == _FIG_TARGET for t in texts)


def test_matrix_fig_translate_false_force_keeps_bytes(settings, monkeypatch):
    """② 只识别 + force 重算（缓存跳过，走 `_persist` 守卫）：已译侧车字节不变。"""
    _patch_fig_pipeline(monkeypatch)
    path = _mk_translated_fig_sidecar(settings)
    before = _sha(path)
    figures.analyze_page(settings, None, DOC, 1, translate=False, force=True)
    assert _sha(path) == before, "translate=false + force 覆盖了已译侧车（V43 事故同类面）"


def test_matrix_fig_translate_false_stale_sig_keeps_bytes(settings, monkeypatch):
    """③ 只识别 + 签名过期：同样不许覆盖已译侧车。"""
    _patch_fig_pipeline(monkeypatch)
    path = _mk_translated_fig_sidecar(settings, with_sig=False)
    before = _sha(path)
    figures.analyze_page(settings, None, DOC, 1, translate=False, force=True)
    assert _sha(path) == before


_FIG_RECT_2 = {"x0": 0.10, "y0": 0.84, "x1": 0.90, "y1": 0.92}


def _patch_fig_pipeline_two_regions(monkeypatch) -> None:
    """**2 个图区**（会建线程池）+ `_analyze_region` 真的走渲染缓存（P6-8/P6-3 用）。

    为什么必须是 2 区：`_parallel_map` 在 `workers<=1 or len(items)<=1` 时**退化为串行**、
    不建线程池，而 P6-3 的漏点正是"`_writes.readonly` 是线程本地，主线程开的只读区间
    传不进 thread pool 的 worker"。单图区测不到它。

    为什么 `_analyze_region` 里要真调 `render.crop_png`：那是 worker 里唯一会写
    `data/render` 的原语（`crop_png` 自己检查 `_writes.readonly_active()`）——
    用打桩的 analyze 永远测不到"只读标志没跨线程"。
    """
    from zjnote.reading import render as render_mod

    rects = [dict(_FIG_RECT), dict(_FIG_RECT_2)]
    monkeypatch.setattr(layout_mod, "page_blocks", lambda *a, **k: {"blocks": []})
    monkeypatch.setattr(figures, "_page_figure_rects",
                        lambda s, d, p: [(i, dict(r)) for i, r in enumerate(rects)])
    monkeypatch.setattr(figures, "_words_in_region", lambda *a, **k: [])

    def _analyze(settings, llm, doc_id, page, idx, reg, *, target="zh", words=None,
                 translate=True, force=False):
        render_mod.crop_png(settings, doc_id, page, reg, dpi=72)   # 真渲染缓存写
        return {"region_id": f"r{idx}", "rect": dict(reg), "crop_rect": dict(reg),
                "reason": "figure", "stage": "recognized",
                "texts": [{"source": f"Label {idx}", "target": "",
                           "box_page": [0.12, 0.30, 0.40, 0.32]}]}

    monkeypatch.setattr(figures, "_analyze_region", _analyze)


def test_matrix_fig_readonly_persist_false_keeps_bytes(settings, monkeypatch):
    """④ 只读开关（`persist=False`，P1-1 隔离）：识别+翻译都不落盘。

    P6-8（第四十八轮复审）：改成 **2 个图区 + force=True**（走识别而不是缓存直返），
    否则单图区/缓存命中都不会进 `_parallel_map` 的线程池 —— P6-3 的
    "只读标志传不进 worker" 根本跑不到。断言侧车字节不变 **且**
    `data/render` / `data/figures`（含 `.rect` 戳、图卡 PNG）零新增。
    """
    _patch_fig_pipeline_two_regions(monkeypatch)
    path = _mk_translated_fig_sidecar(settings)
    before = _sha(path)
    render_dir = Path(settings.data_dir) / "render"
    fig_dir = Path(settings.data_dir) / "figures"
    before_render = _tree(render_dir) if render_dir.is_dir() else {}
    before_fig = _tree(fig_dir) if fig_dir.is_dir() else {}
    figures.analyze_page(settings, None, DOC, 1, translate=True, persist=False, force=True)
    assert _sha(path) == before, "persist=False 仍然写了图内文字侧车"
    assert (_tree(render_dir) if render_dir.is_dir() else {}) == before_render, \
        "persist=False 仍然写了 data/render（worker 线程没继承只读标志）"
    assert (_tree(fig_dir) if fig_dir.is_dir() else {}) == before_fig, \
        "persist=False 仍然写了 data/figures（图卡 PNG / .rect 戳）"


def test_matrix_fig_write_sidecar_in_readonly_context(settings):
    """⑤ 写原语自身尊重只读区间（防止未来新调用方绕过 wrapper）。"""
    path = figures._sidecar_path(settings, DOC, 2, "zh")
    path.parent.mkdir(parents=True, exist_ok=True)
    figures.write_sidecar(path, {"doc_id": DOC, "page": 2, "target": "zh",
                                 "stage": "translated", "regions": [
                                     {"region_id": "r0", "texts": [
                                         {"source": "x", "target": "某译文"}]}]})
    before = _sha(path)
    with _writes.readonly():
        figures.write_sidecar(path, {"doc_id": DOC, "page": 2, "target": "zh",
                                     "stage": "recognized", "regions": []})
    assert _sha(path) == before


def test_matrix_fig_translate_false_without_existing_sidecar_still_writes(settings, monkeypatch):
    """⑥ 反向保护：**没有**旧侧车时，只识别照常落盘（守卫不能把正常识别也挡掉）。"""
    _patch_fig_pipeline(monkeypatch)
    path = figures._sidecar_path(settings, DOC, 1, "zh")
    if path.is_file():
        path.unlink()
    figures.analyze_page(settings, None, DOC, 1, translate=False, force=True)
    assert path.is_file(), "没有旧译文时只识别应当落盘"
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data.get("stage") == "recognized"


def test_matrix_refresh_manifest_only_respects_readonly(settings, monkeypatch):
    """⑫ manifest 轻量刷新也是"写用户侧车"：只读区间不许写（A-06 面）。"""
    _patch_fig_pipeline(monkeypatch)
    path = figures._sidecar_path(settings, DOC, 3, "zh")
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {"doc_id": DOC, "page": 3, "target": "zh", "stage": "translated",
            "regions": [], "manifest": [], "stats": {"texts": 0, "renderable": 0}}
    figures.write_sidecar(path, data)
    before = _sha(path)
    payload = json.loads(path.read_text(encoding="utf-8"))
    with _writes.readonly():
        changed = figures.refresh_manifest_only(settings, DOC, 3, payload)
    assert changed is False
    assert _sha(path) == before, "只读区间里 refresh_manifest_only 仍然写了侧车"
    # 正对照：不在只读区间时它确实会刷新（守卫不能把正常路径一起堵死）
    payload2 = json.loads(path.read_text(encoding="utf-8"))
    assert figures.refresh_manifest_only(settings, DOC, 3, payload2) is True
    assert _sha(path) != before


# ---------------------------------------------------------------- 正文译文侧车

def _trans_sidecar(settings, *, blocks: list[dict]) -> Path:
    p = translate.sidecar_path(settings, DOC, 1)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"doc_id": DOC, "page": 1, "target": "zh", "blocks": blocks},
                            ensure_ascii=False, indent=1), encoding="utf-8")
    return p


def test_matrix_translate_sidecar_refuses_to_wipe_all_targets(settings):
    """⑦ 旧实现会把"LLM 全失败（整页空译）"直接写盘 ⇒ 已译中文被冲掉。现在必须拒绝。"""
    p = _trans_sidecar(settings, blocks=[
        {"block_id": "b0", "source": "Hello world", "target": "你好世界"},
        {"block_id": "b1", "source": "Second block", "target": "第二段"},
    ])
    before = _sha(p)
    payload = {"doc_id": DOC, "page": 1, "target": "zh",
               "blocks": [{"block_id": "b0", "source": "Hello world", "target": "",
                           "error": "RuntimeError: boom"},
                          {"block_id": "b1", "source": "Second block", "target": "",
                           "error": "RuntimeError: boom"}]}
    translate.write_sidecar(settings, DOC, 1, payload)
    assert _sha(p) == before, "整页空译文覆盖了已译侧车"


def test_matrix_translate_sidecar_carries_old_targets_on_partial_failure(settings):
    """⑧ 部分失败：按 `source` 把旧译文并回空条目（译文只增不减），不在旧文件上留空洞。"""
    p = _trans_sidecar(settings, blocks=[
        {"block_id": "b0", "source": "Hello world", "target": "你好世界"},
        {"block_id": "b1", "source": "Second block", "target": "第二段"},
    ])
    payload = {"doc_id": DOC, "page": 1, "target": "zh",
               "blocks": [{"block_id": "b9", "source": "Hello world", "target": "",
                           "error": "timeout"},                       # 块编号变了，按内容应能搬回
                          {"block_id": "b1", "source": "Second block", "target": "第二段（新）"}]}
    translate.write_sidecar(settings, DOC, 1, payload)
    data = json.loads(p.read_text(encoding="utf-8"))
    by_src = {b["source"]: b["target"] for b in data["blocks"]}
    assert by_src["Hello world"] == "你好世界", "旧译文没有按 source 并回"
    assert by_src["Second block"] == "第二段（新）"


def test_matrix_translate_sidecar_readonly_no_write(settings):
    """⑨ 只读区间（`_writes.readonly()`）：正文译文侧车一个字节都不动。"""
    p = _trans_sidecar(settings, blocks=[
        {"block_id": "b0", "source": "Hello world", "target": "你好世界"}])
    before = _sha(p)
    with _writes.readonly():
        translate.write_sidecar(settings, DOC, 1, {
            "doc_id": DOC, "page": 1, "target": "zh",
            "blocks": [{"block_id": "b0", "source": "Hello world", "target": "改了"}]})
        translate.save_override(settings, DOC, 1, "b0", ["被改掉"])
        translate.repair_page(settings, None, DOC, 1)
    assert _sha(p) == before


def test_matrix_translate_and_save_llm_failure_keeps_old_sidecar(settings, monkeypatch, fake_llm):
    """⑩ 端到端：LLM 全部报错时 `/doc/translate` 不许把已译页冲成空。"""
    p = _trans_sidecar(settings, blocks=[
        {"block_id": "b0", "source": "Hello world", "target": "你好世界"},
        {"block_id": "b1", "source": "Second block", "target": "第二段"}])
    before = _sha(p)
    from tests.conftest import FakeLLM

    bad = FakeLLM(raise_on={"translate": RuntimeError("provider down")})
    translate.translate_and_save(settings, bad, DOC, 1)
    assert _sha(p) == before, "LLM 全失败时正文译文侧车被覆盖"


def test_matrix_readonly_read_paths_keep_sidecars(settings):
    """⑪ 只读读路径（`GET /doc/translation`、`load_overrides`）零写入。"""
    from fastapi.testclient import TestClient
    from zjnote.api.app import create_app

    fp = _mk_translated_fig_sidecar(settings)
    tp = _trans_sidecar(settings, blocks=[
        {"block_id": "b0", "source": "Hello world", "target": "你好世界"}])
    before = {"fig": _sha(fp), "trans": _sha(tp)}
    assert translate.load_overrides(settings, DOC, 1)["blocks"]
    client = TestClient(create_app(settings, readonly=True))
    r = client.get("/api/v1/doc/translation", params={"doc_id": DOC, "page": 1})
    assert r.status_code == 200, r.text[:200]
    assert _sha(fp) == before["fig"] and _sha(tp) == before["trans"]


# ===========================================================================
# C. 删除 / 迁移：失败即全撤（F-04/F-07）
# ===========================================================================

def _mk_move_doc(settings, doc_id: str, *, with_pdf: bool = True,
                 declare_pdf: bool = True) -> Path:
    """一篇可迁移的文献：目录 + meta.json + 可选 paper.pdf + DB 行 + 各类归属行。"""
    domain, pid = doc_id.split("/", 1)
    d = settings.papers_dir / domain / pid
    d.mkdir(parents=True, exist_ok=True)
    meta = {"id": pid, "doc_id": doc_id, "domain": domain, "title": "Move Me"}
    (d / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1),
                                 encoding="utf-8")
    if with_pdf:
        (d / "paper.pdf").write_bytes(b"%PDF-1.4 fake")
    pdf = str(d / "paper.pdf") if declare_pdf else ""
    _insert_doc_row(settings, doc_id, pdf=pdf, title="Move Me")
    conn = store.connect(settings)
    try:
        conn.execute("INSERT OR REPLACE INTO chunks(chunk_id, doc_id, source_path, kind,"
                     " source_type, text) VALUES(?,?,?,?,?,?)",
                     (f"c-{pid}", doc_id, str(d / "paper.pdf"), "body", "pdf", "hello"))
        conn.execute("INSERT OR REPLACE INTO page_layout(doc_id, page, lines_json, cols_json)"
                     " VALUES(?,?,?,?)", (doc_id, 1, "[]", "{}"))
        conn.execute("INSERT OR REPLACE INTO doc_tax(doc_id, discipline, field, topic, source)"
                     " VALUES(?,?,?,?,?)", (doc_id, "optical", "interconnect", domain, "auto"))
        conn.commit()
    finally:
        conn.close()
    return d


def _db_state(settings, doc_id: str) -> dict:
    conn = store.connect(settings)
    try:
        doc = conn.execute("SELECT doc_id, domain, pdf_path FROM documents WHERE doc_id=?",
                           (doc_id,)).fetchone()
        lay = conn.execute("SELECT COUNT(*) FROM page_layout WHERE doc_id=?",
                           (doc_id,)).fetchone()[0]
        chk = conn.execute("SELECT COUNT(*) FROM chunks WHERE doc_id=?",
                           (doc_id,)).fetchone()[0]
        return {"doc": dict(doc) if doc else None, "page_layout": int(lay),
                "chunks": int(chk)}
    finally:
        conn.close()


def _assert_move_untouched(settings, src: Path, old: str, meta_before: bytes) -> None:
    """迁移失败后：目录在、meta 逐字节一致、DB 仍指旧 doc_id。"""
    assert src.is_dir(), "迁移失败后源目录没还原"
    assert (src / "meta.json").read_bytes() == meta_before, "迁移失败后 meta.json 被改了"
    st = _db_state(settings, old)
    assert st["doc"] is not None, "DB 里旧 doc_id 不见了（回滚没撤 DB）"
    assert st["doc"]["domain"] == old.split("/", 1)[0]
    assert st["page_layout"] == 1 and st["chunks"] == 1


def test_move_paper_db_failure_rolls_back_everything(settings, monkeypatch):
    """DB 更新失败（并发锁）⇒ **文件 + meta + DB 全撤**，不留半套。"""
    old = "optical-interconnect/move-me-1"
    src = _mk_move_doc(settings, old)
    meta_before = (src / "meta.json").read_bytes()
    side = Path(settings.data_dir) / "translations" / old.replace("/", "__")
    side.mkdir(parents=True, exist_ok=True)
    (side / "p1.json").write_text("{}", encoding="utf-8")

    def boom(*a, **k):
        raise __import__("sqlite3").OperationalError("database is locked")

    monkeypatch.setattr(rel, "_db_move", boom)
    r = rel.move_paper(settings, old, "model-perf")
    assert r["ok"] is False and r.get("rolled_back") is True, r
    assert not (settings.papers_dir / "model-perf" / "move-me-1").exists()
    _assert_move_untouched(settings, src, old, meta_before)
    assert side.is_dir(), "侧车目录没还原"
    assert not (Path(settings.data_dir) / "translations"
                / "model-perf__move-me-1").exists()


def test_move_paper_postcheck_failure_rolls_back_db_too(settings, monkeypatch):
    """迁移后校验失败（声明了 PDF 却找不到）⇒ 目录回滚 **且索引反向迁移**（F-04 根因）。"""
    old = "optical-interconnect/move-me-2"
    src = _mk_move_doc(settings, old, with_pdf=False, declare_pdf=True)
    meta_before = (src / "meta.json").read_bytes()
    r = rel.move_paper(settings, old, "model-perf")
    assert r["ok"] is False and r.get("rolled_back") is True, r
    assert "pdf" in r["error"]
    assert not (settings.papers_dir / "model-perf" / "move-me-2").exists()
    _assert_move_untouched(settings, src, old, meta_before)
    # 反向迁移后 DB 不许残留新 doc_id 的行
    assert _db_rows(settings, "model-perf/move-me-2")["documents"] == 0


def test_move_paper_success_is_consistent_both_directions(settings):
    """成功路径：文件在新目录、DB 指向新 doc_id、旧 doc_id 无残留（双向一致）。"""
    old = "optical-interconnect/move-me-3"
    src = _mk_move_doc(settings, old)
    r = rel.move_paper(settings, old, "model-perf")
    assert r["ok"] is True and r["doc_id"] == "model-perf/move-me-3", r
    dst = settings.papers_dir / "model-perf" / "move-me-3"
    assert dst.is_dir() and not src.exists()
    assert (dst / "paper.pdf").is_file()
    meta = json.loads((dst / "meta.json").read_text(encoding="utf-8"))
    assert meta["domain"] == "model-perf"
    assert _db_state(settings, "model-perf/move-me-3")["doc"] is not None
    assert _db_state(settings, old)["doc"] is None
    assert _db_rows(settings, old)["chunks"] == 0
    assert _db_rows(settings, old)["page_layout"] == 0


# ---------------------------------------------------------------- 删除文献

def test_remove_impact_and_dry_run_have_zero_side_effects(settings):
    """影响清单只读；`remove(dry_run=True)` 不删文件、不删行、不写审计。"""
    doc = "optical-interconnect/remove-me"
    d = _mk_move_doc(settings, doc)
    side = Path(settings.data_dir) / "translations" / doc.replace("/", "__")
    side.mkdir(parents=True, exist_ok=True)
    (side / "p1.json").write_text("{}", encoding="utf-8")
    before = {p: _sha(p) for p in d.rglob("*") if p.is_file()}
    before_rows = _db_rows(settings, doc)
    log = Path(settings.data_dir) / "qa" / "deleted_papers.jsonl"
    log_before = log.is_file()

    imp = remove_mod.impact(settings, doc)
    assert imp["ok"] is True and imp["title"] == "Move Me"
    assert imp["dirs"]["papers"] == str(d)
    assert imp["chunks"] == 1 and imp["pages"] == 1
    assert imp["confirm_hint"] == "Move Me"[:12]

    plan = remove_mod.remove(settings, doc, dry_run=True)
    assert plan["ok"] is True and plan["dry_run"] is True
    # dry_run 的 `rows_removed` 是**计划值**（DELETE 执行了但不 commit）；真实 DB 必须原样
    assert plan["dirs_removed"]
    assert plan["rows_removed"].get("documents") == 1
    assert d.is_dir() and side.is_dir()
    assert _db_rows(settings, doc) == before_rows
    assert {p: _sha(p) for p in d.rglob("*") if p.is_file()} == before
    assert log.is_file() is log_before, "dry_run 写了删除审计"


def test_api_paper_delete_without_confirm_is_refused(settings):
    """HTTP 层：缺确认串 → 400，且文件/DB 一处都没动。"""
    from fastapi.testclient import TestClient
    from zjnote.api.app import create_app

    doc = "optical-interconnect/remove-me-2"
    d = _mk_move_doc(settings, doc)
    before = {p: _sha(p) for p in d.rglob("*") if p.is_file()}
    before_rows = _db_rows(settings, doc)
    client = TestClient(create_app(settings, readonly=True))
    r = client.delete("/api/v1/paper", params={"doc_id": doc})
    assert r.status_code == 400, r.text[:300]
    assert "确认串" in r.json().get("error", "")
    assert d.is_dir() and {p: _sha(p) for p in d.rglob("*") if p.is_file()} == before
    assert _db_rows(settings, doc) == before_rows
