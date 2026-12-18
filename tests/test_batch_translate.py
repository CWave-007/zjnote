"""批量翻译（v1.30.0 / P4）单测：估算、计划、拒绝、自检与自动暂停、强制重译、任务进度落库。

这些测试**不联网、不调真模型**（FakeLLM），也不写真实库（`indexed` fixture 用临时目录）。
"""
from __future__ import annotations

import json
import sqlite3
import time

import pytest

from zjnote.reading import batch, translate as tr


def _docs(settings) -> list[str]:
    from zjnote.core import store
    conn = store.connect(settings)
    try:
        return [r[0] for r in conn.execute("SELECT doc_id FROM documents ORDER BY doc_id")]
    finally:
        conn.close()


class RecLLM:
    """记录 `chat` 的 kwargs（用来断言 force → use_cache=False）。"""

    def __init__(self, text: str = "译文"):
        self.text = text
        self.calls: list[dict] = []

    def chat(self, task, messages, **kw):
        self.calls.append({"task": task, **kw})
        from tests.conftest import FakeResult
        return FakeResult(self.text)

    def chat_json(self, task, messages, **kw):
        return {}, self.chat(task, messages, **kw)

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


# ---------------------------------------------------------------- 估算
def test_estimate_scales_with_chars_and_blocks():
    a = batch.estimate_tokens(0, 0)
    b = batch.estimate_tokens(3300, 10)
    c = batch.estimate_tokens(6600, 20)
    assert a["tokens"] == 0
    assert 0 < b["tokens"] < c["tokens"]
    # 常量与 docstring 的表一致（改了数就要改文档，反之亦然）
    assert batch.CHARS_PER_TOKEN == 3.3
    assert batch.BLOCK_PROMPT_TOKENS == 167
    assert batch.OUT_RATIO == 0.2725
    assert batch.SAFETY == 1.35
    assert b["tokens_in"] == round(3300 / 3.3 + 10 * batch.BLOCK_PROMPT_TOKENS)
    # 输出 ≈ 输入 × 实测 ratio，再乘安全系数
    assert b["tokens"] == round((b["tokens_in"] + b["tokens_out"]) * batch.SAFETY)


# ---------------------------------------------------------------- 计划
def test_plan_lists_all_pages_when_nothing_translated(indexed):
    settings, _ = indexed
    doc = _docs(settings)[0]
    pl = batch.plan(settings, [doc])
    assert pl["ok"] is True, pl["reason"]
    d = pl["docs"][0]
    assert d["pages_total"] >= 1
    assert d["planned"] == list(range(1, d["pages_total"] + 1))
    assert pl["est"]["tokens"] > 0
    assert pl["totals"]["pages_planned"] == d["pages_total"]


def test_plan_drops_pages_already_translated(indexed):
    settings, _ = indexed
    doc = _docs(settings)[0]
    llm = RecLLM("这是译文")
    tr.translate_and_save(settings, llm, doc, 1)
    pl = batch.plan(settings, [doc])
    d = pl["docs"][0]
    assert 1 not in d["planned"], "已翻过的页不该再进默认批次"


def test_plan_force_covers_all_pages(indexed):
    settings, _ = indexed
    doc = _docs(settings)[0]
    tr.translate_and_save(settings, RecLLM("这是译文"), doc, 1)
    pl = batch.plan(settings, [doc], force=True)
    d = pl["docs"][0]
    assert d["planned"] == list(range(1, d["pages_total"] + 1))
    assert pl["force"] is True


def test_plan_refuses_when_nothing_left(indexed):
    settings, _ = indexed
    doc = _docs(settings)[0]
    llm = RecLLM("这是译文")
    total = batch.pages_total(settings, doc)
    for p in range(1, total + 1):
        tr.translate_and_save(settings, llm, doc, p)
    pl = batch.plan(settings, [doc])
    assert pl["ok"] is False
    assert "没有需要翻译的页" in pl["reason"]


def test_plan_refuses_over_batch_cap(indexed):
    settings, _ = indexed
    doc = _docs(settings)[0]
    settings.translate["batch_max_tokens"] = 5          # 故意调得极小
    pl = batch.plan(settings, [doc])
    assert pl["ok"] is False
    assert "单次批量上限" in pl["reason"]
    assert pl["cap_tokens"] == 5


