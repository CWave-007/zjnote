#!/usr/bin/env python3
"""v1.52.0 · P2：demo 受控发布数据同步脚本（可复跑，幂等；只复制，不生成）。

把真库里已经存在的 3 篇代表论文（PDF/meta/note/ref）与全量逐页译文复制到
`opensource/offline/demo/`，并生成：

    PAPERS-NOTICE.md          来源 / 作者 / arXiv ID / 版本 / 许可归属 / 译文声明
    translation-manifest.json 每篇页数、逐页 sha256、complete、生成时间（取自文件 mtime）
    README.md                 给用户看的 demo 数据说明

硬纪律（用户口径）：
  · **不重新调用模型**、不生成/补写任何译文或正文；
  · **不读 SQLite 正文**：只复制 `papers/` 与 `data/translations/` 下现成文件；
  · 复制后逐页校验 sha256 / 页数 / complete=true，任一不符 → 直接失败，不补造；
  · meta/note/ref 的 canonical 值必须已在**真库源**（v1.53 起强制校验；不满足先跑
    `scripts/v153_repair_demo_data.py --apply`），`sync_demo` 不再只修 demo 副本。

用法：python3 opensource/offline/demo/sync_demo.py [--check]
      --check  只校验 demo/ 现状与真库源数据是否一致（不写文件）

位置说明：本脚本**随 demo 数据一起入库**（否则 .work/ 不在版本控制里，日后无法复现数据来源）；
它只是维护工具，**不随离线包**——`build_offline.py` 复制 `papers/`、`data/translations/`、
`data/glossary|figures|render`、`translation-manifest.json`、`sidecar-manifest.json`、`PAPERS-NOTICE.md`。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]          # opensource/offline/demo -> 仓库根
DEMO = ROOT / "opensource" / "offline" / "demo"
SRC_TR = ROOT / "data" / "translations"
# v1.52.0：demo 阅读器完整能力 sidecar（术语表/图内文字/渲染缓存）
SRC_GLOSSARY = ROOT / "data" / "glossary"
SRC_FIGURES = ROOT / "data" / "figures"
SRC_RENDER = ROOT / "data" / "render"
DEMO_SIDECAR_MANIFEST = "sidecar-manifest.json"
# 每篇：必带图内文字译文的图卡页；no_text=有图卡但确无文字/未识别（保留空 sidecar，不伪造）
FIGURE_EXPECT = {
    "ml.attention__1706.03762": {"text_pages": [3, 4, 13, 14, 15], "no_text": []},
    "ml.agent__2309.16609": {"text_pages": [3, 5, 6, 13, 59], "no_text": []},
    # v1.53.0：DeepSeek 15 个图页全部有图卡 + 可译图内文字（p49–52 为 Figure 9 续页、p53 为 (e)）
    "machine_learning__2412.19437": {"text_pages": [1, 7, 10, 12, 13, 15, 16, 23, 28, 47, 49, 50, 51, 52, 53],
                                     "no_text": []},
}

# 三篇代表论文（用户已确认）。translation_pages 是 demo 承诺的译文页数（真库现状）。
PAPERS = [
    {
        "domain": "ml.attention",
        "paper_id": "1706.03762",
        "title": "Attention Is All You Need",
        "arxiv_id": "1706.03762",
        "arxiv_version": "v7",
        "source_url": "https://arxiv.org/abs/1706.03762",
        "license": "arXiv.org perpetual, non-exclusive license 1.0",
        "license_url": "http://arxiv.org/licenses/nonexclusive-distrib/1.0/",
        "translation_pages": 15,
        # 以下字段只在 demo 副本上改；空 = 原样保留
        "meta_patch": {},
        "bib_patch": None,
        "note_patch": None,
        "translation_note": "PDF 共 15 页（arXiv v7）；译文覆盖 1–15 页（第 14–15 页为注意力可视化页，已补齐逐页译文）。",
    },
    {
        "domain": "ml.agent",
        "paper_id": "2309.16609",
        "title": "Qwen Technical Report",
        "arxiv_id": "2309.16609",
        "arxiv_version": "v1",
        "source_url": "https://arxiv.org/abs/2309.16609",
        "license": "Creative Commons Attribution 4.0 International (CC BY 4.0)",
        "license_url": "https://creativecommons.org/licenses/by/4.0/",
        "translation_pages": 59,
        "meta_patch": {
            "title": "Qwen Technical Report",
            "title_pdf": "Qwen Technical Report",
            "year": 2023,
            "bibkey": "bai2023qwentechnicalreport",
        },
        # 结构化修正（不依赖源文件当前措辞）：bibkey 行 / title 字段 / year 字段
        "bib_patch": {"key": "bai2023qwentechnicalreport",
                      "title": "Qwen Technical Report", "year": "2023"},
        # note.md frontmatter 同步
        "note_patch": {"title": "Qwen Technical Report", "year": "2023",
                       "bibkey": "bai2023qwentechnicalreport"},
        "translation_note": "PDF 共 59 页；译文逐页覆盖 1–59 页（complete=true）。",
    },
    {
        "domain": "machine_learning",
        "paper_id": "2412.19437",
        "title": "DeepSeek-V3 Technical Report",
        "arxiv_id": "2412.19437",
        "arxiv_version": "v2",
        "source_url": "https://arxiv.org/abs/2412.19437",
        "license": "arXiv.org perpetual, non-exclusive license 1.0",
        "license_url": "http://arxiv.org/licenses/nonexclusive-distrib/1.0/",
        "translation_pages": 53,
        "meta_patch": {
            "year": "2024",
            "bibkey": "deepseekai2024deepseekv3",
        },
        "bib_patch": {"key": "deepseekai2024deepseekv3",
                      "title": "DeepSeek-V3 Technical Report", "year": "2024"},
        "note_patch": {"year": "2024", "bibkey": "deepseekai2024deepseekv3"},
        "translation_note": "PDF 共 53 页；译文逐页覆盖 1–53 页（complete=true）。",
    },
]

PAPER_FILES = ("paper.pdf", "meta.json", "note.md", "ref.bib")


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------

def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def iso_mtime(p: Path) -> str:
    return datetime.fromtimestamp(p.stat().st_mtime).astimezone().isoformat(timespec="seconds")


def fail(msg: str) -> None:
    print(f"✗ {msg}", file=sys.stderr)
    raise SystemExit(1)


def detect_indent(raw: str) -> int:
    """沿用源 meta.json 的缩进风格（Attention/Qwen 是 1 空格，DeepSeek 是 2 空格）。"""
    for line in raw.splitlines()[1:]:
        if line.strip():
            return max(1, len(line) - len(line.lstrip(" ")))
    return 1


def json_load(p: Path):
    return json.loads(p.read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# 1) 源数据校验（不写盘）
# ---------------------------------------------------------------------------

def validate_sources() -> dict[str, list[dict]]:
    """校验真库源数据：3 篇论文文件齐全、译文页数/complete/页号连续、meta 关键字段可读。"""
    out: dict[str, list[dict]] = {}
    for spec in PAPERS:
        doc_id = f"{spec['domain']}/{spec['paper_id']}"
        pdir = ROOT / "papers" / spec["domain"] / spec["paper_id"]
        for fn in PAPER_FILES:
            if not (pdir / fn).is_file():
                fail(f"源论文缺文件：{pdir / fn}")
        meta = json_load(pdir / "meta.json")
        if meta.get("id") != spec["paper_id"] or meta.get("domain") != spec["domain"]:
            fail(f"{doc_id}: meta.json 的 id/domain 与目录不一致（{meta.get('id')}/{meta.get('domain')}）")
        if not meta.get("authors"):
            fail(f"{doc_id}: meta.json 没有作者列表")
        tdir = SRC_TR / f"{spec['domain']}__{spec['paper_id']}"
        if not tdir.is_dir():
            fail(f"源译文目录不存在：{tdir}")
        pages: list[dict] = []
        for n in range(1, spec["translation_pages"] + 1):
            f = tdir / f"p{n}.json"
            if not f.is_file():
                fail(f"{doc_id}: 译文缺页 p{n}.json（真库现状 {spec['translation_pages']} 页）")
            obj = json_load(f)
            if obj.get("doc_id") != doc_id:
                fail(f"{f}: doc_id={obj.get('doc_id')} 与 {doc_id} 不一致")
            if obj.get("page") != n:
                fail(f"{f}: page={obj.get('page')} 与文件名 p{n} 不一致")
            if obj.get("complete") is not True:
                fail(f"{f}: complete={obj.get('complete')}（译文未完成，用户口径：停止并上报，不补造）")
            if obj.get("pending_ids"):
                fail(f"{f}: pending_ids 非空（{obj.get('pending_ids')}）")
            stats = obj.get("stats") or {}
            pages.append({"page": n, "file": f"p{n}.json", "path": f,
                          "sha256": sha256(f), "bytes": f.stat().st_size,
                          "complete": True, "stats": stats})
        extra = sorted(int(p.stem[1:]) for p in tdir.glob("p*.json")
                       if p.stem[1:].isdigit() and int(p.stem[1:]) > spec["translation_pages"])
        if extra:
            fail(f"{doc_id}: 译文目录存在超出承诺页数的页 {extra}（请同步更新 PAPER 表）")
        out[doc_id] = pages
    return out


# ---------------------------------------------------------------------------
# 2) 复制 + demo 副本修正
# ---------------------------------------------------------------------------

def patch_meta(src: Path, dst: Path, spec: dict) -> dict:
    raw = src.read_text(encoding="utf-8")
    meta = json.loads(raw)
    before = {k: meta.get(k) for k in ("title", "year", "bibkey")}
    for k, v in (spec.get("meta_patch") or {}).items():
        meta[k] = v
    meta["type"] = meta.get("type") or "paper"
    dst.write_text(json.dumps(meta, ensure_ascii=False, indent=detect_indent(raw)) + "\n",
                   encoding="utf-8")
    after = {k: meta.get(k) for k in ("title", "year", "bibkey")}
    return {"before": before, "after": after}


def patch_bib(src: Path, dst: Path, patch: dict) -> list[str]:
    """结构化修正 demo 副本的 ref.bib：bibkey / title / year（幂等，不依赖源文件当前措辞）。

    为什么不做字符串替换：真库的 ref.bib 可能已被其它修复流程改过（实测 Qwen 的 bibkey
    在同步期间就被改成了 bai2023…），按"原文精确匹配"会在重跑时误报失败。这里改为按
    BibTeX 字段语义替换，并在写盘后断言最终值 → 无论源文件处于哪个修复阶段都能收敛。
    """
    text = src.read_text(encoding="utf-8")
    applied: list[str] = []
    key = patch.get("key")
    if key:
        text, n = re.subn(r"@misc\{[^,\n]+", "@misc{" + key, text, count=1)
        if not n:
            fail(f"{src.name}: 找不到 @misc{{... 条目，无法修正 bibkey")
        applied.append(f"bibkey → {key}")
    if patch.get("title"):
        text, n = re.subn(r"(?m)^(\s*title\s*=\s*)\{[^}]*\}",
                          lambda m: m.group(1) + "{" + patch["title"] + "}", text, count=1)
        if not n:
            fail(f"{src.name}: 找不到 title 字段")
        applied.append(f"title → {patch['title']}")
    if patch.get("year"):
        text, n = re.subn(r"(?m)^(\s*year\s*=\s*)\{[^}]*\}",
                          lambda m: m.group(1) + "{" + patch["year"] + "}", text, count=1)
        if not n:
            fail(f"{src.name}: 找不到 year 字段")
        applied.append(f"year → {patch['year']}")
    dst.write_text(text, encoding="utf-8")
    return applied


def patch_note(src: Path, dst: Path, fields: dict) -> list[str]:
    """结构化修正 demo 副本 note.md 的 YAML frontmatter 字段（幂等）。"""
    text = src.read_text(encoding="utf-8")
    applied: list[str] = []
    for k, v in fields.items():
        pat = re.compile(rf"(?m)^{re.escape(k)}: .*$")
        text, n = pat.subn(lambda m: f"{k}: {v}", text, count=1)
        if not n:
            fail(f"{src.name}: frontmatter 里找不到 {k}: 行")
        applied.append(f"{k} → {v}")
    dst.write_text(text, encoding="utf-8")
    return applied


# ---------------------------------------------------------------------------
# 3) manifest / NOTICE / README
# ---------------------------------------------------------------------------

def build_manifest(pages_by_doc: dict[str, list[dict]], metas: dict[str, dict]) -> dict:
    entries = []
    for spec in PAPERS:
        doc_id = f"{spec['domain']}/{spec['paper_id']}"
        pages = pages_by_doc[doc_id]
        mtimes = [datetime.fromtimestamp(p["path"].stat().st_mtime) for p in pages]
        entries.append({
            "doc_id": doc_id,
            "domain": spec["domain"],
            "paper_id": spec["paper_id"],
            "title": metas[doc_id]["title"],
            "source": "data/translations/" + f"{spec['domain']}__{spec['paper_id']}",
            "target_language": "zh",
            "source_language": "en",
            "pages": len(pages),
            "complete": all(p["complete"] for p in pages),
            "generated_at": max(mtimes).astimezone().isoformat(timespec="seconds"),
            "generated_at_source": "译文文件 mtime 的最大值（真实属性，非伪造）",
            "files": [{k: p[k] for k in ("page", "file", "sha256", "bytes", "complete")}
                      for p in pages],
        })
    all_mtimes = [datetime.fromtimestamp(p["path"].stat().st_mtime)
                  for pages in pages_by_doc.values() for p in pages]
    return {
        "schema": "zjnote-demo-translations/1",
        "note": "demo 内置 3 篇代表论文的全量逐页中文译文清单；sha256 针对 translation 目录下的 pN.json。",
        "target_language": "zh",
        "source_language": "en",
        "page_count_total": sum(len(v) for v in pages_by_doc.values()),
        "generated_at": max(all_mtimes).astimezone().isoformat(timespec="seconds"),
        "generated_at_source": "全部译文文件 mtime 的最大值（真实属性，非伪造）",
        "translation_engine": "本机模型（用户本机配置的 LLM 来源；模型名未写入译文文件，故不臆造）",
        "papers": entries,
    }


def build_papers_notice(metas: dict[str, dict], pdf_pages: dict[str, int | None]) -> str:
    lines = [
        "# PAPERS-NOTICE — zjnote 离线包内置 demo 论文",
        "",
        "本目录是 zjnote 离线包随附的 **demo 数据集**：3 篇代表性论文的 PDF 原文 + 元数据/笔记/引用",
        "+ 由**本机模型逐页生成**的中文译文。数据从用户本地库 `papers/` 与 `data/translations/`",
        "原样复制而来（不重新生成、不从数据库抓正文）；**译文逐页 `complete=true`，未人工改写内容**。",
        "",
        "## 1. 论文清单",
        "",
        "| # | 标题 | 作者 | arXiv ID / 版本 | 来源 URL | 许可（arXiv 页面标注） |",
        "|---|---|---|---|---|---|",
    ]
    for i, spec in enumerate(PAPERS, 1):
        doc_id = f"{spec['domain']}/{spec['paper_id']}"
        meta = metas[doc_id]
        authors = meta.get("authors") or []
        shown = ", ".join(authors[:3]) + (f" 等 {len(authors)} 个署名条目" if len(authors) > 3 else "")
        lines.append(
            f"| {i} | {spec['title']} | {shown} | `{spec['arxiv_id']}{spec['arxiv_version']}` "
            f"| {spec['source_url']} | [{spec['license']}]({spec['license_url']}) |")
    counts = {f"{spec['domain']}/{spec['paper_id']}":
              len(metas[f"{spec['domain']}/{spec['paper_id']}"].get("authors") or [])
              for spec in PAPERS}
    lines += [
        "",
        "> 作者列表以各篇 `meta.json` 的 `authors` 字段为准（demo 数据来自真库现有元数据，"
        "**未按 arXiv 页面重新校对/补全**；DeepSeek-V3 报告含 `DeepSeek-AI` 共 "
        f"{counts['machine_learning/2412.19437']} 个署名条目，"
        f"Qwen 报告 {counts['ml.agent/2309.16609']} 个署名条目）。",
        "",
        "## 2. 许可归属与再分发提示",
        "",
    ]
    by_license: dict[str, list[str]] = {}
    for spec in PAPERS:
        by_license.setdefault(spec["license"], []).append(spec["title"])
    for lic, titles in by_license.items():
        lines.append(f"- **{lic}**：{'；'.join(titles)}")
    lines += [
        "",
        "许可信息取自各论文 **arXiv abs 页面**的 `Rights to this article` 链接（2026-12-14 核对）：",
        "- Attention Is All You Need → <http://arxiv.org/licenses/nonexclusive-distrib/1.0/>",
        "- Qwen Technical Report → <https://creativecommons.org/licenses/by/4.0/>（CC BY 4.0，需署名）",
        "- DeepSeek-V3 Technical Report → <http://arxiv.org/licenses/nonexclusive-distrib/1.0/>",
        "",
        "**说明**：",
        "1. 论文 PDF 的版权归原作者/出版方所有；本 demo 只随附 PDF **原文**，用于本地阅读、检索、",
        "   翻译功能的离线演示。arXiv 非独占许可主要授权 arXiv 平台分发，**对外再分发前请核对原页面",
        "   的许可条款并（如需要）取得权利人许可**；Qwen 报告为 CC BY 4.0，再分发时保留署名。",
        "2. 中文译文由**本机模型生成**，属于原论文的衍生内容，仅随本 demo 用于功能演示；",
        "   译文的准确性以原文为准，不作为官方译本。",
        "3. 若本文件的许可描述与论文来源页面不一致，**以来源页面为准**；发现问题请开 issue。",
        "",
        "## 3. 译文覆盖对账",
        "",
        "| 论文 | PDF 页数（pypdf 实测） | 译文页数 | 完整性说明 |",
        "|---|---|---|---|",
    ]
    for spec in PAPERS:
        doc_id = f"{spec['domain']}/{spec['paper_id']}"
        pdfn = pdf_pages.get(doc_id)
        lines.append(f"| {spec['title']} | {pdfn if pdfn is not None else '未知'} "
                     f"| {spec['translation_pages']} | {spec['translation_note']} |")
    lines += [
        "",
        "逐页 sha256 见 `translation-manifest.json`；任何页缺失或 `complete!=true` 都不会进入 demo 包。",
        "",
    ]
    return "\n".join(lines)


def build_readme() -> str:
    return """# demo/ — 离线包内置 demo 数据集（v1.52.0）

