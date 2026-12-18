"""gold set 生成器：把"验收标准"变成可复算的数据。

四套 gold（全部落 zjnote/gold/*.json，进版本库、可人工增删）：
  retrieval.json  50 条查询 → 期望命中的论文（title 型 / 摘要型各半）
  grounding.json  25 条 (claim, evidence) → support / unsupported
  translate.json  30 条英文段落（跨 3 域，含公式/术语）→ 人工术语约束
  survey.json     3 个切片 + rubric 维度

设计原则：**不编造标准答案**。
  · retrieval 的期望值是"这篇论文自己"——用标题/摘要片段反查它本身，命中率可客观计算；
  · grounding 的正例直接取原文句，负例取另一篇的句子（语义明显不同），标注可复核；
  · translate 只约束"必须出现的术语"，主观维度交给 judge，且 judge 与人工抽检要校准。
"""
from __future__ import annotations

import hashlib
import json
import random
import re
from pathlib import Path

from zjnote.config import Settings
from zjnote.core import files as F

GOLD_DIR = Path(__file__).resolve().parent.parent.parent / "zjnote" / "gold"
SENT = re.compile(r"[^.!?。！？]{40,220}[.!?。！？]")


def _ensure() -> Path:
    GOLD_DIR.mkdir(parents=True, exist_ok=True)
    return GOLD_DIR


def build_retrieval(settings: Settings, *, n: int = 50, seed: int = 20261029) -> dict:
    rnd = random.Random(seed)
    papers = []
    for domain, pdir, meta in F.iter_documents(settings):
        note = pdir / "note.md"
        if not note.exists():
            continue
        text = note.read_text(encoding="utf-8", errors="replace")
        tldr = F.clean_section(F.section(text, ["TL;DR", "TLDR"]), 400)
        if len(tldr) < 30:
            continue
        papers.append({"doc_id": F.doc_id(domain, str(meta.get("id") or pdir.name)),
                       "title": str(meta.get("title") or ""), "tldr": tldr,
                       "domain": domain})
    rnd.shuffle(papers)
    half = n // 2
    cases = []
    for i, p in enumerate(papers[:half]):
        cases.append({"id": f"r{i+1:02d}", "kind": "title", "query": p["title"][:120],
                      "expect_doc": p["doc_id"], "domain": p["domain"]})
    for i, p in enumerate(papers[half:half * 2]):
        phrase = re.split(r"[。；;]", p["tldr"])[0][:80]
        cases.append({"id": f"s{i+1:02d}", "kind": "summary", "query": phrase,
                      "expect_doc": p["doc_id"], "domain": p["domain"]})
    data = {"version": 1, "created": __import__("time").strftime("%Y-%m-%d"),
            "note": "title 型=用标题反查自身；summary 型=用 TL;DR 首句反查自身", "cases": cases}
    (_ensure() / "retrieval.json").write_text(json.dumps(data, ensure_ascii=False, indent=1),
                                              encoding="utf-8")
    return data


def build_grounding(settings: Settings, *, n: int = 25, seed: int = 7) -> dict:
    """从真实 chunk 造正例；负例用另一篇的句子（标 unsupported）。"""
    from zjnote.core import store
    rnd = random.Random(seed)
    conn = store.connect(settings)
    try:
        rows = conn.execute(
            "SELECT doc_id, page, text FROM chunks WHERE source_type='pdf'"
            " AND length(text) > 400 ORDER BY RANDOM() LIMIT ?", (n * 2,)).fetchall()
    finally:
        conn.close()
    cases = []
    for i, r in enumerate(rows):
        sents = SENT.findall(r["text"])
        if not sents:
            continue
        claim = rnd.choice(sents).strip()
        kind = "support"
        evidence = r["text"][:1200]
        if i % 5 == 4 and len(rows) > i + 1:      # 每 5 条掺 1 条错配
            kind = "unsupported"
            evidence = rows[(i + 1) % len(rows)]["text"][:1200]
        cases.append({"id": f"g{len(cases)+1:02d}", "kind": kind, "claim": claim[:300],
                      "evidence": evidence, "doc_id": r["doc_id"], "page": r["page"]})
        if len(cases) >= n:
            break
    data = {"version": 1, "cases": cases}
    (_ensure() / "grounding.json").write_text(json.dumps(data, ensure_ascii=False, indent=1),
                                             encoding="utf-8")
    return data


def build_translate(settings: Settings, *, n: int = 30, seed: int = 11) -> dict:
    """挑 30 段英文原文（优先含数字/单位/缩写的句子，最能暴露译错）。"""
    from zjnote.core import store
    rnd = random.Random(seed)
    conn = store.connect(settings)
    try:
        rows = conn.execute(
            "SELECT doc_id, page, char_start, char_end, text FROM chunks"
            " WHERE source_type='pdf' AND length(text) > 500 ORDER BY RANDOM() LIMIT ?",
            (n * 4,)).fetchall()
    finally:
        conn.close()
    cases = []
    for r in rows:
        sents = [s.strip() for s in SENT.findall(r["text"])]
        cands = [s for s in sents if re.search(r"\d", s) and len(s) > 60] or sents
        if not cands:
            continue
        s = rnd.choice(cands)
        cases.append({"id": f"t{len(cases)+1:02d}", "doc_id": r["doc_id"], "page": r["page"],
                      "char_start": r["char_start"], "char_end": r["char_end"],
                      "source": s[:600], "target": ""})
        if len(cases) >= n:
            break
    data = {"version": 1, "note": "target 留空；评测时现场翻译并缓存，避免硬编码答案",
            "cases": cases}
    (_ensure() / "translate.json").write_text(json.dumps(data, ensure_ascii=False, indent=1),
                                             encoding="utf-8")
    return data


def build_survey(settings: Settings, *, k: int = 3) -> dict:
    from zjnote.survey import runs as runs_mod
    runs = []
    for s in runs_mod.list_slugs(settings):
        if s.get("chosen_at"):
            runs.append({"slug": s["slug"], "title": s["title"], "papers": s["papers_cnt"]})
        if len(runs) >= k:
            break
    data = {"version": 1, "dimensions": ["evidence_alignment", "no_outside_knowledge",
                                         "structure", "terminology", "no_fluff"],
            "pass_score": 4.0, "cases": runs}
    (_ensure() / "survey.json").write_text(json.dumps(data, ensure_ascii=False, indent=1),
                                          encoding="utf-8")
    return data


def build_all(settings: Settings) -> dict:
    return {"retrieval": _summary(build_retrieval(settings)),
            "grounding": _summary(build_grounding(settings)),
            "translate": _summary(build_translate(settings)),
            "survey": _summary(build_survey(settings))}


def _summary(d: dict) -> dict:
    return {"cases": len(d.get("cases") or []), "path": str(GOLD_DIR)}


def load(name: str) -> dict:
    p = GOLD_DIR / f"{name}.json"
    if not p.exists():
        raise FileNotFoundError(f"gold 不存在: {p}（先运行 zjnote qa gold --build（评估请直接跑 zjnote qa gold））")
    return json.loads(p.read_text(encoding="utf-8"))


def fingerprint(name: str) -> str:
    p = GOLD_DIR / f"{name}.json"
    return hashlib.sha1(p.read_bytes()).hexdigest()[:12] if p.exists() else ""
