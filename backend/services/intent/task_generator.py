"""提示词构造：把意图、上下文、历史拼成生成用 messages。

只负责拼装，不做判定、不调模型。放在单独文件是因为"提示词怎么写"与
"意图怎么判"是两类改动，混在一起时改提示词会牵动判定逻辑的测试。
"""
from typing import Dict, List

from backend.config import PROMPT_HISTORY_TURNS, SYSTEM_PROMPT

# 子意图优先级排序用，数值越小越靠前
_PRIORITY_ORDER = {"high": 0, "medium": 1, "low": 2}


def _history_messages(history: List[Dict]) -> List[Dict[str, str]]:
    messages: List[Dict[str, str]] = []
    for item in (history or [])[-PROMPT_HISTORY_TURNS:]:
        messages.append({"role": "user", "content": item.get("question", "")})
        messages.append({"role": "assistant", "content": item.get("answer", "")})
    return messages


def _context_block(contexts: List[Dict]) -> str:
    text = ""
    for index, ctx in enumerate(contexts, 1):
        source = ctx.get("metadata", {}).get("source", "")
        text += f"\n【参考文档{index}】来源：{source}\n{ctx.get('content', '')}\n"
    return text


def build_multi_intent_prompt(query: str, intents: List[Dict],
                              contexts: List[Dict], history: List[Dict]) -> List[Dict]:
    """多意图：按优先级逐段回答，缺依据的子意图要明说。"""
    sorted_intents = sorted(
        intents, key=lambda x: _PRIORITY_ORDER.get(x.get("priority", "medium"), 1)
    )
    intents_text = ""
    for index, intent in enumerate(sorted_intents, 1):
        tag = "【核心】" if intent.get("priority") == "high" else "【次要】"
        intents_text += f"\n{index}. {tag} {intent.get('subject', '')}"

    user_prompt = f"""用户的问题包含多个子意图，请按优先级依次回答。

用户原始问题：{query}

识别到的子意图（按优先级排序）：
{intents_text}

【参考文档】
{_context_block(contexts)}

回答时请使用自然段落文字，仅用 **文字** 强调关键信息，不要使用 Markdown 格式符号。如果某个子意图缺乏文档支持，明确说明"""

    return (
        [{"role": "system", "content": SYSTEM_PROMPT}]
        + _history_messages(history)
        + [{"role": "user", "content": user_prompt}]
    )


def build_multi_scheme_prompt(query: str, approaches: List[str],
                              contexts: List[Dict], history: List[Dict]) -> List[Dict]:
    """宽泛问题：按多套方案分角度覆盖，避免只答一半。"""
    schemes_text = "\n".join(f"{i + 1}. {s}" for i, s in enumerate(approaches))
    user_prompt = f"""用户的问题「{query}」涉及范围较广，请从以下几个角度分别回答：

{schemes_text}

【参考文档】
{_context_block(contexts)}

回答时请使用自然段落文字，仅用 **文字** 强调关键信息，不要使用 Markdown 格式符号。如果某个方案缺乏文档支持，明确说明"""

    return (
        [{"role": "system", "content": SYSTEM_PROMPT}]
        + _history_messages(history)
        + [{"role": "user", "content": user_prompt}]
    )
