"""第四十五轮（v1.44.16）：作者清洗规则的两处**误杀**修正。

现场（2026-11-25 `qa tasks` W81-d 报 17 篇"缺作者但未标 meta_incomplete"）：
其中两类的作者表其实**完全正确**，是清洗规则把它们判成了"不像人名"：

1. 括号里的英文名/昵称 —— `Li (Grace) Zhang`、`Tianshu (Gavin) Wu`（`optics.transmission/th1c.2`）；
2. 中文机构署名 —— `中国计算机学会`（`unclassified/2026`、`ccf7`）、
   `阿里云智能集团 网络研发`（`optics.cpo/…upn512-v1.0` 白皮书）。

旧规则下这两类都落进"作者缺失"，W81-d 便要求给它们挂 `meta_incomplete: ["authors"]`
——那是**把真数据标成缺失**。这里连同"不许放宽"的反例一起锁住。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from zjnote.core.cite import _clean_authors


def test_parenthetical_english_names_are_kept():
    """`Li (Grace) Zhang` 是合法署名，不许被判"不像人名"。"""
    for n in ("Li (Grace) Zhang", "Tianshu (Gavin) Wu", "Linke (Link) Li", "Ming (Richard) Xiao"):
        assert _clean_authors([n]) == [n], n


def test_cjk_org_authors_are_kept():
    """中文机构署名走机构桶（`中国计算机学会`、`阿里云智能集团 网络研发`）。"""
    for n in ("中国计算机学会", "阿里云智能集团 网络研发"):
        assert _clean_authors([n]) == [n], n


def test_soup_is_still_rejected():
    """放宽的两条不许把粘连串/摘要正文放进来（这是原作者桶存在的理由）。"""
    soup = [
        "JasonWuShir-KangScottJinYuyangYuan",
        "HuiyuanYang†",
        "SamyamRajbhandari",
        "The emergence of large-scale Mixture of Experts (MoE) models represents a "
        "significant advancement in artificialintelligence",
        "for managing computational costs when scalingup model parameters.However",
        "本文提出了一种新方法",
    ]
    for s in soup:
        assert _clean_authors([s]) == [], s


def test_real_names_still_kept():
    """回归：原有的真名样本不许被新规则弄丢。"""
    for n in ("Jorge A. Holguín-Lerma", "Ronald McDonald", "DeepSeek-AI", "S. J. Ben Yoo"):
        assert _clean_authors([n]) == [n], n
