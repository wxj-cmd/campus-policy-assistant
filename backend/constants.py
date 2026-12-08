"""全局枚举：跨模块共享的离散值唯一来源。

为什么集中定义
--------------
意图类型、路由通道、异常标签、图谱实体/关系、链路状态会被路由、链路追踪、
知识图谱、管理端接口等多个模块同时引用。这些值一旦以字符串字面量散落在各处，
改名只能靠全文搜索，漏改不会被静态检查发现；集中成枚举后拼错直接
AttributeError，IDE 也能补全。

为什么继承 str
-------------
继承 ``str`` 后成员可直接写入 SQLite / JSON，读出来也能直接与成员做等值比较，
不需要在存储层做来回转换。

扩展方式
--------
加成员即可。业务代码用枚举成员比较而非字面量，新增成员不需要改分支逻辑；
``*_LABELS`` / ``*_RULES`` 只用于展示与文档，不参与判断。

**稳定性约定**：枚举值会被写入数据库（query_traces / audit_logs）并回传前端，
已上线的值只能新增、不可改名。改名等同于数据迁移。
"""
from enum import Enum, unique
from typing import Dict, FrozenSet


class _StrEnum(str, Enum):
    """统一 __str__ 返回 value。

    否则 f-string / 日志里会输出 ``IntentType.SIMPLE`` 这种带类名的噪音，
    写入 JSON 时也会有人误用 str() 而得到错误值。
    """

    def __str__(self) -> str:
        return self.value


# ==================== 意图识别 ====================
@unique
class IntentType(_StrEnum):
    """一次提问在路由层被判定的类型。

    与 ``QueryProcessor.process()`` 返回的 ``type`` 字段一一对应，便于 trace
    落库后按类型统计分布（例如"多少比例的问题走了 Agent"）。
    """

    SIMPLE = "simple"            # 单一主题、信息完整 → 快速 RAG 直达
    MULTI_INTENT = "multi_intent"  # 含多个主题 → 拆分后分意图检索
    VAGUE = "vague"              # 范围过宽（如只问"奖学金"）→ 多方案覆盖
    OUT_OF_SCOPE = "out_of_scope"  # 与知识库无关 → 拒答并引导
    COMPLEX = "complex"          # 需多步推理/对比 → 交 Agent


INTENT_TYPE_LABELS: Dict[IntentType, str] = {
    IntentType.SIMPLE: "简单问题",
    IntentType.MULTI_INTENT: "多意图问题",
    IntentType.VAGUE: "范围宽泛",
    IntentType.OUT_OF_SCOPE: "超出知识库范围",
    IntentType.COMPLEX: "复杂问题",
}


# ==================== 路由通道 ====================
@unique
class RouteChannel(_StrEnum):
    """请求最终走哪条链路。trace 的 ``channel`` 字段用它，不用裸字符串。"""

    FAST_RAG = "fast_rag"  # 检索 + 单轮生成
    AGENT = "agent"        # 工具调用多步循环
    GRAPH_RAG = "graph_rag"  # 图谱关系检索 + 单轮生成（关系型问题）
    CACHED = "cached"      # 命中回答缓存，未走检索


# 单轮检索生成类通道：都没有多步工具循环。判断"该走 Agent 却走了单轮"时必须
# 用这个集合而不是逐个比对 FAST_RAG——漏一个通道，误路由就永远查不出来。
SINGLE_TURN_CHANNELS: FrozenSet[str] = frozenset(
    {RouteChannel.FAST_RAG.value, RouteChannel.GRAPH_RAG.value}
)


# ==================== 链路追踪：异常标签 ====================
@unique
class AnomalyTag(_StrEnum):
    """一次问答的异常标签，用于在管理端快速筛出"答得不对"的记录。

    标签由 ``AnomalyDetector`` 在回答收尾时自动生成（可同时命中多个）。
    """

    HALLUCINATED_CITATION = "hallucinated_citation"  # 引用了知识库中不存在的文件
    NO_CONTEXT = "no_context"                        # 检索为空，回答无依据
    LOW_RELEVANCE = "low_relevance"                  # 命中文档与问题相关性过低
    TOOL_FAILURE = "tool_failure"                    # Agent 工具调用报错/超时
    FALLBACK = "fallback"                            # 降级（Agent 失败回退快速 RAG 等）
    MISROUTE = "misroute"                            # 意图误判（该进 Agent 的走了快速 RAG，或反之）


