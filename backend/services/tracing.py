"""请求链路追踪：requestId 贯穿 + 结构化 trace + 异常标签自动生成。

为什么需要
----------
一次提问的可观测信息散落在多处：路由决策在 ``app.py``，检索命中在 ``vector_store``，
工具轨迹在 Agent 内存里（回答结束即丢），引用校验只打一行 warning。出问题只能靠
时间戳猜。本模块把一次问答收敛成一条 ``query_traces`` 记录，并自动打上异常标签，
使"为什么这条回答是错的"可回答。

设计边界
--------
1. **不引入 OpenTelemetry/Jaeger**：单机部署没有采集端，落库 + 管理端查询足够。
2. **追踪不影响业务**：``TRACE_ENABLED=false`` 时只跳过落库，路由与生成逻辑不变。
3. **requestId 显式传递**：流式响应的生成器在响应开始后才执行，contextvar 跨任务
   传播不可靠，因此 ``TraceBuilder`` 持有 request_id 并一路显式传参，同时用于日志。
4. **异常标签自动生成**：判定口径集中在 ``constants.ANOMALY_TAG_RULES``，此处只做
   判定，不做文案，避免两处口径漂移。
"""
import logging
import re
import time
import uuid
from contextvars import ContextVar
from typing import Any, Dict, List, Optional

from starlette.middleware.base import BaseHTTPMiddleware

from backend.config import LOW_RELEVANCE_SEMANTIC_SCORE, TRACE_ENABLED
from backend.constants import (
    SINGLE_TURN_CHANNELS,
    AnomalyTag,
    IntentType,
    RouteChannel,
    TraceStatus,
)

logger = logging.getLogger(__name__)


# ==================== requestId ====================
_REQUEST_ID: ContextVar[str] = ContextVar("request_id", default="")
_SAFE_ID = re.compile(r"[^A-Za-z0-9_-]")


def new_request_id() -> str:
    """生成 12 位 requestId：够短便于口头报障，碰撞概率可忽略。"""
    return uuid.uuid4().hex[:12]


def sanitize_request_id(raw: Optional[str]) -> str:
    """清洗外部传入的 X-Request-ID。

    客户端可以自定义这个头（方便把前端日志和后端对上），但不能让它注入换行或
    超长字符串污染日志，因此只保留安全字符并截断。
    """
    if not raw:
        return new_request_id()
    cleaned = _SAFE_ID.sub("", str(raw))[:32]
    return cleaned or new_request_id()


def get_request_id() -> str:
    """当前上下文的 requestId；不在请求内时返回 "-"，日志可读。"""
    return _REQUEST_ID.get() or "-"


class RequestIdMiddleware(BaseHTTPMiddleware):
    """为每个请求生成/透传 requestId，写入 contextvar 并回显到响应头。

    回显 ``X-Request-ID`` 是为了让用户报障时能直接提供这个号，管理端据此查 trace。
    """

    async def dispatch(self, request, call_next):
        request_id = sanitize_request_id(request.headers.get("X-Request-ID"))
        token = _REQUEST_ID.set(request_id)
        request.state.request_id = request_id
        try:
            response = await call_next(request)
        except Exception:
            logger.exception("请求处理失败 requestId=%s path=%s", request_id, request.url.path)
            raise
        finally:
            _REQUEST_ID.reset(token)
        response.headers["X-Request-ID"] = request_id
        return response


class RequestIdLogFilter(logging.Filter):
    """把 requestId 注入每条日志记录，日志格式里用 %(request_id)s 引用。"""

    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = get_request_id()
        return True


def install_request_id_logging() -> None:
    """给根 logger 的所有 handler 挂上过滤器（幂等，可重复调用）。"""
    for handler in logging.getLogger().handlers:
        if not any(isinstance(f, RequestIdLogFilter) for f in handler.filters):
            handler.addFilter(RequestIdLogFilter())


# ==================== 意图类型映射 ====================
_PROCESSED_TO_INTENT = {
    "direct": IntentType.SIMPLE,
    "multi_intent": IntentType.MULTI_INTENT,
    "multi_scheme": IntentType.VAGUE,
    "clarify": IntentType.COMPLEX,
}


def intent_type_from_processed(processed_type: str) -> str:
    """把 ``QueryProcessor.process()`` 的返回类型映射成 ``IntentType``。"""
    return _PROCESSED_TO_INTENT.get(processed_type, IntentType.SIMPLE).value


