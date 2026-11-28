"""对话长期记忆：把超出短窗口的历史压缩成摘要，供 Agent 后续轮次使用。"""
import logging
from typing import Dict, List

from backend.database import get_conversation_messages, get_conversation_summary, save_conversation_summary

logger = logging.getLogger(__name__)

SUMMARY_THRESHOLD = 12
KEEP_RECENT = 4


def build_memory_context(conversation_id: int) -> str:
    """返回可供 Agent 使用的长期摘要；没有则为空字符串。"""
    return get_conversation_summary(conversation_id)


async def maybe_summarize(conversation_id: int, llm_service) -> bool:
    """消息数超过阈值时，把较早的对话压缩成摘要并落库。"""
    messages = get_conversation_messages(conversation_id)
    if len(messages) < SUMMARY_THRESHOLD:
        return False

    older = messages[:-KEEP_RECENT]
    lines = []
    for msg in older:
        role = "用户" if msg["role"] == "user" else "助手"
        content = " ".join(msg["content"].split())[:300]
        lines.append(f"{role}：{content}")

    prompt = (
        "请把下面这段校园政策咨询对话压缩为不超过 200 字的中文摘要，"
        "保留用户身份、已确认的事实和尚未解决的问题，不要添加原文没有的信息。\n\n"
        + "\n".join(lines)
    )
    try:
        summary = await llm_service.think([{"role": "user", "content": prompt}])
    except Exception as exc:  # 摘要失败不应影响主问答
        logger.warning("对话摘要生成失败: %s", exc)
        return False

    if not summary:
        return False

    save_conversation_summary(conversation_id, summary[:500])
    return True


def history_pairs(messages: List[Dict], limit: int = 4) -> List[Dict]:
    """把消息列表压缩为最近的问答对，供提示词使用。"""
    history: List[Dict] = []
    for msg in messages[-limit * 2:]:
        if msg["role"] == "user":
            history.append({"question": msg["content"]})
        elif msg["role"] == "assistant" and history:
            history[-1]["answer"] = msg["content"]
    return history