给最终用户看的说明也在这里；给维护者的生成方式见文末。

## 这是什么

`opensource/offline/demo/` 是 zjnote Windows 离线包的**内置 demo 数据**：
3 篇代表性论文的 PDF 原文 + 元数据/笔记/引用 + **127 页全量逐页中文译文** +
**三篇文档术语表（38/37/39 条）** + **图内文字译文（真实图卡页）** + **页面/图卡渲染缓存**。
离线包首次启动即可阅读、检索、对照翻译、看术语表、看图内文字，不需要用户先导入任何文件，
也不需要先配置模型 API Key（阅读已有译文/术语/图内文字均离线可用）。

| 论文 | 方向（domain） | arXiv | PDF 页数 | 译文页数 |
|---|---|---|---|---|
| Attention Is All You Need | `ml.attention` | 1706.03762v7 | 15 | 15 |
| Qwen Technical Report | `ml.agent` | 2309.16609v1 | 59 | 59 |
| DeepSeek-V3 Technical Report | `machine_learning` | 2412.19437v2 | 53 | 53 |

> Attention 论文第 14–15 页是注意力可视化页；已补齐逐页译文，
> 阅读器里这两页回退显示英文原文。

## 目录结构

```
demo/
  papers/<domain>/<paper_id>/       # paper.pdf + meta.json + note.md + ref.bib
  data/translations/<domain>__<paper_id>/pN.json   # 逐页译文 sidecar（127 个）
  data/glossary/<domain>__<paper_id>.json          # 文档术语表（38/37/39 条）
  data/figures/<domain>__<paper_id>/               # 图内文字：pN.zh.json + 图卡裁图/rect
  data/render/<domain>__<paper_id>/                # 页面/图卡渲染缓存（首开加速）
  translation-manifest.json          # 逐页 sha256 / complete / 生成时间
  sidecar-manifest.json              # 术语表/图内文字/渲染逐文件 sha256 + 页清单
  PAPERS-NOTICE.md                   # 来源、作者、arXiv 版本、许可归属、译文声明
  README.md                          # 本文件
```

