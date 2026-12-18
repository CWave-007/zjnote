"""v1.53.9：离线包全链路复核——种子分类 / 演示切片 / 全链路门禁报告 / 包校验 helper。

覆盖（全部离线、不联网、不写真库）：
  1. **种子分类导入**（`zjnote/ingest/seed_collections.py`）：DB collections 为空 + 库根有
     `seed-collections.json` → 建 collections + collection_docs（幂等；collections 非空不再导；
     无 seed 文件零动作；`ZJNOTE_SEED_COLLECTIONS=0` 可停用；引用不存在的论文被忽略）；
  2. **demo 库 col--demo 切片**：3 篇 demo 元数据 + 种子分类 → `slices.refresh()` 产出
     `survey_slices` 里的 `col--demo`（3 篇）；`outline_stale` 认它；无 collections 时不产生 col 切片；
  3. **构建器/读侧同判据**：`build_offline.seed_collections_obj_problems` 与
     `zjnote.ingest.seed_collections.validate_seed_obj` 对同一份 manifest 结论一致；
     demo 种子文件引用 3 篇真实 demo doc_id；坏 manifest（坏 slug/空 doc_ids/未知论文）被拦；
  4. **构建器种子校验**：`demo_seed_payload_problems` 能抓「缺 seed-collections.json」；
     `build_seeds()` 把 seed-collections.json 打进包并写合成 fallback 的种子分类；
  5. **全链路门禁报告 schema / strict 语义**（加载 `scripts/offline_full_chain.py`）：
     strict 下 LLM 项未 PASS（含 SKIP）=FAIL；L0/L1/L5 SKIP 也 FAIL；L4 浏览器 SKIP 默认允许、
     `--require-browser` 下 FAIL；非 strict 下 SKIP 不阻断；报告字段自洽；
  6. **门禁 helper**：`make_pdf/template_pdf/incremental_pdf` 产出合法 1 页 PDF；
     `pkg_fingerprint` 检测新增文件（污染）；`_version_of_pkg` 解析 VERSION/__init__；
  7. **probe-full 扩展**：`llm.survey-chain` 进入 no-key / no-`--with-llm` 的 SKIP 清单；
     `_template_pdf_bytes()` 合成合法模板 PDF（模板导入不再 SKIP）。
"""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
BUILDER = REPO / "opensource" / "offline" / "build_offline.py"
PROBE = REPO / "opensource" / "offline" / "probes" / "probe-full.py"
FULL_CHAIN = REPO / "scripts" / "offline_full_chain.py"
DEMO = REPO / "opensource" / "offline" / "demo"
DEMO_SEED = DEMO / "seed-collections.json"

DEMO_DOCS = (
    ("ml.attention", "1706.03762", "Attention Is All You Need"),
    ("ml.agent", "2309.16609", "Qwen Technical Report"),
    ("machine_learning", "2412.19437", "DeepSeek-V3 Technical Report"),
)


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def bo():
    return _load(BUILDER, "_v1539_offline_builder")


@pytest.fixture(scope="module")
def fc():
    return _load(FULL_CHAIN, "_v1539_full_chain")


@pytest.fixture(scope="module")
def probe():
    return _load(PROBE, "_v1539_probe_full")


def _seed_obj(slug: str = "demo", doc_ids: list[str] | None = None) -> dict:
    return {
        "schema": "zjnote-seed-collections/1",
        "note": "test",
        "collections": [{
            "slug": slug,
            "name": "演示综述 · 3 篇",
            "note": "n",
            "prompt": "p",
            "doc_ids": doc_ids if doc_ids is not None else [f"{d}/{p}" for d, p, _ in DEMO_DOCS],
        }],
    }


def _make_lib(tmp_path: Path, *, with_seed: bool = True, seed_obj: dict | None = None) -> Path:
    """最小 demo 库（只有 meta.json；不需要 76MB 真译文）——足够跑种子分类/切片逻辑。"""
    lib = tmp_path / "lib"
    (lib / "data").mkdir(parents=True, exist_ok=True)
    (lib / "zjnote.json").write_text(json.dumps({
        "version": 1, "demo": True, "providers": {}, "routes": {}},
        ensure_ascii=False), encoding="utf-8")
    for domain, pid, title in DEMO_DOCS:
        pdir = lib / "papers" / domain / pid
        pdir.mkdir(parents=True, exist_ok=True)
        (pdir / "meta.json").write_text(json.dumps({
            "id": pid, "domain": domain, "title": title,
            "authors": ["A. Author"], "year": "2024", "bibkey": pid.replace(".", ""),
            "type": "paper",
        }, ensure_ascii=False), encoding="utf-8")
        (pdir / "note.md").write_text(f"# {title}\n\nTL;DR: demo note.\n", encoding="utf-8")
    if with_seed:
        (lib / "seed-collections.json").write_text(
            json.dumps(seed_obj or _seed_obj(), ensure_ascii=False), encoding="utf-8")
    return lib


