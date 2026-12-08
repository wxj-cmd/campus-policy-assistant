"""底座测试：枚举契约 + 规则外置一致性 + 加载器降级行为。

一致性断言用 ``ast`` 解析旧代码而非 import ``query_processor``——后者会连带加载
embedding / torch，测试变慢且在本机容易因依赖冲突失败。
"""
import ast
import json
from pathlib import Path

import pytest

from backend.constants import (
    ANOMALY_TAG_LABELS,
    ANOMALY_TAG_RULES,
    AnomalyTag,
    EntityType,
    IntentType,
    RelationType,
    RouteChannel,
    TraceStatus,
)
from backend.services import rule_loader

ROOT = Path(__file__).resolve().parents[1]
LEGACY_QP = ROOT / "backend" / "services" / "query_processor.py"
RULES_JSON = ROOT / "backend" / "data" / "intent_rules.json"


def _legacy_value(attr: str):
    """从 query_processor.py 里取出类属性 ``attr`` 的字面值（不执行文件）。"""
    tree = ast.parse(LEGACY_QP.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if not isinstance(node, ast.Assign):
            continue
        for target in node.targets:
            # 类体里的赋值目标是 Name（NOISE_PREFIX = ...），模块级也是 Name；
            # 只有 self.xxx = ... 才是 Attribute，两种都接受以免漏匹配。
            if isinstance(target, ast.Name) and target.id == attr:
                return node.value
            if isinstance(target, ast.Attribute) and target.attr == attr:
                return node.value
    raise AssertionError(f"旧代码里找不到 {attr}")


def _legacy_pattern(attr: str) -> str:
    node = _legacy_value(attr)
    assert isinstance(node, ast.Call), f"{attr} 不是 re.compile(...) 调用"
    # 相邻字符串字面量在解析阶段已合并，args[0] 就是一个完整 Constant
    return ast.literal_eval(node.args[0])


# ==================== 枚举契约 ====================
def test_enums_serialize_as_plain_strings():
    """枚举必须能直接进 JSON / SQLite，且 str() 不带类名前缀。"""
    payload = {
        "intent": IntentType.SIMPLE,
        "channel": RouteChannel.AGENT,
        "tag": AnomalyTag.FALLBACK,
        "entity": EntityType.POLICY,
        "relation": RelationType.BASED_ON,
        "status": TraceStatus.COMPLETED,
    }
    dumped = json.loads(json.dumps(payload))
    assert dumped == {
        "intent": "simple",
        "channel": "agent",
        "tag": "fallback",
        "entity": "policy",
        "relation": "based_on",
        "status": "completed",
    }
    assert str(AnomalyTag.MISROUTE) == "misroute"


def test_anomaly_tags_cover_six_cases_including_misroute():
    """异常标签固定 6 类；MISROUTE 是第六类，缺了它无法定位误路由。"""
    assert len(list(AnomalyTag)) == 6
    assert AnomalyTag.MISROUTE.value == "misroute"
    # 每个标签都要有展示名和判定口径，否则管理端会出现裸英文
    for tag in AnomalyTag:
        assert tag in ANOMALY_TAG_LABELS
        assert tag in ANOMALY_TAG_RULES
        assert ANOMALY_TAG_RULES[tag].strip()


def test_kg_enums_align_with_schema_doc():
    """实体/关系必须与 docs/KG_SCHEMA.md 的 6 类实体、5 类关系完全一致。"""
    assert {e.name for e in EntityType} == {
        "POLICY", "DEPARTMENT", "TOPIC", "AUDIENCE", "CLAUSE", "DATE",
    }
    assert {r.name for r in RelationType} == {
        "PUBLISHED_BY", "BELONGS_TO", "APPLIES_TO", "BASED_ON", "SUPERSEDES",
    }
    assert len(list(EntityType)) == 6
    assert len(list(RelationType)) == 5


def test_intent_types_are_unique():
    values = [i.value for i in IntentType]
    assert len(values) == len(set(values)) == 5
    assert "out_of_scope" in values


# ==================== 规则外置一致性 ====================
@pytest.fixture(scope="module")
def rules():
    rule_loader.clear_rules_cache()
    loaded = rule_loader.load_intent_rules(force_reload=True)
    assert not loaded.degraded, f"正式规则文件不应降级：{loaded.errors}"
    return loaded


def test_topic_keywords_match_legacy_exactly(rules):
    legacy = ast.literal_eval(_legacy_value("TOPIC_KEYWORDS"))
    # 旧代码里 "入党" 重复出现，外置时去重；语义等价，故比集合
    assert set(rules.topic_keywords) == set(legacy)
    assert len(rules.topic_keywords) == len(set(legacy)), "外置后不应有重复词"


def test_vague_words_match_legacy_exactly(rules):
    legacy = ast.literal_eval(_legacy_value("VAGUE_WORDS"))
    assert set(rules.vague_words) == set(legacy)
    assert set(rules.vague_words).issubset(set(rules.topic_keywords)), (
        "宽泛词本身就是主题词，必须是主题词子集"
    )


@pytest.mark.parametrize(
    "legacy_attr, rule_attr",
    [
        ("NOISE_PREFIX", "noise_prefix"),
        ("NOISE_SUFFIX", "noise_suffix"),
        ("REPEATED_PUNCT", "repeated_punct"),
        ("REPEATED_WORD", "repeated_word"),
        ("INTENT_CONNECTORS", "connector"),
    ],
)
def test_regex_patterns_match_legacy(rules, legacy_attr, rule_attr):
    assert getattr(rules, rule_attr).pattern == _legacy_pattern(legacy_attr)


def test_reference_words_match_legacy(rules):
    tree = ast.parse(LEGACY_QP.read_text(encoding="utf-8"))
    found = None
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == "reference_words" for t in node.targets
        ):
            found = ast.literal_eval(node.value)
    assert found is not None
    assert rules.reference_words == frozenset(found)


