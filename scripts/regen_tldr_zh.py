import argparse
import json
import re
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import common
import ask as ask_mod
# P1-9b：脚本隔离守卫（读真实库允许；写真实库需 --allow-real，见 scripts/_guard.py）
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: E402

ROOT = common.ROOT
REPORTS = ROOT / "notes" / "reports"
CJK = re.compile(r"[\u4e00-\u9fff]")
TL_HEAD = re.compile(r"^##\s*TL;?\s*DR\s*$", re.M | re.I)


def cjk_ratio(s):
    s = s.strip()
    return 0.0 if not s else len(CJK.findall(s)) / len(s)


def load_reports():
    out = []
    for f in sorted(REPORTS.glob("*.md")):
        try:
            out.append(f.read_text(errors="ignore"))
        except Exception:
            pass
    return out


def report_material(reports, pid):
    for t in reports:
        i = t.find(pid)
        if i < 0:
            continue
        seg = t[i:i + 1400]
        seg = re.sub(r"\s+", " ", seg)
        if len(seg) > 200:
            return seg
    return ""


def pdf_material(pdir, meta):
    try:
        import pypdf
    except ImportError:
        return ""
    pdf = pdir / meta.get("pdf", "paper.pdf")
    if not pdf.exists():
        c = sorted(pdir.glob("*.pdf"))
        pdf = c[0] if c else pdf
    if not pdf.exists():
        return ""
    try:
        r = pypdf.PdfReader(str(pdf))
        txt = " ".join((p.extract_text() or "") for p in r.pages[:2])
    except Exception:
        return ""
    return re.sub(r"\s+", " ", txt)[:1600]


def gen(material, title):
    prompt = (
        "你是光互连/AIDC/模型性能方向科研助理。依据下面材料，用中文写 2-3 句 TL;DR"
        "（120-180 字），概括研究问题、方法与主要结论；数字必须来自材料，不得编造。"
        "只输出这三句话：必须完全使用中文（材料为英文时先翻译再概括，禁止保留英文整句），"
        "不要标题。\n"
        "标题: " + title + "\n材料: " + material[:2000]
    )
    try:
        out = ask_mod.llm_chat([{"role": "user", "content": prompt}], timeout=180)
    except Exception:
        return ""
    out = re.sub(r"^#+\s*TL;?\s*DR\s*", "", out.strip(), flags=re.I)
    return out.strip()


def replace_tldr(txt, new):
    m = TL_HEAD.search(txt)
    if m:
        nxt = re.search(r"^##\s+", txt[m.end():], re.M)
        end = m.end() + (nxt.start() if nxt else len(txt) - m.end())
        return txt[:m.start()] + "## TL;DR\n" + new + "\n\n" + txt[end:].lstrip()
    fm = re.match(r"^---\n.*?\n---\n?", txt, re.S)
    head = txt[:fm.end()] if fm else ""
    body = txt[fm.end():] if fm else txt
    return head + "\n## TL;DR\n" + new + "\n\n" + body.lstrip()


def main():
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--dry-run", action="store_true")
    g.add_argument("--apply", action="store_true")
    _guard.add_allow_real(g)
    ap.add_argument("--limit", type=int, default=0)
    a = ap.parse_args()
    _guard.gate_write("regen_tldr_zh", write=a.apply, allow_real=a.allow_real)

    reports = load_reports()
    todo = []
    for dom, pdir, meta in common.iter_papers():
        np = pdir / "note.md"
        if not np.exists():
            continue
        txt = np.read_text(encoding="utf-8")
        m = TL_HEAD.search(txt)
        if m:
            nxt = re.search(r"^##\s+", txt[m.end():], re.M)
            cur = txt[m.end(): m.end() + (nxt.start() if nxt else 800)]
            if cjk_ratio(cur) >= 0.25:
                continue
        else:
            body = txt.split("---", 2)[-1] if txt.startswith("---") else txt
            if "日报视角" in body and len(body) > 400:
                continue
        mat = report_material(reports, meta["id"]) if "id" in meta else ""
        src = "report"
        if not mat:
            mat = meta.get("abstract") or ""
            src = "abstract"
        if not mat:
            mat = pdf_material(pdir, meta)
            src = "pdf"
        if len(mat) < 120:
            print("SKIP", dom, meta.get("id"), "no_material")
            continue
        todo.append((dom, pdir, meta, mat, src))

    print(f"targets={len(todo)}")
    if a.dry_run:
        for dom, _, meta, _, src in todo[:10]:
            print(" -", dom, meta.get("id"), src)
        return 0

    ok = fail = 0

    def work(item):
        dom, pdir, meta, mat, src = item
        text = gen(mat, meta.get("title", ""))
        if len(text) < 40 or cjk_ratio(text) < 0.3:
            return dom, meta.get("id"), False, text[:40]
        np = pdir / "note.md"
        txt = np.read_text(encoding="utf-8")
        np.write_text(replace_tldr(txt, text), encoding="utf-8")
        return dom, meta.get("id"), True, ""

    with ThreadPoolExecutor(max_workers=2) as ex:
        futs = [ex.submit(work, it) for it in todo]
        for f in as_completed(futs):
            dom, pid, good, why = f.result()
            if good:
                ok += 1
                print("OK", dom, pid, flush=True)
            else:
                fail += 1
                print("FAIL", dom, pid, why, flush=True)
    print(f"done ok={ok} fail={fail}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
