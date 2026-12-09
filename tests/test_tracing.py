"""链路追踪测试：requestId、异常标签判定、收尾事务原子性。"""
import threading

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend import database
from backend.constants import AnomalyTag, RouteChannel, TraceStatus
from backend.services.tracing import (
    RequestIdMiddleware, TraceBuilder, get_request_id, sanitize_request_id,
)


# ==================== requestId ====================
def test_sanitize_rejects_injection_and_keeps_safe_ids():
    assert sanitize_request_id("abc-123_XY") == "abc-123_XY"
    # 换行/空格/引号会被清掉，防止日志注入
    assert sanitize_request_id("bad id\nforged") == "badidforged"
    assert sanitize_request_id("x" * 100) == "x" * 32
    # 空值或全非法字符时重新生成，保证每条记录都有号
    assert len(sanitize_request_id("")) == 12
    assert len(sanitize_request_id("!!!你好")) == 12


def test_middleware_echoes_header_and_exposes_contextvar():
    app = FastAPI()
    app.add_middleware(RequestIdMiddleware)

    @app.get("/ping")
    def ping():
        return {"rid": get_request_id()}

    client = TestClient(app)

    # 前端可自带 requestId，便于前后端日志对齐
    res = client.get("/ping", headers={"X-Request-ID": "trace-abc"})
    assert res.headers["X-Request-ID"] == "trace-abc"
    assert res.json()["rid"] == "trace-abc"

    # 没带时自动生成，且响应头回显（用户报障时能提供这个号）
    res = client.get("/ping")
    assert len(res.headers["X-Request-ID"]) == 12

    # 请求结束后上下文被重置，不会串到下一个请求
    assert get_request_id() == "-"


# ==================== 异常标签判定 ====================
def _answer_trace(**kwargs) -> TraceBuilder:
    trace = TraceBuilder(request_id="rid", question="q")
    trace.set_route(RouteChannel.FAST_RAG, "规则判定为简单问题", True, [])
    trace.set_retrieval([{"metadata": {"source": "a.pdf"}}], {"semantic_top": 0.9})
    trace.outcome = "answer"
    for key, value in kwargs.items():
        setattr(trace, key, value)
    return trace


def test_clean_answer_has_no_anomaly():
    row = _answer_trace().finish()
    assert row["anomaly_tags"] == []


def test_hallucinated_citation_is_detected():
    trace = _answer_trace()
    trace.set_citation({"known": ["a.pdf"], "unknown": ["不存在.pdf"]})
    row = trace.finish()
    assert AnomalyTag.HALLUCINATED_CITATION.value in row["anomaly_tags"]


def test_no_context_only_when_outcome_is_no_context():
    trace = _answer_trace()
    trace.outcome = "no_context"
    assert AnomalyTag.NO_CONTEXT.value in trace.finish()["anomaly_tags"]


def test_clarify_without_docs_is_not_flagged_as_no_context():
    """澄清追问本来就不靠检索作答，标 NO_CONTEXT 是噪音（回归保护）。"""
    trace = TraceBuilder(request_id="rid", question="q")
    trace.set_route(RouteChannel.FAST_RAG, "复杂问题", False, [])
    trace.outcome = "clarify"
    assert AnomalyTag.NO_CONTEXT.value not in trace.finish()["anomaly_tags"]


def test_low_relevance_uses_semantic_score_not_rrf():
    trace = _answer_trace()
    trace.set_retrieval([{"metadata": {"source": "a.pdf"}}], {"semantic_top": 0.1})
    assert AnomalyTag.LOW_RELEVANCE.value in trace.finish()["anomaly_tags"]


def test_low_relevance_ignored_for_clarify():
    trace = _answer_trace()
    trace.set_retrieval([{"metadata": {"source": "a.pdf"}}], {"semantic_top": 0.1})
    trace.outcome = "clarify"
    assert AnomalyTag.LOW_RELEVANCE.value not in trace.finish()["anomaly_tags"]


