"""第四十五轮 P2：学科树结构的回归锁（扩树成果不许被无声改坏）。

用户裁决：学科树要一次覆盖主流理工科。`scripts/taxonomy_audit.py` 是给人看的自检，
这里把它最关键的几条**变成 pytest**，任何人改 `taxonomy.yaml` 之后跑测试就会知道有没有退化。

注意：`taxonomy.yaml` 是数据文件（gitignore），所以这些断言保护的是**当前工作区**的树。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from zjnote.ingest import taxonomy as tax          # noqa: E402

MIN_DISC, MIN_FIELD, MIN_TOPIC = 14, 75, 110
# 用户点名的论文必须能落到的方向（第四十五轮的验收锚点）
REQUIRED_TOPICS = {
    "ee.machines": "electrical/machines",
    "ee.drives": "electrical/machines",
    "fer.fe-hfo2": "microelectronics/ferroelectric",
    "ic.general": "computing/intelligent_computing",
}
# 历史 slug：迁移与切片 key 依赖它们，一个都不能丢
LEGACY_TOPICS = ["optics.cpo", "net.dc-network", "ml.efficiency", "hpc.heterogeneous",
                 "math.optimization", "unclassified"]


def _tree():
    return tax.load()


def test_scale_targets():
    d = _tree()
    discs = d["disciplines"]
    fields = [f for x in discs for f in x.get("fields") or []]
    topics = [t for x in discs for f in x.get("fields") or [] for t in f.get("topics") or []]
    assert len(discs) >= MIN_DISC, f"门类 {len(discs)} < {MIN_DISC}"
    assert len(fields) >= MIN_FIELD, f"一级 {len(fields)} < {MIN_FIELD}"
    assert len(topics) >= MIN_TOPIC, f"方向 {len(topics)} < {MIN_TOPIC}"


def test_every_field_has_topic():
    """一级方向必须至少 1 个 topic，否则粗分类没有落点（第 13 轮就是被这条抓住的）。"""
    bad = [f"{x['slug']}/{f['slug']}" for x in _tree()["disciplines"]
           for f in x.get("fields") or [] if not (f.get("topics") or [])]
    assert not bad, f"这些一级方向没有任何 topic：{bad}"


def test_keyword_floors():
    d = _tree()
    for x in d["disciplines"]:
        assert len(x.get("keywords") or []) >= 8, f"门类 {x['slug']} keywords 太少"
        for f in x.get("fields") or []:
            assert len(f.get("keywords") or []) >= 10, f"一级 {x['slug']}/{f['slug']} keywords 太少"


def test_slug_unique():
    d = _tree()
    topics = [t["slug"] for x in d["disciplines"] for f in x.get("fields") or []
              for t in f.get("topics") or []]
    assert len(topics) == len(set(topics)), "topic slug 有重复"


def test_legacy_and_default_intact():
    d = _tree()
    topics = {t["slug"] for x in d["disciplines"] for f in x.get("fields") or []
              for t in f.get("topics") or []}
    for s in LEGACY_TOPICS:
        assert s in topics, f"历史 slug 丢了：{s}"
    assert d.get("default_topic") in topics
    for src, dst in (d.get("legacy_domains") or {}).items():
        assert str(dst) in topics, f"legacy_domains {src} → {dst} 目标不存在"


@pytest.mark.parametrize("topic,path", sorted(REQUIRED_TOPICS.items()))
def test_required_topics_present_with_path(topic, path):
    got = tax.path_of(topic)
    assert got and str(got.get("field_path")) == path, f"{topic} → {got}"


@pytest.mark.parametrize("title,expect", [
    ("An AND-type 1T-FeFET array with robust write and read operations", "fer.fe-hfo2"),
    ("Design Optimization of Frction Disc-Based Electromagnetic Brakes for Higher Braking Torque",
     "ee.machines"),
    ("Intelligent Computing: The Latest Advances, Challenges, and Future", "ic.general"),
])
def test_reported_papers_land_in_new_tree(title, expect):
    r = tax.classify(title=title)
    assert r.get("topic") == expect, r


# ---------------------------------------------------------------------------
# 新方向提案（P2 · 提案交给人确认，不自动写树）
# ---------------------------------------------------------------------------
def test_pending_report_and_proposal_shape(settings):
    import json
    from zjnote.core import store
    conn = store.connect(settings)
    rep = tax.pending_report(conn)
    assert isinstance(rep, dict) and "total_pending" in rep and "groups" in rep
    assert rep["total_pending"] >= 0
    for g in rep["groups"]:
        assert {"field", "n", "topics", "samples"} <= set(g)
        assert g["n"] > 0 and len(g["samples"]) <= 5
    props = tax.propose_topics(conn)
    assert isinstance(props, list)
    for p in props:
        assert p["n"] >= 2 and p["field"] is not None and p["suggestion"]
    json.dumps(props, ensure_ascii=False)      # 必须可序列化（要给 UI）
