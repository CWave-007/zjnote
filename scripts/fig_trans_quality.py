#!/usr/bin/env python3
"""图内翻译质量度量（v1.28.0，P2-R9'）——把"翻译好不好"从口号变成数字。

## 为什么需要它

用户要求（2026-11-09）："翻译品质：图内文字全量翻译、术语一致、不误译正文、不丢行、不重复"。
这些词此前都只由视觉专员主观判断，没有可复算的口径；一旦译文出错，只能靠人眼偶然发现。
本脚本把每条要求落成一个**可复算的指标**，与几何度量（`fig_recall.py`）配套：

| 指标 | 定义 | 目标 |
|---|---|---|
| `fresh` | 侧车区域矩形与当前图卡的 IoU ≥0.95（否则用户点了热区会错位） | 全部 fresh |
| `cover` | 有译文的条目 / 条目总数 | 越高越好 |
| `empty` | `target` 为空或缺失的条目数 | 0 |
| `same` | `source == target`（未翻译，如纯数字/符号属正常，需按"含字母"再判） | 越小越好 |
| `prose` | `source` 是**成句正文**却被当成图内文字的条目（≥8 词且含 ≥4 个英文词） | 0 |
| `dup` | 同一区域内 `target` 重复出现（丢行/重复的典型症状） | 越小越好 |
| `hi_src` | 含字母但 `target == source` 的条目（**真·该翻没翻**；技术记号已排除） | 0 |
| `hi_src_loose` | 旧口径（把变量名/代码/LaTeX 也算进去，保留用于对照） | 仅供对照 |
| `garbled` | **OCR 复核队列**：字符统计异常的条目（不等于缺陷，需人眼看过） | 复核后为 0 |
| `garbled_loose` | 旧口径（把密集技术标签也算进去，保留用于对照） | 仅供对照 |

## 用法

    python3 scripts/fig_trans_quality.py                       # 30 篇典型论文
    python3 scripts/fig_trans_quality.py --docs a/b,c/d --pages 6,7
    python3 scripts/fig_trans_quality.py --sample 60           # 30 篇之外再抽 60 页
"""
from __future__ import annotations

import os
# v1.28.0（第六十九轮）：**度量进程只读块缓存**。
# 理由：度量可以复用「同一套代码 + 同一组开关」产出的缓存，但**不许写**——实测度量进程与
# 服务进程并发写同一个 key，让「PipeDRAM p11 两张卡」在读数里凭空消失，重跑又出现。
os.environ.setdefault("ZJNOTE_BLOCKS_CACHE_WRITE", "0")
import argparse
import json
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / ".pylibs"))
sys.path.insert(0, str(ROOT / "scripts"))

from zjnote.config import load_settings          # noqa: E402
from zjnote.reading import layout as L           # noqa: E402

try:
    from fig_recall import DOCS30                 # 同一份 30 篇清单
except Exception:                                 # pragma: no cover
    DOCS30 = []


def _rect(r) -> dict | None:
    try:
        return {k: float(r[k]) for k in ("x0", "y0", "x1", "y1")}
    except Exception:
        return None


def _iou(a: dict, b: dict) -> float:
    ix = max(0.0, min(a["x1"], b["x1"]) - max(a["x0"], b["x0"]))
    iy = max(0.0, min(a["y1"], b["y1"]) - max(a["y0"], b["y0"]))
    inter = ix * iy
    ua = ((a["x1"] - a["x0"]) * (a["y1"] - a["y0"])
          + (b["x1"] - b["x0"]) * (b["y1"] - b["y0"]) - inter)
    return inter / max(1e-12, ua)


def _alpha_words(s: str) -> int:
    n = 0
    for t in str(s or "").split():
        c = [ch for ch in t if ch.isalnum()]
        if len(t) >= 3 and c and sum(1 for ch in c if ch.isalpha()) / len(c) >= 0.8:
            n += 1
    return n


_CODE_CHARS = set("#;{}[]\"'=<>|")