def test_low_relevance_threshold_sits_in_measured_gap():
    """阈值必须落在实测空档内，否则标签要么永不触发、要么误伤正常题。

    30 道库内题的语义 top-1：最低 0.579（Q10「大创项目遵循什么原则？」），
    次低 0.622。取 0.62 只标记最弱的那一档；旧值 0.45 低于最低分，是死标签。
    数据来源：experiments/results/scope_calibration.json。
    """
    from backend.config import LOW_RELEVANCE_SEMANTIC_SCORE, OUT_OF_SCOPE_SEMANTIC_SCORE

    assert 0.579 < LOW_RELEVANCE_SEMANTIC_SCORE <= 0.622
    # 低相关阈值必须比越界阈值更宽松：越界是"拒答"，低相关只是"打标提醒"，
    # 否则会出现"能答但被判越界"的倒挂。
    assert LOW_RELEVANCE_SEMANTIC_SCORE > OUT_OF_SCOPE_SEMANTIC_SCORE


def test_low_relevance_fires_on_weak_but_answering_query():
    """带业务词的问题越界闸会放行（分数 0.60 < 0.59 不成立时仍作答），
    但证据确实弱，应打低相关标签——这正是把阈值从 0.45 提上来的目的。"""
    trace = _answer_trace()
    trace.set_retrieval([{"metadata": {"source": "a.pdf"}}], {"semantic_top": 0.60})
    assert AnomalyTag.LOW_RELEVANCE.value in trace.finish()["anomaly_tags"]


def test_low_relevance_silent_on_median_query():
    trace = _answer_trace()
    trace.set_retrieval([{"metadata": {"source": "a.pdf"}}], {"semantic_top": 0.705})
    assert AnomalyTag.LOW_RELEVANCE.value not in trace.finish()["anomaly_tags"]


def test_low_relevance_silent_when_graph_located_the_file():
    """关系型问题文字与正文天然不像，但图谱已定位到文件，标低相关是假警报。"""
    trace = _answer_trace()
    trace.set_retrieval(
        [{"metadata": {"source": "a.pdf"}}],
        {"semantic_top": 0.60, "graph_hits": [{"source": "a.pdf", "relation": "responsible_by"}]},
    )
    assert AnomalyTag.LOW_RELEVANCE.value not in trace.finish()["anomaly_tags"]


def test_tool_failure_and_fallback_are_detected():
    trace = _answer_trace()
    trace.tool_errors = ["search_policy: TimeoutError"]
    trace.fallback_reason = "function_calling_error: AttributeError"
    tags = trace.finish()["anomaly_tags"]
    assert AnomalyTag.TOOL_FAILURE.value in tags
    assert AnomalyTag.FALLBACK.value in tags


def test_misroute_over_routing():
    """进了 Agent 却一个工具都没调 → 过度路由。"""
    trace = TraceBuilder(request_id="rid", question="q")
    trace.set_route(RouteChannel.AGENT, "复杂问题", False, [])
    trace.set_agent({"actions": [], "tool_errors": [], "tool_used": False})
    trace.outcome = "answer"
    assert AnomalyTag.MISROUTE.value in trace.finish()["anomaly_tags"]


def test_misroute_under_routing():
    """规则判复杂却走单轮快速 RAG → 路由不足。"""
    trace = _answer_trace()
    trace.is_simple = False
    trace.intent_type = "simple"
    trace.intents = []
    assert AnomalyTag.MISROUTE.value in trace.finish()["anomaly_tags"]


def test_misroute_not_triggered_for_escalation():
    trace = TraceBuilder(request_id="rid", question="q")
    trace.set_route(RouteChannel.AGENT, "复杂问题", False, [])
    trace.set_agent({"actions": [], "tool_used": False})
    trace.outcome = "escalate"
    assert AnomalyTag.MISROUTE.value not in trace.finish()["anomaly_tags"]


