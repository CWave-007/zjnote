"""笔记、缓存、综述（版本/提案/对比/建议）测试。"""
from __future__ import annotations

import json

from conftest import FakeLLM

DOC = "optical-interconnect/2024-chen-cpo-engine"


# ---------------------------------------------------------------- 笔记
def test_notes_crud_and_md_mirror(settings):
    from zjnote.core import files as F
    from zjnote.notes import service as S
    n = S.create(settings, doc_id=DOC, content="这个封装方案值得复现", kind="excerpt",
                 page=1, char_start=0, char_end=40, quote="Co-Packaged Optics Engine")
    assert n["note_id"]
    md_path = F.paper_dir(settings, *F.split_doc_id(DOC)) / "annotations.md"
    assert md_path.exists()
    text = md_path.read_text(encoding="utf-8")
    assert "这个封装方案值得复现" in text and F.ANNO_BEGIN in text

    # 手改 md → 回读
    md_path.write_text(text.replace("这个封装方案值得复现", "改过的笔记内容"), encoding="utf-8")
    r = S.import_md(settings, DOC)
    assert r["updated"] == 1
    got = S.list_notes(settings, doc_id=DOC)
    assert got[0]["content"] == "改过的笔记内容"

    # 删除 → md 同步
    assert S.delete(settings, n["note_id"])
    assert "改过的笔记内容" not in md_path.read_text(encoding="utf-8")


def test_notes_indexed_and_searchable(indexed):
    from zjnote.notes import service as S
    from zjnote.rag import retrieve
    settings, _ = indexed
    S.create(settings, doc_id=DOC, content="关键疑问：温控依赖外部制冷，长期可靠性存疑",
             kind="note")
    hits = retrieve.search(settings, "温控 制冷 可靠性", limit=5)
    assert hits, "用户笔记应可被检索"
    assert any(h["source_type"] == "note_user" for h in hits) or hits[0]["doc_id"] == DOC


# ---------------------------------------------------------------- 缓存
def test_cache_roundtrip_and_purge(settings):
    from zjnote.core import store
    from zjnote.llm import cache as C
    conn = store.connect(settings)
    c = C.Cache(settings, conn)
    key = C.make_key(task="translate", profile="p", model="m", prompt_version="v1",
                     params={"t": 0}, payload=[{"x": 1}])
    assert c.get(key) is None
    c.put(key, task="translate", profile="p", model="m", prompt_version="v1",
          payload={"text": "你好"}, tokens_in=5, tokens_out=2)
    got = c.get(key)
    assert got and got["text"] == "你好" and got["_cached"]
    st = c.stats()
    assert st["entries"] == 1 and st["hits"] == 1
    assert c.rm(key) is True
    assert c.get(key) is None
    # purge 需要显式条件
    n = c.purge(task="translate")
    assert n == 0
    conn.close()


def test_cache_key_changes_with_prompt_version():
    from zjnote.llm import cache as C
    a = C.make_key(task="t", profile="p", model="m", prompt_version="v1", params={}, payload="x")
    b = C.make_key(task="t", profile="p", model="m", prompt_version="v2", params={}, payload="x")
    assert a != b


def test_prompt_versioning_changes_on_edit():
    from zjnote.llm import prompts
    v1 = prompts.version_of("TRANSLATE")
    assert v1.count("+") == 1
    assert prompts.PROMPT_VERSION in v1


# ---------------------------------------------------------------- 综述
def test_slices_build(settings):
    from zjnote.survey import slices as S
    papers = S.load_papers(settings)
    assert len(papers) == 2
    sl = S.build_slices(settings, papers, settings.survey, with_legacy=True)
    slugs = {s["slug"] for s in sl}
    assert "dom--optical-interconnect" in slugs
    # v1.19.0（R18-③）：**默认**不再产出旧 kind，只剩 tax / col
    _default = S.build_slices(settings, papers, settings.survey)
    _kinds = {x["kind"] for x in _default}
    assert not (_kinds & {"dom", "sub", "theme", "topic"}), _kinds
    assert "dom--model-perf" in slugs
    dom = next(s for s in sl if s["slug"] == "dom--model-perf")
    assert len(dom["papers"]) == 1
    # 注册进库
    r = S.register(settings, sl, settings.survey)
    assert r["slices"] == len(sl)
    assert S.fingerprint(papers) == S.fingerprint(list(reversed(papers)))  # 顺序无关