def _code_like(s: str) -> bool:
    """源码行（必须原样保留，不算"该译没译"）。

    实测（QIEO p13/p14/p16）：图里贴的是一段 Python/Julia 代码，条目形如
    `config = struct( ...`、`opt = Optimizer(config)`、`@printf("SSE = %.4f …")`。
    这些**保留原文是正确行为**，早先的指标把它们全算成"未翻译"（52 条里有 50 条是代码）。
    """
    t = str(s or "")
    if any(ch in _CODE_CHARS for ch in t):
        return True
    low = t.lower()
    for kw in ("def ", "function ", "return ", "import ", "print(", "config =", "opt =",
               "for ", "while ", "end\n"):
        if low.startswith(kw) or (" " + kw) in low:
            return True
    return False


def _is_prose(s: str, box: list | None = None, region_w: float | None = None) -> bool:
    """成句正文的判据（**必须同时是"占满一整行宽"**）。

    第一版只看"词数 ≥8 + 以句读结尾"，把子图标题 `(a) Sequence length = 1K, batch size = 18.`
    和作者脚注 `Y. Liu, C. Liu, S. Shen, et al.` 全算成正文（全库虚报 277 条）。
    正文行的排版特征不是"有多少词"，而是**占满整栏宽度**：子图标题只占半行，正文占满整行。
    所以加一条几何判据：文本框宽度 ≥ 区域宽度的 60%。
    """
    w = str(s or "").split()
    if len(w) < 8 or _alpha_words(s) < 4 or str(s).strip()[-1:] not in ".,;:":
        return False
    if box and len(box) == 4 and region_w:
        try:
            if (float(box[2]) - float(box[0])) / max(1e-6, float(region_w)) < 0.60:
                return False
        except Exception:
            pass
    return True


