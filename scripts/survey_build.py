#!/usr/bin/env python3
"""survey_build.py —— 生成 notes/surveys/ 下的"研究进展综述"（供 GUI 综述页使用）。

【双层架构，弹性优先】
  · 骨架A（零幻觉保底）：切片论文集合 + note.md 的 TL;DR/核心贡献字段直接汇编，
    任何一条引用都来自库内真实论文（bibkey 白名单内）。
  · LLM 段（可插拔）：引言/小结行文串联。LLM 输出经"白名单校验+违规句子清除"，
    绝不引入库外引用；网关不可用时自动降级为纯汇编骨架（frontmatter 标 llm:false）。

【切片层级】
  dom--<domain>           每个 meta.domain 一篇总览
  sub--<domain>--<tag>    domain 内按 tag 细分（≥min_branch_papers 出篇）
  theme--<tag>            跨域 tag 主题（≥min_theme_papers 且覆盖 ≥2 个 domain 出篇）
切片完全由当下数据驱动：新论文入库后 tag / domain 变化，重跑本脚本即自动跟随。

【引用记号】`[[@<bibkey>]]`（无 bibkey 时用 domain/id 复合 key）。
  生成时对全文做白名单扫描，凡非本切片论文集合内的 key 一律清除所在句并记 problems。
  前端（webapp.html 综述页）负责把 [[@key]] 渲染成悬浮引用徽标。

【增量】.state.json 记录每切片论文集合指纹（域/id+meta/note mtime 哈希）；
  仅论文集合有变化的切片才会重写，--force 可全量重建。

用法：
  python3 survey_build.py --all                  # 默认增量（含 LLM 段，若 spec 允许）
  python3 survey_build.py --all --no-llm         # 纯汇编骨架（离线可跑）
  python3 survey_build.py --slice dom--dc-network
  python3 survey_build.py --all --dry-run        # 只看切片与数量
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

import common
import cite as cite_mod

SPEC_PATH = Path(__file__).with_name("survey_spec.json")
OUT_DIR = common.ROOT / "notes" / "surveys"
STATE_PATH = OUT_DIR / ".state.json"
INDEX_PATH = OUT_DIR / "index.json"
PROBLEMS_PATH = OUT_DIR / "_problems.json"

RE_CIT = re.compile(r"\[\[@([^\]]+)\]\]")


def load_spec() -> dict:
    defaults = {
        "min_branch_papers": 6,
        "min_theme_papers": 12,
        "max_rep_domain": 30,
        "max_rep_branch": 40,
        "max_rep_theme": 30,
        "tldr_clip_chars": 230,
        "contribution_clip_chars": 180,
        "llm": True,
        "llm_model": "DeepSeek-V4-Flash",
        "llm_max_citations_intro": 8,
        "ignore_tags": [],
        "domain_title_override": {},
        "theme_title_override": {},
        # topic 聚类层（C1）：题名 unigram+bigram → 简易聚类
        "topic_max_clusters": 12,
        "topic_min_size": 8,
        "topic_df_min_frac": 0.02,
        "topic_df_min_abs": 3,
        "topic_df_max_frac": 0.25,
        "max_rep_topic": 30,
    }
    if SPEC_PATH.exists():
        try:
            user = json.loads(SPEC_PATH.read_text(encoding="utf-8"))
            for k, v in user.items():
                if not k.startswith("_"):
                    defaults[k] = v
        except Exception as e:
            print(f"[survey] 读取 survey_spec.json 失败，使用默认值: {e}", file=sys.stderr)
    return defaults


# ---------------------------------------------------------------------------
# 数据加载与归一化
# ---------------------------------------------------------------------------

def _loose_str(v) -> str:
    if v is None:
        return ""
    if isinstance(v, list):
        return ", ".join(str(x) for x in v)
    return str(v)


def load_papers() -> list[dict]:
    """iter_papers → 归一化记录：引用 key、tags 列表、note 节字段。"""
    rows = []
    for domain, pdir, meta in common.iter_papers():
        pid = str(meta.get("id") or pdir.name)
        bibkey = (meta.get("bibkey") or "").strip()
        # 键名卫生：bibkey 必须可被前端正则 [A-Za-z0-9._/-]+ 逐字匹配；
        # 含占位符/中文等脏键（见 E9）改退为 domain/id 复合键，保证引用记号可解析。
        ckey = bibkey if re.fullmatch(r"[A-Za-z0-9._/-]+", bibkey) else f"{domain}/{pid}"
        nf = pdir / "note.md"
        rows.append({
            "domain": domain,
            "id": pid,
            "title": _loose_str(meta.get("title")) or pid,
            "authors": meta.get("authors") or [],
            "year": str(meta.get("year") or "").strip(),
            "venue": _loose_str(meta.get("venue")),
            "tags": [str(t).strip() for t in (meta.get("tags") or []) if str(t).strip()],
            "bibkey": bibkey,
            "ckey": ckey,
            "status": str(meta.get("status") or "unread"),
            "added": str(meta.get("added") or ""),
            "note_path": nf if nf.exists() else None,
            "note": nf.read_text(encoding="utf-8", errors="replace") if nf.exists() else "",
        })
    return rows


def extract_note_section(note: str, names: list[str]) -> str:
    """从 note.md 抽取指定小节正文（## 或 ### 标题），清理为单行。"""
    if not note:
        return ""
    alt = "|".join(re.escape(n) for n in names)
    m = re.search(rf"^#{{2,3}}[ \t]*(?:{alt})[ \t]*$", note, re.M | re.I)
    if not m:
        return ""
    start = m.end()
    nxt = re.search(r"^#{2,3}[ \t]", note[start:], re.M)
    body = note[start:start + nxt.start()] if nxt else note[start:]
    # 去 frontmatter 残留/代码围栏/多余换行
    body = re.sub(r"```[\s\S]*?```", " ", body)
    body = re.sub(r"\s*\n\s*", " ", body).strip()
    return body


