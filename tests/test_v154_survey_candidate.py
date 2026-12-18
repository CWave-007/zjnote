"""v1.54.0：候选模式 provider.models 兼容回归（旧 AttributeError: 'list' object has no attribute 'get'）。"""
from __future__ import annotations

from zjnote.survey.compare import candidate_model


class _FakeSettings:
    def __init__(self, models, route_model="DeepSeek-V4.1-Flash"):
        self._models = models
        self._route_model = route_model

    def route(self, task):
        return {"profile": "nanhuinfer", "model": self._route_model}

    def provider(self, prof):
        return {"models": self._models}


def test_candidate_model_accepts_list_dict_str_and_empty():
    # 南湖/用户配置常见形态：models 是 list（旧代码当 dict .get → AttributeError）
    assert candidate_model(_FakeSettings(["DeepSeek-V4.1-Flash", "Kimi-K3"]), "nanhuinfer") == "DeepSeek-V4.1-Flash"
    assert candidate_model(_FakeSettings(["Kimi-K3"]), "nanhuinfer") == "Kimi-K3"
    # dict 形态
    assert candidate_model(_FakeSettings({"DeepSeek-V4.1-Flash": {}}), "nanhuinfer") == "DeepSeek-V4.1-Flash"
    # 逗号字符串
    assert candidate_model(_FakeSettings("Kimi-K3, DeepSeek-V4.1-Flash"), "nanhuinfer") == "DeepSeek-V4.1-Flash"
    # 空/缺 provider：回落路由模型
    assert candidate_model(_FakeSettings([]), "nanhuinfer") == "DeepSeek-V4.1-Flash"
    assert candidate_model(_FakeSettings(None), "nanhuinfer") == "DeepSeek-V4.1-Flash"
