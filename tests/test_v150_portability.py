"""v1.50.0 · F08：**跨根路径恢复**（库根整体迁移/复制后 DB 里的绝对路径仍能解析）。

背景（现场）：`survey_runs.path` 与 `survey_outlines.path` 存的是 `str(md_path)` 这类**绝对路径**。
用户把库根从 `/old/Library` 拷到 `/new/Library`（换盘 / 换机器 / 改名）之后，DB 仍指着旧根：
`read_md` 读到空正文、`history` 把版本全判"文件不在"、`choose` 不复制正文、大纲也读不到。
这不是"删掉重建"能解决的用户状态。

本文件锁死的契约（对应 `.work/v150/V50-304/result.json`）：
  ① `resolve_stored_path` 的四种情形：空 / 绝对且存在 / 绝对且不存在但能重定位 / 找不到；
  ② **root A → root B 整体复制 + DB 仍存 A 绝对路径** 时，用 B 的 settings 能
     `get_run` / `read_md` / `history` / `choose` / `list_slugs` / 大纲读取，且正文与大纲非空；
  ③ 旧根与新根**都没有**对应文件 → 明确 `path_missing`（不抛未捕获异常、不伪造内容）；
  ④ 幂等：反复调用结果一致；**不修改用户文件**（md/json 字节前后不变）、**不改 DB 里的 path 字段**；
  ⑤ 不新增 backup CLI（本模块只做读取解析）。

全部用例都在 `tmp_path` 造的库上跑，**不碰用户真库**；`conftest` 里已有真库指纹护栏。
"""
from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from zjnote.config import load_settings          # noqa: E402
from zjnote.core import store                    # noqa: E402
from zjnote.survey import outline_store          # noqa: E402
from zjnote.survey import runs                   # noqa: E402

SLUG = "optics__cpo"
TITLE = "共封装光学的进展"


# ---------------------------------------------------------------------------
# 夹具：在 root A 建一个"完整库"（run + outline 都已落盘）
# ---------------------------------------------------------------------------

def _make_library(root: Path) -> Path:
    """造一个最小可用库（zjnote.json + notes/ + data/），返回根。"""
    root.mkdir(parents=True, exist_ok=True)
    (root / "notes" / "surveys").mkdir(parents=True, exist_ok=True)
    (root / "data").mkdir(parents=True, exist_ok=True)
    (root / "zjnote.json").write_text(json.dumps({
        "providers": {"fake": {"base_url": "http://127.0.0.1:1/v1",
                               "api_key_ref": "env:FAKE_KEY", "enabled": True,
                               "models": {"fake-model": {"json": True}}}},
        "routes": {}, "budget": {"daily_usd": 100, "monthly_usd": 1000},
    }, ensure_ascii=False), encoding="utf-8")
    return root


def _settings_for(root: Path, monkeypatch=None) -> "object":
    """按给定 root 建 settings；所有路径以 root 为准（ignore_env 防止串味）。"""
    if monkeypatch is not None:
        monkeypatch.setenv("ZJNOTE_HOME", str(root))
        monkeypatch.delenv("ZJNOTE_DATA_DIR", raising=False)
        monkeypatch.setenv("FAKE_KEY", "test-key")
    s = load_settings(root, ignore_env=True)
    conn = store.connect(s)
    store.migrate(s, conn)
    conn.close()
    return s


MARKDOWN = (
    f"# {TITLE}\n\n## 研究背景\n共封装光学（CPO）在 51.2T 交换机上把功耗降了 35%。\n\n"
    "## 代表工作\n- 8 通道硅光引擎（OFC 2024）。\n\n## 展望\n长期可靠性仍需验证。\n"
)

SECTIONS = {"研究背景": "共封装光学（CPO）在 51.2T 交换机上把功耗降了 35%。",
            "代表工作": "- 8 通道硅光引擎（OFC 2024）。",
            "展望": "长期可靠性仍需验证。"}

OUTLINE = {"narrative": "从功耗动机出发，按封装层级展开。",
           "groups": [{"title": "研究背景", "points": ["功耗动机"]}],
           "source": "llm"}


