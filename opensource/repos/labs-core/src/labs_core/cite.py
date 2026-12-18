"""引用渲染：GB/T 7714 · BibTeX · IEEE（从 v0.1 的 cite.py 提炼，逻辑等价）。

书目唯一真源是 papers/<d>/<id>/meta.json（由 fetch_meta/修复脚本维护），
本模块只读不写，因此引用格式永远跟着元数据走。

v1.48.0（B2-05）：引用形态按 `doc_type` 分支（见 `_doc_type()`）。`paper` 走历史
分支（`_pub_type()` 决定 journal/booktitle/eprint），thesis/book/report/slides/unknown
各自出合法 BibTeX 条目；**任何类型都不许再用 `arXiv preprint` 兜底串**（旧实现对
无 venue 的条目硬写 `journal = {arXiv preprint}`，把学位论文/专著/报告伪装成预印本）。
"""
from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path

from labs_core.config import Settings
from labs_core import files as F

_CACHE: dict[str, dict] = {}
# r48 P1-2a（C1/C9）：无界 doc_id 键缓存加上限（v1.39.0 立的"缓存必须有上限"纪律，E87）。
# 每条 meta ~1 KB，256 条 ≈ 256 KB；满额整表清空（与 figtruth._ROWS_CACHE 同款，
# 引用渲染的局部性极强，清空代价只是"下一篇多读一次 meta.json"）。
_CACHE_MAX = 256


# F-19：本模块的**模块级缓存**就地登记（谁写缓存谁声明），
# `core.meminfo` 按固定顺序把它们拼成报告用的 REGISTRY。
CACHES: list[tuple[str, str, str]] = [
    ("zjnote.core.cite", "_CACHE", "引用 meta 缓存（有界 256）"),
]


def _meta_of(settings: Settings, doc_id: str) -> dict:
    if doc_id in _CACHE:
        return _CACHE[doc_id]
    domain, pid = F.split_doc_id(doc_id)
    meta = F.load_json(F.paper_dir(settings, domain, pid) / "meta.json", {}) or {}
    meta.setdefault("id", pid)
    meta.setdefault("domain", domain)
    if len(_CACHE) >= _CACHE_MAX and doc_id not in _CACHE:
        _CACHE.clear()
    _CACHE[doc_id] = meta
    return meta


def split_name(name: str) -> tuple[str, str]:
    """'Bin Lin' → ('Lin', 'Bin')；'Geraldo F. Oliveira' → ('Oliveira', 'Geraldo F.')；中文名原样当 family。

    v1.33.0（第 32 轮·C）**契约变更**：第二项从"无点首字母串"（`GF`）改成**完整的名部分**
    （`Geraldo F.`）。旧契约把中间名首字母丢了（`Gerardo F. Oliveira` → `GF. Oliveira`），
    IEEE 要求 `G. F. Oliveira`；GB/T 要求 `Oliveira GF`。两种写法都由 `_initials()` 从这里派生，
    名字本身不再被"预压缩"。
    """
    name = (name or "").strip()
    if not name:
        return "", ""
    if re.search(r"[\u4e00-\u9fff]", name):
        return name, ""
    if "," in name:                              # `Oliveira, Geraldo F.` 已是"姓, 名"写法
        fam, _rest = name.split(",", 1)
        return fam.strip(), _rest.strip()
    parts = name.replace(".", ". ").split()
    if len(parts) == 1:
        return parts[0], ""
    return parts[-1], " ".join(parts[:-1])


def _initials(given: str, *, dotted: bool = True) -> str:
    """`Geraldo F.` → `G. F.`（dotted=False → `GF`）。"""
    toks = [t for t in re.split(r"[\s.\-]+", given or "") if t]
    if not toks:
        return ""
    return (" ".join(f"{t[0]}." for t in toks) if dotted else "".join(t[0] for t in toks))


AUTHORS_MISSING = "[作者缺失]"

