"""v1.50.0 · F07：公开 CI（干净 checkout + 无真库）可跑的 golden/manifest 完整性门。

病灶（本轮 F07 观察）：`tests/test_round47_equivalence.py::test_fast_sections_equal_baseline`
无条件现场重算 S4/S6/S7c，而 `scripts/round47_snapshot.py` 的重算路径**必须读真实库**
（`papers/` + `data/index.sqlite`，约 1.7 GB）→ 公开仓 / CI 上它必红。这类"红"不是产品缺陷，
但会把真信号淹掉，于是 CI 里被人为无视。

本文件把**公开可跑**的那半条护栏单独钉住，**只读文件、不调快照脚本、不碰真库、不联网、无第三方依赖**：

1. MANIFEST 自身形状：九类 section 齐全、digest 是 32 位十六进制、`source_commit` 形态正常；
2. golden 文件存在且**内容可重算**：`digest` 字段 == MANIFEST 记录的基线 digest，
   **且**与按 `scripts/round47_snapshot.py::sha()` 同一口径、由文件内 `items`/`shape`
  重算出的 digest 一致 —— 挡住"为了让测试变绿，同时改基线文件和 MANIFEST digest"的作弊；
3. 目录里没有**清单外的孤儿基线文件**（防止有人拿一个没进 MANIFEST 的文件冒充护栏）；
4. `scripts/round47_snapshot.py` 静态可编译（AST 解析，不执行），且九类 section 名与
   MANIFEST 的 key 对得上 —— 防止"快照器改了名字、MANIFEST 还是老名字"的静默脱钩。

真库重算（S4/S6/S7c 现场比对）保留在 `test_round47_equivalence.py` 的 `real_library` marker 里，
**不在这里伪造通过**：本文件全绿 ≠ G-GOLDEN 重算门通过，它只证明基线没被动过。
"""
from __future__ import annotations

import ast
import hashlib
import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
GOLDEN = ROOT / "tests" / "golden" / "round47"
SNAPSHOT_SCRIPT = ROOT / "scripts" / "round47_snapshot.py"

# 第四十七轮定义的九类基线（少一类就等于那一类没护栏）
EXPECTED_SECTIONS = {
    "s1_layout", "s2_classify", "s3_cite", "s4_retrieve", "s5_survey",
    "s6_recommend", "s7_api", "s7_cli", "s7_meminfo",
}

DIGEST_RE = re.compile(r"^[0-9a-f]{32}$")
COMMIT_RE = re.compile(r"^[0-9a-f]{7,40}$")


def _manifest() -> dict:
    p = GOLDEN / "MANIFEST.json"
    assert p.is_file(), f"缺基线清单：{p}（应先跑 round47_snapshot.py --take 并提交）"
    man = json.loads(p.read_text(encoding="utf-8"))
    assert isinstance(man, dict) and isinstance(man.get("sections"), dict), \
        "MANIFEST.json 缺 sections 字典（格式坏了）"
    return man


