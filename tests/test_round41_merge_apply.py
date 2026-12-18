"""第四十一轮（v1.41.0）B8 / B49-b 回归：`survey.merge.apply` 的两条硬约束。

背景（实测事故）：
  · `tax__computer_science` 的 intro 提案只有 **149 字**，而当前版本引言 **1,436 字**；
    `apply` 直接整节覆盖 ⇒ 用户点"接受"后引言只剩一小段，综合分 84.8 → 66.78。
  · `compile_slice(only_sections=[intro,timeline,reps,outlook])` 只产出那几节 + refs，
    于是 base 里 `groups`（子主题·按大纲）这类"不由编译产出"的节被**整节丢掉**。

本测试用**内存 sqlite + 打桩模块**把 `apply` 的两条约束钉死，不碰真库：
  ① 新版本的 `sections` 必须是 base 的**超集**（缺的从 base 继承）；
  ② 比当前章节短于 40% 的提案必须被**质量闸挡下**，并给出可读原因（不能静默生效）。
"""
from __future__ import annotations

import json
import sqlite3

import pytest


@pytest.fixture()
def fake_env(monkeypatch):
    """造一个只含 survey_changes 的内存库，并把 apply 依赖的外部模块全部打桩。"""
    from zjnote.survey import merge as merge_mod

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE survey_changes (entry_id TEXT PRIMARY KEY, run_id TEXT, slug TEXT,"
        " section TEXT, change_type TEXT, decision TEXT, decided_at TEXT, proposal_json TEXT)")
    conn.commit()

    base_sections = {
        "intro": "甲" * 1400,            # 长引言（LLM 写的）
        "timeline": "乙" * 600,
        "reps": "丙" * 300,
        "outlook": "丁" * 800,
        "refs": "戊" * 200,
        "groups": "己" * 700,            # 只存在于 base、不由编译产出
    }
    base = {"run_id": "r-base", "seq": 1, "sections": base_sections,
            "profile": "p", "model": "m"}

    monkeypatch.setattr(merge_mod.runs_mod, "current", lambda *a, **k: base, raising=False)

    class _Res:
        def __init__(self):
            self.sections = {"intro": "（骨架引言）", "timeline": "（骨架脉络）",
                             "reps": "（骨架代表）", "outlook": "（骨架小结）", "refs": "（骨架参考）"}
            self.markdown = "# 标题\n\n正文"
            self.allowed = ["k1"]
            self.problems = []
            self.info = {}

    def _fake_compile(settings, s, **kw):
        return _Res()

    monkeypatch.setattr(merge_mod.compile_mod, "compile_slice", _fake_compile, raising=False)
    monkeypatch.setattr(merge_mod.slices_mod, "load_papers", lambda *a, **k: [], raising=False)
    monkeypatch.setattr(merge_mod.slices_mod, "build_slices",
                        lambda *a, **k: [{"slug": "tax__demo", "title": "演示",
                                          "papers": [{"ckey": "c1", "doc_id": "d1"}]}], raising=False)
    monkeypatch.setattr(merge_mod.slices_mod, "fingerprint", lambda *a, **k: "fp", raising=False)
    monkeypatch.setattr(merge_mod.slices_mod, "spec_hash", lambda *a, **k: "sh", raising=False)

    saved: dict = {}

    def _fake_save(settings, **kw):
        saved.update(kw)
        return {"run_id": "r-new", "seq": 2, "sections": kw["sections"], "mode": kw["mode"]}

    monkeypatch.setattr(merge_mod.runs_mod, "save", _fake_save, raising=False)

    class _Compare:
        @staticmethod
        def metrics(md, allowed):
            return {"score": 70.0, "score_sub": {}}

    monkeypatch.setattr(merge_mod, "compare", _Compare, raising=False)

    class _Settings:                     # 只给 apply 里用到的两个属性
        survey = {"keep_runs": 5}
        data_dir = None

    return {"conn": conn, "base": base, "saved": saved, "merge": merge_mod,
            "settings": _Settings()}


def _seed(conn, section, text, decision="accepted", run_id="r-base"):
    conn.execute(
        "INSERT INTO survey_changes(entry_id, run_id, slug, section, change_type, decision,"
        " decided_at, proposal_json) VALUES(?,?,?,?,?,?,?,?)",
        (f"e-{section}", run_id, "tax__demo", section, "modify", decision, "2026-11-21T00:00:00",
         json.dumps({"text": text}, ensure_ascii=False)))
    conn.commit()


def test_short_proposal_is_blocked(fake_env):
    """比当前章节短于 40% 的提案必须被挡下，且原因可读。"""
    m, env = fake_env["merge"], fake_env
    _seed(env["conn"], "intro", "短" * 149)          # 149 / 1400 ≈ 10.6%
    res = m.apply(env["settings"], "tax__demo", conn=env["conn"])
    assert res.get("error"), res
    assert "质量闸" in res["error"], res
    assert res.get("skipped") and res["skipped"][0]["section"] == "intro", res
    assert not env["saved"], "被挡下时不应落新版本"


def test_sections_is_superset_of_base(fake_env):
    """合法提案应用后，新版本 sections 必须覆盖 base 的全部键（含 groups）。"""
    m, env = fake_env["merge"], fake_env
    good = "新" * 1000                                # 1000 / 1400 ≈ 71%，合法重写
    _seed(env["conn"], "intro", good)
    res = m.apply(env["settings"], "tax__demo", conn=env["conn"])
    assert res.get("run"), res
    new_secs = env["saved"]["sections"]
    missing = set(env["base"]["sections"]) - set(new_secs)
    assert not missing, f"增量版丢了这些节：{sorted(missing)}"
    assert new_secs["intro"] == good, "被接受的提案必须覆盖原节"
    assert new_secs["groups"] == env["base"]["sections"]["groups"], "未改动章节必须逐字继承"
    assert new_secs["timeline"] == env["base"]["sections"]["timeline"]
    assert env["saved"]["mode"] == "incremental"
    assert env["saved"]["parent_run"] == "r-base"


def test_markdown_matches_sections(fake_env):
    """落库的 markdown 必须与 sections 一致（页面读 sections、导出读 markdown，不许打架）。

    实测事故：v023 的 md 里找不到 `groups`(5,526 字)，`outlook` 还是骨架 166 字。
    """
    m, env = fake_env["merge"], fake_env
    _seed(env["conn"], "intro", "新" * 1000)
    res = m.apply(env["settings"], "tax__demo", conn=env["conn"])
    assert res.get("run"), res
    md = env["saved"]["markdown"]
    secs = env["saved"]["sections"]
    for k in ("intro", "timeline", "reps", "outlook", "groups"):
        head40 = str(secs.get(k) or "")[:40]
        assert head40 and head40 in md, f"markdown 里找不到 {k} 的内容开头"
    assert "## 参考文献" in md
    # groups 存在 ⇒ 必须是五节编号（含「二、子主题（按大纲）」）
    assert "## 二、子主题（按大纲）" in md
