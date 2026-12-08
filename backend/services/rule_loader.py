"""规则文件加载器：把业务规则从代码里搬到 JSON，改规则不用改代码。

三条设计约束（对应「可扩展性 / 稳定性」要求）：

1. **失败不崩**：文件缺失、JSON 语法错误、正则无法编译时，不抛异常打断启动，
   而是退回最小可用默认值、把问题记进 ``errors`` 并置 ``degraded=True``。
   调用方（路由层）应据此打 FALLBACK 异常标签——降级要可观测，不能静默。
2. **加载一次**：按路径 + mtime 缓存，避免每次提问都读盘、重复编译正则。
3. **只读返回**：关键词等用 tuple / frozenset，防止调用方顺手 append 污染全局规则。

新增字段不需要改本文件：未知字段被忽略，缺字段走默认值（向后兼容）。
"""
import hashlib
import json
import logging
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Pattern, Tuple

from backend.config import INTENT_RULES_PATH

logger = logging.getLogger(__name__)

# 永不匹配的正则：某条规则编译失败时用它占位，保证属性一定存在且行为安全
_NEVER_MATCH = re.compile(r"(?!)")

# 降级默认值：只保留"不改变安全性"的最小集合。
# 关键词表缺失时路由层会把问题一律视作简单问题走快速 RAG——
# 比"全部丢给 Agent"更省时省钱，且不会因为规则缺失而拒答。
_FALLBACK_RAW: Dict[str, Any] = {
    "version": 0,
    "preprocess": {
        "noise_prefix_pattern": None,
        "noise_suffix_pattern": None,
        "repeated_punct_pattern": None,
        "repeated_word_pattern": None,
        "reference_words": [],
    },
    "intent": {
        "connector_pattern": None,
        "topic_keywords": [],
        "vague_words": [],
    },
    "scope": {
        "business_topics": [],
        "off_topic_hints": [],
    },
    "llm_analysis": {},
    "out_of_scope": {},
    "suggested_approaches": [],
}

# 通用疑问/流程词：几乎任何问题都会命中，不能当作"业务主题"用来判越界。
# scope.business_topics 缺失时，用 topic_keywords 减去这些词兜底。
_GENERIC_WORDS = frozenset({
    "能否", "可以", "怎么", "如何", "哪些", "什么",
    "条件", "要求", "标准", "规定", "办法", "细则",
    "手续", "材料", "表格", "模板",
    "时间", "地点", "部门", "科室", "办公室",
    "电话", "联系", "咨询", "办理", "处理",
})

# 提示词缺失时的最小可用版本：只要还能产出 JSON，L3 就能工作。
_FALLBACK_ANALYSIS_PROMPT = (
    "分析用户输入的意图，只输出JSON，字段为 intents/ambiguity/"
    "clarification_needed/clarification_questions/suggested_approaches。\n"
    "用户身份：{role}\n用户输入：{query}\n对话上下文：{context}"
)

# 越界拒答话术缺失时的兜底：仍然要给出可操作的方向，而不是干巴巴一句"不知道"
_FALLBACK_OUT_OF_SCOPE_ANSWER = (
    "抱歉，这个问题不在校内制度文件的范围内。我是攀枝花学院政策助手，"
    "可以回答学籍、奖助、教学、毕业、处分等方面的规定，欢迎换个问法。"
)