# ==================== 异常标签判定 ====================
class AnomalyDetector:
    """按 ``constants.ANOMALY_TAG_RULES`` 的口径给 trace 打标签。

    判定只读 trace 字段，不做额外 IO——保证在回答收尾的同一事务里能算完。
    """

    @staticmethod
    def detect(trace: "TraceBuilder") -> List[AnomalyTag]:
        tags: List[AnomalyTag] = []
        reasons: List[str] = []

        # 1. 幻觉引用：模型引用了知识库中不存在的文件
        if trace.citation_unknown:
            tags.append(AnomalyTag.HALLUCINATED_CITATION)
            reasons.append(f"未验证引用 {len(trace.citation_unknown)} 处")

        # 2. 无上下文：检索一条都没命中，走了无依据兜底
        if trace.outcome == "no_context":
            tags.append(AnomalyTag.NO_CONTEXT)
            reasons.append("检索 0 命中，返回无依据兜底话术")

        # 3. 相关性低：语义 top-1 低于阈值（只对真正作答的链路判定；
        #    追问/转人工本来就没打算靠检索回答，标低相关是噪音）。
        #    图谱已定位到文件时也不标：关系型问题（"学生处发布了哪些文件"）的文字
        #    与文档正文相似度天然很低，但它有结构化证据，标低相关是假警报。
        score = trace.top_semantic_score
        structural_hit = bool(trace.graph_hits)
        if (trace.outcome == "answer" and score is not None
                and not structural_hit
                and score < LOW_RELEVANCE_SEMANTIC_SCORE):
            tags.append(AnomalyTag.LOW_RELEVANCE)
            reasons.append(f"语义 top-1={score:.3f} < {LOW_RELEVANCE_SEMANTIC_SCORE}")

        # 4. 工具失败
        if trace.tool_errors:
            tags.append(AnomalyTag.TOOL_FAILURE)
            reasons.append(f"{len(trace.tool_errors)} 次工具异常")

        # 5. 降级
        if trace.fallback_reason:
            tags.append(AnomalyTag.FALLBACK)
            reasons.append(f"降级原因：{trace.fallback_reason}")

        # 6. 意图误判（只对真正作答的链路判定；追问/转人工不构成误路由）
        if trace.outcome == "answer" and trace.channel == RouteChannel.AGENT.value and trace.tool_used is False:
            tags.append(AnomalyTag.MISROUTE)
            reasons.append("进入 Agent 通道却未调用任何工具（过度路由）")
        elif (
            trace.outcome == "answer"
            and trace.channel in SINGLE_TURN_CHANNELS
            and trace.is_simple is False
            and trace.intent_type == IntentType.SIMPLE.value
            and not trace.intents
        ):
            tags.append(AnomalyTag.MISROUTE)
            reasons.append("规则判定为非简单问题，却走了单轮快速 RAG（路由不足）")

        trace.anomaly_reasons = reasons
        # 去重但保持常量里的声明顺序，便于管理端稳定展示
        ordered = [tag for tag in AnomalyTag if tag in set(tags)]
        return ordered