def _populate(settings) -> dict:
    """在库 A 里写一条 run + 一条 outline，返回 {run_id, md_path, outline_path}。"""
    conn = store.connect(settings)
    try:
        conn.execute(
            "INSERT OR REPLACE INTO survey_slices(slug, kind, domain, title, papers_cnt, stale)"
            " VALUES(?,?,?,?,?,0)", (SLUG, "dom", "optics", TITLE, 3))
        conn.commit()
    finally:
        conn.close()
    run = runs.save(settings, slug=SLUG, title=TITLE, markdown=MARKDOWN, sections=SECTIONS,
                    info={"papers_total": 3, "rep_count": 1, "ref_count": 2},
                    problems=[], metrics={"chars": len(MARKDOWN)}, allowed=["chen2024cpo"],
                    mode="skeleton", model="fake-model")
    out = outline_store.save(settings, slug=SLUG, title=TITLE, outline=OUTLINE,
                             valid=True, problems=[], papers=3, fingerprint="fp1",
                             profile="fake", model="fake-model", source="user")
    return {"run_id": run["run_id"], "md_path": run["path"], "outline_path": out["path"],
            "run": run, "outline": out}


def _sha(p: Path) -> str:
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def _db_rows(db: Path) -> dict:
    """把 survey_* 两张表整体读成 [(cols, rows)]（测试里做"整库快照"用）。"""
    conn = sqlite3.connect(str(db))
    try:
        out = {}
        for t in ("survey_runs", "survey_outlines"):
            cur = conn.execute(f"SELECT * FROM {t}")
            cols = [d[0] for d in cur.description]
            out[t] = (cols, cur.fetchall())
        return out
    finally:
        conn.close()


def _db_restore(db: Path, snap: dict) -> None:
    conn = sqlite3.connect(str(db))
    try:
        for t, (cols, rows) in snap.items():
            conn.execute(f"DELETE FROM {t}")
            conn.executemany(f"INSERT INTO {t} VALUES({','.join('?' * len(cols))})", rows)
        conn.commit()
    finally:
        conn.close()


def _tree_state(root: Path) -> dict:
    """目录树的 {相对路径: sha256}（用来断言"恢复过程没改用户文件"）。"""
    out = {}
    for p in sorted(Path(root).rglob("*")):
        if p.is_file():
            out[str(p.relative_to(root))] = _sha(p)
    return out


@pytest.fixture()
def restore_paths(roots):
    """`roots` 被用例改写 path / 新增快照文件后，用例结束把 DB 两张表 + 目录树还原。

    `survey_runs.history()` 有 20 s 记忆（`_run_files`），所以还原后还要清掉记忆，
    否则后一个用例会看到前一个用例的目录快照。
    """
    db = roots["b"] / "data" / "index.sqlite"
    snap = _db_rows(db)
    files = _tree_state(roots["b"])
    yield
    _db_restore(db, snap)
    now = _tree_state(roots["b"])
    for rel in sorted(set(now) - set(files)):
        (roots["b"] / rel).unlink(missing_ok=True)
    for rel, sha in files.items():
        if now.get(rel) != sha:
            (roots["b"] / rel).write_bytes((roots["a_moved"] / rel).read_bytes())
    try:
        from zjnote.core import memo
        memo.invalidate("fs:survey_runs")
        memo.invalidate("survey:slugs")
    except Exception:                                        # noqa: BLE001
        pass


