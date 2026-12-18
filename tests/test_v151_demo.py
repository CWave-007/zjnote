"""v1.51.0 · P2：demo 代表论文数据 + 离线包 demo 种子单测。

覆盖（全部离线、不联网、不写真库、不调用模型）：
  1. **demo 数据**（`opensource/offline/demo/`）：3 篇代表论文 PDF/meta/note/ref 齐全；
     meta 年份/标题/bibkey 已按用户确认口径修正；`ref.bib`/`note.md` 与 meta 一致；
  2. **全量译文**：15/59/53 页、每页 `complete=true`、页号连续、doc_id 匹配；
  3. **translation-manifest.json**：每篇页数、逐页 sha256（与文件字节一致）、complete、生成时间；
  4. **build_seeds（落盘）**：tmp 包里默认从 demo 复制 3 篇 + 127 页译文；`library/zjnote.json`
     带 `demo:true`、**只含 deepseek-official**、无任何密钥/密钥引用/南湖来源；包内无
     `.env`/`secrets.json`；README-种子库文案符合用户口径；
  5. **合成 fallback**：仅当 demo 缺失且显式允许时启用（种子配置回到旧口径 provider/routes 空）；
     正式构建（`build_seeds(..., strict=True)`，`assemble()` 默认）在 demo 缺失时**直接失败**；
  6. **校验器**：`seed_config_problems` 的 demo 语义（多来源/密钥/routes 非空 → 报错，旧口径不变）；
     `demo_seed_payload_problems` 能抓「缺页 / complete=false / sha 不一致」。

注意：测试**只读 `opensource/offline/demo/`（受控发布数据）**，不依赖个人真库的 `papers/`、
`data/translations/`（那些在 `.gitignore` 里，干净 clone 不存在）。
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import re
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
BUILDER = REPO / "opensource" / "offline" / "build_offline.py"
DEMO = REPO / "opensource" / "offline" / "demo"

# 三篇代表论文的 demo 口径（用户已确认）：译文页数 / 年份 / 标题 / bibkey
PAPERS = {
    "ml.attention/1706.03762": {
        "pages": 15, "pdf_pages": 15, "year": "2017",
        "title": "Attention Is All You Need", "bibkey": "1706.03762",
    },
    "ml.agent/2309.16609": {
        "pages": 59, "pdf_pages": 59, "year": "2023",
        "title": "Qwen Technical Report", "bibkey": "bai2023qwentechnicalreport",
    },
    "machine_learning/2412.19437": {
        "pages": 53, "pdf_pages": 53, "year": "2024",
        "title": "DeepSeek-V3 Technical Report", "bibkey": "deepseekai2024deepseekv3",
    },
}
PAPER_FILES = ("paper.pdf", "meta.json", "note.md", "ref.bib")


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def bo():
    return _load(BUILDER, "_v151_offline_builder")


def _sha256(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _demo_paper_dir(doc_id: str) -> Path:
    domain, pid = doc_id.split("/", 1)
    return DEMO / "papers" / domain / pid


def _demo_tr_dir(doc_id: str) -> Path:
    domain, pid = doc_id.split("/", 1)
    return DEMO / "data" / "translations" / f"{domain}__{pid}"


def _pages_of_tr_dir(doc_id: str) -> list[int]:
    d = _demo_tr_dir(doc_id)
    return sorted(int(p.stem[1:]) for p in d.glob("p*.json") if p.stem[1:].isdigit())


# ---------------------------------------------------------------------------
# 1. demo 论文数据（3 篇存在 + meta 修正 + ref/note 一致）
# ---------------------------------------------------------------------------

def test_demo_papers_present():
    assert DEMO.is_dir(), f"缺 demo 数据目录：{DEMO}"
    for doc_id in PAPERS:
        pdir = _demo_paper_dir(doc_id)
        for fn in PAPER_FILES:
            f = pdir / fn
            assert f.is_file(), f"缺 demo 论文文件：{f}"
        assert (pdir / "paper.pdf").stat().st_size > 1_000_000, f"{doc_id}: paper.pdf 不像真 PDF"
        meta = json.loads((pdir / "meta.json").read_text(encoding="utf-8"))
        domain, pid = doc_id.split("/", 1)
        assert meta["id"] == pid and meta["domain"] == domain
        assert meta["title"] == PAPERS[doc_id]["title"], f"{doc_id}: 标题口径不对"
        assert str(meta["year"]) == PAPERS[doc_id]["year"], f"{doc_id}: 年份口径不对"
        assert meta["bibkey"] == PAPERS[doc_id]["bibkey"], f"{doc_id}: bibkey 口径不对"
        assert "2026" not in str(meta["bibkey"]), f"{doc_id}: bibkey 里还带 2026"
        # 保留字段（用户口径：保留 arxiv/doi/authors 等）
        for k in ("authors", "arxiv", "doi"):
            assert k in meta, f"{doc_id}: meta 丢了 {k} 字段"
        assert meta["authors"], f"{doc_id}: authors 为空"


def test_demo_pdf_page_counts():
    """PDF 页数（pypdf 实测）：确认复制的是真 PDF 且与译文页数对得上。"""
    pypdf = pytest.importorskip("pypdf")
    for doc_id, want in PAPERS.items():
        pdf = _demo_paper_dir(doc_id) / "paper.pdf"
        n = len(pypdf.PdfReader(pdf).pages)
        assert n == want["pdf_pages"], f"{doc_id}: PDF 页数 {n} != {want['pdf_pages']}"
        # 译文页数不得超过 PDF 页数；Attention 的 15/15 已补齐可视化页译文（README/NOTICE 已声明）
        assert want["pages"] <= want["pdf_pages"]


def test_demo_ref_and_note_are_consistent_with_meta():
    """demo 副本里 ref.bib / note.md 的年份与 bibkey 必须跟 meta 一致（内部自洽）。"""
    for doc_id, want in PAPERS.items():
        pdir = _demo_paper_dir(doc_id)
        meta = json.loads((pdir / "meta.json").read_text(encoding="utf-8"))
        ref = (pdir / "ref.bib").read_text(encoding="utf-8")
        assert f"@misc{{{want['bibkey']}" in ref, f"{doc_id}: ref.bib 的 bibkey 与 meta 不一致"
        assert f"year = {{{want['year']}}}" in ref, f"{doc_id}: ref.bib 的年份与 meta 不一致"
        assert "2026" not in ref, f"{doc_id}: ref.bib 里还带 2026"
        note = (pdir / "note.md").read_text(encoding="utf-8")
        fm = note.split("---", 2)[1] if note.startswith("---") else ""
        assert re.search(rf"(?m)^year: {want['year']}$", fm), f"{doc_id}: note.md 年份与 meta 不一致"
        assert f"bibkey: {want['bibkey']}" in fm, f"{doc_id}: note.md bibkey 与 meta 不一致"
        assert f"title: {want['title']}" in fm, f"{doc_id}: note.md 标题与 meta 不一致"


# ---------------------------------------------------------------------------
# 2. 全量译文（页数 / complete / doc_id / 页号）
# ---------------------------------------------------------------------------

def test_demo_translations_page_counts():
    got = {doc_id: len(_pages_of_tr_dir(doc_id)) for doc_id in PAPERS}
    assert got == {doc_id: v["pages"] for doc_id, v in PAPERS.items()}, got
    assert sum(got.values()) == 127


def test_demo_translations_every_page_complete():
    for doc_id, want in PAPERS.items():
        d = _demo_tr_dir(doc_id)
        pages = _pages_of_tr_dir(doc_id)
        assert pages == list(range(1, want["pages"] + 1)), f"{doc_id}: 译文页号不连续/缺页：{pages}"
        for n in pages:
            obj = json.loads((d / f"p{n}.json").read_text(encoding="utf-8"))
            assert obj.get("complete") is True, f"{doc_id}/p{n}.json: complete != true"
            assert obj.get("page") == n, f"{doc_id}/p{n}.json: page 字段不对"
            assert obj.get("doc_id") == doc_id, f"{doc_id}/p{n}.json: doc_id 不对"
            assert not obj.get("pending_ids"), f"{doc_id}/p{n}.json: 仍有待处理块"


# ---------------------------------------------------------------------------
# 3. translation-manifest.json（页数 / 逐页 sha256 / complete / 生成时间）
# ---------------------------------------------------------------------------

def test_translation_manifest_matches_files():
    man_p = DEMO / "translation-manifest.json"
    assert man_p.is_file(), "缺 translation-manifest.json"
    man = json.loads(man_p.read_text(encoding="utf-8"))
    assert man.get("schema") == "zjnote-demo-translations/1"
    assert man.get("page_count_total") == 127
    assert man.get("target_language") == "zh" and man.get("source_language") == "en"
    assert man.get("generated_at"), "manifest 缺生成时间"
    assert re.match(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}", man["generated_at"]), man["generated_at"]
    by_doc = {e["doc_id"]: e for e in man.get("papers") or []}
    assert set(by_doc) == set(PAPERS), f"manifest 论文集合不对：{sorted(by_doc)}"
    for doc_id, want in PAPERS.items():
        entry = by_doc[doc_id]
        assert entry.get("pages") == want["pages"], f"{doc_id}: manifest 页数不对"
        assert entry.get("complete") is True
        assert entry.get("title") == want["title"]
        files = entry.get("files") or []
        assert len(files) == want["pages"], f"{doc_id}: manifest files 数与页数不一致"
        assert sorted(f["page"] for f in files) == list(range(1, want["pages"] + 1))
        for f in files:
            assert f.get("complete") is True
            path = _demo_tr_dir(doc_id) / f["file"]
            assert path.is_file(), f"{doc_id}: manifest 指向不存在的译文页 {f['file']}"
            assert _sha256(path) == f["sha256"], f"{doc_id}/{f['file']}: sha256 与 manifest 不一致"
            assert path.stat().st_size == f.get("bytes", path.stat().st_size)
            assert re.fullmatch(r"[0-9a-f]{64}", f["sha256"])


# ---------------------------------------------------------------------------
# 4. build_seeds：默认 demo（tmp 包；不写真库）
# ---------------------------------------------------------------------------

def test_build_seeds_demo_copies_three_papers_and_translations(bo, tmp_path):
    pkg = tmp_path / "zjnote-v1.51.0-offline"
    result = bo.build_seeds(pkg)
    assert result["mode"] == "demo", f"默认应走 demo 分支：{result}"
    assert result["papers"] == 3
    assert result["translation_pages"] == 127

    lib = pkg / "library"
    # 3 篇 × 4 文件
    for doc_id in PAPERS:
        domain, pid = doc_id.split("/", 1)
        pdir = lib / "papers" / domain / pid
        for fn in PAPER_FILES:
            assert (pdir / fn).is_file(), f"包内缺 {doc_id}/{fn}"
    # 127 页译文
    tr = sorted(lib.rglob("data/translations/*/p*.json"))
    assert len(tr) == 127
    # 复制后 sha 与 demo manifest 一致
    man = json.loads((DEMO / "translation-manifest.json").read_text(encoding="utf-8"))
    for entry in man["papers"]:
        domain = entry["doc_id"].split("/", 1)[0]
        d = lib / "data" / "translations" / f"{domain}__{entry['paper_id']}"
        for f in entry["files"]:
            assert _sha256(d / f["file"]) == f["sha256"], f"包内译文被改动：{entry['doc_id']}/{f['file']}"
    # 归属/来源声明与清单随包
    assert (lib / "PAPERS-NOTICE.md").is_file()
    assert (lib / "translation-manifest.json").is_file()
    assert (lib / "README-种子库.txt").is_file()


def test_build_seeds_demo_config_only_deepseek_without_keys(bo, tmp_path):
    pkg = tmp_path / "pkg"
    bo.build_seeds(pkg)
    lib = pkg / "library"
    cfg_text = (lib / "zjnote.json").read_text(encoding="utf-8")
    cfg = json.loads(cfg_text)
    assert cfg.get("demo") is True, "demo 种子必须带 demo:true 标记（产品据此过滤来源）"
    assert set(cfg.get("providers") or {}) == {"deepseek-official"}, cfg.get("providers")
    assert (cfg.get("routes") or {}) == {}, "demo 种子 routes 必须为空"
    p = cfg["providers"]["deepseek-official"]
    assert p.get("enabled") is True
    assert p.get("label") and p.get("base_url") and p.get("models")
    assert "api.deepseek.com" in p["base_url"]
    # 绝无密钥/密钥引用/南湖来源
    assert "api_key" not in cfg_text, "种子配置不得出现任何密钥字段"
    assert "secret" not in cfg_text.lower(), "种子配置不得出现密钥引用"
    assert "nanhuinfer" not in cfg_text and "南湖" not in cfg_text, "demo 不得出现南湖来源"
    assert not re.search(r"\bsk-[A-Za-z0-9_\-]{16,}", cfg_text)
    # 构建器内校验器（与 verify 同一组判据）必须放行
    assert bo.seed_config_problems("library/zjnote.json", cfg) == []


def test_build_seeds_demo_readme_and_no_secret_files(bo, tmp_path):
    pkg = tmp_path / "pkg"
    bo.build_seeds(pkg)
    lib = pkg / "library"
    readme = (lib / "README-种子库.txt").read_text(encoding="utf-8")
    assert "3 篇代表性论文" in readme
    assert "全量" in readme
    assert "DeepSeek 官方" in readme
    assert "Key" in readme               # 明确提示"需自己填 Key"
    # 生成物里不得有 .env / secrets.json / sqlite / pem（P2 口径）
    bad = [p for p in pkg.rglob("*")
           if p.is_file() and (p.name in {".env", "secrets.json"}
                               or p.suffix.lower() in {".sqlite", ".sqlite3", ".pem", ".key"})]
    assert bad == [], f"demo 包生成了密钥/本地库类文件：{bad}"


# ---------------------------------------------------------------------------
# 5. 合成 fallback：仅当 demo 缺失（默认仍必须 demo）
# ---------------------------------------------------------------------------

def test_build_seeds_synthetic_fallback_only_when_demo_missing(bo, tmp_path):
    pkg = tmp_path / "pkg"
    result = bo.build_seeds(pkg, demo_dir=tmp_path / "missing-demo")
    assert result["mode"] == "synthetic", f"demo 缺失（显式允许时）应退回合成种子：{result}"
    assert result["papers"] == len(bo.SEEDS) == 3
    assert result["translation_pages"] == 0
    lib = pkg / "library"
    metas = sorted((lib / "papers").rglob("meta.json"))
    assert len(metas) == 3
    # 合成种子是自造的 3 篇（含历史 synthetic doc_id），不是 demo 的 3 篇代表论文
    assert any("demo-paged-attention" in p.parent.name for p in metas)
    assert not (lib / "papers" / "ml.attention" / "1706.03762" / "meta.json").exists()
    cfg = json.loads((lib / "zjnote.json").read_text(encoding="utf-8"))
    assert not cfg.get("demo"), "合成 fallback 不应带 demo:true"
    assert cfg.get("providers") == {} and cfg.get("routes") == {}
    assert bo.seed_config_problems("library/zjnote.json", cfg) == []
    assert not (lib / "translation-manifest.json").exists()


# ---------------------------------------------------------------------------
# 6. 校验器：demo 语义（构建/verify 共用；失败即构建失败）
# ---------------------------------------------------------------------------

def test_seed_config_demo_semantics(bo):
    good = bo.demo_seed_config()
    assert bo.seed_config_problems("library/zjnote.json", good) == []

    extra = json.loads(json.dumps(good))
    extra["providers"]["nanhuinfer"] = {"label": "南湖", "base_url": "http://x/v1", "models": ["m"]}
    assert bo.seed_config_problems("x", extra), "demo 种子多出来源必须报错"

    keyed = json.loads(json.dumps(good))
    keyed["providers"]["deepseek-official"]["api_key_ref"] = "env:DEEPSEEK_API_KEY"
    assert bo.seed_config_problems("x", keyed), "demo 种子不得带 api_key_ref"

    keyed2 = json.loads(json.dumps(good))
    keyed2["providers"]["deepseek-official"]["api_key"] = "sk-" + "abcdefghijklmnopqrstuvwxyz"
    assert bo.seed_config_problems("x", keyed2), "demo 种子不得带明文密钥字段"

    routed = json.loads(json.dumps(good))
    routed["routes"] = {"ask": {"profile": "deepseek-official", "model": "deepseek-flash"}}
    assert bo.seed_config_problems("x", routed), "demo 种子 routes 必须为空"

    # 旧口径（非 demo 种子）保持不变：providers/routes 非空即报错，空则放行
    assert bo.seed_config_problems("x", {"providers": {}, "routes": {}}) == []
    assert bo.seed_config_problems("x", {"providers": {"deepseek-official": {}}})
    assert bo.seed_config_problems("x", []), "非对象配置必须报错（旧口径）"


def test_demo_payload_problems_catches_missing_and_incomplete(bo, tmp_path):
    pkg = tmp_path / "pkg"
    bo.build_seeds(pkg)
    lib = pkg / "library"
    assert bo.demo_seed_payload_problems(pkg) == []

    # ① 缺一页
    gone = lib / "data" / "translations" / "ml.agent__2309.16609" / "p5.json"
    gone.unlink()
    probs = bo.demo_seed_payload_problems(pkg)
    assert any("缺译文页" in p or "页数" in p for p in probs), probs

    # ② 页面仍在但 complete=false（sha 也会对不上）→ 必须报
    page = lib / "data" / "translations" / "ml.agent__2309.16609" / "p6.json"
    obj = json.loads(page.read_text(encoding="utf-8"))
    obj["complete"] = False
    page.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
    probs = bo.demo_seed_payload_problems(pkg)
    assert any("complete" in p or "sha256" in p for p in probs), probs

    # ③ 非 demo 包（普通种子）不做 demo 数据检查
    pkg2 = tmp_path / "pkg2"
    (pkg2 / "library").mkdir(parents=True)
    (pkg2 / "library" / "zjnote.json").write_text(
        json.dumps({"version": 1, "providers": {}, "routes": {}}), encoding="utf-8")
    assert bo.demo_seed_payload_problems(pkg2) == []


def test_demo_dataset_problems_detects_missing_demo(bo, tmp_path):
    assert bo.demo_dataset_problems() == [], "仓库内 demo 数据应完整"
    empty = tmp_path / "empty-demo"
    empty.mkdir()
    probs = bo.demo_dataset_problems(empty)
    assert probs, "空 demo 目录必须被识别为不完整（触发 fallback）"
    assert any("translation-manifest.json" in p for p in probs)


def test_build_seeds_strict_refuses_missing_demo(bo, tmp_path):
    """正式构建（assemble 默认 strict）在 demo 缺失时必须失败，不能悄悄退回合成种子。"""
    with pytest.raises(SystemExit) as ei:
        bo.build_seeds(tmp_path / "pkg", demo_dir=tmp_path / "missing-demo", strict=True)
    msg = str(ei.value)
    assert "demo 数据不完整" in msg and "--allow-synthetic-seed" in msg, msg