# v1.35.0（第 34 轮·P0）：**作者数据清洗**。
# 实测病灶（全库 1448 篇）：102 篇把整页作者行粘成**一条**字符串（`JasonWuShir-KangScottJin…`，
# 最长 824 字符）、66 篇为空、10 篇混进机构名。旧实现两种都照单全收：
#   · 粘连串 → IEEE 输出 `N. W. L. P. W. Ummenhofer`（首字母汤）、GB/T 输出整串；
#   · 空作者 → 静默省略作者段，用户看到的就是"引用没有作者栏"。
# 这里按**保守**原则处理——宁可显式报缺，也不猜/不拼：
#   · 机构/版式词（`Amazon Web Services`、`University`、`Leading Contributors`…）→ 整条丢弃；
#   · 单条 >50 字符或 ≥3 个小写→大写边界 → 判为"多人名粘连"，整条丢弃（拆分等于猜名字）；
#   · 清洗后一条不剩 → 输出 `[作者缺失]`（显式、可计数、可被 W81 门禁统计）。
_ORG_WORDS_RE = re.compile(
    r"universit|institut|laborator|\bcollege\b|\bdepartment\b|\bacademy\b|"
    r"\binc\b|\bltd\b|\bgmbh\b|\bcorp|research\s+(?:lab|group|center)|"
    r"amazon|google|microsoft|meta\s+ai|nvidia|alibaba|tencent|huawei|deepseek-ai|"
    r"contributors?|anonymous|unknown|et\s+al",
    re.I)
# v1.44.16：中文机构署名（`中国计算机学会`、`阿里云智能集团 网络研发`）走机构桶。
# 旧规则只认英文机构词，中文机构只能落进"人名桶"，又被 1–4 字的 CJK token 上限挡掉
# ⇒ 被当成"作者缺失"。注意只认**机构词**，中文句子（"本文提出…"）仍被拒。
_CJK_ORG_RE = re.compile(
    r"集团|公司|学会|协会|研究院|研究所|实验室|大学|学院|中心|研发|委员会|基金会|科技|通信")
# 版式占位（不是作者，任何情况都丢）
_PSEUDO_AUTHOR_RE = re.compile(r"anonymous|unknown|\bet\s+al\b|^\W*$", re.I)
# 姓名里允许出现的小写词（`van der Waals`、`da Silva`、`bin Laden`、`de la Cruz`…）
_NAME_PARTICLES = frozenset({
    "de", "del", "della", "der", "den", "van", "von", "vander", "da", "das", "di", "du",
    "la", "le", "los", "las", "bin", "ibn", "al", "el", "y", "dos", "das", "ter", "ten",
    "af", "av", "zu", "zum", "zur", "op", "st", "st.", "jr", "jr.", "sr", "sr.", "ii", "iii",
})
# 姓名 token：大写开头（含重音大写）、或以 CJK 开头；允许 `A.`、`O'Mahony`、`Holguín-Lerma`
_NAME_TOKEN_RE = re.compile(r"^(?:[A-ZÀ-ÖØ-ÞĀ-ſ][A-Za-zÀ-ÖØ-öø-ſ'’\-\.]*|[\u4e00-\u9fff]{1,4})$")


def _plausible_name(n: str) -> bool:
    """`n` 看起来像不像**一个人名**（v1.35.0·A1）。

    必须挡住的实测反例：某篇的 `authors` 里存的是**摘要正文**（40 条英文句子，
    `for managing computational costs when scaling up model parameters.However…`）；
    还要挡住「半粘连」（`Tianyu ChenHaoyi Zhou` = 两个人名粘一起，只切出 1 个边界）。
    但**不能误杀**：`Jorge A. Holguín-Lerma`、`S. J. Ben Yoo`、`McDonald`、`O'Mahony`
    这些带缩写点/驼峰前缀的真名必须保留 —— 所以逐个 token 判，而不是整句判。
    """
    toks = " ".join((n or "").split()).split()
    if not 1 <= len(toks) <= 6:
        return False
    for t in toks:
        core = t[:-1] if (t.endswith(".") and t.count(".") == 1) else t   # `A.` / `Jr.`
        if "." in core:                          # `parameters.However`（句读粘连）
            return False
        if re.search(r"[,;:。；\[\]]", core):
            return False
        # v1.44.16：**括号里的英文名/昵称是合法署名**（`Li (Grace) Zhang`、`Tianshu (Gavin) Wu`
        # 这类中国大陆/港台作者的常见写法）。旧规则把所有括号一律判"不像人名"，
        # 结果 `optics.transmission/th1c.2` 这种作者表完全正确的文献被当成"作者缺失"，
        # W81-d 会要求给它挂 `meta_incomplete`——那是**把真数据标成缺失**，比不标更糟。
        if re.fullmatch(r"\([A-Za-z][A-Za-z .\'\-]{0,18}\)", core):
            continue
        if core.lower() in _NAME_PARTICLES:
            continue
        if not _NAME_TOKEN_RE.match(core):
            return False
        # 小写→大写边界只有 `Mc/Mac/D'` 这类前缀位置（≤2）是合法的；
        # 更靠后的边界说明这是「两个人名粘在一起」（`Chen|Haoyi` 在 index 5）
        for m in re.finditer(r"[a-z][A-Z]", core):
            if m.start() > 2:
                return False
    lower = {t.lower().strip(".,") for t in toks}
    # 单字母 token 是首字母缩写（`A.`、`J. R. R.`），不能按功能词 `a` 处理
    return not ({w for w in lower if len(w) > 1} & _FUNCTION_WORDS)


