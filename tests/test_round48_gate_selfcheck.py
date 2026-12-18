"""P1-10a：`qa tasks` 门自身缺陷的回归测试（"门禁也会说谎"）。

背景（R48 基线实测，v1.45.1 worktree + 真库）：`qa tasks` 的 8 条红里有 3 条是**门自己的问题**：
  ① W21–W26 整组报 `UnboundLocalError: cannot access local variable 'labels'` —— 门禁自己崩了，
     而且一个 NameError 把 W23–W26 四个门的 row 一起吞掉（只看得到一条红，看不出"四门没跑"）；
  ② W52 把"近 7 天没有推荐数据"（用户还没点批量入库）判成红 —— 前置数据缺失 ≠ 链路缺陷；
  ③ W71 在 worktree 里读不到 `data/recommend/classics/anchors.json`（数据产物在真库、不在代码根）
     → 把"环境里没锚点"判成"兜底机制坏了"的红。

这份测试锁住修复后的语义，**不允许**顺手放宽真判据：
  · 前置数据缺失 → 显式 `skipped`（带原因 + 复跑命令，进入 result["skipped"] 计数，不许静默）；
  · 有数据但结果不对 → 仍然红。
全部离线、零模型调用；W22/W71 用临时库，不碰真库写。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / ".pylibs"))

from zjnote.config import load_settings          # noqa: E402
from zjnote.qa import tasks as T                # noqa: E402


# ---------------------------------------------------------------------------
# 辅助：临时库 + 数据产物
# ---------------------------------------------------------------------------

def _tmp_settings(tmp_path: Path):
    s = load_settings(root=tmp_path, ignore_env=True)
    s.ensure_dirs()
    return s


def _write_audit(s, rows: list[dict], *, labels: dict | None = None,
                 name: str = "audit9.json") -> Path:
    cols = Path(s.data_dir) / "qa" / "cols"
    cols.mkdir(parents=True, exist_ok=True)
    p = cols / name
    p.write_text(json.dumps({"rows": rows}, ensure_ascii=False), encoding="utf-8")
    if labels is not None:
        (cols / "labels.json").write_text(json.dumps({"labels": labels}, ensure_ascii=False),
                                          encoding="utf-8")
    return p


# ---------------------------------------------------------------------------
# ① W21–W26 的 UnboundLocalError（W22 就是崩点）
# ---------------------------------------------------------------------------

def test_w22_missing_audit_skips_instead_of_unboundlocal(tmp_path, monkeypatch) -> None:
    """无审计文件（=基线 worktree 的情形）必须**不再抛 UnboundLocalError**，而是显式 skipped。

    原实现里 `labels` 只在 `if audit_files:` 分支里赋值，却在分支外 `len(labels)`——
    没有审计文件时直接 NameError，连带 W23–W26 全部无声消失。
    """
    s = _tmp_settings(tmp_path)
    # 只留临时库这一个候选根（否则会回退到真库的审计产物，测不到"无文件"分支）
    monkeypatch.setattr(T, "_data_roots", lambda settings=None: [Path(s.data_dir)])
    row, fails = T.w22_check(s)                 # ← 旧代码在这里抛 UnboundLocalError
    assert fails == [], fails
    assert row["gate"] == "W22"
    assert row["accuracy"] is None
    assert row["labeled"] == 0
    assert row.get("skipped"), "前置数据缺失必须是显式 skipped（不许静默通过）"
    assert "audit" in row["skipped"]
    assert "qa tasks" in row["skipped"]          # 必须带可复跑命令


def test_w22_accuracy_still_measured_and_strict(tmp_path, monkeypatch) -> None:
    """审计产物在 → 照旧量准确率；<98% 照旧判红（修复不许放宽判据）。"""
    s = _tmp_settings(tmp_path)
    monkeypatch.setattr(T, "_data_roots", lambda settings=None: [Path(s.data_dir)])
    # 3 行：d1 一致 / d2 人工标签纠正后一致 / d3 一致 → 1.0
    _write_audit(s, [
        {"doc": "d1", "page": 1, "ours": "one", "fitz": "one"},
        {"doc": "d2", "page": 2, "ours": "two", "fitz": "one"},
        {"doc": "d3", "page": 3, "ours": "one", "fitz": "one"},
    ], labels={"d2|2": {"kind": "two"}})
    row, fails = T.w22_check(s)
    assert fails == [], fails
    assert row["accuracy"] == 1.0
    assert row["judged"] == 3
    assert row["labeled"] == 1

    # 换一份"我们判错"的审计：2/2 不一致 → 0.0 → 必须红
    _write_audit(s, [
        {"doc": "d1", "page": 1, "ours": "one", "fitz": "two"},
        {"doc": "d2", "page": 2, "ours": "one", "fitz": "two"},
    ], name="audit10.json")
    row, fails = T.w22_check(s)
    assert row["accuracy"] == 0.0
    assert any("W22 栏判定准确率" in f for f in fails), fails


def test_w22_empty_audit_is_red_not_silent(tmp_path, monkeypatch) -> None:
    """审计文件在但没有任何可判定行（产物坏了）→ 红，不能降级成 skipped。"""
    s = _tmp_settings(tmp_path)
    monkeypatch.setattr(T, "_data_roots", lambda settings=None: [Path(s.data_dir)])
    _write_audit(s, [{"doc": "d1", "page": 1, "ours": "", "fitz": ""}])
    row, fails = T.w22_check(s)
    assert row["accuracy"] is None
    assert not row.get("skipped")
    assert any("没有可判定的行" in f for f in fails), fails


# ---------------------------------------------------------------------------
# ② W52：前置数据缺失 → skipped；有数据没入库 → 红
# ---------------------------------------------------------------------------

def test_w52_missing_recommend_data_is_skipped() -> None:
    """近 7 天一期推荐都没有（基线实测就是这种）→ skipped + 原因 + 复跑命令，不算失败。"""
    row, fails = T.w52_verdict({"days": 7, "runs": 0, "recommended": 0,
                                "samples": [], "ok": [], "bad": []})
    assert fails == [], fails
    assert row["gate"] == "W52"
    assert row.get("skipped"), "前置数据缺失必须显式 skipped"
    assert "推荐" in row["skipped"] and "qa tasks" in row["skipped"]
    assert row["recommended"] == 0


def test_w52_data_present_but_nothing_ingested_is_red() -> None:
    """有推荐数据却一条都没入库 → 仍判红（推荐→导入链路断了，判据不放宽）。"""
    row, fails = T.w52_verdict({"days": 7, "runs": 2, "recommended": 9,
                                "samples": [], "ok": [], "bad": []})
    assert not row.get("skipped"), "有数据时不许跳过"
    assert any("一条都没入库" in f for f in fails), fails


def test_w52_incomplete_ingest_is_red() -> None:
    """已入库但条目缺 PDF/笔记/分类 → 红（原判据原样保留）。"""
    row, fails = T.w52_verdict({"days": 7, "runs": 1, "recommended": 3,
                                "samples": [{"arxiv": "2501.00001", "why": "无PDF"}],
                                "ok": [], "bad": ["2501.00001:ml.moe/x[无PDF]"]})
    assert not row.get("skipped")
    assert any("不完整" in f for f in fails), fails


# ---------------------------------------------------------------------------
# ③ W71：锚点清单缺失 → skipped；锚点在但兜底坏 → 红
# ---------------------------------------------------------------------------

def test_w71_missing_anchor_is_skipped(monkeypatch) -> None:
    """读不到 anchors.json（worktree 假红的根因）→ skipped，原因点名缺什么 + 怎么补。"""
    monkeypatch.setattr(T, "_w71_anchor_file", lambda settings=None: None)
    row, fails = T.w71_check()
    assert fails == [], fails
    assert row["gate"] == "W71"
    assert row.get("skipped"), "锚点前置数据缺失必须显式 skipped"
    assert "anchors.json" in row["skipped"]
    assert "anchor_list_build.py" in row["skipped"]     # 补数据的准确命令
    assert "qa tasks" in row["skipped"]                 # 可复跑命令
    # 机制类断言仍然真跑过（不是靠"跳过"掩盖）
    assert row["in"] is True and row["not_lib"] is True and row["not_seen"] is True


def test_w71_with_anchor_keeps_strict_degraded_judgement(monkeypatch) -> None:
    """锚点在 → 断网兜底必须真的生效（degraded_ok=True），否则红。"""
    src = T._w71_anchor_file()
    if src is None:                                     # worktree（无 data/）里没有锚点 → 本条不适用
        pytest.skip("当前树没有 data/recommend/classics/anchors.json（worktree），跳过")
    row, fails = T.w71_check()
    assert fails == [], fails
    assert "skipped" not in row
    assert row["degraded_ok"] is True
    assert row["fallback"], "断网兜底没有给出任何锚点"


# ---------------------------------------------------------------------------
# ④ 数据产物路径口径 & W46 选材（worktree 假红的根因）
# ---------------------------------------------------------------------------

def test_data_roots_prefer_library_data_dir(tmp_path) -> None:
    """数据产物先看真库 data_dir，再退代码根 data/（worktree 里两者不同）。"""
    s = _tmp_settings(tmp_path)
    roots = T._data_roots(s)
    assert roots[0] == Path(s.data_dir).resolve()
    assert (ROOT / "data").resolve() in roots


def test_find_data_reads_from_library_data_dir(tmp_path) -> None:
    """`_find_data` 必须能从**库根**取到产物（旧实现写死代码根）。"""
    s = _tmp_settings(tmp_path)
    d = Path(s.data_dir) / "qa"
    d.mkdir(parents=True, exist_ok=True)
    f = d / "repro-flash.json"
    f.write_text("{}", encoding="utf-8")
    assert T._find_data(s, "qa", "repro-flash.json") == f


def test_w46_members_use_in_library_doc_ids() -> None:
    """W46 成员必须是库内真实 doc_id：固定样本解析不到就退到库内论文（并记原因）。"""
    papers = [{"doc_id": "ml.efficiency/2609.30998"}, {"doc_id": "ml.hardware/2609.13585"}]
    # 真工作区：迁移映射可用 → 固定样本就是库内 id，行为与旧实现一致
    mem, note = T._w46_members(papers, ["ml.efficiency/2609.30998", "ml.hardware/2609.13585"])
    assert mem == ["ml.efficiency/2609.30998", "ml.hardware/2609.13585"]
    assert note == ""
    # worktree：映射表读不到 → _fix_doc 原样返回旧 id（库里没有）→ 退到库内论文
    mem, note = T._w46_members(papers, ["dc-network/2609.30998", "model-perf/2609.13585"])
    assert mem == ["ml.efficiency/2609.30998", "ml.hardware/2609.13585"]
    assert "迁移映射" in note
    # 库内一篇都没有 → 空 + 调用方 skipped
    mem, _ = T._w46_members([], ["dc-network/2609.30998"])
    assert mem == []


def test_w46_legacy_ids_yield_no_slice_and_library_ids_do(tmp_path) -> None:
    """W46 假红的机制级复现（隔离临时库）：旧 doc_id 成员 → 没有 col-- 切片；库内真实 id → 有。

    这就是基线那条 "W46 手动分类没有生成 col-- 切片" 的真实成因：成员 doc_id 是**迁移前**的，
    `build_slices()` 用当前 doc_id 匹配 → 解析 0 篇 → 切片被 `if not ps: continue` 跳过。
    """
    from zjnote import collect
    from zjnote.core import store
    from zjnote.survey import slices as sl

    for dom, pid, title in (("ml.efficiency", "2609.30998", "Paper A"),
                            ("ml.hardware", "2609.13585", "Paper B")):
        d = tmp_path / "papers" / dom / pid
        d.mkdir(parents=True)
        (d / "meta.json").write_text(json.dumps({"id": pid, "title": title, "domain": dom}),
                                     encoding="utf-8")
    s = _tmp_settings(tmp_path)
    store.migrate(s, store.connect(s))
    papers = sl.load_papers(s)
    assert [p["doc_id"] for p in papers] == ["ml.efficiency/2609.30998",
                                            "ml.hardware/2609.13585"]
    slug = collect.create(s, "验收临时分类 W46", note="n", prompt="p")["slug"]
    try:
        # ① 旧实现：成员是迁移前 doc_id（库里没有）→ 不应出现 col-- 切片
        collect.add_docs(s, slug, ["dc-network/2609.30998", "model-perf/2609.13585"])
        cols = [x["slug"] for x in sl.build_slices(s, papers, s.survey)
                if x["slug"].startswith("col--")]
        assert cols == [], cols
        # ② 修复后：成员换成库内真实 doc_id → 切片正常生成，2 篇论文都在
        collect.remove_docs(s, slug, ["dc-network/2609.30998", "model-perf/2609.13585"])
        mem, note = T._w46_members(papers, ["dc-network/2609.30998", "model-perf/2609.13585"])
        collect.add_docs(s, slug, mem)
        tgt = [x for x in sl.build_slices(s, papers, s.survey)
               if x["slug"] == f"col--{slug}"]
        assert tgt and len(tgt[0]["papers"]) == 2, tgt
        assert "迁移映射" in note
    finally:
        collect.delete(s, slug)


def test_latest_accept_summary_is_latest_not_hardcoded(tmp_path, monkeypatch) -> None:
    """W28 不许再写死 accept 1.14.0：必须在库里挑**最新一期**的 summary.json。"""
    s = _tmp_settings(tmp_path)
    monkeypatch.setattr(T, "_data_roots", lambda settings=None: [Path(s.data_dir)])
    assert T._latest_accept_summary(s) is None          # 一期都没有 → 调用方记 skipped
    acc = Path(s.data_dir) / "qa" / "accept"
    for ver in ("1.14.0", "1.44.7"):
        d = acc / ver
        d.mkdir(parents=True)
        (d / "summary.json").write_text(json.dumps({"version": ver, "peak_rss_mb": 197,
                                                    "max_load": 0.38}), encoding="utf-8")
    latest = T._latest_accept_summary(s)
    assert latest is not None and latest.parent.name == "1.44.7", latest


# ---------------------------------------------------------------------------
# ⑤ skipped 计数可见（report 里不许静默）
# ---------------------------------------------------------------------------

def test_report_markdown_surfaces_skipped() -> None:
    result = {"pass": True,
              "rows": [{"gate": "W52", "skipped": "数据前置缺失：近 7 天没有推荐记录"},
                       {"gate": "W23", "jobs": 5, "fat": 0}],
              "skipped": ["W52：数据前置缺失：近 7 天没有推荐记录"],
              "failures": []}
    md = T.report_markdown(result)
    assert "SKIPPED" in md
    assert "跳过项" in md
    assert "W52" in md


# ---------------- P1-10b：W36 路由自检的崩溃恢复（2026-12-07 事故） ----------------
def test_w36_recovery_restores_stale_probe(tmp_path, monkeypatch):
    """上次 W36 被 kill 留下 `.w36-restore.json` → 下次开场必须自动还原 routes.ask。

    现场事故：20:57 门禁写入 probe-profile 后被 kill，`zjnote.json` 的 routes.ask 污染，
    快照 S7a 的 providers/settings 两条路由因此变红。
    """
    from types import SimpleNamespace

    from zjnote import settings_store as SS
    from zjnote.qa import tasks as T

    cfg = {"routes": {"ask": {"profile": "probe-profile", "model": "probe-model-021",
                              "thinking": "low", "max_tokens": 3000}}}
    monkeypatch.setattr(SS, "read_config", lambda: json.loads(json.dumps(cfg)))
    monkeypatch.setattr(SS, "write_config", lambda c: cfg.update(json.loads(json.dumps(c))))

    s = SimpleNamespace(library_root=tmp_path)
    rec = T._w36_recovery_path(s)
    rec.write_text(json.dumps({"ask": {"profile": "nanhuinfer", "model": "Kimi-K3",
                                       "thinking": "high", "max_tokens": 3000}}),
                   encoding="utf-8")

    note = T._w36_recover(s)
    assert "恢复" in note
    assert cfg["routes"]["ask"]["profile"] == "nanhuinfer"
    assert cfg["routes"]["ask"]["model"] == "Kimi-K3"
    assert not rec.exists(), "恢复文件消费后必须删除"
    # 幂等：第二次没有恢复文件 → 空说明、配置不变
    assert T._w36_recover(s) == ""
    assert cfg["routes"]["ask"]["profile"] == "nanhuinfer"
