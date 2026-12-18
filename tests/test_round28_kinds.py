"""第二十八轮（v1.29.0）P2：图内文字类型标注的判定表。

**表里每一条都是本库里真实出现过的原文**（来源：`data/diag/fig_kind_audit_all.tsv`），
不是编的例子。这么做的原因：`kind` 直接决定用户看到的口径——
`prose` 且没有中文 = "待补译"，其余 = "保留原文"。判错一句，口径就错一句。

三个曾经判错、被真实数据逼出来的分支：
* `SIMDRAM` / `PipeDRAM-Seq`：产品名后缀 `RAM` 曾经在词内部匹配 → 误判成 term；
* `deepseek-r1-temp-0.0`：词形不含数字时被拆成 `deepseek-r` + `temp-` 两个"散文词"；
* `fitness[i] = -acc`：等号左边是 `]` 时赋值正则没覆盖 → 误判成"待补译"。
"""
from __future__ import annotations

import pytest

CASES = [
    # ---- symbol：刻度、单位、编号、短缩写（本来就不该翻）
    ("mat 0", "symbol"),
    ("mat 2", "symbol"),
    ("B63", "symbol"),
    ("128 b", "symbol"),
    ("y [m]", "symbol"),
    ("x [m]", "symbol"),
    ("4", "symbol"),
    ("0000", "symbol"),
    ("A[0]", "symbol"),
    ("A[15]", "symbol"),
    ("SIMDRAM", "symbol"),
    ("PipeDRAM-Seq", "symbol"),
    ("pybind11 [9]", "symbol"),
    ("addr, data", "symbol"),
    ("cmp-cpy", "symbol"),
    ("2mm, 3mm, gmm, gs, cov", "symbol"),
    ("deepseek-r1-temp-0.0", "symbol"),
    ("qwen3-30b-a3b-thinking-2507-temp-1.0", "symbol"),
    ("", "symbol"),
    # ---- code：代码、配置、类型映射、SQL 片段、伪代码
    ("mat_3 mat_2 mat_1 mat_0", "code"),
    ("import numpy as np", "code"),
    ("def get_activation(code):", "code"),
    ("return names[int(round(code))]", "code"),
    ("config = struct( ...", "code"),
    ('"numPopulation", 100, ...', "code"),
    ('"designVariables": 5, "typeOfOptimisation": "CONTINUOUS', "code"),
    ("[result, Fitness]", "code"),
    ("opt.initialize(config)", "code"),
    ("set_fitness_function!(opt, rastrigin)", "code"),
    ("• Python dict → C++ ParameterClass", "code"),
    ("• Julia Function → C++ 回调", "code"),
    ("fitness[i] = -acc", "code"),
    (":numPopulation => 200, :maxGeneration => 500,", "code"),
    ("FROM sequenced_signals", "code"),
    ("GROUP BY base_addr, barrier_seq", "code"),
    ("barrier_seq,", "code"),
    ("Sa ← Icurrent_slack - base_slacks,al", "code"),
    # 两条是 P3 阶段从真实库里抓出来的漏网（QIEO p12 的代码行与注释行）：
    # `= (` 的右括号缺失导致被当成句子、行首 `#` 注释没规则命中。
    ("fitness[i] = (A * x.shape[1]", "code"),
    ('# "cpu" / "openmp" / "gpu"', "code"),
    # ---- math：LaTeX / 公式（保留原样，不进"待补译"）
    ("$f(\\mathbf{z}) = \\|X(\\exp10(\\mathbf{z}))$", "math"),
    ("from a single noisy trajectory. The true parameters are $\\theta^\\star = (1,2)$", "math"),
    # ---- term：专名/型号/产品名
    ("Python API", "term"),
    ("Julia API", "term"),
    ("MATLAB API", "term"),
    ("BOPHy (QIE0)", "term"),
    ("BQPhy\n(QIEO)", "term"),
    ("Optim\nNelderMead", "term"),
    ("Optim\nPSO", "term"),
    # ---- prose：真正的散文/短语（唯一计入"该翻未翻"）
    ("User Applications", "prose"),
    ("Thin Wrapper Layer (Data-Type Translation)", "prose"),
    ("Shared C++ Core — Single Source of Truth", "prose"),
    ("Algorithm Logic: QIP (rotation gates, Eq. 1), CIP (angle updates), "
     "Fitness evaluation, and convergence tracking", "prose"),
    ("log scale (dBm or dB).", "prose"),
    ("boundaries respectively [1].", "prose"),
]


@pytest.mark.parametrize("src,want", CASES)
def test_classify_text_kind(src, want):
    from zjnote.reading.figures import classify_text_kind
    assert classify_text_kind(src) == want, f"{src!r} 应判 {want}"


def test_prose_is_the_only_translatable_kind():
    """口径契约：只有 `prose` 计入"该翻未翻"。改这个契约要同时改前端状态行与 G1 门禁。"""
    from zjnote.reading.figures import classify_text_kind
    kinds = {classify_text_kind(s) for s, _ in CASES}
    assert kinds == {"symbol", "code", "math", "term", "prose"}
    assert all(classify_text_kind(s) != "prose" for s, k in CASES if k != "prose")


def test_annotate_is_idempotent_and_counts():
    from zjnote.reading.figures import annotate_text_kinds
    texts = [{"source": "User Applications"}, {"source": "mat 0"},
             {"source": "import numpy as np"}, {"source": "mat 1"}]
    c1 = annotate_text_kinds(texts)
    c2 = annotate_text_kinds(texts)          # 再跑一次，结果必须完全一致
    assert c1 == c2 == {"prose": 1, "symbol": 2, "code": 1}
    assert [t["kind"] for t in texts] == ["prose", "symbol", "code", "symbol"]


def test_has_cjk_matches_frontend_predicate():
    """前端 `rail.js` 用 `/[\u4e00-\u9fff]/` 数"已译"，后端必须同一口径。"""
    from zjnote.reading.figures import has_cjk
    assert has_cjk("芯片 3") and has_cjk("（数据）")
    assert not has_cjk("chip 3") and not has_cjk("") and not has_cjk(None)


def test_renderable_and_kind_are_independent():
    """两条轴不能互相污染：`renderable` 决定"画不画"，`kind` 决定"该不该翻"。"""
    from zjnote.reading.figures import classify_text_kind, renderable
    t = {"source": "User Applications", "snap": "words",
         "box_page": [0.1, 0.2, 0.3, 0.25]}
    assert renderable(t) is True
    assert classify_text_kind(t["source"]) == "prose"
    # 同样的文字，只要标成 merged（跨栏合并框）就不该画——但这不改变它的类型
    t2 = dict(t, merged=True)
    assert renderable(t2) is False
    assert classify_text_kind(t2["source"]) == "prose"
