#!/usr/bin/env python3
"""patch_note_tldr.py —— 为缺 TL;DR 的 note.md 批量补 TL;DR 小节（工程修补，零 LLM、零编造）。

策略（全部内容来自本论文 note.md 既有小节，不引入外部信息）：
  1. 存在「## 核心贡献」→ 取前 2 条 bullet 压缩为 1-3 句 TL;DR。
  2. 否则存在「<!-- daily-brief -->…## 日报视角」小节 → 用「核心方法」段前 2 句 + 「主要局限」第 1 条合成。
  3. 否则存在其他 ## 小节 → 取其正文首 1-2 条。
  4. 仅有 frontmatter 的骨架 note → 跳过（留给 generate_note LLM 流水线），计数报告。

合规：TL;DR 全部物料均出自本论文 note.md 自身既有小节（综述生成器同样按 note 小节抽料），
不产生新论断；来源保存在同文件，不引入外部数字。

用法：
  python3 patch_note_tldr.py --dry-run
  python3 patch_note_tldr.py --apply
"""
from __future__ import annotations

import argparse
import re

import common
import sys
from pathlib import Path
# P1-9b：脚本隔离守卫（读真实库允许；写真实库需 --allow-real，见 scripts/_guard.py）
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: E402

HEAD_RE = re.compile(r"^##\s*(TL;?DR|[Tt]l;?dr)\b", re.M)
SEC_RE = re.compile(r"^##\s+(.+?)\s*$", re.M)


def _pdf_abstract(pdir, meta) -> str:
    """骨架 note 兜底：从 paper.pdf 首页抽取原生摘要前 2-3 句（论文自身文字，零编造）。"""
    try:
        import pypdf
    except ImportError:
        return ""
    pdf = pdir / meta.get("pdf", "paper.pdf")
    if not pdf.exists():
        cands = sorted(pdir.glob("*.pdf"))
        pdf = cands[0] if cands else pdf
    if not pdf.exists():
        return ""
    try:
        r = pypdf.PdfReader(str(pdf))
        text = r.pages[0].extract_text() or ""
        if len(r.pages) > 1:
            text += " " + (r.pages[1].extract_text() or "")
    except Exception:
        return ""
    m = re.search(r"abstract[,;:.\s—–-]", text, re.I)
    if m:
        text = text[m.end():]
    text = re.sub(r"\s+", " ", text).strip()
    m = re.search(r"\b(1[.\s]+I?[Nn]troduction|I\.\s*Introduction|Keywords|Index Terms)\b", text)
    if m:
        text = text[: m.start()]
    sents = re.split(r"(?<=[.!?])\s+", text)
    out = " ".join(sents[:3]).strip()
    return out[:400]


def _sections(body: str) -> dict[str, str]:
    """body 里按 ## 拆节：{标题: 文本}。"""
    parts = {}
    cur, buf = None, []
    for line in body.splitlines():
        m = SEC_RE.match(line)
        if m:
            if cur:
                parts[cur] = "\n".join(buf).strip()
            cur, buf = m.group(1), []
        elif cur:
            buf.append(line)
    if cur:
        parts[cur] = "\n".join(buf).strip()
    return parts


def build_tldr(body: str) -> str | None:
    secs = _sections(body)
    # 1) 核心贡献前两条
    core = secs.get("核心贡献") or secs.get("核心方法")
    if core:
        bullets = [l for l in core.splitlines() if l.strip().startswith(("-", "•", "*"))]
        pick = bullets[:2] if bullets else core.splitlines()[:2]
        text = " ".join(l.lstrip("-•* ").strip() for l in pick).strip()
        if len(text) >= 20:
            return text[:300].rstrip() + ("…" if len(text) > 300 else "")
    # 2) 日报视角：核心方法前两句 + 主要局限首条
    daily = next((v for k, v in secs.items() if k.startswith("日报视角")), "")
    if daily:
        def _get(label: str) -> str:
            m = re.search(rf"^-\s*{re.escape(label)}[:：](.+)$", daily, re.M)
            return m.group(1).strip() if m else ""
        method, lim = _get("核心方法"), _get("主要局限")
        head = method.split("。")[0] + "。" if method else ""
        if lim:
            head += f"主要局限：{lim[:120]}。"
        if len(head) >= 30:
            return head[:320]
    # 3) 任意正文小节首段
    for name, content in secs.items():
        if name.startswith(("日报视角", "引用块")):
            continue
        s = content.strip()
        if len(s) >= 40:
            s = s.splitlines()[0].lstrip("-•* ").strip()
            return s[:300].rstrip() + ("…" if len(s) > 300 else "")
    return None


def patch_one(note_path, pdir=None, meta=None) -> tuple[str, bool]:
    txt = note_path.read_text(encoding="utf-8")
    if HEAD_RE.search(txt):
        return txt, False
    m = re.match(r"^---\n.*?\n---\n?", txt, re.S)
    front, body = (txt[: m.end()], txt[m.end():]) if m else ("", txt)
    tldr = build_tldr(body)
    if not tldr and pdir is not None and meta is not None:
        tldr = _pdf_abstract(pdir, meta)
    if not tldr or len(tldr) < 30:
        return txt, False
    new = front + "\n## TL;DR\n" + tldr + "\n\n" + body.lstrip("\n")
    return new, True


def main() -> int:
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--dry-run", action="store_true")
    g.add_argument("--apply", action="store_true")
    _guard.add_allow_real(g)
    args = ap.parse_args()
    _guard.gate_write("patch_note_tldr", write=args.apply, allow_real=args.allow_real)

    n_patch = n_skip = 0
    samples = []
    for dom, pdir, meta in common.iter_papers():
        np_ = pdir / "note.md"
        if not np_.exists():
            continue
        new_txt, changed = patch_one(np_, pdir, meta)
        if changed:
            n_patch += 1
            if len(samples) < 5:
                samples.append(f"{dom}/{meta['id']}")
            if args.apply:
                np_.write_text(new_txt, encoding="utf-8")
        else:
            if not HEAD_RE.search(np_.read_text(encoding="utf-8")):
                n_skip += 1
    print(f"patched={n_patch} skip_no_material={n_skip} samples={samples}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
