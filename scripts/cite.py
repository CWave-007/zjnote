#!/usr/bin/env python3
"""cite.py —— 引用渲染：BibTeX / GB/T 7714 / APA / IEEE。

输入：bibkey 或 paper-id，从 meta.json（唯一书目真源，由 fetch_meta/backfill 属主）
渲染目标样式。pub_type 决定分型（article/inproceedings/preprint）：
  - BibTeX：@article/@inproceedings/@misc 三类正确分型，卷期页齐全（委托 fetch_meta.to_bibtex）
  - GB/T 7714：带 [J]/[C]/[EB/OL] 文献类型标识，卷（期）：页完整
  - IEEE：Authors, "Title," Venue, vol. X, no. Y, pp. Z, Year. 字符串

用法：
  python3 cite.py --keys xu2024principles --style gbt7714
  python3 cite.py --keys all --style ieee

规范真源：docs/2026-10-14-知识库架构规范.md §5、§7。金标单测见 test_cite.py。
"""
from __future__ import annotations

import argparse
import re
import sys

import common
import fetch_meta


# ---------------------------------------------------------------------------
# 元数据加载（meta.json 为唯一真源；bibkey 与 paper-id 双向可查）
# ---------------------------------------------------------------------------

_CACHE: dict[str, dict] | None = None


def _all_metas() -> dict[str, dict]:
    """key -> meta 字典，key 同时注册 bibkey 与 paper-id，二者皆可查找。"""
    global _CACHE
    if _CACHE is not None:
        return _CACHE
    out: dict[str, dict] = {}
    for _, pdir, meta in common.iter_papers():
        for k in {(meta.get("bibkey") or "").strip(), str(meta.get("id") or pdir.name)}:
            if k:
                out.setdefault(k, meta)
    _CACHE = out
    return out


def _load_by_key(key: str) -> dict | None:
    return _all_metas().get(key)


# ---------------------------------------------------------------------------
# 作者名格式化
# ---------------------------------------------------------------------------

def _split_name(a: str) -> tuple[str, str]:
    """"Given ... Family" → (family, given-initial-tokens[])。
    单 token（如中文名/占位）→ (原文, [])。占位符原样保留（诚实）。"""
    a = str(a).strip()
    parts = a.split()
    if len(parts) == 1:
        return a, []
    fam = parts[-1]
    given = parts[:-1]
    return fam, given


def _initials(tokens: list[str], dot: bool = True) -> str:
    """["Yiran","J."] → "Y. J."（dot）或 "YJ"（无 dot）。"""
    out = []
    for t in tokens:
        t = t.strip().rstrip(".")
        if not t:
            continue
        out.append(t[0].upper() + ("." if dot else ""))
    return " ".join(out)


def _authors_ieee(authors: list[str]) -> str:
    """IEEE 参考文献作者格式：首三作者 "Y. Lei"；>3 加 ", et al."；≤3 最后一个前 ", and"。"""
    if not authors:
        return ""
    names = []
    for a in authors[:3]:
        fam, given = _split_name(a)
        ini = _initials(given, dot=True)
        names.append(f"{ini} {fam}".strip() if ini else fam)
    if len(authors) > 3:
        return ", ".join(names) + ", et al."
    res = ", ".join(names)
    if len(names) > 1:
        i = res.rfind(", ")
        res = res[:i] + ", and " + res[i + 2:]
    return res


def _authors_gbt(authors: list[str]) -> str:
    """GB/T 7714 格式：Family + 无点首字母；>3 前三位 + ", et al."。"""
    if not authors:
        return ""
    names = []
    for a in authors[:3]:
        fam, given = _split_name(a)
        ini = _initials(given, dot=False)
        names.append(f"{fam} {ini}".strip())
    if len(authors) > 3:
        return ", ".join(names) + ", et al."
    return ", ".join(names)


# ---------------------------------------------------------------------------
# 渲染器：BibTeX（委托 fetch_meta 属主保证 @article/@inproceedings/@misc 分型）
# ---------------------------------------------------------------------------

def _render_bibtex(meta: dict) -> str:
    return fetch_meta.to_bibtex(meta)


# ---------------------------------------------------------------------------
# 渲染器：GB/T 7714-2015（编号制单条著录，含文献类型标识）
# ---------------------------------------------------------------------------