_FUNCTION_WORDS = frozenset({
    "the", "of", "and", "for", "with", "that", "this", "these", "those", "we", "our",
    "in", "on", "at", "by", "to", "from", "as", "is", "are", "was", "were", "be", "been",
    "which", "while", "when", "where", "how", "why", "not", "but", "or", "an", "a",
    "their", "its", "it", "they", "them", "can", "may", "show", "shows", "using", "based",
})
_SUPERSCRIPTS_RE = re.compile(r"[∗*†‡§¶#\d]+$")


def _clean_authors(names) -> list[str]:
    """把 `meta["authors"]` 洗成**可渲染的人名列表**（清洗失败返回 `[]`，绝不猜）。

    v1.35.0（P0·A1）：机构词不是无条件丢弃 —— 有些文献**本来就由机构署名**
    （`DeepSeek-V3 Technical Report` 的作者就是 `DeepSeek-AI`）。所以先分两桶：
    有真名时丢机构桶；真名一条都没有、机构桶里有内容时才保留首个机构名。
    `Anonymous / Unknown` 永远丢弃（那是版式占位，不是作者）。
    """
    if isinstance(names, str):
        names = re.split(r"[;；]", names)
    people: list[str] = []
    orgs: list[str] = []
    for raw in (names or []):
        n = _SUPERSCRIPTS_RE.sub("", " ".join(str(raw).split())).strip(" ,.;")
        if not n:
            continue
        if _PSEUDO_AUTHOR_RE.search(n):    # Anonymous / Unknown / et al
            continue
        if len(n) > 50:                    # 多人名粘连成一条（PaLM：824 字符）
            continue
        if len(re.findall(r"[a-z][A-Z]", n)) >= 3:   # `JasonWuShir-KangScottJin` 型
            continue
        if len(n.split()) > 6:             # 人名不会超过 6 个词（含 von/de/van 等前缀）
            continue
        if not re.search(r"[A-Za-z\u4e00-\u9fff]", n):
            continue
        # 机构桶走**较轻**的判据：`DeepSeek-AI`、`OpenAI` 这类本身就是合法署名（驼峰边界
        # 属于品牌写法），但它同样要挡粘连串与句读。人名桶才要求严格的人名形态。
        if _ORG_WORDS_RE.search(n) or _CJK_ORG_RE.search(n):
            if not re.search(r"[.;:。；]", n):
                orgs.append(n)
            continue
        if not _plausible_name(n):         # 摘要正文 / 版式行 / `Editor: …`（A5 实测反例）
            continue
        people.append(n)
    if people:
        return people
    return orgs[:1]


def _authors(meta: dict, style: str) -> str:
    names = _clean_authors(meta.get("authors") or [])
    if not names:
        return AUTHORS_MISSING
    out = []
    for n in names[:20]:
        fam, giv = split_name(str(n))
        if style == "gbt7714":
            # GB/T 7714：`Oliveira GF`（姓 + 无点首字母），最多 3 位
            ini = _initials(giv, dotted=False)
            out.append(f"{fam} {ini}".strip() if ini else fam)
        elif style == "ieee":
            # IEEE：`G. F. Oliveira`（有点首字母 + 姓）
            ini = _initials(giv, dotted=True)
            out.append(f"{ini} {fam}".strip() if ini else fam)
        elif style in ("acl", "bibtex"):
            out.append(f"{fam}, {giv}" if giv else fam)
        else:
            out.append(f"{fam}, {giv}" if giv else fam)
    if style == "ieee":
        if len(out) > 6:
            return out[0] + " et al."
        if len(out) == 1:
            return out[0]
        # IEEE：两位作者写 `A and B`（**没有**牛津逗号）；三位及以上才是 `A, B, and C`
        # v1.33.0 修：旧写法对两位作者输出 `M. Ewais, and P. Chow`（多一个逗号，不规范）
        if len(out) == 2:
            return f"{out[0]} and {out[1]}"
        return ", ".join(out[:-1]) + ", and " + out[-1]
    if style == "acl":
        # ACL Anthology：`Last, First and Last2, First2` 全列（超过 6 位才 et al.）
        return " and ".join(out) if len(out) <= 6 else ", ".join(out[:3]) + ", et al."
    if style == "gbt7714":
        # v1.33.0：**中文条目才用「等」**；英文条目用 `et al.`（否则就是用户抱怨的"等 + 英文作者"混排）
        cjk = any(re.search(r"[\u4e00-\u9fff]", x) for x in out)
        return ", ".join(out[:3]) + ((", 等" if cjk else ", et al.") if len(out) > 3 else "")
    return ", ".join(out[:3]) + (" et al." if len(out) > 3 else "")