# ---------------------------------------------------------------------------
# 1. 种子分类导入（幂等 / 条件 / 停用）
# ---------------------------------------------------------------------------

def test_seed_collections_import_and_idempotent(tmp_path, monkeypatch):
    monkeypatch.delenv("ZJNOTE_SEED_COLLECTIONS", raising=False)
    from zjnote.config import load_settings
    from zjnote.core import store
    from zjnote.ingest import seed_collections as SC

    lib = _make_lib(tmp_path)
    s = load_settings(lib, ignore_env=True)
    conn = store.connect(s)
    store.migrate(s, conn)
    try:
        r1 = SC.import_seed_collections(s, conn=conn)
        assert r1["imported"] is True, r1
        assert r1["reason"] == "imported"
        assert [c["slug"] for c in r1["collections"]] == ["demo"]
        cols = conn.execute("SELECT slug,name,kind FROM collections").fetchall()
        assert [(x["slug"], x["kind"]) for x in cols] == [("demo", "seed")]
        assert conn.execute("SELECT name FROM collections WHERE slug='demo'").fetchone()[0] == "演示综述 · 3 篇"
        docs = {r[0] for r in conn.execute("SELECT doc_id FROM collection_docs WHERE slug='demo'")}
        assert docs == {f"{d}/{p}" for d, p, _ in DEMO_DOCS}
        # 幂等：第二次直接 no-op（collections 已非空）
        r2 = SC.import_seed_collections(s, conn=conn)
        assert r2["imported"] is False
        assert "not_empty" in r2["reason"]
        assert conn.execute("SELECT COUNT(*) FROM collections").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM collection_docs").fetchone()[0] == 3
    finally:
        conn.close()


def test_seed_collections_requires_empty_collections(tmp_path):
    from zjnote.config import load_settings
    from zjnote.core import store
    from zjnote.ingest import seed_collections as SC

    lib = _make_lib(tmp_path)
    s = load_settings(lib, ignore_env=True)
    conn = store.connect(s)
    store.migrate(s, conn)
    try:
        conn.execute("INSERT INTO collections(slug,name,kind,sort,created_at,updated_at)"
                     " VALUES('mine','我的分类','manual',1,'2026-01-01','2026-01-01')")
        conn.commit()
        r = SC.import_seed_collections(s, conn=conn)
        assert r["imported"] is False and "not_empty" in r["reason"]
        slugs = {x[0] for x in conn.execute("SELECT slug FROM collections")}
        assert slugs == {"mine"}, "真实库已有分类时不得导入种子分类"
    finally:
        conn.close()


def test_seed_collections_no_file_is_noop_and_env_switch(tmp_path, monkeypatch):
    from zjnote.config import load_settings
    from zjnote.core import store
    from zjnote.ingest import seed_collections as SC

    lib = _make_lib(tmp_path, with_seed=False)
    s = load_settings(lib, ignore_env=True)
    conn = store.connect(s)
    store.migrate(s, conn)
    try:
        r = SC.import_seed_collections(s, conn=conn)
        assert r["imported"] is False and r["reason"] == "no_seed_file"
    finally:
        conn.close()

    # 环境开关停用（不删文件也能关）
    lib2 = _make_lib(tmp_path / "b")
    s2 = load_settings(lib2, ignore_env=True)
    conn2 = store.connect(s2)
    store.migrate(s2, conn2)
    monkeypatch.setenv("ZJNOTE_SEED_COLLECTIONS", "0")
    try:
        r = SC.import_seed_collections(s2, conn=conn2)
        assert r["imported"] is False and r["reason"] == "disabled_by_env"
        assert conn2.execute("SELECT COUNT(*) FROM collections").fetchone()[0] == 0
    finally:
        conn2.close()