# ==================== trace 构造 ====================
class TraceBuilder:
    """一次问答的追踪记录，随链路推进逐段填充，最后一次性落库。

    字段与 ``query_traces`` 表列一一对应（见 ``to_row``）。
    """

    def __init__(
        self,
        *,
        request_id: str,
        question: str,
        user_id: Optional[int] = None,
        username: str = "",
        role: str = "",
        conversation_id: Optional[int] = None,
    ) -> None:
        self.request_id = request_id
        self.question = question
        self.user_id = user_id
        self.username = username
        self.role = role
        self.conversation_id = conversation_id

        self.channel: str = ""
        self.route_reason: str = ""
        self.intent_type: str = ""
        # 意图判定的置信度与依据：只有通道名无法复盘"为什么这么路由"
        self.intent_confidence: Optional[float] = None
        self.intent_reason: str = ""
        self.is_simple: Optional[bool] = None
        self.intents: List[Dict[str, Any]] = []

        self.retrieved_count: int = 0
        self.sources: List[str] = []
        self.top_semantic_score: Optional[float] = None
        self.graph_hits: List[Dict[str, Any]] = []

        self.tool_actions: List[str] = []
        self.tool_errors: List[str] = []
        self.tool_used: Optional[bool] = None

        self.citation_valid: List[str] = []
        self.citation_unknown: List[str] = []

        self.fallback_reason: str = ""
        self.anomaly_tags: List[AnomalyTag] = []
        self.anomaly_reasons: List[str] = []
        self.status: TraceStatus = TraceStatus.STARTED
        # 结果形态：answer / clarify / escalate / refuse / no_context / error
        # 用于区分「答了但没依据」和「主动追问」，避免澄清回复被误标 NO_CONTEXT
        self.outcome: str = ""
        self.error: str = ""

        self._started_at = time.perf_counter()
        self._finished = False

    # ---------- 分段记录 ----------
    def set_route(self, channel: RouteChannel, reason: str,
                  is_simple: Optional[bool] = None,
                  intents: Optional[List[Dict]] = None,
                  intent_type: str = "",
                  confidence: Optional[float] = None,
                  intent_reason: str = "") -> None:
        self.channel = channel.value
        self.route_reason = reason
        self.is_simple = is_simple
        if intents is not None:
            self.intents = intents
        if intent_type:
            self.intent_type = intent_type
        if confidence is not None:
            self.intent_confidence = float(confidence)
        if intent_reason:
            self.intent_reason = intent_reason

    def relabel_channel(self, channel: RouteChannel, reason: str) -> None:
        """只改写通道标签与原因，不动意图字段。

        图谱融合发生在意图路由**之后**：先按意图定通道，再看图上有没有命中。
        此时不能直接再调一次 ``set_route``——那会把 ``is_simple`` / ``intents``
        一起重置（``is_simple`` 是无条件赋值），trace 上就只剩"图谱通道"，
        看不出这次请求原本被判成了什么意图。
        """
        self.channel = channel.value
        self.route_reason = reason

    def set_retrieval(self, contexts: List[Dict], meta: Optional[Dict] = None) -> None:
        self.retrieved_count = len(contexts)
        self.sources = list(dict.fromkeys(
            ctx.get("metadata", {}).get("source", "") for ctx in contexts
        ))
        meta = meta or {}
        score = meta.get("semantic_top")
        if isinstance(score, (int, float)):
            self.top_semantic_score = float(score)
        # 图谱贡献单独记：出问题时才能分清"是向量没召回"还是"图谱选错文件"
        graph_hits = meta.get("graph_hits")
        if isinstance(graph_hits, list):
            self.graph_hits = graph_hits

    def set_agent(self, result: Dict) -> None:
        self.tool_actions = result.get("actions") or []
        self.tool_errors = result.get("tool_errors") or []
        self.tool_used = result.get("tool_used")
        if result.get("fallback_reason"):
            self.fallback_reason = result["fallback_reason"]

    def set_citation(self, citation: Dict) -> None:
        self.citation_valid = citation.get("known") or []
        self.citation_unknown = citation.get("unknown") or []

    # ---------- 收尾 ----------
    def finish(self, status: TraceStatus = TraceStatus.COMPLETED) -> Dict[str, Any]:
        """标记结束并返回可直接落库的行（含自动标签与耗时）。"""
        self.status = status
        self.anomaly_tags = AnomalyDetector.detect(self)
        self._finished = True
        return self.to_row()

    @property
    def finished(self) -> bool:
        return self._finished

    @property
    def latency_ms(self) -> int:
        return int((time.perf_counter() - self._started_at) * 1000)

    def to_row(self) -> Dict[str, Any]:
        return {
            "request_id": self.request_id,
            "user_id": self.user_id,
            "username": self.username,
            "role": self.role,
            "conversation_id": self.conversation_id,
            "question": self.question,
            "intent_type": self.intent_type,
            "intent_confidence": self.intent_confidence,
            "intent_reason": self.intent_reason,
            "channel": self.channel,
            "route_reason": self.route_reason,
            "is_simple": None if self.is_simple is None else int(self.is_simple),
            "intents": self.intents,
            "retrieved_count": self.retrieved_count,
            "sources": self.sources,
            "top_semantic_score": self.top_semantic_score,
            "tool_actions": self.tool_actions,
            "graph_hits": self.graph_hits,
            "citation_valid": self.citation_valid,
            "citation_unknown": self.citation_unknown,
            "anomaly_tags": [tag.value for tag in self.anomaly_tags],
            "anomaly_reasons": self.anomaly_reasons,
            "tool_errors": self.tool_errors,
            "fallback_reason": self.fallback_reason,
            "status": self.status.value,
            "outcome": self.outcome,
            "error": self.error,
            "latency_ms": self.latency_ms,
        }


def tracing_enabled() -> bool:
    return TRACE_ENABLED
