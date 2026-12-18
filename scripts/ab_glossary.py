#!/usr/bin/env python3
"""术语表 **A/B 实验**（v1.34.0 收口后的效果验证，2026-11-15）。

## 问题
v1.34.0 引入了"每篇专属 + 领域"双术语表。用户要求：做一轮 **≥50 篇**的 A/B，
证明翻译质感（正文 + 图内文字）**明显提升**，且**必须完全正优化**（任何守卫指标都不许退化）。

## 设计（只有"术语表"这一个变量）
- **A 组（对照）**：`translate.doc_terms=False`（= v1.32.0 行为；本库 `domains/*/glossary.md` 基本为空）。
- **B 组（处理）**：默认开启文档级术语表（每篇 1 次建模，≤40 条）。
- 同一篇、同一段**原文**、同一个模型/温度；**两边都强制绕开缓存**（`force=True` / 包装 `chat_json`
  传 `use_cache=False`），避免"B 读到 A 的缓存"这种假阳性（图内翻译的 `prompt_version` 不含术语哈希，
  不绕缓存就会串味——这一点在 harness 里显式解决）。
- 每篇取 **3 段正文**（前 4 页里最长的 prose 块，互不重复）+ **1 个图区**（该篇图内文字最多的区域，≥8 条标签）。

## 指标
1. `adherence`（**越高越好**）：术语 T 出现在哪些单元里 → 这些单元的译文里出现 T 的 `zh` 的比例。
2. `consistency`（**越高越好**）：在 ≥2 个单元出现的术语里，"**每个**出现单元的译文都含 `zh`"的比例。
3. 守卫（**不许退化**）：`empty`（空译文比例）、`cjk`（含中文比例）、`len_ratio`（译文/原文字数比）、
   `num_keep`（原文数字被保留的比例）、`dup`（译文里出现重复 12-gram 的比例，防"复读"）。
4. 图内：`fig_ok`（非空标签比例）、`fig_adherence`（图内标签里的术语命中率）。

## 判定"完全正优化"
`adherence_B > adherence_A`（且差值在统计上不是噪声：配对检验 p<0.05）**且**
`consistency_B ≥ consistency_A` 且 **没有任何一篇**在任一守卫指标上超过容差
（empty/cjk: +2pp；len_ratio: ±15%；num_keep: −3pp；dup: +2pp）。

## 用法
    python3 scripts/ab_glossary.py --dry-run            # 只估预算（token/篇数/时长）
    python3 scripts/ab_glossary.py --limit 3 --pilot    # 小样本试跑
    python3 scripts/ab_glossary.py --limit 50           # 正式跑（可中断后续跑）
产出：`data/qa/ab_glossary/{pairs.jsonl,summary.json}`
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import re
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / ".pylibs"), str(ROOT)]

from zjnote.config import load_settings          # noqa: E402
from zjnote.core import files as F               # noqa: E402

OUT = ROOT / "data" / "qa" / "ab_glossary"

MAX_DOCS = 60
BODY_UNITS = 3
FIG_MIN_TEXTS = 8
TOKEN_CAP = 1_500_000          # 硬上限：预算超了**不跑**（用户纪律：先报预算、自停）
EST_GLOSSARY_TOK = 5_000
EST_BODY_IN, EST_BODY_OUT = 600, 350
EST_FIG_IN, EST_FIG_OUT = 900, 600
CJK = re.compile(r"[\u4e00-\u9fff]")
DUP_N = 12


def _sidecar(doc: str) -> Path:
    return ROOT / "data" / "figures" / doc.replace("/", "__")


def _fig_pages(doc: str) -> list[tuple[int, list[str]]]:
    """该篇有图内文字的页：[(page, [label,...]), ...]（按标签数降序）。"""
    out = []
    for f in sorted(_sidecar(doc).glob("p*.zh.json")):
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        pg = int(str(d.get("page") or f.name.lstrip("p").split(".")[0]))
        labels: list[str] = []
        for r in d.get("regions") or []:
            for t in r.get("texts") or []:
                s = str(t.get("source") or "").strip()
                if len(s) >= 2 and s.lower() not in {x.lower() for x in labels}:
                    labels.append(s)
        if labels:
            out.append((pg, labels))
    out.sort(key=lambda x: -len(x[1]))
    return out


def _body_blocks(s, doc: str, pages: int = 4) -> list[dict]:
    from zjnote.reading import layout as L
    from zjnote.reading import translate as T
    rows = []
    for p in range(1, pages + 1):
        try:
            pb = L.page_blocks(s, doc, p)
        except Exception:
            break
        for b in pb.get("blocks") or []:
            if str(b.get("role") or "") != "body":
                continue
            txt = str(b.get("text") or "").strip()
            if len(txt) < 300 or len(txt) > 2500:
                continue
            if T.is_formula(txt) or T.is_author_or_meta(txt) or T.is_garbled(txt):
                continue
            rows.append({"page": p, "block_id": str(b.get("block_id") or ""),
                         "text": txt, "chars": len(txt)})
    rows.sort(key=lambda x: -x["chars"])
    picked, seen_pages = [], set()
    for r in rows:                       # 尽量分散到不同页
        if r["page"] in seen_pages and len(picked) < BODY_UNITS:
            continue
        picked.append(r); seen_pages.add(r["page"])
        if len(picked) >= BODY_UNITS:
            break
    return picked[:BODY_UNITS]


def _select_sample(s, need: int, per_domain: int) -> list[dict]:
    """**快速分层选样**（v1.34.0 A/B，2026-11-15）。

    为什么重写：第一版在选样阶段就对每个候选调用 `layout.page_blocks()`（解析 4 页版面），
    60 篇要跑十几分钟——实测 `--dry-run` 直接超时。选样只该用**便宜信号**：
    `meta.json` 存在 + `paper.pdf` 存在 + 图内文字侧车的**标签数**（读一个小 JSON）。

    分层规则（保证"代表性"，不是只挑好样本）：
      · 方向（= `papers/<domain>/`，即库的真实方向）轮转取样，每个方向最多 `per_domain` 篇；
      · 方向内按图内标签数**排序后等距抽取**（而不是只取最多的前几篇）→ 大图/小图都覆盖；
      · 同时记录 `fig_pages` 与标签数，落 `sample.json` 可复算。
    返回 `[{doc, domain, fig_page, fig_labels, fig_pages}]`（正文块留到运行时再算，失败就换下一篇）。
    """
    by_dom: dict[str, list[dict]] = {}
    for meta in sorted(glob.glob(str(ROOT / "papers" / "*" / "*" / "meta.json"))):
        pdir = Path(meta).parent
        doc = f"{pdir.parent.name}/{pdir.name}"
        if not (pdir / "paper.pdf").is_file():
            continue
        figs = _fig_pages(doc)                      # 只读侧车 JSON
        if not figs or len(figs[0][1]) < FIG_MIN_TEXTS:
            continue
        by_dom.setdefault(pdir.parent.name, []).append({
            "doc": doc, "domain": pdir.parent.name,
            "fig_page": figs[0][0], "fig_labels": len(figs[0][1]),
            "fig_pages": len(figs),
        })
    # 方向排序：先按可用篇数降序（重点方向优先），再按名字；保证 ≥6 个方向参与
    doms = sorted(by_dom, key=lambda d: (-len(by_dom[d]), d))
    for d in doms:
        by_dom[d].sort(key=lambda x: x["fig_labels"])
    picked: list[dict] = []
    i = 0
    while len(picked) < need:
        progressed = False
        for d in doms:
            group = by_dom[d]
            if not group:
                continue
            # 等距抽取：从低到高取第 i 个位置（i 逐轮递增），大图小图都被覆盖
            idx = min(i, len(group) - 1)
            item = group.pop(idx)
            picked.append(item)
            progressed = True
            if len(picked) >= need:
                break
            if sum(1 for x in picked if x["domain"] == d) >= per_domain:
                by_dom[d] = []
        if not progressed:
            break
        i += 1
    return picked[:need]


def _variants(term: str) -> list[str]:
    from zjnote.reading import docterms as DT
    return DT._variants(term)


def _term_re(term: str):
    vs = _variants(term) or [term.lower()]
    parts = [re.escape(v) for v in vs]
    return re.compile(r"(?<![A-Za-z0-9])(?:" + "|".join(parts) + r")(?:e?s)?(?![A-Za-z0-9])", re.I)


def _metrics(units: list[dict], terms: dict, target: str = "zh") -> dict:
    """units: [{source, target, kind}]；terms: {en: {zh,note}}。"""
    occ, hit, all_hit, n_multi = {}, {}, 0, 0
    for t, meta in (terms or {}).items():
        zh = str((meta or {}).get("zh") or "")
        if not zh:
            continue
        rx = _term_re(t)
        appearing = [u for u in units if rx.search(u["source"] or "")]
        if not appearing:
            continue
        n_hit = 0
        for u in appearing:
            if zh in (u.get("target") or ""):
                n_hit += 1
        occ[t] = len(appearing)
        hit[t] = n_hit
        if len(appearing) >= 2:
            n_multi += 1
            if n_hit == len(appearing):
                all_hit += 1
    tot_occ = sum(occ.values())
    return {
        "terms_seen": len(occ),
        "occ": tot_occ,
        "hit": sum(hit.values()),
        "adherence": (sum(hit.values()) / tot_occ) if tot_occ else None,
        "multi_terms": n_multi,
        "consistent": (all_hit / n_multi) if n_multi else None,
        "hits": hit, "occ_map": occ,
    }


def _guards(units: list[dict]) -> dict:
    n = len(units) or 1
    nonempty = [u for u in units if (u.get("target") or "").strip()]
    src_chars = sum(len(u["source"] or "") for u in units) or 1
    tgt_chars = sum(len(u.get("target") or "") for u in units)
    nums = []
    for u in units:
        for num in re.findall(r"\d+(?:\.\d+)?", u["source"] or ""):
            nums.append(num in (u.get("target") or ""))
    dup = 0
    for u in nonempty:
        words = re.findall(r"[\u4e00-\u9fff]{2,}", u.get("target") or "")
        grams = ["".join(words[i:i + DUP_N]) for i in range(0, max(0, len(words) - DUP_N + 1))]
        if grams and len(grams) != len(set(grams)):
            dup += 1
    return {
        "empty": 1 - len(nonempty) / n,
        "cjk": sum(1 for u in units if CJK.search(u.get("target") or "")) / n,
        "len_ratio": tgt_chars / src_chars,
        "num_keep": (sum(nums) / len(nums)) if nums else None,
        "dup": dup / max(1, len(nonempty)),
    }


def _translate_body(s, llm, text: str, terms: dict) -> dict:
    from zjnote.reading import translate as T
    return T.translate_text(s, llm, text, terms=terms, force=True)


def _translate_fig(s, llm, doc: str, page: int, idx: int, labels: list[str], use_terms: bool):
    """图内翻译：**强制不吃缓存**（否则 B 会撞到 A 的缓存键，见模块 docstring）。"""
    from zjnote.reading import figures as FG
    saved = dict(s.translate or {})
    orig_chat = llm.chat_json

    def _no_cache(task, messages, **kw):
        kw["use_cache"] = False
        return orig_chat(task, messages, **kw)

    try:
        if use_terms:
            s.translate.pop("doc_terms", None)
        else:
            s.translate["doc_terms"] = False
        llm.chat_json = _no_cache
        return FG._translate_texts(s, llm, doc, page, idx, list(labels), target="zh")
    finally:
        llm.chat_json = orig_chat
        s.translate.clear(); s.translate.update(saved)


def _pair_key(doc: str, arm: str, unit: str) -> str:
    return f"{doc}|{arm}|{unit}"


def run(args) -> int:
    from zjnote.llm.client import LLM
    from zjnote.reading import docterms as DT
    s = load_settings()
    OUT.mkdir(parents=True, exist_ok=True)
    pairs_path = OUT / "pairs.jsonl"
    done = set()
    if pairs_path.is_file() and not args.restart:
        for ln in pairs_path.read_text(encoding="utf-8").splitlines():
            try:
                d = json.loads(ln)
                done.add(d["key"])
            except Exception:
                pass

    sample = _select_sample(s, need=args.limit, per_domain=args.per_domain)
    if not sample:
        print("[ab] 没有满足条件的文档（需要 PDF + 图内文字 ≥8 条）")
        return 1
    (OUT / "sample.json").write_text(
        json.dumps({"n": len(sample), "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                    "rule": "方向轮转 + 方向内按图内标签数等距抽取 + 每方向上限",
                    "docs": sample}, ensure_ascii=False, indent=1), encoding="utf-8")
    domains_n = len({x["domain"] for x in sample})

    # ---- 预算（先报，再跑） ----
    plan = [{"doc": x["doc"], "fig_page": x["fig_page"], "fig_labels": x["fig_labels"],
             "body": None} for x in sample]
    est_terms = len(sample) * EST_GLOSSARY_TOK
    est_body = len(sample) * BODY_UNITS * (EST_BODY_IN + EST_BODY_OUT) * 2
    est_fig = sum(1 for p in plan) * (EST_FIG_IN + EST_FIG_OUT) * 2
    est = est_terms + est_body + est_fig
    print(f"[ab] 选样：**{len(sample)} 篇 / {domains_n} 个方向**（清单 data/qa/ab_glossary/sample.json）· "
          f"图区 {len(plan)} 个（标签合计 {sum(p['fig_labels'] for p in plan)} 条）")
    print(f"[ab] 预算：术语建模 ≈{est_terms:,} + 正文 A/B ≈{est_body:,} + 图内 A/B ≈{est_fig:,} "
          f"= **≈{est:,} token**（硬上限 {TOKEN_CAP:,}）")
    if est > TOKEN_CAP:
        print(f"[ab] 估算超过硬上限 {TOKEN_CAP:,} → 拒绝启动（请调小 --limit）")
        return 2
    if args.dry_run:
        print("[ab] --dry-run：不调用模型")
        return 0

    t0 = time.time()
    n_done = 0
    with pairs_path.open("a", encoding="utf-8") as fout, LLM(s) as llm:
        for item in plan:
            doc = item["doc"]
            gl = DT.load(s, doc)
            if not gl or args.rebuild_terms:
                if not DT.enabled(s):
                    print("[ab] doc_terms 关闭 → 无法做 B 组，退出"); return 3
                try:
                    DT.build_terms(s, llm, doc, force=args.rebuild_terms)
                except Exception as e:
                    print(f"[ab] {doc} 术语建模失败：{type(e).__name__}: {e}")
                    continue
                gl = DT.load(s, doc)
            terms = (gl or {}).get("terms") or {}
            if not terms:
                print(f"[ab] {doc} 没有术语表，跳过"); continue

            body = _body_blocks(s, doc)
            if len(body) < BODY_UNITS:
                print(f"[ab] {doc} 正文块不足（{len(body)}）→ 跳过"); continue
            units = {"body": body}
            # ---- 正文 A/B ----
            for arm in ("A", "B"):
                tm = {} if arm == "A" else terms
                got = []
                for u in units["body"]:
                    key = _pair_key(doc, arm, f"body:{u['block_id']}")
                    if key in done:
                        got.append(None); continue
                    r = _translate_body(s, llm, u["text"], tm)
                    rec = {"key": key, "doc": doc, "arm": arm, "unit": f"body:{u['block_id']}",
                           "page": u["page"], "source": u["text"],
                           "target": r.get("text") or "", "error": r.get("error") or ""}
                    fout.write(json.dumps(rec, ensure_ascii=False) + "\n"); fout.flush()
                    done.add(key); n_done += 1
            # ---- 图内 A/B ----
            _figs = _fig_pages(doc)
            if not _figs:
                print(f"[ab] {doc} 图区不可用 → 跳过图内 A/B"); continue
            fpage, flabels = _figs[0]
            for arm in ("A", "B"):
                names = [n for n in flabels]
                key = _pair_key(doc, arm, "fig")
                if key in done:
                    continue
                try:
                    tmap, _cached, err = _translate_fig(s, llm, doc, fpage, 0, names,
                                                        use_terms=(arm == "B"))
                except Exception as e:
                    tmap, err = {}, f"{type(e).__name__}: {e}"
                rec = {"key": key, "doc": doc, "arm": arm, "unit": "fig", "page": fpage,
                       "sources": names,
                       "targets": [tmap.get(i, "") for i in range(len(names))],
                       "error": err or ""}
                fout.write(json.dumps(rec, ensure_ascii=False) + "\n"); fout.flush()
                done.add(key); n_done += 1
            print(f"[ab] {doc} ok（累计新记录 {n_done}，用时 {time.time()-t0:.0f}s）", flush=True)

    print(f"[ab] 采集完成：{n_done} 条新记录 → {pairs_path}")
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=50)
    ap.add_argument("--per-domain", type=int, default=8)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--pilot", action="store_true", help="小样本试跑（= --limit 3）")
    ap.add_argument("--restart", action="store_true", help="忽略已有记录，从零开始")
    ap.add_argument("--rebuild-terms", action="store_true", help="强制重建术语表（会多花 1 次/篇）")
    a = ap.parse_args()
    if a.pilot:
        a.limit = min(a.limit, 3)
    raise SystemExit(run(a))