def test_trace_row_shape():
    row = _answer_trace().finish(TraceStatus.COMPLETED)
    assert row["request_id"] == "rid"
    assert row["channel"] == "fast_rag"
    assert row["status"] == "completed"
    assert row["outcome"] == "answer"
    assert isinstance(row["latency_ms"], int)
    # 枚举必须落成裸字符串，否则写库/JSON 会带类名
    assert all(isinstance(tag, str) for tag in row["anomaly_tags"])


# ==================== 落库与事务 ====================
@pytest.fixture
def temp_db(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(database, "_pool", threading.local())
    database.init_database()
    user = database.create_user("t_user", "hash", "测试用户", "计算机学院")
    conv = database.create_conversation(user["id"], "新对话")
    yield user, conv
    conn = getattr(database._pool, "conn", None)
    if conn:
        conn.close()


def test_finalize_turn_writes_message_audit_trace_atomically(temp_db):
    user, conv = temp_db
    trace = TraceBuilder(request_id="req-1", question="转专业条件",
                         user_id=user["id"], username="t_user",
                         conversation_id=conv["id"])
    trace.set_route(RouteChannel.FAST_RAG, "规则判定为简单问题", True, [])
    trace.set_retrieval([{"metadata": {"source": "a.pdf"}}], {"semantic_top": 0.88})
    trace.set_citation({"known": ["a.pdf"], "unknown": ["编造.pdf"]})
    trace.outcome = "answer"

    database.finalize_turn(
        conversation_id=conv["id"],
        assistant_content="答复正文",
        sources=[{"source": "a.pdf"}],
        trace=trace.finish(),
        user_id=user["id"],
        username="t_user",
        audit_action="answer_generated",
        audit_detail={"citation_valid": ["a.pdf"]},
        new_title="转专业条件",
    )

    data = database.get_query_trace("req-1")
    assert data["trace"]["anomaly_tags"] == [AnomalyTag.HALLUCINATED_CITATION.value]
    assert data["trace"]["sources"] == ["a.pdf"]
    assert data["messages"][0]["content"] == "答复正文"
    assert data["messages"][0]["request_id"] == "req-1"
    assert data["audit_logs"][0]["action"] == "answer_generated"
    # 标题随同一次事务更新
    assert database.get_conversation(conv["id"])["title"] == "转专业条件"


def test_finalize_turn_rolls_back_on_failure(temp_db):
    """trace 写失败时，助手消息与审计日志必须一起回滚。"""
    user, conv = temp_db
    before = len(database.get_conversation_messages(conv["id"]))

    trace = TraceBuilder(request_id="req-2", question="q", user_id=user["id"])
    trace.outcome = "answer"
    row = trace.finish()
    row["request_id"] = None  # 触发 NOT NULL 约束失败

    with pytest.raises(Exception):
        database.finalize_turn(
            conversation_id=conv["id"],
            assistant_content="不该留下的消息",
            sources=[],
            trace=row,
            user_id=user["id"],
            username="t_user",
            audit_action="answer_generated",
        )

    assert len(database.get_conversation_messages(conv["id"])) == before


def test_list_and_count_anomalies(temp_db):
    user, conv = temp_db
    for rid, unknown in (("req-a", ["假.pdf"]), ("req-b", [])):
        trace = TraceBuilder(request_id=rid, question="q", user_id=user["id"])
        trace.set_route(RouteChannel.FAST_RAG, "简单问题", True, [])
        trace.set_retrieval([{"metadata": {"source": "a.pdf"}}], {"semantic_top": 0.9})
        trace.set_citation({"known": ["a.pdf"], "unknown": unknown})
        trace.outcome = "answer"
        database.add_query_trace(trace.finish())

    hits = database.list_query_traces(anomaly_tag=AnomalyTag.HALLUCINATED_CITATION.value)
    assert hits["total"] == 1
    # LIKE 必须精确匹配数组元素，不能把 misroute 匹配成 misroute_x
    assert database.list_query_traces(anomaly_tag="misroute")["total"] == 0
    assert database.count_anomaly_tags(days=7).get(
        AnomalyTag.HALLUCINATED_CITATION.value) == 1
