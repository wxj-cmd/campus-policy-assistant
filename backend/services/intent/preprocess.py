"""输入预处理：去口语噪声、指代消解、历史摘要。

零 LLM 开销，纯正则与集合查询。正则表达式本身不在代码里——从
``backend/data/intent_rules.json`` 的 ``preprocess`` 段加载，改词表不用改代码。
"""
import re
from typing import Dict, List, Tuple

from backend.config import HISTORY_REFERENCE_LOOKBACK, HISTORY_TOPIC_MAX_LEN
from backend.services.rule_loader import IntentRules, load_intent_rules


class InputPreprocessor:
    """清洗口语噪声并把省略的指代补成完整问题。"""

    def __init__(self, rules: IntentRules = None) -> None:
        self.rules = rules if rules is not None else load_intent_rules()

    def clean_noise(self, text: str) -> str:
        """去掉"请问/麻烦"等前后缀、连续标点、叠词重复。"""
        text = re.sub(r"\s+", " ", text or "").strip()
        text = self.rules.noise_prefix.sub("", text).strip()
        text = self.rules.noise_suffix.sub("", text).strip()
        text = self.rules.repeated_punct.sub(r"\1", text)
        text = self.rules.repeated_word.sub(r"\1", text)
        return text.strip()

    def resolve_reference(self, query: str, history: List[Dict]) -> str:
        """含"这个/它/刚才"等指代词时，用上一轮问题补全语境。

        只回看 ``HISTORY_REFERENCE_LOOKBACK`` 轮，避免把很早的话题拽进来。
        """
        if not history:
            return query
        if not any(word in query for word in self.rules.reference_words):
            return query
        for item in reversed(history[-HISTORY_REFERENCE_LOOKBACK:]):
            prev_question = item.get("question", "")
            if prev_question:
                return f"关于「{prev_question}」的问题：{query}"
        return query

    def build_enhanced_context(self, query: str, history: List[Dict]) -> Tuple[str, str]:
        """返回（补全后的问题，历史话题摘要）。摘要供大模型分析歧义用。"""
        cleaned = self.clean_noise(query)
        resolved = self.resolve_reference(cleaned, history)
        summary = ""
        if history:
            topics = []
            for item in history[-HISTORY_REFERENCE_LOOKBACK:]:
                prev = item.get("question", "")
                if prev:
                    topics.append(
                        prev[:HISTORY_TOPIC_MAX_LEN]
                        + ("..." if len(prev) > HISTORY_TOPIC_MAX_LEN else "")
                    )
            if topics:
                summary = " | ".join(topics)
        return resolved, summary
