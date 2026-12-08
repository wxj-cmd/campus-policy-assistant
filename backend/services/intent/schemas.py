r"""L3 大模型意图分析的输出约束（Pydantic）。

为什么必须约束
--------------
原实现用 ``re.search(r"\{.*\}")`` 抠 JSON 再 ``json.loads``，只要模型多输出一句
解释就会整段丢弃、静默退回"直接回答"。更糟的是字段类型没有任何校验——
``"intents": "无"`` 这种字符串会让下游 ``len()`` 得到 3（字符串长度），
把单意图误判成三意图。

这里用 Pydantic 做三件事：限定字段与类型、丢弃未知字段、限制列表长度，
解析失败时返回带原因的默认对象，让上层能打 FALLBACK 标签而不是静默降级。
"""
import json
import re
from typing import List, Tuple

from pydantic import BaseModel, ConfigDict, Field, field_validator

# 单次分析最多保留的子意图数，防止模型返回几十条把提示词撑爆
MAX_INTENTS = 5
MAX_QUESTIONS = 3
MAX_APPROACHES = 5
MAX_AMBIGUITY_ITEMS = 5
# 单个字符串字段长度上限，避免把整段回答塞进 subject
MAX_TEXT_LEN = 120


def _clip_list(values: List[str], limit: int) -> List[str]:
    return [str(v)[:MAX_TEXT_LEN] for v in values if str(v).strip()][:limit]


class IntentItem(BaseModel):
    """一个子意图。"""

    model_config = ConfigDict(extra="ignore")

    id: int = 0
    subject: str = ""
    priority: str = "medium"

    @field_validator("priority")
    @classmethod
    def _normalize_priority(cls, value: str) -> str:
        value = str(value or "medium").lower()
        return value if value in ("high", "medium", "low") else "medium"

    @field_validator("subject")
    @classmethod
    def _clip_subject(cls, value: str) -> str:
        return str(value or "")[:MAX_TEXT_LEN]


class Ambiguity(BaseModel):
    """歧义信息：缺参数、一词多义、范围宽泛。"""

    model_config = ConfigDict(extra="ignore")

    has_ambiguity: bool = False
    missing_params: List[str] = Field(default_factory=list)
    polysemy: List[str] = Field(default_factory=list)
    vague_scope: List[str] = Field(default_factory=list)

    @field_validator("missing_params", "polysemy", "vague_scope")
    @classmethod
    def _clip_items(cls, value: List[str]) -> List[str]:
        return _clip_list(value or [], MAX_AMBIGUITY_ITEMS)


class IntentAnalysis(BaseModel):
    """一次 L3 分析的完整输出。"""

    model_config = ConfigDict(extra="ignore")

    intents: List[IntentItem] = Field(default_factory=list)
    ambiguity: Ambiguity = Field(default_factory=Ambiguity)
    clarification_needed: bool = False
    clarification_questions: List[str] = Field(default_factory=list)
    suggested_approaches: List[str] = Field(default_factory=list)

    @field_validator("intents")
    @classmethod
    def _clip_intents(cls, value: List[IntentItem]) -> List[IntentItem]:
        return (value or [])[:MAX_INTENTS]

    @field_validator("clarification_questions")
    @classmethod
    def _clip_questions(cls, value: List[str]) -> List[str]:
        return _clip_list(value or [], MAX_QUESTIONS)

    @field_validator("suggested_approaches")
    @classmethod
    def _clip_approaches(cls, value: List[str]) -> List[str]:
        return _clip_list(value or [], MAX_APPROACHES)

    def intents_as_dicts(self) -> List[dict]:
        """转成提示词构造用的普通字典列表。"""
        return [item.model_dump() for item in self.intents]

    @classmethod
    def parse(cls, raw_text: str) -> Tuple["IntentAnalysis", bool, str]:
        """从模型原始输出解析。

        Returns:
            (对象, 是否解析成功, 失败原因)。失败时返回默认对象，调用方据此打
            FALLBACK 标签；不抛异常，避免一次模型抽风打断整条链路。
        """
        if not raw_text or not raw_text.strip():
            return cls(), False, "模型返回空内容"

        payload = _extract_json(raw_text)
        if payload is None:
            return cls(), False, "模型输出中找不到 JSON 对象"

        if not isinstance(payload, dict):
            return cls(), False, f"JSON 顶层类型是 {type(payload).__name__}，应为对象"

        try:
            return cls.model_validate(payload), True, ""
        except Exception as exc:  # ValidationError 及其他类型错误统一降级
            return cls(), False, f"字段校验失败：{str(exc)[:200]}"


_FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL)


def _extract_json(text: str):
    """按「代码块 → 首尾花括号」两段尝试提取 JSON。

    先找 ```json 代码块（模型最常这样输出），再退回第一个 ``{`` 到最后一个 ``}``。
    两段都失败返回 None。
    """
    fenced = _FENCE.search(text)
    candidates = []
    if fenced:
        candidates.append(fenced.group(1))
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        candidates.append(text[start:end + 1])

    for candidate in candidates:
        try:
            return json.loads(candidate.strip())
        except (json.JSONDecodeError, TypeError):
            continue
    return None