def test_compile_skeleton_no_llm(settings):
    from zjnote.survey import compile as K
    from zjnote.survey import slices as S
    papers = S.load_papers(settings)
    sl = [x for x in S.build_slices(settings, papers, settings.survey, with_legacy=True)
          if x["slug"] == "dom--optical-interconnect"][0]
    res = K.compile_slice(settings, sl, llm=None, use_llm=False)
    assert "# " in res.markdown
    assert "## 一、引言" in res.markdown
    assert "## 参考文献" in res.markdown
    assert "[[@" in res.markdown                     # 骨架自带引用锚点
    assert res.info["llm_intro"] is False
    v = K.validate_refs(res.markdown, res.allowed)
    assert v["ok"], v


def test_compile_with_llm_and_whitelist(settings):
    from zjnote.llm import prompts
    from zjnote.survey import compile as K
    from zjnote.survey import slices as S
    papers = S.load_papers(settings)
    sl = [x for x in S.build_slices(settings, papers, settings.survey, with_legacy=True)
          if x["slug"] == "dom--optical-interconnect"][0]
    allowed = {p["ckey"] for p in sl["papers"]}
    good = next(iter(allowed))
    fake = FakeLLM({
        "survey_compile": f"这是引言，引用一篇真实文献 [[@{good}]]。还引用了库外文献 [[@notinlibrary2026]]。",
    })
    res = K.compile_slice(settings, sl, llm=fake, use_llm=True)
    assert res.info["llm_intro"] is True
    assert "[[@notinlibrary2026]]" not in res.markdown, "库外引用必须被整句删除"
    assert any(p.get("bad_keys") for p in res.problems)


def test_survey_runs_keep_limit_and_pin(settings):
    from zjnote.survey import compile as K
    from zjnote.survey import runs as R
    from zjnote.survey import slices as S
    papers = S.load_papers(settings)
    sl = [x for x in S.build_slices(settings, papers, settings.survey, with_legacy=True)
          if x["slug"] == "dom--model-perf"][0]
    res = K.compile_slice(settings, sl, llm=None, use_llm=False)
    runs = []
    for i in range(7):
        runs.append(R.save(settings, slug=sl["slug"], title=sl["title"],
                           markdown=res.markdown + f"\n<!-- v{i} -->",
                           sections=res.sections, info=res.info, problems=[],
                           metrics={"score": i}, allowed=res.allowed, mode="full"))
    hist = R.history(settings, sl["slug"])
    keep = int(settings.survey.get("keep_runs", 5))
    assert len([h for h in hist if h["status"] != "pruned"]) <= keep + 1
    # pin 保护
    oldest = sorted(hist, key=lambda h: h["seq"])[0]
    R.pin(settings, oldest["run_id"], True)
    R.prune(settings, sl["slug"])
    still = {h["run_id"] for h in R.history(settings, sl["slug"])}
    assert oldest["run_id"] in still
    # chosen 文件存在
    cur = R.current(settings, sl["slug"])
    assert cur and cur["chosen"]
    assert (settings.surveys_dir / f"{sl['slug']}.md").exists()


def test_metrics_and_diff(settings):
    from zjnote.survey import compare as C
    a = "## 一、引言\n句子一 [[@k1]]。\n\n## 三、代表研究\n#### 1. t [[@k1]]\n\n## 参考文献\n- [[@k1]] x"
    b = "## 一、引言\n句子一改 [[@k1]][[@k2]]。\n\n## 三、代表研究\n#### 1. t [[@k1]]\n\n## 参考文献\n- [[@k1]] x"
    ma = C.metrics(a, {"k1", "k2"})
    mb = C.metrics(b, {"k1", "k2"})
    assert ma["citations"] == 2 and mb["citations"] == 3
    assert ma["out_of_whitelist"] == 0
    d = C.diff(a, b)
    assert d and any(x["section"] == "一、引言" for x in d)


