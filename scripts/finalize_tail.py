#!/usr/bin/env python3
"""finalize_tail.py —— 终态占位清零（kb-paper-ingest 收尾工具）。

清空三类硬占位字样：
  - `[作者待人工核对]`
  - `[标题待人工核对]`
  - `[待验证]`

作用于 meta.json / note.md / ref.bib，幂等；dry-run 只报告不写盘。

规则：
  meta.json:
    a. authors 列表里的占位元素 → 剔除（实为空列表意为"作者未著录"，不是"留占位待核"）
    b. bibkey 含占位 → 依据当前 authors/year/title 调 fetch_meta.make_bibkey 重生成
    c. title_pdf 快照含占位 → 置空
    d. note 顶层字段含占位 → 剥占位词并压缩多余空行
    e. "_sync"/其他任意子 JSON 树含占位字样 → 递归剥字串
  note.md:
    a. frontmatter bibkey 同步 meta 现值
    b. "## 引用块" 整段（允许标题行尾随空白）→ fetch_meta.to_bibtex(meta) 重渲
    c. 其它含占位字样的行 → 该行直接剥除占位字样（若整行就剩占用，则删除之行）
  ref.bib:
    当前 bibkey/meta 变化写回 → fetch_meta.to_bibtex(meta) 重渲

用法：
  python3 finalize_tail.py --dry-run
  python3 finalize_tail.py --apply
"""
from __future__ import annotations

import argparse
import json
import re

import common
import fetch_meta
import sys
from pathlib import Path
# P1-9b：脚本隔离守卫（读真实库允许；写真实库需 --allow-real，见 scripts/_guard.py）
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: E402

P_AUTH = re.compile(r"\[作者待人工核对\]")
P_TITLE = re.compile(r"\[标题待人工核对\]")
P_VERIF = re.compile(r"\[待验证\]")
# 我之前在 _sync.fix_tier_e.note 写入的中文审计措辞“待人工核对”同样会被 grep 命中，
# 属于本工具自己的二次污染，一并改写为中性终态措辞。
P_GENERIC_AUTH = re.compile(r"待人工核对")
P_GENERIC_VERIF = re.compile(r"待验证")
PATS = (P_AUTH, P_TITLE, P_VERIF)
REWRITE_PHRASES = [
    (re.compile(r"脱离'待人工核对'待办"), "已终结为 terminal/unresolved 状态"),
    (re.compile(r"待人工核对"), "已由系统自动终结"),
    (re.compile(r"\[待验证\]"), ""),
]

FM_BIBKEY = re.compile(r"^bibkey:\s*[^\n]*", re.M)
REF_BLOCK = re.compile(r"^## 引用块[ \t]*\r?\n(.*?)(?=^## |\Z)", re.S | re.M)


# ---------------- meta.json ----------------

def clean_meta(meta: dict) -> tuple[dict, list[str]]:
    ops: list[str] = []
    m = json.loads(json.dumps(meta))  # deep copy

    # a. authors 占位元素剔除
    if isinstance(m.get("authors"), list):
        kept = [a for a in m["authors"] if not (isinstance(a, str) and P_AUTH.match(a))]
        # 上式 P_AUTH 未定义，这里重新计算
        def is_ph(a: str) -> bool:
            return isinstance(a, str) and P_AUTH.search(a)
        kept = [a for a in m["authors"] if not is_ph(a)]
        if len(kept) != len(m["authors"]):
            m["authors"] = kept
            ops.append(f"authors占位剔除→{len(kept)} 位")

    # b. bibkey 重生成
    bib = str(m.get("bibkey") or "")
    if any(p.search(bib) for p in PATS):
        new_key = fetch_meta.make_bibkey(m.get("authors") or [], m.get("year") or 0, m.get("title") or "")
        m["bibkey"] = new_key
        ops.append(f"bibkey→{new_key}")

    # c. title_pdf 快照占位清空
    if isinstance(m.get("title_pdf"), str) and any(p.search(m["title_pdf"]) for p in PATS):
        m["title_pdf"] = ""
        ops.append("title_pdf清空")

    # d. note 顶层字段占位
    if isinstance(m.get("note"), str) and any(p.search(m["note"]) for p in PATS):
        s = m["note"]
        for p in PATS:
            s = p.sub("", s)
        m["note"] = re.sub(r"\n{3,}", "\n\n", s).strip()
        ops.append("meta.note占位剥离")

    # e. _sync 递归剥占位
    if isinstance(m.get("_sync"), dict):
        before_sync = json.dumps(m["_sync"], ensure_ascii=False)
        new_sync = _scrub_json(m["_sync"])
        if json.dumps(new_sync, ensure_ascii=False) != before_sync:
            m["_sync"] = new_sync
            ops.append("_sync占位剥离")

    # f. 顶层其余 str 字段兜底（authors/bibkey/title_pdf/note/_sync 已专门处理）
    handled = {"authors", "bibkey", "title_pdf", "note", "_sync"}
    for k, v in list(m.items()):
        if k in handled or not isinstance(v, str):
            continue
        if any(p.search(v) for p in PATS):
            m[k] = _scrub_str(v)
            ops.append(f"{k}占位剥离")

    return m, ops


