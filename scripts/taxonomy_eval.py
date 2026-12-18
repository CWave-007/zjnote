#!/usr/bin/env python3
"""分类外部标签基准 + 覆盖率评估（v1.53.8；只读 DB，不写库、不跑 LLM）。

背景：v1.53.8 拍板不做人工 gold set（另立计划，≥300/≥100 双标），本脚本只做：
  1. **外部标签基准尝试**：从 `documents.title` / `meta_json` 中提取 arXiv 主类目
     （`[cs.LG]` 这类），经 `scripts/standards_catalog.py` 的合法类目表校验后，
     按 `ARXIV_EXPECTED`（arXiv 类目 → 可接受的 zjnote 门类集合）评估 `doc_tax.discipline`
     的 accuracy / macro-F1 / 混淆矩阵 / 覆盖率 / 待定率。
  2. **不可靠时降级 coverage 评估**：若可提取主类目的文献数过少（默认 < 30），
     如实报告"外部标签不可用"，accuracy/macro-F1 仅作极小样本参考、不得对外宣称；
     主报告转为覆盖率/待定率/门类分布（arXiv 子集 vs 非 arXiv 子集）。
  3. **smoke 样例（20–40 条，非 gold）**：每门类抽 1–2 篇，列 doc_id/标题/库内 doc_tax/
     仅标题规则分类/命中证据，供用户或领域专家人工复核；**明确标注 smoke、非 gold**。
  4. 输出 JSON + Markdown 到 `docs/`（或 `--out-dir`）；脚本绝不写 DB。

限制（必须随报告一起读）：
  - 当前索引库**没有 arXiv 主类目列**；类目只零星出现在 `title`/`meta_json`（如
    `arXiv:2506.16419v1 [cs.LG] 19 Jun 2025`），覆盖率很低（实测见报告）；
  - arXiv 主类目是**作者自选**、多标签、与 zjnote 16 门类不是一一对应；
    这里用"可接受门类集合"（见 `ARXIV_EXPECTED`）降低一对多误差；
  - 分类器评估时**不喂 cats**（`import_` 本就不传；smoke 也只传 title），避免循环；
  - 本评估**不是**人工 gold set；任何 accuracy 数字只代表该极小外部标签子集。

用法：
    python3 scripts/taxonomy_eval.py --db data/index.sqlite --out-dir docs
    python3 scripts/taxonomy_eval.py --db /tmp/snapshot.sqlite --min-labels 30 --smoke 32
    # 只读：脚本用 `file:<db>?mode=ro` 打开；不存在则报错退出，不创建库
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / ".pylibs"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from zjnote.ingest import taxonomy as tax          # noqa: E402

try:
    from standards_catalog import ARXIV            # noqa: E402
except Exception as exc:                            # pragma: no cover
    raise SystemExit(f"scripts/standards_catalog.py 不可用：{exc}")

ARXIV_SET = set(ARXIV)
CAT_RE = re.compile(r"\[([a-z-]+(?:\.[A-Za-z-]+)?)\]")

# ---------------------------------------------------------------------------
# arXiv 主类目 → 可接受的 zjnote 门类集合（外部弱标签；一对多；冻结，改需评审）
# None = zjnote 无对应门类（不纳入 accuracy，仅计入 coverage）
# ---------------------------------------------------------------------------
ARXIV_EXPECTED: dict[str, set[str] | None] = {
    "cs.IT": {"computer_science", "info_comm"},
    "cs.NE": {"computer_science", "computing"},
    "cs.ET": {"electronics", "microelectronics", "computer_science", "interdisciplinary"},
    "cs.RO": {"computer_science", "control"},
    "cs.MS": {"computer_science", "computing", "math"},
    "cs.DC": {"computer_science", "computing"},
    "cs.PF": {"computer_science", "computing"},
    "cs.AR": {"computer_science", "electronics", "microelectronics"},
    "cs.SY": {"control", "computer_science"},
    "cs.CV": {"computer_science", "biomedical", "electronics"},
    "eess.SP": {"info_comm", "electronics", "biomedical", "physics"},
    "eess.SY": {"control", "electrical", "energy", "computing", "computer_science"},
    "eess.AS": {"info_comm", "computer_science", "electronics"},
    "eess.IV": {"biomedical", "electronics", "computer_science"},
    "physics.optics": {"electronics", "physics"},
    "physics.app-ph": {"electronics", "microelectronics", "physics", "materials"},
    "physics.chem-ph": {"chemistry", "physics"},
    "physics.comp-ph": {"computing", "physics", "materials", "chemistry"},
    "physics.flu-dyn": {"energy", "computing", "physics"},
    "physics.geo-ph": {"physics", "civil_env"},
    "physics.ins-det": {"electronics", "microelectronics", "physics"},
    "physics.bio-ph": {"biomedical", "physics"},
    "physics.med-ph": {"biomedical"},
    "physics.class-ph": {"physics", "computing"},
    "physics.atm-clus": {"chemistry", "physics"},
    "quant-ph": {"physics", "interdisciplinary"},
    "math.OC": {"math", "control"},
    "math.NA": {"math", "computing"},
    "stat.ML": {"math", "computer_science"},
    "q-bio.BM": {"biomedical", "chemistry"},
}
ARCHIVE_DEFAULT: dict[str, set[str] | None] = {
    "cs": {"computer_science"}, "eess": {"info_comm", "control"},
    "math": {"math"}, "stat": {"math"}, "physics": {"physics"},
    "cond-mat": {"materials", "physics"}, "quant-ph": {"physics", "interdisciplinary"},
    "q-bio": {"biomedical"}, "math-ph": {"physics", "math"},
    "nucl-ex": {"physics"}, "nucl-th": {"physics"},
    "astro-ph": None, "hep-ex": None, "hep-lat": None, "hep-ph": None, "hep-th": None,
    "gr-qc": None, "nlin": None, "econ": None, "q-fin": None,
}


def expected_disciplines(cat: str) -> set[str] | None:
    """arXiv 主类目 → 可接受 zjnote 门类集合；None=无对应/不评估。"""
    c = (cat or "").strip()
    if not c:
        return None
    if c in ARXIV_EXPECTED:
        return set(ARXIV_EXPECTED[c])
    archive = c.split(".")[0]
    return set(ARCHIVE_DEFAULT[archive]) if ARCHIVE_DEFAULT.get(archive) else None


def extract_arxiv_cats(text: str) -> list[str]:
    """从文本中提取合法 arXiv 类目（按出现顺序去重；非法 token 忽略）。"""
    out: list[str] = []
    for m in CAT_RE.findall(text or ""):
        if m in ARXIV_SET and m not in out:
            out.append(m)
    return out


def collect_cats(row: dict) -> list[str]:
    """从 title + meta_json 中提取 arXiv 类目（当前库唯一可得来源；可能为空）。"""
    cats = extract_arxiv_cats(str(row.get("title") or ""))
    meta = row.get("meta_json")
    if isinstance(meta, str) and meta:
        for c in extract_arxiv_cats(meta):
            if c not in cats:
                cats.append(c)
    return cats


def _macro_f1(pairs: list[tuple[str, str]]) -> tuple[float | None, dict]:
    """多类 macro-F1（按真实类宏平均；未预测/未出现的类按 0 计）。"""
    if not pairs:
        return None, {}
    labels = sorted({t for t, _ in pairs} | {p for _, p in pairs})
    per: dict[str, dict] = {}
    for lab in labels:
        tp = sum(1 for t, p in pairs if t == lab and p == lab)
        fp = sum(1 for t, p in pairs if t != lab and p == lab)
        fn = sum(1 for t, p in pairs if t == lab and p != lab)
        prec = tp / (tp + fp) if tp + fp else 0.0
        rec = tp / (tp + fn) if tp + fn else 0.0
        f1 = 2 * prec * rec / (prec + rec) if prec + rec else 0.0
        per[lab] = {"support": tp + fn, "precision": round(prec, 4),
                    "recall": round(rec, 4), "f1": round(f1, 4)}
    macro = sum(v["f1"] for v in per.values()) / len(per) if per else None
    return (round(macro, 4) if macro is not None else None), per


def evaluate_rows(rows: list[dict], *, min_labels: int = 30) -> dict:
    """纯函数：对行集合做外部标签 + 覆盖率评估（不碰 DB；便于单测）。"""
    total = len(rows)
    arxiv_rows = [r for r in rows if str(r.get("arxiv") or "").strip()]
    non_arxiv = total - len(arxiv_rows)

    def cov(rs: list[dict]) -> dict:
        n = len(rs)
        st = Counter(str(r.get("status") or "missing") for r in rs)
        classified = st.get("classified", 0) + st.get("multi", 0)
        with_topic = sum(1 for r in rs if r.get("topic"))
        with_field = sum(1 for r in rs if r.get("field"))
        with_disc = sum(1 for r in rs if r.get("discipline"))
        confs = [float(r["confidence"]) for r in rs if r.get("confidence") is not None]
        confs.sort()
        return {
            "n": n,
            "status": dict(sorted(st.items())),
            "topic_coverage": round(with_topic / n, 4) if n else None,
            "field_coverage": round(with_field / n, 4) if n else None,
            "discipline_coverage": round(with_disc / n, 4) if n else None,
            "classified_or_multi": classified,
            "classified_or_multi_rate": round(classified / n, 4) if n else None,
            "pending_topic_rate": round(st.get("pending_topic", 0) / n, 4) if n else None,
            "unclassified_rate": round(st.get("unclassified", 0) / n, 4) if n else None,
            "confidence_median": round(confs[len(confs) // 2], 4) if confs else None,
            "confidence_mean": round(sum(confs) / len(confs), 4) if confs else None,
            "manual": sum(1 for r in rs if str(r.get("source") or "") == "manual"),
        }

    # 外部标签：可提取类目 / 合法 / 有期望映射 / 有预测门类
    extracted = 0
    mapped = 0
    unmapped_cats: Counter = Counter()
    label_rows: list[dict] = []
    cat_counts: Counter = Counter()
    for r in rows:
        cats = collect_cats(r)
        if not cats:
            continue
        extracted += 1
        cat = cats[0]
        cat_counts[cat] += 1
        exp = expected_disciplines(cat)
        if exp is None:
            unmapped_cats[cat] += 1
            continue
        pred = str(r.get("discipline") or "")
        if not pred:
            continue
        mapped += 1
        label_rows.append({**r, "arxiv_cat": cat, "expected": sorted(exp), "pred": pred,
                           "hit": pred in exp})

    pairs = [(lr["expected"][0], lr["pred"]) for lr in label_rows]
    acc = round(sum(1 for lr in label_rows if lr["hit"]) / len(label_rows), 4) if label_rows else None
    macro, per = _macro_f1(pairs) if label_rows else (None, {})
    confusion: dict[str, Counter] = {}
    for lr in label_rows:
        confusion.setdefault(lr["expected"][0], Counter())[lr["pred"]] += 1
    confusion_out = {k: dict(sorted(v.items())) for k, v in sorted(confusion.items())}
    # 多标签允许集命中率（同一标签若预测落在任一可接受门类都算命中）
    degraded = len(label_rows) < min_labels
    return {
        "generated_at": None,
        "total_rows": total,
        "arxiv_id_rows": len(arxiv_rows),
        "non_arxiv_id_rows": non_arxiv,
        "coverage": {"all": cov(rows), "arxiv_id": cov(arxiv_rows),
                     "non_arxiv_id": cov([r for r in rows if not str(r.get("arxiv") or "").strip()])},
        "external_labels": {
            "source": "documents.title / meta_json 中的 [arXiv 类目]（库内无独立主类目列）",
            "extracted_rows": extracted,
            "extracted_rate_of_all": round(extracted / total, 4) if total else None,
            "extracted_rate_of_arxiv": round(extracted / len(arxiv_rows), 4) if arxiv_rows else None,
            "mapped_rows": mapped,
            "unmapped_cat_rows": sum(unmapped_cats.values()),
            "unmapped_cats": dict(unmapped_cats.most_common(20)),
            "top_cats": dict(cat_counts.most_common(20)),
            "valid_labels": len(label_rows),
            "degraded_to_coverage": degraded,
            "min_labels": min_labels,
            "accuracy": acc,
            "macro_f1": macro,
            "per_class": per,
            "confusion_matrix": confusion_out,
            "label_rows": [
                {"doc_id": lr["doc_id"], "arxiv_cat": lr["arxiv_cat"],
                 "expected": lr["expected"], "predicted": lr["pred"], "hit": lr["hit"]}
                for lr in label_rows
            ],
            "note": ("外部标签仅能从 title/meta_json 零星提取；有效标签数 "
                     f"{len(label_rows)}（阈值 {min_labels}）。"
                     + ("**已降级为 coverage 评估**；accuracy/macro-F1/混淆矩阵只作极小样本参考，"
                        "不得对外宣称分类准确率。" if degraded else "样本量达标，但仍为外部弱标签。")),
        },
    }


def fetch_rows(db: Path) -> list[dict]:
    """只读打开 DB，取 documents + doc_tax（缺失 doc_tax 行也保留）。"""
    uri = f"file:{Path(db).resolve().as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=30.0)
    conn.row_factory = sqlite3.Row
    try:
        cur = conn.execute(
            "SELECT d.doc_id, d.arxiv, d.title, d.meta_json, d.year, d.venue,"
            " t.discipline, t.field, t.topic, t.status, t.confidence, t.source"
            " FROM documents d LEFT JOIN doc_tax t ON t.doc_id = d.doc_id"
            " ORDER BY d.doc_id")
        return [dict(r) for r in cur.fetchall()]
    finally:
        conn.close()


def build_smoke(db: Path, *, limit: int = 32) -> list[dict]:
    """人工可复核 smoke（非 gold）：每门类优先 2 篇，标题单信号 classify(explain=True)。"""
    rows = fetch_rows(db)
    by_disc: dict[str, list[dict]] = {}
    for r in rows:
        by_disc.setdefault(str(r.get("discipline") or "（无门类）"), []).append(r)
    picked: list[dict] = []
    per = max(1, limit // max(1, len(by_disc)))
    for disc in sorted(by_disc):
        cand = sorted(by_disc[disc], key=lambda r: str(r.get("doc_id")))
        # 优先有标题、arXiv 的；保留 1 个 pending/unclassified 样本
        cand.sort(key=lambda r: (not str(r.get("title") or "").strip(),
                                 not str(r.get("arxiv") or "").strip(),
                                 str(r.get("doc_id"))))
        picked.extend(cand[:per])
    if len(picked) > limit:
        picked = picked[:limit]
    out: list[dict] = []
    for r in picked:
        title = str(r.get("title") or "")
        try:
            cls = tax.classify(title=title, abstract="", has_notes=True, explain=True)
            ev = [f"{e.get('kw')}@{e.get('layer')}" for e in (cls.get("explain") or [])[:5]]
        except Exception as exc:  # pragma: no cover
            cls, ev = {"status": "error", "reason": str(exc)[:80]}, []
        out.append({
            "doc_id": r.get("doc_id"), "arxiv": r.get("arxiv"), "title": title[:180],
            "stored": {"discipline": r.get("discipline"), "field": r.get("field"),
                       "topic": r.get("topic"), "status": r.get("status"),
                       "confidence": r.get("confidence")},
            "title_only": {"discipline": cls.get("discipline"), "field": cls.get("field"),
                           "topic": cls.get("topic"), "status": cls.get("status"),
                           "confidence": cls.get("confidence"),
                           "reason": cls.get("reason")},
            "evidence": ev,
            "agreement": bool(cls.get("topic") and cls.get("topic") == r.get("topic")),
            "note": "smoke：仅标题规则分类 + 库内 doc_tax 对照，非 gold；需人工复核",
        })
    return out


def render_md(rep: dict, smoke: list[dict], *, db: str, cmd: str, db_note: str = "只读打开；未写库") -> str:
    ext = rep["external_labels"]
    cov = rep["coverage"]
    L: list[str] = []
    L.append("# v1.53.8 分类外部标签与覆盖率评估报告（自动生成）")
    L.append("")
    L.append(f"> 生成：`{cmd}`；DB 只读：`{db}`（{db_note}）；样本：documents {rep['total_rows']} 行（有 arXiv ID {rep['arxiv_id_rows']}）。")
    L.append("> **重要**：本报告是**外部弱标签基准尝试 + 覆盖率评估**，**不是**人工 gold set；"
             "当前库无独立 arXiv 主类目列，主类目只能从 title/meta_json 零星提取。")
    L.append("")
    L.append("## 1. 结论（先看这里）")
    L.append("")
    ext_note = ("外部标签**不可靠，已降级为 coverage 评估**"
                if ext["degraded_to_coverage"] else "外部标签样本量达标（仍为弱标签）")
    L.append(f"- **外部标签**：从 {rep['total_rows']} 行中仅提取到 {ext['extracted_rows']} 行 "
             f"（占全库 {ext['extracted_rate_of_all']:.2%}；占有 arXiv ID 行 {ext['extracted_rate_of_arxiv']:.2%}）；"
             f"其中有效标签 {ext['valid_labels']} 行 → {ext_note}。")
    if ext["degraded_to_coverage"]:
        L.append("- **accuracy / macro-F1 / 混淆矩阵**：仅 {0} 行有效样本，**不作准确率结论**（详见 §3）。".format(ext["valid_labels"]))
    else:
        L.append(f"- **accuracy={ext['accuracy']}，macro-F1={ext['macro_f1']}**（外部弱标签；非 gold）。")
    L.append("- **覆盖率（全库）**：topic {:.1%} / field {:.1%} / discipline {:.1%}；classified+multi {:.1%}；"
             "pending_topic {:.1%}；unclassified {:.1%}。".format(
                 cov["all"]["topic_coverage"] or 0, cov["all"]["field_coverage"] or 0,
                 cov["all"]["discipline_coverage"] or 0, cov["all"]["classified_or_multi_rate"] or 0,
                 cov["all"]["pending_topic_rate"] or 0, cov["all"]["unclassified_rate"] or 0))
    L.append("- **arXiv 子集 vs 非 arXiv**：topic 覆盖率 {:.1%} vs {:.1%}；classified+multi {:.1%} vs {:.1%}；"
             "pending {:.1%} vs {:.1%}。".format(
                 cov["arxiv_id"]["topic_coverage"] or 0, cov["non_arxiv_id"]["topic_coverage"] or 0,
                 cov["arxiv_id"]["classified_or_multi_rate"] or 0, cov["non_arxiv_id"]["classified_or_multi_rate"] or 0,
                 cov["arxiv_id"]["pending_topic_rate"] or 0, cov["non_arxiv_id"]["pending_topic_rate"] or 0))
    L.append("- **分类结果未改变**：v1.53.8 只加标准映射/证据/评估；本报告读取现有 `doc_tax`，不重跑、不写库。")
    L.append("")
    L.append("## 2. 数据与方法")
    L.append("")
    L.append("| 项 | 说明 |")
    L.append("|---|---|")
    L.append("| 样本 | `documents LEFT JOIN doc_tax` 全量行（只读） |")
    L.append("| 外部标签来源 | `documents.title` / `meta_json` 中的 `[cs.LG]` 式 arXiv 主类目；用 `scripts/standards_catalog.ARXIV` 校验合法性 |")
    L.append("| 期望门类 | `ARXIV_EXPECTED`（arXiv 类目 → 可接受 zjnote 门类集合，一对多；`None`=无对应，不纳入 accuracy） |")
    L.append("| 预测 | `doc_tax.discipline`（分类器产物；**未喂 cats**；pending_topic 的门类也计入） |")
    L.append("| 指标 | accuracy（命中任一可接受门类）、macro-F1、混淆矩阵、topic/field/discipline 覆盖率、待定率、置信度中位数 |")
    L.append("| 限制 | ① 库无独立 arXiv 类目列，提取率极低；② arXiv 主类目为作者自选、多标签；③ arXiv 与 16 门类非一一对应；④ 不是人工 gold；⑤ 仅当前库快照 |")
    L.append("")
    L.append("## 3. 外部标签基准（尝试结果）")
    L.append("")
    L.append("| 指标 | 值 |")
    L.append("|---|---|")
    L.append(f"| 全库行数 | {rep['total_rows']} |")
    L.append(f"| 有 arXiv ID 行 | {rep['arxiv_id_rows']} |")
    L.append(f"| 可提取类目行 | {ext['extracted_rows']}（全库 {ext['extracted_rate_of_all']:.2%}；arXiv 行 {ext['extracted_rate_of_arxiv']:.2%}） |")
    L.append(f"| 合法类目且可映射 | {ext['mapped_rows']} |")
    L.append(f"| 有效标签（有预测门类） | {ext['valid_labels']} |")
    L.append(f"| 降级为 coverage | {'是' if ext['degraded_to_coverage'] else '否'}（阈值 {ext['min_labels']}） |")
    L.append(f"| accuracy | {ext['accuracy'] if ext['accuracy'] is not None else '—（样本不足）'} |")
    L.append(f"| macro-F1 | {ext['macro_f1'] if ext['macro_f1'] is not None else '—（样本不足）'} |")
    L.append("")
    if ext["top_cats"]:
        L.append("提取到的类目分布（前 20）：" + "、".join(f"`{k}`×{v}" for k, v in ext["top_cats"].items()))
        L.append("")
    if ext["label_rows"]:
        L.append("| doc_id | arXiv 类目 | 期望门类（可接受） | 预测门类 | 命中 |")
        L.append("|---|---|---|---|---|")
        for lr in ext["label_rows"]:
            L.append(f"| `{lr['doc_id']}` | `{lr['arxiv_cat']}` | {', '.join(lr['expected'])} | `{lr['predicted']}` | {'✅' if lr['hit'] else '❌'} |")
        L.append("")
    if ext["confusion_matrix"]:
        L.append("混淆矩阵（极小样本，仅供核对）：")
        L.append("")
        L.append("| 期望 \\ 预测 | 计数 |")
        L.append("|---|---|")
        for k, v in ext["confusion_matrix"].items():
            L.append(f"| `{k}` | " + "、".join(f"`{ik}`×{iv}" for ik, iv in v.items()) + " |")
        L.append("")
    L.append("**结论**：当前库无法支撑基于 arXiv 主类目的准确率评估；" + ext["note"])
    L.append("")
    L.append("## 4. 覆盖率评估（降级主报告）")
    L.append("")
    L.append("| 子集 | n | topic 覆盖 | field 覆盖 | discipline 覆盖 | classified+multi | pending_topic | unclassified | 置信度中位 | manual |")
    L.append("|---|---|---|---|---|---|---|---|---|---|")
    for key, label in (("all", "全库"), ("arxiv_id", "有 arXiv ID"), ("non_arxiv_id", "无 arXiv ID")):
        c = cov[key]
        L.append(f"| {label} | {c['n']} | {c['topic_coverage']:.1%} | {c['field_coverage']:.1%} | "
                 f"{c['discipline_coverage']:.1%} | {c['classified_or_multi_rate']:.1%} | "
                 f"{c['pending_topic_rate']:.1%} | {c['unclassified_rate']:.1%} | "
                 f"{c['confidence_median'] if c['confidence_median'] is not None else '—'} | {c['manual']} |")
    L.append("")
    L.append("状态计数（全库）：" + "、".join(f"`{k}`={v}" for k, v in cov["all"]["status"].items()))
    L.append("")
    L.append("## 5. Smoke 样例（20–40 条，人工可复核；**非 gold**）")
    L.append("")
    L.append("抽样：按库内门类分层，每门类优先 1–2 篇；`title_only` 列是**仅标题**跑 `taxonomy.classify(explain=True)` "
             "的结果（不传 cats/abstract），用于人工核对「标题是否足以支撑该分类」；`stored` 为库内现有 `doc_tax`。"
             "**smoke 不是准确率样本，不得计入 gold 指标。**")
    L.append("")
    L.append("| # | doc_id | 标题（截断） | 库内（门类/一级/方向/状态） | 仅标题分类（方向/状态/匹配度） | 命中证据（前 5） | 与库内一致 |")
    L.append("|---|---|---|---|---|---|---|")
    for i, s in enumerate(smoke, 1):
        st = s["stored"]
        to = s["title_only"]
        L.append(f"| {i} | `{s['doc_id']}` | {str(s['title']).replace('|', '/')[:90]} | "
                 f"{st.get('discipline')}/{st.get('field')}/{st.get('topic')}/{st.get('status')} | "
                 f"{to.get('topic')}/{to.get('status')}/{to.get('confidence')} | "
                 f"{', '.join(s['evidence']) or '—'} | {'✅' if s['agreement'] else '—'} |")
    L.append("")
    L.append("## 6. 人工 gold set 计划（本版不做，待用户/领域专家标注）")
    L.append("")
    L.append("| 项 | 计划 |")
    L.append("|---|---|")
    L.append("| 规模 | ≥300 篇；16 门类分层（每门类 ≥12），强制纳入 multi/pending/unclassified/manual；arXiv 有/无各半 |")
    L.append("| 双标 | ≥100 篇双人独立标注（不看算法输出与 arXiv 类目）；报告 Cohen's κ；分歧由第三人/用户裁决 |")
    L.append("| 指标 | discipline/field/topic top1 accuracy、macro-F1、覆盖率、待定率、混淆矩阵、标准映射一致率、与 v1.53.7 基线对比 |")
    L.append("| 门槛 | discipline top1 ≥85%、field macro-F1 ≥0.70、topic top1 ≥65%、覆盖率 ≥80%、待定率 ≤20%（待基线校准）；未过不发布 |")
    L.append("| 工具 | 后续新增 `scripts/taxonomy_gold_eval.py`；gold 文件放 `data/gold/`（或 docs 附件）；标注手册与裁决记录入库 |")
    L.append("")
    L.append("## 7. 复现与限制")
    L.append("")
    L.append(f"- 复现：`{cmd}`（只读 DB；`file:<db>?mode=ro`）。")
    L.append("- 若未来 `documents`/`meta_json` 补存 arXiv 主类目（或接入 arXiv API 缓存），本脚本的 `evaluate_rows` 可直接复跑，取消降级。")
    L.append("- 本报告不构成对分类准确率的宣称；方法学结论见 `docs/2026-12-16-v1.53.8-分类方法学与标准对齐.md`。")
    L.append("- 残余风险：外部标签提取规则 `[cat]` 可能误抓正文中的方括号；当前仅 10 条左右，已逐条列在 §3。")
    L.append("")
    return "\n".join(L) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="v1.53.8 分类外部标签/覆盖率评估（只读 DB）")
    ap.add_argument("--db", default="", help="index.sqlite 路径（缺省取当前 settings 的 db_path；只读打开）")
    ap.add_argument("--out-dir", default=str(ROOT / "docs"), help="输出目录（默认 docs/）")
    ap.add_argument("--out-md", default="2026-12-16-v1.53.8-分类外部标签与覆盖评估.md")
    ap.add_argument("--out-json", default="2026-12-16-v1.53.8-分类外部标签与覆盖评估.json")
    ap.add_argument("--smoke", type=int, default=32, help="smoke 样例行数（0=跳过；建议 20–40）")
    ap.add_argument("--min-labels", type=int, default=30, help="外部标签有效样本阈值（低于则降级）")
    ap.add_argument("--no-write", action="store_true", help="只打印不写文件")
    ap.add_argument("--db-note", default="只读打开；未写库", help="报告里 DB 的来源/只读说明")
    a = ap.parse_args(argv)
    if a.db:
        db = Path(a.db)
    else:
        from zjnote.config import load_settings
        db = Path(load_settings().db_path)
    if not db.is_file():
        print(f"❌ DB 不存在：{db}", file=sys.stderr)
        return 2
    rows = fetch_rows(db)
    rep = evaluate_rows(rows, min_labels=a.min_labels)
    rep["generated_at"] = __import__("datetime").datetime.now().isoformat(timespec="seconds")
    rep["db"] = str(db)
    rep["db_note"] = a.db_note
    smoke = build_smoke(db, limit=a.smoke) if a.smoke else []
    rep["smoke"] = {"note": "smoke：20–40 条人工可复核样例，非 gold；不计入准确率", "rows": smoke}
    cmd = f"python3 scripts/taxonomy_eval.py --db {db} --min-labels {a.min_labels} --smoke {a.smoke}"
    ext = rep["external_labels"]
    print(f"样本 {rep['total_rows']}（arXiv {rep['arxiv_id_rows']}）；外部类目可提取 {ext['extracted_rows']}；"
          f"有效标签 {ext['valid_labels']}；降级={ext['degraded_to_coverage']}；"
          f"accuracy={ext['accuracy']} macro-F1={ext['macro_f1']}")
    print(f"覆盖率（全库）：topic {rep['coverage']['all']['topic_coverage']:.1%}；"
          f"classified+multi {rep['coverage']['all']['classified_or_multi_rate']:.1%}；"
          f"pending {rep['coverage']['all']['pending_topic_rate']:.1%}")
    if not a.no_write:
        out = Path(a.out_dir)
        out.mkdir(parents=True, exist_ok=True)
        (out / a.out_json).write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
        (out / a.out_md).write_text(render_md(rep, smoke, db=str(db), cmd=cmd, db_note=a.db_note), encoding="utf-8")
        print(f"已写：{out / a.out_md}")
        print(f"已写：{out / a.out_json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