def _sha(obj) -> str:
    """与 `scripts/round47_snapshot.py::sha()` 逐字符同口径（改这里必须同步改那边）。"""
    return hashlib.sha256(json.dumps(obj, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()[:32]


# ---------------------------------------------------------------------------
# ① MANIFEST 形状
# ---------------------------------------------------------------------------

def test_manifest_has_every_section():
    """九类基线必须齐全（少一类就等于那一类没护栏）。"""
    man = _manifest()
    have = set(man["sections"])
    assert EXPECTED_SECTIONS <= have, f"MANIFEST 缺 section：{sorted(EXPECTED_SECTIONS - have)}"


def test_manifest_section_digests_are_well_formed():
    man = _manifest()
    bad = {name: meta.get("digest") for name, meta in man["sections"].items()
           if not isinstance(meta, dict) or not DIGEST_RE.match(str(meta.get("digest", "")))}
    assert not bad, f"这些 section 的 digest 不是 32 位十六进制：{bad}"


def test_manifest_provenance_fields_present():
    """`source_commit` / `taken_at` / `version` 是"基线从哪来"的溯源件，不许缺。"""
    man = _manifest()
    for key in ("source_commit", "taken_at", "version"):
        assert man.get(key), f"MANIFEST 缺 {key}（基线无法溯源）"
    assert COMMIT_RE.match(str(man["source_commit"])), \
        f"source_commit 不是 commit 哈希：{man['source_commit']!r}"


# ---------------------------------------------------------------------------
# ② golden 文件存在 + digest 与 MANIFEST 一致 + 内容可重算
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("name", sorted(EXPECTED_SECTIONS))
def test_golden_file_exists_and_digest_matches_manifest(name):
    """基线文件在、digest 与 MANIFEST 一致，且**能由文件内容重算出来**。"""
    man = _manifest()
    meta = man["sections"].get(name)
    assert meta is not None, f"MANIFEST 缺 {name}"
    f = GOLDEN / f"{name}.json"
    assert f.is_file(), f"缺基线文件 {f}（九类基线必须全部入库）"

    data = json.loads(f.read_text(encoding="utf-8"))
    assert isinstance(data, dict), f"{name}.json 不是对象"
    assert data.get("digest") == meta["digest"], (
        f"{name} 的 digest 与 MANIFEST 不符（基线被改过，或 MANIFEST 没跟着更新）"
        f"：文件 {data.get('digest')} / MANIFEST {meta['digest']}")

    # 反作弊：digest 必须能从文件正文重算出来（否则改文件+改清单就能一起"变绿"）。
    if "items" in data:
        payload = data["items"]
    elif isinstance(data.get("shape"), dict):
        payload = data["shape"]
    else:
        pytest.fail(f"{name}.json 既没有 items 也没有 shape，无法重算 digest（格式变了？）")
    assert _sha(payload) == data["digest"], (
        f"{name} 的 digest 与其内容对不上（digest 字段被单独改过？）")


# ---------------------------------------------------------------------------
# ③ 没有清单外的孤儿文件
# ---------------------------------------------------------------------------

def test_no_orphan_baseline_files():
    """`tests/golden/round47/` 里每个 section 文件都要有 MANIFEST 条目（反之亦然）。

    允许的非 section 文件：`MANIFEST.json`（清单本身）、`bench.json`（第四十七轮性能参考值，
    不入 digest、不参与比对，见文件内说明）。
    """
    man = _manifest()
    on_disk = {p.stem for p in GOLDEN.glob("*.json")} - {"MANIFEST", "bench"}
    declared = set(man["sections"])
    assert not (on_disk - declared), f"这些基线文件没进 MANIFEST（孤儿）：{sorted(on_disk - declared)}"
    assert not (declared - on_disk), f"MANIFEST 声明了但磁盘上没有：{sorted(declared - on_disk)}"


# ---------------------------------------------------------------------------
# ④ 快照器静态一致（不执行）
# ---------------------------------------------------------------------------

def test_snapshot_script_compiles():
    """`round47_snapshot.py` 至少语法可解析（CI 的 compileall 覆盖不到时也不漏）。"""
    assert SNAPSHOT_SCRIPT.is_file(), f"缺快照器 {SNAPSHOT_SCRIPT}"
    src = SNAPSHOT_SCRIPT.read_text(encoding="utf-8")
    ast.parse(src, filename=str(SNAPSHOT_SCRIPT))


def test_snapshot_script_sha_helper_unchanged():
    """本文件重算 digest 依赖 `sha()` 的口径；那边改了口径必须让这里红（而不是静默失配）。"""
    src = SNAPSHOT_SCRIPT.read_text(encoding="utf-8")
    tree = ast.parse(src, filename=str(SNAPSHOT_SCRIPT))
    fn = next((n for n in ast.walk(tree)
               if isinstance(n, ast.FunctionDef) and n.name == "sha"), None)
    assert fn is not None, "round47_snapshot.py 里找不到 sha()（重算口径失效）"
    body = ast.unparse(fn)
    for token in ("sort_keys=True", "separators=(',', ':')", "hexdigest()[:32]",
                  "ensure_ascii=False"):
        assert token in body, f"sha() 口径变了（缺 {token}）；本文件的 _sha() 需同步：\n{body}"


def test_snapshot_script_declares_all_sections():
    """快照器的 `SECTIONS` 映射必须覆盖 MANIFEST 的全部九类（名字脱钩=护栏空转）。"""
    src = SNAPSHOT_SCRIPT.read_text(encoding="utf-8")
    tree = ast.parse(src, filename=str(SNAPSHOT_SCRIPT))
    assign = next((n for n in tree.body
                   if isinstance(n, ast.Assign)
                   and any(isinstance(t, ast.Name) and t.id == "SECTIONS" for t in n.targets)),
                  None)
    assert assign is not None, "round47_snapshot.py 顶层找不到 SECTIONS 映射"
    mapping = ast.literal_eval(assign.value)
    assert isinstance(mapping, dict), "SECTIONS 不是字典字面量（口径变了，需更新本测试）"
    assert set(mapping) == EXPECTED_SECTIONS, (
        f"快照器 SECTIONS 的 key 与九类口径不符：多 {sorted(set(mapping) - EXPECTED_SECTIONS)} / "
        f"少 {sorted(EXPECTED_SECTIONS - set(mapping))}")
    declared = set(_manifest()["sections"])
    assert set(mapping) == declared, (
        f"快照器 SECTIONS 与 MANIFEST 的 key 脱钩：快照器多 {sorted(set(mapping) - declared)} / "
        f"MANIFEST 多 {sorted(declared - set(mapping))}")