def extract_bullets(note: str, names: list[str]) -> list[str]:
    """抽取小节下的列表项（- 开头）。"""
    body = extract_note_section_raw(note, names)
    return [b.strip() for b in re.findall(r"^\s*-\s+(.+)$", body, re.M) if b.strip()]


def extract_note_section_raw(note: str, names: list[str]) -> str:
    if not note:
        return ""
    alt = "|".join(re.escape(n) for n in names)
    m = re.search(rf"^#{{2,3}}[ \t]*(?:{alt})[ \t]*$", note, re.M | re.I)
    if not m:
        return ""
    start = m.end()
    nxt = re.search(r"^#{2,3}[ \t]", note[start:], re.M)
    return note[start:start + nxt.start()] if nxt else note[start:]


def clip(s: str, n: int) -> str:
    s = re.sub(r"\s+", " ", s or "").strip()
    return s if len(s) <= n else s[: n - 1].rstrip("，。；、 ") + "…"


# ---------------------------------------------------------------------------
# 切片
# ---------------------------------------------------------------------------

def domain_display(slug: str, spec: dict) -> str:
    ov = spec.get("domain_title_override", {}).get(slug)
    if ov:
        return ov
    # registry.md 表格兜底
    reg = common.ROOT / "domains" / "registry.md"
    if reg.exists():
        for line in reg.read_text(encoding="utf-8").splitlines():
            if line.strip().startswith(f"| `{slug}`"):
                cells = [c.strip().strip("`") for c in line.strip().strip("|").split("|")]
                if len(cells) >= 2 and cells[1]:
                    return cells[1]
    return slug


def build_slices(papers: list[dict], spec: dict) -> list[dict]:
    """返回切片描述列表：{slug, kind, title, papers, ign}。"""
    slices = []
    domains: dict[str, list[dict]] = {}
    for p in papers:
        domains.setdefault(p["domain"], []).append(p)

    ignore = set(spec.get("ignore_tags") or [])

    # L1 domain
    for d, ps in sorted(domains.items(), key=lambda x: -len(x[1])):
        slices.append({
            "slug": f"dom--{d}", "kind": "dom", "domain": d, "key": d,
            "title": f"{domain_display(d, spec)} · 研究进展综述",
            "papers": ps, "max_rep": spec["max_rep_domain"],
        })

    # L2 domain × tag
    for d, ps in sorted(domains.items()):
        tags: dict[str, list[dict]] = {}
        for p in ps:
            for t in p["tags"]:
                if t in ignore or t == d:
                    continue
                tags.setdefault(t, []).append(p)
        for t, tp in sorted(tags.items(), key=lambda x: -len(x[1])):
            if len(tp) < spec["min_branch_papers"]:
                continue
            slices.append({
                "slug": f"sub--{d}--{t}", "kind": "sub", "domain": d, "key": t,
                "title": f"{domain_display(d, spec)} › {t}",
                "papers": tp, "max_rep": spec["max_rep_branch"],
            })

    # L3 cross-domain theme
    themes: dict[str, list[dict]] = {}
    for p in papers:
        for t in p["tags"]:
            if t in ignore:
                continue
            themes.setdefault(t, []).append(p)
    for t, tp in sorted(themes.items(), key=lambda x: -len(x[1])):
        if len(tp) < spec["min_theme_papers"]:
            continue
        if len({p["domain"] for p in tp}) < 2:
            continue  # 仅单域出现 → 与 L2 重复，跳过
        tname = spec.get("theme_title_override", {}).get(t, t)
        slices.append({
            "slug": f"theme--{t}", "kind": "theme", "domain": "", "key": t,
            "title": f"跨域主题 · {tname}",
            "papers": tp, "max_rep": spec["max_rep_theme"],
        })

    # L4 topic 聚类切片（每域 ≤topic_max_clusters 簇、簇内 ≥topic_min_size 篇）
    for d, ps in sorted(domains.items()):
        slices.extend(build_topic_slices(d, ps, spec))
    return slices


