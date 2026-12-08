"""意图识别单元测试：规则层 / 越界判定 / 输出约束 / 分级决策。

全部注入替身编码器，不依赖 Ollama——否则测试会在没启动模型的机器上失败。
"""
import numpy as np
import pytest

from backend.services import rule_loader
from backend.services.intent import (
    IntentClassifier,
    OutOfScopeDetector,
    RuleEngine,
)
from backend.services.intent.schemas import MAX_INTENTS, IntentAnalysis


@pytest.fixture(scope="module")
def rules():
    rule_loader.clear_rules_cache()
    loaded = rule_loader.load_intent_rules(force_reload=True)
    assert not loaded.degraded, loaded.errors
    return loaded


def _distinct_encoder(text):
    """按主题词给正交向量：奖学金 → [1,0]，转专业 → [0,1]，其余 → [0.7,0.7]。"""
    if "奖学金" in text:
        return np.array([1.0, 0.0])
    if "转专业" in text:
        return np.array([0.0, 1.0])
    return np.array([0.7, 0.7])


def _same_encoder(text):
    """所有文本同向量：模拟"同一主题换个说法"。"""
    return np.array([1.0, 0.5])


# ==================== 规则层 ====================
def test_multi_intent_split_with_distinct_topics(rules):
    engine = RuleEngine(rules, encoder=_distinct_encoder)
    intents = engine.detect_multi_intent("奖学金怎么申请，转专业需要什么条件")
    assert len(intents) == 2
    assert intents[0]["priority"] == "high"
    assert intents[1]["priority"] == "medium"


def test_multi_intent_rejects_same_topic_paraphrase(rules):
    """语义校验（L2）的作用：同一主题换说法不应拆成两个意图。"""
    engine = RuleEngine(rules, encoder=_same_encoder)
    assert engine.detect_multi_intent("奖学金怎么申请，奖学金要什么条件") == []


def test_multi_intent_requires_connector(rules):
    engine = RuleEngine(rules, encoder=_distinct_encoder)
    assert engine.detect_multi_intent("转专业需要什么条件") == []


def test_vague_and_simple_are_disjoint(rules):
    engine = RuleEngine(rules, encoder=_distinct_encoder)
    assert engine.detect_vague("奖学金")
    assert not engine.is_simple_query("奖学金")
    assert engine.is_simple_query("转专业需要什么条件")
    assert not engine.detect_vague("转专业需要什么条件")


def test_suggested_approaches_from_rules_file(rules):
    engine = RuleEngine(rules, encoder=_distinct_encoder)
    assert len(engine.suggested_approaches("奖学金")) == 3
    assert engine.suggested_approaches("食堂几点开门") == []


# ==================== 越界判定 ====================
def test_out_of_scope_when_low_score_and_no_business_topic(rules):
    detector = OutOfScopeDetector(rules, threshold=0.60)
    verdict = detector.judge("今天攀枝花的天气怎么样", 0.45)
    assert verdict.out_of_scope is True
    assert verdict.confidence > 0.5
    assert "天气" in verdict.reason


def test_in_scope_when_business_topic_hit_even_if_low_score(rules):
    """保护项：命中业务领域词一律放行，避免误拒口语化问法。"""
    detector = OutOfScopeDetector(rules, threshold=0.60)
    verdict = detector.judge("大二还能转专业吗", 0.40)
    assert verdict.out_of_scope is False
    assert verdict.matched_topics


def test_in_scope_when_score_above_threshold(rules):
    detector = OutOfScopeDetector(rules, threshold=0.60)
    verdict = detector.judge("学校关于考试的规定", 0.72)
    assert verdict.out_of_scope is False


def test_cannot_judge_without_score_falls_back_to_in_scope(rules):
    """缓存命中拿不到语义分时不能拒答——宁多答不可误拒。"""
    detector = OutOfScopeDetector(rules, threshold=0.60)
    verdict = detector.judge("完全无关的一句话", None)
    assert verdict.out_of_scope is False
    assert "缺少语义分" in verdict.reason


def test_short_query_not_judged(rules):
    detector = OutOfScopeDetector(rules, threshold=0.60)
    assert detector.judge("嗯", 0.1).out_of_scope is False


# ==================== L3 输出约束 ====================
def test_parse_plain_json():
    analysis, ok, error = IntentAnalysis.parse(
        '{"intents": [{"subject": "转专业条件", "priority": "high"}],'
        ' "clarification_needed": false}'
    )
    assert ok and not error
    assert analysis.intents[0].subject == "转专业条件"


def test_parse_fenced_json():
    text = '```json\n{"intents": [{"id": 1, "subject": "A"}]}\n```'
    analysis, ok, _ = IntentAnalysis.parse(text)
    assert ok and len(analysis.intents) == 1


def test_parse_garbage_returns_default_and_reason():
    analysis, ok, error = IntentAnalysis.parse("我想这个问题应该分成两个部分")
    assert not ok
    assert "JSON" in error
    assert analysis.intents == []


def test_wrong_field_type_is_rejected_not_silently_misread():
    """`"intents": "无"` 曾被当成 3 个意图（字符串长度），必须报错而不是猜。"""
    analysis, ok, error = IntentAnalysis.parse('{"intents": "无"}')
    assert not ok
    assert analysis.intents == []
    assert "校验" in error


def test_intents_are_truncated_to_limit():
    payload = '{"intents": [' + ",".join(
        f'{{"id": {i}, "subject": "子意图{i}"}}' for i in range(MAX_INTENTS + 5)
    ) + "]}"
    analysis, ok, _ = IntentAnalysis.parse(payload)
    assert ok
    assert len(analysis.intents) == MAX_INTENTS


def test_priority_and_empty_items_normalized():
    analysis, ok, _ = IntentAnalysis.parse(
        '{"intents": [{"subject": "x", "priority": "URGENT"}],'
        ' "suggested_approaches": ["", "有内容"]}'
    )
    assert ok
    assert analysis.intents[0].priority == "medium"
    assert analysis.suggested_approaches == ["有内容"]


# ==================== 分级决策 ====================
def test_classifier_labels_four_rule_outcomes(rules):
    classifier = IntentClassifier(RuleEngine(rules, encoder=_distinct_encoder))

    multi = classifier.decide("奖学金怎么申请，转专业需要什么条件")
    assert multi.intent_type.value == "multi_intent" and multi.use_fast_rag

    vague = classifier.decide("奖学金")
    assert vague.intent_type.value == "vague" and vague.use_fast_rag

    simple = classifier.decide("转专业需要什么条件")
    assert simple.intent_type.value == "simple" and simple.is_simple

    complex_ = classifier.decide("明天下午有事")
    assert complex_.intent_type.value == "complex"
    assert complex_.use_fast_rag is False


def test_degraded_rules_surface_fallback_reason(tmp_path):
    """规则降级必须能被上层看到，否则会静默按简单问题处理。"""
    broken = tmp_path / "broken.json"
    broken.write_text("{oops", encoding="utf-8")
    degraded_rules = rule_loader.load_intent_rules(str(broken), force_reload=True)
    decision = IntentClassifier(RuleEngine(degraded_rules)).decide("转专业条件")
    assert decision.fallback_reason
    assert "降级" in decision.fallback_reason