def test_seed_collections_ignores_unknown_docs(tmp_path):
    from zjnote.config import load_settings
    from zjnote.core import store
    from zjnote.ingest import seed_collections as SC

    obj = _seed_obj(doc_ids=[f"{DEMO_DOCS[0][0]}/{DEMO_DOCS[0][1]}", "ghost/nope"])
    lib = _make_lib(tmp_path, seed_obj=obj)
    s = load_settings(lib, ignore_env=True)
    conn = store.connect(s)
    store.migrate(s, conn)
    try:
        r = SC.import_seed_collections(s, conn=conn)
        assert r["imported"] is True
        assert r["skipped_docs"] == ["ghost/nope"]
        docs = [x[0] for x in conn.execute("SELECT doc_id FROM collection_docs")]
        assert docs == [f"{DEMO_DOCS[0][0]}/{DEMO_DOCS[0][1]}"], "不存在的论文不得入库"
    finally:
        conn.close()


def test_seed_collections_all_unknown_creates_no_collection(tmp_path):
    from zjnote.config import load_settings
    from zjnote.core import store
    from zjnote.ingest import seed_collections as SC

    lib = _make_lib(tmp_path, seed_obj=_seed_obj(doc_ids=["ghost/1"]))
    s = load_settings(lib, ignore_env=True)
    conn = store.connect(s)
    store.migrate(s, conn)
    try:
        r = SC.import_seed_collections(s, conn=conn)
        assert r["imported"] is False and r["reason"] == "no_matching_docs"
        assert conn.execute("SELECT COUNT(*) FROM collections").fetchone()[0] == 0
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 2. demo 库 col--demo 切片
# ---------------------------------------------------------------------------

def test_demo_library_gets_col_demo_slice(tmp_path):
    """3 篇 demo + 种子分类 → refresh 后 survey_slices 出现 col--demo（3 篇，可综述）。"""
    from zjnote.config import load_settings
    from zjnote.core import store
    from zjnote.survey import slices

    lib = _make_lib(tmp_path)
    s = load_settings(lib, ignore_env=True)
    conn = store.connect(s)
    store.migrate(s, conn)
    conn.close()
    rep = slices.refresh(s)
    assert rep.get("slices", 0) >= 1, rep

    conn = store.connect(s)
    try:
        rows = conn.execute(
            "SELECT slug, kind, papers_cnt, title FROM survey_slices").fetchall()
        hit = [dict(r) for r in rows if r["slug"] == "col--demo"]
        assert len(hit) == 1, [dict(r) for r in rows]
        assert hit[0]["kind"] == "col"
        assert int(hit[0]["papers_cnt"]) == 3
        assert "演示综述 · 3 篇" in hit[0]["title"]
        # tax 切片阈值（6 篇）不满足 → 只有 col 一条；这正是包内原本 survey_slices=0 的缺口
        assert [r["slug"] for r in rows] == ["col--demo"]
    finally:
        conn.close()


def test_demo_library_without_seed_has_no_col_slice(tmp_path):
    """没有 seed-collections.json 时不得凭空出现 col--demo（真实库不受影响）。"""
    from zjnote.config import load_settings
    from zjnote.core import store
    from zjnote.survey import slices

    lib = _make_lib(tmp_path, with_seed=False)
    s = load_settings(lib, ignore_env=True)
    conn = store.connect(s)
    store.migrate(s, conn)
    conn.close()
    slices.refresh(s)
    conn = store.connect(s)
    try:
        assert conn.execute("SELECT COUNT(*) FROM survey_slices").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM collections").fetchone()[0] == 0
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 3. 构建器 / 读侧同判据 + manifest 校验
# ---------------------------------------------------------------------------

def test_demo_seed_manifest_valid_and_matches_demo_docs(bo):
    obj = json.loads(DEMO_SEED.read_text(encoding="utf-8"))
    known = {f"{d}/{p}" for d, p, _ in DEMO_DOCS}
    assert bo.seed_collections_obj_problems(obj, known_doc_ids=known) == []
    cols = obj["collections"]
    assert [c["slug"] for c in cols] == ["demo"]
    assert set(cols[0]["doc_ids"]) == known
    assert "演示综述" in cols[0]["name"]
    assert cols[0]["note"] and cols[0]["prompt"]


