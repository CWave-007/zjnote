"""v1.53.11：大纲跨组重复论文自动归位（Windows 真机实测根因）+ 译文错误日志不写安装目录。"""
import json
from types import SimpleNamespace
from zjnote.survey import outline as O
from zjnote.reading import translate as T


class _FakeLLM:
    def __init__(self, payload):
        self.payload = payload

    def chat(self, *a, **k):
        return SimpleNamespace(text=json.dumps(self.payload, ensure_ascii=False))


def _sl():
    return {"slug": "col--demo", "collection": {"name": "Demo", "note": "", "prompt": ""},
            "papers": [{"ckey": "a", "title": "Paper A", "year": "2024", "tldr": "", "venue": ""},
                       {"ckey": "b", "title": "Paper B", "year": "2025", "tldr": "", "venue": ""},
                       {"ckey": "c", "title": "Paper C", "year": "2025", "tldr": "", "venue": ""}]}


def test_duplicate_paper_across_subtopics_is_repaired(tmp_path):
    llm = _FakeLLM({"narrative": "主线", "groups": [
        {"title": "组一", "problem": "p1", "keys": ["a", "b"], "leads": ["a"]},
        {"title": "组二", "problem": "p2", "keys": ["b", "c"], "leads": ["b", "c"]},
    ]})
    settings = SimpleNamespace(data_dir=str(tmp_path))
    out = O.build_outline(settings, _sl(), llm)
    assert out["source"] == "llm"
    assert out.get("_deduped") == 1
    assert out["groups"][0]["keys"] == ["a", "b"]
    assert out["groups"][1]["keys"] == ["c"] and out["groups"][1]["leads"] == ["c"]
    ok, problems = O.validate_outline(out, {"a", "b", "c"})
    assert ok, problems


def test_group_emptied_by_dedupe_is_dropped_and_leads_converge(tmp_path):
    llm = _FakeLLM({"narrative": "主线", "groups": [
        {"title": "组一", "problem": "p1", "keys": ["a"], "leads": ["a", "x"]},
        {"title": "组二", "problem": "p2", "keys": ["a"], "leads": ["a"]},
    ]})
    out = O.build_outline(SimpleNamespace(data_dir=str(tmp_path)), _sl(), llm)
    assert len(out["groups"]) == 1
    assert out["groups"][0]["keys"] == ["a"]
    assert out["groups"][0]["leads"] == ["a"]
    assert out.get("_deduped") == 1


def test_user_duplicate_is_still_rejected_by_validator():
    """归位只对 LLM 产出；用户手改的大纲重复仍由校验器报错（不静默改用户输入）。"""
    ok, probs = O.validate_outline_detailed({"groups": [
        {"title": "A", "keys": ["a"]}, {"title": "B", "keys": ["a"]}]}, {"a"})
    assert not ok
    assert any(p["kind"] == "dup_key" for p in probs)


def test_translate_error_log_writes_to_settings_data_dir(tmp_path):
    T._log_translate_error(source_target="en>zh", err="boom", settings=SimpleNamespace(data_dir=str(tmp_path)))
    log = tmp_path / "logs" / "translate_errors.log"
    assert log.is_file()
    assert "boom" in log.read_text(encoding="utf-8")
    assert not (tmp_path.parent / "data" / "logs" / "translate_errors.log").exists()
