"""labs-taxonomy 契约测试：门类树 + 可解释分类 + 按门类搬文件。

判据（每条都可判定）：
  1. **独立性**：`zjnote` 不可导入（本仓不靠主仓活着）；
  2. **数据随包**：`data/taxonomy.yaml` 真的被装进包目录（`TAXO_PATH` 在 `labs_taxonomy/` 内，
     与当前工作目录无关），且解析出的是**带关键词的真树**（不是兜底解析出来的空壳）；
  3. **可解释分类**：明显命中的标题 + arxiv 类目 → top1 topic / 置信度可断言（黄金值）；
     空泛输入 → `unclassified`，"绝不硬分"是设计原则，不是偶然；
  4. **确定性**：同一输入两次（且清缓存后）结果一致；
  5. **relocate 路径语义**：目标路径 = `<库根>/papers/<新门类>/<paper_id>`，
     并实测一次真搬移（目录 / meta.json / 索引三处都对上）。

黄金值来源：用本仓 fixture 在**主仓数据 + 生成后模块**上实测得到（见交付报告），
逐字签入作为回归门。断言失败意味着分类打分或路径语义发生了变化。
"""
from __future__ import annotations

import importlib.util
import pathlib

from fixtures import make_pdf, make_settings, insert_doc


# ---------------------------------------------------------------------------
# 1. 独立性
# ---------------------------------------------------------------------------


def test_main_repo_not_importable():
    """这条断言在证明：本仓能脱离主仓独立安装运行——测试环境里根本不存在 zjnote。"""
    assert importlib.util.find_spec("zjnote") is None, "环境里存在主仓 zjnote，独立性验证无效"


# ---------------------------------------------------------------------------
# 2. 门类数据随包发布
# ---------------------------------------------------------------------------


def test_taxonomy_data_ships_inside_package(tmp_path, monkeypatch):
    """这条断言在证明：门类数据是**随包发布**的，不是从主仓/工作目录现取。"""
    import labs_taxonomy
    from labs_taxonomy import taxonomy as tx

    pkg_dir = pathlib.Path(labs_taxonomy.__file__).resolve().parent
    taxo = pathlib.Path(tx.TAXO_PATH).resolve()

    # 逐字断言：门类文件必须正好是包目录下的 data/taxonomy.yaml
    assert taxo == pkg_dir / "data" / "taxonomy.yaml"
    assert taxo.is_file(), f"门类数据没随包安装：{taxo}"

    # 切到与本仓毫无关系的临时目录后，路径仍指向包内（而不是 cwd 的 data/）
    monkeypatch.chdir(tmp_path)
    assert pathlib.Path(tx.TAXO_PATH).resolve() == taxo
    assert pathlib.Path.cwd() not in taxo.parents, "TAXO_PATH 落到了当前工作目录下"


def test_taxonomy_tree_is_loaded_and_usable(tmp_path):
    """这条断言在证明：装好的 yaml 被真解析成树（门类数/方向数/关键词都在），而不是兜底空壳。"""
    from labs_taxonomy import taxonomy as tx

    tree = tx.load()
    discs = tree.get("disciplines") or []
    # 黄金值：门类 16 个（yaml v2.0.0 实测）
    assert len(discs) == 16, f"门类数应为 16，实际 {len(discs)}"
    slugs = {d["slug"] for d in discs}
    for expected in ("electronics", "computer_science"):
        assert expected in slugs, f"缺少门类 {expected}，实际 {sorted(slugs)}"
    assert tree.get("default_topic") == "unclassified"
    assert float(tree.get("low_confidence_threshold")) == 0.55

    topics = tx.topics()
    # 黄金值：方向 177 个（yaml v2.0.0 实测），其中 1 个是 `unclassified` 哨兵
    assert len(topics) == 177, f"方向数应为 177，实际 {len(topics)}"
    real = [t for t in topics if t["slug"] != "unclassified"]
    assert len(real) == 176
    # 有 pyyaml 才会解析出 keywords；这一条同时证明"没退化成 _mini_parse 兜底"（兜底只解 slug/name）
    assert all(t.get("keywords") for t in real), "存在无关键词的方向：yaml 退化成兜底解析了"
    assert all(t.get("discipline") and t.get("field") for t in topics), "方向缺少门类/一级归属"
    # 哨兵节点必须"零词零类目"，否则它自己会参与打分、把弃权变成一类
    sentinel = next(t for t in topics if t["slug"] == "unclassified")
    assert not sentinel.get("keywords") and not sentinel.get("arxiv_cats")

    # 三级路径语义：discipline/field/topic
    assert tx.path_of("optics.cpo")["path"] == "electronics/photonics/optics.cpo"