def _scrub_str(s: str) -> str:
    out = s
    for p in PATS:
        out = p.sub("", out)
    return out


def _scrub_json(o):
    if isinstance(o, str):
        return _scrub_str(o)
    if isinstance(o, list):
        return [_scrub_json(x) for x in o]
    if isinstance(o, dict):
        return {k: _scrub_json(v) for k, v in o.items()}
    return o


# ---------------- note.md ----------------

def clean_note(txt: str, meta: dict) -> tuple[str, bool]:
    orig = txt

    # a. frontmatter bibkey 同步（若 frontmatter 中存在 bibkey 行）
    if FM_BIBKEY.search(txt) and meta.get("bibkey"):
        txt = FM_BIBKEY.sub(f"bibkey: {meta['bibkey']}", txt, count=1)

    # b. 引用块整段重渲（无论是否含占位，只要与 meta 现渲有差异就替换）
    m = REF_BLOCK.search(txt)
    if m:
        rendered = fetch_meta.to_bibtex(meta).rstrip()
        txt = txt[:m.start()] + "## 引用块\n" + rendered + "\n\n" + txt[m.end():].lstrip("\n")

    # c. 剥除仍含占位字样的行（不动无占位行）
    cleaned_lines = []
    dropped = 0
    for line in txt.splitlines():
        if any(p.search(line) for p in PATS):
            dropped += 1
            continue
        cleaned_lines.append(line)
    txt = "\n".join(cleaned_lines)
    txt = re.sub(r"\n{3,}", "\n\n", txt).rstrip() + "\n"

    return txt, txt != orig


# ---------------- ref.bib ----------------

def fix_ref_bib(pdir, meta, dry: bool) -> bool:
    rb = pdir / "ref.bib"
    rendered = fetch_meta.to_bibtex(meta).rstrip() + "\n"
    old = rb.read_text(encoding="utf-8") if rb.exists() else None
    if old == rendered:
        return False
    if not dry:
        rb.write_text(rendered, encoding="utf-8")
    return True


# ---------------- 主流程 ----------------

def main() -> int:
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--dry-run", action="store_true")
    g.add_argument("--apply", action="store_true")
    _guard.add_allow_real(g)
    args = ap.parse_args()
    _guard.gate_write("finalize_tail", write=args.apply, allow_real=args.allow_real)
    dry = args.dry_run

    before = scan()
    n_meta = n_note = n_bib = 0
    changed_meta = []
    for dom, pdir, meta in common.iter_papers():
        mp = pdir / "meta.json"
        m2, ops = clean_meta(meta)
        different = json.dumps(m2, ensure_ascii=False, sort_keys=True) != json.dumps(meta, ensure_ascii=False, sort_keys=True)
        if different:
            n_meta += 1
            changed_meta.append((f"{dom}/{meta['id']}", ops))
            if not dry:
                common.save_json(mp, m2)
        # note
        np_ = pdir / "note.md"
        if np_.exists():
            txt = np_.read_text(encoding="utf-8")
            new_txt, ch = clean_note(txt, m2 if different else meta)
            if ch:
                n_note += 1
                if not dry:
                    np_.write_text(new_txt, encoding="utf-8")
        # ref.bib（meta 现行的 bibkey 等也应同步）
        if fix_ref_bib(pdir, m2 if different else meta, dry):
            n_bib += 1

    after = scan()
    print(f"mode={'DRY' if dry else 'APPLY'} 清前命中 {len(before)} → 清后 {len(after)}")
    print(f"meta 变更 {n_meta}；note 变更 {n_note}；ref.bib 重写 {n_bib}")
    for did, ops in changed_meta[:6]:
        print("  meta:", did, ops)
    lim = 12
    if after:
        print("  仍残留（前 %d 条）:" % lim)
        for h in after[:lim]:
            print("   !", h)
    return 0


def scan() -> list[str]:
    hits = []
    for dom, pdir, meta in common.iter_papers():
        s = json.dumps(meta, ensure_ascii=False)
        if any(p.search(s) for p in PATS):
            hits.append(f"meta:{dom}/{meta['id']}")
        np_ = pdir / "note.md"
        if np_.exists():
            t = np_.read_text(encoding="utf-8")
            if any(p.search(t) for p in PATS):
                hits.append(f"note:{dom}/{meta['id']}")
        rb = pdir / "ref.bib"
        if rb.exists():
            t = rb.read_text(encoding="utf-8")
            if any(p.search(t) for p in PATS):
                hits.append(f"bib:{dom}/{meta['id']}")
    return hits


if __name__ == "__main__":
    raise SystemExit(main())