# ---------------------------------------------------------------------------
# topic 聚类（C1 · 纯标准库确定性 k-means；特征=题名 unigram+bigram）
# ---------------------------------------------------------------------------

_TOPIC_STOP = {
    "the", "a", "an", "of", "for", "and", "on", "in", "to", "with", "via",
    "by", "from", "at", "as", "is", "are", "be", "using", "based", "towards",
    "toward", "against", "into", "over", "under", "between", "through",
    "their", "its", "our", "your", "his", "her", "we", "they", "this",
    "that", "these", "those", "all", "each", "both", "such", "when", "what",
    "how", "why", "which", "who", "whom", "about", "after", "before", "during",
    # E8 抽取在部分题名留下的 arXiv 水印碎片（影响 df 统计，需剔除）
    "arxiv", "cs", "lg", "astro", "ph", "eess", "sy", "dc", "ni",
    "jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct",
    "nov", "dec",
}
_TOPIC_WORD = re.compile(r"[A-Za-z0-9][A-Za-z0-9\-]*")
_TOPIC_CAMEL = re.compile(r"[A-Z]?[a-z0-9]+|[A-Z]+(?![a-z])")
# 领域常见缩写：Camel 切分前先整词命中就直接保留（如 MoE/GPU/LLM），
# 否则会被切出 mo、ll 这类碎标签；同时作为 <3 字母词元的放行白名单
_TOPIC_KEEP = {"moe", "llm", "llms", "gpu", "gpus", "ai", "cpo", "npo", "lpo",
               "ocs", "rdma", "nccl", "fp8", "pde", "si", "sic", "inn",
               "slo", "slos", "tco", "dsp", "pam", "wdm", "sdm", "tdm"}


def _topic_features(title: str) -> list[str]:
    """题名词元：连字符复合词整体保留；常见缩写整词命中保留（MoE/GPU/LLM…）；
    其余按 CamelCase 切分（兼容 E8 粘连题名）。剔除纯数字、版本号(v1/v2)、
    停用词与未放行的 <3 字母词元，再生成 unigram+bigram。"""
    toks: list[str] = []
    for chunk in _TOPIC_WORD.findall(title):
        c = chunk.strip("-")
        if not c:
            continue
        low = c.lower()
        if low in _TOPIC_KEEP:
            toks.append(low)
            continue
        if "-" in c:
            toks.append(low)
        else:
            toks.extend(w.lower() for w in _TOPIC_CAMEL.findall(c))
    toks = [w for w in toks
            if w and (w in _TOPIC_KEEP or len(w) >= 3)
            and w not in _TOPIC_STOP and not re.fullmatch(r"v?\d+", w)]
    grams = list(toks)
    grams += [f"{toks[i]}~{toks[i+1]}" for i in range(len(toks) - 1)]
    return grams


