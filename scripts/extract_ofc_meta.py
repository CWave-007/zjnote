#!/usr/bin/env python3
"""extract_ofc_meta.py —— OFC 2026 PDF 批量元数据提取。

对 `<repo>/new/参考文献/` 下 5 个 OFC 子目录内的 PDF 逐一：
  1. 从文件名解析会话码（如 M1G.6 / Tu2A.1 / W1A.3 / Th4A.1）→ 唯一 paper_id。
  2. 文件名 `会话码_标题.pdf` 中的标题作为主 title（可靠、可溯源）。
  3. 用 pdfplumber 提取第一页 span 级文本（含字号），按字号区分
     标题(大)/作者名(中)/上标与机构(小)，从而干净地重建作者列表。
  4. 按标题关键词打 dc-network 相关 tag（双域用 tag 表达，不重复建目录）。
  5. 写入 papers/optical-interconnect/<paper_id>/meta.json（幂等，可覆盖重建）。

规范真源：docs/2026-10-14-知识库架构规范.md §6。v1.0 冻结。
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
import time
from pathlib import Path

import common

# OFC 五个子目录（相对参考文献根）
OFC_SUBDIRS = [
    "1_OFC _Monday_Papers",
    "2_OFC_Tuesday_Papers",
    "3_OFC_Wednesday_Papers",
    "4_OFC_Thursday_Papers",
    "OFC_PDP",
]

# 会话码：字母+数字混合，点号分隔；例 M1G.6, Tu2A.1, W1A.3, Th4A.1
SESSION_RE = re.compile(r"^([A-Za-z]+\d+[A-Za-z]*\.\d+)")

# 用于 dc-network 双域 tag 的标题关键词（大小写不敏感，按子串匹配）
DC_NETWORK_KEYWORDS = [
    "data center", "data centre", "datacenter",
    "scale-out", "scale out", "scale-up", "scale up",
    "network", "networking", "topology", "super node", "supernode",
    "ai cluster", "gpu cluster", "computing", "fabric",
    "switch", "switching", "dataswitch", "switch fabric",
]


# ---------------------------------------------------------------------------
# span 级文本抽取（pdfplumber；刻意不用 PyMuPDF/AGPL）
# ---------------------------------------------------------------------------

# flags 位语义（沿用旧版抽取器约定）：bit0=上标, bit1=斜体, bit4=粗体
FLAG_SUPER = 1
FLAG_ITALIC = 2 ** 1
FLAG_BOLD = 2 ** 4

_LINE_TOL = 3.0          # 同一行的 top 容差（pt）
_SPAN_GAP_EM = 0.15      # 字间距超过 0.15*字号 视为词间空格（实测 15 份样本 14 份与旧版抽取结果逐字一致）


def _chars_to_spans(chars: list[dict]) -> list[dict]:
    """把 pdfplumber 的 char 流按「行 → 同字体同字号连续段」聚成 span。

    输出结构与旧版抽取器一致：{text,size,font,flags,block,line,bbox}，
    下游 parse_header_from_spans 无需改动。
    """
    if not chars:
        return []

    # 1) 分行：按 top 聚合
    lines: list[list[dict]] = []
    cur: list[dict] = []
    cur_top = None
    for ch in sorted(chars, key=lambda c: (round(float(c["top"]), 1), float(c["x0"]))):
        top = float(ch["top"])
        if cur_top is None or abs(top - cur_top) <= _LINE_TOL:
            cur.append(ch)
            cur_top = top if cur_top is None else cur_top
        else:
            lines.append(sorted(cur, key=lambda c: float(c["x0"])))
            cur = [ch]
            cur_top = top
    if cur:
        lines.append(sorted(cur, key=lambda c: float(c["x0"])))

    spans: list[dict] = []
    for li, line in enumerate(lines):
        line_max = max((float(c.get("size") or 0) for c in line), default=0.0)
        run: list[dict] = [line[0]]
        prev = line[0]

        def flush(run: list[dict]):
            text = ""
            prev_x1 = None
            for c in run:
                sz = float(c.get("size") or 1)
                if text and prev_x1 is not None and float(c["x0"]) - prev_x1 > _SPAN_GAP_EM * sz:
                    text += " "
                text += c.get("text", "")
                prev_x1 = float(c["x1"])
            font = (run[0].get("fontname") or "").strip()
            size = float(run[0].get("size") or 0)
            low = font.lower()
            flags = 0
            if "bold" in low or "black" in low or "heavy" in low:
                flags |= FLAG_BOLD
            if "italic" in low or "oblique" in low:
                flags |= FLAG_ITALIC
            if line_max > 0 and size < 0.72 * line_max:
                flags |= FLAG_SUPER
            spans.append({
                "text": text.strip(),
                "size": round(size, 2),
                "font": font,
                "flags": flags,
                "block": 0,
                "line": li,
                "bbox": (float(run[0]["x0"]), float(run[0]["top"]),
                         float(run[-1]["x1"]), float(run[-1]["bottom"])),
            })

        for ch in line[1:]:
            same = (
                (ch.get("fontname") or "") == (prev.get("fontname") or "")
                and abs(float(ch.get("size") or 0) - float(prev.get("size") or 0)) <= 0.5
            )
            if same:
                run.append(ch)
            else:
                flush(run)
                run = [ch]
            prev = ch
        flush(run)
    return [s for s in spans if s["text"]]


def extract_first_page_spans(pdf_path: Path) -> list[dict] | None:
    """抽取第一页 span 列表；失败返回 None（调用方降级到 pypdf 纯文本）。"""
    try:
        import pdfplumber
    except ImportError:
        return None
    try:
        with pdfplumber.open(str(pdf_path)) as pdf:
            if not pdf.pages:
                return None
            chars = pdf.pages[0].chars
            return _chars_to_spans(chars) if chars else None
    except Exception:
        return None



def extract_first_page_text(pdf_path: Path) -> str:
    """pypdf 抽取第一页纯文本（降级兜底用）。"""
    try:
        from pypdf import PdfReader
    except ImportError:
        return ""
    try:
        reader = PdfReader(str(pdf_path))
        if not reader.pages:
            return ""
        return (reader.pages[0].extract_text() or "").strip()
    except Exception:
        return ""


# ---------------------------------------------------------------------------
# 文件名解析
# ---------------------------------------------------------------------------

def parse_filename(pdf_path: Path) -> tuple[str, str]:
    """返回 (session_code, filename_title)。

    session_code：M1G.6 等；filename_title：下划线后的标题（去 .pdf、去尾空白）。
    """
    stem = pdf_path.stem
    m = SESSION_RE.match(stem)
    if not m:
        return "", stem
    code = m.group(1)
    title = stem[len(code):].lstrip("_- ").strip()
    return code, title


# ---------------------------------------------------------------------------
# span 级标题/作者解析（与旧版抽取器输出结构兼容）
# ---------------------------------------------------------------------------

def _is_bold(span: dict) -> bool:
    return "bold" in span["font"].lower() or bool(span["flags"] & 2**4)


def _is_italic(span: dict) -> bool:
    """仅当 italic 位置位且 bold 位未置位才判定为斜体。

    OFC 部分 PDF 作者名 span 的 flags 同时含 bold 与 italic 位（字体元数据
    噪声，视觉上非斜体），若按原逻辑会误过滤整行作者名。
    flags 位语义：bit0=上标, bit1=斜体, bit4=粗体。
    """
    flags = int(span.get("flags", 0))
    if "italic" in span["font"].lower():
        return not bool(flags & 2**4)
    return bool(flags & 2**1) and not bool(flags & 2**4)


def _group_lines(spans: list[dict]) -> list[list[dict]]:
    """按 (block, line) 把 span 分组为行，保持天然阅读顺序。"""
    lines: dict[tuple[int, int], list[dict]] = {}
    order: list[tuple[int, int]] = []
    for s in spans:
        key = (s["block"], s["line"])
        if key not in lines:
            lines[key] = []
            order.append(key)
        lines[key].append(s)
    # 每组内按 x 排序，保证行内从左到右
    for key in lines:
        lines[key].sort(key=lambda s: s["bbox"][0])
    return [lines[k] for k in order]


def _line_max_size(line: list[dict]) -> float:
    return max((s["size"] for s in line), default=0.0)


def _line_text(line: list[dict]) -> str:
    return "".join(s["text"] for s in line)


def _is_abstract_line(line: list[dict]) -> bool:
    text = _line_text(line).strip().lower()
    return text.startswith("abstract") or text == "abstract:"


def _looks_like_affiliation_line(line: list[dict]) -> bool:
    """机构/邮箱行判定：行首编号上标 / 邮箱 / 长数字 / 国家名 / 机构关键词。

    不再使用小写字母占比规则（该规则会误伤作者行：姓名首字母大写其余小写）。
    """
    text = _line_text(line)
    low = text.lower()

    # 1. 行首以编号上标开头（作者行以姓名开头，不会命中）
    ordered = sorted(line, key=lambda s: s["bbox"][0])
    if ordered:
        first = ordered[0]
        if (first["flags"] & 1) or _is_superscript_only(first["text"]):
            return True

    # 2. 邮箱地址（含 @ 或 e-mail/e-mail 字样）
    if re.search(r"e-?mail|@", low):
        return True

    # 3. 4 位以上数字（邮编/地址长数字）
    if re.search(r"\d{4,}", text):
        return True

    # 4. 国家名（含 “the Netherlands” 等常见表述，大小写不敏感）
    if re.search(
        r"\b(china|usa|united\s+states|america|japan|germany|united\s+kingdom|korea|singapore|canada|france|italy|spain|australia|netherlands|sweden|taiwan|india|switzerland|denmark|finland|norway|belgium|austria|poland|israel|brazil|russia|mexico|ireland|portugal|turkey)\b",
        low,
    ):
        return True

    # 5. 显式机构关键词
    if re.search(
        r"\b(university|univ\.|college|institute|academy|laborator|laboratory|lab\b|center|centre|corporation|corp\.|inc\.|ltd\.|national|school|dept\.|department|faculty|research|technolog|engineering|science|network|system|telecom|road|street|avenue|blvd)\b",
        low,
    ):
        return True

    return False


def parse_header_from_spans(spans: list[dict]) -> tuple[str, list[str]]:
    """从 span 列表解析 (pdf_title, authors)。

    依 OFC 2026 版式,利用字号 + 位置 + 行内容三级规则:
      1. 标题行:字号最大档(>= 0.70 * 最大字号)的行。
      2. 作者行:标题行之后、Abstract 行之前的连续行,且非机构行。
         行内过滤掉纯上标 span / 字号明显偏小的 span。
    """
    if not spans:
        return "", []

    max_size = max(s["size"] for s in spans)
    if max_size <= 0:
        return "", []

    title_thresh = 0.70 * max_size
    author_span_low = 0.38 * max_size

    lines = _group_lines(spans)

    # 定位标题块:最靠上、字号最大的连续行
    title_lines: list[list[dict]] = []
    i = 0
    seen_title = False
    for idx, line in enumerate(lines):
        if _line_max_size(line) >= title_thresh:
            if not seen_title or idx == (i + 1):
                title_lines.append(line)
                i = idx
                seen_title = True
        elif seen_title:
            break

    # 标题块之后 -> 找 Abstract 行
    start = (i + 1) if seen_title else 0
    abstract_idx = None
    for idx in range(start, len(lines)):
        if _is_abstract_line(lines[idx]):
            abstract_idx = idx
            break

    if abstract_idx is None:
        # 未找到 Abstract:用标题块之后全部行作为候选,保守处理
        candidate_lines = lines[start:]
    else:
        candidate_lines = lines[start:abstract_idx]

    author_chunks: list[str] = []
    for line in candidate_lines:
        if _looks_like_affiliation_line(line):
            continue
        for s in line:
            if s["size"] >= author_span_low and not _is_superscript_only(s["text"]) and not _is_italic(s):
                author_chunks.append(s["text"])

    pdf_title = " ".join(_line_text(l).strip() for l in title_lines).strip()
    pdf_title = re.sub(r"\s+", " ", pdf_title)

    author_text = "".join(author_chunks).strip()
    if _is_garbled(pdf_title) or _is_garbled(author_text):
        # 编码损坏的 PDF:标题/作者均为乱码, 置空交由调用方兜底为[待人工核对]
        return "", []
    authors = _split_author_text(author_text) if author_text else []
    return pdf_title, authors


def _is_superscript_only(text: str) -> bool:
    """判断一个 span 是否只是上标(如 '1,2' / '2*' / '†')。"""
    return bool(re.fullmatch(r"[\d\s,;*†‡§¶^+]+", text))


def _is_garbled(text: str) -> bool:
    """检测 PDF 索引文本编码损坏（含 C0 控制字符）。

    对某些编码损坏/非标准字体映射的 PDF，抽取器会给出控制字符
    （典型如 \\x01\\x02…，肉眼不可见且必为乱码）。此处统计字符数占比，
    超阈值判定为乱码，避免把损坏文本写入 meta。
    """
    if not text:
        return False
    control = sum(1 for c in text if ord(c) < 0x20 and c not in "\n\r\t")
    return control >= 3 or (control / max(len(text), 1) > 0.05)


def _split_author_text(text: str) -> list[str]:
    """把 'A, B and C' 形式的作者串拆成姓名列表。"""
    s = re.sub(r"\s+", " ", text).strip()
    if not s:
        return []
    # 汉字名之间无分隔的情况由后续人工核对处理，这里按 , / ; / and 切
    parts = re.split(r",|;|\band\b", s)
    names = [p.strip() for p in parts if p.strip()]
    return names


# ---------------------------------------------------------------------------
# meta.json 组装
# ---------------------------------------------------------------------------

def build_ofc_meta(session_code: str, title: str, authors: list[str],
                   pdf_title: str, source_pdf: str) -> dict:
    tags = []
    t_lower = title.lower()
    for kw in DC_NETWORK_KEYWORDS:
        if kw in t_lower:
            tags.append("dc-network")
            break

    note = ""
    if not authors:
        note = "作者未能自动解析，需人工核对"
        authors = ["[作者待人工核对]"]

    return {
        "id": session_code.lower(),
        "type": "paper",
        "title": title,
        "authors": authors,
        "year": 2026,
        "venue": "OFC 2026",
        "doi": "",
        "arxiv": "",
        "url": "",
        "pdf": "paper.pdf",
        "bibkey": "",
        "domain": "optical-interconnect",
        "tags": tags,
        "status": "unread",
        "rating": 0,
        "code_url": None,
        "related": [],
        "added": time.strftime("%Y-%m-%d"),
        "source": "ofc-autox",
        "source_pdf": source_pdf,
        "title_pdf": pdf_title,
        "note": note,
        "citations": {"cites": [], "cited_by": [], "src": "", "fetched": ""},
        "_sync": {"bib_updated": time.strftime("%Y-%m-%d"), "zotero_key": ""},
    }


# ---------------------------------------------------------------------------
# 处理 OFC
# ---------------------------------------------------------------------------

def process_ofc(base_dir: Path, papers_root: Path, manifest_path: Path) -> list[dict]:
    refs = base_dir / "参考文献"
    if not refs.exists():
        refs = base_dir  # 兼容直接传参考文献根
    rows: list[dict] = []
    seen_ids: dict[str, str] = {}

    for sub in OFC_SUBDIRS:
        subdir = refs / sub
        if not subdir.exists():
            print(f"  警告: 子目录不存在, 跳过: {subdir}", file=sys.stderr)
            continue
        for pdf in sorted(subdir.glob("*.pdf")):
            code, title = parse_filename(pdf)
            if not code:
                print(f"  警告: 无法解析会话码(文件名乱码): {pdf.name}", file=sys.stderr)
                continue

            spans = extract_first_page_spans(pdf)
            pdf_title, authors = "", []
            if spans:
                pdf_title, authors = parse_header_from_spans(spans)
            else:
                # 抽取失败 → 降级 pypdf（保守，作者留空）
                text = extract_first_page_text(pdf)
                pdf_title = text.splitlines()[0] if text else ""

            # 文件名标题为全下划线等乱码时，用 PDF 第一页标题兜底；仍为空则标待核对
            if not title.strip():
                print(f"  提示: 文件名标题乱码, 用 PDF 标题兜底: {pdf.name}", file=sys.stderr)
                title = pdf_title or "[标题待人工核对]"

            meta = build_ofc_meta(code, title, authors, pdf_title, pdf.name)

            pid = meta["id"]
            if pid in seen_ids:
                print(f"  错误: 重复会话码 {pid} ({pdf.name} vs {seen_ids[pid]})",
                      file=sys.stderr)
                continue
            seen_ids[pid] = pdf.name

            out_dir = papers_root / "optical-interconnect" / pid
            out_dir.mkdir(parents=True, exist_ok=True)
            common.save_json(out_dir / "meta.json", meta)
            rows.append({
                "paper_id": pid,
                "session_code": code,
                "file": pdf.name,
                "domain": meta["domain"],
                "tags": "|".join(meta["tags"]),
                "title_source": "filename",
                "authors_parsed": len(authors) if authors != ["[作者待人工核对]"] else 0,
                "title": title,
                "title_pdf": pdf_title,
            })

    if manifest_path:
        write_manifest(rows, manifest_path)
    return rows


# ---------------------------------------------------------------------------
# 处理顶层（非 OFC）PDF
# ---------------------------------------------------------------------------

TOP_DOMAIN_KW = {
    "optical-interconnect": ["cpo", "npo", "lpo", "silicon photonic", "photonic",
                             "optical interconnect", "optical", "co-packaged"],
    "dc-network": ["data center", "datacenter", "data centre", "scale-out",
                   "scale-up", "network", "super node", "supernode", "fabric",
                   "gpu", "cluster", "cloud", "rack", "switch"],
    "model-perf": ["model", "llm", "inference", "training", "transformer",
                   "moe", "mixture of experts", "performance", "agentic"],
}

TOP_KNOWN = {
    "astra-sim2.0": "model-perf",
    "blackwell-datasheet-4204213": "model-perf",
    "deepseek3.2": "model-perf",
    "switch transformers": "model-perf",
    "serving large language models on huawei cloudmatrix384": "model-perf",
}


def classify_top_domain(fname: str) -> str:
    fl = fname.lower()
    for key, dom in TOP_KNOWN.items():
        if key in fl:
            return dom
    scores = {k: 0 for k in TOP_DOMAIN_KW}
    for dom, kws in TOP_DOMAIN_KW.items():
        scores[dom] = sum(1 for kw in kws if kw in fl)
    best = max(scores, key=scores.get)
    return best if scores[best] > 0 else "model-perf"


def process_top_level(refs: Path, papers_root: Path, manifest_path: Path) -> list[dict]:
    rows = []
    if refs.name != "参考文献":
        refs = refs / "参考文献"
    if not refs.exists():
        print("  跳过: 参考文献目录不存在", file=sys.stderr)
        return rows
    for pdf in sorted(refs.glob("*.pdf")):
        stem = pdf.stem
        dom = classify_top_domain(stem)

        spans = extract_first_page_spans(pdf)
        pdf_title, authors = "", []
        if spans:
            pdf_title, authors = parse_header_from_spans(spans)
        else:
            text = extract_first_page_text(pdf)
            if text:
                first_line = text.splitlines()[0] if text else ""
                pdf_title = first_line

        title = pdf_title or stem
        pid = re.sub(r"[^a-z0-9]+", "-", stem.lower()).strip("-")
        meta = {
            "id": pid,
            "type": "paper",
            "title": title,
            "authors": authors if authors else ["[作者待人工核对]"],
            "year": 2026,
            "venue": "",
            "doi": "",
            "arxiv": "",
            "url": "",
            "pdf": "paper.pdf",
            "bibkey": "",
            "domain": dom,
            "tags": [],
            "status": "unread",
            "rating": 0,
            "code_url": None,
            "related": [],
            "added": time.strftime("%Y-%m-%d"),
            "source": "top-level-autox",
            "source_pdf": pdf.name,
            "title_pdf": pdf_title,
            "note": "" if authors else "作者未能自动解析",
            "citations": {"cites": [], "cited_by": [], "src": "", "fetched": ""},
            "_sync": {"bib_updated": time.strftime("%Y-%m-%d"), "zotero_key": ""},
        }
        out_dir = papers_root / dom / pid
        out_dir.mkdir(parents=True, exist_ok=True)
        common.save_json(out_dir / "meta.json", meta)
        rows.append({
            "paper_id": pid,
            "session_code": "",
            "file": pdf.name,
            "domain": dom,
            "tags": "",
            "title_source": "pdf" if pdf_title else "filename",
            "authors_parsed": len(authors),
            "title": title,
            "title_pdf": pdf_title,
        })
    if manifest_path:
        write_manifest(rows, manifest_path)
    return rows


# ---------------------------------------------------------------------------
# 清单 CSV（供阶段 3 抽查）
# ---------------------------------------------------------------------------

def write_manifest(rows: list[dict], path: Path):
    if not rows:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = ["paper_id", "session_code", "file", "domain", "tags",
                  "title_source", "authors_parsed", "title", "title_pdf"]
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames)
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in fieldnames})


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="OFC 2026 PDF 批量元数据提取")
    p.add_argument("--new-base", default=str(common.ROOT / "new"),
                   help="new/ 根目录（内含 参考文献/）")
    p.add_argument("--papers-root", default=str(common.PAPERS_DIR),
                   help="papers 输出根目录")
    p.add_argument("--manifest", default=str(common.ROOT / "index" / "ofc_manifest.csv"),
                   help="清单 CSV 输出路径（空串不写）")
    p.add_argument("--report-json", default=str(common.ROOT / "index" / "ofc_extract_report.json"),
                   help="提取报告 JSON 输出路径")
    args = p.parse_args(argv)

    base = Path(args.new_base)
    papers_root = Path(args.papers_root)
    papers_root.mkdir(parents=True, exist_ok=True)

    t0 = time.time()
    ofc_rows = process_ofc(base, papers_root, Path(args.manifest) if args.manifest else None)
    top_rows = process_top_level(base, papers_root, None)
    elapsed = time.time() - t0

    summary = {
        "ofc_count": len(ofc_rows),
        "top_count": len(top_rows),
        "ofc_with_authors": sum(1 for r in ofc_rows if r["authors_parsed"] > 0),
        "ofc_dc_tagged": sum(1 for r in ofc_rows if "dc-network" in r["tags"]),
        "elapsed_sec": round(elapsed, 2),
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))

    if args.report_json:
        Path(args.report_json).parent.mkdir(parents=True, exist_ok=True)
        Path(args.report_json).write_text(
            json.dumps({"summary": summary, "total": len(ofc_rows) + len(top_rows)},
                       ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())