## 数据是怎么来的

- `papers/` 与 `data/translations/` 从**用户本地库**原样复制（`build_offline.py` 默认把这套数据
  装进离线包的 `library/`）；**不重新调用模型、不重新翻译、不从 SQLite 抓正文**。
- `meta.json` 只在 demo 副本上修正确认过的元数据：Qwen 标题/年份/bibkey、DeepSeek 年份/bibkey、
  Attention 年份；真库文件不改。`ref.bib`/`note.md` 的对应字段同步修正，保证 demo 内部一致。
- 译文由**本机模型**在用户真库里逐页生成（`complete=true`）；`translation-manifest.json` 的
  `generated_at` 取自译文文件 mtime，逐页 sha256 取自文件字节。
- 图内文字由 zjnote 的图内文字链路（`reading/figures` + 当前配置的 `figure_ocr` 路由）生成，
  `sidecar-manifest.json` 记录逐文件 sha；`stage` 必须为 `translated` 才进入 demo（无文字图卡明确列入
  `figure_pages.no_text`，不伪造译文）。术语表由 zjnote 文档级术语表机制生成，原样复制。
- 数据校验：`pytest tests/test_v151_demo.py -q -o addopts=""`；复跑同步：
  `python3 opensource/offline/demo/sync_demo.py`（维护者用，需真库数据在场；
  该脚本只是数据维护工具，不随离线包——构建只复制 papers/ 与 data/translations/ 等）。

