"""v1.27.0 S5：经典检索的两个"零捏造"关卡（锚点解析 + 相关性闸门）。

回归背景（真 bug）：
  · 旧解析用 `AX_RE.search(cell)` 从 DOI 里切出**假 arXiv 号**——`DOI:10.1145/3315508.3329973`
    被切成 `5508.33299`，一造就是 4 条不存在的论文；
  · arXiv ID 是 **YYMM.NNNNN**，校验时把 `yy, mm` 写反会让 34 条真条目全被丢弃。
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / ".pylibs"))

from zjnote.recommend import classics as C      # noqa: E402

_spec = importlib.util.spec_from_file_location("anchor_build", ROOT / "scripts" / "anchor_list_build.py")
AB = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(AB)

MD = """
## 1. `ml.moe`（稀疏专家模型 / MoE）

| 标题 | 一作 + 年 | arXiv ID | 为何算经典 | 引用量级 |
|---|---|---|---|---|
| Switch Transformers: Simplifying Sparsity | William Fedus, 2021 | arXiv:2101.03961 | 把路由简化为 top-1 | 约 1.6k（OpenAlex） |

## 3. `ml.efficiency` / `ml.serving`（效率与服务）

| 标题 | 一作 + 年 | arXiv ID | 为何算经典 | 引用量级 |
|---|---|---|---|---|
| Triton: An Intermediate Language | Philippe Tillet, 2019 | DOI:10.1145/3315508.3329973（PLDI'19） | DSL + 自动 tiling | 约 352（Crossref） |
| vLLM: Easy, Fast, Cheap Serving | Woosuk Kwon, 2023 | arXiv:2309.06180 | PagedAttention | 约 2.1k（OpenAlex） |
"""


def test_anchor_parser_keeps_arxiv_ids() -> None:
    topics = AB.parse_md(MD)
    moe = topics["ml.moe"]
    assert len(moe) == 1
    assert moe[0]["arxiv_id"] == "2101.03961"
    assert moe[0]["year"] == 2021
    assert moe[0]["cites_hint"] == 1600


def test_anchor_parser_never_fabricates_arxiv_from_doi() -> None:
    """DOI 条目只能进 `doi` 字段，**不许**从 DOI 里切出 arXiv 号。"""
    topics = AB.parse_md(MD)
    for topic in ("ml.efficiency", "ml.serving"):
        items = {x["title"][:6]: x for x in topics[topic]}
        triton = items["Triton"]
        assert triton["arxiv_id"] == ""
        assert triton["doi"] == "10.1145/3315508.3329973"
        assert items["vLLM: "]["arxiv_id"] == "2309.06180"


def test_relevance_rejects_generic_terms() -> None:
    """泛词（system/learning/model）不该把无关论文拉进经典候选。"""
    item = {"title": "LSST: From Science Drivers to Reference Design", "abstract": ""}
    assert C._relevance(item, "scaling law pipeline efficiency") < 0.60


def test_relevance_accepts_specific_terms() -> None:
    item = {"title": "Efficient Mixture-of-Experts Serving with Expert Parallelism",
            "abstract": ""}
    assert C._relevance(item, "mixture-of-experts serving") >= 0.60


def test_min_citations_scales_with_hits() -> None:
    """门槛随"该方向命中数"自适应：方向越大（候选越多）门槛越高，避免大方向全是低引论文。

    实测口径（`_min_citations`）：无命中 → 50；<100 → 50；≥100 → 100；≥1000 → 500。
    """
    assert C._min_citations(None) == 50
    assert C._min_citations(3) == 50
    assert C._min_citations(500) == 100
    assert C._min_citations(5000) == 500
