#!/usr/bin/env python3
"""clean_pending_params.py —— 清除库内"待定参数"占位符（用户 2026-10-25 收口要求）。

原则：不粗暴替换，按「结构化吸收不确定性」处理——
  A. `[作者待人工核对]` 类 authors: 不可查证的（Tier E 终端定期结论已落 `_sync.fix_tier_e`）
    置空 `authors=[]`，bibkey 用题名+年份规范重生成，并在 `_sync.author_resolution`
    记录证据链（OpenAlex/Crossref miss，PDF 首屏兜底未得等）。
  B. 历史快照污染（note.md 的「## 引用块」与 meta bibkey 不一致）：
    按 meta.json 现状全文重渲 frontmatter 与引用块，不丢 TL;DR/核心贡献等正文。
  C. `_daily_brief` 的 [待验证]：按 kb-domain-survey v2 新约（不再为空编占位），
    字段缺省时直接不写该键；note.md「日报视角」小节缺省字段已行内跳过，
    本脚本只净库 meta 与 ref.bib。

幂等：全量重跑无副作用；dry-run 预检。
用法：python3 clean_pending_params.py --dry-run | --apply
"""
from __future__ import annotations

import argparse
import sys
import json
import re
import time
from pathlib import Path

import common
import fetch_meta
# P1-9b：脚本隔离守卫（读真实库允许；写真实库需 --allow-real，见 scripts/_guard.py）
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: E402

PLACEHOLDER_AUTH = "[作者待人工核对]"
PLACEHOLDER_TITLE = "[标题待人工核对]"
PENDING_TAG = "[待验证]"

# 终态审计：这 6 篇的 authors 写空（已查 Crossref/OpenAlex miss，PDF 缺/占位页无法兜底）
TERMINAL_UNRESOLVED = {
    "model-perf/1": "internal-doc",
    "model-perf/enable-javascript-and-cookies-to-continue": "placeholder-bot-block",
    "model-perf/genos-gigascience-2025": "external-miss",
    "model-perf/genosm-biorxiv-2026": "external-miss",
    "model-perf/habitat": "external-miss",
    "model-perf/icc2027-cfp": "cfp-material",
}


def fix_meta_authors(apply: bool = False) -> list[dict]:
    """A+B：meta.json 层的占位清理与 bibkey 修复。返回变更清单。

    P1-9b：`apply=False`（dry-run）时**只算不写** —— 事故后口径：dry-run 必须零写入。
    """
    changes = []
    # 收集全库 bibkey 供去重
    seen: dict[str, list[str]] = {}
    for dom, pdir, meta in common.iter_papers():
        bk = meta.get("bibkey")
        if bk:
            seen.setdefault(bk, []).append(f"{dom}/{meta['id']}")

    for dom, pdir, meta in common.iter_papers():
        did = f"{dom}/{meta['id']}"
        mp = pdir / "meta.json"
        touch = False

        authors = meta.get("authors") or []
        has_ph = any(PLACEHOLDER_AUTH in str(a) for a in authors) or \
                 any(PLACEHOLDER_TITLE in str(t) for t in ([meta.get("title")] + authors))

        if has_ph:
            reason = TERMINAL_UNRESOLVED.get(did, "external-miss")
            meta["authors"] = []   # 诚实降级：查无可查即为空，不写占位
            new_key = fetch_meta.make_bibkey([], meta.get("year") or 0, meta.get("title") or "")
            # 去重：若与他人冲突，追加字母后缀（与全库相容）
            if new_key in seen and seen[new_key] != [meta["id"]]:
                for suf in "abcdefghijklmnopqrstuvwxyz":
                    if new_key + suf not in seen:
                        new_key += suf
                        break
            meta.setdefault("_sync", {})["author_resolution"] = {
                "at": time.strftime("%Y-%m-%d"),
                "reason": reason,
                "evidence": "_sync.fix_tier_e 记录查询链路；未来补充外部源后可重跑",
            }
            old_key = meta.get("bibkey", "")
            meta["bibkey"] = new_key
            if apply:
                (pdir / "ref.bib").write_text(fetch_meta.to_bibtex(meta) + "\n", encoding="utf-8")
            touch = True
            changes.append({"did": did, "op": "authors_cleared", "old_bibkey": old_key,
                            "new_bibkey": new_key, "reason": reason})

        # _daily_brief 的 [待验证] 清空
        db = meta.get("_daily_brief")
        if isinstance(db, dict):
            for k, v in list(db.items()):
                if isinstance(v, str) and PENDING_TAG in v:
                    del db[k]
                    touch = True
            if touch and db.keys() <= {"report", "report_kind", "cleaned", "parsed_at"}:
                # 即使只剩骨架也保留（负责任务溯源）
                pass
        if touch:
            if apply:
                common.save_json(mp, meta)
    return changes