class IntentRules:
    """已编译、只读的意图规则集合。

    Attributes:
        version: 规则文件里的版本号（0 表示降级默认值）。
        degraded: 是否处于降级状态（文件缺失/损坏/部分规则无效）。
        errors: 降级原因列表，供启动日志与 trace 记录。
        source_sha256: 规则文件内容前 12 位哈希，用于把行为变化和规则变更对应起来。
    """

    __slots__ = (
        "version", "degraded", "errors", "source_sha256", "source_path",
        "noise_prefix", "noise_suffix", "repeated_punct", "repeated_word",
        "reference_words", "connector",
        "topic_keywords", "vague_words",
        "business_topics", "off_topic_hints",
        "analysis_system_prompt", "analysis_prompt_template",
        "out_of_scope_answer",
        "_approaches",
    )

    def __init__(
        self,
        raw: Dict[str, Any],
        *,
        source_path: str = "",
        source_sha256: str = "",
        errors: Optional[List[str]] = None,
    ) -> None:
        self.errors: List[str] = list(errors or [])
        self.source_path = source_path
        self.source_sha256 = source_sha256
        self.degraded = bool(self.errors)

        self.version = int(raw.get("version", 0) or 0)

        pre = raw.get("preprocess") or {}
        self.noise_prefix = self._compile(pre.get("noise_prefix_pattern"), "noise_prefix")
        self.noise_suffix = self._compile(pre.get("noise_suffix_pattern"), "noise_suffix")
        self.repeated_punct = self._compile(
            pre.get("repeated_punct_pattern"), "repeated_punct"
        )
        self.repeated_word = self._compile(
            pre.get("repeated_word_pattern"), "repeated_word"
        )
        self.reference_words = frozenset(
            w for w in pre.get("reference_words") or [] if isinstance(w, str) and w
        )

        intent = raw.get("intent") or {}
        self.connector = self._compile(
            intent.get("connector_pattern"), "connector_pattern"
        )
        # 去重但保留原顺序：原实现里 "入党" 重复出现，去重后不影响语义
        self.topic_keywords: Tuple[str, ...] = tuple(
            dict.fromkeys(
                w for w in intent.get("topic_keywords") or [] if isinstance(w, str) and w
            )
        )
        self.vague_words: Tuple[str, ...] = tuple(
            dict.fromkeys(
                w for w in intent.get("vague_words") or [] if isinstance(w, str) and w
            )
        )
        if not self.topic_keywords:
            self._degrade("topic_keywords 为空，路由将无法识别主题，全部按简单问题处理")

        # 越界判定用的业务主题词。未配置时从 topic_keywords 减去通用疑问词兜底，
        # 保证「没配 scope 段」的旧规则文件仍能判越界，只是精度略低。
        scope = raw.get("scope") or {}
        configured_topics = tuple(
            dict.fromkeys(
                w for w in scope.get("business_topics") or [] if isinstance(w, str) and w
            )
        )
        if configured_topics:
            self.business_topics = configured_topics
        else:
            self.business_topics = tuple(
                w for w in self.topic_keywords if w not in _GENERIC_WORDS
            )
            if self.topic_keywords:
                self._degrade(
                    "scope.business_topics 未配置，已用 topic_keywords 扣除通用疑问词兜底"
                )
        self.off_topic_hints: Tuple[str, ...] = tuple(
            dict.fromkeys(
                w for w in scope.get("off_topic_hints") or [] if isinstance(w, str) and w
            )
        )

        analysis = raw.get("llm_analysis") or {}
        self.analysis_system_prompt = str(
            analysis.get("system_prompt") or "你只输出JSON，不要任何其他内容。"
        )
        self.analysis_prompt_template = str(
            analysis.get("prompt_template") or _FALLBACK_ANALYSIS_PROMPT
        )

        # 越界拒答话术：让非开发人员也能改文案，不必改代码
        out_scope = raw.get("out_of_scope") or {}
        self.out_of_scope_answer = str(
            out_scope.get("answer") or _FALLBACK_OUT_OF_SCOPE_ANSWER
        )

        self._approaches: Tuple[Tuple[frozenset, Tuple[str, ...]], ...] = self._parse_approaches(
            raw.get("suggested_approaches") or []
        )

    # ---------- 构造辅助 ----------
    def _degrade(self, reason: str) -> None:
        self.degraded = True
        self.errors.append(reason)
        logger.warning("[RULES] 规则降级：%s", reason)

    def _compile(self, pattern: Any, field: str) -> Pattern[str]:
        if not pattern:
            return _NEVER_MATCH
        try:
            return re.compile(pattern)
        except re.error as exc:
            self._degrade(f"{field} 正则无法编译（{exc}），已禁用该规则")
            return _NEVER_MATCH

    def _parse_approaches(
        self, raw_list: List[Dict[str, Any]]
    ) -> Tuple[Tuple[frozenset, Tuple[str, ...]], ...]:
        """宽泛问题的多方案建议，按顺序匹配、首个命中生效（与原 if-chain 语义一致）。"""
        parsed = []
        for idx, item in enumerate(raw_list):
            if not isinstance(item, dict):
                self._degrade(f"suggested_approaches[{idx}] 不是对象，已跳过")
                continue
            match = item.get("match") or []
            approaches = item.get("approaches") or []
            if not match or not approaches:
                self._degrade(f"suggested_approaches[{idx}] 缺少 match 或 approaches，已跳过")
                continue
            parsed.append(
                (
                    frozenset(str(m) for m in match),
                    tuple(str(a) for a in approaches),
                )
            )
        return tuple(parsed)

    # ---------- 查询接口（供路由层使用） ----------
    def has_topic(self, text: str) -> bool:
        return any(kw in text for kw in self.topic_keywords)

    def matched_topics(self, text: str) -> List[str]:
        """返回文本命中的全部主题词，保持规则文件顺序，便于日志复现。"""
        return [kw for kw in self.topic_keywords if kw in text]

    def is_vague_word(self, text: str) -> bool:
        return text in self.vague_words

    def business_topic_matches(self, text: str) -> List[str]:
        """文本命中的业务领域词。越界判定用它做"是不是校内政策问题"的保护项。"""
        return [kw for kw in self.business_topics if kw in text]

    def off_topic_matches(self, text: str) -> List[str]:
        """命中的校外商聊提示词，仅用于提高越界置信度，不单独构成判据。"""
        return [kw for kw in self.off_topic_hints if kw in text]

    def suggested_approaches_for(self, query: str) -> List[str]:
        """按规则顺序返回首个命中的建议列表；无命中返回空列表（与原实现一致）。"""
        for keywords, approaches in self._approaches:
            if any(kw in query for kw in keywords):
                return list(approaches)
        return []

    def describe(self) -> Dict[str, Any]:
        """给启动日志 / trace 用的摘要，不含长列表本身。"""
        return {
            "version": self.version,
            "degraded": self.degraded,
            "errors": self.errors,
            "source": self.source_path,
            "sha256_12": self.source_sha256,
            "topic_keywords": len(self.topic_keywords),
            "vague_words": len(self.vague_words),
            "business_topics": len(self.business_topics),
            "off_topic_hints": len(self.off_topic_hints),
            "approach_rules": len(self._approaches),
        }