@pytest.mark.parametrize("mutate", [
    lambda o: o.update({"schema": "wrong/1"}),
    lambda o: o.update({"collections": []}),
    lambda o: o["collections"][0].update({"slug": "Bad Slug"}),
    lambda o: o["collections"][0].update({"name": ""}),
    lambda o: o["collections"][0].update({"doc_ids": []}),
    lambda o: o["collections"][0].update({"doc_ids": ["ghost/nope"]}),
    lambda o: o["collections"][0].update({"doc_ids": ["ml.attention/1706.03762",
                                                      "ml.attention/1706.03762"]}),
])
def test_seed_manifest_bad_cases_rejected_by_both_sides(bo, mutate):
    """构建器与读侧对坏 manifest 的结论必须一致（防两套判据漂移）。"""
    from zjnote.ingest import seed_collections as SC

    obj = json.loads(json.dumps(_seed_obj()))
    mutate(obj)
    known = {f"{d}/{p}" for d, p, _ in DEMO_DOCS}
    p_build = bo.seed_collections_obj_problems(obj, known_doc_ids=known)
    p_read = SC.validate_seed_obj(obj, known_doc_ids=known)
    assert p_build, f"构建器未拦住坏 manifest：{obj}"
    assert p_read, f"读侧未拦住坏 manifest：{obj}"


def test_builder_seed_payload_problems_catches_missing_seed(bo, tmp_path):
    pkg = tmp_path / "pkg"
    bo.build_seeds(pkg)
    assert bo.demo_seed_payload_problems(pkg) == []
    (pkg / "library" / "seed-collections.json").unlink()
    probs = bo.demo_seed_payload_problems(pkg)
    assert any("seed-collections.json" in p for p in probs), probs


def test_build_seeds_ships_seed_collections_demo_and_synthetic(bo, tmp_path):
    pkg = tmp_path / "demo-pkg"
    r = bo.build_seeds(pkg)
    assert r["mode"] == "demo"
    assert r["seed_collections"] == ["demo"]
    lib = pkg / "library"
    seed = json.loads((lib / "seed-collections.json").read_text(encoding="utf-8"))
    assert seed["schema"] == "zjnote-seed-collections/1"
    assert set(seed["collections"][0]["doc_ids"]) == {f"{d}/{p}" for d, p, _ in DEMO_DOCS}
    assert "col--demo" in (lib / "README-种子库.txt").read_text(encoding="utf-8") or "演示综述" in (
        lib / "README-种子库.txt").read_text(encoding="utf-8")

    pkg2 = tmp_path / "syn-pkg"
    r2 = bo.build_seeds(pkg2, demo_dir=tmp_path / "missing-demo")
    assert r2["mode"] == "synthetic"
    seed2 = json.loads((pkg2 / "library" / "seed-collections.json").read_text(encoding="utf-8"))
    assert seed2["collections"][0]["slug"] == "demo"
    assert set(seed2["collections"][0]["doc_ids"]) == {s["doc_id"] for s in bo.SEEDS}


# ---------------------------------------------------------------------------
# 4. 门禁报告 schema / strict 语义
# ---------------------------------------------------------------------------

def _items(fc, specs):
    g = fc.Gate()
    for iid, lv, st in specs:
        g.add(iid, lv, st, "d")
    return g


def test_strict_fails_when_llm_skipped(fc):
    g = _items(fc, [("L0.files", "L0", "PASS"), ("L1.health", "L1", "PASS"),
                    ("L2.config", "L2", "SKIP"), ("L3.bad-key", "L3", "SKIP")])
    s = g.summary(strict=True)
    assert s["ok"] is False
    assert "L2.config" in s["llm_not_passed"] and "L3.bad-key" in s["llm_not_passed"]
    assert g.summary(strict=False)["ok"] is True


def test_strict_fails_on_non_browser_skip(fc):
    g = _items(fc, [("L2.config", "L2", "PASS"), ("L1.render", "L1", "SKIP")])
    assert g.summary(strict=True)["ok"] is False
    assert "L1.render" in g.summary(strict=True)["hard_skips"]


def test_browser_skip_allowed_unless_required(fc):
    g = _items(fc, [("L2.config", "L2", "PASS"), ("L3.recovery", "L3", "PASS"),
                    ("L4.browser-nokey", "L4", "SKIP")])
    assert g.summary(strict=True)["ok"] is True
    s2 = g.summary(strict=True, require_browser=True)
    assert s2["ok"] is False and "L4.browser-nokey" in s2["browser_skips"]


def test_all_pass_strict_ok(fc):
    g = _items(fc, [("L0.files", "L0", "PASS"), ("L1.health", "L1", "PASS"),
                    ("L2.config", "L2", "PASS"), ("L3.recovery", "L3", "PASS"),
                    ("L4.browser-nokey", "L4", "PASS"), ("L5.package-unmodified", "L5", "PASS"),
                    ("L6.report", "L6", "PASS")])
    s = g.summary(strict=True, require_browser=True)
    assert s["ok"] is True and s["fail"] == 0 and s["skip"] == 0
    assert s["by_level"]["L2"]["pass"] == 1