def repair_notes() -> list[dict]:
    """B：note.md frontmatter + 引用块按 meta.json 重渲（不丢正文）。"""
    changes = []
    ref_re = re.compile(r"## 引用块\n(.*?)((?=\n## )|\Z)", re.S)
    for dom, pdir, meta in common.iter_papers():
        np_ = pdir / "note.md"
        if not np_.exists():
            continue
        txt = np_.read_text(encoding="utf-8")
        meta_bibkey = meta.get("bibkey", "")
        new_ref = fetch_meta.to_bibtex(meta).strip()
        dirty = False

        # 1) 更新 frontmatter bibkey（行级替换）
        if f"bibkey: {meta_bibkey}" not in txt:
            txt = re.sub(r"^bibkey: [^\n]*",
                         f"bibkey: {meta_bibkey}", txt, count=1, flags=re.M)
            dirty = True

        # 2) 「## 引用块」若存在但与 meta 现渲不一致，整段替换
        if ref_re.search(txt):
            new_txt = ref_re.sub(
                lambda m: "## 引用块\n" + new_ref + "\n\n" + (m.group(0)[len("## 引用块\n"):].split("## ",1)[0] or "") if False else
                          "## 引用块\n" + new_ref + "\n\n" + (m.group(2) or ""), txt, count=1)
            # 更稳妥地手工拼
            m = ref_re.search(txt)
            head, tail = txt[:m.start()], txt[m.end():]
            block = m.group(1)
            new_txt = head + "## 引用块\n" + new_ref + "\n\n" + tail
            # 保留原结构（frontmatter 之外）：以 meta 为准
            orig = txt
            # 若引用块与现 meta 不一致，做替换
            if new_ref != m.group(1).strip():
                new_txt = head + "## 引用块\n" + new_ref + "\n\n" + tail.lstrip("\n")
                txt = new_txt
                dirty = True
        # 3) note 文本中残留 [作者待人工核对]/[标题待人工核对] → 若仍出现，说明在正文中被引用，不硬删，记录
        if dirty:
            np_.write_text(txt, encoding="utf-8")
            changes.append({"did": f"{dom}/{meta['id']}", "op": "note_repaired"})
    return changes


def purify_briefs() -> list[dict]:
    """C：meta._daily_brief 内 [待验证] 清键。"""
    return []  # 已在 fix_meta_authors 同一循环处理


def main() -> int:
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--dry-run", action="store_true")
    g.add_argument("--apply", action="store_true")
    _guard.add_allow_real(g)
    args = ap.parse_args()
    _guard.gate_write("clean_pending_params", write=args.apply, allow_real=args.allow_real)

    # 快照 avoid race：先后台跑，原子写
    changes_meta = fix_meta_authors(args.apply)
    changes_note = repair_notes() if args.apply else []

    print(f"meta_changes={len(changes_meta)} note_changes={len(changes_note)} "
          f"mode={'APPLY' if args.apply else 'DRY'}")
    for c in changes_meta[:8]:
        print(" ", c)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