## 许可

论文版权归原作者/出版方所有，许可与来源见 [PAPERS-NOTICE.md](PAPERS-NOTICE.md)。
再分发前请核对论文来源页面的许可条款。
"""


# ---------------------------------------------------------------------------
# 3b) v1.52.0：阅读器 sidecar 复制（glossary/figures/render）与 manifest
# ---------------------------------------------------------------------------

def copy_sidecars() -> dict:
    """原样复制三篇的术语表/图内文字/渲染缓存；逐文件写 sha256。

    只复制、不生成、不改内容；图内文字译文由 zjnote 的图内文字链路（真实模型 + 用户配置 Key）
    预先产生，本函数只做受控发布复制与校验。缺失/空译文/`stage!=translated` → 失败。
    """
    if not SRC_GLOSSARY.is_dir() or not SRC_FIGURES.is_dir() or not SRC_RENDER.is_dir():
        fail("真库缺少 data/glossary|figures|render，无法同步 demo 阅读器 sidecar")
    files: list[dict] = []
    gsummary: dict[str, dict] = {}
    fsummary: dict[str, dict] = {}
    rsummary: dict[str, int] = {}
    for spec in PAPERS:
        safe = f"{spec['domain']}__{spec['paper_id']}"
        src_g = SRC_GLOSSARY / f"{safe}.json"
        if not src_g.is_file():
            fail(f"缺术语表：{src_g}")
        gd = json.loads(src_g.read_text(encoding="utf-8"))
        if not isinstance(gd, dict) or not gd.get("terms"):
            fail(f"术语表为空：{src_g}")
        dst_g = DEMO / "data" / "glossary" / f"{safe}.json"
        dst_g.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src_g, dst_g)
        files.append({"path": f"data/glossary/{safe}.json", "sha256": sha256(dst_g),
                      "bytes": dst_g.stat().st_size})
        gsummary[safe] = {"terms": len(gd.get("terms") or {}), "doc_id": gd.get("doc_id") or ""}
        exp = FIGURE_EXPECT.get(safe) or {}
        # figures：复制整目录；校验每个期望页的真实 state
        sf = SRC_FIGURES / safe
        if not sf.is_dir():
            fail(f"缺图内文字目录：{sf}")
        df = DEMO / "data" / "figures" / safe
        if df.exists():
            shutil.rmtree(df)
        df.mkdir(parents=True, exist_ok=True)
        for fp in sorted(sf.rglob("*")):
            if fp.is_file():
                rel = fp.relative_to(sf)
                dst = df / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(fp, dst)
                files.append({"path": f"data/figures/{safe}/{rel.as_posix()}",
                              "sha256": sha256(dst), "bytes": dst.stat().st_size})
        pages_text: list[int] = []
        for pg in exp.get("text_pages") or []:
            zf = df / f"p{pg}.zh.json"
            if not zf.is_file():
                fail(f"缺图内文字 sidecar：{safe} p{pg}（期望真实译文，不伪造）")
            zd = json.loads(zf.read_text(encoding="utf-8"))
            if str(zd.get("stage") or "") != "translated":
                fail(f"图内文字未完成：{safe} p{pg} stage={zd.get('stage')!r}（需 translated）")
            pages_text.append(int(pg))
        for pg in exp.get("no_text") or []:
            zf = df / f"p{pg}.zh.json"
            if zf.is_file():
                zd = json.loads(zf.read_text(encoding="utf-8"))
                if any((r.get("texts") or []) for r in (zd.get("regions") or [])):
                    fail(f"{safe} p{pg} 标记为无文字却含非空 texts；请更新 FIGURE_EXPECT")
        fsummary[safe] = {"text_pages": pages_text, "no_text": list(exp.get("no_text") or [])}
        # render：复制整目录（页面/图卡渲染缓存；无模型调用）
        sr = SRC_RENDER / safe
        if not sr.is_dir() or not list(sr.glob("*.png")):
            fail(f"缺渲染缓存：{sr}")
        dr = DEMO / "data" / "render" / safe
        if dr.exists():
            shutil.rmtree(dr)
        dr.mkdir(parents=True, exist_ok=True)
        n_r = 0
        for fp in sorted(sr.rglob("*")):
            if fp.is_file():
                rel = fp.relative_to(sr)
                dst = dr / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(fp, dst)
                files.append({"path": f"data/render/{safe}/{rel.as_posix()}",
                              "sha256": sha256(dst), "bytes": dst.stat().st_size})
                n_r += 1
        rsummary[safe] = n_r
    man = {
        "schema": "zjnote-demo-sidecars/1",
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "note": "术语表/图内文字/渲染缓存原样复制；图内文字由 zjnote 图内文字链路生成，未在同步时重新调用模型",
        "files": files,
        "glossary": gsummary,
        "figure_pages": fsummary,
        "render": rsummary,
    }
    (DEMO / DEMO_SIDECAR_MANIFEST).write_text(
        json.dumps(man, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return {"files": len(files), "glossary": gsummary, "figures": fsummary, "render": rsummary}


# ---------------------------------------------------------------------------
# 4) 主流程
# ---------------------------------------------------------------------------

def pdf_page_count(p: Path) -> int | None:
    try:
        from pypdf import PdfReader       # 可选依赖：只用于 NOTICE 对账，缺了写 None
        return len(PdfReader(p).pages)
    except Exception:
        return None



def check_source_canonical() -> None:
    """v1.53.0：真库源数据必须已经是 canonical demo 值（不再只修 demo 副本）。

    历史问题：`meta_patch/bib_patch/note_patch` 只作用于 demo 副本，开发真库仍是旧标题/年份/bibkey，
    于是"开发目录看到的"和"压缩包里的"不是同一篇论文。这里在同步前强制校验源数据；
    不满足就停下，先跑 `python3 scripts/v153_repair_demo_data.py --apply`，绝不静默只改副本。
    """
    problems: list[str] = []
    for spec in PAPERS:
        doc_id = f"{spec['domain']}/{spec['paper_id']}"
        base = ROOT / "papers" / spec["domain"] / spec["paper_id"]
        mp = spec.get("meta_patch") or {}
        if mp:
            try:
                meta = json.loads((base / "meta.json").read_text(encoding="utf-8"))
            except Exception as e:
                problems.append(f"{doc_id}: meta.json 读不了（{e}）"); meta = {}
            for k, v in mp.items():
                if str(meta.get(k)) != str(v):
                    problems.append(f"{doc_id}: meta.{k}={meta.get(k)!r}，应为 {v!r}")
        np = spec.get("note_patch") or {}
        if np:
            try:
                txt = (base / "note.md").read_text(encoding="utf-8")
            except Exception:
                txt = ""
            for k, v in np.items():
                m = re.search(rf"(?m)^{re.escape(k)}: (.*)$", txt)
                if not m or m.group(1).strip() != str(v):
                    problems.append(f"{doc_id}: note.{k}={m.group(1).strip() if m else None!r}，应为 {v!r}")
        bp = spec.get("bib_patch") or {}
        if bp:
            try:
                bib = (base / "ref.bib").read_text(encoding="utf-8")
            except Exception:
                bib = ""
            if bp.get("key") and f"@misc{{{bp['key']}" not in bib and f"@article{{{bp['key']}" not in bib:
                problems.append(f"{doc_id}: ref.bib 缺 bibkey {bp['key']}")
            for k in ("title", "year"):
                if bp.get(k):
                    m = re.search(rf"(?m)^\s*{k}\s*=\s*\{{([^}}]*)\}}", bib)
                    if not m or m.group(1).strip() != str(bp[k]):
                        problems.append(f"{doc_id}: ref.bib {k}={m.group(1).strip() if m else None!r}，应为 {bp[k]!r}")
    if problems:
        raise SystemExit("✗ 真库源数据不是 canonical demo 值（先跑 scripts/v153_repair_demo_data.py --apply）：\n  - "
                         + "\n  - ".join(problems))


def sync(check_only: bool = False) -> int:
    check_source_canonical()
    pages_by_doc = validate_sources()
    metas: dict[str, dict] = {}
    pdf_pages: dict[str, int | None] = {}
    for spec in PAPERS:
        doc_id = f"{spec['domain']}/{spec['paper_id']}"
        pdir = ROOT / "papers" / spec["domain"] / spec["paper_id"]
        raw = (pdir / "meta.json").read_text(encoding="utf-8")
        meta = json.loads(raw)
        for k, v in (spec.get("meta_patch") or {}).items():
            meta[k] = v
        metas[doc_id] = meta
        pdf_pages[doc_id] = pdf_page_count(pdir / "paper.pdf")

    if check_only:
        problems = check_existing(pages_by_doc, metas, strict=True)
        if problems:
            fail("demo 现状校验失败：\n- " + "\n- ".join(problems))
        return 0

    # ---- 复制 ----
    for spec in PAPERS:
        doc_id = f"{spec['domain']}/{spec['paper_id']}"
        spdir = ROOT / "papers" / spec["domain"] / spec["paper_id"]
        dpdir = DEMO / "papers" / spec["domain"] / spec["paper_id"]
        dpdir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(spdir / "paper.pdf", dpdir / "paper.pdf")
        patch_meta(spdir / "meta.json", dpdir / "meta.json", spec)
        shutil.copy2(spdir / "note.md", dpdir / "note.md")
        if spec.get("note_patch"):
            patch_note(spdir / "note.md", dpdir / "note.md", spec["note_patch"])
        shutil.copy2(spdir / "ref.bib", dpdir / "ref.bib")
        if spec.get("bib_patch"):
            patch_bib(spdir / "ref.bib", dpdir / "ref.bib", spec["bib_patch"])
        stdir = SRC_TR / f"{spec['domain']}__{spec['paper_id']}"
        dtdir = DEMO / "data" / "translations" / f"{spec['domain']}__{spec['paper_id']}"
        dtdir.mkdir(parents=True, exist_ok=True)
        for n in range(1, spec["translation_pages"] + 1):
            shutil.copy2(stdir / f"p{n}.json", dtdir / f"p{n}.json")

    # v1.52.0：阅读器 sidecar（术语表/图内文字/渲染缓存）
    side = copy_sidecars()

    # ---- 复制后校验（sha/页数/complete）----
    problems = check_existing(pages_by_doc, metas)
    if problems:
        fail("复制后校验失败：\n- " + "\n- ".join(problems))

    # ---- manifest / NOTICE / README ----
    manifest = build_manifest(pages_by_doc, metas)
    (DEMO / "translation-manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    (DEMO / "PAPERS-NOTICE.md").write_text(build_papers_notice(metas, pdf_pages), encoding="utf-8")
    (DEMO / "README.md").write_text(build_readme(), encoding="utf-8")
    problems = check_existing(pages_by_doc, metas, strict=True)
    if problems:
        fail("manifest 生成后校验失败：\n- " + "\n- ".join(problems))
    print(f"✓ demo 数据已同步：{DEMO}")
    for spec in PAPERS:
        doc_id = f"{spec['domain']}/{spec['paper_id']}"
        print(f"  · {doc_id}: PDF {pdf_pages[doc_id]} 页；译文 {len(pages_by_doc[doc_id])} 页"
              f"（complete 全部 true）")
    print(f"  · 总计 {manifest['page_count_total']} 页译文；manifest sha256 逐页可核")
    print(f"  · 阅读器 sidecar：{side['files']} 个文件（术语表 {len(side['glossary'])} 篇 / "
          f"图内文字 {sum(len(v.get('text_pages') or []) for v in side['figures'].values())} 页 / "
          f"渲染 {sum(side['render'].values())} 个）")
    return 0


def check_existing(pages_by_doc: dict[str, list[dict]], metas: dict[str, dict],
                   *, strict: bool = False) -> list[str]:
    """校验 demo/ 现状：文件齐全、译文 sha256/页数/complete 与真库源数据一致。"""
    problems: list[str] = []
    for spec in PAPERS:
        doc_id = f"{spec['domain']}/{spec['paper_id']}"
        pdir = DEMO / "papers" / spec["domain"] / spec["paper_id"]
        for fn in PAPER_FILES:
            if not (pdir / fn).is_file():
                problems.append(f"demo 缺 {pdir / fn}")
        if (pdir / "meta.json").is_file():
            meta = json_load(pdir / "meta.json")
            for k, v in (spec.get("meta_patch") or {}).items():
                if str(meta.get(k)) != str(v):
                    problems.append(f"{pdir / 'meta.json'}: {k}={meta.get(k)!r} 期望 {v!r}")
        # ref.bib / note.md 必须与 meta 口径一致（demo 内部自洽，见 tests/test_v151_demo.py）
        patch = spec.get("meta_patch") or {}
        if patch.get("bibkey") and (pdir / "ref.bib").is_file():
            ref = (pdir / "ref.bib").read_text(encoding="utf-8")
            if f"@misc{{{patch['bibkey']}" not in ref:
                problems.append(f"{pdir / 'ref.bib'}: bibkey 与 meta 口径不一致")
            if patch.get("year") is not None and f"year = {{{patch['year']}}}" not in ref:
                problems.append(f"{pdir / 'ref.bib'}: year 与 meta 口径不一致")
        if patch.get("bibkey") and (pdir / "note.md").is_file():
            note = (pdir / "note.md").read_text(encoding="utf-8")
            fm = note.split("---", 2)[1] if note.startswith("---") else ""
            if str(patch.get("year")) not in ("", "None") and f"year: {patch['year']}" not in fm:
                problems.append(f"{pdir / 'note.md'}: frontmatter year 与 meta 口径不一致")
            if f"bibkey: {patch['bibkey']}" not in fm:
                problems.append(f"{pdir / 'note.md'}: frontmatter bibkey 与 meta 口径不一致")
            if patch.get("title") and f"title: {patch['title']}" not in fm:
                problems.append(f"{pdir / 'note.md'}: frontmatter title 与 meta 口径不一致")
        dtdir = DEMO / "data" / "translations" / f"{spec['domain']}__{spec['paper_id']}"
        for page in pages_by_doc[doc_id]:
            dst = dtdir / page["file"]
            if not dst.is_file():
                problems.append(f"demo 缺译文页 {dst}")
                continue
            if sha256(dst) != page["sha256"]:
                problems.append(f"{dst}: sha256 与真库源文件不一致")
            obj = json_load(dst)
            if obj.get("complete") is not True:
                problems.append(f"{dst}: complete != true")
    if strict:
        man = DEMO / "translation-manifest.json"
        if not man.is_file():
            problems.append(f"缺 {man}")
        else:
            m = json_load(man)
            if m.get("page_count_total") != sum(len(v) for v in pages_by_doc.values()):
                problems.append(f"{man}: page_count_total 与页数不符")
            listed = {e["doc_id"]: len(e["files"]) for e in m.get("papers") or []}
            for spec in PAPERS:
                doc_id = f"{spec['domain']}/{spec['paper_id']}"
                if listed.get(doc_id) != spec["translation_pages"]:
                    problems.append(f"{man}: {doc_id} 页数 {listed.get(doc_id)} "
                                    f"!= {spec['translation_pages']}")
    if not problems:
        print("✓ demo 现状校验通过：3 篇论文文件齐全；译文页数/sha256/complete 与真库源一致")
    return problems


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="同步/校验 zjnote 离线包 demo 数据（只复制，不生成）")
    ap.add_argument("--check", action="store_true", help="只校验 demo/ 与真库源数据一致（不写文件）")
    args = ap.parse_args(argv)
    return sync(check_only=args.check)


if __name__ == "__main__":
    raise SystemExit(main())