_PREPRINT_VENUE_RE = re.compile(r"^(?:arxiv|biorxiv|medrxiv|ssrn|preprint|research\s+square)\b", re.I)
_CONF_VENUE_RE = re.compile(
    r"conference|proceedings|symposium|workshop|congress|summit|"
    r"\b(?:ofc|ecoc|cleo|cvpr|iccv|iclr|icml|neurips|nips|aaai|ijcai|isca|micro|hpca|asplos|"
    r"osdi|sosp|nsdi|sigcomm|eurosys|atc|fast|vldb|sigmod|kdd|mlsys|iccad|dac|icpads|icpp|"
    r"ppopp|hotos|hotnets|socc|podc|iccd|date|fpga|fccm|isca)\b",
    re.I)


def _pub_type(meta: dict) -> str:
    """出版物类型：**先看正式发表证据，再看 arXiv**。

    v1.19.0 修（这是用户第 ④ 条要求的最后一环）：旧实现是
    `if "arxiv" in venue or meta.get("arxiv") and not meta.get("doi")` ——
    只要 meta 里有 arXiv 号且没有 DOI，就一律判成 `preprint`，**哪怕 venue 已经升级成
    "ICLR 2023"/"ISCA 2026"**。结果就是"库里 venue 已经是会议，引用里还是
    `[EB/OL]. arXiv:2210.17323`"——正是用户抱怨的那种漏网。现在反过来：
    有 `published.status == "published"` 或 venue 不是预印本平台 → 按会议/期刊出引用。
    """
    t = (meta.get("pub_type") or "").lower()
    if t and t != "preprint":
        return t
    venue = (meta.get("venue") or "").strip()
    pub = meta.get("published") or {}
    if str(pub.get("status")) == "published":
        k = str(pub.get("kind") or "").lower()
        if k in ("article", "inproceedings"):
            return k
        v = str(pub.get("venue") or venue)
        return "inproceedings" if _CONF_VENUE_RE.search(v) else "article"
    if venue and not _PREPRINT_VENUE_RE.match(venue) and "arxiv" not in venue.lower():
        return "inproceedings" if _CONF_VENUE_RE.search(venue) else "article"
    if t == "preprint":
        return "preprint"
    if _PREPRINT_VENUE_RE.match(venue) or "arxiv" in venue.lower():
        return "preprint"
    return "preprint" if meta.get("arxiv") and not meta.get("doi") else "article"


# ---------------------------------------------------------------------------
# v1.48.0（B2-05）：文档类型 → 引用形态
# ---------------------------------------------------------------------------
# 类型真源顺序：`meta.json["doc_type"]`（B2-01 入库写）→ `documents.doc_type`（DB 兜底，
# **只读**查询）→ 缺失按 `paper` 处理。最后一条是硬口径：存量 1466 篇的 `doc_type`
# 全为 NULL（B2-01 明确"不回填"），若把"缺失"当 `unknown`，全库引用形态会一夜之间
# 从 `@article/@misc` 变成 `@misc`——那是误伤而不是修复。
DOC_TYPES = ("paper", "thesis", "book", "report", "slides", "unknown")
_DOC_TYPES = frozenset(DOC_TYPES)
# 出处缺失时的**显式**标记：与 `AUTHORS_MISSING` 同一原则——宁可在输出里写明缺失，
# 也不许编一个假出处。旧实现把无 venue 条目一律写成 `arXiv preprint`（B2-05 禁止）。
VENUE_MISSING = "[出处缺失]"
# DB 兜底结果的缓存键：结果**就地挂进 `_CACHE` 的 meta 条目**（复用已登记的有界缓存，
# 不新增 `CACHES` 表项——meminfo 登记表有逐条比对的门禁与快照，凭空多一行就是漂移）。
_DT_DB_KEY = "_doc_type_db"
# 学位论文/专著/报告/幻灯片各自的"出处字段"候选（按优先级取第一个非空，缺失不编）。
_SOURCE_KEYS: dict[str, tuple[str, ...]] = {
    "thesis": ("school", "university", "institution", "publisher"),
    "book": ("publisher",),
    "report": ("institution", "organization", "publisher", "school"),
    "slides": ("venue",),
    "unknown": ("venue",),
    "paper": ("venue",),
}
# 硕/博判定词表（只认**明确的学位词**；判不出按 Zotero 惯例出 `@phdthesis`）。
_THESIS_MASTER_RE = re.compile(r"硕士|专业学位|master|m\.?\s*s\.?c|msc|meng\b", re.I)


