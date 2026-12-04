"""路由决策测试：混合问题必须能触发多意图拆分，避免分意图检索成为死代码。"""
import numpy as np

from backend.services import query_processor as qp_module
from backend.services.query_processor import QueryProcessor


def _orthogonal_embed(text, **kwargs):
    """让相邻子句向量正交，模拟不同主题，绕过真实 embedding 服务。"""
    return np.array([1.0, 0.0] if "奖学金" in text else [0.0, 1.0])


def test_mixed_question_uses_fast_rag_with_intents(monkeypatch):
    monkeypatch.setattr(qp_module.embedder, "encode", _orthogonal_embed)
    decision = QueryProcessor().route("奖学金申请条件和转专业流程是什么？")
    assert decision["is_simple"] is False
    assert len(decision["rule_intents"]) == 2
    assert decision["use_fast_rag"] is True


def test_simple_question_uses_fast_rag_without_intents():
    decision = QueryProcessor().route("奖学金申请条件是什么")
    assert decision["is_simple"] is True
    assert decision["rule_intents"] == []
    assert decision["use_fast_rag"] is True


def test_vague_question_goes_to_agent(monkeypatch):
    monkeypatch.setattr(qp_module.embedder, "encode", _orthogonal_embed)
    # 宽泛词且无并列连接词 → 不可拆，应进 Agent
    decision = QueryProcessor().route("奖学金")
    assert decision["is_simple"] is False
    assert decision["rule_intents"] == []
    assert decision["use_fast_rag"] is False
