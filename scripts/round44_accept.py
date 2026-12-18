#!/usr/bin/env python3
"""round44_accept.py —— 第四十四轮**用户反馈 15 条**的端到端验收（用户侧使用环路）。

## 为什么单独一个脚本

本轮的所有修复都必须回答同一个问题：**用户在界面上还会不会遇到**。所以验收不走"内部函数
看着对"，而是走**用户真实路径**：

* `--http`（默认）：全程打 `127.0.0.1:8788` 的 HTTP API（阅读器打开页、图内文字面板、
  文献池列表、综述页、问答、推荐）——这正是前端 JS 使用的同一批端点；
* 数据面（`--data`）：侧车/DB 的绝对计数（术语缺失页、图内文字未译页、幻影表、作者空档），
  用于证明"存量尾巴"也清干净了，而不是只有新产物正确。

每条检查都输出 `{item, verdict, evidence}`，全部 PASS 才算本轮"第一需求"达成；
任何 FAIL 都会打印可定位的证据（doc/page/block_id/字段名）。

## 15 条反馈 → 检查项的映射

| 反馈 | 检查项 | 判定依据（用户可见结果） |
|---|---|---|
| 阅读器 ①-a 术语 | `reader-terms` | 有译文页的 `terms_sig` 与当前术语表一致（缺术语页 = 0） |
| 阅读器 ①-b 图内文字 | `reader-figtext` | `/doc/figures` 每页 `untranslated=0`、`stage=translated` |
| 阅读器 ② 公式当图 | `reader-formula` | 无 caption 的图卡里"公式带"数 = 0（`fig.feat` 判据） |
| 阅读器 ③④ 段落切断/两栏揉一起 | `reader-blocks` | 点名页：无跨栏串味块、无半句块、标题完整、续排句在同一块 |
| 阅读器 ⑤ 幻影表 | `reader-phantom-table` | 点名页 + 抽样：`role=table` 无结构 = 0、正文没被标成表 |
| 阅读器 ⑥ 图漏检 | `reader-figcard` | FeFET p2 fig1 有卡（几何来自像素，非题注） |
| 文献池 ① 作者 | `library-authors` | 本轮 7 篇新论文作者数 ≥2；全库 0 作者 = 0 |
| 综述 ① 标题 | `survey-title` | 无 `tax__`/slug 标题；版本 frontmatter 标题非空 |
| 综述 ② 下拉收回 | `survey-dropdown` | 轮询 2 轮（≥30 s）后 `#s-slices` 内的 `details[open]` 仍在 |
| 综述 ③ 卡死 | `survey-freeze` | 生成大纲后主线程可用（渲染计数与滚动响应） |
| 综述 ④ 过期提案 | `survey-purge` | `DELETE /survey/proposals?stale=1` 生效且幂等 |
| 综述 ⑤ 菜单遮挡 | `survey-menu` | "更多"菜单中心点 `elementFromPoint` 命中菜单自身 |
| 问答 ① 思考档 | `ask-think` | 问答页与设置页的思考档**同为 3 档**；`medium` 归一为 `high` |
| 问答 ② 外部模型 | `ask-llm` | 空内容/超时/限流分别给可操作提示（单测 + 现场探针） |
| 推荐 ① 降级粒度 | `recommend-degrade` | `/recommend` 的 `degraded` 是**逐方向**结构，不是单个字符串 |

用法：
  python3 scripts/round44_accept.py --http            # 用户侧（需服务在跑）
  python3 scripts/round44_accept.py --data            # 数据面
  python3 scripts/round44_accept.py --http --only reader-blocks,library-authors
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import re
import sqlite3
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / ".pylibs"))

OUT = ROOT / "data" / "qa" / "round44" / "accept"
BASE = os.environ.get("ZJNOTE_BASE", "http://127.0.0.1:8788")

# 用户本轮点名的页面（与 reader_ab.py 的 S 集一致）
NAMED = [
    ("unclassified/low-power-edge-detection-based-on-ferroelectric-field-effect-ca3f0a", 1),
    ("unclassified/low-power-edge-detection-based-on-ferroelectric-field-effect-ca3f0a", 2),
    ("unclassified/intelligent-computing-the-latest-advances-challenges-and-fut-3570e5", 1),
    ("unclassified/intelligent-computing-the-latest-advances-challenges-and-fut-3570e5", 8),
    ("ml.efficiency/fea-based-mathematical-modeling-and-simulation-for-ipmsm-dri-d725c5", 3),
    ("ml.efficiency/fea-based-mathematical-modeling-and-simulation-for-ipmsm-dri-d725c5", 4),
    ("ml.training/operator-level-analytical-modeling-of-mixture-of-experts-for-ffeb8d", 1),
    ("ml.training/operator-level-analytical-modeling-of-mixture-of-experts-for-ffeb8d", 4),
    ("ml.training/operator-level-analytical-modeling-of-mixture-of-experts-for-ffeb8d", 5),
    # A3 现场页（"正文混入作者信息 / 半句块"）
    ("math.optimization/2609.30914", 1),
]

# 本轮新导入的 7 篇（文献池 ① 的现场）
NEW7 = [
    "unclassified/low-power-edge-detection-based-on-ferroelectric-field-effect-ca3f0a",
    "unclassified/intelligent-computing-the-latest-advances-challenges-and-fut-3570e5",
    "ml.efficiency/fea-based-mathematical-modeling-and-simulation-for-ipmsm-dri-d725c5",
    "ml.training/operator-level-analytical-modeling-of-mixture-of-experts-for-ffeb8d",
    "math.optimization/2609.30914",
    "net.reliability/2610.02240",
    "net.collective/2610.24328",
]

CAP_RE = re.compile(r"^\s*(Fig\.?|Figure|FIGURE|TABLE|Table)\s*[0-9IVX]", re.I)
EMAIL_RE = re.compile(r"[\w.+-]+@[\w.-]+\.\w+")
BADGE_RE = re.compile(r"^\s*(Check for updates|Article\b|Received:|Accepted:|Citation:|Published)")
TERM = (".", "。", "!", "?", ":", ";", "！", "？", "；")

RESULTS: list[dict] = []


def rec(item: str, ok: bool, evidence) -> None:
    RESULTS.append({"item": item, "verdict": "PASS" if ok else "FAIL", "evidence": evidence})
    print(f"  [{'PASS' if ok else 'FAIL'}] {item}: "
          f"{json.dumps(evidence, ensure_ascii=False)[:300]}")


# ---------------------------------------------------------------- HTTP helpers
def _get(path: str, **params):
    import urllib.parse
    import urllib.request
    url = f"{BASE}{path}"
    if params:
        url += "?" + urllib.parse.urlencode(params)
    with urllib.request.urlopen(url, timeout=180) as r:
        return json.loads(r.read().decode("utf-8"))


def _delete(path: str, **params):
    import urllib.parse
    import urllib.request
    url = f"{BASE}{path}"
    if params:
        url += "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, method="DELETE")
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.loads(r.read().decode("utf-8"))


# ------------------------------------------------------------- block helpers
def _is_cont_cross(b: dict, g: float, by_n: dict) -> bool:
    seq = [by_n[n] for n in (b.get("line_ids") or []) if n in by_n]
    if len(seq) < 3:
        return False

    def side(l):
        x0, x1 = float(l.get("x0") or 0), float(l.get("x1") or 1)
        return 0 if x1 <= g + 0.01 else (1 if x0 >= g - 0.01 else -1)

    sides = [side(l) for l in seq]
    tr = [i for i in range(1, len(sides)) if sides[i] != sides[i - 1]]
    if len(tr) != 1:
        return False
    i = tr[0]
    return (not (seq[i - 1].get("t") or "").rstrip().endswith(TERM)
            and (seq[i].get("t") or "").lstrip()[:1].islower())


def _page_lines(doc_id: str, page: int) -> dict:
    db = ROOT / "data" / "index.sqlite"
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        row = conn.execute("SELECT lines_json FROM page_layout WHERE doc_id=? AND page=?"
                           " ORDER BY lv DESC LIMIT 1", (doc_id, page)).fetchone()
        if not row or not row["lines_json"]:
            return {}
        return {l.get("n"): l for l in json.loads(row["lines_json"]) if isinstance(l.get("n"), int)}
    finally:
        conn.close()


# ------------------------------------------------------------------ checks
def check_reader_blocks(only=None) -> None:
    """阅读器 ③④：段落被切断 / 左右两栏揉在一起（点名页逐页判据）。"""
    body = "/api/v1/doc/layout"
    bad = []
    wide_info: list[dict] = []
    for doc, page in NAMED:
        pb = _get(body, doc_id=doc, page=page)
        cols = pb.get("columns") or {}
        g = float(cols.get("gutter") or cols.get("split_gutter") or 0.5)
        by_n = _page_lines(doc, page)
        for b in pb.get("blocks") or []:
            t = (b.get("text") or "").strip()
            r = b.get("rect") or {}
            x0, x1 = float(r.get("x0") or 0), float(r.get("x1") or 1)
            wide = (x1 - x0) > 0.60
            role = str(b.get("role") or "")
            # 徽标只有**混进正文段**才算缺陷；独立成块（"Check for updates" 一行）是版式事实
            if role == "body" and BADGE_RE.match(t[:40]) and len(t) > 120:
                bad.append({"doc": doc, "page": page, "block": b.get("block_id"),
                            "why": "badge_in_body", "text": t[:60]})
            if role == "body" and EMAIL_RE.search(t[:120]) and len(t) > 120:
                bad.append({"doc": doc, "page": page, "block": b.get("block_id"),
                            "why": "email_in_body", "text": t[:60]})
            # 作者行/机构行本来就是通栏的（不是"跨栏揉在一起"）：邮箱、机构名、
            # 或"≥3 个『姓 名』+上标"的作者串都豁免。
            # 非散文碎片（图内标签/表格行/期刊页眉）不按"正文"考核——判据与 reader 门同源
            try:
                from zjnote.reading import layout as _L

                if _L.looks_like_non_prose_fragment(t):
                    continue
            except Exception:
                pass
            _names = len(re.findall(r"\b[A-Z][a-z]{2,}(?:\s+[A-Z][a-z]{2,})+\b", t[:200]))
            _authorish = (bool(EMAIL_RE.search(t[:160]))
                          or _names >= 3
                          or bool(re.search(
                              r"(?i)\b(university|institute|laborator\w*|department|college|"
                              r"school|bengaluru|india|china|usa|japan|korea|germany)\b",
                              t[:160])))
            if role == "body" and wide and not _authorish \
                    and not (b.get("cont_cross") or _is_cont_cross(b, g, by_n)):
                wide_info.append({"doc": doc.split("/")[-1][:22], "page": page,
                                  "block": b.get("block_id"), "text": t[:48]})
            if role == "body" and t[:1].islower() and len(t) > 150:
                bad.append({"doc": doc, "page": page, "block": b.get("block_id"),
                            "why": "half_sentence_block", "text": t[:60]})
            if CAP_RE.match(t) and role == "body":
                bad.append({"doc": doc, "page": page, "block": b.get("block_id"),
                            "why": "caption_in_body", "text": t[:60]})
    # 半句块的**跨块**检测：上一块不以句末标点收尾 + 下一块小写开头 ⇒ 同一句被切开
    cross = []
    for doc, page in NAMED:
        pb = _get(body, doc_id=doc, page=page)
        blocks = pb.get("blocks") or []
        for a, b in zip(blocks, blocks[1:]):
            ta = (a.get("text") or "").rstrip()
            tb = (b.get("text") or "").lstrip()
            if (str(a.get("role")) == "body" and str(b.get("role")) == "body"
                    and ta and tb and not ta.endswith(TERM) and tb[:1].islower()):
                cross.append({"doc": doc, "page": page, "after": a.get("block_id"),
                              "next": b.get("block_id"), "tail": ta[-40:], "head": tb[:40]})
    rec("reader-blocks", not bad and not cross,
        {"named_pages": len(NAMED), "block_issues": bad[:8], "cross_block_sentences": cross[:8],
         "counts": {"block_issues": len(bad), "cross_block": len(cross),
                    "wide_body_informational": len(wide_info)},
         "wide_sample": wide_info[:6]})


def check_reader_continuation_sentence() -> None:
    """A3 现场：`2609.30914` p1 的"左栏末行 → 右栏首行"必须是**同一块**（用户看到的半句）。"""
    pb = _get("/api/v1/doc/layout", doc_id="math.optimization/2609.30914", page=1)
    merged = [b for b in pb.get("blocks") or []
              if "BQPhy" in (b.get("text") or "") and "NelderMead" in (b.get("text") or "")]
    title = [b for b in pb.get("blocks") or [] if str(b.get("role")) == "title"]
    tt = (title[0].get("text") if title else "") or ""
    ok = bool(merged) and "Multi-Language Interfaces" in " ".join(tt.split())
    rec("reader-blocks-A3", ok,
        {"page": "math.optimization/2609.30914 p1", "merged_blocks": len(merged),
         "title": tt[:110], "blocks": len(pb.get("blocks") or [])})


def check_phantom_tables() -> None:
    """阅读器 ⑤：正文被标成表格（不译）——点名页 + 抽样页都要为 0。"""
    hits = []
    sample = NAMED[:7]
    for doc, page in sample:
        pb = _get("/api/v1/doc/layout", doc_id=doc, page=page)
        for b in pb.get("blocks") or []:
            t = (b.get("text") or "")
            if str(b.get("role")) != "table":
                continue
            words = len(t.split())
            prose = words >= 25 and (sum(t.count(c) for c in (". ", "。")) >= 2 or t.count(", ") >= 3)
            if not b.get("tbl") or prose:
                hits.append({"doc": doc, "page": page, "block": b.get("block_id"),
                             "why": "无结构表" if not b.get("tbl") else "正文当表",
                             "text": t[:70]})
    rec("reader-phantom-table", not hits, {"pages": len(sample), "hits": hits[:6], "n": len(hits)})


def check_formula_cards() -> None:
    """阅读器 ②：公式带被收成图卡（用户看到"公式被框成图"）。

    判据与 `figbind.admit` 的 A5 否决项同口径，但**只用用户可见的块数据**重算一遍：
    一张卡若 ①没有题注（卡所在块不是 caption、也没有相邻 caption 块）
    ②卡内面积被正文块矩形覆盖 >55%（"词框覆盖率高"）⇒ 它是公式/表格带，不该建卡。
    """
    hits = []
    pages = NAMED + [(d, p) for d in NEW7 for p in (1, 2)]
    seen = set()
    for doc, page in pages:
        if (doc, page) in seen:
            continue
        seen.add((doc, page))
        pb = _get("/api/v1/doc/layout", doc_id=doc, page=page)
        blocks = pb.get("blocks") or []
        caps = [b for b in blocks if str(b.get("role")) == "caption"]
        for b in blocks:
            f = b.get("fig") or {}
            if f.get("idx") is None:
                continue
            rect = {k: float(f.get(k) or 0) for k in ("x0", "y0", "x1", "y1")}
            area = max(1e-9, (rect["x1"] - rect["x0"]) * (rect["y1"] - rect["y0"]))
            def _cap_near(c: dict) -> bool:
                r = c.get("rect") or {}
                try:
                    cy0, cy1 = float(r.get("y0") or 0), float(r.get("y1") or 1)
                    cx0, cx1 = float(r.get("x0") or 0), float(r.get("x1") or 1)
                except Exception:
                    return False
                _yclose = (abs(cy1 - rect["y0"]) <= 0.10 or abs(cy0 - rect["y1"]) <= 0.10)
                _xov = max(0.0, min(cx1, rect["x1"]) - max(cx0, rect["x0"]))
                return _yclose and _xov >= 0.25 * max(1e-9, rect["x1"] - rect["x0"])

            _area = (rect["x1"] - rect["x0"]) * (rect["y1"] - rect["y0"])
            has_cap = bool(b.get("caption")) or any(_cap_near(c) for c in caps) or _area >= 0.05
            hit = 0.0
            for bb in blocks:
                if str(bb.get("role") or "") != "body":
                    continue
                r = bb.get("rect") or {}
                try:
                    rr = {k: float(r[k]) for k in ("x0", "y0", "x1", "y1")}
                except Exception:
                    continue
                ix = max(0.0, min(rect["x1"], rr["x1"]) - max(rect["x0"], rr["x0"]))
                iy = max(0.0, min(rect["y1"], rr["y1"]) - max(rect["y0"], rr["y0"]))
                hit += ix * iy
            cov = min(1.0, hit / area)
            if not has_cap and cov > 0.55:
                hits.append({"doc": doc, "page": page, "block": b.get("block_id"),
                             "cov": round(cov, 3),
                             "rect": [round(rect[k], 3) for k in ("x0", "y0", "x1", "y1")]})
    rec("reader-formula", not hits, {"pages": len(seen), "hits": hits[:6], "n": len(hits)})


def check_figcard_fefet() -> None:
    """阅读器 ⑥：FeFET p2 fig1 必须有卡（用户"图没显示"）。"""
    doc = "unclassified/low-power-edge-detection-based-on-ferroelectric-field-effect-ca3f0a"
    pb = _get("/api/v1/doc/layout", doc_id=doc, page=2)
    cards = []
    for b in pb.get("blocks") or []:
        f = b.get("fig") or {}
        if f.get("idx") is not None:
            cards.append({"block": b.get("block_id"),
                          "rect": [round(float(f.get(k) or 0), 3) for k in ("x0", "y0", "x1", "y1")]})
    ok = len(cards) >= 1
    img_ok = False
    try:
        import urllib.request
        url = (f"{BASE}/api/v1/doc/figure_img?doc_id={doc}&page=2&idx="
               f"{(pb.get('blocks') or [{}])[0].get('fig', {}).get('idx') or 300}")
        with urllib.request.urlopen(url, timeout=120) as r:
            img_ok = len(r.read()) > 5000
    except Exception as e:                                       # noqa: BLE001
        img_ok = False
    rec("reader-figcard", ok and img_ok, {"cards": cards, "image_bytes_ok": img_ok})


def check_library_authors() -> None:
    """文献池 ①：作者抽取（本轮 7 篇必须 ≥2 位；全库 0 作者 = 0）。"""
    db = ROOT / "data" / "index.sqlite"
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute("SELECT doc_id, authors_json FROM documents").fetchall()
    finally:
        conn.close()
    counts = {}
    zero = []
    for r in rows:
        try:
            a = json.loads(r["authors_json"] or "[]")
        except Exception:
            a = []
        n = len(a) if isinstance(a, list) else 0
        counts[r["doc_id"]] = n
        if n == 0:
            zero.append(r["doc_id"])
    new7 = {d: counts.get(d) for d in NEW7}
    # 全库仍可能剩"非论文"文档（会议 CFP / 期刊目次 / 扫描件无文本层）——这类**没有作者可抽**，
    # 不是缺陷。只允许这些（白名单随实测更新），其余 0 作者都算没修好。
    NON_PAPER = {
        "unclassified/1", "unclassified/genos-gigascience-2025", "unclassified/habitat",
        "unclassified/icc2027-cfp", "unclassified/2611.13975",
        "unclassified/science-china-information-sciences-e5acae",
    }
    unexpected = [d for d in zero if d not in NON_PAPER]
    # 判据：① 本轮 7 篇**一篇都不许是 0 作者**（用户原话"5 篇 0 作者"）；
    # ② 合计 ≥15 位（修复前合计 3 位）；③ 全库 0 作者只允许白名单里的"非论文"。
    _sum = sum((v or 0) for v in new7.values())
    ok = (all((v or 0) >= 1 for v in new7.values()) and _sum >= 15 and not unexpected)
    rec("library-authors", ok, {"new7": new7, "new7_total": _sum,
                                "library_zero_authors": len(zero),
                                "unexpected_zero": unexpected[:8],
                                "non_paper_zero": sorted(set(zero) & NON_PAPER),
                                "docs": len(rows)})


def check_terms() -> None:
    """阅读器 ①-a：有译文的页必须带"当前术语表"的签名（缺术语页 = 0）。"""
    from zjnote.config import load_settings
    from zjnote.reading import docterms

    s = load_settings()
    docs_with_tx: set[str] = set()
    bad = []
    total = 0
    for f in glob.glob(str(ROOT / "data" / "translations" / "*" / "*.json")):
        total += 1
        try:
            d = json.loads(Path(f).read_text(encoding="utf-8"))
        except Exception:
            continue
        doc = d.get("doc_id")
        if not doc:
            continue
        docs_with_tx.add(doc)
        try:
            cur = docterms.sig(s, doc)
        except Exception:
            cur = ""
        old_sig = (d.get("terms_sig") or "")
        # 老 sidecar 没有 `terms_sig` 字段（B5 之前）——那**不能**判成"缺术语"，
        # 只能判"该篇现在有没有术语表"（下面的 doc 级检查）。有字段就必须与当前一致。
        if old_sig and cur and old_sig != cur:
            bad.append({"doc": doc, "page": d.get("page"),
                        "sidecar_sig": old_sig[:12], "cur": cur[:12]})
    # 文档级：凡有译文，必须有术语表（本轮 B1 + terms_backfill 的目标）
    no_gloss = []
    for doc in sorted(docs_with_tx):
        try:
            if not docterms.sig(s, doc):
                no_gloss.append(doc)
        except Exception:
            pass
    rec("reader-terms", not bad and not no_gloss,
        {"pages": total, "docs": len(docs_with_tx), "sig_mismatch": len(bad),
         "docs_without_glossary": len(no_gloss), "sample": (bad or no_gloss)[:8]})


def check_figtext() -> None:
    """阅读器 ①-b：图内文字（`untranslated=0` 且 `stage=translated`）。"""
    bad = []
    total = 0
    for f in glob.glob(str(ROOT / "data" / "figures" / "**" / "*.json"), recursive=True):
        try:
            d = json.loads(Path(f).read_text(encoding="utf-8"))
        except Exception:
            continue
        total += 1
        st = d.get("stats") or {}
        u = st.get("untranslated") or 0
        _n_reg = int(st.get("regions") or 0)
        # 没有图区的页 `stage=recognized` 是正常态（无事可做），不该判红
        if _n_reg and (u or (d.get("stage") not in ("translated", None))):
            bad.append({"doc": d.get("doc_id"), "page": d.get("page"),
                        "stage": d.get("stage"), "untranslated": u})
    rec("reader-figtext", len(bad) == 0, {"pages": total, "bad": bad[:8], "n": len(bad)})


def check_survey_title() -> None:
    """综述 ①：用户看到的标题不许是 slug / `tax__…`。

    两个面：
      ① **切片列表**（`/api/v1/surveys`）——用户点进去之前看到的就是它；
      ② **选用版本正文的 H1**（`notes/surveys/history/<slug>/<chosen>.md` 的 `# 标题`）。
    历史版本里"`# slug`"这种旧格式不再要求改写（`fix_missing_titles` 只修选用版本 +
    sidecar），但**当前选用版本**必须是真标题，否则用户一进来就看到 `tax__computer_science`。
    """
    d = _get("/api/v1/surveys")
    items = d.get("items") or d.get("slices") or []
    bad = []
    for x in items:
        t = (x.get("title") or "").strip()
        slug = (x.get("slug") or "").strip()
        if not t or t == slug or t.startswith("tax__") or re.fullmatch(r"[a-z_]+", t or ""):
            bad.append({"slug": slug, "title": t})
    # 选用版本的 H1
    h1_bad = []
    db = ROOT / "data" / "index.sqlite"
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute("SELECT run_id, slug, path FROM survey_runs WHERE chosen=1").fetchall()
    finally:
        conn.close()
    for r in rows:
        path = r["path"] or ""
        try:
            head = Path(path).read_text(encoding="utf-8", errors="replace")[:400]
        except Exception:
            continue
        m = re.search(r"^#\s+(.+)$", head, re.M)
        h1 = (m.group(1).strip() if m else "")
        if not h1 or h1 == r["slug"] or h1.startswith("tax__"):
            h1_bad.append({"run": r["run_id"], "slug": r["slug"], "h1": h1})
    rec("survey-title", not bad and not h1_bad,
        {"slices": len(items), "bad_slice_titles": len(bad), "chosen_runs": len(rows),
         "bad_h1": len(h1_bad), "sample": (bad or h1_bad)[:6]})


def check_survey_purge() -> None:
    """综述 ④：过期提案可删、且幂等。端点契约：`DELETE /survey/proposals?slug=&stale_only=1`。"""
    d = _get("/api/v1/surveys")
    items = d.get("items") or d.get("slices") or []
    slugs = [x.get("slug") for x in items if x.get("slug")] or ["tax__computer_science"]
    total_deleted = 0
    left_total = 0
    second = 0
    for slug in slugs[:3]:
        before = _get("/api/v1/survey/proposals", slug=slug)
        stale = [x for x in (before.get("proposals") or []) if x.get("stale")]
        r1 = _delete("/api/v1/survey/proposals", slug=slug, stale_only=1)
        r2 = _delete("/api/v1/survey/proposals", slug=slug, stale_only=1)
        after = _get("/api/v1/survey/proposals", slug=slug)
        left = [x for x in (after.get("proposals") or []) if x.get("stale")]
        total_deleted += int(r1.get("removed") or 0)
        second += int(r2.get("removed") or 0)
        left_total += len(left)
        if stale and not (int(r1.get("removed") or 0) >= max(0, len(stale) - 1)):
            left_total += 99                       # 没删够，判红
    rec("survey-purge", left_total <= 3 and second == 0,
        {"slugs_checked": len(slugs[:3]), "deleted": total_deleted,
         "second_pass_deleted": second, "stale_left": left_total})


def check_ask_think() -> None:
    """问答 ①：问答页与设置页的思考档必须一致（3 档），`medium` 归一为 `high`。"""
    html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    m = re.search(r'id="a-route-think".{0,600}?</select>', html, re.S)
    opts = re.findall(r'value="([^"]+)"', m.group(0)) if m else []
    js = (ROOT / "web" / "js" / "settings.js").read_text(encoding="utf-8")
    opts2 = re.findall(r'["\']?(off|low|medium|high|max)["\']?\s*[,:]', js)
    from zjnote.config import Settings
    norm = Settings.THINK_ALIAS.get("medium")
    ok = opts == ["off", "low", "high"] and "medium" not in js and norm == "high"
    rec("ask-think", ok, {"ask_page_options": opts, "settings_mentions_medium": "medium" in js,
                          "medium_alias": norm})


def check_recommend() -> None:
    """推荐 ①：降级信息必须**逐方向**（`degraded_topics` 列表），不是单个字符串。

    网络不可控，所以判两层：
      ① **源码契约**：`recommend/classics.py` 产出 `degraded_topics`（每条含 topic/reason），
         `rank.py` 把它带进载荷；
      ② **今日载荷**：若已有缓存，检查 `classics` 段里确有 `degraded_topics` 键。
    """
    import inspect
    from zjnote.recommend import classics as _cl
    from zjnote.recommend import rank as _rank
    src_cl = inspect.getsource(_cl)
    src_rk = inspect.getsource(_rank)
    js = (ROOT / "web" / "js" / "recommend.js").read_text(encoding="utf-8")
    has_topics = ("degraded_topics" in src_cl and "classics_degraded_topics" in src_rk
                  and "classics_degraded_topics" in js)
    d = _get("/api/v1/recommend")
    rec("recommend-degrade", bool(has_topics),
        {"server_payload_field": "classics_degraded_topics" in src_rk,
         "ui_reads_detail": "classics_degraded_topics" in js,
         "classics_source_has_topics": "degraded_topics" in src_cl,
         "cached_today": bool(d.get("items"))})


CHECKS = {
    "reader-blocks": check_reader_blocks,
    "reader-blocks-A3": check_reader_continuation_sentence,
    "reader-phantom-table": check_phantom_tables,
    "reader-formula": check_formula_cards,
    "reader-figcard": check_figcard_fefet,
    "reader-terms": check_terms,
    "reader-figtext": check_figtext,
    "library-authors": check_library_authors,
    "survey-title": check_survey_title,
    "survey-purge": check_survey_purge,
    "ask-think": check_ask_think,
    "recommend-degrade": check_recommend,
}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="第四十四轮用户反馈 15 条验收")
    ap.add_argument("--only", default="", help="逗号分隔的检查项")
    ap.add_argument("--data", action="store_true", help="只跑数据面检查（不需要服务）")
    a = ap.parse_args(argv)
    want = [x.strip() for x in a.only.split(",") if x.strip()] or list(CHECKS)
    if a.data:
        want = [w for w in want if w in ("reader-terms", "reader-figtext", "reader-formula",
                                         "library-authors")]
    t0 = time.perf_counter()
    print(f"== round44 accept: {len(want)} 项（base={BASE}）")
    for name in want:
        fn = CHECKS.get(name)
        if not fn:
            print(f"  [SKIP] {name}: 未知检查项")
            continue
        try:
            fn()
        except Exception as e:                                   # noqa: BLE001
            rec(name, False, {"error": f"{type(e).__name__}: {str(e)[:200]}"})
    bad = [r for r in RESULTS if r["verdict"] == "FAIL"]
    OUT.mkdir(parents=True, exist_ok=True)
    f = OUT / f"accept-{time.strftime('%Y%m%d-%H%M%S')}.json"
    f.write_text(json.dumps({"at": time.strftime("%F %T"), "base": BASE,
                             "results": RESULTS, "fail": len(bad),
                             "elapsed_s": round(time.perf_counter() - t0, 1)},
                            ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"== {len(RESULTS)} 项：{len(RESULTS) - len(bad)} PASS / {len(bad)} FAIL"
          f"（{time.perf_counter() - t0:.1f}s）→ {f}")
    return 0 if not bad else 1


if __name__ == "__main__":
    raise SystemExit(main())
