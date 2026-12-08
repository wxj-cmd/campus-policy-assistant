"""分级意图决策：规则 → 语义校验 → 大模型深度分析。

三级分工与"为什么是三级"：
- **L1 规则**（零耗时，覆盖约 80%）：连接词 + 主题词 + 长度即可定性，绝大多数
  提问不需要模型参与。代价是规则有盲区（口语化表述、隐含多诉求）。
- **L2 语义校验**（一次本地向量，约 10ms）：只在规则想拆多意图时启用，用余弦
  相似度剔除"同一主题换个说法"的假拆分。没有它，"奖学金怎么申请，奖学金要
  什么条件"会被拆成两个意图，检索结果互相稀释。
- **L3 大模型**（数秒+成本）：仅当前两级都无法定性时调用（复杂问法、跨主题
  对比、隐含歧义）。输出由 ``schemas.IntentAnalysis`` 做结构约束。

每级都返回 ``confidence`` 与 ``reason``，写进 trace 后能回答"这条为什么这样
路由"，而不是只能看一个通道名。
"""
import logging
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

from backend.constants import IntentType
from backend.services.intent.rules import RuleEngine
from backend.services.intent.schemas import IntentAnalysis

logger = logging.getLogger(__name__)

# 判定来自哪一级，落进 trace 的 route_reason，便于统计各级命中率
TIER_RULES = "L1_rules"
TIER_LLM = "L3_llm"
TIER_FALLBACK = "fallback"

# 各档经验置信度：规则能确定的给高，兜底路径给低，便于管理端按阈值筛可疑路由
CONF_MULTI_INTENT = 0.9
CONF_VAGUE = 0.85
CONF_SIMPLE = 0.9
CONF_COMPLEX_FALLBACK = 0.4
CONF_LLM = 0.75


@dataclass
class IntentDecision:
    """一次路由决策的完整结论。"""

    intent_type: IntentType
    confidence: float
    reason: str
    tier: str = TIER_RULES
    intents: List[Dict[str, Any]] = field(default_factory=list)
    is_simple: bool = False
    # 非空表示走了降级路径，上层据此给 trace 打 FALLBACK 标签
    fallback_reason: str = ""

    @property
    def use_fast_rag(self) -> bool:
        """快速 RAG 通道承接简单/多意图/宽泛三类；只有 COMPLEX 交 Agent。"""
        return self.intent_type != IntentType.COMPLEX

    def to_route_dict(self) -> Dict[str, Any]:
        """``QueryProcessor.route()`` 的返回结构（保留旧字段以兼容调用方）。"""
        return {
            "use_fast_rag": self.use_fast_rag,
            "is_simple": self.is_simple,
            "rule_intents": self.intents,
            "intent_type": self.intent_type.value,
            "confidence": self.confidence,
            "reason": self.reason,
            "tier": self.tier,
            "fallback_reason": self.fallback_reason,
        }


class IntentClassifier:
    """把规则与模型串成一条分级判定链。"""

    def __init__(self, engine: Optional[RuleEngine] = None) -> None:
        self.engine = engine if engine is not None else RuleEngine()

    # ---------- L1 ----------
    def _rule_degradation(self) -> str:
        """规则文件降级时返回原因，让 FALLBACK 标签能被触发。"""
        rules = self.engine.rules
        if not rules.degraded:
            return ""
        detail = "；".join(rules.errors[:2]) or "未知原因"
        return f"意图规则降级（{detail}）"

    def decide(self, query: str) -> IntentDecision:
        """L1 定性。不调模型、不写库，可在路由前同步调用。"""
        fallback = self._rule_degradation()

        intents = self.engine.detect_multi_intent(query)
        if intents:
            return IntentDecision(
                IntentType.MULTI_INTENT, CONF_MULTI_INTENT,
                f"规则拆出 {len(intents)} 个子句且主题不同，走分意图检索",
                TIER_RULES, intents, False, fallback,
            )

        if self.engine.detect_vague(query):
            return IntentDecision(
                IntentType.VAGUE, CONF_VAGUE,
                "仅给出宽泛主题词、未提具体诉求，走多方案覆盖",
                TIER_RULES, [], False, fallback,
            )

        if self.engine.is_simple_query(query):
            return IntentDecision(
                IntentType.SIMPLE, CONF_SIMPLE,
                "单一主题且信息完整，快速 RAG 单轮作答",
                TIER_RULES, [], True, fallback,
            )

        return IntentDecision(
            IntentType.COMPLEX, CONF_COMPLEX_FALLBACK,
            "未命中规则且主题不明，交 Agent 兜底",
            TIER_RULES, [], False, fallback,
        )

    # ---------- L3 ----------
    def build_analysis_messages(self, query: str, context_summary: str,
                                role: str) -> List[Dict[str, str]]:
        """按规则文件里的提示词模板构造消息。"""
        rules = self.engine.rules
        user_prompt = rules.analysis_prompt_template.format(
            role=role, query=query, context=context_summary or "无"
        )
        return [
            {"role": "system", "content": rules.analysis_system_prompt},
            {"role": "user", "content": user_prompt},
        ]

    async def analyze(self, query: str, context_summary: str, role: str,
                      llm_chat_func: Callable) -> Tuple[IntentAnalysis, str, str]:
        """调大模型做深度分析。

        Returns:
            (分析结果, 降级原因, 原始判定档位)。降级原因非空时上层应打 FALLBACK。
        """
        messages = self.build_analysis_messages(query, context_summary, role)
        text = ""
        try:
            async for token in llm_chat_func(messages, stream=False):
                text += token
        except Exception as exc:
            logger.warning("[INTENT] 大模型意图分析调用失败：%s", exc)
            return IntentAnalysis(), f"大模型意图分析调用异常（{type(exc).__name__}）", TIER_FALLBACK

        analysis, ok, error = IntentAnalysis.parse(text)
        if not ok:
            logger.warning("[INTENT] 大模型意图分析输出不可用：%s", error)
            return analysis, f"大模型意图分析输出不可解析（{error}）", TIER_FALLBACK

        return analysis, "", TIER_LLM
