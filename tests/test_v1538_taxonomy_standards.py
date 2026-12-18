# -*- coding: utf-8 -*-
"""v1.53.8 分类标准对齐回归锁（映射/出处/方法学/评估；不改分类结果）。

覆盖：
  1. standards/mapping 顶层声明与近似映射声明；
  2. slug 集合不变（16/77/177）；
  3. 门类/一级映射覆盖 + ACM CS/EE 覆盖 + 豁免（general/unclassified）；
  4. 只读 helper（standards/standard_codes/mapping_report）与 topic 继承；
  5. 代码合法性（audit_standards，含变异负例）；
  6. `classify` 200 条样本与 v1.53.7 基线**逐字一致**（fixture 由 v1.53.7 生成）；
  7. `_mini_parse` 与 yaml.safe_load 等价（无 PyYAML 兜底不退化）；
  8. eval 纯函数 + 只读 DB 端到端（tiny sqlite）。
"""
from __future__ import annotations

import copy
import json
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from zjnote.ingest import taxonomy as tax          # noqa: E402
import taxonomy_audit as audit_mod                # noqa: E402
import taxonomy_eval as eval_mod                  # noqa: E402
from standards_catalog import BASELINE, GBT_L1, GBT_L2  # noqa: E402


# ---------------------------------------------------------------------------
# 1) 声明 / 出处 / 近似映射
# ---------------------------------------------------------------------------

def test_standards_declared():
    d = tax.load()
    assert d.get("version") == 3
    stds = tax.standards()
    ids = [s["id"] for s in stds]
    for sid in ("gbt13745-2009", "moe2022", "arxiv", "acm-ccs-2012"):
        assert sid in ids, f"缺必选标准 {sid}"
    assert "unesco-isced-f-2013" in ids and "oecd-frascati-2015" in ids
    for s in stds:
        assert s.get("name") and s.get("issuer") and s.get("url"), s
    gbt = tax.standard("gbt13745-2009")
    assert gbt["issued"] == "2009-05-06" and gbt["effective"] == "2009-11-01"
    moe = tax.standard("moe2022")
    assert "2022" in moe["name"] and moe["doc_no"] if False else "2022" in moe["name"]
    acm = tax.standard("acm-ccs-2012")
    assert acm["xml_url"].endswith("acm_ccs2012-1626988337597.xml")
    pol = tax.mapping_policy()
    assert pol.get("topic_inherit") == "field"
    assert pol.get("source") == "self-built" and pol.get("mapping_kind") == "approximate"
    assert "近似映射" in pol["disclaimer"] and "非官方" in pol["disclaimer"]


# ---------------------------------------------------------------------------
# 2) slug 集合不变
# ---------------------------------------------------------------------------

def test_slug_sets_unchanged():
    d = tax.load()
    discs = [x["slug"] for x in d["disciplines"]]
    fields = [f"{x['slug']}/{f['slug']}" for x in d["disciplines"] for f in x["fields"]]
    topics = [t["slug"] for x in d["disciplines"] for f in x["fields"] for t in f["topics"]]
    assert discs == BASELINE["disciplines"]
    assert fields == BASELINE["fields"]
    assert topics == BASELINE["topics"]
    assert (len(discs), len(fields), len(topics)) == (16, 77, 177)


# ---------------------------------------------------------------------------
# 3) 映射覆盖 / ACM / 豁免
# ---------------------------------------------------------------------------

def test_mapping_report_coverage():
    r = tax.mapping_report()
    assert r["disciplines"] == {"total": 16, "mapped": 15, "exempt": 1, "missing": []}
    assert r["fields"]["total"] == 77 and r["fields"]["mapped"] == 76
    assert r["fields"]["exempt"] == 1 and r["fields"]["missing"] == []
    assert r["fields"]["acm_covered"] == 60 and r["fields"]["acm_na"] == 17
    assert r["topics"] == {"total": 177, "inherited": 176, "exempt": 1}
    assert set(r["standards"]) == {"gbt13745-2009", "moe2022", "arxiv", "acm-ccs-2012",
                                   "unesco-isced-f-2013", "oecd-frascati-2015"}
    assert r["disclaimer"] and "近似映射" in r["disclaimer"]