# ---------------------------------------------------------------- 执行与自检
def test_run_ok_and_progress(indexed):
    settings, _ = indexed
    doc = _docs(settings)[0]
    pl = batch.plan(settings, [doc])
    pages_total = pl["est"]["pages"]
    seen: list[tuple[int, int]] = []
    out = batch.run(settings, RecLLM("这是译文"), pl,
                    on_page=lambda d, t, m: seen.append((d, t)))
    assert out["ok"] is True, out
    assert out["docs"][0]["verdict"] == "ok"
    assert out["pages_done"] == pages_total
    # 进度回调必须走完（前端任务条就靠它）
    assert seen and seen[-1] == (pages_total, pages_total)
    # 归一化几何：sidecar 块 rect 与版面一致 → 没有 geom_bad
    assert out["docs"][0]["geom_bad"] == []


def test_run_detects_empty_translation(indexed):
    settings, _ = indexed
    doc = _docs(settings)[0]
    pl = batch.plan(settings, [doc])
    out = batch.run(settings, RecLLM(""), pl)          # 模型返回空 → 空译
    row = out["docs"][0]
    assert row["verdict"] == "partial"
    assert row["empty"], "空译页必须被点名"


def test_run_pauses_after_consecutive_partials(indexed):
    settings, _ = indexed
    docs = _docs(settings)
    assert len(docs) >= 2
    pl = batch.plan(settings, docs)
    out = batch.run(settings, RecLLM(""), pl, pause_after=2)
    assert out["paused"] == "partial"
    assert "连续 2 篇" in out["paused_reason"]
    assert out["ok"] is False
    assert len(out["docs"]) == 2, "暂停后不许继续翻第三篇"


# ---------------------------------------------------------------- 强制重译
def test_force_bypasses_llm_cache(indexed):
    settings, _ = indexed
    doc = _docs(settings)[0]
    llm = RecLLM("这是译文")
    tr.translate_and_save(settings, llm, doc, 1)
    assert all(c.get("use_cache", True) is True for c in llm.calls)
    llm2 = RecLLM("强制重译的译文")
    tr.translate_and_save(settings, llm2, doc, 1, force=True)
    assert llm2.calls and all(c.get("use_cache") is False for c in llm2.calls)


# ---------------------------------------------------------------- 任务进度落库
def test_jobs_progress_persists(settings):
    from zjnote.api import jobs

    jobs.bind(settings)
    # v1.35.0（P1）：单位必须跟着任务走（批量翻译=页），前端不许自己拼"篇"。
    jid = jobs.submit("batch_translate",
                      lambda: (jobs.progress(3, 7, "批量翻译 3/7 页", unit="页"), "done")[1])
    for _ in range(60):
        time.sleep(0.05)
        j = jobs.get(jid)
        if j and j.get("status") == "done":
            break
    j = jobs.get(jid)
    assert j["status"] == "done"
    assert j["progress_done"] == 3 and j["progress_total"] == 7
    assert "3/7" in (j["progress_msg"] or "")
    assert j["progress_unit"] == "页", "单位没跟着任务走（前端会回落成「篇」= 用户报的 bug）"
    # 瘦身视图（任务条读的就是它）必须带这三个字段
    slim = [x for x in jobs.list_jobs(limit=20) if x["job_id"] == jid]
    assert slim and slim[0]["progress_done"] == 3 and slim[0]["progress_total"] == 7
    assert slim[0]["progress_unit"] == "页"
    # 落库：进程重启后任务条还能显示 X/XX
    conn = sqlite3.connect(str(settings.data_dir / "index.sqlite"))
    conn.row_factory = sqlite3.Row
    try:
        row = conn.execute("SELECT progress_done, progress_total, progress_msg, progress_unit"
                           " FROM jobs WHERE job_id=?", (jid,)).fetchone()
    finally:
        conn.close()
    assert row and row["progress_done"] == 3 and row["progress_total"] == 7
    assert "3/7" in (row["progress_msg"] or "")
    assert row["progress_unit"] == "页", "单位没落库：重启后任务条会退回「篇」"


def test_jobs_table_has_progress_columns(settings):
    """迁移 0012 必须真的把三列建出来（老库升级路径也走 REQUIRED_COLUMNS）。"""
    conn = sqlite3.connect(str(settings.data_dir / "index.sqlite"))
    try:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(jobs)")}
    finally:
        conn.close()
    assert {"progress_done", "progress_total", "progress_msg"} <= cols


def test_estimator_not_under_on_measured_sample():
    """标定样本（ml.efficiency/2605.15284 p1–p2 强制重译：22 块 / 9,018 字符 / 实际 8,152 token）。

    估算器允许高估（安全系数），**不许低估** —— 低估就是"以为很便宜、结果烧掉预算"。
    """
    est = batch.estimate_tokens(9018, 22)["tokens"]
    actual = 8152
    assert est >= actual, f"估算 {est} < 实测 {actual}（低估 = 预算会超）"
    assert est <= actual * 1.6, f"估算 {est} 高估过多（>{1.6}×），会拦掉本来能跑的任务"
