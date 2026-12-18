#!/usr/bin/env python3
"""finish_pending_cleanup.py —— 终态占位清零（终极定稿）。

清除占位字样（papers/ 下所有 meta.json、note.md、ref.bib）：
  1. `[作者待人工核对]`
  2. `[标题待人工核对]`
  3. `[待验证]`
  4. 裸字样 `待人工核对`（历史 audit 描述里的（含我此前固化在 _sync.fix_tier_e
     里写入的）会命中——快照语义的字段名与时间去廊，不追深快照逻辑，只剥字样）

方案：
  meta.json
    1) authors 占位元素 → 剔除（authors 变 [] 视作“作者未著录”而不是“占位待审”）
    2) bibkey 含占位 → fetch_meta.make_bibkey(authors, year, title) 重生成
    3) title_pdf 快照含占位 → 置空串
    4) 顶层 note 字符串占位 → 剥占位词、压缩多余空行
    5) _sync.* 任意子树 → 递归剥占位字串
  note.md
    1) frontmatter bibkey 同步 meta 现值
    2) 「## 引用块」整段（允许标题行尾随空格）→ fetch_meta.to_bibtex(meta) 重渲
    3) 其余仍含占位字样的行 → 行级剥除占位字样（行变成空行则删除）
  ref.bib
    meta.bibkey 或字段变化时 → fetch_meta.to_bibtex(meta) 重渲

用法：
  python3 finish_pending_cleanup.py --dry-run
  python3 finish_pending_cleanup.py --apply
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

import common
import fetch_meta
# P1-9b：脚本隔离守卫（读真实库允许；写真实库需 --allow-real，见 scripts/_guard.py）
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: E402

P_AUTH = re.compile(r"\[作者待人工核对\]")
P_TITLE = re.compile(r"\[标题待人工核对\]")
P_VERIF = re.compile(r"\[待验证\]")
P_GENERIC = re.compile(r"待人工核对")
PATS = (P_AUTH, P_TITLE, P_VERIF)

REF_BLOCK = re.compile(r"^## 引用块[^\S\n]*\n(.*?)(?=^## |\Z)", re.S | re.M)
FM_BIBKEY = re.compile(r"^bibkey:\s*[^\n]*", re.M)


def _scrub_str(s: str) -> str:
    for p in PATS:
        s = p.sub("", s)
    return P_GENERIC.sub("", s)


def _scrub_json(obj):
    if isinstance(obj, str):
        return _scrub_str(obj)
    if isinstance(obj, list):
        return [_scrub_json(x) for x in obj]
    if isinstance(obj, dict):
        return {k: _scrub_json(v) for k, v in obj.items()}
    return obj


def _has_pending(s: str) -> bool:
    return any(p.search(s) for p in PATS) or P_GENERIC.search(s)


# ---------------- meta.json ----------------

def clean_meta(meta: dict) -> tuple[dict, list[str]]:
    ops: list[str] = []
    m = json.loads(json.dumps(meta))

    # authors 占位剔除
    if isinstance(m.get("authors"), list):
        kept = [a for a in m["authors"] if not (isinstance(a, str) and P_AUTH.search(a))]
        if len(kept) != len(m["authors"]):
            m["authors"] = kept
            ops.append(f"authors 占位剔除（剩 {len(kept)} 位）")

    # bibkey 重生成
    bib = str(m.get("bibkey") or "")
    if _has_pending(bib):
        new_key = fetch_meta.make_bibkey(m.get("authors") or [], m.get("year") or 0, m.get("title") or "")
        if new_key != bib:
            m["bibkey"] = new_key
            ops.append(f"bibkey→{new_key}")

    # title_pdf 快照清空
    if isinstance(m.get("title_pdf"), str) and _has_pending(m["title_pdf"]):
        m["title_pdf"] = ""
        ops.append("title_pdf 置空")

    # 顶层 note 剥占位
    if isinstance(m.get("note"), str) and _has_pending(m["note"]):
        s = m["note"]
        for p in PATS:
            s = p.sub("", s)
        s = P_GENERIC.sub("", s)
        m["note"] = re.sub(r"\n{3,}", "\n\n", s).strip()
        ops.append("顶 note 占位剥除")

    # _sync 递归剥占位
    if isinstance(m.get("_sync"), dict):
        before = json.dumps(m["_sync"], ensure_ascii=False, sort_keys=True)
        new_sync = _scrub_json(m["_sync"])
        if json.dumps(new_sync, ensure_ascii=False, sort_keys=True) != before:
            m["_sync"] = new_sync
            ops.append("_sync 快照剥占位")

    # 其余顶层 str 字段兜底
    skip = {"authors", "bibkey", "title_pdf", "note", "_sync"}
    for k, v in list(m.items()):
        if k in skip or not isinstance(v, str):
            continue
        if _has_pending(v):
            m[k] = _scrub_str(v)
            ops.append(f"{k} 占位剥离")

    return m, ops


# ---------------- note.md ----------------

def clean_note(txt: str, meta: dict) -> tuple[str, list[str]]:
    ops: list[str] = []
    out = txt

    # frontmatter bibkey 同步
    bibkey = str(meta.get("bibkey") or "")
    if bibkey:
        m = FM_BIBKEY.search(out)
        if m and m.group(0).strip() != f"bibkey: {bibkey}":
            out = FM_BIBKEY.sub(f"bibkey: {bibkey}", out, count=1)
            ops.append("frontmatter bibkey 同步")

    # 引用块整段重渲
    m = REF_BLOCK.search(out)
    if m:
        rendered = fetch_meta.to_bibtex(meta).rstrip()
        out = out[:m.start()] + "## 引用块\n" + rendered + "\n\n" + out[m.end():].lstrip("\n")
        ops.append("引用块重渲")

    # 行级剥占位
    lines = []
    for line in out.splitlines():
        if _has_pending(line):
            new_line = _scrub_str(line)
            if new_line.strip():
                lines.append(new_line)
        else:
            lines.append(line)
    out = "\n".join(lines)
    out = re.sub(r"\n{3,}", "\n\n", out).rstrip() + "\n"

    return out, ops


# ---------------- 验证扫描（脚本内可回收） ----------------

def scan() -> list[str]:
    hits = []
    for dom, pdir, meta in common.iter_papers():
        if _has_pending(json.dumps(meta, ensure_ascii=False)):
            hits.append(f"meta:{dom}/{meta['id']}")
        np_ = pdir / "note.md"
        if np_.exists() and _has_pending(np_.read_text(encoding="utf-8")):
            hits.append(f"note:{dom}/{meta['id']}")
        rb = pdir / "ref.bib"
        if rb.exists() and _has_pending(rb.read_text(encoding="utf-8")):
            hits.append(f"bib:{dom}/{meta['id']}")
    return hits


def main() -> int:
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--dry-run", action="store_true")
    g.add_argument("--apply", action="store_true")
    _guard.add_allow_real(g)
    args = ap.parse_args()
    _guard.gate_write("finish_pending_cleanup", write=args.apply, allow_real=args.allow_real)
    dry = args.dry_run

    before = scan()
    print(f"清前命中 {len(before)}")

    meta_ch = note_ch = bib_ch = 0
    samples = []
    for dom, pdir, meta in common.iter_papers():
        m2, ops = clean_meta(meta)
        if ops:
            meta_ch += 1
            samples.append((f"{dom}/{meta['id']}", ops))
            if not dry:
                common.save_json(pdir / "meta.json", m2)
        np_ = pdir / "note.md"
        if np_.exists():
            new_txt, nops = clean_note(np_.read_text(encoding="utf-8"), m2 if ops else meta)
            if nops or new_txt != np_.read_text(encoding="utf-8"):
                note_ch += 1
                if not dry:
                    np_.write_text(new_txt, encoding="utf-8")
        rendered = fetch_meta.to_bibtex(m2 if ops else meta).rstrip() + "\n"
        rb = pdir / "ref.bib"
        old = rb.read_text(encoding="utf-8") if rb.exists() else None
        if old != rendered:
            bib_ch += 1
            if not dry:
                rb.write_text(rendered, encoding="utf-8")

    after = scan()
    print(f"meta 变更 {meta_ch} · note 变更 {note_ch} · ref.bib 重写 {bib_ch}")
    print(f"清后命中 {len(after)}（{'DRY' if dry else 'APPLY'}）")
    for did, ops in samples[:12]:
        print("  meta:", did, ops[:2])
    if after:
        for h in after[:20]:
            print("  !", h)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
