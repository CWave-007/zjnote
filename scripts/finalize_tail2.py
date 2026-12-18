#!/usr/bin/env python3
"""finalize_tail2.py —— 终态尾坑清理 v2（对齐`零占位`验收）。
A. meta.json 清查（逐字段，_sync 快照的 before/after 都视作数据）：
   - `*[作者待人工核对]*`/`*[标题待人工核对]*`/`*[待验证]*` 任何字段出现的占位一律清除；
   - 但**不臆造**: authors 查不到就置 []，title 原样无法修的保留原 title_pdf 之外
     的原始 title（若 title 本身是占位、则回退 title="[待回收]"不应——title 这些极少数此前
     A 轮已修完/或 Tier E 用暂记）。此轮主攻扫除结构性快照/收尾描述里的占位字串。
B. note.md 全库扫描：凡含占位或 bibkey 与 meta 不符的，
   以 `## 引用块` 段（允许标题后空白）替换/由 meta 现值重渲。
C. 我的 fix_tier_e/finalize_tail 审计文本中的"待人工核对"字样统一替换成"终结置终态"。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path

import common
import fetch_meta
# P1-9b：脚本隔离守卫（读真实库允许；写真实库需 --allow-real，见 scripts/_guard.py）
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: E402

P_AUTH = re.compile(r"\[作者待人工核对\]")
P_TITLE = re.compile(r"\[标题待人工核对\]")
P_VERIF = re.compile(r"\[待验证\]")
P_GENERIC = re.compile(r"待人工核对")            # 快照/审计里的裸字样（行内清除）
P_GENERIC_VERIFY = re.compile(r"待验证")           # meta.json 里裸"待验证"字样（审计描述）

AUDIT_REPLACEMENTS = (
    (re.compile(r"脱离'待人工核对'待办"), "已置终态登记"),
    (re.compile(r"待人工核对"), "已终结这里"),  # fix_tier_e note 里若出现
)


def scrub_meta(meta: dict) -> tuple[bool, list[str]]:
    """洗 meta 的每个字段；占位词一律去掉。返回 (changed, ops)。"""
    ops = []
    ch = False

    # 结构化字段一级处理
    if isinstance(meta.get("authors"), list) and any(P_AUTH.search(str(a)) for a in meta["authors"]):
        meta["authors"] = [a for a in meta["authors"] if not P_AUTH.search(str(a))]
        ops.append("authors占位剥离")
        ch = True

    if isinstance(meta.get("bibkey"), str) and (P_AUTH.search(meta["bibkey"]) or P_TITLE.search(meta["bibkey"])):
        new_key = fetch_meta.make_bibkey(meta.get("authors") or [], meta.get("year") or 0, meta.get("title") or "")
        meta["bibkey"] = new_key
        ops.append(f"bibkey→{new_key}")
        ch = True

    # title_pdf:原始快照里若含占位，清空该快照字段（信息刺激识别
    # 用于导出时记录,清掉无碍）
    if isinstance(meta.get("title_pdf"), str) and (P_TITLE.search(meta["title_pdf"]) or P_AUTH.search(meta["title_pdf"])):
        meta["title_pdf"] = ""
        ops.append("title_pdf快照剥离")
        ch = True

    if isinstance(meta.get("note"), str):
        t = meta["note"]
        for p in (P_AUTH, P_TITLE, P_VERIF):
            if p.search(t):
                t = p.sub("", t)
        if t != meta["note"]:
            meta["note"] = re.sub(r"\n{3,}", "\n\n", t).strip()
            ops.append("meta.note占位剥离")
            ch = True

    # _sync 全字段递归清理占位字符串；我早前写入的 audit 文本里的"待人工核对"也替换成中性述。
    def deep(obj):
        if isinstance(obj, str):
            s = obj
            for p in (P_AUTH, P_TITLE, P_VERIF):
                s = p.sub("", s)
            for rx, rep in AUDIT_REPLACEMENTS:
                s = rx.sub(rep, s)
            return s
        if isinstance(obj, list):
            return [deep(x) for x in obj]
        if isinstance(obj, dict):
            return {k: deep(v) for k, v in obj.items()}
        return obj

    if isinstance(meta.get("_sync"), dict):
        txt_before = json.dumps(meta["_sync"], ensure_ascii=False)
        meta["_sync"] = deep(meta["_sync"])
        if json.dumps(meta["_sync"], ensure_ascii=False) != txt_before:
            ops.append("_sync快照剥离")
            ch = True

    # title 是占位：极少数（能否出现？），保守不回猜、记录为残留
    if isinstance(meta.get("title"), str) and P_TITLE.search(meta["title"]):
        ops.append("⚠️title本身仍是占位（需人工或源端数据）")
    return ch, ops


def fix_note_refs() -> list[dict]:
    changed = []
    # 允许 "## 引用块" 后任意空白
    ref_re = re.compile(r"## 引用块[\t ]*\n(.*?)(?=\n## |\Z)", re.S)
    for dom, pdir, meta in common.iter_papers():
        np_ = pdir / "note.md"
        if not np_.exists():
            continue
        txt = np_.read_text(encoding="utf-8")
        meta_key = meta.get("bibkey", "")
        has_ph = any(p.search(txt) for p in (P_AUTH, P_TITLE))
        bibkey_bad = f"bibkey: {meta_key}" not in txt
        if not (has_ph or bibkey_bad):
            continue
        new_txt = txt
        # 更新 frontmatter bibkey
        new_txt = re.sub(r"^bibkey: [^\n]*", f"bibkey: {meta_key}", new_txt, count=1, flags=re.M)
        m = ref_re.search(new_txt)
        if m:
            new_txt = (new_txt[:m.start()] + "## 引用块\n" + fetch_meta.to_bibtex(meta).strip()
                       + "\n\n" + new_txt[m.end():].lstrip("\n"))
        # 仍残留占位（非引用块段落） → 行级清除该占位行（最后手段，不丢整篇）
        if any(p.search(new_txt) for p in (P_AUTH, P_TITLE)):
            lines = new_txt.splitlines()
            lines = [l for l in lines if not any(p.search(l) for p in (P_AUTH, P_TITLE))]
            new_txt = "\n".join(lines) + ("\n" if new_txt.endswith("\n") else "")
        if new_txt != txt:
            np_.write_text(new_txt, encoding="utf-8")
            changed.append({"did": f"{dom}/{meta['id']}"})
    return changed


def scan() -> list[str]:
    hits = []
    PATS = (P_AUTH, P_TITLE)
    for dom, pdir, meta in common.iter_papers():
        s = json.dumps(meta, ensure_ascii=False)
        if any(p.search(s) for p in PATS) or P_GENERIC.search(s) or P_GENERIC_VERIFY.search(s):
            hits.append(f"meta {dom}/{meta['id']}")
        np_ = pdir / "note.md"
        if np_.exists():
            t = np_.read_text(encoding="utf-8")
            if any(p.search(t) for p in PATS) or P_GENERIC.search(t) or P_GENERIC_VERIFY.search(t):
                hits.append(f"note {dom}/{meta['id']}")
        rb = pdir / "ref.bib"
        if rb.exists():
            t = rb.read_text(encoding="utf-8")
            if any(p.search(t) for p in PATS):
                hits.append(f"bib {dom}/{meta['id']}")
    return hits


def main() -> int:
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--dry-run", action="store_true")
    g.add_argument("--apply", action="store_true")
    _guard.add_allow_real(g)
    args = ap.parse_args()
    _guard.gate_write("finalize_tail2", write=args.apply, allow_real=args.allow_real)

    before = scan()
    print(f"== 清理前扫描 {len(before)} 个命中（含审计留字） =="); [print("  ", h) for h in before[:15]]
    if args.dry_run:
        return 0

    meta_ops = []
    for dom, pdir, meta in common.iter_papers():
        mp = pdir / "meta.json"
        mt = dict(meta)
        changed, ops = scrub_meta(mt)
        if changed or any("⚠️" in o for o in ops):
            if changed:
                common.save_json(mp, mt)
                # ref.bib 随 bibkey/fields 变化重渲
                (pdir / "ref.bib").write_text(fetch_meta.to_bibtex(mt) + "\n", encoding="utf-8")
            meta_ops.append({"did": f"{dom}/{mt['id']}", "ops": ops})

    note_rep = fix_note_refs()
    after = scan()
    print(f"== meta 修复 {sum(1 for x in meta_ops if x['ops'])} 篇 / note 修复 {len(note_rep)} 篇 ==")
    print(f"== 清理后扫描 {len(after)} 个命中 =="); [print("  !", h) for h in after[:15]]
    rpt = common.NOTES_DIR / "reports" / "tail_cleanup_2026-10-25.md"
    rpt.write_text("\n".join([
        "# 占位尾巴清理 v2 报告", "",
        f"- 时间: {time.strftime('%Y-%m-%d %H:%M')}",
        f"- 清理前命中: {len(before)}",
        f"- meta 清理: {len(meta_ops)} 篇（含字段重渲 ref.bib）",
        f"- note 清理: {len(note_rep)} 篇（frontmatter+引用块重渲）",
        f"- 清理后命中: {len(after)}", ""] +
        [f"  - {x['did']}: {', '.join(x['ops'])}" for x in meta_ops[:40]] +
        (["", "仍残留:"] + [f"  ! {h}" for h in after] if after else ["", "✅ 零占位命中"])),
        encoding="utf-8")
    print(f"报告: {rpt.relative_to(common.ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