def test_suggested_approaches_keep_first_match_semantics(rules):
    assert len(rules._approaches) == 6
    assert rules.suggested_approaches_for("奖学金怎么申请") == [
        "奖学金评定标准（成绩要求、评选条件）",
        "奖学金申请流程（申请时间、所需材料）",
        "奖学金种类及金额（各类奖学金介绍）",
    ]
    # 原实现是顺序 if-return，同时含"竞赛"与"大创"时命中竞赛那组
    assert rules.suggested_approaches_for("大创和竞赛")[0] == "大创项目申请流程"
    assert rules.suggested_approaches_for("食堂几点开门") == []


def test_rule_helpers(rules):
    assert rules.has_topic("转专业需要什么条件")
    assert "转专业" in rules.matched_topics("转专业需要什么条件")
    assert rules.is_vague_word("奖学金")
    assert not rules.is_vague_word("奖学金申请条件")
    # 返回值不可变，防止调用方污染全局规则
    assert isinstance(rules.topic_keywords, tuple)
    assert isinstance(rules.reference_words, frozenset)


def test_rules_json_declares_version_and_sha(rules):
    raw = json.loads(RULES_JSON.read_text(encoding="utf-8"))
    assert raw["version"] == rules.version >= 1
    assert len(rules.source_sha256) == 12
    assert rules.describe()["topic_keywords"] == len(rules.topic_keywords)


# ==================== 加载器降级行为 ====================
def test_missing_file_degrades_without_raising(tmp_path):
    rules = rule_loader.load_intent_rules(str(tmp_path / "nope.json"), force_reload=True)
    assert rules.degraded
    assert rules.errors
    assert rules.topic_keywords == ()
    # 降级后正则永不匹配，行为退化为"全部按简单问题处理"，不会误判
    assert not rules.connector.search("奖学金和转专业")
    assert rules.suggested_approaches_for("奖学金") == []


def test_invalid_json_degrades(tmp_path):
    broken = tmp_path / "broken.json"
    broken.write_text('{"version": 1, "intent": {', encoding="utf-8")
    rules = rule_loader.load_intent_rules(str(broken), force_reload=True)
    assert rules.degraded
    assert any("JSON" in e for e in rules.errors)


def test_invalid_regex_degrades_only_that_rule(tmp_path):
    bad = tmp_path / "bad_regex.json"
    bad.write_text(
        json.dumps(
            {
                "version": 1,
                "preprocess": {},
                "intent": {
                    "connector_pattern": "([",
                    "topic_keywords": ["奖学金"],
                    "vague_words": ["奖学金"],
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    rules = rule_loader.load_intent_rules(str(bad), force_reload=True)
    assert rules.degraded
    assert any("connector_pattern" in e for e in rules.errors)
    # 单条规则坏掉不应拖垮其余规则
    assert rules.topic_keywords == ("奖学金",)
    assert not rules.connector.search("奖学金和转专业")


def test_empty_topic_keywords_is_flagged(tmp_path):
    empty = tmp_path / "empty.json"
    empty.write_text(
        json.dumps({"version": 1, "intent": {"topic_keywords": []}}, ensure_ascii=False),
        encoding="utf-8",
    )
    rules = rule_loader.load_intent_rules(str(empty), force_reload=True)
    assert rules.degraded
    assert any("topic_keywords" in e for e in rules.errors)


def test_cache_returns_same_instance():
    rule_loader.clear_rules_cache()
    first = rule_loader.load_intent_rules()
    second = rule_loader.load_intent_rules()
    assert first is second
    assert rule_loader.load_intent_rules(force_reload=True) is not first