def _db_doc_type(settings: Settings, doc_id: str) -> str:
    """`documents.doc_type` 兜底（**只读**，任何异常都退化成空串 = 按 paper 处理）。

    只读口径：`mode=ro`；库文件不存在直接返回（绝不 create 一个空库）；超时 2 s
    （引用渲染可能在请求线程里跑，不许被别的写事务拖住 30 s）。
    """
    try:
        db_path = Path(settings.db_path)
    except Exception:                                            # noqa: BLE001
        return ""
    if not db_path.is_file():
        return ""
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=2.0)
        try:
            row = conn.execute("SELECT doc_type FROM documents WHERE doc_id=?",
                               (doc_id,)).fetchone()
        finally:
            conn.close()
    except (sqlite3.Error, OSError):
        return ""
    return str(row[0] or "").strip().lower() if row else ""


def _doc_type(settings: Settings, doc_id: str, meta: dict) -> str:
    """本篇的文档类型：meta 优先 → DB 兜底 → 缺失=paper。"""
    dt = str(meta.get("doc_type") or "").strip().lower()
    if dt in _DOC_TYPES:
        return dt
    cached = meta.get(_DT_DB_KEY)
    if cached in _DOC_TYPES:
        return cached
    dt = _db_doc_type(settings, doc_id) if doc_id else ""
    dt = dt if dt in _DOC_TYPES else "paper"
    meta[_DT_DB_KEY] = dt          # 只进内存缓存，**不落盘**（meta.json 本模块只读）
    return dt


def _source_of(meta: dict, doc_type: str) -> str:
    """类型对应的"出处"字符串（学位论文=学校／专著=出版社／报告=机构／其余=venue）。"""
    for k in _SOURCE_KEYS.get(doc_type, ("venue",)):
        v = str(meta.get(k) or "").strip()
        if v:
            return v
    return ""


def _thesis_kind(meta: dict) -> tuple[str, str]:
    """学位论文 → `(BibTeX 条目名, 学位名)`。

    条目名只按**已有证据**选：出现"硕士/master/MSc" ⇒ `@mastersthesis`；其余
    （含一条学位词都没有）⇒ `@phdthesis`（BibTeX 没有"通用 thesis"条目，Zotero
    等主流导出器对非硕士 thesis 同样落 `@phdthesis`）。学位名只在 meta 里**确实有**
    时才返回（缺失就不写 `type` 字段，绝不拿条目名反推学位）。
    """
    raw = " ".join(str(meta.get(k) or "") for k in ("degree", "thesis_type", "type_degree"))
    probe = raw.strip() or str(meta.get("title") or "")
    entry = "mastersthesis" if _THESIS_MASTER_RE.search(probe) else "phdthesis"
    return entry, raw.strip()


_BIB_ESCAPE_RE = re.compile(r"(?<!\\)([&%#$_])")


def _bib_escape(value) -> str:
    """BibTeX 字段值转义：LaTeX 特殊字符 + 空白折叠。

    只作用于**新增的类型分支**；`paper` 分支的输出字节保持历史口径不变（G-GOLDEN）。
    中文/其它 UTF-8 字符原样保留（xelatex/biblatex 可直接编译），不做 ASCII 化。
    `(?<!\\)` 保证已经转义过的 `\\&` 不会被二次转义。
    """
    return _BIB_ESCAPE_RE.sub(r"\\\1", " ".join(str(value or "").split()))