def test_merge_propose_and_apply(settings):
    from zjnote.survey import compile as K
    from zjnote.survey import merge, runs as R, slices as S
    papers = S.load_papers(settings)
    sl = [x for x in S.build_slices(settings, papers, settings.survey, with_legacy=True)
          if x["slug"] == "dom--optical-interconnect"][0]
    res = K.compile_slice(settings, sl, llm=None, use_llm=False)
    run = R.save(settings, slug=sl["slug"], title=sl["title"], markdown=res.markdown,
                 sections=res.sections, info=res.info, problems=[], metrics={},
                 allowed=res.allowed, mode="full",
                 doc_ids=[p["doc_id"] for p in sl["papers"]])
    # 造一条"新文献"：把已有论文从 doc_ids 里挪走，模拟增量
    conn = None
    from zjnote.core import store
    conn = store.connect(settings)
    conn.execute("UPDATE survey_runs SET sections_json=?, doc_ids_json=NULL WHERE run_id=?",
                 (json.dumps(res.sections, ensure_ascii=False), run["run_id"]))
    conn.commit()
    conn.close()
    out = merge.propose(settings, sl["slug"], llm=FakeLLM({"survey_compile": "新引言 [[@%s]]。" %
                                                          sorted(res.allowed)[0]}))
    assert "proposals" in out
    assert out["new_papers"], "应识别出新增文献（本例把所有论文当新增）"
    props = merge.list_proposals(settings, sl["slug"], decision="pending")
    assert props
    for p in props:
        merge.decide(settings, p["entry_id"], "accepted")
    applied = merge.apply(settings, sl["slug"])
    assert applied.get("run"), applied
    assert applied["run"]["mode"] == "incremental"
    assert applied["run"]["parent_run"] == run["run_id"]

def test_triggers_advice(settings):
    """四类触发：无版本→建议初版；有版本但很旧→stale。"""
    from zjnote.survey import compile as K
    from zjnote.survey import runs as R
    from zjnote.survey import slices as S
    from zjnote.survey import triggers as T

    papers = S.load_papers(settings)
    sl = [x for x in S.build_slices(settings, papers, settings.survey, with_legacy=True)
          if x["slug"] == "dom--model-perf"][0]
    S.register(settings, [sl], settings.survey)
    adv = T.analyze(settings, sl["slug"])
    assert any(a["trigger_kind"] == "new_papers" for a in adv), adv

    res = K.compile_slice(settings, sl, llm=None, use_llm=False)
    R.save(settings, slug=sl["slug"], title=sl["title"], markdown=res.markdown,
           sections=res.sections, info=res.info, problems=[], metrics={},
           allowed=res.allowed, mode="full", doc_ids=[p["doc_id"] for p in sl["papers"]])
    # 把版本时间改到 200 天前 → 触发 stale
    from zjnote.core import store
    conn = store.connect(settings)
    conn.execute("UPDATE survey_runs SET created_at='2000-01-01T00:00:00' WHERE slug=?",
                 (sl["slug"],))
    conn.commit()
    conn.close()
    adv2 = T.analyze(settings, sl["slug"])
    assert any(a["trigger_kind"] == "stale" for a in adv2), adv2
    line = T.one_liner(adv2[0])
    assert "建议重新梳理" in line
    assert T.list_advice(settings)
    assert T.dismiss(settings, adv2[0]["advice_id"])


def test_broken_citation_is_stripped(settings):
    """LLM 输出残缺 `[[@key` 时：不许跨段吞正文，也不许产生"白名单违规"。"""
    from zjnote.survey import compile as K
    text = "正常引用 [[@a2026]]。\n\n## 二、发展脉络\n\n- 条目 [[@b2026x]]\n- 残缺 [[@broken2026"
    problems: list[dict] = []
    out = K.sanitize_llm(text, {"a2026", "b2026x"}, "t", problems)
    assert "## 二、发展脉络" in out, "标题不能被吞"
    keys = K.RE_CIT.findall(out)
    assert keys == ["a2026", "b2026x"], keys
    assert all(len(k) < 60 for k in keys)
    assert any(p.get("broken_citations") for p in problems)


def test_ref_citation_charset():
    from zjnote.survey import compile as K
    assert K.RE_CIT.findall("[[@ok-1.2/x]]") == ["ok-1.2/x"]
    assert K.RE_CIT.findall("[[@has space]]") == []
    assert K.RE_CIT.findall("[[@multi\nline]]") == []