_CACHE: Dict[str, Tuple[float, IntentRules]] = {}


def _load_from_path(path: Path) -> IntentRules:
    if not path.exists():
        msg = f"规则文件不存在：{path}，已降级"
        logger.error("[RULES] %s", msg)
        rules = IntentRules(_FALLBACK_RAW, source_path=str(path), errors=[msg])
        return rules

    text = path.read_text(encoding="utf-8")
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]
    try:
        raw = json.loads(text)
    except json.JSONDecodeError as exc:
        msg = f"规则文件 JSON 解析失败（第 {exc.lineno} 行）：{exc.msg}，已降级"
        logger.error("[RULES] %s", msg)
        return IntentRules(
            _FALLBACK_RAW, source_path=str(path), source_sha256=digest, errors=[msg]
        )

    if not isinstance(raw, dict):
        msg = "规则文件顶层必须是 JSON 对象，已降级"
        logger.error("[RULES] %s", msg)
        return IntentRules(
            _FALLBACK_RAW, source_path=str(path), source_sha256=digest, errors=[msg]
        )

    rules = IntentRules(raw, source_path=str(path), source_sha256=digest)
    return rules


def load_intent_rules(
    path: Optional[str] = None, force_reload: bool = False
) -> IntentRules:
    """加载意图规则（带缓存）。

    Args:
        path: 规则文件路径，默认取 ``config.INTENT_RULES_PATH``。
        force_reload: 忽略缓存重新读盘，用于测试或热更新。

    Returns:
        IntentRules。失败时不抛异常，返回 ``degraded=True`` 的降级实例。
    """
    target = Path(path or INTENT_RULES_PATH)
    key = str(target)

    try:
        mtime = target.stat().st_mtime
    except OSError:
        mtime = -1.0

    cached = _CACHE.get(key)
    if cached and not force_reload and cached[0] == mtime:
        return cached[1]

    rules = _load_from_path(target)
    _CACHE[key] = (mtime, rules)
    return rules


def clear_rules_cache() -> None:
    """清空缓存，测试用。"""
    _CACHE.clear()
