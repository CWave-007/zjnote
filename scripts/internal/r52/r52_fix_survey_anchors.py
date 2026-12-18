#!/usr/bin/env python3
"""R52：修复综述增量提案里**指向已改名文献**的引用锚点（派生数据修复，不重写正文语义）。

背景：2026-12-10 有两篇文献经"修链路径"重导入后 doc_id/bibkey 变了（例如旧锚点
`2612.13627-27a50f` → 现 `ml.hardware/2612.13627` 的 bibkey `2612.13627`），
而此前生成的 `survey_changes` 增量提案仍引用旧键 → `qa tasks` W53 判"锚点不在库内"。

规则（保守）：
  · 只处理 `decision='pending'` 的提案；
  · 旧键若含可识别 arXiv 号（`^\\d{4}\\.\\d{4,5}`）且库内**唯一**命中一篇 → 换成该篇 bibkey
    （无 bibkey 才用 doc_id）；
  · 同时替换 proposal 文本里的 `[[@旧键]]`、`evidence_keys`、`diff_summary` 里的字符串；
  · 命中不唯一/无 arXiv 号 → **不动**并打印（交人工）。

用法：
    python3 scripts/r52_fix_survey_anchors.py                 # dry-run
    python3 scripts/r52_fix_survey_anchors.py --apply --allow-real
"""
from __future__ import annotations
import argparse, json, re, sys, time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
_AX = re.compile(r"^(\d{4}\.\d{4,5})(?:[vV]\d+)?(?:-|$)")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--allow-real", action="store_true")
    a = ap.parse_args()
    if a.apply and not a.allow_real:
        print("拒绝：--apply 需要同时给 --allow-real", file=sys.stderr)
        return 2
    import sqlite3
    from zjnote.config import load_settings
    s = load_settings()
    conn = sqlite3.connect(str(Path(s.data_dir) / "index.sqlite"), timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        by_arxiv: dict[str, list[dict]] = {}
        keys: set[str] = set()
        for r in conn.execute("SELECT doc_id, arxiv, bibkey FROM documents"):
            keys.add(r["doc_id"])
            if r["bibkey"]:
                keys.add(r["bibkey"])
            if r["arxiv"]:
                by_arxiv.setdefault(str(r["arxiv"]), []).append(dict(r))
        rows = [dict(r) for r in conn.execute(
            "SELECT entry_id, proposal_json, evidence_keys, diff_summary FROM survey_changes"
            " WHERE decision='pending'")]
        # 标题 slug → 唯一 doc（旧 doc_id 被重命名后的兜底）
        by_slug: dict[tuple, list[dict]] = {}
        for r in conn.execute("SELECT doc_id, arxiv, bibkey, title FROM documents"):
            w = tuple(re.findall(r"[a-z0-9]+", str(r["title"] or "").lower()))[:5]
            if len(w) >= 3:
                by_slug.setdefault(w, []).append(dict(r))
        plan, unresolved, reject = [], [], []
        for r in rows:
            cited = set(re.findall(r"\[\[@([^\]]+)\]\]", str(r["proposal_json"] or "")))
            ev = json.loads(r["evidence_keys"] or "[]")
            cited |= set(str(x) for x in ev)
            unknown = [k for k in cited if k and k not in keys]
            if not unknown:
                continue
            mapping = {}
            for k in unknown:
                if "..." in k or len(k) < 6:
                    reject.append({"entry_id": r["entry_id"], "key": k,
                                   "why": "锚点被截断（LLM 输出残片），提案不可追溯"})
                    continue
                m = _AX.match(k)
                hits = by_arxiv.get(m.group(1)) if m else None
                if hits and len(hits) == 1:
                    mapping[k] = hits[0]["bibkey"] or hits[0]["doc_id"]
                    continue
                # 旧 doc_id：去掉结尾 -hash，按标题前 5 词匹配（必须唯一）
                base = re.sub(r"-[0-9a-f]{6}$", "", k.split("/", 1)[-1])
                w = tuple(re.findall(r"[a-z0-9]+", base.lower()))[:5]
                hh = by_slug.get(w) if len(w) >= 3 else None
                if hh and len(hh) == 1:
                    mapping[k] = hh[0]["bibkey"] or hh[0]["doc_id"]
                else:
                    unresolved.append({"entry_id": r["entry_id"], "key": k,
                                       "why": "无 arXiv 号且标题不唯一"})
            if mapping:
                plan.append({"entry_id": r["entry_id"], "mapping": mapping,
                             "proposal_json": r["proposal_json"],
                             "evidence_keys": r["evidence_keys"],
                             "diff_summary": r["diff_summary"]})
        print(json.dumps({"pending": len(rows), "repairable": len(plan),
                          "reject": reject[:10], "unresolved": unresolved[:10]},
                         ensure_ascii=False))
        if not a.apply:
            for p in plan[:10]:
                print(json.dumps(p["mapping"], ensure_ascii=False))
            return 0
        audit = Path(s.data_dir) / "audit" / f"survey-anchor-repair-{time.strftime('%Y%m%d-%H%M%S')}.jsonl"
        audit.parent.mkdir(parents=True, exist_ok=True)
        done = 0
        for p in plan:
            def _rep(txt: str) -> str:
                for old, new in p["mapping"].items():
                    txt = txt.replace(f"[[@{old}]]", f"[[@{new}]]")
                    txt = txt.replace(f'"{old}"', f'"{new}"')
                    txt = txt.replace(old, new)
                return txt
            conn.execute(
                "UPDATE survey_changes SET proposal_json=?, evidence_keys=?, diff_summary=?"
                " WHERE entry_id=?",
                (_rep(p["proposal_json"] or ""), _rep(p["evidence_keys"] or ""),
                 _rep(p["diff_summary"] or ""), p["entry_id"]))
            done += 1
            with audit.open("a", encoding="utf-8") as f:
                f.write(json.dumps({"entry_id": p["entry_id"], "mapping": p["mapping"]},
                                   ensure_ascii=False) + "\n")
        # 锚点被截断的提案：标记 rejected（不可追溯的提案不该挂在 pending 里误导用户）
        for x in reject:
            conn.execute("UPDATE survey_changes SET decision='rejected' WHERE entry_id=?",
                         (x["entry_id"],))
        conn.commit()
        print(json.dumps({"repaired": done, "rejected": len(reject), "audit": str(audit)},
                         ensure_ascii=False))
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
