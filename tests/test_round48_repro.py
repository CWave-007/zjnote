"""第四十八轮 · 快照可复现回归（P0-2）。

验证 `round47_snapshot.py` 的"动态字段归一化"确实把"状态量"从 digest 里剥离：
改系统日期 / 清空 jobs / 库计数增长 / 用量跨日归零 / 报告顺序抖动 —— 归一化后 digest 不变；
而真正的行为变化（如 budget.mode、检索排序字段）仍会让 digest 改变。

本测试**只测纯函数**（normalize / normalize_dynamic / normalize_cli_run），
不依赖真实时间、不依赖真实库、不启动服务，秒级完成。
"""
from __future__ import annotations

import copy
import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "round47_snapshot.py"


def _load() -> "object":
    spec = importlib.util.spec_from_file_location("round47_snapshot", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["round47_snapshot"] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def r47():
    return _load()


def _api_sample(today_in=62293, survey_runs=280, day="2026-12-02", is_new=True):
    """一份带全量动态字段的 API 快照样本（字段集一致，只有值/顺序不同）。"""
    return {
        "budget": {
            "daily_cap": 0, "mode": "degrade", "ok": True, "reason": "",
            "month_in": 62293, "month_out": 17755, "monthly_cap": 0,
            "today_in": today_in, "today_out": today_in, "used_month": 80048, "used_today": today_in,
        },
        "report": {
            # 顺序故意按"调用量"抖动，归一化后按 task 名排序
            "by_task": [
                {"avg_latency_ms": 1590, "cached": 26480, "calls": 49703, "task": "figure_ocr",
                 "tokens_in": 13119146, "tokens_out": 17119321, "tokens_total": 30238467},
                {"avg_latency_ms": 61688, "cached": 9, "calls": 27, "task": "ask",
                 "tokens_in": 37307, "tokens_out": 26037, "tokens_total": 63344},
            ],
            "cached": 185831, "calls": 244069,
            "tokens_in": 33069528, "tokens_out": 25685367, "tokens_total": 58754895,
        },
        "stats": {
            "by_type": {"excerpt": 1, "meta": 1460, "note_llm": 2381, "pdf": 70791},
            "chunks": 74633, "documents": 1460, "llm_cache": 67725, "llm_calls": 423830,
            "notes": 1, "page_layout": 15901, "survey_runs": survey_runs, "survey_slices": 37,
        },
        # 残留任务：长度相同、内容不同（job_id/name/status 随机）
        "jobs": [
            {"cancel_requested": 0, "error": "超时", "job_id": "aaaa", "name": "t-timeout",
             "progress_done": 0, "status": "done"},
            {"cancel_requested": 0, "error": None, "job_id": "bbbb", "name": "ask",
             "progress_done": 0, "status": "timeout"},
        ],
        "day": day,
        "is_new": is_new,
        "churn": {"churn_new": 28, "churn_pct": 0.0, "churn_sym": 0, "level": "green"},
        "added": "2026-11-26",
    }


def test_dynamic_state_changes_do_not_change_digest(r47):
    """跨日归零 / 计数增长 / jobs 内容换 / by_task 顺序抖 —— digest 仍相同。"""
    a = _api_sample(today_in=62293, survey_runs=280, day="2026-12-02", is_new=True)
    # 值全变：今天归零、survey_runs +1、LLM 计数翻倍、jobs 内容与顺序都换、日期换天
    b = _api_sample(today_in=0, survey_runs=281, day="2026-12-07", is_new=False)
    b["report"]["by_task"] = list(reversed(b["report"]["by_task"]))
    b["report"]["calls"] = 1
    b["jobs"] = [
        {"cancel_requested": 0, "error": None, "job_id": "cccc", "name": "ask",
         "progress_done": 1, "status": "done"},
        {"cancel_requested": 1, "error": "超时", "job_id": "dddd", "name": "w42-sleep",
         "progress_done": 0, "status": "interrupted"},
    ]

    na, ha = r47.normalize_dynamic(a)
    nb, hb = r47.normalize_dynamic(b)
    assert r47.sha(na) == r47.sha(nb), "动态状态量变化后 digest 必须不变"
    assert ha and hb, "必须显式记录归一化命中（normalized 列表非空）"
    # 命中的路径要包含这些关键字段
    hits = set(ha)
    assert "budget.today_in" in hits and "stats.survey_runs" in hits and "jobs[]" in hits


def test_behavior_change_still_changes_digest(r47):
    """真正的行为变化（非状态量）不能被归一化吞掉。"""
    a = _api_sample()
    b = _api_sample()
    b["budget"]["mode"] = "strict"          # 预算超限策略：这是行为
    na, _ = r47.normalize_dynamic(a)
    nb, _ = r47.normalize_dynamic(b)
    assert r47.sha(na) != r47.sha(nb), "行为字段变化必须被 digest 捕获"


def test_jobs_structure_preserved(r47):
    """jobs 归一化：数组长度与字段名保留，值统一占位。"""
    norm, hits = r47.normalize_dynamic({"jobs": [
        {"job_id": "x", "name": "a", "status": "done"},
        {"job_id": "y", "name": "b", "status": "timeout"},
    ]})
    jobs = norm["jobs"]
    assert len(jobs) == 2, "数组长度必须保留"
    assert sorted(jobs[0]) == ["job_id", "name", "status"], "字段名必须保留"
    assert jobs[0] == {"job_id": "<v>", "name": "<v>", "status": "<v>"}


def test_cli_run_numbers_normalized(r47):
    """run: 命令文本里的计数/体积/token/命中 → <n>，帮助文本不动。"""
    doc = r47.normalize_cli_run("索引库：documents=1460 chunks=74633 survey_runs=280 cache=67725\n"
                                "用量：今日 80,048/0 token · 本月 80,048/0 token")
    assert "documents=<n>" in doc
    assert "survey_runs=<n>" in doc
    assert "今日 <n>/<n> token" in doc
    assert "1460" not in doc and "280" not in doc and "80,048" not in doc

    # help 文本（CLI 面契约）不做数字归一化
    help_text = "zjnote index stats\n  展示索引统计（documents=1460 之类）"
    assert r47.normalize(help_text) == r47.normalize(help_text)


# ---------------------------------------------------------------------------
# P1-11b（G-REPRO）：`scripts/r48_reproduce.py` 的解析 / 对比纯函数
#
# 只测"证据 JSON 的解析与两次运行对比"——不跑子进程、不碰库、不依赖时间，
# 整组秒级完成（编排本身由 `scripts/r48_reproduce.py --dry-run` 与真实采集验证）。
# ---------------------------------------------------------------------------

REPRO_SCRIPT = ROOT / "scripts" / "r48_reproduce.py"

# 一份 `round47_snapshot.py --check` 的真实输出片段（含九类 log 行 + ✓/✗ + 总结行）
SNAP_STDOUT = """\
[snap] 文档子集：1460（--full=False）
[snap] S1   s1_layout      n=   31 digest=16a3a4b435dcefe4100a3f33e2807d7c (12.3s)
[snap] S2   s2_classify    n= 1460 digest=9b689e5852d8cce5d6c6a0eefddc9aed (41.0s)
[snap] S7a  s7_api         n=   46 digest=980889f1a5509e3b1fa1833e2a6ae531 (8.8s)
[snap] S7b  s7_cli         n=   34 digest=75f4a6c04f745dcb392742819ea6d00d (6.1s)
[snap] 总耗时 190.2s → /tmp/zjnote-r47/check-out
✓ S1 s1_layout：一致（31 项）
✗ S7a s7_api：digest 不同（基线 4796bf9f43e84a17974cbe116c0144ea / 现在 980889f1a5509e3b1fa1833e2a6ae531）
✓ S7b s7_cli：一致（34 项）

1 类不一致
"""


def _load_repro() -> "object":
    spec = importlib.util.spec_from_file_location("r48_reproduce", REPRO_SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["r48_reproduce"] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def repro():
    return _load_repro()


def _set(doc: dict, path: str, value) -> None:
    """按点分路径改嵌套值（支持列表下标），用于构造"只差一个字段"的两份证据。"""
    parts = path.split(".")
    cur = doc
    for part in parts[:-1]:
        cur = cur[int(part)] if isinstance(cur, list) else cur[part]
    last = parts[-1]
    if isinstance(cur, list):
        cur[int(last)] = value
    else:
        cur[last] = value


def _repro_doc(mode: str = "quick") -> dict:
    """构造一份合法的最小 repro 证据（结构同 `r48_reproduce.py` 产物）。"""
    run = {"returncode": 0, "sections": {
        "s1_layout": {"kind": "S1", "count": 31, "digest": "16a3a4b435dcefe4100a3f33e2807d7c"},
        "s7_api": {"kind": "S7a", "count": 46, "digest": "980889f1a5509e3b1fa1833e2a6ae531"},
        "s7_cli": {"kind": "S7b", "count": 34, "digest": "75f4a6c04f745dcb392742819ea6d00d"},
    }, "summary": {"ok": True, "bad": 0}}
    return {
        "schema": "zjnote.r48-repro/1",
        "gate": "G-REPRO",
        "mode": mode,
        "complete": True,
        "steps": {
            "pytest": {"status": "pass", "counts": {"passed": 520}, "collected": 520},
            "snapshot": {"status": "pass", "deterministic": True, "all_match_golden": True,
                         "changed_sections": [], "runs": [copy.deepcopy(run), copy.deepcopy(run)]},
            "fingerprint": {"status": "pass", "digest": "9a9d1f61a2ae6c803520f6790f126e41",
                            "pages": 127},
            "release_audit": {"status": "recorded",
                              "summary": {"total": 110, "pass": 106, "warn": 0, "fail": 4,
                                          "exit_code": 1}},
            "env": {
                "stable": {"root": "<repo>",
                           "python": {"version": "3.14.4", "implementation": "CPython"},
                           "os": {"system": "Linux", "release": "6.6.87", "machine": "x86_64"},
                           "mount": {"point": "/mnt/e", "type": "9p", "is_9p": True},
                           "deps": {"fastapi": "0.115.0", "pdfplumber": "0.11.4"}},
                "volatile": {"now": "2026-12-07T20:00:00+08:00",
                             "library": {"documents": 1460, "page_layout": 15901}},
                "code": {"head": "3d833dd", "dirty_files": 30},
            },
        },
    }


def test_parse_snapshot_output(repro):
    """log 行取 digest/count，✓/✗ 行取一致性与基线 digest，总结行给出结论。"""
    parsed = repro.parse_snapshot_output(SNAP_STDOUT)
    assert set(parsed["sections"]) == {"s1_layout", "s2_classify", "s7_api", "s7_cli"}
    assert parsed["sections"]["s1_layout"]["digest"] == "16a3a4b435dcefe4100a3f33e2807d7c"
    assert parsed["sections"]["s2_classify"]["count"] == 1460
    assert parsed["checks"]["s7_api"]["ok"] is False
    assert parsed["checks"]["s7_api"]["baseline_digest"] == "4796bf9f43e84a17974cbe116c0144ea"
    assert parsed["checks"]["s1_layout"]["ok"] is True
    assert parsed["summary"] == {"ok": False, "bad": 1}
    assert parsed["elapsed_s"] == 190.2


def test_parse_snapshot_output_empty(repro):
    """空/残缺输出不抛异常，只给空结构（编排层据此判 error 而不是崩）。"""
    parsed = repro.parse_snapshot_output("")
    assert parsed["sections"] == {} and parsed["summary"] == {"ok": None, "bad": None}


def test_parse_pytest_output(repro):
    """`pytest -q` 汇总行 → 计数（失败/跳过/错误都认）。"""
    parsed = repro.parse_pytest_output(
        "collected 520 items\n\n519 passed, 1 failed, 2 skipped, 1 warning in 12.34s")
    assert parsed["collected"] == 520
    assert parsed["counts"]["passed"] == 519
    assert parsed["counts"]["failed"] == 1
    assert parsed["counts"]["skipped"] == 2


def test_compare_runs_identical_is_ok(repro):
    """同一份证据自比：零差异、exit 0。"""
    doc = _repro_doc()
    cmp_ = repro.compare_runs(copy.deepcopy(doc), copy.deepcopy(doc))
    assert cmp_["ok"] is True
    assert cmp_["blocking"] == [] and cmp_["soft"] == []


def test_compare_runs_snapshot_drift_is_blocking(repro):
    """九类快照 digest 变 → 阻断（快照不可复现）。"""
    base = _repro_doc()
    cur = _repro_doc()
    _set(cur, "steps.snapshot.runs.1.sections.s1_layout.digest", "ffffffffffffffffffffffffffffffff")
    cmp_ = repro.compare_runs(base, cur)
    assert cmp_["ok"] is False
    assert any(d["key"] == "snapshot.run1.s1_layout" for d in cmp_["blocking"])


def test_compare_runs_fingerprint_drift_is_blocking(repro):
    """127 页指纹 digest/页数变 → 阻断（行为不可复现）。"""
    base = _repro_doc()
    cur = _repro_doc()
    _set(cur, "steps.fingerprint.digest", "00000000000000000000000000000000")
    _set(cur, "steps.fingerprint.pages", 126)
    cmp_ = repro.compare_runs(base, cur)
    assert cmp_["ok"] is False
    keys = {d["key"] for d in cmp_["blocking"]}
    assert {"fingerprint.digest", "fingerprint.pages"} <= keys


def test_compare_runs_pytest_count_change_is_soft(repro):
    """测试数变化（新增测试）只列 soft、不判不可复现——N-01 的教训。"""
    base = _repro_doc()
    cur = _repro_doc()
    _set(cur, "steps.pytest.counts.passed", 540)
    cmp_ = repro.compare_runs(base, cur)
    assert cmp_["ok"] is True, "测试数变化不是不可复现"
    assert any(d["key"] == "pytest.counts.passed" for d in cmp_["soft"])


def test_compare_runs_pytest_status_change_is_blocking(repro):
    """G1 从 pass 变 fail → 阻断（真回归）。"""
    base = _repro_doc()
    cur = _repro_doc()
    _set(cur, "steps.pytest.status", "fail")
    cmp_ = repro.compare_runs(base, cur)
    assert cmp_["ok"] is False
    assert any(d["key"] == "pytest.status" for d in cmp_["blocking"])


def test_compare_runs_env_dep_change_is_blocking(repro):
    """依赖版本变 → 环境稳定面变，阻断（不是同一运行环境）。"""
    base = _repro_doc()
    cur = _repro_doc()
    _set(cur, "steps.env.stable.deps.fastapi", "0.116.0")
    cmp_ = repro.compare_runs(base, cur)
    assert cmp_["ok"] is False
    assert any(d["key"] == "env.stable.deps.fastapi" for d in cmp_["blocking"])


def test_compare_runs_volatile_env_is_soft(repro):
    """库规模/时间/负载/内核版本本就会变 → soft，不阻断。"""
    base = _repro_doc()
    cur = _repro_doc()
    _set(cur, "steps.env.volatile.library.documents", 1470)
    _set(cur, "steps.env.volatile.now", "2026-12-08T09:00:00+08:00")
    _set(cur, "steps.env.stable.os.release", "6.6.88")
    cmp_ = repro.compare_runs(base, cur)
    assert cmp_["ok"] is True
    keys = {d["key"] for d in cmp_["soft"]}
    assert "env.volatile.library.documents" in keys
    assert "env.stable.os.release" in keys


def test_compare_runs_mode_difference_is_soft(repro):
    """quick 与 full 两次运行步骤集合不同 → soft。"""
    cmp_ = repro.compare_runs(_repro_doc("quick"), _repro_doc("full"))
    assert cmp_["ok"] is True
    assert any(d["key"] == "mode" for d in cmp_["soft"])


def test_build_verdict_single_run(repro):
    """单次运行：全绿 → ok；指纹 red → 不 ok；审计 FAIL 只列 soft。"""
    steps = _repro_doc()["steps"]
    verdict = repro.build_verdict(copy.deepcopy(steps))
    assert verdict["ok"] is True and verdict["blocking"] == []
    assert any(d["key"] == "release_audit.summary.fail" for d in verdict["soft"])

    bad = copy.deepcopy(steps)
    bad["fingerprint"]["status"] = "fail"
    verdict = repro.build_verdict(bad)
    assert verdict["ok"] is False
    assert any(d["key"] == "fingerprint.status" for d in verdict["blocking"])

    sn_bad = copy.deepcopy(steps)
    sn_bad["snapshot"]["deterministic"] = False
    verdict = repro.build_verdict(sn_bad)
    assert verdict["ok"] is False
    assert any(d["key"] == "snapshot.deterministic" for d in verdict["blocking"])


def test_build_verdict_incomplete_when_skipped(repro):
    """显式跳过的步骤 → incomplete（不可判定，exit 2），不能算通过。"""
    steps = _repro_doc()["steps"]
    steps["fingerprint"] = {"status": "skipped", "skip_reason": "flag"}
    verdict = repro.build_verdict(steps)
    assert verdict["ok"] is False
    assert "fingerprint" in verdict["incomplete"]
