"""越界判定：判断提问是否落在政策知识库范围内。

为什么不能靠"检索为空"判断
--------------------------
实测（见 docs/TRACE.md）：2291 个切片下 FAISS **永远**返回 top-k，问"今天攀枝花
的天气怎么样"照样召回 10 条片段。所以"没检索到"根本不会发生，``no_context``
不能作为越界判据。

改为双判据：
1. **语义 top-1 相似度**低于阈值 —— 主判据，可用标注集校准；
2. **是否命中业务领域词** —— 保护项，防止把口语化但合法的问法判成越界。

只有"相似度低 **且** 没命中任何业务领域词"才判越界；命中业务词一律放行，
宁可多答一句"未明确说明"，也不误拒一个真问题。
"""
from dataclasses import dataclass
from typing import Optional, Tuple

from backend.config import OUT_OF_SCOPE_CONFIDENCE_SPAN, OUT_OF_SCOPE_SEMANTIC_SCORE
from backend.services.rule_loader import IntentRules, load_intent_rules

# 低于这个长度的提问（"嗯""在吗"）语义分不可靠，不做越界判定
MIN_JUDGE_LEN = 3


@dataclass(frozen=True)
class ScopeVerdict:
    """一次越界判定的结果，字段直接进 trace，便于事后复核这条为什么被拒。"""

    out_of_scope: bool
    confidence: float
    reason: str
    score: Optional[float] = None
    matched_topics: Tuple[str, ...] = ()
    off_topic_hits: Tuple[str, ...] = ()


class OutOfScopeDetector:
    """按"语义分 + 业务主题词"双判据判断越界。

    Args:
        rules: 规则集，用于取业务主题词与校外商聊提示词。
        threshold: 覆盖 ``config.OUT_OF_SCOPE_SEMANTIC_SCORE``，实验校准用。
    """

    def __init__(self, rules: Optional[IntentRules] = None,
                 threshold: Optional[float] = None) -> None:
        self.rules = rules if rules is not None else load_intent_rules()
        self.threshold = (
            OUT_OF_SCOPE_SEMANTIC_SCORE if threshold is None else float(threshold)
        )

    def judge(self, query: str, top_semantic_score: Optional[float],
              structural_hit: bool = False) -> ScopeVerdict:
        """判定单条提问。

        Args:
            query: 清洗后的问题。
            top_semantic_score: 检索返回的最高语义相似度（0~1）。None 表示
                该链路拿不到（如缓存命中），此时保守放行。
            structural_hit: 图谱是否已通过实体链接定位到相关文件。关系型问题
                （"学生处发布了哪些文件"）的文字与文档正文相似度天然很低，
                单看语义分会被误判越界；图上命中文件则说明问题确实在校内政策
                范围内，属于结构化证据，优先级高于相似度。
        """
        text = (query or "").strip()
        topics = tuple(self.rules.business_topic_matches(text))
        hints = tuple(self.rules.off_topic_matches(text))

        if structural_hit:
            return ScopeVerdict(
                False, 0.9, "图谱已定位到相关文件，判定为库内问题",
                top_semantic_score, topics, hints,
            )

        if len(text) < MIN_JUDGE_LEN:
            return ScopeVerdict(False, 0.0, "问题过短，不做越界判定", None, topics, hints)

        if topics:
            # 命中业务领域词 → 一定是校内政策问题，直接放行
            detail = "、".join(topics[:3])
            if top_semantic_score is not None and top_semantic_score < self.threshold:
                return ScopeVerdict(
                    False, 0.6,
                    f"语义分 {top_semantic_score:.3f} 低于阈值，但命中业务主题词（{detail}），保守放行",
                    top_semantic_score, topics, hints,
                )
            return ScopeVerdict(
                False, 0.9, f"命中业务主题词（{detail}）",
                top_semantic_score, topics, hints,
            )

        if top_semantic_score is None:
            return ScopeVerdict(
                False, 0.0, "缺少语义分（缓存命中或非检索链路），保守放行",
                None, topics, hints,
            )

        if top_semantic_score >= self.threshold:
            return ScopeVerdict(
                False, 0.6,
                f"未命中业务主题词，但语义 top-1={top_semantic_score:.3f} 达到阈值 {self.threshold}",
                top_semantic_score, topics, hints,
            )

        margin = self.threshold - top_semantic_score
        confidence = min(0.99, margin / OUT_OF_SCOPE_CONFIDENCE_SPAN)
        reason = (
            f"语义 top-1={top_semantic_score:.3f} 低于阈值 {self.threshold} "
            f"（差 {margin:.3f}），且未命中任何业务主题词"
        )
        if hints:
            confidence = min(0.99, confidence + 0.1)
            reason += f"；命中校外商聊词（{'、'.join(hints[:3])}）"
        return ScopeVerdict(True, round(confidence, 3), reason,
                            top_semantic_score, topics, hints)
