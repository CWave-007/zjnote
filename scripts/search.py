#!/usr/bin/env python3
"""search.py —— 全文检索：n-gram 重叠打分（核心）+ FTS5 trigram（英文快路径）。

核心用 2/3-char n-gram 重叠度打分排序，对长中文查询鲁棒（FTS5 trigram 的 AND
语义在长查询下会全灭）。数据量为个人知识库规模，全量扫描完全可接受。

用法：
  python3 search.py "硅光调制器进展" [--limit 10] [--json]

规范真源：docs/2026-10-14-知识库架构规范.md §8。v1.0 冻结。
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys

import common

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")

# 英文常见停用词（检索时过滤，避免高频词稀释打分）
_EN_STOPWORDS = {
    "a", "an", "the", "and", "or", "of", "for", "to", "in", "on", "at",
    "with", "by", "as", "is", "are", "was", "were", "be", "been", "being",
    "this", "that", "these", "those", "it", "its", "we", "you", "they",
    "i", "he", "she", "do", "does", "did", "not", "no", "so", "if",
}


def _normalize(q: str) -> str:
    """仅压缩空白并转小写；保留空格以便英文分词（中文 n-gram 不需要空格）。"""
    return re.sub(r"\s+", " ", q.strip()).lower()


def _query_grams(q: str) -> list[str]:
    """中文取 2/3-char n-gram；英文按词切分取词干。"""
    q = _normalize(q)
    if not q:
        return []
    # 先按空白切分（英文词边界）；每个 token 内部再区分中/英文
    grams = []
    for token in q.split():
        for seg in re.findall(r"[\u4e00-\u9fff]+|[a-z0-9]+", token):
            if _CJK_RE.search(seg):
                for n in (3, 2):
                    grams += [seg[i:i + n] for i in range(len(seg) - n + 1)]
            else:
                if len(seg) >= 2 and seg not in _EN_STOPWORDS:
                    grams.append(seg)
    return [g for g in grams if len(g) >= 2]


def _score(text: str, grams: list[str]) -> float:
    """重叠度得分：命中 gram 数 / 总 gram 数。"""
    if not grams:
        return 0.0
    t = text.lower()
    hits = sum(1 for g in grams if g in t)
    return hits / len(grams)


def search(query: str, limit: int = 10,
           conn: sqlite3.Connection | None = None) -> list[dict]:
    """n-gram 重叠检索。返回 [{'rank','score','source_path','page','char_start',
    'char_end','kind','text','paper_id','title'}]（按 score 降序）。
    """
    grams = _query_grams(query)
    if not grams:
        return []
    own_conn = conn is None
    if own_conn:
        conn = sqlite3.connect(str(common.INDEX_DB))
        conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            "SELECT c.*, p.title AS paper_title FROM chunks c "
            "LEFT JOIN papers p ON p.id = c.paper_id"
        ).fetchall()
    except sqlite3.OperationalError:
        # 表不存在（未建索引）
        return []
    finally:
        pass

    scored = []
    for r in rows:
        d = dict(r)
        s = _score(d.get("text", ""), grams)
        if s > 0:
            scored.append((s, d))

    # paper 级聚合：同一 paper_id 只保留得分最高的 chunk，
    # 得分相同时保留命中 gram 数更多的（避免同分随机取导致整库只见一篇）。
    best: dict = {}
    for s, d in scored:
        key = d.get("paper_id") or d.get("source_path", "")
        cur = best.get(key)
        hits_cur = sum(1 for g in grams if g in (cur[1].get("text", "").lower())) if cur else -1
        hits_new = sum(1 for g in grams if g in d.get("text", "").lower())
        if cur is None or s > cur[0] or (s == cur[0] and hits_new > hits_cur):
            best[key] = (s, d)

    # 标题/综述名命中加权：名称命中的条目优先
    def _name_boost(item) -> float:
        s, d = item
        t = (d.get("paper_title") or d.get("source_path") or "").lower()
        return sum(1 for g in grams if g in t)

    merged = sorted(best.values(),
                    key=lambda x: (round(x[0], 6), _name_boost(x)),
                    reverse=True)
    results = []
    for s, d in merged[:limit]:
        results.append({
            "rank": len(results) + 1,
            "score": round(s, 4),
            "source_path": d.get("source_path", ""),
            "page": d.get("page", 0),
            "char_start": d.get("char_start", 0),
            "char_end": d.get("char_end", 0),
            "kind": d.get("kind", ""),
            "text": (d.get("text") or "")[:400],
            "paper_id": d.get("paper_id"),
            "title": d.get("paper_title") or "",
        })
    if own_conn:
        conn.close()
    return results


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="全文检索")
    p.add_argument("query")
    p.add_argument("--limit", type=int, default=10)
    p.add_argument("--json", action="store_true")
    args = p.parse_args(argv)

    results = search(args.query, args.limit)
    if args.json:
        print(json.dumps(results, ensure_ascii=False, indent=2))
    else:
        if not results:
            print(f"无匹配结果: {args.query}")
        for r in results:
            pos = (f"p{r['page']}:{r['char_start']}-{r['char_end']}"
                   if r["page"] else f"offset {r['char_start']}-{r['char_end']}")
            print(f"[{r['rank']}] {r['title'] or r['source_path']} "
                  f"@{r['source_path']}#{pos} (score={r['score']})")
            print(f"    {r['text']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())