# 本文件的库**全部自建**（tmp_path 下的 old/new），不读 ZJNOTE_HOME 指向的真库。
#
# ⚠️ 已知成本：`conftest` 的会话级 `_guard_real_library`（真库 1.3 GB 指纹）在本机
# `/mnt/e`（9p）上每次 setup/teardown ≈85 s，本文件 17 个用例 ≈170 s 是**环境开销**，
# 不是用例本身的开销（用例合计 <1 s，见 --durations）。不在本文件里关掉它——真库护栏
# 必须对所有测试生效，不能因为某个文件"自建库"就绕过（P0-6 隔离事故的教训）。
# `settings` 走 `ignore_env=True`，A/B 两个 settings 互不串味：A 的 settings 仍指向
# 已改名的旧根（用于负例：旧根那份库不能凭空"恢复"出内容），B 的 settings 才是迁移后的库。
@pytest.fixture()
def roots(tmp_path, monkeypatch):
    """root A（旧位置）→ **1:1 复制**成 root B → 旧根改名（= 用户把库搬到新目录）。

    关键点：B 的 `data/index.sqlite` 是 A 的**逐字节复制**，所以 DB 里的
    `survey_runs.path` / `survey_outlines.path` 仍然逐字指向旧根 A —— 这正是迁移后
    用户的真实状态（"DB 还指着老地方，文件已经在新地方"）。
    旧根被改名后**文件确实不在了**，因此"绝对路径能打开"不可能把重定位测成假绿。
    """
    monkeypatch.setenv("ZJNOTE_HOME", str(tmp_path))
    monkeypatch.setenv("FAKE_KEY", "test-key")
    a = _make_library(tmp_path / "old" / "Library")
    sa = _settings_for(a, monkeypatch)
    meta = _populate(sa)
    # ★ 迁库：整个库根 1:1 复制到新位置（含 data/index.sqlite 与 notes/）
    b = tmp_path / "new" / "Library"
    shutil.copytree(a, b)
    # ★ 旧根改名 → /old/Library 不再存在（文件只在 B 里）
    moved = tmp_path / "old_moved" / "Library"
    moved.parent.mkdir(parents=True, exist_ok=True)
    a.rename(moved)
    sb = _settings_for(b, monkeypatch)
    assert str(sb.library_root) == str(b) and str(sb.data_dir) == str(b / "data")
    assert not a.exists()                                   # 旧根真的不见了
    assert meta["md_path"].startswith(str(a))                # DB 里是旧根绝对路径（无需改写）
    # 用 B 的**独立连接**核对：DB 里存的仍是旧根路径（不是 settings 拼出来的）
    conn = sqlite3.connect(str(b / "data" / "index.sqlite"))
    try:
        db_path = conn.execute("SELECT path FROM survey_runs WHERE run_id=?",
                               (meta["run_id"],)).fetchone()[0]
        db_outline = conn.execute("SELECT path FROM survey_outlines WHERE slug=?",
                                  (SLUG,)).fetchone()[0]
    finally:
        conn.close()
    assert db_path == meta["md_path"] and db_path.startswith(str(a))
    assert db_outline == meta["outline_path"] and db_outline.startswith(str(a))
    return {"a": a, "a_moved": moved, "b": b, "sa": sa, "sb": sb,
            "meta": meta, "db_path": db_path, "db_outline": db_outline}


# ---------------------------------------------------------------------------
# ① resolve_stored_path 的四类输入
# ---------------------------------------------------------------------------

def test_resolve_empty_path_is_empty(roots):
    p = runs.resolve_stored_path(roots["sb"], "")
    # 空输入不落成任何真实目录：Path("") 在 py<3.12 上 str() 是 "."，语义相同
    assert str(p).strip(".") == ""
    assert str(runs.resolve_stored_path(roots["sb"], None)).strip(".") == ""
    assert not (roots["sb"].library_root / p).is_file()
    st = runs.path_status(roots["sb"], "")
    assert st["empty"] and st["missing"] is False      # 空 ≠ missing（保持原语义）


def test_resolve_existing_absolute_path_untouched(roots):
    real = Path(roots["meta"]["md_path"])
    real_in_b = roots["b"] / real.relative_to(roots["a"])
    p = runs.resolve_stored_path(roots["sb"], str(real_in_b))
    assert p == real_in_b                               # 存在就原样返回，不做任何改写
    st = runs.path_status(roots["sb"], str(real_in_b))
    assert st["exists"] and not st["relocated"] and not st["missing"]


def test_resolve_relocates_old_root_absolute_path(roots):
    old = str(roots["meta"]["md_path"])                 # 旧根下的绝对路径
    assert not Path(old).exists()                       # 迁移"真的发生了"：旧根里没有这个文件
    p = runs.resolve_stored_path(roots["sb"], old)
    assert p.is_file()
    assert p == roots["b"] / Path(old).relative_to(roots["a"])
    st = runs.path_status(roots["sb"], old)
    assert st["exists"] and st["relocated"] and not st["missing"]


def test_resolve_returns_original_when_nothing_found(roots):
    ghost = str(roots["a"] / "notes" / "surveys" / "history" / SLUG / "v999-nope.md")
    p = runs.resolve_stored_path(roots["sb"], ghost)
    assert str(p) == ghost                              # 找不到 → 原样返回（由调用方判 missing）
    st = runs.path_status(roots["sb"], ghost)
    assert st["missing"] and not st["exists"]


def test_resolve_is_idempotent(roots):
    old = str(roots["meta"]["md_path"])
    once = runs.resolve_stored_path(roots["sb"], old)
    twice = runs.resolve_stored_path(roots["sb"], str(once))
    assert once == twice