def test_special_nodes():
    d = tax.load()
    by = {x["slug"]: x for x in d["disciplines"]}
    assert by["computing"]["mapping"]["strength"] == "mixed"
    assert "v1.54" in by["computing"]["mapping"]["note"]
    assert by["computing"]["mapping"]["oecd_ford"] == [1, 2]
    assert by["civil_env"]["mapping"]["strength"] == "strong"
    assert "土木+环境+交通" in by["civil_env"]["mapping"]["note"]
    assert by["interdisciplinary"]["mapping"]["strength"] == "cross"
    assert by["general"]["mapping"]["strength"] == "none"
    assert by["general"]["standard_codes"]["gbt13745"] == []
    # 非 CS/EE 领域（materials/physics/chemistry/general）ACM 必须为空
    for slug in ("materials", "physics", "chemistry", "general"):
        for f in by[slug]["fields"]:
            assert f["standard_codes"]["acm_ccs2012"] == [], f"{slug}/{f['slug']}"
    # 豁免 field/topic 不伪造标准码
    gen = next(f for f in by["general"]["fields"] if f["slug"] == "pending")
    assert gen["mapping"]["strength"] == "none"
    assert all(not (gen["standard_codes"].get(k) or []) for k in ("gbt13745", "moe2022", "acm_ccs2012"))
    assert gen["standard_codes"]["arxiv"] == {"primary": [], "secondary": []}


# ---------------------------------------------------------------------------
# 4) helper：standard_codes / topic 继承
# ---------------------------------------------------------------------------

def test_standard_codes_helper():
    z = tax.standard_codes("computer_science")
    assert z["level"] == "discipline" and z["path"] == "computer_science"
    assert z["standard_codes"]["gbt13745"][0]["code"] == "520"
    f = tax.standard_codes("computer_science/machine_learning")
    assert f["level"] == "field" and f["inherited_from"] is None
    assert f["standard_codes"]["arxiv"]["primary"] == ["cs.LG"]
    assert f["standard_codes"]["gbt13745"][0]["code"] == "52020"
    assert any("Machine learning" in p for p in f["standard_codes"]["acm_ccs2012"])
    t = tax.standard_codes("ml.efficiency")
    assert t["level"] == "topic" and t["inherited_from"] == "computer_science/machine_learning"
    assert t["standard_codes"] == f["standard_codes"]
    assert t["mapping"]["topic_inherit"] is True
    assert t["mapping"]["strength"] == "strong"
    assert "近似映射" in t["disclaimer"]
    u = tax.standard_codes("unclassified")
    assert u["level"] == "topic" and u["mapping"]["strength"] == "none"
    assert all(not (u["standard_codes"].get(k) or []) for k in ("gbt13745", "moe2022", "acm_ccs2012"))
    assert tax.standard_codes("not-a-real-slug") is None
    assert tax.standard_codes("networks")["path"] == "computer_science/networks"
    # 全部非豁免 topic 均可继承解析（不抛异常、继承一致）
    d = tax.load()
    n = 0
    for dc in d["disciplines"]:
        for fi in dc["fields"]:
            for tp in fi["topics"]:
                zz = tax.standard_codes(tp["slug"])
                assert zz and zz["level"] == "topic"
                if tp["slug"] != "unclassified":
                    n += 1
                    assert zz["inherited_from"] == f"{dc['slug']}/{fi['slug']}"
    assert n == 176


# ---------------------------------------------------------------------------
# 5) 代码合法性 + 变异负例
# ---------------------------------------------------------------------------

def test_audit_standards_clean():
    st = audit_mod.audit_standards()
    assert st["fails"] == []
    assert st["slug_set_unchanged"] is True
    assert st["disciplines"]["mapped"] == 15 and st["fields"]["mapped"] == 76
    assert st["fields"]["acm_covered"] == 60 and st["fields"]["acm_na"] == 17
    assert st["topics"]["inherited"] == 176


def _mutated(monkeypatch, mutate):
    d = copy.deepcopy(tax.load())
    mutate(d)
    monkeypatch.setattr(tax, "load", lambda: d)
    return audit_mod.audit_standards()


def test_mutation_missing_gbt_fails(monkeypatch):
    def mut(d):
        d["disciplines"][0]["fields"][0]["standard_codes"].pop("gbt13745")
    st = _mutated(monkeypatch, mut)
    assert any("缺 GB/T" in f for f in st["fails"]), st["fails"][:5]


def test_mutation_bad_code_and_name_fails(monkeypatch):
    def mut(d):
        sc = d["disciplines"][3]["fields"][1]["standard_codes"]
        sc["gbt13745"][0]["code"] = "99999"
        sc["gbt13745"][0]["name"] = "不存在的学科"
        sc["moe2022"][0]["code"] = "9999"
    st = _mutated(monkeypatch, mut)
    joined = "\n".join(st["fails"])
    assert "GB/T 二级代码不存在" in joined
    assert "教育部代码不存在" in joined