def _render_gbt7714(meta: dict) -> str:
    authors = meta.get("authors", []) or []
    year = meta.get("year") or 0
    title = (meta.get("title") or "").strip()
    venue = (meta.get("venue") or "").strip()
    vol = str(meta.get("volume") or "").strip()
    iss = str(meta.get("issue") or "").strip()
    pages = str(meta.get("pages") or "").strip()
    publisher = str(meta.get("publisher") or "").strip()
    doi = (meta.get("doi") or "").strip()
    pt = fetch_meta.pub_type_of(meta)
    aid = fetch_meta.arxiv_bare_id(meta)

    au = _authors_gbt(authors)
    # au 可能自带句点（如结尾 "et al."），去重避免双句点
    s = (au.rstrip(".") + ". " if au else "")
    if pt == "article":
        # 刊名, 年, 卷(期): 起止页码.
        s += f"{title}[J]."
        if venue:
            s += f" {venue},"
        if year:
            s += f" {year},"
        if vol:
            s += f" {vol}"
            if iss:
                s += f"({iss})"
            s += ":"
        elif iss:
            s = s.rstrip(",") + f"({iss}):"
        if pages:
            s += f" {pages}"
        s = s.rstrip(":, ") + "."
    elif pt == "inproceedings":
        # 题名[C]//论文集名. 出版者, 年: 起止页码.
        s += f"{title}[C]//{venue}." if venue else f"{title}[C]."
        if publisher:
            s += f" {publisher},"
        if year:
            s += f" {year}"
        if pages:
            s = s.rstrip(",") + f": {pages}"
        s = s.rstrip(":, ") + "."
    else:  # preprint（arXiv）→ [EB/OL]
        s += f"{title}[EB/OL]."
        if year:
            s += f" ({year})."
        s += " arXiv preprint"
        if aid:
            s += f" arXiv:{aid}"
        s = s.rstrip(", ") + "."
    if doi and pt != "preprint":
        s += f" DOI:{doi}."
    return s


# ---------------------------------------------------------------------------
# 渲染器：IEEE（Authors, "Title," Venue, vol. X, no. Y, pp. Z, Year.）
# ---------------------------------------------------------------------------

def _render_ieee(meta: dict) -> str:
    authors = meta.get("authors", []) or []
    year = meta.get("year") or 0
    title = (meta.get("title") or "").strip()
    venue = (meta.get("venue") or "").strip()
    vol = str(meta.get("volume") or "").strip()
    iss = str(meta.get("issue") or "").strip()
    pages = str(meta.get("pages") or "").strip()
    pt = fetch_meta.pub_type_of(meta)
    aid = fetch_meta.arxiv_bare_id(meta)

    au = _authors_ieee(authors)
    s = f'{au}, "{title},"' if au else f'"{title},"'
    if pt == "article":
        if venue:
            s += f" {venue},"
        if vol:
            s += f" vol. {vol},"
        if iss:
            s += f" no. {iss},"
        if pages:
            s += f" pp. {pages},"
        if year:
            s += f" {year}."
        s = s.rstrip(", ") + "." if s.endswith(",") or s.endswith(" ") else s
    elif pt == "inproceedings":
        if venue:
            s += f" in {venue},"
        if pages:
            s += f" pp. {pages},"
        if year:
            s += f" {year}."
        s = s.rstrip(", ") + "." if s.endswith(",") or s.endswith(" ") else s
    else:
        s += " arXiv preprint"
        if aid:
            s += f" arXiv:{aid},"
        if year:
            s += f" {year}."
        s = s.rstrip(", ") + "." if s.endswith(",") or s.endswith(" ") else s
    return s


# ---------------------------------------------------------------------------
# 渲染器：APA（保留旧行为，本轮不重写）
# ---------------------------------------------------------------------------

def _authors_short(authors) -> str:
    if not authors:
        return ""
    def fmt(a: str) -> str:
        parts = a.split()
        if not parts:
            return a
        fam = parts[-1]
        if any("一" <= c <= "鿿" for c in a):
            return a
        ini = " ".join(p[0].upper() + "." for p in parts[:-1])
        return f"{fam}, {ini}" if ini else fam
    head = [fmt(a) for a in authors[:3]]
    if len(authors) > 3:
        return ", ".join(head) + ", et al."
    return ", ".join(head)


def _render_apa(meta: dict) -> str:
    authors = meta.get("authors", []) or []
    title = meta.get("title", "") or "(无题)"
    venue = meta.get("venue", "") or meta.get("journal", "")
    year = meta.get("year", "") or "n.d."
    doi = meta.get("doi", "")
    au = _authors_short(authors) or "佚名"
    s = f"{au} ({year}). {title}."
    if venue:
        s += f" {venue}."
    if doi:
        s += f" https://doi.org/{doi}"
    return s


_RENDERERS = {
    "bibtex": _render_bibtex,
    "gbt7714": _render_gbt7714,
    "apa": _render_apa,
    "ieee": _render_ieee,
}


def cite(keys: list[str], style: str = "gbt7714") -> list[str]:
    """对一批 key 渲染引用。未知 key 给出提示。"""
    render = _RENDERERS.get(style, _render_gbt7714)
    out = []
    if not keys:
        return out
    if keys == ["all"]:
        seen: set[tuple] = set()
        uniq: list[dict] = []
        for m in _all_metas().values():
            k = (m.get("domain", ""), str(m.get("id", "")))
            if k in seen:
                continue
            seen.add(k)
            uniq.append(m)
        return [render(m) for m in uniq]
    for k in keys:
        meta = _load_by_key(k)
        if meta is None:
            out.append(f"[未找到: {k}]")
        else:
            out.append(render(meta))
    return out


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="引用渲染")
    p.add_argument("--keys", nargs="+", required=True,
                   help="bibkey 或 paper-id（用 all 表示全部）")
    p.add_argument("--style", default="gbt7714",
                   choices=sorted(_RENDERERS.keys()))
    args = p.parse_args(argv)

    for line in cite(args.keys, args.style):
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