ANOMALY_TAG_LABELS: Dict[AnomalyTag, str] = {
    AnomalyTag.HALLUCINATED_CITATION: "幻觉引用",
    AnomalyTag.NO_CONTEXT: "无检索上下文",
    AnomalyTag.LOW_RELEVANCE: "检索相关性低",
    AnomalyTag.TOOL_FAILURE: "工具调用失败",
    AnomalyTag.FALLBACK: "链路降级",
    AnomalyTag.MISROUTE: "意图误判",
}

# 判定口径写在这里，管理端展示与文档"异常定位"部分可直接引用，避免口径漂移。
ANOMALY_TAG_RULES: Dict[AnomalyTag, str] = {
    AnomalyTag.HALLUCINATED_CITATION: "引用校验结果中存在 unknown 文档（非知识库文件）",
    AnomalyTag.NO_CONTEXT: "检索 0 命中，返回「未找到相关文档」兜底话术（outcome=no_context）",
    AnomalyTag.LOW_RELEVANCE: "语义 top-1 相似度低于 LOW_RELEVANCE_SEMANTIC_SCORE",
    AnomalyTag.TOOL_FAILURE: "Agent 工具调用抛出异常或超时",
    AnomalyTag.FALLBACK: "发生降级：Agent→快速RAG、图谱增强→纯向量、大模型分析→规则兜底",
    AnomalyTag.MISROUTE: "路由通道与问题复杂度不符，或子意图拆分结果与实际主题数不一致",
}


# ==================== 知识图谱 ====================
@unique
class EntityType(_StrEnum):
    """图谱实体类型，与 docs/KG_SCHEMA.md 第 2 节一一对应。

    展示名用成员名（``EntityType.POLICY.name`` == ``"POLICY"``），与文档记法一致。
    """

    POLICY = "policy"          # 政策文件，标识键 source（与切片 metadata 对齐）
    DEPARTMENT = "department"  # 发布部门
    TOPIC = "topic"            # 业务主题
    AUDIENCE = "audience"      # 适用对象
    CLAUSE = "clause"          # 关键条款
    DATE = "date"              # 时点（发布/施行/废止）


ENTITY_TYPE_LABELS: Dict[EntityType, str] = {
    EntityType.POLICY: "政策文件",
    EntityType.DEPARTMENT: "部门",
    EntityType.TOPIC: "主题",
    EntityType.AUDIENCE: "适用对象",
    EntityType.CLAUSE: "关键条款",
    EntityType.DATE: "时点",
}


@unique
class RelationType(_StrEnum):
    """图谱关系类型，与 docs/KG_SCHEMA.md 第 3 节一一对应。

    v1.1 新增两条：``RESPONSIBLE_BY``（责任部门）与 ``PUBLISHED_ON``（发布时点）。
    前者因为实测 127 份文件里落款发文机关绝大多数是「攀枝花学院」，区分度几乎为零，
    而用户真正要问的是「这事找谁」——答案在「由XX负责解释」句里；
    后者补上 Date 实体缺边的问题（原设计有 Date 节点却没有连边，图是断的）。
    """

    PUBLISHED_BY = "published_by"      # Policy → Department（发文机关）
    BELONGS_TO = "belongs_to"          # Policy → Topic
    APPLIES_TO = "applies_to"          # Policy → Audience
    BASED_ON = "based_on"              # Policy → Policy（依据/引用）
    SUPERSEDES = "supersedes"          # Policy → Policy（修订/替代）
    RESPONSIBLE_BY = "responsible_by"  # Policy → Department（负责解释/实施）
    PUBLISHED_ON = "published_on"      # Policy → Date
    HAS_CLAUSE = "has_clause"          # Policy → Clause（关键条款）


RELATION_LABELS: Dict[RelationType, str] = {
    RelationType.PUBLISHED_BY: "发布",
    RelationType.BELONGS_TO: "属于主题",
    RelationType.APPLIES_TO: "适用于",
    RelationType.BASED_ON: "依据/引用",
    RelationType.SUPERSEDES: "修订/替代",
    RelationType.RESPONSIBLE_BY: "负责解释",
    RelationType.PUBLISHED_ON: "发布于",
    RelationType.HAS_CLAUSE: "包含条款",
}


# ==================== 链路追踪：状态 ====================
@unique
class TraceStatus(_StrEnum):
    """一次问答在 trace 里的所处阶段，用于定位"卡在哪一步"。"""

    STARTED = "started"      # 已接收请求
    ROUTED = "routed"        # 路由决策完成
    RETRIEVED = "retrieved"  # 检索完成
    GENERATED = "generated"  # 生成完成
    COMPLETED = "completed"  # 落库完成（正常结束）
    FAILED = "failed"        # 任一步异常终止