def test_legacy_domain_mapping(tmp_path):
    """这条断言在证明：老 `documents.domain` 到 topic 的映射是数据驱动的，未知值不瞎猜。"""
    from labs_taxonomy import taxonomy as tx

    assert tx.map_legacy("model-perf") == "ml.efficiency"
    assert tx.map_legacy("optical-interconnect") == "optics.cpo"
    assert tx.map_legacy("完全没见过的域") == "unclassified"


# ---------------------------------------------------------------------------
# 3. 可解释分类（黄金值 + 临界行为）
# ---------------------------------------------------------------------------


def test_classify_obvious_hit_returns_topic_and_confidence():
    """这条断言在证明：标题 + arxiv 类目明显命中时，top1 与置信度是**确定可读**的黄金值。"""
    from labs_taxonomy import taxonomy as tx

    r = tx.classify(title="Co-packaged optics for 1.6T optical interconnects",
                    cats=["physics.optics"])
    assert r["topic"] == "optics.cpo"                     # 黄金值
    assert r["discipline"] == "electronics" and r["field"] == "photonics"
    assert r["status"] == "classified"
    assert r["confidence"] == 0.867                       # 黄金值（实测）
    assert 0.55 <= r["confidence"] <= 1.0                 # 越界即打分口径变了
    # 可解释：候选带分数，top1 分数是黄金值
    assert r["candidates"][0]["topic"] == "optics.cpo"
    assert r["candidates"][0]["score"] == 15.05           # 黄金值（实测）
    # 打分明细必须能说清"凭什么"：arxiv 类目 +0.35，其余来自标题关键词加权
    assert "关键词/类目加权打分" in r["reason"]

    # 同一门类的第二个样本：LLM 推理服务
    r2 = tx.classify(title="Efficient Serving of Large Language Models with Paged Attention",
                     cats=["cs.LG"])
    assert r2["topic"] == "ml.serving"                    # 黄金值
    assert r2["confidence"] == 0.677                      # 黄金值（实测）
    assert r2["status"] == "classified"


def test_classify_vague_input_is_unclassified():
    """这条断言在证明"绝不硬分"：毫无门类线索的输入必须落 unclassified，而不是最近的那个方向。"""
    from labs_taxonomy import taxonomy as tx

    r = tx.classify(title="A Study of Things")
    assert r["status"] == "unclassified"
    assert r["topic"] is None and r["discipline"] is None and r["field"] is None
    assert r["confidence"] == 0.0
    assert r["candidates"] == []
    # 黄金值：弃权理由逐字可读，前端可直接展示
    assert r["reason"] == "标题/摘要里没有任何门类关键词"

    # 连标题都没有：同样必须弃权
    empty = tx.classify()
    assert empty["status"] == "unclassified" and empty["topic"] is None


def test_classify_weak_hit_refuses_to_force_a_topic():
    """这条断言在证明：有微弱关键词命中但置信度不足阈值时，仍不硬分（阈值 0.55 真的生效）。"""
    from labs_taxonomy import taxonomy as tx

    r = tx.classify(title="index structure")
    assert r["status"] == "unclassified"
    assert r["topic"] is None
    assert r["confidence"] < 0.55
    # 黄金值：理由里带着算出来的置信度与阈值，人类可复核
    assert r["reason"] == "置信度 0.42 < 0.55，先落待定"
    assert r["candidates"], "弃权时也应给出候选（可解释），而不是空答复"


# ---------------------------------------------------------------------------
# 4. 确定性
# ---------------------------------------------------------------------------


def test_classify_is_deterministic_and_cache_independent():
    """这条断言在证明：lru_cache 只是加速，不会改变结论（两次调用 + 清缓存后逐字段一致）。"""
    from labs_taxonomy import taxonomy as tx

    kwargs = dict(title="Co-packaged optics for 1.6T optical interconnects",
                  cats=["physics.optics"])
    first = tx.classify(**kwargs)
    second = tx.classify(**kwargs)
    assert first == second

    # 清掉 load/kw_df 的缓存后重算，结果必须逐字段相同
    tx.load.cache_clear()
    tx.kw_df.cache_clear()
    third = tx.classify(**kwargs)
    assert third == first


# ---------------------------------------------------------------------------
# 5. relocate：路径语义 + 真搬移
# ---------------------------------------------------------------------------


