"""路由决策测试。

三条硬约束（都来自实际踩过的坑）：
1. 混合问题必须能触发多意图拆分——否则分意图检索是死代码；
2. 宽泛问题必须走多方案覆盖——它同样曾经是不可达分支；
3. 简单问题不能被误判成复杂问题——否则 80% 的请求都要多等几秒。
"""
import numpy as np

from backend.services.intent import rules as intent_rules_module
from backend.services.query_processor import QueryProcessor


def _orthogonal_embed(text, **kwargs):
    """让相邻子句向量正交，模拟不同主题，绕过真实 embedding 服务。"""
    return np.array([1.0, 0.0] if "奖学金" in text else [0.0, 1.0])


def test_mixed_question_uses_fast_rag_with_intents(monkeypatch):
    monkeypatch.setattr(intent_rules_module.embedder, "encode", _orthogonal_embed)
    decision = QueryProcessor().route("奖学金申请条件和转专业流程是什么？")
    assert decision["is_simple"] is False
    assert len(decision["rule_intents"]) == 2
    assert decision["use_fast_rag"] is True
    assert decision["intent_type"] == "multi_intent"


def test_simple_question_uses_fast_rag_without_intents():
    decision = QueryProcessor().route("奖学金申请条件是什么")
    assert decision["is_simple"] is True
    assert decision["rule_intents"] == []
    assert decision["use_fast_rag"] is True
    assert decision["intent_type"] == "simple"


def test_vague_question_uses_fast_rag_for_multi_scheme(monkeypatch):
    """宽泛问题（只给主题词）应走快速 RAG 的多方案覆盖。

    历史坑：早先 is_simple=False 且拆不出多意图 → 直接进 Agent，
    导致 process() 里的 multi_scheme 分支永远执行不到。
    """
    monkeypatch.setattr(intent_rules_module.embedder, "encode", _orthogonal_embed)
    decision = QueryProcessor().route("奖学金")
    assert decision["is_simple"] is False
    assert decision["rule_intents"] == []
    assert decision["use_fast_rag"] is True
    assert decision["intent_type"] == "vague"


def test_route_result_carries_confidence_and_reason():
    """route 必须返回可落库的判定依据，否则 trace 里只有通道名，无法复盘。"""
    decision = QueryProcessor().route("转专业需要什么条件")
    assert 0.0 <= decision["confidence"] <= 1.0
    assert decision["reason"]
    assert decision["tier"] == "L1_rules"