def _render_bibtex_typed(meta: dict, doc_type: str, key: str, title: str, year: str,
                         doi: str, arxiv: str) -> str:
    """非论文类型的合法 BibTeX 条目（B2-05）。

    原则：**只写 meta 里真实存在的字段**——缺 school/publisher/institution/number
    就不写，绝不伪造；也不需要"兜底出版物"（缺就是缺，见 `VENUE_MISSING` 的用途）。
    """
    author = _bib_authors(meta)
    fields: list[tuple[str, str]] = []
    if doc_type == "thesis":
        entry, degree = _thesis_kind(meta)
        fields = [("author", author), ("title", _bib_escape(title)),
                  ("school", _bib_escape(_source_of(meta, "thesis"))),
                  ("type", _bib_escape(degree)), ("year", year)]
    elif doc_type == "book":
        entry = "book"
        fields = [("author", author), ("title", _bib_escape(title)),
                  ("publisher", _bib_escape(_source_of(meta, "book"))), ("year", year)]
        if meta.get("isbn"):
            fields.append(("isbn", _bib_escape(meta["isbn"])))
    elif doc_type == "report":
        entry = "techreport"
        number = str(meta.get("number") or meta.get("report_number") or "").strip()
        fields = [("author", author), ("title", _bib_escape(title)),
                  ("institution", _bib_escape(_source_of(meta, "report"))),
                  ("number", _bib_escape(number)), ("year", year)]
    else:                                   # slides / unknown → @misc
        entry = "misc"
        fields = [("author", author), ("title", _bib_escape(title)),
                  ("howpublished", _bib_escape(_source_of(meta, doc_type))),
                  ("year", year)]
        if arxiv:                           # 有 arXiv 号就写，没有就不写（不写 "arXiv preprint"）
            fields.append(("eprint", arxiv))
            fields.append(("archivePrefix", "arXiv"))
    if doi:
        fields.append(("doi", doi))
    body = ",\n".join(f"  {k} = {{{v}}}" for k, v in fields if v)
    return f"@{entry}{{{key},\n{body}\n}}"


# GB/T 7714-2015 文献类型标识：学位论文[D] 专著[M] 报告[R]，其余（slides/unknown）[Z]
_GBT_DOC_TYPE_MARK = {"thesis": "[D]", "book": "[M]", "report": "[R]",
                      "slides": "[Z]", "unknown": "[Z]"}

STYLES = ("auto", "gbt7714", "ieee", "acl", "bibtex", "plain")


def _is_cjk_record(meta: dict) -> bool:
    txt = (meta.get("title") or "") + " " + " ".join(str(x) for x in (meta.get("authors") or []) if x)
    return bool(re.search(r"[\u4e00-\u9fff]", txt))


