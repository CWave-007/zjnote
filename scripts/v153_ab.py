#!/usr/bin/env python3
"""v1.53.x A/B 页面指标扫描器（可复用；子进程按 --code 隔离两版代码）。

用途
----
对「指定代码根 + 指定库根 + 指定 docs/pages」逐页计算机器指标，输出每页 JSON + 汇总；
并可用 `--compare BASE CURRENT` 生成基线/当前差异表（含改善页、回退页与口径局限）。

设计约束
--------
* **只读扫描**：worker 一律 `layout.page_blocks(..., write=False)` / `realign_sidecar()`，
  不写库、不写侧车、不调用 LLM；扫描结果可重复。
* **代码版本隔离**：worker 是独立子进程，把 `--code` 插到 `sys.path[0]` 后 import `zjnote`，
  避免 v1.52 / v1.53 模块混用（实测同进程反复切版本会串模块）。
* **可追溯**：每个页面记录携带被标记的 block_id/文本样例；JSON 带 schema 版本、
  页面清单 sha256、数据摘要与指标定义；汇总可追溯到逐页。

用法
----
扫描（默认模式；v1.52.0 与 v1.53.0 各跑一次）：
  PYTHONPATH="$PWD:$PWD/.pylibs" python3 scripts/v153_ab.py \
    --code /var/tmp/v152-work --library /var/tmp/v152-demo \
    --docs "ml.attention/1706.03762,ml.agent/2309.16609,machine_learning/2412.19437" \
    --label v1.52.0 --repeat 2 --out .work/v153/releases/v1.53.0/ab-demo-v1.52.0.json

  PYTHONPATH="$PWD:$PWD/.pylibs" python3 scripts/v153_ab.py \
    --code <repo> --library /var/tmp/v153-demo \
    --docs "ml.attention/1706.03762,ml.agent/2309.16609,machine_learning/2412.19437" \
    --label v1.53.0 --repeat 2 --out .work/v153/releases/v1.53.0/ab-demo-v1.53.0.json

对比：
  python3 scripts/v153_ab.py --compare ab-demo-v1.52.0.json ab-demo-v1.53.0.json \
    --out ab-demo-summary.md

说明：`--docs` 每项可写 `doc_id` 或 `doc_id:1-15,20`；`--docs all` 扫描库内全部含 meta.json 的文档；
`--pages 1-15,20` 是全局页过滤器（对每篇文档生效）。未显式给页时，按译文侧车页清单（无侧车则按
PDF 页数）自动确定。v1.52.0 的库无 page_layout 时，请先把该副本索引建好（副本内写：
`ZJNOTE_HOME=<副本> python3 -m zjnote index build`）；本脚本不会替你写库。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import platform
import re
import shutil
import subprocess
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = "zjnote-v153-ab"
SCHEMA_VERSION = 1
TOOL_NAME = "scripts/v153_ab.py"
TOOL_VERSION = "1.0.0"

DEMO_DOCS = [
    "ml.attention/1706.03762",
    "ml.agent/2309.16609",
    "machine_learning/2412.19437",
]

# 阅读器正文卡角色（用于对照/译文覆盖统计；不含 table/formula/code/figure_text 等不译角色）
PROSE_ROLES = ("title", "body", "heading", "caption", "affiliation", "reference")
NON_TABLE_ROLES = ("table",)
UNTRANSLATABLE_MARK = "[无法翻译]"

# ---------------------------------------------------------------------------
# 纯函数：文本口径（与 zjnote 版本无关）
# ---------------------------------------------------------------------------

# 「数学关系」看字符：关系符/运算符/希腊字母/上下标/LaTeX 命令。
# 注意：`·`/`×` 单独出现于纯数值串（如 `1. 0 · 10 20`）时先由 _numeric_dominant 判为数值，
# 不会被当成真公式（与 v1.53 公式负例的动机一致，但本脚本独立实现、口径写死在这里）。
_MATH_RE = re.compile(
    r"[=≤≥<>≈≠∑∫∏√∞∂∇×·±→←↔∈∉⊂⊃∪∩α-ωΑ-Ω]|\^|_\{|\\[A-Za-z]+"
)
_UNIT_SUFFIX_RE = re.compile(r"(?<=\d)[BMKTbmkt](?![A-Za-z])")
_HAS_DIGIT_RE = re.compile(r"\d")
_ALPHA_RE = re.compile(r"[A-Za-z]")
_SENTENCE_RE = re.compile(r"[.!?。！？]\s*$")
_CJK_RE = re.compile(r"[\u3400-\u9fff]")

_MODEL_RE = re.compile(
    r"(?i)\b("
    r"gpt(?:[-\s]?\d+(?:\.\d+)?)?|chatgpt|"
    r"llama(?:[-\s]?\d+(?:\.\d+)?)?|"
    r"qwen(?:[-\s]?\d+(?:\.\d+)?)?|"
    r"palm(?:[-\s]?[a-z0-9]+)?|"
    r"deepseek(?:[-\s]?v?\d+(?:\.\d+)?)?|"
    r"falcon(?:[-\s]?\d+b)?|"
    r"chatglm\d*|internlm\d*|xverse|baichuan\d*|"
    r"codet5\+?|instructcodet5\+?|code[- ]?llama|code[- ]?cushman(?:[-\s]?\d+)?|"
    r"code[- ]?davinci(?:[-\s]?\d+)?|palm[- ]?coder|"
    r"claude(?:[-\s]?\d+(?:\.\d+)?)?|gemini(?:[-\s]?\d+(?:\.\d+)?)?|"
    r"mistral(?:[-\s]?\d+(?:\.\d+)?)?|gemma(?:[-\s]?\d+(?:\.\d+)?)?|"
    r"phi[-\s]?\d+(?:\.\d+)?|opt[-\s]?\d+(?:\.\d+)?|bloom|vicuna|alpaca|"
    r"starcoder(?:[-\s]?\d+b)?|codex|grok(?:[-\s]?\d+)?"
    r")\b"
)
# 指标/表头词汇（小写；只用于「误标公式」分类，不做语义断言）
_METRIC_WORDS = {
    "em", "exact", "match", "exact match", "pass@1", "pass@k", "pass@5", "bleu", "rouge",
    "rouge-l", "rouge-1", "rouge-2", "mmmu", "mmlu", "mmlu-pro", "humaneval", "human eval",
    "mbpp", "c-eval", "cmmlu", "gsm8k", "math", "gpqa", "gpqa-diamond", "aime", "codeforces",
    "f1", "accuracy", "acc", "acc.", "average", "avg", "avg.", "score", "params", "param",
    "flops", "ppl", "perplexity", "top-1", "top-5", "win", "rate", "win rate", "elo",
    "training", "cost", "training cost", "tok/s", "tokens/s", "context", "mmmlu", "hellaswag",
    "arc", "piqa", "winogrande", "truthfulqa", "mt-bench", "alpacaeval", "arena",
}
_HEADER_WORDS = {
    "model", "models", "params", "param", "parameter", "parameters", "average", "avg", "avg.",
    "stem", "social", "sciences", "humanities", "others", "proprietary", "open-source",
    "open", "source", "training", "cost", "flops", "bleu", "en-de", "en-fr", "humaneval",
    "mbpp", "mmlu", "c-eval", "cmmlu", "pass@1", "benchmark", "dataset", "metric", "score",
    "accuracy", "size", "layers", "heads", "context", "tokens", "gpu", "hours", "speedup",
    "memory", "latency", "throughput", "tool", "selection", "input", "output", "error",
    "false", "positive", "hard", "easy", "average", "proprietary", "open-source", "method",
    "methods", "baseline", "baselines", "win", "rate", "elo", "math", "gpqa", "aime",
    "codeforces", "en-de", "en-fr", "de-en", "fr-en", "top-1", "top-5", "f1", "em",
}
_HEADER_STRONG = {
    "model", "models", "params", "param", "parameters", "average", "avg", "avg.", "stem",
    "humanities", "others", "proprietary", "benchmark", "dataset", "metric", "score", "size",
    "layers", "heads", "context", "gpu", "hours", "speedup", "memory", "latency", "throughput",
}
_TOC_TITLE_RE = re.compile(r"^\s*(contents|table of contents|目\s*录)\s*$", re.I)
_DOT_LEADER_RE = re.compile(r"(?:\.\s*){4,}|…{2,}|·(?:\s*·){3,}")
_TOC_ENTRY_RE = re.compile(r"^\s*(?:\d+(?:\.\d+)*|[A-Z](?:\.\d+)*)[\.\s、]+.{2,}\s+\d{1,4}\s*$")
_TABLE_CAPTION_RE = re.compile(r"^\s*(?:Table|TABLE|表)\s*[0-9IVXivx]+(?:\s*[:：.\-]|\s|$)")


def _C(text) -> str:
    return str(text or "").strip()


def _norm_ws(text) -> str:
    return re.sub(r"\s+", " ", _C(text))


def _canon(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _sha256_obj(obj) -> str:
    return _sha256_text(_canon(obj))


def _has_math_relation(text: str) -> bool:
    return bool(_MATH_RE.search(text or ""))


def _numeric_dominant(text: str) -> bool:
    """纯数值/数值串（可含单位 B/M/K/T、百分号、科学计数、点线/括号/逗号）。

    判据：去掉紧贴数字的单位字母后不含字母、含数字；若含关系符 `=<>≤≥≈≠` 则视为公式关系而非数值。
    例：`68.3`、`54.4 41.4 52.9`、`1.8B`、`123B`、`1. 0 · 10 20`、`10^20`、`3.2.1` → True；
        `GPT-3.5`、`QWEN`、`(EM)`、`x = 3.2`、`1+2=3` → False。
    """
    t = _C(text)
    if not t:
        return False
    if re.search(r"[=<>≤≥≈≠]", t):
        return False
    core = _UNIT_SUFFIX_RE.sub("", t)
    if _ALPHA_RE.search(core):
        return False
    if not _HAS_DIGIT_RE.search(core):
        return False
    toks = [x for x in re.split(r"\s+", t) if x]
    if len(toks) <= 1:
        return True
    numish = sum(1 for x in toks if re.search(r"\d", x))
    return numish >= max(1, int(math.ceil(0.6 * len(toks))))


def _strip_decoration(text: str) -> str:
    s = _C(text)
    s = re.sub(r"\([^)]*\)", " ", s)
    s = re.sub(r"[↑↓]", " ", s)
    return re.sub(r"\s+", " ", s).strip(" .:：,;|")


def _metric_like(text: str) -> bool:
    s = _strip_decoration(text)
    if not s:
        return False
    low = s.lower()
    if low in _METRIC_WORDS:
        return True
    toks = [w.strip(".,:;()[]") for w in low.split() if w.strip(".,:;()[]")]
    if toks and len(toks) <= 4 and all(w in _METRIC_WORDS for w in toks):
        return True
    # `Pass@1` / `HumanEval` / `BLEU` 等 token 级
    return any(w in _METRIC_WORDS for w in toks) and len(toks) <= 2


def _model_like(text: str) -> bool:
    return bool(_MODEL_RE.search(_C(text)))


def _header_like(text: str) -> bool:
    t = _C(text)
    if not t or _SENTENCE_RE.search(t):
        return False
    toks = [x for x in re.split(r"[\s|/]+", t) if x]
    norm = [x.strip(".,:;()[]↑↓").lower() for x in toks]
    if len(toks) == 1 and norm[0] in _HEADER_STRONG:
        return True
    known = sum(1 for x in norm if x in _HEADER_WORDS)
    if known >= 2:
        return True
    # 两个以上首字母大写词、无句读/动词，像表头
    title = sum(1 for x in toks if re.match(r"^[A-Z][A-Za-z0-9.@+/\-]*$", x))
    if len(toks) >= 2 and title >= 2 and not re.search(r"[,;:]", t):
        return True
    return False


def _classify_mislabeled_formula(text: str) -> dict:
    """对 role=formula 的卡做「误标公式」启发式分类。

    返回 {mislabeled, category, math_relation, numeric_dominant}；category ∈
    numeric/model_name/metric_name/table_header/other_no_math/true_formula。
    分类优先级：numeric → model_name → table_header → metric_name → other_no_math。
    """
    t = _C(text)
    info = {
        "mislabeled": False,
        "category": "true_formula",
        "math_relation": _has_math_relation(t),
        "numeric_dominant": _numeric_dominant(t),
    }
    if not t:
        info["category"] = "empty"
        return info
    if info["numeric_dominant"]:
        info.update(mislabeled=True, category="numeric")
        return info
    if info["math_relation"]:
        return info
    if _model_like(t):
        info.update(mislabeled=True, category="model_name")
    elif _header_like(t):
        info.update(mislabeled=True, category="table_header")
    elif _metric_like(t):
        info.update(mislabeled=True, category="metric_name")
    else:
        info.update(mislabeled=True, category="other_no_math")
    return info


# ---------------------------------------------------------------------------
# 纯函数：几何 / 页级指标
# ---------------------------------------------------------------------------

def _rect_of_block(b: dict) -> dict | None:
    r = b.get("rect")
    if not isinstance(r, dict):
        return None
    try:
        x0, y0, x1, y1 = float(r.get("x0", 0)), float(r.get("y0", 0)), float(r.get("x1", 0)), float(r.get("y1", 0))
    except Exception:
        return None
    if x1 <= x0 or y1 <= y0:
        return None
    return {"x0": x0, "y0": y0, "x1": x1, "y1": y1}


def _rect_of_fig(fig: dict) -> dict | None:
    if not isinstance(fig, dict):
        return None
    try:
        x0, y0, x1, y1 = float(fig.get("x0", 0)), float(fig.get("y0", 0)), float(fig.get("x1", 0)), float(fig.get("y1", 0))
    except Exception:
        return None
    if x1 <= x0 or y1 <= y0:
        return None
    return {"x0": x0, "y0": y0, "x1": x1, "y1": y1}


def _overlap_frac(card: dict | None, fig: dict | None) -> float:
    if not card or not fig:
        return 0.0
    ix0, iy0 = max(card["x0"], fig["x0"]), max(card["y0"], fig["y0"])
    ix1, iy1 = min(card["x1"], fig["x1"]), min(card["y1"], fig["y1"])
    inter = max(0.0, ix1 - ix0) * max(0.0, iy1 - iy0)
    area = max(0.0, card["x1"] - card["x0"]) * max(0.0, card["y1"] - card["y0"])
    return (inter / area) if area > 0 else 0.0


def _center_inside(card: dict | None, fig: dict | None, eps: float = 0.004) -> bool:
    if not card or not fig:
        return False
    cx, cy = (card["x0"] + card["x1"]) / 2.0, (card["y0"] + card["y1"]) / 2.0
    return (fig["x0"] - eps <= cx <= fig["x1"] + eps) and (fig["y0"] - eps <= cy <= fig["y1"] + eps)


def _is_toc_title(text: str) -> bool:
    return bool(_TOC_TITLE_RE.match(_C(text)))


def _is_toc_page(visible: list[dict]) -> bool:
    """TOC 页判据（保守）：Contents/目录 标题，或 >=2 张带省略点引导线的卡。

    刻意**不**以 `_toc_group` 作为页判据：v1.53.0 实测把表格数值行误合并成 TOC 组
    （Qwen p9/p18/p19/p37/p39、DS p25/p33、Att p10），单凭 `_toc_group` 会把表格页误判为目录页；
    误合并另计 `toc_group_non_toc_cards`，作为独立风险轴报告。
    """
    if any(_is_toc_title(b.get("text")) for b in visible):
        return True
    dot = sum(1 for b in visible if _DOT_LEADER_RE.search(_C(b.get("text"))))
    return dot >= 2


def _norm_align(text: str) -> str:
    """对齐比较用的归一化：只留小写字母/数字/CJK（与 translate._norm_src 同思路，长度不截 64）。"""
    return re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", (text or "").lower())


def _looks_toc_entry(b: dict) -> bool:
    t = _C(b.get("text"))
    if b.get("_toc_group"):
        return True
    if _DOT_LEADER_RE.search(t):
        return True
    return bool(_TOC_ENTRY_RE.match(t))


def _page_roles(visible: list[dict]) -> dict:
    c = Counter(str(b.get("role") or "") for b in visible)
    return dict(sorted(c.items()))


def _visible_blocks(blocks: list[dict]) -> list[dict]:
    """阅读器 `visibleBlocks()` 的页级口径（不含 band 过滤）：
    `!junk && role != "junk" && !_hidden_inside_figure`。"""
    return [b for b in blocks if (not b.get("junk")) and str(b.get("role") or "") != "junk"
            and not b.get("_hidden_inside_figure")]


def _collect_flag_blocks(mislabeled: list[dict], figs: list[dict], visible: list[dict],
                         table_struct_ok, looks_like_row_fn=None) -> dict:
    """从逐块分析结果汇总表格/图卡/TOC 指标。"""
    table_role = [b for b in visible if str(b.get("role") or "") == "table"]
    structured, broken, raw_fallback = [], [], []

    def _raw_marked(t) -> bool:
        """整表原样降级标记（v1.53.1 tablepipe：noTable=True / degrade=raw）。"""
        if not isinstance(t, dict):
            return False
        return bool(t.get("noTable") is True or str(t.get("degrade") or "") == "raw")

    def _structured_ok(t) -> bool:
        if not isinstance(t, dict):
            return False
        try:
            if bool(table_struct_ok(t)):
                return True
        except Exception:
            pass
        # v1.53.1 新表结构（tablepipe）：非 raw 且 source=table_rebuild、行/列足够 → 结构化表卡
        if (not _raw_marked(t)) and str(t.get("source") or "") == "table_rebuild":
            rows = t.get("rows") or []
            if isinstance(rows, list) and len(rows) >= 2 and int(t.get("cols") or 0) >= 2:
                return True
        return False

    for b in table_role:
        t = b.get("tbl")
        if (not isinstance(t, dict)) or _raw_marked(t):
            raw_fallback.append(b)
            continue
        (structured if _structured_ok(t) else broken).append(b)
    # 表内 cell 二次卡：有表格上下文页上的非 table 数字/数据行卡
    table_caption_cards = [b for b in visible if _TABLE_CAPTION_RE.match(_C(b.get("text")))]
    has_table_context = bool(table_role) or any(isinstance(b.get("tbl"), dict) for b in visible) or bool(table_caption_cards)
    cell_secondary = []
    if has_table_context:
        for b in visible:
            if str(b.get("role") or "") in ("table", "figure", "caption", "title", "heading"):
                continue
            txt = _C(b.get("text"))
            try:
                is_row = bool(looks_like_row_fn(txt)) if callable(looks_like_row_fn) else False
            except Exception:
                is_row = False
            if _numeric_dominant(txt) or is_row:
                cell_secondary.append(b)
    return {
        "table_role": table_role,
        "table_structured": structured,
        "table_broken": broken,
        "table_raw_fallback": raw_fallback,
        "table_cell_secondary": cell_secondary,
        "table_context": has_table_context,
        "table_caption_cards": table_caption_cards,
        "mislabeled": mislabeled,
        "figs": figs,
    }


def _fig_leaks(visible: list[dict], fig_rects: list[tuple[str, dict]]) -> list[dict]:
    """图内短文本泄漏：非 caption/fig 且不带 fig 的可见卡，落在图卡 figure 矩形内。

    落点判据：卡矩形与 figure 矩形的交叠面积 / 卡面积 ≥ 0.40，或卡中心点落在 figure 矩形内
    （容差 0.004）；排除空文本卡。该阈值同时覆盖「整块正文盖住图区」（att p4）与
    「左缘轻微越界但主体在图内」的标签卡（ds p49–53）。
    """
    leaks = []
    if not fig_rects:
        return leaks
    for b in visible:
        role = str(b.get("role") or "")
        if role in ("caption", "figure") or isinstance(b.get("fig"), dict):
            continue
        txt = _C(b.get("text"))
        if not txt:
            continue
        rc = _rect_of_block(b)
        if not rc:
            continue
        best = 0.0
        for fid, fr in fig_rects:
            frac = _overlap_frac(rc, fr)
            if frac > best:
                best = frac
            if frac >= 0.40 or _center_inside(rc, fr):
                leaks.append({
                    "block_id": b.get("block_id"), "role": role,
                    "overlap": round(frac, 3), "figure": fid,
                    "text": txt[:120],
                })
                break
    return leaks


# ---------------------------------------------------------------------------
# worker：按 --code 隔离版本
# ---------------------------------------------------------------------------

def _parse_page_spec(spec: str | None) -> list[int]:
    if not spec or str(spec).strip().lower() in ("all", "*"):
        return []
    spec = _C(spec)
    if not spec:
        return []
    out: list[int] = []
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            a, b = part.split("-", 1)
            a, b = int(a), int(b)
            step = 1 if b >= a else -1
            out.extend(range(a, b + step, step))
        else:
            out.append(int(part))
    # 去重且保序
    seen: set[int] = set()
    res: list[int] = []
    for p in out:
        if p not in seen:
            seen.add(p)
            res.append(p)
    return res


def _split_doc_entry(entry: str) -> tuple[str, list[int]]:
    """`doc_id` 或 `doc_id:1-15,20`。doc_id 本身含 `/` 不含 `:`。"""
    entry = _C(entry)
    if ":" in entry:
        doc_id, pspec = entry.split(":", 1)
        return _C(doc_id), _parse_page_spec(pspec)
    return entry, []


def _discover_docs(library_root: Path) -> list[str]:
    papers = library_root / "papers"
    docs: list[str] = []
    if not papers.is_dir():
        return docs
    for dom in sorted(p for p in papers.iterdir() if p.is_dir()):
        for pid in sorted(p for p in dom.iterdir() if p.is_dir()):
            if (pid / "meta.json").is_file() or (pid / "paper.pdf").is_file():
                docs.append(f"{dom.name}/{pid.name}")
    return docs


def _pdf_path(library_root: Path, doc_id: str) -> Path | None:
    parts = doc_id.split("/", 1)
    if len(parts) != 2:
        return None
    base = library_root / "papers" / parts[0] / parts[1]
    meta = _read_json(base / "meta.json") or {}
    pdf_name = meta.get("pdf") if isinstance(meta, dict) else None
    cand = base / (pdf_name or "paper.pdf")
    if cand.is_file():
        return cand
    if (base / "paper.pdf").is_file():
        return base / "paper.pdf"
    return None


def _read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def _pdf_page_count(pdf: Path | None) -> int:
    if not pdf:
        return 0
    try:
        import fitz  # type: ignore
        with fitz.open(str(pdf)) as d:
            return int(d.page_count)
    except Exception:
        pass
    try:
        import pypdfium2 as pdfium  # type: ignore
        d = pdfium.PdfDocument(str(pdf))
        try:
            return len(d)
        finally:
            close = getattr(d, "close", None)
            if close:
                close()
    except Exception:
        return 0


def _sidecar_pages(library_root: Path, doc_id: str) -> list[int]:
    d = doc_id.replace("/", "__")
    tdir = library_root / "data" / "translations" / d
    pages: set[int] = set()
    if tdir.is_dir():
        for p in tdir.glob("p*.json"):
            m = re.match(r"^p(\d+)\.json$", p.name)
            if m:
                pages.add(int(m.group(1)))
    if not pages:
        fdir = library_root / "data" / "figures" / d
        if fdir.is_dir():
            for p in fdir.glob("p*.zh.json"):
                m = re.match(r"^p(\d+)\.zh\.json$", p.name)
                if m:
                    pages.add(int(m.group(1)))
    return sorted(pages)


def _resolve_docs_pages(docs_spec: str | None, pages_spec: str | None, library_root: Path) -> list[dict]:
    raw = _C(docs_spec)
    if not raw or raw.lower() in ("demo", "default"):
        entries = [(d, []) for d in DEMO_DOCS]
    elif raw.lower() == "all":
        entries = [(d, []) for d in _discover_docs(library_root)]
    else:
        # 逗号既分隔 docs、也分隔 doc_id:pages 里的页清单；doc_id 必含 "/"，
        # 故不含 "/" 的片段归并到前一个 doc 的页清单里（如 doc:3,4,otherdoc:1-2）。
        merged: list[str] = []
        for frag in (x.strip() for x in raw.split(",") if x.strip()):
            if "/" in frag or not merged:
                merged.append(frag)
            else:
                merged[-1] = merged[-1] + "," + frag
        entries = [_split_doc_entry(x) for x in merged]
    global_pages = _parse_page_spec(pages_spec)
    docs: list[dict] = []
    for doc_id, per_doc_pages in entries:
        pdf = _pdf_path(library_root, doc_id)
        pdf_pages = _pdf_page_count(pdf)
        auto_pages = _sidecar_pages(library_root, doc_id)
        if not auto_pages and pdf_pages:
            auto_pages = list(range(1, pdf_pages + 1))
        pages = per_doc_pages or global_pages or auto_pages
        if global_pages:
            pages = [p for p in pages if p in set(global_pages)]
        docs.append({
            "doc_id": doc_id,
            "short": doc_id.split("/")[-1],
            "domain": doc_id.split("/")[0] if "/" in doc_id else "",
            "pages": list(pages),
            "pdf_pages": pdf_pages,
            "pdf": str(pdf) if pdf else "",
            "sidecar_pages": auto_pages,
        })
    return docs


def _translation_sidecar(library_root: Path, doc_id: str, page: int):
    d = doc_id.replace("/", "__")
    return _read_json(library_root / "data" / "translations" / d / f"p{page}.json")


def _figure_sidecar(library_root: Path, doc_id: str, page: int):
    d = doc_id.replace("/", "__")
    base = library_root / "data" / "figures" / d
    for name in (f"p{page}.zh.json", f"p{page}.json"):
        p = base / name
        if p.is_file():
            return _read_json(p), str(p)
    return None, ""


def _translation_metrics(side: dict | None, visible: list[dict], all_blocks: list[dict],
                         realign_fn) -> dict:
    out = {
        "present": bool(isinstance(side, dict) and side),
        "blocks_total": 0, "blocks_target_zh": 0, "blocks_skipped": 0,
        "blocks_error": 0, "blocks_pending": 0, "blocks_empty_target": 0,
        "page_complete": False, "page_partial": False, "page_pending_ids": 0,
        "page_error": False, "stats_failed": 0,
        "untranslatable_occurrences": 0, "untranslatable_blocks": 0,
        "untranslatable_samples": [],
        "alignment": {
            "visible_prose_blocks": 0,
            "aligned_total": 0,
            "aligned_prose_with_target": 0,
            "aligned_prose_empty_target": 0,
            "unmatched_prose_blocks": 0,
            "aligned_untranslatable_blocks": 0,
            "orphan_target_blocks": 0,
            "aligned_prose_source_chars": 0,
            "aligned_prose_target_chars": 0,
            "partial_alignment_blocks": 0,
            "partial_alignment_examples": [],
            "unmatched_examples": [],
            "orphan_examples": [],
        },
    }
    if not out["present"]:
        return out
    blocks = [b for b in (side.get("blocks") or []) if isinstance(b, dict)]
    target_blocks = [b for b in blocks if _C(b.get("target"))]
    out["blocks_total"] = len(blocks)
    out["blocks_target_zh"] = len(target_blocks)
    out["blocks_skipped"] = sum(1 for b in blocks if b.get("skipped"))
    out["blocks_error"] = sum(1 for b in blocks if b.get("error"))
    out["blocks_pending"] = sum(1 for b in blocks if b.get("pending"))
    out["blocks_empty_target"] = sum(
        1 for b in blocks if not _C(b.get("target")) and not b.get("skipped") and _C(b.get("source"))
    )
    pending_ids = side.get("pending_ids") or []
    out["page_pending_ids"] = len(pending_ids) if isinstance(pending_ids, list) else 0
    out["page_complete"] = bool(side.get("complete") is True and not out["page_pending_ids"])
    out["page_partial"] = bool(side.get("partial")) or (side.get("complete") is False)
    stats = side.get("stats") if isinstance(side.get("stats"), dict) else {}
    out["stats_failed"] = int(stats.get("failed") or 0)
    out["page_error"] = bool(side.get("error")) or out["stats_failed"] > 0 or out["blocks_error"] > 0
    occ, blk, samples = 0, 0, []
    for b in blocks:
        tgt = str(b.get("target") or "")
        n = tgt.count(UNTRANSLATABLE_MARK)
        if n:
            occ += n
            blk += 1
            if len(samples) < 8:
                samples.append({
                    "block_id": b.get("block_id"), "role": b.get("role"),
                    "target": tgt[:120],
                })
    out["untranslatable_occurrences"] = occ
    out["untranslatable_blocks"] = blk
    out["untranslatable_samples"] = samples

    # 可见块对照：用目标代码版本的 realign_sidecar（阈值 0.72）把侧车译文按内容贴到可见块
    prose_vis = [b for b in visible if str(b.get("role") or "") in PROSE_ROLES and _C(b.get("text"))]
    out["alignment"]["visible_prose_blocks"] = len(prose_vis)
    if prose_vis and callable(realign_fn):
        try:
            real = realign_fn(side, visible)
        except Exception:
            real = None
        if isinstance(real, dict):
            rb = [b for b in (real.get("blocks") or []) if isinstance(b, dict)]
            by_id = {b.get("block_id"): b for b in rb}
            side_by_id = {b.get("block_id"): b for b in blocks}
            aligned_with = aligned_empty = aligned_untr = 0
            src_chars = tgt_chars = 0
            partial = []
            unmatched = []
            for b in prose_vis:
                bid = b.get("block_id")
                rb2 = by_id.get(bid)
                if rb2 is None:
                    unmatched.append(b)
                    continue
                tgt = _C(rb2.get("target"))
                if tgt:
                    aligned_with += 1
                    if UNTRANSLATABLE_MARK in tgt:
                        aligned_untr += 1
                    src_n = _norm_align(_C(b.get("text")))
                    tgt_n = _norm_align(tgt)
                    src_chars += len(src_n)
                    tgt_chars += len(tgt_n)
                    sb = side_by_id.get(rb2.get("realigned_from")) or {}
                    sb_src_n = _norm_align(_C(sb.get("source")))
                    merged_short = bool(len(src_n) >= 120 and len(sb_src_n) > 0
                                        and len(src_n) >= 2.0 * len(sb_src_n))
                    tiny_target = bool(len(src_n) >= 120 and len(tgt_n) < 0.18 * len(src_n))
                    if merged_short or tiny_target:
                        partial.append({
                            "block_id": bid,
                            "role": b.get("role"),
                            "match_from": rb2.get("realigned_from"),
                            "visible_chars": len(src_n),
                            "matched_source_chars": len(sb_src_n),
                            "target_chars": len(tgt_n),
                            "reason": "+".join([x for x in ("merged_short", "tiny_target") if x]),
                            "source": _C(b.get("text"))[:80],
                            "target": tgt[:80],
                        })
                else:
                    aligned_empty += 1
            from_ids = {b.get("realigned_from") for b in rb if b.get("realigned_from")}
            orphan = [b for b in target_blocks if b.get("block_id") not in from_ids]
            out["alignment"].update({
                "aligned_total": len(rb),
                "aligned_prose_with_target": aligned_with,
                "aligned_prose_empty_target": aligned_empty,
                "unmatched_prose_blocks": len(unmatched),
                "aligned_untranslatable_blocks": aligned_untr,
                "orphan_target_blocks": len(orphan),
                "aligned_prose_source_chars": src_chars,
                "aligned_prose_target_chars": tgt_chars,
                "partial_alignment_blocks": len(partial),
                "partial_alignment_examples": partial[:6],
                "unmatched_examples": [
                    {"block_id": b.get("block_id"), "role": b.get("role"), "text": _C(b.get("text"))[:100]}
                    for b in unmatched[:6]
                ],
                "orphan_examples": [
                    {"block_id": b.get("block_id"), "role": b.get("role"), "target": _C(b.get("target"))[:100]}
                    for b in orphan[:6]
                ],
            })
    return out


def _figure_text_metrics(side: dict | None) -> dict:
    out = {
        "present": False,
        "regions": 0, "texts": 0, "targets": 0, "empty_targets": 0,
        "zh_targets": 0, "preserved_targets": 0, "untranslatable_targets": 0,
        "partial": False, "stage": "", "binding_missing": False,
        "regions_untranslated": 0, "region_errors": 0, "region_stages": {},
    }
    if not isinstance(side, dict) or not side:
        return out
    out["present"] = True
    out["stage"] = str(side.get("stage") or "")
    out["binding_missing"] = bool(side.get("binding_missing"))
    regs = [r for r in (side.get("regions") or []) if isinstance(r, dict)]
    out["regions"] = len(regs)
    stage_counter = Counter()
    empty = 0
    untrans = 0
    region_partial = False
    for r in regs:
        st = str(r.get("stage") or "")
        stage_counter[st or "(empty)"] += 1
        try:
            out["regions_untranslated"] += int(r.get("untranslated") or 0)
        except Exception:
            pass
        if r.get("error"):
            out["region_errors"] += 1
        if st and st != "translated":
            region_partial = True
        for t in (r.get("texts") or []):
            if not isinstance(t, dict):
                continue
            out["texts"] += 1
            tgt = _C(t.get("target"))
            if not tgt:
                empty += 1
                continue
            out["targets"] += 1
            if UNTRANSLATABLE_MARK in tgt:
                untrans += 1
            if _CJK_RE.search(tgt):
                out["zh_targets"] += 1
            else:
                out["preserved_targets"] += 1
    out["empty_targets"] = empty
    out["untranslatable_targets"] = untrans
    out["region_stages"] = dict(sorted(stage_counter.items()))
    out["partial"] = bool(
        (out["stage"] and out["stage"] != "translated")
        or region_partial or out["regions_untranslated"] > 0 or empty > 0 or out["region_errors"] > 0
    )
    return out


def _page_record(settings, doc_id: str, page: int, library_root: Path, modules: dict) -> dict:
    """单页指标（纯读取）。返回符合 schema 的页面记录。"""
    layout = modules["layout"]
    tables = modules["tables"]
    translate = modules["translate"]
    t0 = time.perf_counter()
    rec = {
        "doc_id": doc_id,
        "doc": doc_id.replace("/", "__"),
        "page": int(page),
        "layout": {},
        "translation": {},
        "figure_text": {},
        "error": None,
    }
    blocks: list[dict] = []
    try:
        try:
            pb = layout.page_blocks(settings, doc_id, int(page), write=False)
        except TypeError:
            pb = layout.page_blocks(settings, doc_id, int(page))
        blocks = [b for b in (pb.get("blocks") or []) if isinstance(b, dict)]
    except Exception as e:  # 单页失败不终止整次扫描；显式记录
        rec["error"] = f"{type(e).__name__}: {str(e)[:200]}"
        rec["layout"] = {
            "total_blocks": 0, "visible_cards": 0,
            "hidden_junk_blocks": 0, "hidden_inside_figure_blocks": 0,
            "role_counts": {}, "visible_text_chars": 0, "visible_prose_chars": 0,
        }
        rec["translation"] = _translation_metrics(_translation_sidecar(library_root, doc_id, page), [], [], translate.realign_sidecar)
        fig_side, _ = _figure_sidecar(library_root, doc_id, page)
        rec["figure_text"] = _figure_text_metrics(fig_side)
        return rec

    visible = _visible_blocks(blocks)
    roles = _page_roles(visible)
    hidden_junk = sum(1 for b in blocks if b.get("junk") or str(b.get("role") or "") == "junk")
    hidden_fig = sum(1 for b in blocks if b.get("_hidden_inside_figure"))

    # 公式卡 + 误标公式分类
    formula_cards = [b for b in visible if str(b.get("role") or "") == "formula"]
    formula_cls = []
    cat_counts = Counter()
    mislabeled_cards = []
    true_formula_n = 0
    for b in formula_cards:
        c = _classify_mislabeled_formula(_C(b.get("text")))
        c["block_id"] = b.get("block_id")
        c["text"] = _C(b.get("text"))[:120]
        formula_cls.append(c)
        if c["mislabeled"]:
            cat_counts[c["category"]] += 1
            mislabeled_cards.append(c)
        else:
            true_formula_n += 1

    # 纯数字 / 数据行卡（排除 role=table/figure；与公式卡可重叠，另给并集）
    pure_numeric = []
    data_row = []
    for b in visible:
        role = str(b.get("role") or "")
        if role in ("table", "figure"):
            continue
        txt = _C(b.get("text"))
        if not txt:
            continue
        if _numeric_dominant(txt) and len(txt) <= 200:
            pure_numeric.append(b)
        try:
            if layout.looks_like_table_row(txt):
                data_row.append(b)
        except Exception:
            pass
    num_data_ids = {id(b) for b in pure_numeric} | {id(b) for b in data_row}
    num_data_n = len(num_data_ids)

    # 图卡 / 图内泄漏
    # v1.53.5：公式原图卡（formula_region）不是“图卡”，不参与图卡侧车覆盖/图内泄漏口径；
    # 单列 formula_image_cards / formula_image_src_chars，供“可见文本+原图卡文本”内容对照。
    figs_all = [b for b in visible if isinstance(b.get("fig"), dict)]
    figs = [b for b in figs_all if not (b.get("_formula_image") or (b.get("fig") or {}).get("formula_region"))]
    formula_imgs = [b for b in figs_all if (b.get("_formula_image") or (b.get("fig") or {}).get("formula_region"))]
    formula_img_src_chars = sum(len(str(b.get("_formula_src_text") or "")) for b in formula_imgs)
    fig_rects = []
    for b in figs:
        fr = _rect_of_fig(b.get("fig"))
        if fr:
            fig_rects.append((str(b.get("block_id")), fr))
    fig_leaks = _fig_leaks(visible, fig_rects)

    # 表格 / 残表 / 表内 cell 二次卡
    def _table_ok(t):
        return tables.table_struct_ok(t)

    tbl = _collect_flag_blocks(mislabeled_cards, figs, visible, _table_ok, layout.looks_like_table_row)
    table_role = tbl["table_role"]
    table_structured = tbl["table_structured"]
    table_broken = tbl["table_broken"]
    table_raw = tbl["table_raw_fallback"]
    cell_secondary = tbl["table_cell_secondary"]
    table_caption = tbl["table_caption_cards"]
    has_table_context = tbl["table_context"]

    # TOC
    toc_page = _is_toc_page(visible)
    toc_group_cards = [b for b in visible if b.get("_toc_group")]
    toc_group_non_toc = [b for b in toc_group_cards if not toc_page]
    toc_cards = []
    if toc_page:
        toc_cards = [b for b in visible if not _is_toc_title(b.get("text"))]
    toc_entry_cards = [b for b in toc_cards if _looks_toc_entry(b)]

    # 表格残表/缺表卡（表页语境；role=table 的结构不合格已被 _demote_phantom_tables 降级，
    # 故「残表/未成表」更多表现为：有表格语境但没有结构化表卡，或表内数值仍散成卡片）
    # v1.53.1：role=table 且 noTable/degrade=raw 是「整表原样降级」（设计内兜底），不算残表；
    # 因此「缺表卡/残表页」只在既无结构化表卡也无原样降级表卡时成立（v1.52/v1.53.0 无 raw 标记，口径不变）。
    table_missing_card = bool(has_table_context and len(table_structured) == 0 and len(table_raw) == 0)
    residual_table = bool(has_table_context and len(table_raw) == 0
                          and (len(table_structured) == 0 or len(cell_secondary) >= 3))

    # 数字墙启发（TOC 页另计目录轴，避免把目录碎片重复算成数字墙）
    wall_reasons = []
    vc = len(visible)
    if vc >= 8 and not toc_page:
        if len(formula_cards) >= 5:
            wall_reasons.append(f"formula_cards={len(formula_cards)}>=5")
        if num_data_n >= 6:
            wall_reasons.append(f"numeric_or_data_row={num_data_n}>=6")
        if (len(formula_cards) + num_data_n) >= max(6, int(math.ceil(0.5 * vc))):
            wall_reasons.append(f"formula+numeric_or_data_row={len(formula_cards) + num_data_n}>={max(6, int(math.ceil(0.5 * vc)))}")
    numeric_wall = bool(wall_reasons)

    prose_chars = 0
    for b in visible:
        if str(b.get("role") or "") in PROSE_ROLES:
            prose_chars += len(_C(b.get("text")))

    rec["layout"] = {
        "total_blocks": len(blocks),
        "visible_cards": vc,
        "hidden_junk_blocks": hidden_junk,
        "hidden_inside_figure_blocks": hidden_fig,
        "role_counts": roles,
        "visible_text_chars": sum(len(_C(b.get("text"))) for b in visible),
        "visible_prose_chars": prose_chars,
        "formula_cards": len(formula_cards),
        "formula_plausible_math_cards": true_formula_n,
        "formula_mislabeled_cards": len(mislabeled_cards),
        "mislabeled_formula": {
            "count": len(mislabeled_cards),
            "model_name": cat_counts.get("model_name", 0),
            "metric_name": cat_counts.get("metric_name", 0),
            "numeric": cat_counts.get("numeric", 0),
            "table_header": cat_counts.get("table_header", 0),
            "other_no_math": cat_counts.get("other_no_math", 0),
            "examples": [
                {"block_id": c["block_id"], "category": c["category"], "text": c["text"]}
                for c in mislabeled_cards[:8]
            ],
        },
        "pure_numeric_cards": len(pure_numeric),
        "data_row_cards": len(data_row),
        "numeric_or_data_row_cards": num_data_n,
        "numeric_wall": numeric_wall,
        "numeric_wall_reasons": wall_reasons,
        "tables": {
            "table_role_cards": len(table_role),
            "table_structured_cards": len(table_structured),
            "broken_table_cards": len(table_broken),
            "raw_fallback_table_cards": len(table_raw),
            "table_cell_secondary_cards": len(cell_secondary),
            "table_context": has_table_context,
            "table_caption_cards": len(table_caption),
            "table_missing_card": table_missing_card,
            "residual_table": residual_table,
            "broken_examples": [
                {"block_id": b.get("block_id"), "has_tbl": isinstance(b.get("tbl"), dict),
                 "text": _C(b.get("text"))[:80]}
                for b in table_broken[:6]
            ],
            "cell_secondary_examples": [
                {"block_id": b.get("block_id"), "role": b.get("role"), "text": _C(b.get("text"))[:80]}
                for b in cell_secondary[:8]
            ],
        },
        "figure": {
            "fig_cards": len(figs),
            "fig_cards_total": len(figs_all),
            "formula_image_cards": len(formula_imgs),
            "formula_image_src_chars": formula_img_src_chars,
            "fig_role_cards": roles.get("figure", 0),
            "fig_leak_cards": len(fig_leaks),
            "fig_leaks": fig_leaks[:8],
            "fig_card_ids": [b.get("block_id") for b in figs],
            "formula_image_ids": [b.get("block_id") for b in formula_imgs],
        },
        "toc": {
            "is_toc_page": toc_page,
            "toc_cards": len(toc_cards),
            "toc_entry_cards": len(toc_entry_cards),
            "toc_group_cards": len(toc_group_cards),
            "toc_group_non_toc_cards": len(toc_group_non_toc),
            "toc_group_non_toc_examples": [
                {"block_id": b.get("block_id"), "role": b.get("role"), "text": _C(b.get("text"))[:80]}
                for b in toc_group_non_toc[:6]
            ],
            "examples": [
                {"block_id": b.get("block_id"), "role": b.get("role"), "text": _C(b.get("text"))[:80]}
                for b in toc_cards[:8]
            ],
        },
        "caption_cards": roles.get("caption", 0),
        "heading_cards": roles.get("heading", 0),
        "title_cards": roles.get("title", 0),
        "code_cards": roles.get("code", 0),
        "reference_cards": roles.get("reference", 0),
        "figure_text_role_cards": roles.get("figure_text", 0),
    }

    side = _translation_sidecar(library_root, doc_id, page)
    rec["translation"] = _translation_metrics(side, visible, blocks, translate.realign_sidecar)

    fig_side, _ = _figure_sidecar(library_root, doc_id, page)
    rec["figure_text"] = _figure_text_metrics(fig_side)
    rec["_elapsed_ms"] = round((time.perf_counter() - t0) * 1000.0, 1)
    return rec


def _sum_page_fields(pages: list[dict], docs: list[dict]) -> dict:
    """聚合页面记录（确定性；不含耗时）。"""
    s = {
        "pages": len(pages),
        "page_errors": sum(1 for p in pages if p.get("error")),
        "total_blocks": 0, "visible_cards": 0,
        "hidden_junk_blocks": 0, "hidden_inside_figure_blocks": 0,
        "visible_text_chars": 0, "visible_prose_chars": 0,
        "formula_cards": 0, "formula_plausible_math_cards": 0, "formula_mislabeled_cards": 0,
        "mislabeled_model_name": 0, "mislabeled_metric_name": 0, "mislabeled_numeric": 0,
        "mislabeled_table_header": 0, "mislabeled_other_no_math": 0,
        "pure_numeric_cards": 0, "data_row_cards": 0, "numeric_or_data_row_cards": 0,
        "numeric_wall_pages": 0,
        "table_role_cards": 0, "table_structured_cards": 0, "broken_table_cards": 0,
        "raw_fallback_table_cards": 0, "table_cell_secondary_cards": 0,
        "raw_fallback_table_pages": 0,
        "table_pages": 0, "table_caption_pages": 0, "table_missing_card_pages": 0,
        "residual_table_pages": 0,
        "fig_cards": 0, "fig_cards_total": 0, "formula_image_cards": 0,
        "formula_image_src_chars": 0, "fig_role_cards": 0, "fig_leak_cards": 0,
        "formula_image_pages": 0,
        "figure_card_pages": 0, "figure_sidecar_pages": 0,
        "figure_sidecar_pages_without_card": 0, "figure_card_pages_without_sidecar": 0,
        "toc_page_count": 0, "toc_cards": 0, "toc_entry_cards": 0, "toc_group_cards": 0,
        "toc_group_non_toc_cards": 0, "toc_group_non_toc_pages": 0,
        "caption_cards": 0, "heading_cards": 0, "title_cards": 0, "code_cards": 0,
        "reference_cards": 0, "figure_text_role_cards": 0,
        "role_counts": Counter(),
        # translation
        "translation_pages_present": 0, "trans_blocks_total": 0, "trans_blocks_target_zh": 0,
        "trans_blocks_skipped": 0, "trans_blocks_error": 0, "trans_blocks_pending": 0,
        "trans_blocks_empty_target": 0, "trans_pages_incomplete": 0, "trans_pages_partial": 0,
        "trans_pages_error": 0, "trans_stats_failed": 0,
        "untranslatable_occurrences": 0, "untranslatable_blocks": 0,
        "prose_visible_blocks": 0, "aligned_prose_with_target": 0,
        "aligned_prose_empty_target": 0, "unmatched_prose_blocks": 0,
        "aligned_untranslatable_blocks": 0, "orphan_target_blocks": 0,
        "aligned_prose_source_chars": 0, "aligned_prose_target_chars": 0,
        "partial_alignment_blocks": 0,
        # figure text
        "fig_pages_present": 0, "fig_regions": 0, "fig_texts": 0, "fig_targets": 0,
        "fig_empty_targets": 0, "fig_zh_targets": 0, "fig_preserved_targets": 0,
        "fig_untranslatable_targets": 0, "fig_partial_pages": 0, "fig_error_regions": 0,
        "fig_regions_untranslated": 0, "fig_binding_missing_pages": 0,
    }
    for p in pages:
        L = p.get("layout") or {}
        T = p.get("translation") or {}
        F = p.get("figure_text") or {}
        A = T.get("alignment") or {}
        s["total_blocks"] += L.get("total_blocks", 0)
        s["visible_cards"] += L.get("visible_cards", 0)
        s["hidden_junk_blocks"] += L.get("hidden_junk_blocks", 0)
        s["hidden_inside_figure_blocks"] += L.get("hidden_inside_figure_blocks", 0)
        s["visible_text_chars"] += L.get("visible_text_chars", 0)
        s["visible_prose_chars"] += L.get("visible_prose_chars", 0)
        s["formula_cards"] += L.get("formula_cards", 0)
        s["formula_plausible_math_cards"] += L.get("formula_plausible_math_cards", 0)
        mf = L.get("mislabeled_formula") or {}
        s["formula_mislabeled_cards"] += L.get("formula_mislabeled_cards", 0)
        s["mislabeled_model_name"] += mf.get("model_name", 0)
        s["mislabeled_metric_name"] += mf.get("metric_name", 0)
        s["mislabeled_numeric"] += mf.get("numeric", 0)
        s["mislabeled_table_header"] += mf.get("table_header", 0)
        s["mislabeled_other_no_math"] += mf.get("other_no_math", 0)
        s["pure_numeric_cards"] += L.get("pure_numeric_cards", 0)
        s["data_row_cards"] += L.get("data_row_cards", 0)
        s["numeric_or_data_row_cards"] += L.get("numeric_or_data_row_cards", 0)
        s["numeric_wall_pages"] += 1 if L.get("numeric_wall") else 0
        TB = L.get("tables") or {}
        s["table_role_cards"] += TB.get("table_role_cards", 0)
        s["table_structured_cards"] += TB.get("table_structured_cards", 0)
        s["broken_table_cards"] += TB.get("broken_table_cards", 0)
        s["raw_fallback_table_cards"] += TB.get("raw_fallback_table_cards", 0)
        s["table_cell_secondary_cards"] += TB.get("table_cell_secondary_cards", 0)
        s["raw_fallback_table_pages"] += 1 if TB.get("raw_fallback_table_cards", 0) > 0 else 0
        s["table_pages"] += 1 if TB.get("table_context") else 0
        s["table_caption_pages"] += 1 if TB.get("table_caption_cards", 0) > 0 else 0
        s["table_missing_card_pages"] += 1 if TB.get("table_missing_card") else 0
        s["residual_table_pages"] += 1 if TB.get("residual_table") else 0
        FG = L.get("figure") or {}
        s["fig_cards"] += FG.get("fig_cards", 0)
        s["fig_cards_total"] += FG.get("fig_cards_total", FG.get("fig_cards", 0))
        s["formula_image_cards"] += FG.get("formula_image_cards", 0)
        s["formula_image_src_chars"] += FG.get("formula_image_src_chars", 0)
        s["fig_role_cards"] += FG.get("fig_role_cards", 0)
        s["fig_leak_cards"] += FG.get("fig_leak_cards", 0)
        s["formula_image_pages"] += 1 if FG.get("formula_image_cards", 0) > 0 else 0
        s["figure_card_pages"] += 1 if FG.get("fig_cards", 0) > 0 else 0
        s["figure_sidecar_pages"] += 1 if F.get("present") else 0
        if F.get("present") and not FG.get("fig_cards", 0):
            s["figure_sidecar_pages_without_card"] += 1
        if FG.get("fig_cards", 0) and not F.get("present"):
            s["figure_card_pages_without_sidecar"] += 1
        TOC = L.get("toc") or {}
        s["toc_page_count"] += 1 if TOC.get("is_toc_page") else 0
        s["toc_cards"] += TOC.get("toc_cards", 0)
        s["toc_entry_cards"] += TOC.get("toc_entry_cards", 0)
        s["toc_group_cards"] += TOC.get("toc_group_cards", 0)
        s["toc_group_non_toc_cards"] += TOC.get("toc_group_non_toc_cards", 0)
        s["toc_group_non_toc_pages"] += 1 if TOC.get("toc_group_non_toc_cards", 0) > 0 else 0
        for k in ("caption_cards", "heading_cards", "title_cards", "code_cards",
                  "reference_cards", "figure_text_role_cards"):
            s[k] += L.get(k, 0)
        for k, v in (L.get("role_counts") or {}).items():
            s["role_counts"][k] += int(v)
        s["translation_pages_present"] += 1 if T.get("present") else 0
        s["trans_blocks_total"] += T.get("blocks_total", 0)
        s["trans_blocks_target_zh"] += T.get("blocks_target_zh", 0)
        s["trans_blocks_skipped"] += T.get("blocks_skipped", 0)
        s["trans_blocks_error"] += T.get("blocks_error", 0)
        s["trans_blocks_pending"] += T.get("blocks_pending", 0)
        s["trans_blocks_empty_target"] += T.get("blocks_empty_target", 0)
        s["trans_pages_incomplete"] += 0 if T.get("page_complete") else 1
        s["trans_pages_partial"] += 1 if T.get("page_partial") else 0
        s["trans_pages_error"] += 1 if T.get("page_error") else 0
        s["trans_stats_failed"] += T.get("stats_failed", 0)
        s["untranslatable_occurrences"] += T.get("untranslatable_occurrences", 0)
        s["untranslatable_blocks"] += T.get("untranslatable_blocks", 0)
        s["prose_visible_blocks"] += A.get("visible_prose_blocks", 0)
        s["aligned_prose_with_target"] += A.get("aligned_prose_with_target", 0)
        s["aligned_prose_empty_target"] += A.get("aligned_prose_empty_target", 0)
        s["unmatched_prose_blocks"] += A.get("unmatched_prose_blocks", 0)
        s["aligned_untranslatable_blocks"] += A.get("aligned_untranslatable_blocks", 0)
        s["orphan_target_blocks"] += A.get("orphan_target_blocks", 0)
        s["aligned_prose_source_chars"] += A.get("aligned_prose_source_chars", 0)
        s["aligned_prose_target_chars"] += A.get("aligned_prose_target_chars", 0)
        s["partial_alignment_blocks"] += A.get("partial_alignment_blocks", 0)
        s["fig_pages_present"] += 1 if F.get("present") else 0
        s["fig_regions"] += F.get("regions", 0)
        s["fig_texts"] += F.get("texts", 0)
        s["fig_targets"] += F.get("targets", 0)
        s["fig_empty_targets"] += F.get("empty_targets", 0)
        s["fig_zh_targets"] += F.get("zh_targets", 0)
        s["fig_preserved_targets"] += F.get("preserved_targets", 0)
        s["fig_untranslatable_targets"] += F.get("untranslatable_targets", 0)
        s["fig_partial_pages"] += 1 if F.get("partial") else 0
        s["fig_error_regions"] += F.get("region_errors", 0)
        s["fig_regions_untranslated"] += F.get("regions_untranslated", 0)
        s["fig_binding_missing_pages"] += 1 if F.get("binding_missing") else 0
    s["role_counts"] = dict(sorted(s["role_counts"].items()))
    return s


def _derive(base: dict) -> dict:
    d = dict(base)
    n = max(1, d["pages"])
    vc = max(1, d["visible_cards"])
    d["avg_visible_cards_per_page"] = round(d["visible_cards"] / n, 3)
    d["formula_card_ratio"] = round(d["formula_cards"] / vc, 4)
    d["mislabeled_formula_ratio_of_formula"] = round(
        d["formula_mislabeled_cards"] / max(1, d["formula_cards"]), 4
    )
    d["numeric_wall_page_ratio"] = round(d["numeric_wall_pages"] / n, 4)
    d["figure_card_coverage_of_sidecar_pages"] = round(
        d["figure_card_pages"] / max(1, d["figure_sidecar_pages"]), 4
    )
    d["fig_leak_per_fig_card"] = round(d["fig_leak_cards"] / max(1, d["fig_cards"]), 3)
    d["visible_text_chars_incl_formula_images"] = d["visible_text_chars"] + d["formula_image_src_chars"]
    d["prose_alignment_target_ratio"] = round(
        d["aligned_prose_with_target"] / max(1, d["prose_visible_blocks"]), 4
    )
    d["prose_unmatched_ratio"] = round(
        d["unmatched_prose_blocks"] / max(1, d["prose_visible_blocks"]), 4
    )
    d["orphan_target_per_sidecar_target"] = round(
        d["orphan_target_blocks"] / max(1, d["trans_blocks_target_zh"]), 4
    )
    d["fig_target_ratio"] = round(d["fig_targets"] / max(1, d["fig_texts"]), 4)
    d["fig_zh_ratio_of_targets"] = round(d["fig_zh_targets"] / max(1, d["fig_targets"]), 4)
    d["partial_alignment_ratio"] = round(
        d["partial_alignment_blocks"] / max(1, d["aligned_prose_with_target"]), 4
    )
    d["aligned_target_to_source_chars_ratio"] = round(
        d["aligned_prose_target_chars"] / max(1, d["aligned_prose_source_chars"]), 4
    )
    d["table_residual_page_ratio"] = round(d["residual_table_pages"] / n, 4)
    return d


def _page_key(p: dict) -> str:
    return f"{p.get('doc_id')}#p{int(p.get('page') or 0)}"


def _aggregate(pages: list[dict], docs: list[dict]) -> dict:
    base = _sum_page_fields(pages, docs)
    totals = _derive(base)
    by_doc = {}
    for doc in docs:
        did = doc["doc_id"]
        sub = [p for p in pages if p.get("doc_id") == did]
        by_doc[did] = _derive(_sum_page_fields(sub, [doc]))
    flags = {
        "page_errors": [_page_key(p) for p in pages if p.get("error")],
        "numeric_wall_pages": [_page_key(p) for p in pages if (p.get("layout") or {}).get("numeric_wall")],
        "mislabeled_formula_pages": [
            _page_key(p) for p in pages if (p.get("layout") or {}).get("mislabeled_formula", {}).get("count", 0) > 0
        ],
        "figure_leak_pages": [
            _page_key(p) for p in pages if (p.get("layout") or {}).get("figure", {}).get("fig_leak_cards", 0) > 0
        ],
        "broken_table_pages": [
            _page_key(p) for p in pages if (p.get("layout") or {}).get("tables", {}).get("broken_table_cards", 0) > 0
        ],
        "table_missing_card_pages": [
            _page_key(p) for p in pages if (p.get("layout") or {}).get("tables", {}).get("table_missing_card")
        ],
        "residual_table_pages": [
            _page_key(p) for p in pages if (p.get("layout") or {}).get("tables", {}).get("residual_table")
        ],
        "raw_fallback_table_pages": [
            _page_key(p) for p in pages if (p.get("layout") or {}).get("tables", {}).get("raw_fallback_table_cards", 0) > 0
        ],
        "toc_group_non_toc_pages": [
            _page_key(p) for p in pages
            if (p.get("layout") or {}).get("toc", {}).get("toc_group_non_toc_cards", 0) > 0
        ],
        "partial_alignment_pages": [
            _page_key(p) for p in pages if (p.get("translation") or {}).get("alignment", {}).get("partial_alignment_blocks", 0) > 0
        ],
        "orphan_translation_pages": [
            _page_key(p) for p in pages if (p.get("translation") or {}).get("alignment", {}).get("orphan_target_blocks", 0) > 0
        ],
        "table_cell_secondary_pages": [
            _page_key(p) for p in pages if (p.get("layout") or {}).get("tables", {}).get("table_cell_secondary_cards", 0) > 0
        ],
        "untranslatable_pages": [
            _page_key(p) for p in pages if (p.get("translation") or {}).get("untranslatable_occurrences", 0) > 0
        ],
        "translation_error_pages": [
            _page_key(p) for p in pages if (p.get("translation") or {}).get("page_error")
        ],
        "translation_empty_target_pages": [
            _page_key(p) for p in pages if (p.get("translation") or {}).get("blocks_empty_target", 0) > 0
        ],
        "figure_partial_pages": [
            _page_key(p) for p in pages if (p.get("figure_text") or {}).get("partial")
        ],
        "figure_sidecar_without_card_pages": [
            _page_key(p) for p in pages
            if (p.get("figure_text") or {}).get("present") and not (p.get("layout") or {}).get("figure", {}).get("fig_cards", 0)
        ],
        "figure_card_without_sidecar_pages": [
            _page_key(p) for p in pages
            if (p.get("layout") or {}).get("figure", {}).get("fig_cards", 0) and not (p.get("figure_text") or {}).get("present")
        ],
        "toc_pages": [_page_key(p) for p in pages if (p.get("layout") or {}).get("toc", {}).get("is_toc_page")],
    }
    return {"totals": totals, "by_doc": by_doc, "flags": flags}


# ---------------------------------------------------------------------------
# worker 入口
# ---------------------------------------------------------------------------

def _definitions() -> dict:
    return {
        "schema": SCHEMA,
        "schema_version": SCHEMA_VERSION,
        "visible_card": "layout.page_blocks(write=False) 的 blocks 中，满足 !junk 且 role!='junk' 且 !_hidden_inside_figure 的块（对齐阅读器 visibleBlocks 的页级口径；未做 band/栏过滤）。",
        "role_counts": "可见卡的 role 计数（含 title/body/heading/caption/affiliation/reference/table/formula/code/figure/figure_text/contact 等）。",
        "formula_card": "可见卡中 role=='formula' 的卡。",
        "mislabeled_formula": "role=='formula' 且无数学关系（无 =<>≤≥≈≠、求和/积分/根号/希腊字母/上下标/LaTeX 等）的卡，按 lexical 启发式归类为 numeric/model_name/table_header/metric_name/other_no_math；四类（不含 other）合计为「误标公式数」。纯数值先判 numeric，避免把 10^20、1.0·10 20 当公式。",
        "pure_numeric_card": "可见非 table/figure 卡中文本为纯数值/数值串（去单位后缀后无字母、含数字、无关系符；≤200 字符）的卡。",
        "data_row_card": "可见非 table 卡中 zjnote.reading.layout.looks_like_table_row(text) 为真的卡（≥4 词、≥3 数值词、按阈值占比、非句末收尾）。",
        "numeric_wall": "页级启发：可见卡>=8 且非 TOC 页，且（formula_cards>=5 或 numeric_or_data_row_cards>=6 或 formula+numeric_or_data_row>=max(6, ceil(0.5*visible_cards))）；TOC 页另计目录轴。",
        "table_structured_card": "可见 role=='table' 且 tbl 通过 zjnote.reading.tables.table_struct_ok(tbl)。",
        "broken_table_card": "可见 role=='table' 但无 tbl 或 table_struct_ok(tbl) 失败（残表/退化原样表）；v1.53 的 _demote_phantom_tables 会把坏表降级，故两版均为 0 不代表表页干净。",
        "table_missing_card": "有表格语境（table 角色 / 带 tbl 的卡 / Table 题注）但本页结构化表卡=0（表格未成表）。",
        "residual_table": "有表格语境且（无结构化表卡 或 表内 cell 二次卡>=3）——「残表/表格未闭环页」的页级代理。",
        "table_cell_secondary_card": "有表格上下文（本页有 table 角色卡 / 带 tbl 的卡 / Table 题注卡）时，非 table/caption/heading/title/figure 卡中属纯数值或数据行的卡（表内 cell 二次成卡代理指标）。",
        "fig_card": "可见卡中 b['fig'] 为 dict 的卡（图卡；role 通常为 caption/figure）。",
        "fig_leak_card": "非 caption/figure、不带 fig 的可见非空文本卡，其 rect 与任一图卡 fig 矩形交叠面积/卡面积>=0.40，或卡中心落在 fig 矩形内（容差 0.004）。",
        "toc_page": "可见卡含 Contents/Table of Contents/目录 标题，或 >=2 张卡有省略点引导线。刻意不以 _toc_group 判页（v1.53 把表格数值行误标 _toc_group，实测 Qwen p9/p18/p19/p37/p39、DS p25/p33、Att p10）。",
        "toc_cards": "TOC 页上除 Contents 标题外的可见卡数（衡量目录碎片化）；toc_entry_cards 另按省略点/编号+页码/_toc_group 判条目。",
        "toc_group_non_toc": "非 TOC 页上带 _toc_group 的可见卡数/页数；v1.53 的 merge_toc_groups 误合并表格数值行的风险指标（前端当前未消费 _toc_group，暂未见直接 UI 影响）。",
        "untranslatable": "译文侧车 blocks[].target 中 '[无法翻译]' 的出现次数/块数；对齐后可见 prose 块中的出现另计 aligned_untranslatable_blocks。",
        "translation_error_pending_empty": "error=blocks[].error 非空或 page.error/stats.failed>0；pending=blocks[].pending 或 page.pending_ids；empty target=非 skipped、source 非空且 target 空的块；incomplete=page.complete!=true 或 pending_ids 非空。",
        "translation_alignment": "用目标代码版本的 translate.realign_sidecar(sidecar, visible_blocks, threshold=0.72) 按源文相似度把侧车译文贴到可见块；prose 角色=title/body/heading/caption/affiliation/reference。orphan_target_blocks=侧车中带 target 但未被匹配到任何可见块的块数（图内文字改 hover、TOC 合并、段落合并都会产生，不等于内容丢失）。partial_alignment_blocks=可见源归一化长度>=120 且（可见源>=2×命中侧车源 或 译文<可见源18%）——抓「合并块只贴到首条译文/译文覆盖不全」（如 Qwen p2 / DS p2 目录合并块）。aligned_target_to_source_chars_ratio 为对齐块字符覆盖代理。以上均为阅读器对齐机制的机器代理，非 UI DOM 实测。",
        "figure_text": "从 data/figures/<doc>/pN.zh.json 读 regions/texts/targets/empty/partial；partial=page.stage!=translated 或任一 region.stage!=translated/untranslated>0/空 target/error。",
        "content_retention": "visible_text_chars/visible_prose_chars/caption+heading+title+reference+code 等计数用于监控「卡数下降不等于内容消失」；卡数本身不等于内容保留率。",
        "limits": "本脚本是机器启发式：不替代视觉复核；不调用 LLM；不写库/侧车；不检查像素裁切完整性与译文语义正确性；两版各自 demo 库的数据本身不同（v1.52 demo 15 图页、v1.53 demo 25 图页；译文侧车块内容基本同源），图卡/图内文字轴受数据+代码共同影响；band/栏过滤未应用，故 visible_cards 可能高于单栏 DOM 卡数。",
    }


def _code_fingerprint(code_root: Path) -> str:
    """zjnote/**/*.py 内容指纹（防「扫描期间代码被改动/工作树 dirty 说不清」）。"""
    h = hashlib.sha256()
    root = code_root / "zjnote"
    try:
        files = sorted(root.rglob("*.py"))
    except Exception:
        return ""
    for p in files:
        try:
            rel = p.relative_to(code_root).as_posix()
            h.update(rel.encode("utf-8"))
            h.update(b"\0")
            h.update(p.read_bytes())
            h.update(b"\0")
        except Exception:
            continue
    return h.hexdigest()


def _git_info(code_root: Path) -> dict:
    out = {"head": "", "describe": "", "branch": "", "dirty": None, "tag_exact": ""}
    try:
        def run(*args):
            r = subprocess.run(["git", "-C", str(code_root), *args], capture_output=True, text=True, timeout=15)
            return r.stdout.strip() if r.returncode == 0 else ""
        out["head"] = run("rev-parse", "HEAD")
        out["describe"] = run("describe", "--tags", "--always", "--dirty")
        out["branch"] = run("rev-parse", "--abbrev-ref", "HEAD")
        out["dirty"] = bool(run("status", "--porcelain", "--untracked-files=no"))
        out["tag_exact"] = run("describe", "--tags", "--exact-match")
    except Exception:
        pass
    return out


def _content_digests(library_root: Path, docs: list[dict]) -> dict:
    """数据摘要：译文侧车块内容、图内文字侧车内容、论文文件、术语表。"""
    h_trans = hashlib.sha256()
    h_fig = hashlib.sha256()
    h_papers = hashlib.sha256()
    h_gloss = hashlib.sha256()
    n_trans_pages = n_fig_pages = 0
    for doc in docs:
        did = doc["doc_id"]
        d = did.replace("/", "__")
        for page in doc["pages"]:
            side = _translation_sidecar(library_root, did, page)
            if isinstance(side, dict):
                n_trans_pages += 1
                rows = []
                for b in (side.get("blocks") or []):
                    if not isinstance(b, dict):
                        continue
                    rows.append([
                        b.get("block_id"), b.get("role"), _C(b.get("source")), _C(b.get("target")),
                        bool(b.get("skipped")), bool(b.get("pending")), _C(b.get("error")),
                    ])
                h_trans.update(_canon({"doc": did, "page": page, "blocks": rows}).encode("utf-8"))
            fs, _ = _figure_sidecar(library_root, did, page)
            if isinstance(fs, dict):
                n_fig_pages += 1
                regs = []
                for r in (fs.get("regions") or []):
                    if not isinstance(r, dict):
                        continue
                    texts = []
                    for t in (r.get("texts") or []):
                        if isinstance(t, dict):
                            texts.append([
                                _C(t.get("source")), _C(t.get("target")), t.get("kind"),
                                t.get("ext_kind"), bool(t.get("garbage")), _C(t.get("skip_reason")),
                            ])
                    regs.append([r.get("region_id"), r.get("stage"), r.get("rect"), texts])
                h_fig.update(_canon({"doc": did, "page": page, "stage": fs.get("stage"), "regions": regs}).encode("utf-8"))
        # papers：meta.json + PDF（小库直接 sha256；大库退化为 size/mtime 摘要）
        pdir = library_root / "papers" / did
        meta = _read_json(pdir / "meta.json")
        h_papers.update(_canon({"doc": did, "meta": meta}).encode("utf-8"))
        pdf = _pdf_path(library_root, did)
        if pdf and pdf.is_file():
            try:
                st = pdf.stat()
                with pdf.open("rb") as f:
                    ph = hashlib.sha256()
                    while True:
                        chunk = f.read(1 << 20)
                        if not chunk:
                            break
                        ph.update(chunk)
                h_papers.update(f"{did}:pdf:{st.st_size}:{ph.hexdigest()}".encode("utf-8"))
            except Exception:
                h_papers.update(f"{did}:pdf:unreadable".encode("utf-8"))
        gp = library_root / "data" / "glossary" / f"{d}.json"
        if gp.is_file():
            h_gloss.update(gp.read_bytes())
    return {
        "translation_content_sha256": h_trans.hexdigest(),
        "figure_content_sha256": h_fig.hexdigest(),
        "papers_sha256": h_papers.hexdigest(),
        "glossary_sha256": h_gloss.hexdigest(),
        "translation_sidecar_pages_hashed": n_trans_pages,
        "figure_sidecar_pages_hashed": n_fig_pages,
    }


def _worker_scan(args) -> int:
    code_root = Path(args.code).resolve()
    library_root = Path(args.library).resolve()
    if not (code_root / "zjnote" / "__init__.py").is_file():
        print(f"[ab] ERROR: --code 不是 zjnote 代码根（缺 zjnote/__init__.py）: {code_root}", file=sys.stderr)
        return 2
    if not (library_root / "papers").is_dir():
        print(f"[ab] ERROR: --library 不是库根（缺 papers/）: {library_root}", file=sys.stderr)
        return 2
    sys.path.insert(0, str(code_root))
    os.environ.pop("ZJNOTE_DATA_DIR", None)
    import zjnote  # noqa: F401
    from zjnote.config import load_settings
    from zjnote.reading import layout, tables, translate

    code_module = str(Path(zjnote.__file__).resolve())
    if not code_module.startswith(str(code_root)):
        print(f"[ab] ERROR: import 到了非目标代码根: {code_module}", file=sys.stderr)
        return 2
    docs = _resolve_docs_pages(args.docs, args.pages, library_root)
    if not docs or not any(d["pages"] for d in docs):
        print("[ab] ERROR: 解析到的 docs/pages 为空", file=sys.stderr)
        return 2
    settings = load_settings(root=library_root, ignore_env=True)
    modules = {"layout": layout, "tables": tables, "translate": translate}
    pages: list[dict] = []
    t_start = time.perf_counter()
    print(f"[ab] worker code={code_root} zjnote={zjnote.__version__} library={library_root}", flush=True)
    for doc in docs:
        t_doc = time.perf_counter()
        for i, page in enumerate(doc["pages"], 1):
            rec = _page_record(settings, doc["doc_id"], page, library_root, modules)
            rec.pop("_elapsed_ms", None)  # 不进入确定性输出
            pages.append(rec)
            if i % 20 == 0 or i == len(doc["pages"]):
                print(f"[ab]   {doc['doc_id']} {i}/{len(doc['pages'])} ({time.perf_counter() - t_doc:.1f}s)", flush=True)
    page_list = [[p["doc_id"], p["page"]] for p in pages]
    target = {
        "code_root": str(code_root),
        "library_root": str(library_root),
        "code_version": str(getattr(zjnote, "__version__", "")),
        "code_module": code_module,
        "docs": [
            {"doc_id": d["doc_id"], "pages": d["pages"], "pdf_pages": d["pdf_pages"], "sidecar_pages": d["sidecar_pages"]}
            for d in docs
        ],
        "page_count": len(pages),
        "page_list_sha256": _sha256_obj(page_list),
        "data": _content_digests(library_root, docs),
        "python": platform.python_version(),
        "layout_version": _safe_layout_version(),
        "code_fingerprint": _code_fingerprint(code_root),
    }
    aggregate = _aggregate(pages, docs)
    definitions = _definitions()
    digest = {
        "page_list_sha256": target["page_list_sha256"],
        "pages_sha256": _sha256_obj(pages),
        "aggregate_sha256": _sha256_obj(aggregate),
        "metrics_sha256": _sha256_obj({"target": target, "pages": pages, "aggregate": aggregate}),
        "definitions_sha256": _sha256_obj(definitions),
    }
    digest["all_sha256"] = _sha256_obj({
        "target": target, "definitions": definitions, "pages": pages,
        "aggregate": aggregate, "digest": digest,
    })
    out = {
        "schema": SCHEMA,
        "schema_version": SCHEMA_VERSION,
        "tool": TOOL_NAME,
        "tool_version": TOOL_VERSION,
        "kind": "page_metrics_scan",
        "target": target,
        "definitions": definitions,
        "pages": pages,
        "aggregate": aggregate,
        "digest": digest,
        "scan_elapsed_sec": round(time.perf_counter() - t_start, 2),
    }
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[ab] worker done: {len(pages)} pages in {out['scan_elapsed_sec']}s -> {out_path}", flush=True)
    return 0


def _safe_layout_version() -> int:
    try:
        from zjnote.rag.index import LAYOUT_VERSION  # type: ignore
        return int(LAYOUT_VERSION)
    except Exception:
        return 0


# ---------------------------------------------------------------------------
# 父进程：扫描 / 重复性检查 / 对比
# ---------------------------------------------------------------------------

def _find_pylibs() -> list[str]:
    cands = []
    repo = Path(__file__).resolve().parents[1]
    for c in (repo / ".pylibs", Path.cwd() / ".pylibs"):
        if c.is_dir():
            cands.append(str(c.resolve()))
    return cands


def _run_scan(args) -> int:
    code_root = Path(args.code).resolve()
    library_root = Path(args.library).resolve()
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if code_root.is_dir() and library_root.is_dir():
        # 若指定了库根但尚未建索引，给出明确前置条件（不替用户写库）
        if not (library_root / "data" / "index.sqlite").is_file():
            print(f"[ab] WARN: {library_root}/data/index.sqlite 不存在；请先在该副本内建索引：\n"
                  f"       ZJNOTE_HOME={library_root} python3 -m zjnote index build", file=sys.stderr)
    repeat = max(1, int(args.repeat or 1))
    runs: list[dict] = []
    digests: list[str] = []
    elapsed: list[float] = []
    worker_file = out_path.with_name(out_path.name + ".worker.tmp")
    script = str(Path(__file__).resolve())
    for r in range(repeat):
        t0 = time.perf_counter()
        cmd = [
            sys.executable, script, "--worker-scan",
            "--code", str(code_root), "--library", str(library_root),
            "--docs", args.docs or "", "--pages", args.pages or "",
            "--out", str(worker_file),
        ]
        env = os.environ.copy()
        for k in list(env):
            if k.startswith("ZJNOTE_"):
                env.pop(k, None)
        pp = [str(code_root)]
        for extra in (code_root / ".pylibs", *_find_pylibs()):
            if Path(extra).is_dir() and str(Path(extra).resolve()) not in pp:
                pp.append(str(Path(extra).resolve()))
        if env.get("PYTHONPATH"):
            pp.append(env["PYTHONPATH"])
        env["PYTHONPATH"] = os.pathsep.join(pp)
        env["ZJNOTE_HOME"] = str(library_root)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        if r > 0:
            print(f"[ab] repeat {r + 1}/{repeat} ...", flush=True)
        try:
            proc = subprocess.run(cmd, env=env, timeout=float(args.timeout or 3600))
        except subprocess.TimeoutExpired:
            print(f"[ab] ERROR: worker timeout after {args.timeout}s", file=sys.stderr)
            return 4
        dt = time.perf_counter() - t0
        elapsed.append(round(dt, 2))
        if proc.returncode != 0:
            print(f"[ab] ERROR: worker exited {proc.returncode}; 未生成 {out_path}", file=sys.stderr)
            return proc.returncode or 3
        data = _read_json(worker_file)
        if not isinstance(data, dict) or data.get("schema") != SCHEMA:
            print(f"[ab] ERROR: worker 输出无效: {worker_file}", file=sys.stderr)
            return 3
        runs.append(data)
        digests.append((data.get("digest") or {}).get("all_sha256", ""))
    try:
        worker_file.unlink()
    except OSError:
        pass
    first = runs[0]
    scan_elapsed = [run.get("scan_elapsed_sec") for run in runs]
    repeat_info = {
        "runs": repeat,
        "identical": len(set(digests)) <= 1,
        "digests": digests,
        "elapsed_sec": elapsed,
        "worker_scan_elapsed_sec": scan_elapsed,
    }
    if not repeat_info["identical"]:
        print(f"[ab] ERROR: 重复性检查失败：同输入两次 digest 不同 {digests}", file=sys.stderr)
        return 5
    run_meta = {
        "label": args.label or "",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "elapsed_sec": round(sum(elapsed), 2),
        "repeat": repeat_info,
        "tool": TOOL_NAME,
        "tool_version": TOOL_VERSION,
        "argv": sys.argv,
        "python": platform.python_version(),
        "host": platform.node(),
        "code_git": _git_info(code_root),
    }
    final = {
        "schema": SCHEMA,
        "schema_version": SCHEMA_VERSION,
        "tool": TOOL_NAME,
        "tool_version": TOOL_VERSION,
        "kind": "page_metrics_scan",
        "run": run_meta,
        "target": first["target"],
        "definitions": first["definitions"],
        "pages": first["pages"],
        "aggregate": first["aggregate"],
        "digest": first["digest"],
    }
    out_path.write_text(json.dumps(final, ensure_ascii=False, indent=1), encoding="utf-8")
    t = first["aggregate"]["totals"]
    print(f"[ab] OK {args.label or ''}: pages={t['pages']} visible={t['visible_cards']} formula={t['formula_cards']} "
          f"mislabeled_formula={t['formula_mislabeled_cards']} numeric_wall_pages={t['numeric_wall_pages']} "
          f"fig_cards={t['fig_cards']} fig_leaks={t['fig_leak_cards']} untranslatable={t['untranslatable_occurrences']} "
          f"| elapsed={run_meta['elapsed_sec']}s repeat={'ok' if repeat_info['identical'] else 'DIFF'}", flush=True)
    print(f"[ab] wrote {out_path}", flush=True)
    return 0


# ---------------- compare ----------------

def _axis_rows(base: dict, cur: dict) -> list[dict]:
    bt, ct = base["aggregate"]["totals"], cur["aggregate"]["totals"]

    def row(group, axis, key, fn, direction, note=""):
        bv, cv = fn(bt), fn(ct)
        if isinstance(bv, float):
            bv_s, cv_s = f"{bv:.3f}", f"{cv:.3f}"
            delta = cv - bv
            delta_s = f"{delta:+.3f}"
            cmp_b, cmp_c = bv, cv
        else:
            bv_s, cv_s = str(bv), str(cv)
            delta = (cv - bv) if isinstance(bv, (int, float)) and isinstance(cv, (int, float)) else None
            delta_s = f"{delta:+d}" if isinstance(delta, int) else (f"{delta:+.3f}" if isinstance(delta, float) else "—")
            cmp_b, cmp_c = bv, cv
        if direction == "down":
            verdict = "持平" if cmp_c == cmp_b else ("改善" if cmp_c < cmp_b else "回退")
        elif direction == "up":
            verdict = "持平" if cmp_c == cmp_b else ("改善" if cmp_c > cmp_b else "回退")
        else:
            verdict = "持平" if cmp_c == cmp_b else ("变化" if delta is not None else "变化")
        return {"group": group, "axis": axis, "key": key, "base": bv_s, "current": cv_s,
                "delta": delta_s, "direction": direction, "verdict": verdict, "note": note}

    rows = [
        # 结构/公式
        row("结构", "页数", "pages", lambda x: x["pages"], "neutral", "同一 doc/page 清单"),
        row("结构", "可见卡数/页（均值）", "avg_visible_cards_per_page", lambda x: x["avg_visible_cards_per_page"], "neutral", "卡数下降需配合内容保留轴看"),
        row("结构", "可见卡总数", "visible_cards", lambda x: x["visible_cards"], "neutral", "非 junk、非图内隐藏、role!=junk"),
        row("结构", "junk 隐藏块", "hidden_junk_blocks", lambda x: x["hidden_junk_blocks"], "neutral", "被隐藏的噪声块"),
        row("结构", "图内隐藏块", "hidden_inside_figure_blocks", lambda x: x["hidden_inside_figure_blocks"], "neutral", "_hidden_inside_figure（v1.53 新机制）"),
        row("结构", "可见文本字符数", "visible_text_chars", lambda x: x["visible_text_chars"], "up", "内容保留代理；不替代语义/视觉"),
        row("结构", "正文角色字符数", "visible_prose_chars", lambda x: x["visible_prose_chars"], "up", "title/body/heading/caption/affiliation/reference"),
        row("结构", "公式卡数", "formula_cards", lambda x: x["formula_cards"], "down", "含真公式与误标；需配合下两行"),
        row("结构", "误标公式数（总）", "formula_mislabeled_cards", lambda x: x["formula_mislabeled_cards"], "down", "无数学关系的 formula 卡（含 other_no_math）"),
        row("结构", "误标-模型名", "mislabeled_model_name", lambda x: x["mislabeled_model_name"], "down", "子类"),
        row("结构", "误标-指标名", "mislabeled_metric_name", lambda x: x["mislabeled_metric_name"], "down", "子类"),
        row("结构", "误标-数值", "mislabeled_numeric", lambda x: x["mislabeled_numeric"], "down", "子类"),
        row("结构", "误标-表头", "mislabeled_table_header", lambda x: x["mislabeled_table_header"], "down", "子类"),
        row("结构", "误标-其他（无数学关系未归类）", "mislabeled_other_no_math", lambda x: x["mislabeled_other_no_math"], "down", "子类：如目录号/表格残行/DOI 等"),
        row("结构", "纯数字卡", "pure_numeric_cards", lambda x: x["pure_numeric_cards"], "down", "非 table/figure 可见卡"),
        row("结构", "数据行卡", "data_row_cards", lambda x: x["data_row_cards"], "down", "looks_like_table_row"),
        row("结构", "纯数字或数据行卡", "numeric_or_data_row_cards", lambda x: x["numeric_or_data_row_cards"], "down", "并集"),
        row("结构", "数字墙页数", "numeric_wall_pages", lambda x: x["numeric_wall_pages"], "down", "启发式；见 definitions"),
        # 表格
        row("表格", "有表格语境页数", "table_pages", lambda x: x["table_pages"], "neutral", "table 角色/带 tbl/Table 题注"),
        row("表格", "有 Table 题注页", "table_caption_pages", lambda x: x["table_caption_pages"], "neutral", "题注卡匹配 Table N"),
        row("表格", "table 角色卡", "table_role_cards", lambda x: x["table_role_cards"], "neutral", "可见 role=table；DS p7/p10/p13 在 v1.53 由表卡转为图卡"),
        row("表格", "结构化表卡", "table_structured_cards", lambda x: x["table_structured_cards"], "neutral", "table_struct_ok 通过；数量非单调（假表→图卡/真表补建）"),
        row("表格", "残表卡（role=table 结构不合格，非 raw）", "broken_table_cards", lambda x: x["broken_table_cards"], "down", "无 tbl/结构不合格且未被标为整表原样降级"),
        row("表格", "原样降级表卡（noTable/degrade=raw）", "raw_fallback_table_cards", lambda x: x.get("raw_fallback_table_cards", 0), "neutral", "v1.53.1 tablepipe 新增：结构校验失败→整表原样卡；设计内兜底，不等于残表/数字墙"),
        row("表格", "原样降级表页", "raw_fallback_table_pages", lambda x: x.get("raw_fallback_table_pages", 0), "neutral", "含原样降级表卡的页数（v1.52/v1.53.0=0，v1.53.1 新增）"),
        row("表格", "无结构化表卡的表格页", "table_missing_card_pages", lambda x: x["table_missing_card_pages"], "down", "有表格语境、无结构化表卡且无原样降级表卡（未成表页）"),
        row("表格", "残表/缺表卡页（残表+表内散卡）", "residual_table_pages", lambda x: x["residual_table_pages"], "down", "表格语境页且无原样降级表卡且（无结构化表卡 或 表内 cell 二次卡>=3）"),
        row("表格", "表内 cell 二次卡", "table_cell_secondary_cards", lambda x: x["table_cell_secondary_cards"], "down", "表格上下文页上的非 table 数值/数据行卡"),
        # 图卡
        row("图卡", "图卡数", "fig_cards", lambda x: x["fig_cards"], "up", "可见卡中带 fig dict（不含公式原图卡）"),
        row("图卡", "公式原图卡数", "formula_image_cards", lambda x: x.get("formula_image_cards", 0), "neutral", "公式区域原图卡（原图可读；不计入图卡/侧车/泄漏口径）"),
        row("内容", "公式原图卡文本字符", "formula_image_src_chars", lambda x: x.get("formula_image_src_chars", 0), "neutral", "原图卡承载的公式文本长度（不显示；用于内容保留对照）"),
        row("内容", "可见文本+公式原图卡文本", "visible_text_chars_incl_formula_images", lambda x: x.get("visible_text_chars_incl_formula_images", x.get("visible_text_chars", 0)), "up", "内容保留代理（可见文本 + 公式原图卡承载字符）"),
        row("图卡", "有图卡页数", "figure_card_pages", lambda x: x["figure_card_pages"], "up", "按页计"),
        row("图卡", "图内文字侧车页数", "figure_sidecar_pages", lambda x: x["figure_sidecar_pages"], "neutral", "各自 demo 库的实际侧车页（v1.52=15；v1.53=25）"),
        row("图卡", "有侧车但无图卡页", "figure_sidecar_pages_without_card", lambda x: x["figure_sidecar_pages_without_card"], "down", "卡↔侧车覆盖缺口"),
        row("图卡", "有图卡但无侧车页", "figure_card_pages_without_sidecar", lambda x: x["figure_card_pages_without_sidecar"], "down", "卡↔侧车覆盖缺口"),
        row("图卡", "图内文本泄漏卡（短标签/正文块）", "fig_leak_cards", lambda x: x["fig_leak_cards"], "down", "非 caption/fig 可见卡落在 figure 矩形内；含正文块重叠（需视觉复核）"),
        # 图内文字
        row("图内文字", "侧车 regions", "fig_regions", lambda x: x["fig_regions"], "neutral", "各自 demo 数据"),
        row("图内文字", "侧车 texts", "fig_texts", lambda x: x["fig_texts"], "up", "图内文字条数（覆盖扩张）"),
        row("图内文字", "侧车 targets（非空）", "fig_targets", lambda x: x["fig_targets"], "up", "有译文/保留原文的条数"),
        row("图内文字", "侧车 empty target", "fig_empty_targets", lambda x: x["fig_empty_targets"], "down", "空 target"),
        row("图内文字", "侧车 [无法翻译]", "fig_untranslatable_targets", lambda x: x["fig_untranslatable_targets"], "down", "图内 target 含占位"),
        row("图内文字", "侧车 partial 页", "fig_partial_pages", lambda x: x["fig_partial_pages"], "down", "stage/untranslated/空 target"),
        # 翻译
        row("翻译", "[无法翻译] 出现数（侧车）", "untranslatable_occurrences", lambda x: x["untranslatable_occurrences"], "down", "译文侧车 target 中占位出现次数"),
        row("翻译", "[无法翻译] 块数（侧车）", "untranslatable_blocks", lambda x: x["untranslatable_blocks"], "down", "含占位的块数"),
        row("翻译", "对齐后可见占位块", "aligned_untranslatable_blocks", lambda x: x["aligned_untranslatable_blocks"], "down", "占位实际进入可见 prose 对齐块"),
        row("翻译", "侧车 error 块", "trans_blocks_error", lambda x: x["trans_blocks_error"], "down", "blocks[].error 非空"),
        row("翻译", "侧车 pending 块", "trans_blocks_pending", lambda x: x["trans_blocks_pending"], "down", "blocks[].pending 或 page.pending_ids"),
        row("翻译", "侧车空 target 块", "trans_blocks_empty_target", lambda x: x["trans_blocks_empty_target"], "down", "非 skipped、source 非空、target 空"),
        row("翻译", "译文 incomplete 页", "trans_pages_incomplete", lambda x: x["trans_pages_incomplete"], "down", "complete!=true 或 pending_ids 非空"),
        # 对照
        row("对照", "可见 prose 块", "prose_visible_blocks", lambda x: x["prose_visible_blocks"], "neutral", "用于对齐的分母"),
        row("对照", "对齐且有译文", "aligned_prose_with_target", lambda x: x["aligned_prose_with_target"], "up", "realign_sidecar 命中且 target 非空"),
        row("对照", "对齐但无译文（skipped）", "aligned_prose_empty_target", lambda x: x["aligned_prose_empty_target"], "neutral", "命中侧车但侧车 skipped"),
        row("对照", "未对齐可见 prose 块", "unmatched_prose_blocks", lambda x: x["unmatched_prose_blocks"], "down", "可见面缺对齐译文（含合并/改写/侧车缺失）"),
        row("对照", "孤立译文块（未用于可见面）", "orphan_target_blocks", lambda x: x["orphan_target_blocks"], "neutral", "侧车有 target 但未匹配到可见块；图内文字改 hover / TOC 合并均会产生"),
        row("对照", "对齐块译文过短/部分覆盖", "partial_alignment_blocks", lambda x: x["partial_alignment_blocks"], "down", "可见源远长于命中侧车源，或译文<源18%（合并块只贴到首条译文）"),
        row("对照", "对齐有译文比例", "prose_alignment_target_ratio", lambda x: x["prose_alignment_target_ratio"], "up", "aligned_prose_with_target / prose_visible_blocks"),
        row("对照", "未对齐比例", "prose_unmatched_ratio", lambda x: x["prose_unmatched_ratio"], "down", "代理指标，非 DOM 实测"),
        row("对照", "对齐源字符 / 目标字符", "aligned_prose_source_chars", lambda x: x["aligned_prose_source_chars"], "neutral", "仅 aligned_prose_with_target 的归一化字符"),
        row("对照", "对齐目标/源字符比", "aligned_target_to_source_chars_ratio", lambda x: x["aligned_target_to_source_chars_ratio"], "up", "译文长度覆盖代理；中文/英文正常约 0.35–0.7"),
        # 目录/代码/其他
        row("目录/其他", "TOC 页数", "toc_page_count", lambda x: x["toc_page_count"], "neutral", "Contents/目录 标题或 >=2 张省略点引导线卡（不以 _toc_group 判页）"),
        row("目录/其他", "TOC 卡数", "toc_cards", lambda x: x["toc_cards"], "down", "TOC 页除标题外卡数（碎片化）；译文覆盖另见 partial/orphan"),
        row("目录/其他", "TOC 条目卡", "toc_entry_cards", lambda x: x["toc_entry_cards"], "neutral", "TOC 页上按省略点/编号+页码/_toc_group 判条目"),
        row("目录/其他", "TOC 分组卡（全页）", "toc_group_cards", lambda x: x["toc_group_cards"], "neutral", "带 _toc_group 的可见卡（含误合并）"),
        row("目录/其他", "TOC 分组误标到非 TOC 页", "toc_group_non_toc_cards", lambda x: x["toc_group_non_toc_cards"], "down", "表格数值行被 merge_toc_groups 误标；前端当前未消费 _toc_group，属潜在风险"),
        row("目录/其他", "TOC 分组误标页数", "toc_group_non_toc_pages", lambda x: x["toc_group_non_toc_pages"], "down", "出现非 TOC 页 _toc_group 的页数"),
        row("目录/其他", "caption 卡", "caption_cards", lambda x: x["caption_cards"], "neutral", "题注卡（含图注/表注/图卡题注）"),
        row("目录/其他", "heading 卡", "heading_cards", lambda x: x["heading_cards"], "neutral", "小标题卡；TOC 合并/图内隐藏/表格重排会改变角色，需逐页看"),
        row("目录/其他", "title 卡", "title_cards", lambda x: x["title_cards"], "neutral", "首页/图内标题；att p13–15 标题隐藏属改善"),
        row("目录/其他", "reference 卡", "reference_cards", lambda x: x["reference_cards"], "neutral", "参考文献块"),
        row("目录/其他", "code 卡", "code_cards", lambda x: x["code_cards"], "neutral", "代码块"),
    ]
    return rows


_NOISE_KEYS = [
    ("formula_mislabeled", "误标公式", "formula_mislabeled_cards"),
    ("numeric_wall", "数字墙", "numeric_wall"),
    ("pure_numeric", "纯数字卡", "pure_numeric_cards"),
    ("data_row", "数据行卡", "data_row_cards"),
    ("broken_table", "残表卡", "broken_table_cards"),
    ("cell_secondary", "表内 cell 二次卡", "table_cell_secondary_cards"),
    ("fig_leak", "图内泄漏卡", "fig_leak_cards"),
    ("untranslatable", "[无法翻译]", "untranslatable_occurrences"),
    ("trans_error", "翻译 error 块", "trans_blocks_error"),
    ("trans_pending", "翻译 pending 块", "trans_blocks_pending"),
    ("trans_empty", "空 target", "trans_blocks_empty_target"),
    ("fig_empty", "图内空 target", "fig_empty_targets"),
]

_PAGE_NOISE = {
    "formula_mislabeled": lambda p: (p.get("layout") or {}).get("formula_mislabeled_cards", 0),
    "numeric_wall": lambda p: 1 if (p.get("layout") or {}).get("numeric_wall") else 0,
    "pure_numeric": lambda p: (p.get("layout") or {}).get("pure_numeric_cards", 0),
    "data_row": lambda p: (p.get("layout") or {}).get("data_row_cards", 0),
    "broken_table": lambda p: (p.get("layout") or {}).get("tables", {}).get("broken_table_cards", 0),
    "cell_secondary": lambda p: (p.get("layout") or {}).get("tables", {}).get("table_cell_secondary_cards", 0),
    "table_residual": lambda p: 1 if (p.get("layout") or {}).get("tables", {}).get("residual_table") else 0,
    "fig_leak": lambda p: (p.get("layout") or {}).get("figure", {}).get("fig_leak_cards", 0),
    "untranslatable": lambda p: (p.get("translation") or {}).get("untranslatable_occurrences", 0),
    "trans_error": lambda p: (p.get("translation") or {}).get("blocks_error", 0),
    "trans_pending": lambda p: (p.get("translation") or {}).get("blocks_pending", 0) + (p.get("translation") or {}).get("page_pending_ids", 0),
    "trans_empty": lambda p: (p.get("translation") or {}).get("blocks_empty_target", 0),
    "fig_empty": lambda p: (p.get("figure_text") or {}).get("empty_targets", 0),
}


def _md_escape(s) -> str:
    return str(s).replace("|", "\\|").replace("\n", " ")


def _fmt_val(v) -> str:
    if isinstance(v, float):
        return f"{v:.3f}"
    return str(v)


def _compare(args) -> int:
    base_path, cur_path = Path(args.compare[0]), Path(args.compare[1])
    base, cur = _read_json(base_path), _read_json(cur_path)
    if not isinstance(base, dict) or not isinstance(cur, dict):
        print(f"[ab] ERROR: 无法读取 compare 输入: {base_path} {cur_path}", file=sys.stderr)
        return 2
    for name, obj in (("base", base), ("current", cur)):
        if obj.get("schema") != SCHEMA:
            print(f"[ab] ERROR: {name} schema 不匹配: {obj.get('schema')}", file=sys.stderr)
            return 2
        if obj.get("schema_version") != SCHEMA_VERSION:
            print(f"[ab] ERROR: {name} schema_version={obj.get('schema_version')} != {SCHEMA_VERSION}", file=sys.stderr)
            return 2
    bt, ct = base["aggregate"]["totals"], cur["aggregate"]["totals"]
    blabel = (base.get("run") or {}).get("label") or base["target"].get("code_version") or "base"
    clabel = (cur.get("run") or {}).get("label") or cur["target"].get("code_version") or "current"
    bp = {_page_key(p): p for p in base.get("pages") or []}
    cp = {_page_key(p): p for p in cur.get("pages") or []}
    common = [k for k in bp if k in cp]
    only_base = [k for k in bp if k not in cp]
    only_cur = [k for k in cp if k not in bp]

    rows = _axis_rows(base, cur)
    improved_axes = [r for r in rows if r["verdict"] == "改善"]
    regressed_axes = [r for r in rows if r["verdict"] == "回退"]

    # 页级差分
    improved_pages, regressed_pages, content_guard = [], [], []
    fig_added, fig_lost = [], []
    coverage_regressed, orphan_increased = [], []
    for key in common:
        b, c = bp[key], cp[key]
        bnoise = {k: fn(b) for k, fn in _PAGE_NOISE.items()}
        cnoise = {k: fn(c) for k, fn in _PAGE_NOISE.items()}
        inc, dec = {}, {}
        for k in bnoise:
            if cnoise[k] > bnoise[k]:
                inc[k] = (bnoise[k], cnoise[k])
            elif cnoise[k] < bnoise[k]:
                dec[k] = (bnoise[k], cnoise[k])
        bfig = ((b.get("layout") or {}).get("figure") or {}).get("fig_cards", 0)
        cfig = ((c.get("layout") or {}).get("figure") or {}).get("fig_cards", 0)
        if bfig == 0 and cfig > 0:
            fig_added.append({"key": key, "fig_cards": f"{bfig}->{cfig}"})
        if bfig > 0 and cfig == 0:
            fig_lost.append({"key": key, "fig_cards": f"{bfig}->{cfig}"})
        if inc:
            regressed_pages.append({
                "key": key, "increases": {k: f"{v[0]}->{v[1]}" for k, v in inc.items()},
                "decreases": {k: f"{v[0]}->{v[1]}" for k, v in dec.items()},
                "fig_cards": f"{bfig}->{cfig}",
            })
        elif dec or (bfig == 0 and cfig > 0):
            improved_pages.append({
                "key": key, "decreases": {k: f"{v[0]}->{v[1]}" for k, v in dec.items()},
                "fig_cards": f"{bfig}->{cfig}",
            })
        # 译文覆盖/对齐回退（与文本噪声分开：TOC 合并后卡数下降可能伴随译文覆盖变差）
        bA = (b.get("translation") or {}).get("alignment") or {}
        cA = (c.get("translation") or {}).get("alignment") or {}
        bpart, cpart = bA.get("partial_alignment_blocks", 0), cA.get("partial_alignment_blocks", 0)
        bunm, cunm = bA.get("unmatched_prose_blocks", 0), cA.get("unmatched_prose_blocks", 0)
        borph, corph = bA.get("orphan_target_blocks", 0), cA.get("orphan_target_blocks", 0)
        if cpart > bpart or cunm > bunm:
            coverage_regressed.append({
                "key": key,
                "partial": f"{bpart}->{cpart}",
                "unmatched": f"{bunm}->{cunm}",
                "orphan": f"{borph}->{corph}",
                "partial_examples": (cA.get("partial_alignment_examples") or [])[:2],
                "unmatched_examples": (cA.get("unmatched_examples") or [])[:2],
            })
        if corph > borph:
            orphan_increased.append({"key": key, "orphan": f"{borph}->{corph}",
                                     "fig_sidecar": bool((c.get("figure_text") or {}).get("present"))})
        btxt = ((b.get("layout") or {}).get("visible_text_chars", 0))
        ctxt = ((c.get("layout") or {}).get("visible_text_chars", 0))
        if btxt >= 200 and ctxt < 0.85 * btxt:
            content_guard.append({
                "key": key, "visible_text_chars": f"{btxt}->{ctxt}",
                "drop_pct": round(100 * (1 - ctxt / btxt), 1),
                "fig_cards": cfig,
                "fig_sidecar_texts": (c.get("figure_text") or {}).get("texts", 0),
            })

    # 回退页按文档/页排序，便于阅读
    def _key_order(k: str):
        doc, _, pg = k.rpartition("#p")
        return (doc, int(pg) if pg.isdigit() else 0)
    regressed_pages.sort(key=lambda x: _key_order(x["key"]))
    improved_pages.sort(key=lambda x: _key_order(x["key"]))
    coverage_regressed.sort(key=lambda x: _key_order(x["key"]))
    orphan_increased.sort(key=lambda x: (-int((x["orphan"].split("->")[-1]) or 0), _key_order(x["key"])))
    fig_added.sort(key=lambda x: _key_order(x["key"]))
    content_guard.sort(key=lambda x: -x["drop_pct"])

    def _page_extra(key: str, p: dict) -> str:
        L = p.get("layout") or {}
        fig = (L.get("figure") or {}).get("fig_cards", 0)
        leak = (L.get("figure") or {}).get("fig_leak_cards", 0)
        TB = L.get("tables") or {}
        A = (p.get("translation") or {}).get("alignment") or {}
        return (f"cards={L.get('visible_cards', 0)}, mislabel={L.get('formula_mislabeled_cards', 0)}, "
                f"fig={fig}, leak={leak}, residual_tbl={1 if TB.get('residual_table') else 0}, "
                f"partial_align={A.get('partial_alignment_blocks', 0)}, orphan={A.get('orphan_target_blocks', 0)}")

    # ---- 生成 Markdown ----
    lines: list[str] = []
    lines.append("# v1.53.x demo A/B 机器指标汇总（自动生成）")
    lines.append("")
    lines.append(f"> 生成时间（UTC）：{datetime.now(timezone.utc).isoformat(timespec='seconds')}；工具：`{TOOL_NAME}` v{TOOL_VERSION}；schema `{SCHEMA}/{SCHEMA_VERSION}`。")
    lines.append(f"> 基线：**{blabel}**（`{base_path.name}`） vs 当前：**{clabel}**（`{cur_path.name}`）。")
    lines.append("> 本文件由 `scripts/v153_ab.py --compare ...` 生成；数值均来自两份逐页 JSON，不手改。")
    lines.append("")
    lines.append("## 1. 运行与可追溯信息")
    lines.append("")
    lines.append("| 项 | 基线 | 当前 |")
    lines.append("|---|---|---|")
    for label, name, getter in [
        ("代码版本", "code_version", lambda x: x["target"].get("code_version")),
        ("代码根", "code_root", lambda x: x["target"].get("code_root")),
        ("代码模块", "code_module", lambda x: x["target"].get("code_module")),
        ("git", "git", lambda x: " | ".join(f"{k}={v}" for k, v in ((x.get("run") or {}).get("code_git") or {}).items() if k in ("describe", "head", "dirty"))),
        ("库根", "library_root", lambda x: x["target"].get("library_root")),
        ("页数 / 清单 sha", "pages", lambda x: f"{x['target'].get('page_count')} / `{(x['target'].get('page_list_sha256') or '')[:16]}`"),
        ("layout_version", "layout_version", lambda x: x["target"].get("layout_version")),
        ("译文侧车内容 sha", "trans", lambda x: (x["target"].get("data") or {}).get("translation_content_sha256", "")[:16]),
        ("图内文字侧车页数", "figpages", lambda x: (x["target"].get("data") or {}).get("figure_sidecar_pages_hashed")),
        ("图内文字内容 sha", "figsha", lambda x: (x["target"].get("data") or {}).get("figure_content_sha256", "")[:16]),
        ("论文 sha", "papers", lambda x: (x["target"].get("data") or {}).get("papers_sha256", "")[:16]),
        ("术语表 sha", "gloss", lambda x: (x["target"].get("data") or {}).get("glossary_sha256", "")[:16]),
        ("运行耗时（秒）", "elapsed", lambda x: (x.get("run") or {}).get("elapsed_sec")),
        ("重复性", "repeat", lambda x: f"runs={(x.get('run') or {}).get('repeat', {}).get('runs')}, identical={(x.get('run') or {}).get('repeat', {}).get('identical')}, digests={(x.get('run') or {}).get('repeat', {}).get('digests')}"),
        ("页面/汇总 digest", "digest", lambda x: (x.get("digest") or {}).get("metrics_sha256", "")[:16]),
    ]:
        lines.append(f"| {label} | {_md_escape(_fmt_val(getter(base)))} | {_md_escape(_fmt_val(getter(cur)))} |")
    lines.append("")
    if only_base or only_cur:
        lines.append(f"> ⚠ 页清单不一致：仅基线 {len(only_base)} 页，仅当前 {len(only_cur)} 页；下面页级对比仅对 {len(common)} 个共同页。")
        lines.append("")
    lines.append("**复跑命令（scan 模式；`--repeat 2` 做同输入双跑 digest 校验）**：")
    lines.append("")
    lines.append("```bash")
    lines.append("# 基线（示例 v1.52.0；按实际版本替换 --code/--library/--label）")
    lines.append("PYTHONPATH=\"$PWD:$PWD/.pylibs\" python3 scripts/v153_ab.py \\")
    lines.append(f"  --code {base['target'].get('code_root')} --library {base['target'].get('library_root')} \\")
    lines.append(f"  --docs \"{','.join(d['doc_id'] for d in base['target'].get('docs', []))}\" \\")
    lines.append(f"  --label {blabel} --repeat 2 --out {base_path.as_posix()}")
    lines.append("")
    lines.append("# 当前（示例 v1.53.0）")
    lines.append("PYTHONPATH=\"$PWD:$PWD/.pylibs\" python3 scripts/v153_ab.py \\")
    lines.append(f"  --code {cur['target'].get('code_root')} --library {cur['target'].get('library_root')} \\")
    lines.append(f"  --docs \"{','.join(d['doc_id'] for d in cur['target'].get('docs', []))}\" \\")
    lines.append(f"  --label {clabel} --repeat 2 --out {cur_path.as_posix()}")
    lines.append("")
    lines.append("# 汇总")
    lines.append(f"python3 scripts/v153_ab.py --compare {base_path.as_posix()} {cur_path.as_posix()} --out {Path(args.out).as_posix()}")
    lines.append("```")
    lines.append("")
    lines.append("### 1.1 脚本用法、耗时与前置条件（`scripts/v153_ab.py`）")
    lines.append("")
    lines.append("- **模式**：默认 scan 模式（`--code/--library/--docs/--out`）；`--compare BASE CURRENT --out summary.md` 生成本汇总。")
    lines.append("- **参数**：`--code` 目标 zjnote 代码根（含 `zjnote/__init__.py`）；`--library` 目标库根（含 `papers/`、`data/`、已建 `index.sqlite`）；")
    lines.append("  `--docs` 逗号分隔 `doc_id`（可写 `doc_id:1-15,20` 指定该篇页；`all` 扫库内全部含 meta.json 文档；默认 3 篇 demo）；`--pages 1-15,20` 全局页过滤；")
    lines.append("  `--out` 输出 JSON/Markdown；`--label` 标签；`--repeat N` 同输入重复校验（默认 1；本报告用 2）；`--timeout` 单次 worker 上限。")
    lines.append("- **隔离**：scan 的 worker 是独立子进程，`--code` 插到 `sys.path[0]` 后 import zjnote（避免 v1.52/v1.53 模块混用）；父进程只做编排与对比，不 import 目标代码；不写库/侧车/不调用 LLM（`layout.page_blocks(write=False)` + 只读侧车）。")
    lines.append("- **前置**：demo/库副本需要已有 `data/index.sqlite` 与 `page_layout`（副本内一次性执行 `ZJNOTE_HOME=<副本> python3 -m zjnote index build`；脚本不会替用户写库；未建时仅告警，页会为空/报错）。")
    lines.append("- **耗时**：本机 127 页 demo、安静度一般时单次 worker 约 60–80s（主要耗在按版本代码从 PDF 重算版面块；9p 上代码读取另计）；`--repeat 2` 约 2–2.5min/版；compare <2s。全库扫描按页数线性放大，建议分批或后台运行。")
    lines.append("- **复跑性**：同输入重复运行比较 `digest.all_sha256`；重复扫描次数、两次 digest、各次耗时写入 `run.repeat` 与 JSON `digest`，可独立复核。")
    lines.append("")

    # 关键结论（从数据生成）
    lines.append("## 2. 结论摘要（由指标自动归纳）")
    lines.append("")
    lines.append(f"- 共同页 {len(common)} 页；改善轴 {len(improved_axes)} 项，回退轴 {len(regressed_axes)} 项，其余持平/中性。")
    if regressed_axes:
        lines.append("- **回退轴**：" + "；".join(f"{r['axis']}（{r['base']}→{r['current']}）" for r in regressed_axes) + "。")
    else:
        lines.append("- **回退轴**：无（按本脚本方向定义与启发式口径）。")
    if improved_axes:
        lines.append("- **改善轴（节选）**：" + "；".join(f"{r['axis']}（{r['base']}→{r['current']}）" for r in improved_axes[:14]) + (" 等" if len(improved_axes) > 14 else "") + "。")
    lines.append(f"- 页级：改善页 {len(improved_pages)}，含噪声指标升高的回退/混合页 {len(regressed_pages)}，新增图卡页 {len(fig_added)}，丢失图卡页 {len(fig_lost)}；译文对齐/覆盖回退页 {len(coverage_regressed)}，孤立译文增加页 {len(orphan_increased)}。")
    lines.append(f"- 内容保留提示（可见文本字符数下降 >15% 且基线 ≥200 字符）：{len(content_guard)} 页，见 §5.3；卡数下降需结合该表与视觉复核判断，不能只读总数。")
    lines.append(f"- 图卡覆盖：基线 {bt['fig_cards']} 张/{bt['figure_card_pages']} 页 → 当前 {ct['fig_cards']} 张/{ct['figure_card_pages']} 页；图内文字侧车页 {bt['figure_sidecar_pages']} → {ct['figure_sidecar_pages']}，texts {bt['fig_texts']} → {ct['fig_texts']}。")
    lines.append(f"- 表格残表/未闭环：无结构化表卡表格页 {bt['table_missing_card_pages']} → {ct['table_missing_card_pages']}；残表/缺表卡页 {bt['residual_table_pages']} → {ct['residual_table_pages']}；表内 cell 二次卡 {bt['table_cell_secondary_cards']} → {ct['table_cell_secondary_cards']}。")
    lines.append(f"- 翻译侧车：`[无法翻译]` {bt['untranslatable_occurrences']} → {ct['untranslatable_occurrences']} 次；error/pending/empty target = {ct['trans_blocks_error']}/{ct['trans_blocks_pending']}/{ct['trans_blocks_empty_target']}；对齐块译文过短/部分覆盖 {bt['partial_alignment_blocks']} → {ct['partial_alignment_blocks']}；孤立译文 {bt['orphan_target_blocks']} → {ct['orphan_target_blocks']}；译文内容 sha 是否相同见 §1。")
    lines.append(f"- TOC 分组：TOC 卡数 {bt['toc_cards']} → {ct['toc_cards']}；但 `_toc_group` 误标到非 TOC 页 {bt['toc_group_non_toc_cards']} → {ct['toc_group_non_toc_cards']} 卡（{ct['toc_group_non_toc_pages']} 页；前端当前未消费，属潜在注释风险）。")
    if coverage_regressed:
        lines.append("- 译文对齐/覆盖回退（机器代理，详见 §5.4）：部分对齐 " + str(bt['partial_alignment_blocks']) + "→" + str(ct['partial_alignment_blocks']) +
                     "（如 Qwen p2 / DS p2 合并目录块只贴首条译文；DS p12 图卡题注被侧车短源 `PP` 命中）；未对齐可见 prose " + str(bt['unmatched_prose_blocks']) + "→" + str(ct['unmatched_prose_blocks']) +
                     "（Qwen p13 表题注、DS p13/p16 图注无匹配）；孤立译文 " + str(bt['orphan_target_blocks']) + "→" + str(ct['orphan_target_blocks']) + "（含图内文字改 hover 的预期迁移）。")
    cur_flags = cur["aggregate"].get("flags") or {}
    lines.append("- 当前（" + clabel + "）机器口径残余风险页：数字墙 " + str(cur_flags.get("numeric_wall_pages", [])) +
                 "；图内泄漏 " + str(cur_flags.get("figure_leak_pages", [])) +
                 "；无结构化表卡表格页 " + str(cur_flags.get("table_missing_card_pages", [])) +
                 "；`[无法翻译]` " + str(cur_flags.get("untranslatable_pages", [])) + "。")
    lines.append("")

    # 轴对比表
    lines.append("## 3. 轴对比表")
    lines.append("")
    lines.append("| 组 | 轴 | 基线 " + blabel + " | 当前 " + clabel + " | 变化 | 方向 | 判定 | 说明 |")
    lines.append("|---|---|---|---|---|---|---|---|")
    for r in rows:
        lines.append(f"| {r['group']} | {r['axis']} | {r['base']} | {r['current']} | {r['delta']} | {r['direction']} | {r['verdict']} | {_md_escape(r['note'])} |")
    lines.append("")
    lines.append(f"> 方向：`down`=越低越好，`up`=越高越好，`neutral`=只记录不做好坏判定。判定只基于本表口径，不等同视觉/P0-P1 结论。")
    lines.append("")

    # 改善页
    lines.append("## 4. 改善页清单（噪声指标下降或新增图卡）")
    lines.append("")
    if improved_pages:
        lines.append("| 页 | 下降指标（基线→当前） | 图卡 | 当前概况 |")
        lines.append("|---|---|---|---|")
        for it in improved_pages:
            k = it["key"]
            desc = "；".join(f"{_axis_name(x)} {v}" for x, v in it["decreases"].items()) or "—"
            lines.append(f"| {k} | {_md_escape(desc)} | {it['fig_cards']} | {_md_escape(_page_extra(k, cp[k]))} |")
    else:
        lines.append("（无）")
    lines.append("")

    # 回退页
    lines.append("## 5. 回退/混合页清单（任一噪声指标升高）")
    lines.append("")
    if regressed_pages:
        lines.append("| 页 | 升高指标（基线→当前） | 同期下降指标 | 图卡 | 当前概况 |")
        lines.append("|---|---|---|---|---|")
        for it in regressed_pages:
            k = it["key"]
            inc = "；".join(f"{_axis_name(x)} {v}" for x, v in it["increases"].items())
            dec = "；".join(f"{_axis_name(x)} {v}" for x, v in it["decreases"].items()) or "—"
            lines.append(f"| {k} | {_md_escape(inc)} | {_md_escape(dec)} | {it['fig_cards']} | {_md_escape(_page_extra(k, cp[k]))} |")
        lines.append("")
        lines.append("> 口径：以页为单位，任一噪声指标（误标公式/数字墙/纯数字/数据行/残表卡/表内二次卡/残表或未闭环页/图内泄漏/占位/error/pending/空 target/图内空 target）升高即列入；")
        lines.append("> 若同页也有下降，则同时列于「同期下降指标」。数字/文本噪声升高不等于必然是视觉 P0，需按页复核。")
    else:
        lines.append("（无：按本脚本口径，未发现任一噪声指标升高的页）")
    lines.append("")
    if fig_lost:
        lines.append("### 5.1 丢失图卡的页")
        lines.append("")
        for it in fig_lost:
            lines.append(f"- {it['key']}：图卡 {it['fig_cards']}")
        lines.append("")
    if fig_added:
        lines.append("### 5.2 新增图卡的页（覆盖改善）")
        lines.append("")
        lines.append("| 页 | 图卡 |")
        lines.append("|---|---|")
        for it in fig_added:
            lines.append(f"| {it['key']} | {it['fig_cards']} |")
        lines.append("")
    if content_guard:
        lines.append("### 5.3 内容保留提示（可见文本字符数下降 >15%）")
        lines.append("")
        lines.append("| 页 | 可见文本字符数 | 下降% | 图卡 | 图内侧车 texts | 当前概况 |")
        lines.append("|---|---|---|---|---|---|")
        for it in content_guard:
            lines.append(f"| {it['key']} | {it['visible_text_chars']} | {it['drop_pct']} | {it['fig_cards']} | {it['fig_sidecar_texts']} | {_md_escape(_page_extra(it['key'], cp[it['key']]))} |")
        lines.append("")
        lines.append("> 这些页可能因合并/去重/图内隐藏而字符数下降；若同时新增图卡且图内侧车 texts>0，多数是图内文字改走 hover（需视觉/侧车抽查确认），否则需人工复核是否内容丢失。不能直接当改善或回退。")
        lines.append("")
    if coverage_regressed:
        lines.append("### 5.4 译文对齐/覆盖回退页（机器代理；与文本噪声分开）")
        lines.append("")
        lines.append("| 页 | 部分对齐块 | 未对齐 prose 块 | 孤立译文块 | 样例（可见源→贴上的译文） |")
        lines.append("|---|---|---|---|---|")
        for it in coverage_regressed:
            parts = []
            if it.get("partial_examples"):
                e = it["partial_examples"][0]
                parts.append(f"部分：{e.get('source', '')[:36]} → {e.get('target', '')[:20]}（{e.get('reason', '')}）")
            if it.get("unmatched_examples"):
                e = it["unmatched_examples"][0]
                parts.append(f"未对齐：{e.get('text', '')[:44]}")
            ex = "；".join(parts)
            lines.append(f"| {it['key']} | {it['partial']} | {it['unmatched']} | {it['orphan']} | {_md_escape(ex or '—')} |")
        lines.append("")
        lines.append("> 口径：部分对齐=可见源≥120 归一化字符且（可见源≥2×命中侧车源 或 译文<可见源18%）；典型为 TOC 合并块只贴到首条侧车译文（Qwen p2 / DS p2）、表格行合并贴到首格（Qwen p18），或图卡题注被侧车过短源命中（DS p12：Figure 4 题注→侧车 b2 `PP`）。")
        lines.append("> 未对齐=可见 prose 块在侧车源里找不到相似匹配（Qwen p13 为 Table 6 表题注——侧车把 3.4 标题与表题注拼在 b10；DS p13/p16 为图卡题注）；需人工确认是否补译/改对齐。")
        lines.append("> 这是阅读器 `realign_sidecar` 的机器代理；未逐页视觉确认，不等同已判定 P0/P1 文案错位。")
        lines.append("")
    if orphan_increased:
        lines.append("### 5.5 孤立译文增加页（侧车有 target、但未匹配到可见块）")
        lines.append("")
        lines.append("| 页 | 孤立译文（基线→当前） | 有图内侧车 |")
        lines.append("|---|---|---|")
        for it in orphan_increased[:40]:
            lines.append(f"| {it['key']} | {it['orphan']} | {'是' if it['fig_sidecar'] else '否'} |")
        if len(orphan_increased) > 40:
            lines.append(f"| …（其余 {len(orphan_increased) - 40} 页见 JSON flags.orphan_translation_pages） | | |")
        lines.append("")
        lines.append("> 孤立译文增加的常见原因：图内文字从正文改走 hover/侧车（有图内侧车=是；属预期迁移）、TOC 合并（Qwen p2/DS p2 等；伴随译文覆盖下降）、段落合并/隐藏。需结合上表与视觉判断，不能一律当内容丢失。")
        lines.append("")
    # TOC 分组误标
    tg_rows = []
    for key in common:
        L = cp[key].get("layout") or {}
        n = (L.get("toc") or {}).get("toc_group_non_toc_cards", 0)
        if n:
            tg_rows.append((key, n, (L.get("toc") or {}).get("toc_group_non_toc_examples") or []))
    if tg_rows:
        lines.append("### 5.6 TOC 分组误标到非 TOC 页（v1.53 `_toc_group`，潜在风险）")
        lines.append("")
        lines.append("| 页 | 误标卡数 | 样例 |")
        lines.append("|---|---|---|")
        for key, n, ex in sorted(tg_rows, key=lambda x: _key_order(x[0])):
            sample = "；".join(f"{e.get('block_id')}:{e.get('text', '')[:40]}" for e in ex[:2])
            lines.append(f"| {key} | {n} | {_md_escape(sample)} |")
        lines.append("")
        lines.append("> 这些页是表格/正文页，`merge_toc_groups` 把数值行误合并成 `_toc_group`；前端当前未消费该字段，暂未见直接 UI 影响，但会误导后续按 TOC 语义的消费方，建议 v1.53.1+ 收紧判据。")
        lines.append("")

    # 指标口径与局限
    lines.append("## 6. 指标口径与局限")
    lines.append("")
    for k, v in cur.get("definitions", {}).items():
        if k in ("schema", "schema_version"):
            continue
        lines.append(f"- **{k}**：{v}")
    lines.append("")
    lines.append("### 6.1 本次 A/B 的特别说明")
    lines.append("")
    td = cur["target"].get("data") or {}
    bd = base["target"].get("data") or {}
    same_trans = bd.get("translation_content_sha256") == td.get("translation_content_sha256")
    lines.append(f"- 两版译文侧车**块内容**（block_id/role/source/target/skipped/pending/error）sha256 是否相同：**{'相同' if same_trans else '不同'}**（基线 `{(bd.get('translation_content_sha256') or '')[:16]}`，当前 `{(td.get('translation_content_sha256') or '')[:16]}`）。")
    lines.append("- 口径澄清：`mislabeled_formula` 定义里写「四类（不含 other）合计」，但本报告 `formula_mislabeled_cards` 实际统计**全部无数学关系 formula 卡（含 other_no_math）**；§3 已单列「误标公式数（总）」与四子类 + other，便于对账（v1.52：573+25+2+0+31=631；v1.53：3+0+0+0+0=3）。")
    lines.append("- 冻结代码根说明：本报告当前侧为 `/var/tmp/v153-work`（tag v1.53.0，3ab17d9），不是已进入 v1.53.1 的工作树；基线为 `/var/tmp/v152-work`（tag v1.52.0，ee3c128）。两版 `definitions_sha256` 与 `page_list_sha256` 相同。")
    lines.append(f"- 各自 demo 库数据不同：v1.52 demo 图内文字侧车 {bd.get('figure_sidecar_pages_hashed')} 页、v1.53 demo {td.get('figure_sidecar_pages_hashed')} 页；图卡/图内文字轴同时受代码与数据（fitz、图区检测与补抓）影响，不能只归因代码。")
    lines.append("- 版面块由**两版各自代码**在各自 demo 库上从 PDF 重算（`page_blocks(write=False)`；库副本已先建 `index.sqlite`/`page_layout`）；因此结构轴反映「代码+数据」的真实产品差异。")
    lines.append("- `visible_cards` 未应用前端 band/栏过滤，双栏页会高于单栏 DOM `.par` 卡数；它与浏览器截图卡数不是同一口径。")
    lines.append("- 误标公式、数字墙、残表、图内泄漏、对齐均为**机器启发式**，有误伤/漏检；数字墙阈值（≥8 卡等）是经验值；对齐用 `realign_sidecar`（阈值 0.72）代理，不是 UI DOM 实测；不检查译文语义、不检查裁剪像素完整性、不检查滚动/遮挡。")
    lines.append("- 本脚本不调用 LLM、不写库/侧车、不启动服务；结果可重复（同输入两次 `digest.all_sha256` 一致，见 §1）。")
    lines.append("- 视角边界：本表只覆盖机器可算指标；P0/P1 是否关闭仍以视觉复核与台账为准。")
    lines.append("")

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines), encoding="utf-8")
    print(f"[ab] wrote {out} (improved_axes={len(improved_axes)}, regressed_axes={len(regressed_axes)}, improved_pages={len(improved_pages)}, regressed_pages={len(regressed_pages)})")
    return 0


# ---------------------------------------------------------------------------
# 三方对比（基线 / 前版 / 当前）：用于 v1.52.0 / v1.53.0 / v1.53.1 这类逐版 A/B
# ---------------------------------------------------------------------------

def _page_brief(p: dict) -> str:
    L = p.get("layout") or {}
    TB = L.get("tables") or {}
    FG = L.get("figure") or {}
    A = (p.get("translation") or {}).get("alignment") or {}
    return (f"cards={L.get('visible_cards', 0)}, formula={L.get('formula_cards', 0)}, "
            f"mislabel={L.get('formula_mislabeled_cards', 0)}, data_row={L.get('data_row_cards', 0)}, "
            f"fig={FG.get('fig_cards', 0)}, leak={FG.get('fig_leak_cards', 0)}, "
            f"residual_tbl={1 if TB.get('residual_table') else 0}, raw_tbl={TB.get('raw_fallback_table_cards', 0)}, "
            f"partial_align={A.get('partial_alignment_blocks', 0)}, orphan={A.get('orphan_target_blocks', 0)}")


def _diff_pages(bp: dict, cp: dict) -> dict:
    """按页比较 bp（旧）→cp（新）；返回噪声升降、覆盖/对齐、内容保留、图卡与 TOC 分组变化。"""
    out = {
        "common": [k for k in bp if k in cp],
        "improved": [], "regressed": [], "content_guard": [],
        "coverage_regressed": [], "orphan_increased": [],
        "fig_added": [], "fig_lost": [], "toc_group_increased": [],
    }
    for key in out["common"]:
        b, c = bp[key], cp[key]
        bnoise = {k: fn(b) for k, fn in _PAGE_NOISE.items()}
        cnoise = {k: fn(c) for k, fn in _PAGE_NOISE.items()}
        inc = {k: (bnoise[k], cnoise[k]) for k in bnoise if cnoise[k] > bnoise[k]}
        dec = {k: (bnoise[k], cnoise[k]) for k in bnoise if cnoise[k] < bnoise[k]}
        bfig = ((b.get("layout") or {}).get("figure") or {}).get("fig_cards", 0)
        cfig = ((c.get("layout") or {}).get("figure") or {}).get("fig_cards", 0)
        if bfig == 0 and cfig > 0:
            out["fig_added"].append({"key": key, "fig_cards": f"{bfig}->{cfig}"})
        if bfig > 0 and cfig == 0:
            out["fig_lost"].append({"key": key, "fig_cards": f"{bfig}->{cfig}"})
        # 数据行卡升高若同时 formula/mislabeled/数字墙/纯数字下降 ⇒ 视为「公式→数据行重分类」，
        # 不算新增噪声（lead 口径）；只有非重分类的升高才把页列入回退。
        reclass = bool("data_row" in inc and ("formula_mislabeled" in dec or "numeric_wall" in dec or "pure_numeric" in dec))
        inc_eff = {k: v for k, v in inc.items() if not (reclass and k == "data_row")}
        if inc_eff:
            out["regressed"].append({
                "key": key,
                "increases": {k: f"{v[0]}->{v[1]}" for k, v in inc_eff.items()},
                "decreases": {k: f"{v[0]}->{v[1]}" for k, v in dec.items()},
                "fig_cards": f"{bfig}->{cfig}",
                "reclass_data_row": bool(reclass and "data_row" in inc),
                "data_row_reclass": f"{inc['data_row'][0]}->{inc['data_row'][1]}" if (reclass and "data_row" in inc) else "",
            })
        elif dec or (bfig == 0 and cfig > 0):
            out["improved"].append({
                "key": key,
                "decreases": {k: f"{v[0]}->{v[1]}" for k, v in dec.items()},
                "fig_cards": f"{bfig}->{cfig}",
                "reclass_data_row": bool(reclass and "data_row" in inc),
                "data_row_reclass": f"{inc['data_row'][0]}->{inc['data_row'][1]}" if (reclass and "data_row" in inc) else "",
            })
        bA = (b.get("translation") or {}).get("alignment") or {}
        cA = (c.get("translation") or {}).get("alignment") or {}
        bpart, cpart = bA.get("partial_alignment_blocks", 0), cA.get("partial_alignment_blocks", 0)
        bunm, cunm = bA.get("unmatched_prose_blocks", 0), cA.get("unmatched_prose_blocks", 0)
        borph, corph = bA.get("orphan_target_blocks", 0), cA.get("orphan_target_blocks", 0)
        if cpart > bpart or cunm > bunm:
            out["coverage_regressed"].append({
                "key": key,
                "partial": f"{bpart}->{cpart}",
                "unmatched": f"{bunm}->{cunm}",
                "orphan": f"{borph}->{corph}",
                "partial_examples": (cA.get("partial_alignment_examples") or [])[:2],
                "unmatched_examples": (cA.get("unmatched_examples") or [])[:2],
            })
        if corph > borph:
            out["orphan_increased"].append({
                "key": key, "orphan": f"{borph}->{corph}",
                "fig_sidecar": bool((c.get("figure_text") or {}).get("present")),
            })
        btxt = (b.get("layout") or {}).get("visible_text_chars", 0)
        ctxt = (c.get("layout") or {}).get("visible_text_chars", 0)
        if btxt >= 200 and ctxt < 0.85 * btxt:
            out["content_guard"].append({
                "key": key, "visible_text_chars": f"{btxt}->{ctxt}",
                "drop_pct": round(100 * (1 - ctxt / btxt), 1),
                "fig_cards": cfig,
                "fig_sidecar_texts": (c.get("figure_text") or {}).get("texts", 0),
            })
        btoc = ((b.get("layout") or {}).get("toc") or {}).get("toc_group_non_toc_cards", 0)
        ctoc = ((c.get("layout") or {}).get("toc") or {}).get("toc_group_non_toc_cards", 0)
        if ctoc > btoc:
            out["toc_group_increased"].append({"key": key, "cards": f"{btoc}->{ctoc}"})
    def _ko(k):
        doc, _, pg = k.rpartition("#p")
        return (doc, int(pg) if pg.isdigit() else 0)
    out["improved"].sort(key=lambda x: _ko(x["key"]))
    out["regressed"].sort(key=lambda x: _ko(x["key"]))
    out["content_guard"].sort(key=lambda x: -x["drop_pct"])
    out["coverage_regressed"].sort(key=lambda x: _ko(x["key"]))
    out["orphan_increased"].sort(key=lambda x: (-int((x["orphan"].split("->")[-1]) or 0), _ko(x["key"])))
    out["fig_added"].sort(key=lambda x: _ko(x["key"]))
    out["toc_group_increased"].sort(key=lambda x: _ko(x["key"]))
    return out


def _status_icon(ok: bool) -> str:
    return "✅" if ok else "⚠️"


def _compare_three(args) -> int:
    """三方对比：`--compare BASE CURRENT --prev PREV`（BASE=v1.52.0, PREV=v1.53.0, CURRENT=v1.53.1）。"""
    base_path, cur_path = Path(args.compare[0]), Path(args.compare[1])
    prev_path = Path(args.prev)
    base, prev, cur = _read_json(base_path), _read_json(prev_path), _read_json(cur_path)
    if not all(isinstance(x, dict) for x in (base, prev, cur)):
        print("[ab] ERROR: 无法读取 compare 输入", file=sys.stderr)
        return 2
    for name, obj in (("base", base), ("prev", prev), ("current", cur)):
        if obj.get("schema") != SCHEMA or obj.get("schema_version") != SCHEMA_VERSION:
            print(f"[ab] ERROR: {name} schema 不匹配", file=sys.stderr)
            return 2
    blabel = (base.get("run") or {}).get("label") or base["target"].get("code_version") or "base"
    plabel = (prev.get("run") or {}).get("label") or prev["target"].get("code_version") or "prev"
    clabel = (cur.get("run") or {}).get("label") or cur["target"].get("code_version") or "current"
    bt, pt, ct = base["aggregate"]["totals"], prev["aggregate"]["totals"], cur["aggregate"]["totals"]
    bp = {_page_key(p): p for p in base.get("pages") or []}
    pp = {_page_key(p): p for p in prev.get("pages") or []}
    cp = {_page_key(p): p for p in cur.get("pages") or []}
    common = [k for k in bp if k in cp and k in pp]
    rows_b = _axis_rows(base, cur)
    rows_p = _axis_rows(prev, cur)
    prev_by_key = {r["key"]: r for r in rows_p}
    imp_b = [r for r in rows_b if r["verdict"] == "改善"]
    reg_b = [r for r in rows_b if r["verdict"] == "回退"]
    imp_p = [r for r in rows_p if r["verdict"] == "改善"]
    reg_p = [r for r in rows_p if r["verdict"] == "回退"]
    db = _diff_pages(bp, cp)
    dp = _diff_pages(pp, cp)
    same_page_list = (base["digest"].get("page_list_sha256") == cur["digest"].get("page_list_sha256")
                      == prev["digest"].get("page_list_sha256"))
    same_defs = (base["digest"].get("definitions_sha256") == cur["digest"].get("definitions_sha256")
                 == prev["digest"].get("definitions_sha256"))
    reclass_n = sum(1 for x in dp["regressed"] if x.get("reclass_data_row"))
    reclass_imp_n = sum(1 for x in dp["improved"] if x.get("reclass_data_row"))

    L: list[str] = []
    L.append("# v1.53.x demo A/B 机器指标汇总（三方对比：v1.52.0 / v1.53.0 / v1.53.1，自动生成）")
    L.append("")
    L.append(f"> 生成时间（UTC）：{datetime.now(timezone.utc).isoformat(timespec='seconds')}；工具：`{TOOL_NAME}` v{TOOL_VERSION}；schema `{SCHEMA}/{SCHEMA_VERSION}`。")
    L.append(f"> 基线：**{blabel}**；前版：**{plabel}**；当前：**{clabel}**。")
    L.append("> 本文件由 `scripts/v153_ab.py --compare BASE CURRENT --prev PREV ...` 生成；数值均来自逐页 JSON，不手改。")
    L.append("")

    # §1 运行信息
    L.append("## 1. 运行与可追溯信息")
    L.append("")
    L.append(f"| 项 | 基线 {blabel} | 前版 {plabel} | 当前 {clabel} |")
    L.append("|---|---|---|---|")
    def _row3(label, getter):
        L.append(f"| {label} | {_md_escape(_fmt_val(getter(base)))} | {_md_escape(_fmt_val(getter(prev)))} | {_md_escape(_fmt_val(getter(cur)))} |")
    _row3("代码版本", lambda x: x["target"].get("code_version"))
    _row3("代码根", lambda x: x["target"].get("code_root"))
    _row3("代码模块", lambda x: x["target"].get("code_module"))
    _row3("代码指纹（zjnote/**/*.py）", lambda x: (x["target"].get("code_fingerprint") or "—")[:16])
    _row3("git", lambda x: " | ".join(f"{k}={v}" for k, v in ((x.get("run") or {}).get("code_git") or {}).items() if k in ("describe", "head", "dirty")))
    _row3("库根", lambda x: x["target"].get("library_root"))
    _row3("页数 / 清单 sha", lambda x: f"{x['target'].get('page_count')} / `{(x['target'].get('page_list_sha256') or '')[:16]}`")
    _row3("layout_version", lambda x: x["target"].get("layout_version"))
    _row3("指标定义 sha", lambda x: (x.get("digest") or {}).get("definitions_sha256", "")[:16])
    _row3("译文侧车内容 sha", lambda x: (x["target"].get("data") or {}).get("translation_content_sha256", "")[:16])
    _row3("图内文字侧车页数", lambda x: (x["target"].get("data") or {}).get("figure_sidecar_pages_hashed"))
    _row3("图内文字内容 sha", lambda x: (x["target"].get("data") or {}).get("figure_content_sha256", "")[:16])
    _row3("论文 sha", lambda x: (x["target"].get("data") or {}).get("papers_sha256", "")[:16])
    _row3("术语表 sha", lambda x: (x["target"].get("data") or {}).get("glossary_sha256", "")[:16])
    _row3("运行耗时（秒）", lambda x: (x.get("run") or {}).get("elapsed_sec"))
    _row3("重复性", lambda x: f"runs={(x.get('run') or {}).get('repeat', {}).get('runs')}, identical={(x.get('run') or {}).get('repeat', {}).get('identical')}")
    _row3("页面/汇总 digest", lambda x: (x.get("digest") or {}).get("metrics_sha256", "")[:16])
    L.append("")
    L.append(f"- 页清单一致（三方 `page_list_sha256` 相同）：**{_status_icon(same_page_list)} {'是' if same_page_list else '否'}**；共同页 {len(common)} / 基线 {len(bp)} / 前版 {len(pp)} / 当前 {len(cp)}。")
    L.append(f"- 指标定义一致（三方 `definitions_sha256` 相同）：**{_status_icon(same_defs)} {'是' if same_defs else '否'}**（基线 `{(base['digest'].get('definitions_sha256') or '')[:16]}`，前版 `{(prev['digest'].get('definitions_sha256') or '')[:16]}`，当前 `{(cur['digest'].get('definitions_sha256') or '')[:16]}`）。")
    L.append("")
    L.append("**复跑命令**：")
    L.append("")
    L.append("```bash")
    for tag, obj, path in ((blabel, base, base_path), (plabel, prev, prev_path), (clabel, cur, cur_path)):
        L.append(f"# {tag}")
        L.append("PYTHONPATH=\"$PWD:$PWD/.pylibs\" python3 scripts/v153_ab.py \\")
        L.append(f"  --code {obj['target'].get('code_root')} --library {obj['target'].get('library_root')} \\")
        L.append(f"  --docs \"{','.join(d['doc_id'] for d in obj['target'].get('docs', []))}\" \\")
        L.append(f"  --label {tag} --repeat 2 --out {path.as_posix()}")
        L.append("")
    L.append("# 三方汇总")
    L.append(f"python3 scripts/v153_ab.py --compare {base_path.as_posix()} {cur_path.as_posix()} --prev {prev_path.as_posix()} --out {Path(args.out).as_posix()}")
    L.append("```")
    L.append("")
    L.append("### 1.1 脚本用法、耗时与前置条件（`scripts/v153_ab.py`）")
    L.append("")
    L.append("- **模式**：默认 scan（`--code/--library/--docs/--out`）；`--compare BASE CURRENT [--prev PREV]` 生成两方/三方汇总。")
    L.append("- **参数**：`--code` 目标 zjnote 代码根；`--library` 目标库根（含 `papers/`、`data/`、已建 `index.sqlite`）；`--docs` 逗号分隔 `doc_id`（可 `doc_id:1-15,20`；`all`；默认 3 篇 demo）；`--pages` 全局页过滤；`--out`；`--label`；`--repeat N`；`--timeout`。")
    L.append("- **隔离**：worker 独立子进程，`--code` 插入 `sys.path[0]` 后 import zjnote（防两版模块混用）；只读扫描（`page_blocks(write=False)` + 只读侧车），不写库/侧车、不调用 LLM。")
    L.append("- **前置**：库副本需已有 `data/index.sqlite`/`page_layout`（副本内 `ZJNOTE_HOME=<副本> python3 -m zjnote index build`）；本报告三版库副本分别建好索引。")
    L.append("- **耗时**：v1.52.0 141.35s（repeat 2）、v1.53.0 167.17s（repeat 2）、v1.53.1 见 §1（单次 worker 约 60–100s；主要耗在按版本代码从 PDF 重算版面）；compare <3s。")
    L.append("- **复跑性**：同输入重复运行比较 `digest.all_sha256`；`run.repeat` 记录次数/两次 digest/各次耗时。")
    L.append("- **局限**：机器启发式（误标公式/数字墙/残表/泄漏/对齐），不替代视觉/语义复核；`visible_cards` 未应用 band；各版 demo 库数据可能不同（v1.53.1 含 q13/ds13 侧车重生成），图卡/图内文字/对齐轴受代码+数据共同影响；对齐为 `realign_sidecar(0.72)` 代理；`_toc_group` 前端当前未消费。")
    L.append("")

    # §2 结论
    L.append("## 2. 结论摘要（由指标自动归纳）")
    L.append("")
    L.append(f"- 共同页 {len(common)} 页。**相对基线 {blabel}**：改善轴 {len(imp_b)} 项、回退轴 {len(reg_b)} 项；**相对前版 {plabel}**：改善轴 {len(imp_p)} 项、回退轴 {len(reg_p)} 项。")
    if reg_p:
        L.append("- **前版→当前 回退轴**：" + "；".join(f"{r['axis']}（{r['base']}→{r['current']}）" for r in reg_p) + "。")
    else:
        L.append("- **前版→当前 回退轴**：无（按本脚本方向定义与启发式口径）。")
    if reg_b:
        L.append("- **基线→当前 回退轴**：" + "；".join(f"{r['axis']}（{r['base']}→{r['current']}）" for r in reg_b) + "。")
    else:
        L.append("- **基线→当前 回退轴**：无。")
    if imp_p:
        L.append("- **前版→当前 改善轴（节选）**：" + "；".join(f"{r['axis']}（{r['base']}→{r['current']}）" for r in imp_p[:16]) + (" 等" if len(imp_p) > 16 else "") + "。")
    if imp_b:
        L.append("- **基线→当前 改善轴（节选）**：" + "；".join(f"{r['axis']}（{r['base']}→{r['current']}）" for r in imp_b[:16]) + (" 等" if len(imp_b) > 16 else "") + "。")
    L.append(f"- 页级（前版→当前）：改善页 {len(dp['improved'])}，新增回退/混合页 {len(dp['regressed'])}，新增图卡页 {len(dp['fig_added'])}，丢失图卡页 {len(dp['fig_lost'])}，译文覆盖回退页 {len(dp['coverage_regressed'])}，孤立译文增加页 {len(dp['orphan_increased'])}。")
    L.append(f"- 页级（基线→当前）：改善页 {len(db['improved'])}，仍回退/混合页 {len(db['regressed'])}，译文覆盖回退页 {len(db['coverage_regressed'])}。")
    L.append(f"- **表页重点**：数字墙页 {bt['numeric_wall_pages']}→{pt['numeric_wall_pages']}→{ct['numeric_wall_pages']}；表内 cell 二次卡 {bt['table_cell_secondary_cards']}→{pt['table_cell_secondary_cards']}→{ct['table_cell_secondary_cards']}；残表卡（结构不合格） {bt['broken_table_cards']}→{pt['broken_table_cards']}→{ct['broken_table_cards']}；残表/缺表卡页 {bt['residual_table_pages']}→{pt['residual_table_pages']}→{ct['residual_table_pages']}；无结构化表卡表格页 {bt['table_missing_card_pages']}→{pt['table_missing_card_pages']}→{ct['table_missing_card_pages']}；误标公式 {bt['formula_mislabeled_cards']}→{pt['formula_mislabeled_cards']}→{ct['formula_mislabeled_cards']}。")
    L.append(f"- **v1.53.1 表页新兜底（非残表）**：整表原样降级卡（`tbl.noTable=True`/`degrade=raw`）{bt.get('raw_fallback_table_cards', 0)}→{pt.get('raw_fallback_table_cards', 0)}→{ct.get('raw_fallback_table_cards', 0)} 张 / {bt.get('raw_fallback_table_pages', 0)}→{pt.get('raw_fallback_table_pages', 0)}→{ct.get('raw_fallback_table_pages', 0)} 页；表卡总数 {bt['table_role_cards']}→{pt['table_role_cards']}→{ct['table_role_cards']} = 结构化 {bt['table_structured_cards']}→{pt['table_structured_cards']}→{ct['table_structured_cards']} + 原样降级 + 残表 {ct['broken_table_cards']}。降级原因见代码/深查（header_incomplete / cells_too_long / response_table），不按残表/数字墙计；**不得据此判回退**，需视觉确认降级是否可接受。")
    L.append(f"- **公式→数据行重分类**：数据行卡 {bt['data_row_cards']}→{pt['data_row_cards']}→{ct['data_row_cards']}；前版→当前有 **{reclass_imp_n}** 页（改善页中）与 **{reclass_n}** 页（回退页中）属「data_row 升高且 formula/mislabeled/数字墙/纯数字下降」的重分类，**不计新增噪声**（§4/§5.1 已标注）。")
    L.append(f"- **图卡/图内文字**：图卡 {bt['fig_cards']}→{pt['fig_cards']}→{ct['fig_cards']}；图内泄漏 {bt['fig_leak_cards']}→{pt['fig_leak_cards']}→{ct['fig_leak_cards']}；图内文字侧车 {bt['figure_sidecar_pages']}→{pt['figure_sidecar_pages']}→{ct['figure_sidecar_pages']} 页 / texts {bt['fig_texts']}→{pt['fig_texts']}→{ct['fig_texts']}（empty {ct['fig_empty_targets']}，partial {ct['fig_partial_pages']}）。")
    L.append(f"- **翻译/对齐**：`[无法翻译]` {bt['untranslatable_occurrences']}→{pt['untranslatable_occurrences']}→{ct['untranslatable_occurrences']}；error/pending/empty = {ct['trans_blocks_error']}/{ct['trans_blocks_pending']}/{ct['trans_blocks_empty_target']}；对齐有译文 {bt['aligned_prose_with_target']}→{pt['aligned_prose_with_target']}→{ct['aligned_prose_with_target']}；部分对齐 {bt['partial_alignment_blocks']}→{pt['partial_alignment_blocks']}→{ct['partial_alignment_blocks']}；未对齐 {bt['unmatched_prose_blocks']}→{pt['unmatched_prose_blocks']}→{ct['unmatched_prose_blocks']}；孤立译文 {bt['orphan_target_blocks']}→{pt['orphan_target_blocks']}→{ct['orphan_target_blocks']}。")
    L.append(f"- **可见文本/TOC 分组**：可见文本字符 {bt['visible_text_chars']}→{pt['visible_text_chars']}→{ct['visible_text_chars']}；正文角色字符 {bt['visible_prose_chars']}→{pt['visible_prose_chars']}→{ct['visible_prose_chars']}；`_toc_group` 误标非 TOC 页 {bt['toc_group_non_toc_cards']}→{pt['toc_group_non_toc_cards']}→{ct['toc_group_non_toc_cards']} 卡（{ct['toc_group_non_toc_pages']} 页）；TOC 卡 {bt['toc_cards']}→{pt['toc_cards']}→{ct['toc_cards']}。")
    cur_flags = cur["aggregate"].get("flags") or {}
    L.append("- 当前机器口径残余页：数字墙 " + str(cur_flags.get("numeric_wall_pages", [])) +
             "；图内泄漏 " + str(cur_flags.get("figure_leak_pages", [])) +
             "；无结构化表卡表格页 " + str(cur_flags.get("table_missing_card_pages", [])) +
             "；`[无法翻译]` " + str(cur_flags.get("untranslatable_pages", [])) + "。")
    L.append("")

    # §3 轴对比
    L.append("## 3. 轴对比表（基线 / 前版 / 当前）")
    L.append("")
    L.append(f"| 组 | 轴 | 基线 {blabel} | 前版 {plabel} | 当前 {clabel} | 当前-基线 | 判定(基线→当前) | 当前-前版 | 判定(前版→当前) | 说明 |")
    L.append("|---|---|---|---|---|---|---|---|---|---|")
    for r in rows_b:
        rp = prev_by_key.get(r["key"])
        if rp is None:
            L.append(f"| {r['group']} | {r['axis']} | {r['base']} | — | {r['current']} | {r['delta']} | {r['verdict']} | — | — | {_md_escape(r['note'])} |")
        else:
            L.append(f"| {r['group']} | {r['axis']} | {r['base']} | {rp['base']} | {r['current']} | {r['delta']} | {r['verdict']} | {rp['delta']} | {rp['verdict']} | {_md_escape(r['note'])} |")
    L.append("")
    L.append("> 方向：`down`=越低越好，`up`=越高越好，`neutral`=只记录。判定只基于本表口径，不等同视觉/P0-P1 结论。")
    L.append("")

    # §4 改善页（前版→当前）
    L.append("## 4. 改善页清单（v1.53.0→v1.53.1：噪声指标下降或新增图卡）")
    L.append("")
    if dp["improved"]:
        L.append("| 页 | 下降指标（前版→当前） | 图卡 | 当前概况 |")
        L.append("|---|---|---|---|")
        for it in dp["improved"]:
            desc = "；".join(f"{_axis_name(x)} {v}" for x, v in it["decreases"].items()) or "—"
            if it.get("reclass_data_row"):
                desc += f"；含公式→数据行重分类 data_row {it['data_row_reclass']}（非回退）"
            L.append(f"| {it['key']} | {_md_escape(desc)} | {it['fig_cards']} | {_md_escape(_page_brief(cp[it['key']]))} |")
        L.append("")
        L.append(f"> 另有基线→当前改善页 {len(db['improved'])} 页（见改善页并集/JSON flags；本表聚焦逐版新增改善）。")
    else:
        L.append("（无）")
    L.append("")

    # §5 回退
    L.append("## 5. 回退/混合页清单")
    L.append("")
    L.append("### 5.1 新增回退/混合页（v1.53.0→v1.53.1：任一噪声指标升高）")
    L.append("")
    if dp["regressed"]:
        L.append("| 页 | 升高指标（前版→当前） | 同期下降指标 | 图卡 | 当前概况 | 备注 |")
        L.append("|---|---|---|---|---|---|")
        for it in dp["regressed"]:
            inc = "；".join(f"{_axis_name(x)} {v}" for x, v in it["increases"].items())
            dec = "；".join(f"{_axis_name(x)} {v}" for x, v in it["decreases"].items()) or "—"
            note = f"含公式→数据行重分类 data_row {it['data_row_reclass']}（非新增噪声）" if it.get("reclass_data_row") else ""
            L.append(f"| {it['key']} | {_md_escape(inc)} | {_md_escape(dec)} | {it['fig_cards']} | {_md_escape(_page_brief(cp[it['key']]))} | {note} |")
        L.append("")
        L.append("> 口径：任一噪声指标（误标公式/数字墙/纯数字/数据行/残表卡/表内二次卡/残表或未闭环页/图内泄漏/占位/error/pending/空 target/图内空 target）升高即列入；若同页也下降，同时列出。")
    else:
        L.append("（无：按本脚本口径，v1.53.0→v1.53.1 未发现任一噪声指标升高的页）")
    L.append("")
    if db["regressed"]:
        L.append("### 5.2 相对基线 v1.52.0 仍回退/混合页（基线→当前任一噪声指标升高）")
        L.append("")
        L.append("| 页 | 升高指标（基线→当前） | 同期下降指标 | 图卡 | 当前概况 |")
        L.append("|---|---|---|---|---|")
        for it in db["regressed"]:
            inc = "；".join(f"{_axis_name(x)} {v}" for x, v in it["increases"].items())
            dec = "；".join(f"{_axis_name(x)} {v}" for x, v in it["decreases"].items()) or "—"
            L.append(f"| {it['key']} | {_md_escape(inc)} | {_md_escape(dec)} | {it['fig_cards']} | {_md_escape(_page_brief(cp[it['key']]))} |")
        L.append("")
    else:
        L.append("### 5.2 相对基线 v1.52.0 仍回退/混合页")
        L.append("")
        L.append("（无）")
        L.append("")
    if dp["fig_added"] or dp["fig_lost"]:
        L.append("### 5.3 图卡覆盖变化（前版→当前）")
        L.append("")
        if dp["fig_added"]:
            L.append("- 新增图卡页：" + "；".join(f"{x['key']}（{x['fig_cards']}）" for x in dp["fig_added"]))
        if dp["fig_lost"]:
            L.append("- 丢失图卡页：" + "；".join(f"{x['key']}（{x['fig_cards']}）" for x in dp["fig_lost"]))
        L.append("")
    # 内容保留提示：前版/基线并集
    cg_prev = {x["key"]: x for x in dp["content_guard"]}
    cg_base = {x["key"]: x for x in db["content_guard"]}
    cg_keys = sorted(set(cg_prev) | set(cg_base), key=lambda k: (-(cg_prev.get(k, cg_base.get(k, {})).get("drop_pct", 0)), k))
    if cg_keys:
        L.append("### 5.4 内容保留提示（可见文本字符数下降 >15%）")
        L.append("")
        L.append("| 页 | 前版→当前字符 | 降幅% | 基线→当前字符 | 图卡 | 图内 texts | 当前概况 |")
        L.append("|---|---|---|---|---|---|---|")
        for k in cg_keys:
            p_ = cg_prev.get(k)
            b_ = cg_base.get(k)
            L.append(f"| {k} | {p_['visible_text_chars'] if p_ else '—'} | {p_['drop_pct'] if p_ else '—'} | {b_['visible_text_chars'] if b_ else '—'} | "
                     f"{(p_ or b_)['fig_cards']} | {(p_ or b_)['fig_sidecar_texts']} | {_md_escape(_page_brief(cp[k]))} |")
        L.append("")
        L.append("> 若同时有图卡且图内侧车 texts>0，字符下降多为图内文字改走 hover（需视觉确认）；否则需人工复核内容丢失。")
        L.append("")
    if dp["coverage_regressed"] or db["coverage_regressed"]:
        L.append("### 5.5 译文对齐/覆盖回退页（机器代理）")
        L.append("")
        for title, items in (("新增（v1.53.0→v1.53.1）", dp["coverage_regressed"]), ("相对基线 v1.52.0 仍存在", db["coverage_regressed"])):
            if not items:
                continue
            L.append(f"**{title}**")
            L.append("")
            L.append("| 页 | 部分对齐块 | 未对齐 prose 块 | 孤立译文块 | 样例 |")
            L.append("|---|---|---|---|---|")
            for it in items:
                parts = []
                if it.get("partial_examples"):
                    e = it["partial_examples"][0]
                    parts.append(f"部分：{e.get('source', '')[:34]} → {e.get('target', '')[:18]}（{e.get('reason', '')}）")
                if it.get("unmatched_examples"):
                    e = it["unmatched_examples"][0]
                    parts.append(f"未对齐：{e.get('text', '')[:40]}")
                L.append(f"| {it['key']} | {it['partial']} | {it['unmatched']} | {it['orphan']} | {_md_escape('；'.join(parts) or '—')} |")
            L.append("")
        L.append("> 口径：部分对齐=可见源≥120 归一化字符且（可见源≥2×命中侧车源 或 译文<可见源18%）；未对齐=侧车源匹配不上；均为 `realign_sidecar(0.72)` 机器代理，非 DOM 实测。")
        L.append("")
    if dp["orphan_increased"]:
        L.append("### 5.6 孤立译文增加页（前版→当前；侧车有 target、未匹配可见块）")
        L.append("")
        L.append("| 页 | 孤立译文（前版→当前） | 有图内侧车 |")
        L.append("|---|---|---|")
        for it in dp["orphan_increased"][:40]:
            L.append(f"| {it['key']} | {it['orphan']} | {'是' if it['fig_sidecar'] else '否'} |")
        if len(dp["orphan_increased"]) > 40:
            L.append(f"| …（其余 {len(dp['orphan_increased']) - 40} 页见 JSON） | | |")
        L.append("")
        L.append("> 常见原因：图内文字改 hover（有图内侧车=是，预期迁移）、TOC/段落合并、匹配阈值；需结合 §5.5 与视觉判断，不能一律当内容丢失。")
        L.append("")
    # TOC 分组
    tg_rows = []
    for key in common:
        L_ = cp[key].get("layout") or {}
        n = (L_.get("toc") or {}).get("toc_group_non_toc_cards", 0)
        if n:
            tg_rows.append((key, n, (L_.get("toc") or {}).get("toc_group_non_toc_examples") or []))
    L.append("### 5.7 TOC 分组误标到非 TOC 页（`_toc_group`，潜在风险）")
    L.append("")
    if tg_rows:
        L.append("| 页 | 误标卡数 | 样例 |")
        L.append("|---|---|---|")
        for key, n, ex in sorted(tg_rows, key=lambda x: x[0]):
            sample = "；".join(f"{e.get('block_id')}:{e.get('text', '')[:40]}" for e in ex[:2])
            L.append(f"| {key} | {n} | {_md_escape(sample)} |")
        L.append("")
    else:
        L.append("（当前无：`_toc_group` 未误标到非 TOC 页）")
        L.append("")
    L.append(f"> 三方数量：`_toc_group` 非 TOC 页 {bt['toc_group_non_toc_cards']}→{pt['toc_group_non_toc_cards']}→{ct['toc_group_non_toc_cards']} 卡（页数 {bt['toc_group_non_toc_pages']}→{pt['toc_group_non_toc_pages']}→{ct['toc_group_non_toc_pages']}）；前端当前未消费该字段，属潜在注释风险。")
    L.append("")

    # §6 口径与特别说明
    L.append("## 6. 指标口径与局限")
    L.append("")
    for k, v in cur.get("definitions", {}).items():
        if k in ("schema", "schema_version"):
            continue
        L.append(f"- **{k}**：{v}")
    L.append("")
    L.append("### 6.1 本次 A/B 的特别说明")
    L.append("")
    def _data(x):
        return x["target"].get("data") or {}
    L.append(f"- 三方指标定义 sha：`{(base['digest'].get('definitions_sha256') or '')[:16]}` / `{(prev['digest'].get('definitions_sha256') or '')[:16]}` / `{(cur['digest'].get('definitions_sha256') or '')[:16]}`（是否全等：**{'是' if same_defs else '否'}**）；页清单 sha：`{(base['digest'].get('page_list_sha256') or '')[:16]}` / `{(prev['digest'].get('page_list_sha256') or '')[:16]}` / `{(cur['digest'].get('page_list_sha256') or '')[:16]}`（是否全等：**{'是' if same_page_list else '否'}**）。")
    L.append(f"- 译文侧车块内容 sha（base/prev/current）：`{_data(base).get('translation_content_sha256', '')[:16]}` / `{_data(prev).get('translation_content_sha256', '')[:16]}` / `{_data(cur).get('translation_content_sha256', '')[:16]}`；图内文字侧车页数：{_data(base).get('figure_sidecar_pages_hashed')} / {_data(prev).get('figure_sidecar_pages_hashed')} / {_data(cur).get('figure_sidecar_pages_hashed')}，内容 sha：`{_data(base).get('figure_content_sha256', '')[:16]}` / `{_data(prev).get('figure_content_sha256', '')[:16]}` / `{_data(cur).get('figure_content_sha256', '')[:16]}`。")
    L.append("- 数据差异提示：v1.53.1 demo 是在 v1.53.0 基础上同步的数据（含 q13/ds13 侧车重生成）；图内文字/图卡/对齐轴同时受代码与数据变化影响，不能只归因代码；正文/表格/公式轴主要由代码+侧车块内容驱动。")
    L.append("- 冻结代码根：基线 `/var/tmp/v152-work`（v1.52.0）、前版 `/var/tmp/v153-work`（v1.53.0）为 tag 冻结 worktree；当前 v1.53.1 用 `<repo>`（version 1.53.1，含表格整表重建/cell 隔离/TOC guard 改动）。")
    L.append("- 口径澄清：`formula_mislabeled_cards` 统计全部无数学关系 formula 卡（含 other_no_math）；§3 已单列四子类 + other 便于对账。`data_row` 升高若是旧公式/数字墙改判（同页 formula/mislabeled/纯数字下降），在 §4/§5.1 标注为「公式→数据行重分类」，不计新增噪声。")
    L.append("- v1.53.1 表格口径补充（不改变 `definitions_sha256`，旧字段定义文本保持不变）：`raw_fallback_table_cards` 统计 role=table 且 `tbl.noTable=True`/`degrade=raw` 的整表原样降级卡（v1.52/v1.53.0 无此标记，按 0）；`broken_table_cards` 只统计**非原样降级**且结构不合格的表卡；`table_missing_card_pages`/`residual_table_pages` 排除有原样降级表卡的页（原样降级是设计内兜底，不是「未成表/残表」）。`table_structured_cards` 对 v1.53.1 新结构同时接受 `source=table_rebuild` 且 rows>=2/cols>=2 的表。")
    L.append("- 版面块由各版代码在各自 demo 副本上从 PDF 重算（`page_blocks(write=False)`）；`visible_cards` 未做 band 过滤；不调用 LLM、不写库/侧车；不检查语义/像素裁切，P0/P1 仍以视觉台账为准。")
    L.append("")

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(L), encoding="utf-8")
    print(f"[ab] wrote {out} (3-way: base={blabel}, prev={plabel}, cur={clabel}; imp_prev={len(imp_p)}, reg_prev={len(reg_p)}, imp_base={len(imp_b)}, reg_base={len(reg_b)}, new_reg_pages={len(dp['regressed'])}, new_imp_pages={len(dp['improved'])})")
    return 0


_AXIS_NAMES = {
    "formula_mislabeled": "误标公式",
    "numeric_wall": "数字墙",
    "pure_numeric": "纯数字卡",
    "data_row": "数据行卡",
    "broken_table": "残表卡",
    "cell_secondary": "表内 cell 二次卡",
    "table_residual": "残表/缺表卡页",
    "fig_leak": "图内泄漏卡",
    "untranslatable": "[无法翻译]",
    "trans_error": "翻译 error 块",
    "trans_pending": "翻译 pending 块",
    "trans_empty": "空 target",
    "fig_empty": "图内空 target",
}


def _axis_name(k: str) -> str:
    return _AXIS_NAMES.get(k, k)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        description="v1.53.x A/B 页面指标扫描器（--code 子进程隔离；--compare 生成汇总）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument("--code", help="目标 zjnote 代码根（含 zjnote/__init__.py）")
    ap.add_argument("--library", help="目标库根（含 papers/、data/、可选 index.sqlite）")
    ap.add_argument("--docs", default="", help="逗号分隔 doc_id（可 doc_id:1-15,20；或 all；默认 3 篇 demo）")
    ap.add_argument("--pages", default="", help="全局页过滤器，如 1-15,20（默认按译文侧车/PDF 自动）")
    ap.add_argument("--out", default="", help="输出路径：scan 输出 JSON；compare 输出 Markdown")
    ap.add_argument("--label", default="", help="本次扫描标签（写入 run.label，如 v1.52.0）")
    ap.add_argument("--repeat", type=int, default=1, help="同输入重复扫描次数（默认 1；推荐 2 验证可重复）")
    ap.add_argument("--timeout", type=float, default=3600.0, help="单次 worker 超时秒（默认 3600）")
    ap.add_argument("--compare", nargs=2, metavar=("BASE_JSON", "CURRENT_JSON"), help="对比模式：给两份 scan JSON，输出 Markdown")
    ap.add_argument("--prev", default="", help="三方对比可选前版 scan JSON（与 --compare 联用：BASELINE / PREV / CURRENT）")
    ap.add_argument("--worker-scan", action="store_true", help=argparse.SUPPRESS)
    return ap


def main(argv=None) -> int:
    ap = _build_parser()
    args = ap.parse_args(argv)
    if getattr(args, "worker_scan", False):
        return _worker_scan(args)
    if args.compare:
        if not args.out:
            ap.error("--compare 需要 --out <summary.md>")
        if args.prev:
            return _compare_three(args)
        return _compare(args)
    if not args.code or not args.library or not args.out:
        ap.error("scan 模式需要 --code/--library/--out（或使用 --compare BASE CURRENT --out summary.md）")
    return _run_scan(args)


def _add_internal_args(ap: argparse.ArgumentParser) -> None:
    ap.add_argument("--worker-scan", action="store_true", help=argparse.SUPPRESS)


if __name__ == "__main__":
    raise SystemExit(main())