def build_topic_slices(domain: str, ps: list[dict], spec: dict) -> list[dict]:
    """单域题名聚类切片。df 窗口 [max(min_abs, df_min_frac·n), df_max_frac·n]；
    簇判定 k-means（binary 向量 + 余弦 + farthest-first 初始化，全程确定性）。"""
    n = len(ps)
    min_size = max(2, int(spec["topic_min_size"]))
    max_clusters = max(1, int(spec["topic_max_clusters"]))
    if n < min_size * 2:
        return []

    docs = sorted(ps, key=lambda p: (p["domain"], p["id"]))
    feats = [_topic_features(p["title"]) for p in docs]
    df: dict[str, int] = {}
    for fs in feats:
        for t in set(fs):
            df[t] = df.get(t, 0) + 1
    min_df = max(int(spec["topic_df_min_abs"]), int(spec["topic_df_min_frac"] * n))
    max_df = max(min_df, int(spec["topic_df_max_frac"] * n))
    vocab = {t for t, c in df.items() if min_df <= c <= max_df}
    if len(vocab) < 2:
        return []

    # tf-idf 权重：通用词降权、判别词升权，抑制“最大簇拉拢”退化
    import math
    idf = {t: math.log((n + 1) / (df[t] + 1)) + 1.0 for t in vocab}
    vec = []
    for fs in feats:
        v: dict[str, float] = {}
        for t in fs:
            if t in vocab:
                v[t] = v.get(t, 0.0) + idf[t]
        vec.append(v)

    def cos(a: dict, b: dict) -> float:
        if not a or not b:
            return 0.0
        small, big = (a, b) if len(a) <= len(b) else (b, a)
        num = sum(w * big.get(t, 0.0) for t, w in small.items())
        na = sum(x * x for x in a.values()) ** 0.5
        nb = sum(x * x for x in b.values()) ** 0.5
        return num / (na * nb + 1e-12)

    k = min(max_clusters, max(2, n // min_size))
    # 空向量文档（E8 粘连/水印题名挑不出词元）无法聚类，最后归入最大簇
    valid = [i for i in range(n) if vec[i]]
    if len(valid) < min_size:
        return []
    k = max(1, min(k, len(valid)))
    # farthest-first 确定性种子选择：仅在非空向量文档中；起点=范数最大者
    init0 = max(valid, key=lambda i: (sum(v * v for v in vec[i].values()), -i))
    init_idx = [init0]
    while len(init_idx) < k:
        worst, worst_d = -1, -1.0
        for i in valid:
            if i in init_idx:
                continue
            d = min(1.0 - cos(vec[i], vec[c]) for c in init_idx)
            if d > worst_d:
                worst, worst_d = i, d
        if worst < 0:
            break
        init_idx.append(worst)
    k = len(init_idx)
    centers: list[dict[str, float]] = [vec[i] for i in init_idx]

    # 指派：仅正向重叠才入簇；零分文档暂记 -1（避免平局全倒向簇 0）
    def assign_step(cents: list[dict[str, float]]) -> list[int]:
        out = []
        for i in range(n):
            best, best_s = -1, 0.0
            for ci, cen in enumerate(cents):
                sc = cos(vec[i], cen)
                if sc > best_s + 1e-12:
                    best, best_s = ci, sc
            out.append(best)
        return out

    # Lloyd 迭代（按组大小重排保持确定性；空簇保留旧质心）
    assign = [0] * n
    for _ in range(30):
        prev = assign
        assign = assign_step(centers)
        if assign == prev:
            break
        groups: dict[int, list[int]] = {}
        for i, c in enumerate(assign):
            if c >= 0:
                groups.setdefault(c, []).append(i)
        order = sorted(range(len(centers)), key=lambda c: -len(groups.get(c, [])))
        remap = {old: new for new, old in enumerate(order)}
        new_centers = []
        for c in order:
            memb = groups.get(c, [])
            if not memb:
                new_centers.append(centers[c])  # 空簇：保留旧质心防塌缩
                continue
            cen: dict[str, float] = {}
            for i in memb:
                for t, w in vec[i].items():
                    cen[t] = cen.get(t, 0.0) + w
            for t in cen:
                cen[t] /= len(memb)
            new_centers.append(cen)
        centers = new_centers
        assign = [remap[c] if c >= 0 else -1 for c in assign]

    # 小簇吸收（单遍）+ 未指派文档归并：候选=达标簇，择优规则 (score, 簇更大, 序号更小)
    def cluster_sizes(a):
        cs: dict[int, int] = {}
        for c in a:
            if c >= 0:
                cs[c] = cs.get(c, 0) + 1
        return cs
    sizes = cluster_sizes(assign)
    big = sorted([c for c, s in sizes.items() if s >= min_size])
    if big:
        def best_of(v: dict) -> int:
            scored = sorted(big, key=lambda c: (-cos(v, centers[c]),
                                                -sizes.get(c, 0), c))
            return scored[0]
        for i in range(n):
            if assign[i] < 0 or sizes.get(assign[i], 0) < min_size:
                assign[i] = best_of(vec[i])
        sizes = cluster_sizes(assign)

    out = []
    used_labels: set[str] = set()
    final_groups: dict[int, list[int]] = {}
    for i, c in enumerate(assign):
        final_groups.setdefault(c, []).append(i)
    for c, memb in sorted(final_groups.items(), key=lambda x: -len(x[1])):
        if len(memb) < min_size:
            continue
        cen = centers[c]
        # 簇标签 = 簇内质心权重最高且未被用过的 term
        label = ""
        for t, _ in sorted(cen.items(), key=lambda x: -x[1]):
            tlab = re.sub(r"[^a-z0-9\-]+", "-", t.lower()).strip("-")
            if tlab and tlab not in used_labels:
                label = tlab
                break
        if not label:
            label = f"t{c}"
        used_labels.add(label)
        papers = [docs[i] for i in memb]
        disp = label.replace("~", " ")
        out.append({
            "slug": f"topic--{domain}--{label}",
            "kind": "topic", "domain": domain, "key": label,
            "title": f"{domain_display(domain, spec)} · 主题聚类：{disp}",
            "papers": papers, "max_rep": spec.get("max_rep_topic", 30),
        })
    return out


# ---------------------------------------------------------------------------
# LLM 段（白名单校验防幻觉）
# ---------------------------------------------------------------------------

def _llm_chat(messages, model):
    import ask
    return ask.llm_chat(messages, model=model, timeout=180)


def sanitize_llm(text: str, allowed_keys: set[str], where: str,
                 problems: list[dict]) -> str:
    """[[@key]] 白名单校验：库外 key → 删整句并记问题。空输出 → 返回 ''。"""
    if not text or not text.strip():
        return ""
    # 剥掉 LLM 给引用记号加的反引号/代码围栏（防 md 渲染乱码）
    text = re.sub(r"`{1,3}\s*(\[\[@[^\]]+\]\])\s*`{1,3}", r"\1", text)
    # 找出所有坏 key
    dropped: list[str] = []
    keys = RE_CIT.findall(text)
    bad_keys = [k for k in keys if k not in allowed_keys]
    if bad_keys:
        # 逐句清除含坏 key 的句（按 。！？\n 断句）
        def clean(txt):
            sents = re.split(r"(?<=[。！？!?])", txt)
            keep = []
            for s in sents:
                ks = RE_CIT.findall(s)
                if any(k not in allowed_keys for k in ks):
                    dropped.append(s.strip())
                    continue
                keep.append(s)
            return "".join(keep)
        text = clean(text)
    if bad_keys or dropped:
        problems.append({
            "where": where,
            "bad_keys": sorted(set(bad_keys)),
            "dropped_sentences": dropped,
            "at": datetime.now().isoformat(timespec="seconds"),
        })
    return text.strip()


def llm_intro(slice_desc: dict, reps: list[dict], spec: dict) -> tuple[str, list[dict]]:
    """引言 + 小结 → (text, problems)。"""
    papers = slice_desc["papers"]
    allowed = {p["ckey"] for p in papers}
    years = sorted({p["year"] for p in papers if p["year"]})
    y_span = f"{years[0]}–{years[-1]}" if years else "（年份未知）"
    tag_cnt: dict[str, int] = {}
    for p in papers:
        for t in p["tags"]:
            tag_cnt[t] = tag_cnt.get(t, 0) + 1
    top_tags = ", ".join(t for t, _ in sorted(tag_cnt.items(), key=lambda x: -x[1])[:8])
    titles_block = "\n".join(
        f"- [[@{p['ckey']}]] {p['title']} ({p['year'] or '?'})"
        for p in reps[:25]
    )
    sys_p = (
        "你是资深科研综述作者。只使用【素材】中给出的事实：论文标题、年份、标签、"
        "摘要片段；允许通过 `[[@bibkey]]` 引用素材中列出的论文，但除此之外"
        "不得引用任何素材外文献、不得编造数字与结论。语言：中文，学术行文，"
        "避免空泛形容词。"
    )
    user = f"""【任务】为下面这个研究切片写综述引言（2–3 段，每段 3–5 句）：
- 切片：《{slice_desc['title']}》
- 规模：{len(papers)} 篇入库论文，年份跨 {y_span}
- 高频标签：{top_tags or '（无）'}

【素材（代表论文，含引用记号）】
{titles_block}

【要求】
1. 第 1 段定位该切片的研究问题与背景；
2. 第 2 段按时间/标签脉络概括演进主线，锚定至少 2 处 `[[@key]]` 引用（key 必须逐字取自素材列表）；
3. 如写第 3 段，指出当前活跃子方向；
4. 引言中出现 `[[@key]]` 引用总数 ≤ {spec['llm_max_citations_intro']} 个。"""
    problems: list[dict] = []
    try:
        raw = _llm_chat([{"role": "system", "content": sys_p},
                         {"role": "user", "content": user}], spec["llm_model"])
        text = sanitize_llm(raw, allowed, slice_desc["slug"] + "/intro", problems)
    except Exception as e:
        problems.append({"where": slice_desc["slug"] + "/intro",
                         "error": f"{type(e).__name__}: {e}"})
        text = ""
    return text, problems


def llm_outlook(slice_desc: dict, reps: list[dict], spec: dict) -> tuple[str, list[dict]]:
    papers = slice_desc["papers"]
    allowed = {p["ckey"] for p in papers}
    evidence = []
    for p in reps[:18]:
        tldr = clip(extract_note_section(p["note"], ["TL;DR", "TLDR"]), 160)
        if tldr:
            evidence.append(f"- [[@{p['ckey']}]] {p['title']} ({p['year'] or '?'}): {tldr}")
    sys_p = ("你是资深科研综述作者。只能基于【证据】归纳趋势；每条趋势必须至少"
             "锚定一条 `[[@key]]` 引用（key 逐字来自证据）；不得外推无证据的结论。"
             "语言：中文。")
    user = f"""【任务】为切片《{slice_desc['title']}》（共 {len(papers)} 篇）写"小结与研究展望"（3–5 个要点，用 - 列表）。

【证据（论文 + 摘要片段）】
{chr(10).join(evidence) if evidence else '（无笔记摘要，请基于元数据保守概述）'}

【要求】
1. 先 2–3 句总述该切片当前格局；
2. 列表每条 = 一个趋势/空白点 + 至少 1 处 `[[@key]]` 锚点；
3. 不写与证据无关的套话。"""
    problems: list[dict] = []
    try:
        raw = _llm_chat([{"role": "system", "content": sys_p},
                         {"role": "user", "content": user}], spec["llm_model"])
        text = sanitize_llm(raw, allowed, slice_desc["slug"] + "/outlook", problems)
        if text and not RE_CIT.search(text):
            problems.append({"where": slice_desc["slug"] + "/outlook",
                             "warning": "小结段无任何 [[@key]] 锚点，已保留但标 [待人工复核]"})
            text += "\n\n> [待人工复核] 本段为 LLM 归纳但未附引用锚点，可信度低于有锚点条目。"
    except Exception as e:
        problems.append({"where": slice_desc["slug"] + "/outlook",
                         "error": f"{type(e).__name__}: {e}"})
        text = ""
    return text, problems


# ---------------------------------------------------------------------------
# 骨架汇编
# ---------------------------------------------------------------------------

def first_author_short(authors) -> str:
    if not authors:
        return ""
    a = str(authors[0])
    parts = a.split()
    fam = parts[-1] if parts else a
    return fam


def pick_reps(papers: list[dict], limit: int) -> list[dict]:
    """代表论文：有笔记优先，按年份倒序；不足的用无笔记条目补足。"""
    def key(p):
        return (p["year"] or "0000", p["added"] or "")
    with_note = sorted([p for p in papers if p["note"]], key=key, reverse=True)
    no_note = sorted([p for p in papers if not p["note"]], key=key, reverse=True)
    reps = with_note[: limit]
    if len(reps) < min(limit, 8):  # 笔记太少时补元数据条目，保证骨架可读
        need = min(limit, 8) - len(reps)
        reps += no_note[: max(need, 0)]
    return reps


def assemble(slice_desc: dict, spec: dict, use_llm: bool) -> tuple[str, dict]:
    """生成一篇综述的完整 markdown + 元信息。返回 (text, info)。"""
    title = slice_desc["title"]
    papers = slice_desc["papers"]
    reps = pick_reps(papers, slice_desc["max_rep"])
    allowed = {p["ckey"] for p in reps}
    years = sorted({p["year"] for p in papers if p["year"]})
    y_span = f"{years[0]}–{years[-1]}" if years else "（年份未知）"
    domains = sorted({p["domain"] for p in papers})
    problems: list[dict] = []
    llm_used = {"intro": False, "outlook": False}

    # ---- 引言 ----
    intro = ""
    if use_llm:
        intro, pr = llm_intro(slice_desc, reps, spec)
        problems.extend(pr)
        llm_used["intro"] = bool(intro)
    if not intro:
        intro = (
            f"本词条汇总本库 **{title}** 切片下共 **{len(papers)}** 篇论文"
            f"（领域：{', '.join(domains)}；年份跨 {y_span}）。"
            "下文按年份脉络给出发展概览，再逐篇陈列代表研究的方法与结论；"
            "正文所有引用均来自本库论文，可用悬浮卡片查看笔记要点并跳转详情。"
        )

    # ---- 时间线 ----
    by_year: dict[str, list[dict]] = {}
    for p in papers:
        by_year.setdefault(p["year"] or "未知", []).append(p)
    def _ykey(y: str):
        # 数值年份倒序在前；非数值（如 "未知"）置末
        return (0, -int(y)) if y.isdigit() else (1, 0)
    timeline = []
    for y in sorted(by_year, key=_ykey):
        ps = by_year[y]
        timeline.append(f"- **{y}**（{len(ps)} 篇）："
                        + "；".join(clip(p["title"], 40) for p in sorted(ps, key=lambda x: -1*(len(x['note'])))[:6])
                        + (" 等" if len(ps) > 6 else ""))
    timeline_md = "\n".join(timeline)

    # ---- 代表研究 ----
    rep_blocks = []
    for i, p in enumerate(reps, 1):
        au = first_author_short(p["authors"])
        head_bits = [x for x in [au and au + " 等", p["year"] or None, p["venue"] or None] if x]
        head = "，".join(head_bits)
        tldr = clip(extract_note_section(p["note"], ["TL;DR", "TLDR"]), spec["tldr_clip_chars"])
        contrib = extract_bullets(p["note"], ["核心贡献"])
        contrib = clip(contrib[0], spec["contribution_clip_chars"]) if contrib else ""
        body = []
        if tldr:
            body.append(f"**要点**：{tldr}")
        if contrib:
            body.append(f"**贡献**：{contrib}")
        if not body:
            body.append("（暂无笔记摘要——可运行 `python3 scripts/generate_note.py --id "
                        + p["id"] + " --force` 生成；本条列入仅基于元数据。）")
        rep_blocks.append(
            f"#### {i}. {p['title']} [[@{p['ckey']}]]\n"
            f"（{head}）\n\n" + "\n".join(body)
        )
    rep_md = "\n\n".join(rep_blocks)

    # ---- 小结 ----
    outlook = ""
    if use_llm:
        outlook, pr = llm_outlook(slice_desc, reps, spec)
        problems.extend(pr)
        llm_used["outlook"] = bool(outlook)
    if not outlook:
        tag_cnt: dict[str, int] = {}
        for p in papers:
            for t in p["tags"]:
                tag_cnt[t] = tag_cnt.get(t, 0) + 1
        top = "、".join(t for t, _ in sorted(tag_cnt.items(), key=lambda x: -x[1])[:6]) or "（无）"
        ydist = ", ".join(f"{y}({len(by_year[y])})" for y in sorted(by_year, key=_ykey))
        outlook = (
            f"- 本切片论文集中于标签：{top}；\n"
            f"- 年份分布：{ydist}；\n"
            "- （LLM 串联段未启用或生成失败，本条为骨架统计概述；重跑时去掉 `--no-llm` "
            "或修复网关后重生成即可含研究展望。）"
        )

    # ---- 全文拼接（先不含参考文献）----
    body_md = "\n\n".join([
        f"# {title}", "",
        "> 自动生成综述：骨架由库内 note.md 字段汇编，引言/小结可由 LLM 串联；"
        f"论文 {len(papers)} 篇 · 代表 {len(reps)} 篇 · 生成于 "
        f"{datetime.now().strftime('%Y-%m-%d %H:%M')}。"
        "方括号数字为库内引用徽标（悬浮看要点，点击进论文详情）。", "",
        "## 一、引言", "", intro, "",
        "## 二、发展脉络（按年份）", "", timeline_md, "",
        "## 三、代表研究", "", rep_md, "",
        "## 四、小结与研究展望", "", outlook, "",
    ])

    # ---- 参考文献：全文扫描首次出现顺序 ----
    order: list[str] = []
    for k in RE_CIT.findall(body_md):
        if k in allowed and k not in order:
            order.append(k)
    key2paper = {p["ckey"]: p for p in reps}
    ref_lines = []
    for k in order:
        p = key2paper[k]
        try:
            gbt = cite_mod.cite([p["bibkey"] or p["id"]], "gbt7714")[0]
        except Exception as e:
            gbt = f"[引用渲染失败: {e}]"
            problems.append({"where": slice_desc["slug"] + "/refs",
                             "key": k, "error": str(e)})
        ref_lines.append(f"- [[@{k}]] {gbt}")
    refs_md = "## 参考文献\n\n" + ("\n".join(ref_lines) if ref_lines else "（无）")

    text = body_md + "\n" + refs_md + "\n"
    info = {
        "papers_total": len(papers),
        "rep_count": len(reps),
        "ref_count": len(order),
        "llm_intro": llm_used["intro"],
        "llm_outlook": llm_used["outlook"],
    }
    return text, {"info": info, "problems": problems}


def frontmatter(slice_desc: dict, info: dict) -> str:
    return f"""---
id: survey-{slice_desc['slug']}
title: {slice_desc['title']}
domain: {slice_desc['domain'] or 'cross-domain'}
status: auto-generated
name: survey-{slice_desc['slug']}
description: 《{slice_desc['title']}》研究进展综述（自动生成；论文 {info['papers_total']} 篇·代表 {info['rep_count']} 篇·引用 {info['ref_count']} 条）
metadata:
  type: reference
  updated: {datetime.now().strftime('%Y-%m-%d')}
  auto: survey_build.py
  llm_intro: {str(info['llm_intro']).lower()}
  llm_outlook: {str(info['llm_outlook']).lower()}
---

"""


# ---------------------------------------------------------------------------
# 增量状态
# ---------------------------------------------------------------------------

def papers_fingerprint(papers: list[dict]) -> str:
    h = hashlib.sha1()
    for p in sorted(papers, key=lambda x: (x["domain"], x["id"])):
        m = common.ROOT / "papers" / p["domain"] / p["id"] / "meta.json"
        n = p["note_path"]
        mm = str(int(m.stat().st_mtime)) if m.exists() else "0"
        nm = str(int(n.stat().st_mtime)) if n and n.exists() else "0"
        h.update(f"{p['domain']}/{p['id']}:{mm}:{nm}\n".encode())
    return h.hexdigest()


def load_state() -> dict:
    return json.loads(STATE_PATH.read_text(encoding="utf-8")) if STATE_PATH.exists() else {}


def _atomic_write(path, content: str):
    """先写临时文件再 os.replace，避免并行进程读到半截 JSON。"""
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(content, encoding="utf-8")
    os.replace(tmp, path)


def save_state(state: dict):
    _atomic_write(STATE_PATH, json.dumps(state, ensure_ascii=False, indent=1))


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="生成 notes/surveys/ 综述")
    ap.add_argument("--all", action="store_true", help="全部切片（增量）")
    ap.add_argument("--slice", help="只生成某个切片 slug")
    ap.add_argument("--force", action="store_true", help="忽略状态指纹全部重建")
    ap.add_argument("--no-llm", action="store_true", help="禁用 LLM 段（纯汇编骨架）")
    ap.add_argument("--dry-run", action="store_true", help="只列切片与论文数，不写文件")
    ap.add_argument("--jobs", type=int, default=3, help="LLM 并发度（LLM 段生成并行）")
    args = ap.parse_args(argv)

    spec = load_spec()
    use_llm = bool(spec.get("llm")) and not args.no_llm
    papers = load_papers()
    slices = build_slices(papers, spec)
    if args.slice:
        slices = [s for s in slices if s["slug"] == args.slice]
        if not slices:
            print(f"[survey] 未找到切片: {args.slice}", file=sys.stderr)
            return 2
    elif not args.all:
        ap.error("需指定 --all 或 --slice <slug>")

    if args.dry_run:
        print(f"[survey] 切片共 {len(slices)} 篇（LLM={'on' if use_llm else 'off'}）")
        for s in slices:
            print(f"  {s['slug']:<44} {s['kind']:<5} {len(s['papers']):>4} 篇  {s['title']}")
        return 0

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    state = load_state()
    all_problems: list[dict] = []
    index_rows = []
    rebuilt = skipped = 0

    def do_one(s):
        fp = papers_fingerprint(s["papers"])
        prev = state.get(s["slug"], {})
        if not args.force and prev.get("fp") == fp:
            return s["slug"], None  # 未变化
        text, meta = assemble(s, spec, use_llm)
        md = frontmatter(s, meta["info"]) + text
        _atomic_write(OUT_DIR / f"{s['slug']}.md", md)
        return s["slug"], {
            "fp": fp,
            "title": s["title"], "kind": s["kind"], "domain": s["domain"],
            "key": s["key"],
            "papers": meta["info"]["papers_total"], "rep": meta["info"]["rep_count"],
            "refs": meta["info"]["ref_count"],
            "llm_intro": meta["info"]["llm_intro"], "llm_outlook": meta["info"]["llm_outlook"],
            "problems": meta["problems"],
            "generated": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }

    if use_llm:
        with ThreadPoolExecutor(max_workers=args.jobs) as ex:
            futs = {ex.submit(do_one, s): s for s in slices}
            for f in as_completed(futs):
                slug, meta = f.result()
                if meta is None:
                    skipped += 1
                else:
                    state[slug] = meta
                    rebuilt += 1
                    all_problems.extend(meta.pop("problems", []))
                    print(f"  ✓ {slug} ({meta['papers']}篇/{meta['rep']}代表/{meta['refs']}引用" +
                          (" +LLM" if (meta["llm_intro"] or meta["llm_outlook"]) else " 骨架") + ")")
    else:
        for s in slices:
            slug, meta = do_one(s)
            if meta is None:
                skipped += 1
            else:
                state[slug] = meta
                rebuilt += 1
                all_problems.extend(meta.pop("problems", []))
                print(f"  ✓ {slug} ({meta['papers']}篇/{meta['rep']}代表/{meta['refs']}引用 骨架)")

    # index.json = 全部切片的导航清单（含未变切片）
    for s in slices:
        st = state.get(s["slug"])
        if not st:
            continue
        index_rows.append({
            "slug": s["slug"], "path": f"{s['slug']}.md",
            "title": st["title"], "kind": st["kind"], "domain": st["domain"],
            "papers": st["papers"], "rep": st["rep"], "refs": st["refs"],
            "llm": bool(st.get("llm_intro") or st.get("llm_outlook")),
            "generated": st["generated"],
        })
    index_rows.sort(key=lambda r: (0 if r["kind"] == "dom"
                                   else 1 if r["kind"] == "sub"
                                   else 2 if r["kind"] == "theme"
                                   else 3,
                                   -r["papers"]))
    _atomic_write(INDEX_PATH, json.dumps({
        "generated": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "count": len(index_rows), "llm": use_llm,
        "surveys": index_rows,
    }, ensure_ascii=False, indent=1))
    save_state(state)
    _atomic_write(PROBLEMS_PATH, json.dumps(all_problems, ensure_ascii=False, indent=1))

    print(f"[survey] 重建 {rebuilt} / 跳过未变 {skipped} / 共 {len(slices)} 篇 → {OUT_DIR}")
    if all_problems:
        print(f"[survey] ⚠ 引用白名单/LLM 问题 {len(all_problems)} 条 → {PROBLEMS_PATH}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