def render_one(settings: Settings, doc_id: str, style: str = "gbt7714") -> str:
    meta = _meta_of(settings, doc_id)
    if style == "auto":
        # 用户决策（2026-11-14）：中文条目 → GB/T 7714；英文条目 → IEEE（两边都"直接可用"）
        style = "gbt7714" if _is_cjk_record(meta) else "ieee"
    title = (meta.get("title") or "").strip().rstrip(".")
    year = str(meta.get("year") or "").strip()
    venue = (meta.get("venue") or "").strip()
    doi = (meta.get("doi") or "").strip()
    arxiv = (meta.get("arxiv") or "").strip()
    arxiv = re.sub(r"^(?:10\.48550/arXiv\.|arXiv:|https?://arxiv\.org/abs/)", "", arxiv,
                   flags=re.I)
    authors = _authors(meta, style)
    pt = _pub_type(meta)
    dt = _doc_type(settings, doc_id, meta)

    if style == "plain":
        # 纯文本（粘进邮件/笔记/聊天都行）：标题 · 作者 · 出处 · DOI/arXiv
        bits = [title]
        _au = _clean_authors(meta.get("authors") or [])
        if _au:
            bits.append(", ".join(_au[:6]) + (" 等" if len(_au) > 6 else ""))
        else:
            bits.append(AUTHORS_MISSING)   # v1.35.0：缺作者要**显式**，不许静默省略
        _src = venue if dt == "paper" else _source_of(meta, dt)
        if _src:
            bits.append(_src)
        if year:
            bits.append(year)
        if doi:
            bits.append(f"doi:{doi}")
        elif arxiv:
            bits.append(f"arXiv:{arxiv}")
        return " · ".join(b for b in bits if b)

    if style == "bibtex":
        key = _safe_bibkey(meta, meta.get("bibkey") or meta.get("id") or "ref")
        if dt != "paper":
            # B2-05：非论文类型走各自的合法条目（thesis→@mastersthesis/@phdthesis、
            # book→@book、report→@techreport、slides/unknown→@misc），不用论文形态冒充。
            return _render_bibtex_typed(meta, dt, key, title, year, doi, arxiv)
        if pt == "inproceedings":
            entry, booktitle = "inproceedings", venue or "Proceedings"
            fields = [("author", _bib_authors(meta)), ("title", title),
                      ("booktitle", booktitle), ("year", year)]
            if meta.get("pages"):
                fields.append(("pages", str(meta["pages"])))
            if meta.get("publisher"):
                fields.append(("publisher", str(meta["publisher"])))
        elif pt == "preprint":
            entry = "misc"
            fields = [("author", _bib_authors(meta)), ("title", title), ("year", year)]
            if arxiv:
                fields.append(("eprint", arxiv))
                fields.append(("archivePrefix", "arXiv"))
            fields.append(("howpublished", venue or "arXiv preprint"))
        elif venue:
            entry = "article"
            fields = [("author", _bib_authors(meta)), ("title", title),
                      ("journal", venue), ("year", year)]
            for k in ("volume", "number", "pages", "publisher"):
                if meta.get(k):
                    fields.append((k if k != "number" else "number", str(meta[k])))
            if doi:
                fields.append(("doi", doi))
        else:
            # B2-05：无 venue 且无 arXiv 的论文，旧实现写死 `journal = {arXiv preprint}`
            # ——期刊名是编的（等于把文章伪装成预印本）。这里退成 `@misc`，只写真实字段。
            entry = "misc"
            fields = [("author", _bib_authors(meta)), ("title", title), ("year", year)]
            for k in ("volume", "number", "pages", "publisher"):
                if meta.get(k):
                    fields.append((k if k != "number" else "number", str(meta[k])))
            if doi:
                fields.append(("doi", doi))
        body = ",\n".join(f"  {k} = {{{v}}}" for k, v in fields if v)
        return f"@{entry}{{{key},\n{body}\n}}"

    if style == "ieee":
        # IEEE：`A. Author, B. Author, "Title," in Proc. X, vol. 1, no. 2, pp. 1–10, 2024, doi: …`
        # ⚠️ 引号内的逗号是 IEEE 规范的一部分，引号外**不再**补逗号（v1.33.0 修）
        head = (authors + ", " if authors else "") + f'"{title},"'
        tail_bits = []
        if dt != "paper":
            # B2-05：非论文类型写出处（学校/出版社/机构），缺就显式 `[出处缺失]`
            tail_bits.append(_source_of(meta, dt) or VENUE_MISSING)
            if dt == "thesis":
                _degree = _thesis_kind(meta)[1]
                if _degree:
                    tail_bits.append(_degree)
        elif pt == "inproceedings":
            tail_bits.append(f"in {venue}" if venue else "in Proceedings")
        elif pt == "preprint":
            tail_bits.append("arXiv preprint" + (f" arXiv:{arxiv}" if arxiv else ""))
        else:
            # 旧实现写死 "arXiv preprint"（无 venue 的论文被伪装成预印本）→ 显式报缺
            tail_bits.append(venue or VENUE_MISSING)
        if meta.get("volume"):
            tail_bits.append(f"vol. {meta['volume']}")
        if meta.get("number"):
            tail_bits.append(f"no. {meta['number']}")
        if meta.get("pages"):
            tail_bits.append(f"pp. {meta['pages']}")
        if year:
            tail_bits.append(year)
        text = head + (" " + ", ".join(tail_bits) if tail_bits else "")
        if doi:
            text += f", doi: {doi}"
        return text.rstrip(",") + "."

    if style == "acl":
        # ACL Anthology 风格（英文会议最常用）：
        #   First Last, First2 Last2, and First3 Last3. 2024. Title. In Proceedings of ACL, pages 1–10.
        parts = []
        if authors:
            parts.append(authors.rstrip(".") + ".")
        if year:
            parts.append(f"{year}.")
        parts.append(f"{title}.")
        if dt != "paper":
            parts.append(_source_of(meta, dt) or VENUE_MISSING)
        elif pt == "inproceedings":
            parts.append(f"In {venue or 'Proceedings'}" + (f", pages {meta['pages']}" if meta.get("pages") else "") + ".")
        elif pt == "preprint":
            parts.append("arXiv preprint" + (f" arXiv:{arxiv}" if arxiv else "") + ".")
        else:
            # 旧实现写死 "Preprint"（无 venue 的论文被伪装成预印本）→ 显式报缺
            parts.append(venue or VENUE_MISSING)
        if doi:
            parts.append(f"https://doi.org/{doi}")
        return " ".join(p for p in parts if p).strip()

    # 默认 GB/T 7714-2015：作者. 题名[类型]. 出处, 年, 卷(期): 页. DOI.
    # v1.33.0：**按条目语言选规则**（用户 2026-11-14：英文条目套中文规则会得到
    # 「Sun H, …, 等. …[EB/OL]. arXiv:…」这种既不能中文引用也不能英文引用的混排）。
    _is_cjk = bool(re.search(r"[\u4e00-\u9fff]", (title or "") + " ".join(
        str(x) for x in (meta.get("authors") or []) if x)))
    if _is_cjk:
        marker = {"inproceedings": "[C]", "article": "[J]", "preprint": "[EB/OL]"}.get(pt, "[J]")
    else:
        marker = {"inproceedings": "[C]", "article": "[J]", "preprint": "[Preprint]"}.get(pt, "[J]")
    if dt != "paper":
        # B2-05：GB/T 7714-2015 的文献类型标识跟着 doc_type 走（[D]/[M]/[R]/[Z]）
        marker = _GBT_DOC_TYPE_MARK.get(dt, "[Z]")
    parts = []
    if authors:
        parts.append(authors.rstrip(".,") + ".")
    parts.append(f"{title}{marker}.")
    tail = []
    _venue_has_year = bool(re.search(r"(?:19|20)\d\d", venue or ""))
    if dt != "paper":
        _src = _source_of(meta, dt)
        tail.append(_src or VENUE_MISSING)
        if dt == "thesis":
            _degree = _thesis_kind(meta)[1]
            if _degree:
                tail.append(_degree)
        if year and not re.search(r"(?:19|20)\d\d", _src or ""):
            tail.append(year)
    elif pt == "inproceedings":
        tail.append(venue or "Proceedings")
        if year and not _venue_has_year:       # "ICLR 2026, 2026" 这种重复年份不要
            tail.append(year)
    elif pt == "preprint":
        tail.append(f"arXiv:{arxiv}" if arxiv else (venue or "arXiv preprint"))
        if year:
            tail.append(year)
    else:
        # 旧实现写死 "arXiv preprint"（无 venue 的论文被伪装成预印本）→ 显式报缺
        tail.append(venue or VENUE_MISSING)
        if year and not _venue_has_year:
            tail.append(year)
        if meta.get("volume"):
            v = str(meta["volume"])
            if meta.get("number"):
                v += f"({meta['number']})"
            if meta.get("pages"):
                v += f": {meta['pages']}"
            tail.append(v)
    if tail:
        parts.append(", ".join(tail) + ".")
    if doi:
        parts.append(f"DOI: {doi}." if _is_cjk else f"doi: {doi}.")
    return " ".join(p for p in parts if p)


