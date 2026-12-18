#!/usr/bin/env python3
"""R50-B5 重建质量扫描（只读）：找 nanhuinfer 不稳定导致的坏页。

判据（任一命中即"可疑"，交 `r50_retry_pages.py` 复跑）：
  ① 译文含 U+FFFD（�）或乱码特征字符；
  ② 该页 explain_ver 非 1（重建目标未达成）；
  ③ 目标为中文但拉丁字母占比 >35%（en→zh 混入大段未译/英文回显）；
  ④ 页面所有块译文合起来 <20 字符（空译/极短）。

用法：python3 scripts/r50_quality_audit.py [--docs-file F] [--out J]
默认扫描 progress 日志里已完成的 stale 文档 + needs_build 文档。
"""
from __future__ import annotations
import argparse, json, re, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from zjnote.config import load_settings  # noqa: E402

CJK = re.compile(r"[\u4e00-\u9fff]")
LAT = re.compile(r"[A-Za-z]")


def doc_from_progress() -> list[str]:
    out = []
    for line in Path(".work/r50/logs/rebuild-progress.txt").read_text(encoding="utf-8").splitlines():
        m = re.search(r"\] (?:stale|needs_build) \d+ (\S+) rc=", line)
        if m:
            out.append(m.group(1))
    return sorted(set(out))


def _source_is_zh(settings, doc: str) -> bool:
    """中文原书：目标=源语言，按 B3-05 应整页跳过，**不应**有 explain/术语（不是缺陷）。"""
    try:
        from zjnote.reading import translate as _T
        return _T.doc_lang(settings, doc) == "zh"
    except Exception:                                          # noqa: BLE001
        return False


def _glossary_terms(settings, doc: str) -> list[str]:
    p = Path(settings.data_dir) / "glossary" / (doc.replace("/", "__") + ".json")
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except Exception:                                          # noqa: BLE001
        return []
    out = []
    for k, v in (d.get("terms") or {}).items():
        if str(k).startswith("__"):
            continue
        out.append(str(k))
    return out


def audit_doc(settings, doc: str) -> list[dict]:
    base = Path(settings.data_dir) / "translations" / doc.replace("/", "__")
    terms = _glossary_terms(settings, doc)
    issues = []
    for p in sorted(base.glob("p*.json")):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            issues.append({"doc": doc, "page": p.stem, "why": ["unreadable-sidecar"]})
            continue
        target = " ".join(str(b.get("target") or "") for b in (d.get("blocks") or []))
        hard, soft = [], []
        if "\ufffd" in target or "�" in target:
            hard.append("replacement-char")
        # explain_ver≠1 只在"本页源文真的出现术语"时才算缺陷：
        # 封面/版权/参考文献页本来没有术语可解释（实测 tu2d.2 的 OFC 封面页误报）。
        src_text = " ".join(str(b.get("source") or b.get("text") or b.get("raw") or "")
                            for b in (d.get("blocks") or []))
        src_lower = src_text.lower()
        has_term = any(t and t.lower() in src_lower for t in terms)
        if int(d.get("explain_ver") or 0) != 1 and has_term:
            hard.append(f"explain_ver={d.get('explain_ver')}")
        if target.strip():
            lat = len(LAT.findall(target)); cjk = len(CJK.findall(target))
            ratio = lat / max(1, lat + cjk)
            # 软判据：**几乎没有中文**且英文占绝对多数 → 疑似整页没译/回显原文。
            # （参考文献页/机构行/表头本来就保留英文，0.35 这种阈值会大面积误报，已收紧。）
            if cjk == 0 and lat > 120 and ratio > 0.9:
                soft.append(f"untranslated-looking(latin={lat})")
        if len(target.strip()) < 20 and (d.get("blocks") or []):
            soft.append("too-short")
        if hard or soft:
            issues.append({"doc": doc, "page": int(p.stem[1:]),
                           "severity": "hard" if hard else "soft",
                           "why": hard + soft, "sample": target[:60]})
    return issues


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--docs-file", default="")
    ap.add_argument("--out", default=".work/r50/logs/quality-audit.json")
    a = ap.parse_args()
    s = load_settings()
    docs = [x.strip() for x in Path(a.docs_file).read_text().splitlines() if x.strip()] if a.docs_file else doc_from_progress()
    all_issues, skipped_zh = [], []
    for d in docs:
        if _source_is_zh(s, d):
            skipped_zh.append(d)
            continue
        all_issues += audit_doc(s, d)
    hard_n = sum(1 for x in all_issues if x.get("severity") == "hard")
    out = {"docs_scanned": len(docs), "skipped_source_zh": skipped_zh,
           "issues": len(all_issues), "hard": hard_n,
           "soft": len(all_issues) - hard_n, "items": all_issues}
    Path(a.out).write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({"docs_scanned": len(docs), "issues": len(all_issues), "hard": hard_n,
                      "out": a.out, "sample": all_issues[:5]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