def test_helper_shared_by_outline_store(roots):
    old = str(roots["meta"]["outline_path"])
    assert (outline_store.resolve_stored_path(roots["sb"], old)
            == runs.resolve_stored_path(roots["sb"], old))
    assert outline_store.resolve_stored_path(roots["sb"], "") == Path("")


# ---------------------------------------------------------------------------
# ② 跨根读取：run / 正文 / 历史 / 选用 / 大纲
# ---------------------------------------------------------------------------

def test_get_run_keeps_db_path_but_exposes_resolved(roots):
    rid = roots["meta"]["run_id"]
    got = runs.get_run(roots["sb"], rid)
    assert got is not None
    assert got["path"] == roots["meta"]["md_path"]      # DB 原值不改（兼容旧库/旧测试）
    assert got["path_raw"] == roots["meta"]["md_path"]
    assert got["path_relocated"] is True
    assert got["path_exists"] is True
    assert Path(got["path_resolved"]).is_file()
    assert str(Path(got["path_resolved"])).startswith(str(roots["b"]))


def test_read_md_after_migration_returns_body(roots):
    got = runs.get_run(roots["sb"], roots["meta"]["run_id"])
    body = runs.read_md(roots["sb"], got)
    assert "共封装光学" in body and "35%" in body
    assert not body.startswith("---")                   # frontmatter 已剥
    assert "# " in body[:40]                            # 正文（不是只有 frontmatter）


def test_history_lists_migrated_run(roots):
    rows = runs.history(roots["sb"], SLUG)
    assert [r["run_id"] for r in rows] == [roots["meta"]["run_id"]]
    assert "共封装光学" in runs.read_md(roots["sb"], rows[0])
    # 迁移命中：DB 原值指向旧根，但列表/正文都来自新根
    assert rows[0]["path"] == roots["meta"]["md_path"]          # DB 原值不改
    assert rows[0]["path_relocated"] is True
    assert str(Path(rows[0]["path_resolved"]).resolve()).startswith(str(roots["b"]))


def test_current_and_list_slugs_count_migrated_runs(roots):
    cur = runs.current(roots["sb"], SLUG)
    assert cur is not None and cur["path_relocated"] is True
    slugs = {d["slug"]: d for d in runs.list_slugs(roots["sb"])}
    assert slugs[SLUG]["runs"] == 1                     # DB 指着旧根，但版本要算"能点开"


def test_choose_copies_body_to_new_root(roots):
    rid = roots["meta"]["run_id"]
    dst = roots["sb"].surveys_dir / f"{SLUG}.md"
    if dst.is_file():
        dst.unlink()                                   # 从"没有当前版本"的状态开始
    assert runs.choose(roots["sb"], rid) is True

    assert dst.is_file()
    assert "共封装光学" in dst.read_text(encoding="utf-8")   # 没被静默写成空文件


def test_outline_reads_after_migration(roots):
    got = outline_store.current(roots["sb"], SLUG)
    assert got is not None
    assert got["outline"]["narrative"].startswith("从功耗动机出发")   # DB 里的 JSON 本身可读
    assert got["path_relocated"] is True
    assert got["path_exists"] is True
    assert Path(got["path"]).is_file()
    assert got["path_raw"] == roots["meta"]["outline_path"]           # 原值保留
    assert got["source"] == "user"          # 从快照 JSON 读 source：迁移后也要读得到
    # 统一入口 `get` 同样能读到
    assert outline_store.get(roots["sb"], SLUG)["outline"] == got["outline"]


def test_outline_resolves_raw_path(roots, restore_paths):
    """`raw_path` 同样是绝对路径（LLM 原始输出留证），迁移后要能重定位。"""
    verdict = roots["b"] / "data" / "qa" / "outline_raw" / f"{SLUG}.txt"
    verdict.parent.mkdir(parents=True, exist_ok=True)
    verdict.write_text("RAW OUTLINE", encoding="utf-8")
    old = str(roots["a"] / "data" / "qa" / "outline_raw" / f"{SLUG}.txt")
    conn = sqlite3.connect(str(roots["b"] / "data" / "index.sqlite"))
    try:
        conn.execute("UPDATE survey_outlines SET raw_path=? WHERE slug=?", (old, SLUG))
        conn.commit()
    finally:
        conn.close()
    got = outline_store.current(roots["sb"], SLUG)
    assert got["raw_path"] == str(verdict)
    assert got["raw_path_raw"] == old


# ---------------------------------------------------------------------------
# ③ 什么都不在：明确 missing，不抛未捕获异常、不伪造
# ---------------------------------------------------------------------------