def test_report_schema_and_markdown(fc, tmp_path):
    g = _items(fc, [("L0.files", "L0", "PASS"), ("L1.health", "L1", "PASS"),
                    ("L2.config", "L2", "PASS"), ("L3.recovery", "L3", "PASS"),
                    ("L5.package-unmodified", "L5", "PASS")])
    ns = type("A", (), {"root": str(tmp_path), "strict": True, "with_llm": True,
                        "no_key": False, "llm_profile": "nanhuinfer",
                        "llm_model": "DeepSeek-V4.1-Flash",
                        "browser_helper": "/nonexistent.py",
                        "require_browser": False})()
    jp, mp = fc.write_reports(g, args=ns, info={"version": "1.53.7"}, out_dir=tmp_path,
                              json_out=None, md_out=None)
    rep = json.loads(jp.read_text(encoding="utf-8"))
    assert rep["schema"] == fc.SCHEMA
    assert rep["package"]["version"] == "1.53.7"
    assert rep["mode"]["with_llm"] is True and rep["mode"]["strict"] is True
    s = rep["summary"]
    assert s["total"] == len(rep["items"]) and s["ok"] is True
    assert s["pass"] + s["fail"] + s["skip"] == s["total"]
    for it in rep["items"]:
        assert {"id", "level", "status", "detail", "ms"} <= set(it)
        assert it["status"] in ("PASS", "FAIL", "SKIP")
    md = mp.read_text(encoding="utf-8")
    assert "全链路验收报告" in md and "`L0.files`" in md and "PASS" in md


def test_strict_llm_not_passed_in_report(fc, tmp_path):
    g = _items(fc, [("L0.files", "L0", "PASS"), ("L2.translate", "L2", "SKIP")])
    ns = type("A", (), {"root": str(tmp_path), "strict": True, "with_llm": False,
                        "no_key": True, "llm_profile": "nanhuinfer",
                        "llm_model": "DeepSeek-V4.1-Flash",
                        "browser_helper": "/nonexistent.py",
                        "require_browser": False})()
    jp, mp = fc.write_reports(g, args=ns, info={"version": "1.53.7"}, out_dir=tmp_path,
                              json_out=None, md_out=None)
    rep = json.loads(jp.read_text(encoding="utf-8"))
    assert rep["summary"]["ok"] is False
    assert "L2.translate" in rep["summary"]["llm_not_passed"]
    assert "LLM 项未通过" in mp.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# 5. 门禁 helper：PDF / 指纹 / 版本
# ---------------------------------------------------------------------------

def test_template_and_incremental_pdf_are_valid(fc):
    for pdf in (fc.template_pdf(), fc.incremental_pdf()):
        assert pdf.startswith(b"%PDF-1.") and b"%%EOF" in pdf
        assert len(pdf) > 400
    assert b"Conference title" in fc.template_pdf()
    assert b"Incremental Demo Paper" in fc.incremental_pdf()


def test_pkg_fingerprint_detects_pollution(fc, tmp_path):
    root = tmp_path / "pkg"
    (root / "zjnote").mkdir(parents=True)
    (root / "zjnote" / "a.py").write_text("x=1\n", encoding="utf-8")
    (root / "VERSION").write_text("v1.53.7\n", encoding="utf-8")
    fp = fc.pkg_fingerprint(root)
    assert fp["files"] == 2
    (root / "zjnote" / "b.py").write_text("y=2\n", encoding="utf-8")
    fp2 = fc.pkg_fingerprint(root)
    assert fp2["files"] == 3 and fp2["sha256"] != fp["sha256"]


def test_version_of_pkg(fc, tmp_path):
    root = tmp_path / "p"
    (root / "zjnote").mkdir(parents=True)
    (root / "VERSION").write_text("v1.53.9\nzjnote 1.53.9\n", encoding="utf-8")
    (root / "zjnote" / "__init__.py").write_text('__version__ = "1.53.9"\n', encoding="utf-8")
    assert fc._version_of_pkg(root) == ("1.53.9", "1.53.9")


# ---------------------------------------------------------------------------
# 6. probe-full 扩展（综述真实链路 / 模板 PDF 不再 SKIP）
# ---------------------------------------------------------------------------

