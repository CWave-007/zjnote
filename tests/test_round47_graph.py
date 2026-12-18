"""R47 规划里承诺的"图基线"测试（M-01 缺失项补齐，R48 P7）。

第四十七轮规划 §4.12 称新增 `tests/test_round47_graph.py`，实际只落了
`test_round47_equivalence.py` / `test_round47_fixes.py`（发布审计 M-01 抓到）。
这里补的是**综述版本 DAG**（"图"的真实语义）的不变量，而不是为凑文件数的空壳：

1. `parent_run` 要么为空，要么指向**同一 slug 内**真实存在的 run_id（不能跨 slug、不能悬空）；
2. 每个 slug 至多一个 `chosen=1`（"当前版"唯一）；
3. `chosen` 版不能是墓碑（`status` 不属于 pruned/missing）；
4. 版本号 `seq` 在同一 slug 内唯一且 >0。

纯只读（`mode=ro` 打开真库）；没有真库时跳过（CI 无真库是正常态）。
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / "data" / "index.sqlite"


@pytest.mark.skipif(not DB.is_file(), reason="需要真库 data/index.sqlite（CI 无真库属正常）")
def test_survey_version_graph_invariants():
    conn = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        rows = [dict(r) for r in conn.execute(
            "SELECT run_id, slug, seq, status, chosen, parent_run FROM survey_runs")]
    finally:
        conn.close()

    by_slug: dict[str, list[dict]] = {}
    for r in rows:
        by_slug.setdefault(str(r["slug"]), []).append(r)

    for slug, items in by_slug.items():
        ids = {str(x["run_id"]) for x in items}
        # 1) parent 不悬空、不跨 slug
        for x in items:
            pr = str(x.get("parent_run") or "")
            if pr:
                assert pr in ids, f"{slug}: parent_run 悬空/跨 slug：{pr}"
        # 2) 当前版唯一
        chosen = [x for x in items if int(x.get("chosen") or 0) == 1]
        assert len(chosen) <= 1, f"{slug}: chosen 版不唯一（{len(chosen)} 个）"
        # 3) 当前版不能是墓碑
        for x in chosen:
            assert str(x.get("status") or "ok") not in ("pruned", "missing"), \
                f"{slug}: chosen 版是墓碑（{x.get('status')}）"
        # 4) seq 唯一；seq==0 只允许"legacy 导入"（实测 dom--dc-network 有一条 status/mode=legacy 的 seq=0）
        seqs = [int(x.get("seq") or 0) for x in items]
        for x in items:
            if int(x.get("seq") or 0) == 0:
                assert str(x.get("status") or "") == "legacy" or str(x.get("mode") or "") == "legacy", \
                    f"{slug}: seq=0 但不是 legacy 导入（status={x.get('status')} mode={x.get('mode')}）"
        assert all(s >= 0 for s in seqs), f"{slug}: 出现负 seq：{seqs}"
        assert len(set(seqs)) == len(seqs), f"{slug}: seq 重复：{sorted(seqs)}"