def _bib_authors(meta: dict) -> str:
    """BibTeX `author` 字段（`Family, Given and Family, Given`）。

    v1.35.0（P0·A2）：清洗后一条不剩就**返回空串** —— 调用方 `fields` 会过滤掉空值，
    于是 `author` 字段整体省略（BibTeX 合法、Zotero 能导入）；旧实现会把 824 字符的
    粘连串原样写进去，导出的 .bib 直接报废。
    """
    out = []
    for n in _clean_authors(meta.get("authors") or [])[:20]:
        fam, giv = split_name(str(n))
        out.append(f"{fam}, {giv}" if giv else fam)
    return " and ".join(out)


def _safe_bibkey(meta: dict, key: str) -> str:
    """BibTeX 引用键兜底（v1.35.0·A2）。

    实测病灶：作者粘连时 `bibkey` 也是那串作者名的小写（`aakankshachowdherysharanrang…`，
    长 700+ 字符）→ 导出的 .bib 无法使用、复制到 LaTeX 里也编不了。超过 40 字符或含
    非 ASCII 就回落到 `arXiv 号 / paper id`（依然唯一、可读、可编译）。
    """
    k = re.sub(r"[^0-9A-Za-z_:.\-]", "_", str(key or "").strip())
    if k and len(k) <= 40 and not re.search(r"_{2,}", k):
        return k
    for cand in (meta.get("arxiv"), meta.get("id"), "ref"):
        c = re.sub(r"[^0-9A-Za-z_:.\-]", "_", str(cand or "").strip())
        if c:
            return c
    return "ref"


def render(settings: Settings, refs: list[str], style: str = "gbt7714") -> list[str]:
    return [render_one(settings, r, style) for r in refs]


def all_doc_ids(settings: Settings) -> list[str]:
    return [F.doc_id(d, str(m.get("id") or p.name)) for d, p, m in F.iter_documents(settings)]


def find_doc_id(settings: Settings, key: str) -> str | None:
    """按 doc_id / paper-id / bibkey 找论文。"""
    if "/" in key:
        domain, pid = F.split_doc_id(key)
        if (F.paper_dir(settings, domain, pid) / "meta.json").exists():
            return key
    for d, p, m in F.iter_documents(settings):
        if m.get("id") == key or m.get("bibkey") == key or p.name == key:
            return F.doc_id(d, str(m.get("id") or p.name))
    return None
