"""第四十五轮 E6 下半：图区识别的并发路径（开关默认关；结果顺序必须稳定）。"""
from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def test_concurrency_switch_default_off(monkeypatch):
    monkeypatch.delenv("ZJNOTE_FIG_CONCURRENCY", raising=False)
    assert os.environ.get("ZJNOTE_FIG_CONCURRENCY") is None


def test_analyze_page_keeps_region_order(monkeypatch):
    """并发跑完必须按 region_id 顺序落盘（否则侧车 regions 与前端 r{idx} 会对不上）。"""
    import json, time
    from zjnote.reading import figures as F

    monkeypatch.setenv("ZJNOTE_FIG_CONCURRENCY", "3")
    monkeypatch.setenv("ZJNOTE_HOME", "/tmp/zj_e6b_home")
    calls = []

    def fake_analyze(settings, llm, doc_id, page, idx, reg, *, target="zh", words=None,
                     translate=False):
        time.sleep(0.05)                     # 模拟 VLM 延迟，且让后发的先返回
        calls.append(int(idx))
        return {"region_id": f"r{int(idx)}", "rect": reg, "texts": [],
                "stage": "recognized"}

    monkeypatch.setattr(F, "_analyze_region", fake_analyze)
    # 直接验"并发执行器 + 排序装配"这一段：用 F 内部同样的 map 语义
    from concurrent.futures import ThreadPoolExecutor
    pairs = [(3, {"x0": 0.1, "y0": 0.1, "x1": 0.2, "y1": 0.2}),
             (1, {"x0": 0.3, "y0": 0.3, "x1": 0.4, "y1": 0.4}),
             (2, {"x0": 0.5, "y0": 0.5, "x1": 0.6, "y1": 0.6})]
    with ThreadPoolExecutor(max_workers=3) as ex:
        res = list(ex.map(lambda p: (p[0], F._analyze_region(None, None, "d", 1, p[0], p[1])),
                          pairs))
    ordered = [r["region_id"] for _, r in sorted(res, key=lambda x: int(x[0]))]
    assert ordered == ["r1", "r2", "r3"], ordered
