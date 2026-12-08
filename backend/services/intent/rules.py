"""规则层：主题识别、多意图拆分、宽泛判定、多方案建议。

本文件**不含任何词表与魔法数字**——词表在 ``backend/data/intent_rules.json``，
长度阈值与相似度阈值在 ``backend/config.py``。要让教务老师改关键词，或让实验
调整阈值，都不需要动这里。

语义校验（L2）也在这里：两个子句向量过于相似说明是同一主题的口语重复
（"奖学金怎么申请，奖学金要什么条件"），不该拆成两个意图。
"""
from typing import Dict, List, Optional

import numpy as np

from backend.config import (
    INTENT_MAX_SUBQUERIES,
    INTENT_MIN_DISTINCT_TOPICS,
    INTENT_MIN_SUBQUERY_LEN,
    INTENT_SIM_THRESHOLD,
    NO_TOPIC_QUERY_MAX_LEN,
    VAGUE_QUERY_MAX_LEN,
)
from backend.services.embedding import embedder
from backend.services.rule_loader import IntentRules, load_intent_rules


class RuleEngine:
    """零 LLM 开销的意图规则判定。

    Args:
        rules: 已加载的规则集，默认从 ``config.INTENT_RULES_PATH`` 读。
        encoder: 文本向量化函数，默认用 bge-m3。测试可注入替身绕开模型加载。
    """

    def __init__(self, rules: Optional[IntentRules] = None, encoder=None) -> None:
        self.rules = rules if rules is not None else load_intent_rules()
        self._encoder = encoder

    # ---------- 基础查询 ----------
    def has_topic(self, text: str) -> bool:
        return self.rules.has_topic(text)

    def matched_topics(self, text: str) -> List[str]:
        return self.rules.matched_topics(text)

    def count_distinct_topics(self, text: str) -> int:
        return len(set(self.matched_topics(text)))

    def suggested_approaches(self, query: str) -> List[str]:
        return self.rules.suggested_approaches_for(query)

    def split_clauses(self, query: str) -> List[str]:
        """按并列连接词切分子句；无连接词返回空列表（表示"结构上不可拆"）。"""
        if not self.rules.connector.search(query):
            return []
        return [part.strip() for part in self.rules.connector.split(query) if part.strip()]

    # ---------- 语义校验（L2） ----------
    def _encode(self, text: str):
        if self._encoder is not None:
            return self._encoder(text)
        return embedder.encode(text, use_preprocess=False)

    @staticmethod
    def cosine_similarity(vec1, vec2) -> float:
        """余弦相似度，兼容 (512,) 与 (1,512) 两种返回形状。"""
        v1 = np.asarray(vec1).ravel()
        v2 = np.asarray(vec2).ravel()
        norm1 = np.linalg.norm(v1)
        norm2 = np.linalg.norm(v2)
        if norm1 == 0 or norm2 == 0:
            return 0.0
        return float(np.dot(v1, v2) / (norm1 * norm2))

    # ---------- 三个核心判定 ----------
    def detect_multi_intent(self, query: str) -> List[Dict]:
        """拆出多个不同主题的子意图；拆不动时返回空列表。

        四道闸门依次是：有连接词 → 子句够长且有主题词 → 前两句语义不相似
        → 子意图数不超过上限。任一不过就返回空，交上层兜底。
        """
        parts = self.split_clauses(query)
        if not parts:
            return []

        valid_parts = [
            part for part in parts
            if len(part) >= INTENT_MIN_SUBQUERY_LEN and self.has_topic(part)
        ]
        if len(valid_parts) <= 1:
            return []

        similarity = self.cosine_similarity(
            self._encode(valid_parts[0]), self._encode(valid_parts[1])
        )
        if similarity > INTENT_SIM_THRESHOLD:
            return []

        if len(valid_parts) > INTENT_MAX_SUBQUERIES:
            return []

        return [
            {
                "id": index + 1,
                "subject": part,
                "priority": "high" if index == 0 else "medium",
                "description": part[:30],
            }
            for index, part in enumerate(valid_parts)
        ]

    def detect_vague(self, query: str) -> bool:
        """只报了主题词、没提诉求（如"奖学金"）→ 需要多方案覆盖。"""
        if len(query) > VAGUE_QUERY_MAX_LEN:
            return False
        return any(query == word or query.endswith(word) for word in self.rules.vague_words)

    def is_simple_query(self, query: str) -> bool:
        """单一主题 + 信息完整 + 无歧义。这里刻意不做向量计算，保持零耗时。

        语义校验放在 ``detect_multi_intent`` 里，避免路由时重复编码。
        """
        parts = self.split_clauses(query)
        if len(parts) > 1:
            # 只有真的拆出多个子句时，"跨子句主题数"才有意义。拆出一句就统计会把
            # "课程考核应遵循哪些原则"这种单词表里的"课程 + 哪些"算成两个主题，
            # 于是简单问题被误判为复杂问题送进 Agent。
            topics = set()
            for part in parts:
                topics.update(self.matched_topics(part))
            if len(topics) >= INTENT_MIN_DISTINCT_TOPICS:
                return False

        if self.detect_vague(query):
            return False

        if not self.has_topic(query) and len(query) < NO_TOPIC_QUERY_MAX_LEN:
            return False

        return True
