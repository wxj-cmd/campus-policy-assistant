"""智能查询处理器：编排层。

这里的职责**只有编排**——按顺序调用「预处理 → 规则定性 → （必要时）大模型深度
分析 → 构造提示词」，并决定返回哪一种处理类型。具体判定逻辑在
``backend/services/intent/``，词表在 ``backend/data/intent_rules.json``，
阈值在 ``backend/config.py``。这样改词表、调阈值、动判定、换编排互不牵连。

返回类型（``process()["type"]``）与 ``constants.IntentType`` 一一对应：
    direct       → SIMPLE         直接单轮作答
    multi_intent → MULTI_INTENT   分意图检索 + 分任务作答
    multi_scheme → VAGUE          多方案覆盖
    clarify      → COMPLEX        信息不足，主动追问
"""
from typing import Dict, List, Optional

from backend.services.intent import (
    InputPreprocessor,
    IntentClassifier,
    IntentDecision,
    OutOfScopeDetector,
    RuleEngine,
)
from backend.services.intent.task_generator import (
    build_multi_intent_prompt,
    build_multi_scheme_prompt,
)


class QueryProcessor:
    """智能查询处理器 - 编排入口。

    Attributes:
        engine: 规则层（零开销判定）。
        classifier: 分级决策（L1 规则 / L3 大模型）。
        scope: 越界判定（需要检索分数，故在检索后调用）。
        preprocessor: 输入清洗，保持同名属性以兼容既有调用方。
    """

    def __init__(self) -> None:
        self.engine = RuleEngine()
        self.preprocessor = InputPreprocessor(self.engine.rules)
        self.classifier = IntentClassifier(self.engine)
        self.scope = OutOfScopeDetector(self.engine.rules)

    # ---------- 路由 ----------
    def route(self, query: str) -> Dict:
        """决定走快速 RAG 还是 Agent 通道。

        三类走快速 RAG：SIMPLE（单轮作答）、MULTI_INTENT（分意图检索）、
        VAGUE（多方案覆盖）。只有 COMPLEX 交 Agent。

        历史坑：早先只按 ``is_simple`` 路由，导致多意图拆分与多方案覆盖两条
        分支永远不可达（死代码）；现在改为按 ``IntentType`` 路由，语义直接写在
        类型里，不再依赖布尔组合。
        """
        return self.classifier.decide(query).to_route_dict()

    def decide(self, query: str) -> IntentDecision:
        """返回完整决策对象，供需要 confidence/reason 的调用方使用。"""
        return self.classifier.decide(query)

    def check_scope(self, query: str, top_semantic_score: Optional[float] = None,
                    structural_hit: bool = False):
        """检索之后判断问题是否越界。返回 ``ScopeVerdict``。

        ``structural_hit``：图谱已定位到相关文件时为 True，此时不再看语义分——
        关系型问题（"学生处发布了哪些文件"）的文字与正文相似度天然偏低，
        用它判越界会误拒。
        """
        return self.scope.judge(query, top_semantic_score, structural_hit)

    def out_of_scope_answer(self) -> str:
        """越界拒答话术（来自规则文件，非开发人员也能改）。"""
        return self.engine.rules.out_of_scope_answer

    # ---------- 处理 ----------
    async def process(
        self,
        query: str,
        contexts: List[Dict],
        history: List[Dict],
        role: str,
        llm_chat_func=None,
        retrieve_func=None,
    ) -> Dict:
        """决定用哪种形态作答，并构造好 messages。

        Args:
            query: 用户原始问题（内部会清洗）。
            contexts: 已召回的片段，多意图时会用 ``retrieve_func`` 替换。
            retrieve_func: 子意图独立检索函数；不传则沿用全局上下文。
        """
        cleaned_query, context_summary = self.preprocessor.build_enhanced_context(
            query, history
        )

        rule_intents = self.engine.detect_multi_intent(cleaned_query)
        is_vague = self.engine.detect_vague(cleaned_query)
        is_simple = self.engine.is_simple_query(cleaned_query)

        # 情况A：规则明确拆出多意图 → 分意图独立检索 → 分任务生成
        if rule_intents:
            if retrieve_func:
                contexts = await self._retrieve_per_intent(rule_intents, retrieve_func)
            return {
                "type": "multi_intent",
                "query": cleaned_query,
                "messages": build_multi_intent_prompt(
                    cleaned_query, rule_intents, contexts, history
                ),
            }

        # 情况B：只给了宽泛主题词 → 多方案覆盖
        if is_vague:
            approaches = self.engine.suggested_approaches(cleaned_query)
            if approaches:
                return {
                    "type": "multi_scheme",
                    "query": cleaned_query,
                    "messages": build_multi_scheme_prompt(
                        cleaned_query, approaches, contexts, history
                    ),
                }

        # 情况C：简单问题 → 直接作答，零额外耗时
        if is_simple:
            return {"type": "direct", "query": cleaned_query}

        # 情况D：规则定不了 → 交大模型深度分析
        if llm_chat_func:
            analysis, fallback_reason, tier = await self.classifier.analyze(
                cleaned_query, context_summary, role, llm_chat_func
            )
            intents = analysis.intents_as_dicts()
            ambiguity = analysis.ambiguity
            result = self._from_analysis(
                cleaned_query, intents, ambiguity, analysis, contexts, history
            )
            if result:
                result["fallback_reason"] = fallback_reason
                result["tier"] = tier
                return result
            if fallback_reason:
                return {
                    "type": "direct",
                    "query": cleaned_query,
                    "fallback_reason": fallback_reason,
                    "tier": tier,
                }

        # 兜底：直接作答
        return {"type": "direct", "query": cleaned_query}

    # ---------- 内部 ----------
    async def _retrieve_per_intent(self, intents: List[Dict], retrieve_func) -> List[Dict]:
        """每个子意图单独召回，按「来源文件 + 内容前缀」去重后合并。"""
        merged: List[Dict] = []
        seen = set()
        for intent in intents:
            for doc in await retrieve_func(intent["subject"]):
                metadata = doc.get("metadata", {})
                key = (metadata.get("source", ""), doc.get("content", "")[:50])
                if key not in seen:
                    seen.add(key)
                    merged.append(doc)
        return merged

    @staticmethod
    def _from_analysis(query: str, intents: List[Dict], ambiguity,
                       analysis, contexts: List[Dict],
                       history: List[Dict]) -> Optional[Dict]:
        """把 L3 分析结果映射成处理类型；无法定性时返回 None。"""
        questions = analysis.clarification_questions
        if analysis.clarification_needed and ambiguity.has_ambiguity and questions:
            return {
                "type": "clarify",
                "query": query,
                "clarification": {
                    "questions": questions,
                    "ambiguity": ambiguity.model_dump(),
                },
            }

        if len(intents) > 1:
            return {
                "type": "multi_intent",
                "query": query,
                "messages": build_multi_intent_prompt(query, intents, contexts, history),
            }

        if analysis.suggested_approaches:
            return {
                "type": "multi_scheme",
                "query": query,
                "messages": build_multi_scheme_prompt(
                    query, analysis.suggested_approaches, contexts, history
                ),
            }
        return None


# 全局实例
query_processor = QueryProcessor()
