"""第四十八轮 P4-G：子仓生成器（opensource/build_repos.py）的清单语义回归。

覆盖 P0-5 审计的三类问题：
  · T-06  `.generated.json` 同一 dst 多条记录 + 迁移源项双斜杠（`migrations//0001_init.sql`）；
  · 清单 sha 语义混用（未改写 = 源 sha / 改写 = 产物 sha）→ 现在单一 `dst_sha256` + 可选 `src_sha256`；
  · X-01  repos.yml python_requires 与主仓 requires-python 不同口径；G-03/G-04 homepage 的 `<org>` 占位。

全部为纯函数/只读断言：不生成子仓、不写主仓、不联网。
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
MOD_PATH = ROOT / "opensource" / "build_repos.py"


def _load_generator():
    """按文件路径加载生成器（opensource/ 不是包；注册到 sys.modules 供 dataclass 解析）。"""
    spec = importlib.util.spec_from_file_location("build_repos_r48", MOD_PATH)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


GEN = _load_generator()


# ---------------------------------------------------------------------------
# 1. 路径归一化（双斜杠 bug，T-06）
# ---------------------------------------------------------------------------

def test_norm_rel_single_slash_for_migrations():
    # 历史 bug：data 目录 src_rel 自带尾斜杠，再拼 "/" → `migrations//0001_init.sql`
    assert GEN.norm_rel("zjnote/core/migrations/", "0001_init.sql") == \
        "zjnote/core/migrations/0001_init.sql"
    joined = GEN.norm_rel("zjnote/core/migrations/", "0001_init.sql")
    assert "//" not in joined


@pytest.mark.parametrize("raw, want", [
    ("a//b///c", "a/b/c"),
    ("//a/b//", "a/b"),
    ("./a/./b", "a/b"),
    ("", ""),
    ("zjnote/reading/figure_vocab.bin", "zjnote/reading/figure_vocab.bin"),
])
def test_norm_rel_idempotent_and_clean(raw, want):
    got = GEN.norm_rel(raw)
    assert got == want
    assert GEN.norm_rel(got) == got          # 幂等
    assert not got.startswith("/") and not got.endswith("/")
    assert "//" not in got


# ---------------------------------------------------------------------------
# 2. 清单条目：同一 dst 只留一条 + 显式 kind
# ---------------------------------------------------------------------------

def test_record_file_dedupes_same_dst_last_wins():
    recs: dict[str, dict] = {}
    GEN.record_file(recs, dst="src/labs_core/__init__.py", kind=GEN.KIND_SOURCE,
                    dst_sha256="a" * 64, src="zjnote/core/__init__.py",
                    src_sha256="b" * 64, rewritten=True)
    # 生成器随后写包根 __init__.py（同一 dst，不同写法：双斜杠也要归一到同一键）
    GEN.record_file(recs, dst="src/labs_core//__init__.py", kind=GEN.KIND_GENERATED,
                    dst_sha256="c" * 64)

    assert list(recs) == ["src/labs_core/__init__.py"], "同一 dst 必须只有一条记录"
    rec = recs["src/labs_core/__init__.py"]
    assert rec["kind"] == GEN.KIND_GENERATED, "后写（最终产物）覆盖先写"
    assert rec["dst_sha256"] == "c" * 64
    assert "src" not in rec and "src_sha256" not in rec, "generated 条目不应留源文件字段"


def test_record_file_rejects_unknown_kind():
    with pytest.raises(ValueError):
        GEN.record_file({}, dst="a.py", kind="weird", dst_sha256="0" * 64)
    with pytest.raises(ValueError):
        GEN.record_file({}, dst="", kind=GEN.KIND_SOURCE, dst_sha256="0" * 64)


def test_ordered_records_is_sorted_by_dst():
    recs: dict[str, dict] = {}
    for dst in ("b.py", "a.py", "c/d.py"):
        GEN.record_file(recs, dst=dst, kind=GEN.KIND_GENERATED, dst_sha256="e" * 64)
    ordered = GEN.ordered_records(recs)
    assert [r["dst"] for r in ordered] == ["a.py", "b.py", "c/d.py"]


# ---------------------------------------------------------------------------
# 3. sha 语义单一：dst_sha256 是产物哈希，src_sha256 可选，sha256 只是别名
# ---------------------------------------------------------------------------

def test_sha_semantics_single_hashing(tmp_path):
    src = tmp_path / "zjnote_src.py"
    src.write_text("import zjnote.core\n", encoding="utf-8")
    product = tmp_path / "labs_src.py"
    product.write_text("import labs_core\n", encoding="utf-8")   # 改写后 != 源

    recs: dict[str, dict] = {}
    GEN.record_file(recs, dst="src/labs_core/a.py", kind=GEN.KIND_SOURCE,
                    dst_sha256=hashlib.sha256(product.read_bytes()).hexdigest(),
                    src=str(src), src_sha256=hashlib.sha256(src.read_bytes()).hexdigest(),
                    rewritten=True)
    rec = recs["src/labs_core/a.py"]
    # 唯一权威哈希 = 产物哈希，与源哈希可以不同（改写）
    assert rec["dst_sha256"] == hashlib.sha256(product.read_bytes()).hexdigest()
    assert rec["src_sha256"] == hashlib.sha256(src.read_bytes()).hexdigest()
    assert rec["dst_sha256"] != rec["src_sha256"]
    assert rec["rewritten"] is True
    # 兼容别名必须与权威字段同值（旧消费方 T-04 按 sha256 复算产物）
    assert rec["sha256"] == rec["dst_sha256"]


def test_sha_alias_matches_dst_for_all_kinds():
    recs: dict[str, dict] = {}
    for kind in GEN.KINDS:
        GEN.record_file(recs, dst=f"{kind}.bin", kind=kind, dst_sha256="f" * 64)
    for rec in recs.values():
        assert rec["sha256"] == rec["dst_sha256"]
        assert {"dst", "kind", "dst_sha256", "sha256"} <= set(rec)


# ---------------------------------------------------------------------------
# 4. 收集阶段去重：同一 dst 只生成一份计划；包根 __init__ 不由源文件产出
# ---------------------------------------------------------------------------

def _manifest():
    pytest.importorskip("yaml")            # 只有清单类测试需要 PyYAML
    return GEN.load_manifest()


def test_collect_files_has_no_duplicate_dst():
    manifest = _manifest()
    for repo in manifest["repos"]:
        plans = GEN.collect_files(repo, manifest)
        dsts = [GEN.norm_rel(str(p.dst)) for p in plans]
        assert len(set(dsts)) == len(dsts), f"labs-{repo['name']} 收集出重复 dst"
        assert all("//" not in d for d in dsts)


def test_root_init_not_collected_from_source():
    """包根 __init__.py 由生成器统一写；若同时收集源文件会产生同 dst 两条记录（T-06 主因）。"""
    manifest = _manifest()
    for repo in manifest["repos"]:
        for plan in GEN.collect_files(repo, manifest):
            rel = GEN.norm_rel(str(plan.dst))
            if rel == "__init__.py":
                pytest.fail(f"labs-{repo['name']} 从源文件收集了包根 __init__.py：{plan.src}")


# ---------------------------------------------------------------------------
# 5. 清单/主仓契约口径（X-01 / G-03 / G-04）
# ---------------------------------------------------------------------------

def test_python_requires_matches_main_pyproject():
    manifest = _manifest()
    main_req = GEN.read_main_requires_python()
    assert main_req == ">=3.11", f"主仓 requires-python 变了：{main_req!r}"
    assert manifest["meta"]["python_requires"] == main_req, \
        "repos.yml 的 python_requires 必须与主仓 pyproject requires-python 同口径（X-01）"
    assert GEN.manifest_problems(manifest) == []


def test_homepage_no_org_placeholder():
    manifest = _manifest()
    meta = manifest["meta"]
    assert meta["homepage"] == "https://github.com/CWave-007/zjnote"
    assert "<" not in meta["homepage"] and ">" not in meta["homepage"]
    for repo in manifest["repos"]:
        url = GEN.homepage_for(repo, meta)
        assert url == f"https://github.com/CWave-007/zjnote-labs-{repo['name']}", url
        assert not GEN._is_placeholder(url)


def test_manifest_problems_detects_drift():
    manifest = _manifest()
    bad = json.loads(json.dumps(manifest))          # 深拷贝，避免污染
    bad["meta"]["python_requires"] = ">=3.10"
    bad["meta"]["homepage"] = "https://github.com/<org>/zjnote"
    problems = GEN.manifest_problems(bad)
    assert any("python_requires" in p for p in problems)
    assert any("homepage" in p for p in problems)


def test_homepage_for_respects_repo_override():
    meta = {"homepage": "https://github.com/CWave-007/zjnote"}
    assert GEN.homepage_for({"name": "core", "pkg": "labs_core",
                             "homepage": "https://example.org/x/"}, meta) == "https://example.org/x"
    tpl_meta = dict(meta, subrepo_homepage="https://example.org/{name}")
    assert GEN.homepage_for({"name": "llm", "pkg": "labs_llm"}, tpl_meta) == "https://example.org/llm"


# ---------------------------------------------------------------------------
# 6. 指纹：source_commit/source_dirty 不参与 --check 判定（鸡生蛋字段）
# ---------------------------------------------------------------------------

def test_tree_digest_ignores_commit_and_dirty(tmp_path):
    (tmp_path / "labs-x").mkdir()
    p = tmp_path / "labs-x" / ".generated.json"
    p.write_text(json.dumps({"repo": "labs-x", "version": "1.0",
                             "source_commit": "aaa", "source_dirty": True,
                             "files": []}, ensure_ascii=False), encoding="utf-8")
    d1 = GEN.tree_digest(tmp_path)
    p.write_text(json.dumps({"repo": "labs-x", "version": "1.0",
                             "source_commit": "bbb", "source_dirty": False,
                             "files": []}, ensure_ascii=False), encoding="utf-8")
    d2 = GEN.tree_digest(tmp_path)
    assert d1 == d2, "source_commit/source_dirty 变化不应让 --check 报漂移"

    p.write_text(json.dumps({"repo": "labs-x", "version": "2.0",
                             "source_commit": "bbb", "source_dirty": False,
                             "files": []}, ensure_ascii=False), encoding="utf-8")
    assert GEN.tree_digest(tmp_path) != d2, "实质内容变化必须能被 --check 发现"


# ---------------------------------------------------------------------------
# 7. 已生成产物的一致性（只读；--check 之外的第二道网）
# ---------------------------------------------------------------------------

def _generated_metas():
    repos = ROOT / "opensource" / "repos"
    metas = []
    for path in sorted(repos.glob("*/.generated.json")):
        metas.append((path.parent.name, json.loads(path.read_text(encoding="utf-8"))))
    assert metas, "opensource/repos/*/.generated.json 缺失（先跑 build_repos.py）"
    return metas


def test_generated_manifests_have_no_duplicate_dst():
    for repo, meta in _generated_metas():
        dsts = [f["dst"] for f in meta["files"]]
        dup = sorted({d for d in dsts if dsts.count(d) > 1})
        assert not dup, f"{repo} 有重复 dst：{dup[:5]}"
        assert meta.get("schema_version") == 2, f"{repo} 清单还是旧 schema（未重跑生成器）"
        for rec in meta["files"]:
            assert rec["kind"] in GEN.KINDS
            assert rec["sha256"] == rec["dst_sha256"]
            if rec["kind"] != GEN.KIND_GENERATED:
                assert rec.get("src") and "//" not in rec["src"], f"{repo}:{rec['dst']} 源路径异常"


def test_generated_pyprojects_aligned_with_main():
    main_req = GEN.read_main_requires_python()
    for repo, _meta in _generated_metas():
        text = (ROOT / "opensource" / "repos" / repo / "pyproject.toml").read_text(encoding="utf-8")
        assert f'requires-python = "{main_req}"' in text, f"{repo} 的 requires-python 未对齐"
        assert "Homepage = \"https://github.com/CWave-007/zjnote" in text, f"{repo} 的 Homepage 未指向 zjnote"
        assert "<org>" not in text and "<" not in text.split("Homepage =", 1)[1].split("\n", 1)[0]