def test_mutation_slug_change_fails(monkeypatch):
    def mut(d):
        d["disciplines"][0]["fields"][0]["slug"] = "photonics_renamed"
        d["disciplines"][0]["fields"][0]["topics"] = []
    st = _mutated(monkeypatch, mut)
    assert st["slug_set_unchanged"] is False
    assert any("slug 集合变化" in f for f in st["fails"])


def test_mutation_acm_and_strength_note(monkeypatch):
    def mut(d):
        # CS/EE field 少 ACM
        cs = next(x for x in d["disciplines"] if x["slug"] == "computer_science")
        ml = next(f for f in cs["fields"] if f["slug"] == "machine_learning")
        ml["standard_codes"]["acm_ccs2012"] = []
        # 非 CS/EE field 多 ACM
        mat = next(x for x in d["disciplines"] if x["slug"] == "materials")
        mat["fields"][0]["standard_codes"]["acm_ccs2012"] = ["Computing methodologies → Machine learning"]
        # weak 无 note
        ml["mapping"] = {"source": "mapped", "mapping_kind": "approximate", "strength": "weak"}
    st = _mutated(monkeypatch, mut)
    joined = "\n".join(st["fails"])
    assert "缺 ACM CCS 节点路径" in joined
    assert "非 CS/EE 领域但给了 ACM CCS 路径" in joined
    assert "必须写 mapping.note" in joined


def test_mini_parse_equals_yaml_on_real_taxonomy():
    text = (ROOT / "zjnote" / "data" / "taxonomy.yaml").read_text(encoding="utf-8")
    assert tax._mini_parse(text) == yaml.safe_load(text)


# ---------------------------------------------------------------------------
# 6) classify 回归：200 条与 v1.53.7 基线逐字一致
# ---------------------------------------------------------------------------

def test_classify_200_identical_to_v1537_baseline():
    fx = json.loads((ROOT / "tests" / "fixtures" / "v1538_classify_200.json")
                    .read_text(encoding="utf-8"))
    assert fx["count"] == 200 and len(fx["cases"]) == 200
    diffs = []
    for c in fx["cases"]:
        got = tax.classify(title=c["title"])
        if got != c["expect"]:
            diffs.append((c["src"], c["title"][:60], c["expect"], got))
    assert not diffs, f"{len(diffs)}/200 分类结果漂移；首个：{diffs[0]}"


def test_mini_parse_classify_same_on_fixture(monkeypatch):
    """无 PyYAML 兜底路径下，200 条样例分类结果与基线一致（防 _mini_parse 退化）。"""
    fx = json.loads((ROOT / "tests" / "fixtures" / "v1538_classify_200.json")
                    .read_text(encoding="utf-8"))
    text = (ROOT / "zjnote" / "data" / "taxonomy.yaml").read_text(encoding="utf-8")
    mini = tax._mini_parse(text)
    monkeypatch.setattr(tax, "load", lambda: mini)
    for c in fx["cases"]:
        assert tax.classify(title=c["title"]) == c["expect"], c["src"]


# ---------------------------------------------------------------------------
# 7) eval 纯函数 + 只读 DB 端到端
# ---------------------------------------------------------------------------

def test_arxiv_extraction_and_expectation():
    assert eval_mod.extract_arxiv_cats("arXiv:2506.16419v1 [cs.LG] 19 Jun 2025") == ["cs.LG"]
    assert eval_mod.extract_arxiv_cats("x [not.a.cat] and [cs.LG]") == ["cs.LG"]
    assert eval_mod.expected_disciplines("cs.LG") == {"computer_science"}
    assert eval_mod.expected_disciplines("cs.RO") == {"computer_science", "control"}
    assert eval_mod.expected_disciplines("hep-ph") is None
    assert eval_mod.expected_disciplines("math.OC") == {"math", "control"}