def test_missing_in_both_roots_reports_missing(roots, restore_paths):
    ghost = str(roots["a"] / "notes" / "surveys" / "history" / SLUG / "v007-gone.md")
    conn = sqlite3.connect(str(roots["b"] / "data" / "index.sqlite"))
    try:
        conn.execute("UPDATE survey_runs SET path=? WHERE run_id=?", (ghost, roots["meta"]["run_id"]))
        conn.commit()
    finally:
        conn.close()
    got = runs.get_run(roots["sb"], roots["meta"]["run_id"])
    assert got["path_missing"] is True
    assert got["path_exists"] is False
    assert got["path"] == ghost                          # 原值不改
    assert runs.read_md(roots["sb"], got) == ""          # 空正文，**不是**伪造内容
    assert [r["run_id"] for r in runs.history(roots["sb"], SLUG)] == []   # 不列假版本
    assert runs.list_slugs(roots["sb"])[0]["runs"] == 0
    # choose 的 DB 侧状态照旧（用户点了就是点了），但不会写出伪造/空正文
    dst = roots["sb"].surveys_dir / f"{SLUG}.md"
    before = dst.read_bytes() if dst.is_file() else None
    assert runs.choose(roots["sb"], roots["meta"]["run_id"]) is True
    assert (dst.read_bytes() if dst.is_file() else None) == before


def test_outline_missing_snapshot_does_not_lie(roots, restore_paths):
    ghost = str(roots["a"] / "notes" / "surveys" / "outlines" / SLUG / "20770101T000000-000.json")
    conn = sqlite3.connect(str(roots["b"] / "data" / "index.sqlite"))
    try:
        conn.execute("UPDATE survey_outlines SET path=? WHERE slug=?", (ghost, SLUG))
        conn.commit()
    finally:
        conn.close()
    got = outline_store.current(roots["sb"], SLUG)
    assert got["path"] == ghost and got["path_exists"] is False
    # 大纲**内容**来自库里的 outline_json（迁移不影响）；快照文件没了只影响 path/source
    assert got["outline"] == OUTLINE
    assert got["source"] == "llm"        # 读不到快照 → 既有兜底 llm（不编造 user）


# ---------------------------------------------------------------------------
# ④ 幂等 + 不修改用户文件 / DB 原值
# ---------------------------------------------------------------------------

def test_repeated_reads_are_idempotent_and_readonly(roots):
    rid = roots["meta"]["run_id"]
    b = roots["b"]
    md = b / Path(roots["meta"]["md_path"]).relative_to(roots["a"])
    oj = b / Path(roots["meta"]["outline_path"]).relative_to(roots["a"])
    snap = {p: _sha(p) for p in (md, oj)}
    db_before = (b / "data" / "index.sqlite").read_bytes()

    seen = []
    for _ in range(3):
        got = runs.get_run(roots["sb"], rid)
        body = runs.read_md(roots["sb"], got)
        hist = runs.history(roots["sb"], SLUG)
        cur = runs.current(roots["sb"], SLUG)
        out = outline_store.current(roots["sb"], SLUG)
        seen.append((body, got["path_resolved"], tuple(r["run_id"] for r in hist),
                     cur["path_resolved"], out["path"]))
    assert len(set(seen)) == 1                          # 反复调用结果完全一致

    # 用户文件字节未变
    assert {p: _sha(p) for p in snap} == snap
    # DB 的 path 字段没被"顺手修好"（本轮只改读取解析）
    got = runs.get_run(roots["sb"], rid)
    assert got["path"] == roots["meta"]["md_path"]
    out = outline_store.current(roots["sb"], SLUG)
    assert out["path_raw"] == roots["meta"]["outline_path"]
    # 读路径不写库（WAL 模式下主库文件字节应不变；若被 checkpoint 触碰则至少 path 字段不变，见上）
    assert (b / "data" / "index.sqlite").read_bytes() == db_before


def test_no_backup_cli_added(roots):
    """用户已确认**不新增 backup/restore CLI**：本轮交付只有读取解析 + 测试。"""
    import zjnote.survey.cli as scli
    names = " ".join(getattr(scli, "__all__", []) or []) + " " + (scli.__doc__ or "")
    assert "backup" not in names.lower() and "restore" not in names.lower()
    # 也不该冒出一个 run 级别的备份落盘目录
    assert not (roots["b"] / "data" / "survey_backup").exists()
