"""第四十七轮 · 等价性护栏（G2 的 pytest 入口）

两层：
1. **快速层（默认跑）**：把 S4 检索 / S6 推荐 / S7c 内存登记表三类快照现场重算，与 golden 逐字段比对
   （约 3–5 s，足够挡住"顺手改了检索排序/推荐打分/缓存登记表"这类事故）。
2. **完整性层**：`tests/golden/round47/MANIFEST.json` 固定了九类快照的**基线 digest**；
   本测试断言磁盘上的 golden 与 MANIFEST 一致 —— 防止有人"为了让测试变绿"悄悄重取基线。

全量九类（含 S1 版面 24 页 / S2 分类 1460 / S3 引用 1460 / S5 综述 / S7a API / S7b CLI）由
`python3 scripts/round47_snapshot.py --check` 执行（约 160 s），是本轮每批必过的 G2 门。

公开 / 真库口径（v1.50.0·F07）
------------------------------
· **公开可跑（干净 checkout 即可，无真库无依赖）**：`test_golden_files_match_manifest` 与
  `test_snapshot_script_has_baseline_for_every_section` 只读 `tests/golden/round47/` 下的文件与
  MANIFEST，不调用 `round47_snapshot.py`、不碰 `data/index.sqlite` → 进 CI 主 job。
· **需真库（`@pytest.mark.real_library`）**：`test_fast_sections_equal_baseline` 现场重算 S4 检索 /
  S6 推荐 / S7c 登记表，`round47_snapshot.py` 必须读真实库（`papers/` + `data/index.sqlite`）才能重算；
  公开仓 / CI 里这些输入不存在 → 由 `-m "not real_library"` 显式排除（**skip ≠ pass**），
  本机补跑命令：
  `python3 -m pytest tests/test_round47_equivalence.py -q -m real_library`
  或 `python3 scripts/round47_snapshot.py --check --only s4,s6,s7`。
  v1.50.0 之前该测试无条件跑，导致 `pytest -m "not real_library"` 在干净 checkout 上因缺真库而红
  （F07 观察到的假红）；加 marker **只改运行口径，断言语义一字未动**。
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
GOLDEN = ROOT / "tests" / "golden" / "round47"
FAST_SECTIONS = "s4,s6,s7"


def _manifest() -> dict:
    p = GOLDEN / "MANIFEST.json"
    assert p.is_file(), f"缺基线清单：{p}（应先跑 round47_snapshot.py --take 并提交）"
    return json.loads(p.read_text(encoding="utf-8"))


def test_golden_files_match_manifest():
    """基线文件没被改动过（digest 与 MANIFEST 一致）。"""
    man = _manifest()
    assert man["sections"], "MANIFEST 里没有 sections"
    for name, meta in man["sections"].items():
        f = GOLDEN / f"{name}.json"
        assert f.is_file(), f"缺基线文件 {f.name}"
        got = json.loads(f.read_text(encoding="utf-8"))
        assert got.get("digest") == meta["digest"], f"{name} 的 digest 与 MANIFEST 不符（基线被改过？）"


@pytest.mark.real_library
def test_fast_sections_equal_baseline():
    """S4/S6/S7c 现场重算 == 基线（改坏检索/推荐/登记表立刻红）。

    需真库：`round47_snapshot.py` 的重算路径要读 `papers/` + `data/index.sqlite`。
    公开仓 / CI 用 `-m "not real_library"` 排除（显式 skip，不是通过）。
    """
    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "round47_snapshot.py"),
                        "--check", "--only", FAST_SECTIONS],
                       cwd=str(ROOT), capture_output=True, text=True, timeout=1800)   # 9p 慢盘 + 沙箱整库拷贝：S4 检索在冷缓存下实测 335–693 s，900 s 会假红（判据只看 digest，不改语义）
    tail = "\n".join((r.stdout or "").splitlines()[-25:])
    assert r.returncode == 0, f"快照比对失败：\n{tail}"


def test_snapshot_script_has_baseline_for_every_section():
    """九类基线必须齐全（少一类就等于那一类没护栏）。"""
    man = _manifest()
    need = {"s1_layout", "s2_classify", "s3_cite", "s4_retrieve", "s5_survey", "s6_recommend",
            "s7_api", "s7_cli", "s7_meminfo"}
    assert need <= set(man["sections"]), f"缺：{sorted(need - set(man['sections']))}"