def test_paper_dir_path_semantics(tmp_path):
    """这条断言在证明：目标路径是纯路径计算 `库根/papers/<门类>/<paper_id>`，不依赖 DB。"""
    from labs_core import files as F

    s, conn = make_settings(tmp_path)
    root = pathlib.Path(s.library_root)
    assert pathlib.Path(s.papers_dir) == root / "papers"

    target = F.paper_dir(s, "optics.cpo", "demo-paper")
    # 黄金值：逐字路径语义
    assert target == root / "papers" / "optics.cpo" / "demo-paper"
    assert target.relative_to(root).as_posix() == "papers/optics.cpo/demo-paper"
    # doc_id 与目录同构：门类/paper_id
    assert F.doc_id("optics.cpo", "demo-paper") == "optics.cpo/demo-paper"
    assert F.split_doc_id("optics.cpo/demo-paper") == ("optics.cpo", "demo-paper")


def test_move_paper_relocates_directory_meta_and_index(tmp_path):
    """这条断言在证明：改门类会真把文献搬到 `papers/<新门类>/`，且目录/meta/索引三处一致。"""
    from labs_core import files as F
    from labs_taxonomy import relocate as R

    s, conn = make_settings(tmp_path)
    root = pathlib.Path(s.library_root)
    old_id = insert_doc(conn, s, doc_id="ml.serving/demo-paper")
    src = F.paper_dir(s, "ml.serving", "demo-paper")
    assert src.is_dir(), "fixture 应已建好 papers/ml.serving/demo-paper/"
    make_pdf(src / "paper.pdf", [["Efficient Serving of LLMs", "body"]])

    out = R.move_paper(s, old_id, "optics.cpo")
    assert out["ok"] is True and out["moved"] is True
    assert out["doc_id"] == "optics.cpo/demo-paper"       # 黄金值：doc_id 随门类重写
    # 黄金值：目标目录逐字落在 库根/papers/<门类>/<paper_id>
    dst = root / "papers" / "optics.cpo" / "demo-paper"
    assert out["to_dir"] == str(dst)
    assert pathlib.Path(out["to_dir"]).relative_to(root).as_posix() == "papers/optics.cpo/demo-paper"

    # 文件真的搬了：新目录在、旧目录没了、PDF 跟着走
    assert dst.is_dir() and not src.exists()
    assert (dst / "paper.pdf").is_file()

    # meta.json 里的 domain 同步（真源文件不撒谎）
    import json
    meta = json.loads((dst / "meta.json").read_text(encoding="utf-8"))
    assert meta["domain"] == "optics.cpo"

    # 索引同步：doc_id/domain/pdf_path 都指到新位置
    row = conn.execute("SELECT doc_id, domain, pdf_path FROM documents").fetchone()
    assert row["doc_id"] == "optics.cpo/demo-paper"
    assert row["domain"] == "optics.cpo"
    assert pathlib.Path(row["pdf_path"]) == dst / "paper.pdf"


def test_move_paper_noop_and_missing_source(tmp_path):
    """这条断言在证明：同门类不搬（幂等、不制造第二份），源不存在时如实报错且不动盘。"""
    from labs_core import files as F
    from labs_taxonomy import relocate as R

    s, conn = make_settings(tmp_path)
    insert_doc(conn, s, doc_id="optics.cpo/demo-paper")
    src = F.paper_dir(s, "optics.cpo", "demo-paper")
    make_pdf(src / "paper.pdf", [["t", "b"]])

    same = R.move_paper(s, "optics.cpo/demo-paper", "optics.cpo")
    assert same == {"ok": True, "doc_id": "optics.cpo/demo-paper", "moved": False}
    assert src.is_dir()

    missing = R.move_paper(s, "no.such-domain/ghost", "optics.cpo")
    assert missing["ok"] is False and "源目录不存在" in missing["error"]
    assert not (s.papers_dir / "optics.cpo" / "ghost").exists()


def test_classify_without_pyyaml_matches(monkeypatch):
    """v1.45.1：PyYAML 改为**可选**依赖后，没有 yaml 也必须是同一套分类结果。

    第四十六轮曾因为兜底解析会崩而把它写成硬依赖；F-01 修好后回到"可选"，
    这条测试就是那个决定的门闩：两种解析路径必须给出逐字相同的 topic/置信度。
    """
    import sys
    from labs_taxonomy import taxonomy as TX

    titles = ["Co-packaged optics for 1.6T optical interconnects",
              "Efficient Serving of Large Language Models with Paged Attention"]
    TX.load.cache_clear()
    with_yaml = [(TX.classify(title=x)["topic"], TX.classify(title=x)["confidence"]) for x in titles]
    monkeypatch.setitem(sys.modules, "yaml", None)
    TX.load.cache_clear()
    try:
        without = [(TX.classify(title=x)["topic"], TX.classify(title=x)["confidence"])
                   for x in titles]
    finally:
        TX.load.cache_clear()
    assert without == with_yaml, (without, with_yaml)