def test_probe_survey_chain_registered_in_all_skip_paths(probe):
    src = PROBE.read_text(encoding="utf-8")
    # no-key 与 no---with-llm 两处 SKIP 清单都必须含新项（否则漏项不 SKIP 也不跑 = 假绿）
    assert src.count('"llm.survey-chain"') >= 3
    assert "def _probe_survey_chain" in src
    assert "llm.survey-outline" in src and "llm.survey-chain" in src


def test_probe_template_pdf_helper_is_valid(probe):
    pdf = probe._template_pdf_bytes()
    assert pdf.startswith(b"%PDF-1.") and b"%%EOF" in pdf
    assert b"Conference title" in pdf


def test_probe_report_includes_survey_chain_item(probe):
    """报告 schema 允许 llm 组的任意 item id；新增 llm.survey-chain 不破坏 schema。"""
    rep = probe.build_report(
        [probe.new_item("llm.survey-outline", "llm", probe.PASS, "x"),
         probe.new_item("llm.survey-chain", "llm", probe.PASS, "y")],
        package=probe.package_meta(REPO), with_llm=True, strict=True)
    assert probe.validate_report(rep) == []
    assert rep["summary"]["ok"] is True and rep["summary"]["pass"] == 2


# ---------------------------------------------------------------------------
# 7. win-verify.ps1 -WithLlm / win-full-chain.bat / 随包脚本
# ---------------------------------------------------------------------------

def test_win_verify_with_llm_and_full_chain_wired(bo, tmp_path, monkeypatch):
    ps = bo.WIN_VERIFY_PS1
    assert "param([switch]$WithLlm)" in ps
    assert "probe-full.py" in ps and "--with-llm" in ps and "--strict" in ps
    assert "offline_full_chain.py" in ps
    assert "win-verify.ps1\" -WithLlm" in bo.WIN_FULL_CHAIN_BAT
    # 默认（无 -WithLlm）行为不变：仍只跑 probe-full 无 Key 段
    assert "$probeArgs = @(\"-X\", \"utf8\", $probe)" in ps
    assert "$probeArgs += @(\"--with-llm\", \"--strict\")" in ps

    # build_scripts 把全链路门禁与入口脚本一起随包
    repo = tmp_path / "repo"
    (repo / "scripts").mkdir(parents=True)
    (repo / "scripts" / "offline_full_chain.py").write_text("# gate\n", encoding="utf-8")
    probes = tmp_path / "offline" / "probes"
    probes.mkdir(parents=True)
    (probes / "probe-full.py").write_text("# probe\n", encoding="utf-8")
    monkeypatch.setattr(bo, "ROOT", repo)
    monkeypatch.setattr(bo, "OFF_DIR", tmp_path / "offline")
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    bo.build_scripts(pkg)
    sc = pkg / "scripts"
    assert (sc / "offline_full_chain.py").is_file()
    assert (sc / "win-full-chain.bat").is_file()
    assert "WithLlm" in (sc / "win-verify.ps1").read_text(encoding="utf-8-sig")
    bat = (sc / "win-full-chain.bat").read_text(encoding="gbk")
    assert "win-verify.ps1" in bat and "-WithLlm" in bat


# ---------------------------------------------------------------------------
# 8. 全链路发现的真实 UI 缺陷：任务提交端点 30s 前端超时（服务端探活 30–40s）
# ---------------------------------------------------------------------------

def test_frontend_job_submit_endpoints_have_long_timeout():
    """`_cap_gate` 探活在慢来源上可达 30–40s；`surveyOutline/Compile/Propose/Apply/ask`
    若用默认 30s 超时，真实 UI 点「生成大纲/增量提案」会误报超时（浏览器 E2E 实测抓到）。
    """
    api = (REPO / "web" / "js" / "api.js").read_text(encoding="utf-8")
    for needle in (
        'ask: (payload) => req("/ask", { method: "POST", body: payload, timeoutMs: 120000 })',
        'surveyCompile: (payload) => req("/survey/compile", { method: "POST", body: payload, timeoutMs: 120000 })',
        'surveyOutline: (payload) => req("/survey/outline", { method: "POST", body: payload, timeoutMs: 120000 })',
        'surveyPropose: (slug) => req("/survey/propose", { method: "POST", body: { slug }, timeoutMs: 120000 })',
        'surveyApply: (slug) => req("/survey/apply", { method: "POST", body: { slug }, timeoutMs: 120000 })',
    ):
        assert needle in api, f"缺长超时：{needle}"