def region_report(settings, doc: str, page: int) -> dict:
    """单页：侧车里的每个区域 vs 当前图卡 + 译文质量指标。"""
    safe = doc.replace("/", "__")
    zh = ROOT / "data" / "figures" / safe / f"p{page}.zh.json"
    out = {"doc": doc, "page": page, "sidecar": zh.is_file(), "regions": []}
    if not zh.is_file():
        return out
    try:
        data = json.loads(zh.read_text(encoding="utf-8"))
    except Exception as e:                        # noqa: BLE001
        out["error"] = f"{type(e).__name__}: {e}"
        return out
    try:
        pb = L.page_blocks(settings, doc, page) or {}
    except Exception as e:                        # noqa: BLE001
        out["error"] = f"{type(e).__name__}: {e}"
        return out
    cards = []
    for b in pb.get("blocks") or []:
        f = b.get("fig") or {}
        if f.get("idx") is None:
            continue
        r = _rect(f)
        if r:
            cards.append((int(f["idx"]), r))
    for reg in data.get("regions") or []:
        r = _rect(reg.get("rect") or {})
        texts = reg.get("texts") or []
        best_iou, best_idx = 0.0, None
        for idx, c in cards:
            v = _iou(r, c) if r else 0.0
            if v > best_iou:
                best_iou, best_idx = v, idx
        cover = sum(1 for t in texts if str(t.get("target") or "").strip()) / max(1, len(texts))
        empty = sum(1 for t in texts if not str(t.get("target") or "").strip())
        same = sum(1 for t in texts if str(t.get("target") or "").strip() == str(t.get("source") or "").strip())
        # `hi_src`：**该翻却没翻**的英文标签。必须排除"本来就该保留原文"的技术记号：
        # 模型/算法名（`SCORAS-MoE`、`PPO`、`(1+λ) EA`）、变量名（`n_req`/`nreg`）、
        # 纯数字与符号。判据：源里至少有 **2 个"小写英文单词"**（≥3 字母且不全大写、
        # 不含下划线与数字）仍原样保留 ⇒ 才算未翻译。
        def _real_words(txt: str) -> int:
            n = 0
            for w in str(txt or "").split():
                if len(w) < 3 or any(ch.isdigit() for ch in w) or "_" in w:
                    continue
                letters = [ch for ch in w if ch.isalpha()]
                if len(letters) < 0.8 * len([ch for ch in w if ch.isalnum()]):
                    continue
                if str(w).isupper():
                    continue                    # 全大写＝缩写（PPO/DRAM/UVM）
                if str(w)[:1].isupper():
                    continue                    # 首字母大写＝专有名词（Ray Tune / Optim / LISA-RISC）
                n += 1
            return n
        # v1.28.0（第五十六轮）：**收紧到"真的该翻"**。旧判据把技术记号也算进 hi_src：
        # 实测 12 条全部是 `pw, pkv`（变量）、`int main()(`（代码）、`\times \alpha`（LaTeX）、
        # `IOL (...) COPY (...)`（指令助记符）、`addr, data`（寄存器）、`tp rank $j$`（LaTeX）——
        # 这些**本来就不该翻译**。新判据在旧判据之上再加三条：
        #   ① 字母占非空字符 ≥85%（排除 `pw, pkv` 这种标点/短记号混杂）；
        #   ② 不含代码/数学符号 `()[]{}\$=<>→←↔|`；
        #   ③ 至少有 2 个"长度 ≥4 且全小写"的词（真正的英文词，而不是 `pkv` 这种缩写）。
        _CODEY = set('()[]{}\\$=<>→←↔|')

        def _prose_words(txt: str) -> int:
            n = 0
            for w in str(txt or "").split():
                if len(w) < 4 or any(ch.isdigit() for ch in w) or "_" in w:
                    continue
                if not w.isalpha() or not w.islower():
                    continue
                n += 1
            return n

        def _prose_like(txt: str) -> bool:
            t = str(txt or "").strip()
            if not t or any(ch in _CODEY for ch in t):
                return False
            ns = [ch for ch in t if not ch.isspace()]
            if not ns:
                return False
            letters = sum(1 for ch in ns if ch.isalpha())
            return letters / len(ns) >= 0.85

        hi_src = sum(1 for t in texts
                     if str(t.get("target") or "").strip() == str(t.get("source") or "").strip()
                     and _real_words(t.get("source") or "") >= 2
                     and not _code_like(t.get("source") or "")
                     and _prose_words(t.get("source") or "") >= 2
                     and _prose_like(t.get("source") or ""))
        # 旧口径照旧统计，**两个数都报**（不许因为换了尺子就把旧数藏起来）
        hi_src_loose = sum(1 for t in texts
                           if str(t.get("target") or "").strip() == str(t.get("source") or "").strip()
                           and _real_words(t.get("source") or "") >= 2
                           and not _code_like(t.get("source") or ""))
        # `garbled`：OCR 乱码行（如 `(.butbboTunututu. <= …`）—— 这种条目既不该翻译也不该展示，
        # 应该标成"识别不可靠"。判据尽量朴素：字母/数字/空格之外的可打印字符占比高、或元音比例异常低。
        def _garbled(txt: str) -> bool:
            t = str(txt or "").strip()
            if len(t) < 6:
                return False
            alnum = sum(1 for ch in t if ch.isalnum() or ch == " ")
            if alnum / len(t) < 0.75:
                return False
            low = t.lower()
            vow = sum(1 for ch in low if ch in "aeiou")
            letters = sum(1 for ch in low if ch.isalpha())
            return letters >= 8 and vow / max(1, letters) < 0.15
        # v1.28.0（第五十六轮）：`garbled` 收紧——旧判据把正常技术标签当乱码：
        # 实测 51 条全是 `NLPStack`、`vLLM-M(2xTP1)`、`BQPhy — 374659 MWh/yr`、`Check C == D1 + D2`
        # 这类**合法标签**（元音比例低/数字多）。新判据：长度 ≥12、≥2 个空格分词、
        # 字母占比 ≥60%、且**字母占比不受数字/符号稀释**（数字 ≥30% 直接不算乱码）。
        # v1.29.0（P12）：**"用词典判乱码"这条路试过，不成立**（此处保留结论，不留死代码）。
        # 设想：真正的乱码是"OCR 读坏的形状"（`Keueqns`、`euegns`），它们是本文不再使用的假词，
        # 拿**同一篇论文的词层**当词典就能精确命中。实测两种都失败：
        #   · 页级词典：图占满整页时正文词太少 → `slower`/`Gains`/`Equal` 全被判"未登录"（5 条全是误报）；
        #   · 篇级词典：仍然失败，因为**图里的字往往是位图**、根本不在 PDF 词层里
        #     （QIEO p6 的柱状图、PipeDRAM 的位图标注都是）——图内标签天然"未登录"，
        #     这个判据与"图内文字"这个场景**结构性冲突**，不是阈值问题。
        # ⇒ 保留原有形态判据（元音比例 + 字符统计），把力气花在"让队列可复核"上：
        #   输出 TSV（doc/page/region/source/target/证据），人工过一遍就能清零。

        def _garbled2(txt: str) -> bool:
            t = str(txt or "").strip()
            if len(t) < 12:
                return False
            toks = t.split()
            if len(toks) < 2:
                return False
            ns = [ch for ch in t if not ch.isspace()]
            digits = sum(1 for ch in ns if ch.isdigit())
            if digits / max(1, len(ns)) >= 0.30:
                return False
            if sum(1 for ch in ns if ch.isalpha()) / max(1, len(ns)) < 0.60:
                return False
            return _garbled(t)

        def _evidence(txt: str) -> dict:
            """给复核人看的**证据**（不是判据）：元音比例、字母/数字/符号占比、最长连续辅音。"""
            t = str(txt or "").strip()
            ns = [ch for ch in t if not ch.isspace()]
            low = t.lower()
            letters = [ch for ch in low if ch.isalpha()]
            vow = sum(1 for ch in letters if ch in "aeiou")
            run = best = 0
            for ch in low:
                if ch.isalpha() and ch not in "aeiou":
                    run += 1
                    best = max(best, run)
                else:
                    run = 0
            return {"vowel_ratio": round(vow / max(1, len(letters)), 3),
                    "alpha_ratio": round(len(letters) / max(1, len(ns)), 3),
                    "digit_ratio": round(sum(1 for ch in ns if ch.isdigit()) / max(1, len(ns)), 3),
                    "max_consonant_run": best}

        # 旧口径的明细（`--tsv-all` 用）：严格口径清零时，复核材料仍然拿得到
        def _garbled3(t: dict) -> tuple[bool, str]:
            """返回 (是否可疑, 原因)。原因固定 `heuristic`（形态判据），留着这个字段是为了
            以后真找到可靠判据时能区分来源、而不是把新旧口径混成一个数。"""
            src = str(t.get("source") or "")
            if not _garbled2(src):
                return False, ""
            # v1.29.0（P12）：**"像乱码的合法内容"要排除**。实测仅剩的 2 条是
            # `2mm, 3mm, gmm, gs, cov` 与 `dg, fdtd, hw`——它们是**基准名列表**（元音比例天然低），
            # 不是乱码。这里复用 `figures.classify_text_kind`（全项目同一套类型判据）：
            # 被判成 `symbol`/`code`/`math` 的条目本来就不该走"乱码复核"。
            try:
                from zjnote.reading.figures import classify_text_kind as _ctk
                if _ctk(src) != "prose":
                    return False, ""
            except Exception:
                pass
            return True, "heuristic"

        _g3 = [_garbled3(t) for t in texts]

        _loose_detail = [{"source": str(t.get("source") or "")[:160],
                          "target": str(t.get("target") or "")[:160],
                          "snap": str(t.get("snap") or ""),
                          # strict 必须与**最终判定**同源（不是 `_garbled2`）：`_garbled3` 还会用
                          # `classify_text_kind` 把"形状像乱码的合法内容"（基准名列表）排除掉。
                          # 第一版写成 `_garbled2` 时，TSV 里两条基准名列表被标成 strict=1，
                          # 与汇总里的 `garbled: 0` 自相矛盾（复核时会误以为还有真乱码）。
                          "strict": 1 if _garbled3(t)[0] else 0,
                          **_evidence(str(t.get("source") or ""))}
                         for t in texts if _garbled(t.get("source") or "")]


        garbled = sum(1 for ok3, _r3 in _g3 if ok3)
        garbled_loose = sum(1 for t in texts if _garbled(t.get("source") or ""))
        # `drift`：**同一区域内同一个 source 出现了不同 target**（术语漂移/重译不一致）。
        _by_src: dict[str, set] = {}
        for t in texts:
            _s = str(t.get("source") or "").strip()
            _g = str(t.get("target") or "").strip()
            if _s and _g:
                _by_src.setdefault(_s, set()).add(_g)
        drift = sum(1 for _s, _g in _by_src.items() if len(_g) > 1)
        _rw = None
        try:
            _rw = float((r or {}).get("x1")) - float((r or {}).get("x0"))
        except Exception:
            _rw = None
        prose = [str(t.get("source"))[:70] for t in texts
                 if _is_prose(t.get("source") or "", t.get("box"), _rw)
                 and not _code_like(t.get("source") or "")]
        tgts = [str(t.get("target") or "").strip() for t in texts if str(t.get("target") or "").strip()]
        dup = len(tgts) - len(set(tgts))
        out["regions"].append({
            "region_id": reg.get("region_id"), "iou": round(best_iou, 3), "card": best_idx,
            "texts": len(texts), "cover": round(cover, 3), "empty": empty,
            "hi_src_items": [{"s": str(t.get("source") or "")[:80], "t": str(t.get("target") or "")[:80]}
                             for t in texts
                             if str(t.get("target") or "").strip() == str(t.get("source") or "").strip()
                             and _real_words(t.get("source") or "") >= 2
                             and not _code_like(t.get("source") or "")][:5],
            "garbled_items": [str(t.get("source") or "")[:80] for t in texts
                              if _garbled2(t.get("source") or "")][:5],
            "garbled_detail": [{"source": str(t.get("source") or "")[:160],
                                "target": str(t.get("target") or "")[:160],
                                "reason": r3,
                                "snap": str(t.get("snap") or ""),
                                "low_confidence": bool(t.get("low_confidence")),
                                **_evidence(str(t.get("source") or ""))}
                               for t, (ok3, r3) in zip(texts, _g3) if ok3],
            "same": same, "hi_src": hi_src, "hi_src_loose": hi_src_loose,
            "garbled_loose_detail": _loose_detail,
            "drift": drift, "garbled": garbled, "garbled_loose": garbled_loose,
            "prose_n": len(prose), "prose": prose[:4],
            "dup": dup, "untranslated_flag": reg.get("untranslated"),
            "error": str(reg.get("error") or ""),
        })
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--docs", default="", help="逗号分隔；空=内置 30 篇")
    ap.add_argument("--pages", default="", help="只跑这些页（需配合单个 --docs）")
    ap.add_argument("--sample", type=int, default=0, help="30 篇之外再抽 N 页")
    ap.add_argument("--seed", type=int, default=20261110)
    ap.add_argument("--out", default="data/qa/reader30/fig_trans_quality.json")
    ap.add_argument("--quiet", action="store_true")
    # v1.29.0（P12）：**复核清单落盘**。`garbled` 是"复核队列"不是缺陷数，光给个数字没法干活；
    # 落成 TSV 之后人工过一遍就能清零（每行带证据：元音比例/数字占比/最长连续辅音/来源）。
    ap.add_argument("--tsv", default="", help="把**严格口径**的乱码清单写到这个 TSV")
    ap.add_argument("--tsv-all", default="",
                    help="把**旧口径（garbled_loose）**也一并写进 TSV，带 strict 标记——"
                         "严格口径清零时仍能拿到复核材料")
    a = ap.parse_args()
    docs = [x.strip() for x in a.docs.split(",") if x.strip()] if a.docs else list(DOCS30)
    todo: list[tuple[str, int]] = []
    if a.pages and len(docs) == 1:
        for pg in [int(x) for x in a.pages.split(",") if x.strip().isdigit()]:
            todo.append((docs[0], pg))
    else:
        for d in docs:
            safe = d.replace("/", "__")
            for f in sorted((ROOT / "data" / "figures" / safe).glob("p*.zh.json")):
                stem = f.name[1:].split(".")[0]
                if stem.isdigit():
                    todo.append((d, int(stem)))
    if a.sample:
        rnd = random.Random(a.seed)
        all_docs = sorted({x.parent.name for x in (ROOT / "data" / "figures").glob("*/p*.zh.json")})
        all_docs = [x for x in all_docs if x.replace("__", "/") not in set(docs)]
        rnd.shuffle(all_docs)
        cand: list[tuple[str, int]] = []
        for safe in all_docs[:30]:
            doc = safe.replace("__", "/")
            for f in sorted((ROOT / "data" / "figures" / safe).glob("p*.zh.json")):
                stem = f.name[1:].split(".")[0]
                if stem.isdigit():
                    cand.append((doc, int(stem)))
        rnd.shuffle(cand)
        todo += cand[: a.sample]
    todo = sorted(set(todo))
    s = load_settings()
    print(f"[fig_trans_quality] {len(todo)} 页", flush=True)
    rows = []
    for i, (doc, pg) in enumerate(todo, 1):
        try:
            rows.append(region_report(s, doc, pg))
        except Exception as e:                    # noqa: BLE001
            rows.append({"doc": doc, "page": pg, "error": f"{type(e).__name__}: {e}"})
        if not a.quiet and i % 50 == 0:
            print(f"  [{i}/{len(todo)}]", flush=True)
    ok = [r for r in rows if "error" not in r and r.get("sidecar")]
    regs = [g for r in ok for g in r["regions"]]
    fresh_bad = [g for g in regs if (g["iou"] or 0) < 0.95]
    summary = {
        "pages": len(ok), "pages_with_sidecar": len(ok), "pages_without_sidecar": len(rows) - len(ok),
        "regions": len(regs),
        "fresh": len(regs) - len(fresh_bad), "stale": len(fresh_bad),
        "fresh_rate": round(1 - len(fresh_bad) / max(1, len(regs)), 3),
        "texts": sum(g["texts"] for g in regs),
        "cover": round(sum(g["cover"] * g["texts"] for g in regs)
                       / max(1, sum(g["texts"] for g in regs)), 3),
        "empty": sum(g["empty"] for g in regs),
        "hi_src": sum(g["hi_src"] for g in regs),
        "hi_src_loose": sum(g.get("hi_src_loose") or 0 for g in regs),
        "garbled_loose": sum(g.get("garbled_loose") or 0 for g in regs),
        "garbled": sum(g["garbled"] for g in regs),
        "drift": sum(g["drift"] for g in regs),
        "prose": sum(g["prose_n"] for g in regs),
        "dup": sum(g["dup"] for g in regs),
        "regions_with_error": sum(1 for g in regs if g["error"]),
    }
    if a.tsv or a.tsv_all:
        _tp = Path(a.tsv or a.tsv_all)
        _tp = _tp if _tp.is_absolute() else ROOT / _tp
        _tp.parent.mkdir(parents=True, exist_ok=True)
        _rows = ["doc\tpage\tregion\tstrict\tsnap\tvowel\talpha\tdigit\tcons_run\tsource\ttarget"]
        for r in rows:
            for g in r.get("regions") or []:
                # 严格口径 → `--tsv`；旧口径（含被 kind 排除的）→ `--tsv-all`
                cand = (list(g.get("garbled_detail") or []) if a.tsv
                        else list(g.get("garbled_loose_detail") or []))
                for it in cand:
                    _rows.append("\t".join(str(x).replace("\t", " ").replace("\n", " ") for x in (
                        r["doc"], r["page"], g.get("region_id"), it.get("strict", 1),
                        it.get("snap"),
                        it.get("vowel_ratio"), it.get("alpha_ratio"), it.get("digit_ratio"),
                        it.get("max_consonant_run"), it.get("source"), it.get("target"))))
        _tp.write_text("\n".join(_rows) + "\n", encoding="utf-8")
        print(f"[tsv] {_tp}  {len(_rows) - 1} 行", flush=True)
    if a.tsv:
        tp = Path(a.tsv) if Path(a.tsv).is_absolute() else ROOT / a.tsv
        tp.parent.mkdir(parents=True, exist_ok=True)
        lines = ["doc\tpage\tregion\tsnap\tlow_conf\tvowel\talpha\tdigit\tcons_run\tsource\ttarget"]
        for r in rows:
            for g in r.get("regions") or []:
                for it in (g.get("garbled_detail") or []):
                    lines.append("\t".join(str(x).replace("\t", " ").replace("\n", " ") for x in (
                        r["doc"], r["page"], g.get("region_id"), it.get("snap"),
                        int(bool(it.get("low_confidence"))), it.get("vowel_ratio"),
                        it.get("alpha_ratio"), it.get("digit_ratio"),
                        it.get("max_consonant_run"), it.get("source"), it.get("target"))))
        tp.write_text("\n".join(lines) + "\n", encoding="utf-8")
        print(f"[tsv] {tp}  {len(lines) - 1} 行", flush=True)
    out = Path(a.out) if Path(a.out).is_absolute() else ROOT / a.out
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"summary": summary, "rows": rows}, ensure_ascii=False, indent=1),
                   encoding="utf-8")
    print("[summary]", json.dumps(summary, ensure_ascii=False))
    worst = sorted(fresh_bad, key=lambda g: g["iou"])[:10]
    print("[最不 fresh 的 10 个区域]", [(g["region_id"], g["iou"]) for g in worst])
    print("[out]", out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