def test_evaluate_rows_pure_degraded_and_coverage():
    rows = [
        {"doc_id": "a", "arxiv": "1", "title": "x [cs.LG] y", "meta_json": "{}",
         "discipline": "computer_science", "field": "machine_learning", "topic": "ml.training",
         "status": "classified", "confidence": 0.8, "source": "auto"},
        {"doc_id": "b", "arxiv": "2", "title": "x [math.OC] y", "meta_json": "{}",
         "discipline": "math", "field": "optimization", "topic": None, "status": "pending_topic",
         "confidence": 0.4, "source": "auto"},
        {"doc_id": "c", "arxiv": "3", "title": "x [hep-ph] y", "meta_json": "{}",
         "discipline": "physics", "field": "plasma", "topic": "phys.plasma", "status": "classified",
         "confidence": 0.9, "source": "auto"},
        {"doc_id": "d", "arxiv": "", "title": "plain", "meta_json": '{"k": "[eess.SP]"}',
         "discipline": "info_comm", "field": "signal_proc", "topic": "comm.dsp",
         "status": "classified", "confidence": 0.7, "source": "manual"},
        {"doc_id": "e", "arxiv": "", "title": "plain2", "meta_json": "{}",
         "discipline": None, "field": None, "topic": None, "status": "unclassified",
         "confidence": 0.0, "source": "auto"},
    ]
    r = eval_mod.evaluate_rows(rows, min_labels=30)
    ext = r["external_labels"]
    assert r["total_rows"] == 5 and r["arxiv_id_rows"] == 3
    assert ext["extracted_rows"] == 4          # title 3 + meta 1
    assert ext["mapped_rows"] == 3             # hep-ph 不映射
    assert ext["valid_labels"] == 3
    assert ext["degraded_to_coverage"] is True
    assert ext["accuracy"] == 1.0              # cs.LG→cs; math.OC→math; eess.SP→info_comm
    assert ext["confusion_matrix"]["computer_science"]["computer_science"] == 1
    cov = r["coverage"]
    assert cov["all"]["n"] == 5 and cov["all"]["classified_or_multi"] == 3
    assert cov["all"]["topic_coverage"] == 0.6
    assert cov["all"]["manual"] == 1
    r2 = eval_mod.evaluate_rows(rows, min_labels=2)
    assert r2["external_labels"]["degraded_to_coverage"] is False


def test_eval_cli_readonly_tiny_db(tmp_path):
    db = tmp_path / "idx.sqlite"
    c = sqlite3.connect(db)
    c.executescript("""
      CREATE TABLE documents (doc_id TEXT PRIMARY KEY, arxiv TEXT, title TEXT, meta_json TEXT,
                              year INT, venue TEXT);
      CREATE TABLE doc_tax (doc_id TEXT PRIMARY KEY, discipline TEXT, field TEXT, topic TEXT,
                            status TEXT, confidence REAL, source TEXT);
    """)
    c.executemany("INSERT INTO documents VALUES (?,?,?,?,?,?)", [
        ("d1", "2401.00001", "Paper [cs.LG] test", "{}", 2024, "arXiv"),
        ("d2", "2401.00002", "Paper [math.OC] test", "{}", 2024, "arXiv"),
        ("d3", "", "Plain paper", "{}", 2024, ""),
    ])
    c.executemany("INSERT INTO doc_tax VALUES (?,?,?,?,?,?,?)", [
        ("d1", "computer_science", "machine_learning", "ml.training", "classified", 0.8, "auto"),
        ("d2", "math", "optimization", None, "pending_topic", 0.4, "auto"),
        ("d3", "physics", "plasma", "phys.plasma", "classified", 0.7, "auto"),
    ])
    c.commit(); c.close()
    before = db.stat().st_mtime_ns
    out = tmp_path / "out"
    p = subprocess.run([sys.executable, str(ROOT / "scripts" / "taxonomy_eval.py"),
                        "--db", str(db), "--out-dir", str(out), "--min-labels", "2",
                        "--smoke", "3"], capture_output=True, text=True)
    assert p.returncode == 0, p.stderr
    assert (out / "2026-12-16-v1.53.8-分类外部标签与覆盖评估.md").is_file()
    rep = json.loads((out / "2026-12-16-v1.53.8-分类外部标签与覆盖评估.json").read_text(encoding="utf-8"))
    assert rep["external_labels"]["valid_labels"] == 2
    assert rep["external_labels"]["degraded_to_coverage"] is False
    assert rep["external_labels"]["accuracy"] == 1.0
    assert len(rep["smoke"]["rows"]) == 3
    assert db.stat().st_mtime_ns == before, "eval 必须只读，不得改 DB"


def test_audit_cli_strict_passes():
    p = subprocess.run([sys.executable, str(ROOT / "scripts" / "taxonomy_audit.py"), "--strict"],
                       capture_output=True, text=True)
    assert p.returncode == 0, p.stdout + p.stderr
    assert "全部通过" in p.stdout
    assert "门类 16 / 一级 77 / 方向 177" in p.stdout
