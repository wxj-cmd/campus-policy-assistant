"""政策助手 Agent — 基于原生 function calling 的工具调用循环。

与旧版手写正则 ReAct 的区别：
- 工具由 JSON Schema 描述，模型通过 function calling 发起调用，不再解析 "Action: search(...)" 文本。
- 工具在服务端绑定用户角色，模型无法伪造身份越权检索。
- 工具执行结果以 ToolMessage 回灌模型，形成真正的观察—决策闭环。
- 支持追问、转人工、文档深读和多主题对比。
"""
import logging
from typing import Dict, List

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from backend.config import AGENT_MAX_STEPS
from backend.services.memory import build_memory_context
from backend.services.tools import TERMINAL_TOOLS, build_tools

logger = logging.getLogger(__name__)

AGENT_SYSTEM_PROMPT = """你是攀枝花学院智能政策助手，具备调用工具自主查证的能力。

【工作方式】
1. 回答制度问题前必须先用 search_policy 检索；涉及具体条款时用 get_document_chunks 深读原文。
2. 比较新旧政策或两个制度时，调用 compare_policies。
3. 不确定文件范围时，调用 list_available_policies。
4. 关系型问题（谁发布/谁负责解释/依据哪些文件/某主题下有哪些规定/替代了哪些旧文件）
   用 query_knowledge_graph 查图：这类问题问的是文件之间的关系，文本相似度检索答不准。
   图谱返回的 facts 里已标明真实关系，回答时必须沿用，不得把"负责解释"说成"发布"。
5. 信息缺失时调用 clarify 向用户追问；涉及申诉、处分认定、跨部门协调或知识库无法覆盖时调用 escalate 转人工。
6. 证据充分后调用 finish 结束工具阶段；不要无意义地重复相同检索。
7. 最终回答只能依据工具返回的文档，不得编造文件名或条款。

【输出语言】中文。工具调用阶段不需要向用户解释过程。
"""


class PolicyAgent:
    """可审计、可降级的工具调用 Agent。"""

    def __init__(self, llm_service, vector_store, max_steps: int = AGENT_MAX_STEPS):
        self.llm = llm_service
        self.vs = vector_store
        self.max_steps = max_steps

    async def run(self, question: str, history: List[Dict], role: str,
                  conversation_id: int = None) -> Dict:
        state: Dict = {}
        tools = build_tools(role, state)
        # 工具异常与链路降级要能被上层追踪到（否则 trace 无法打 TOOL_FAILURE/FALLBACK）
        tool_errors: List[str] = state.setdefault("tool_errors", [])
        fallback_reason = ""

        memory = build_memory_context(conversation_id) if conversation_id else ""
        history_text = "\n".join(
            f"用户：{h.get('question', '')}\n助手：{h.get('answer', '')}"
            for h in history[-4:]
        )
        context = ""
        if memory:
            context += f"\n【长期对话摘要】\n{memory}\n"
        if history_text:
            context += f"\n【近期对话】\n{history_text}\n"

        messages = [
            SystemMessage(content=AGENT_SYSTEM_PROMPT),
            HumanMessage(content=f"{context}\n【当前问题】\n{question}"),
        ]

        try:
            for step in range(self.max_steps):
                response = await self.llm.ainvoke_lc(messages, tools)
                calls = getattr(response, "tool_calls", None) or []
                if not calls:
                    logger.info("[Agent] 第 %d 步未发起工具调用，进入生成", step + 1)
                    break

                messages.append(response)
                terminal = None
                for call in calls:
                    name = call.get("name", "")
                    args = call.get("args") or {}
                    tool = next((t for t in tools if t.name == name), None)
                    if tool is None:
                        result = f"未知工具：{name}"
                    else:
                        try:
                            result = await tool.ainvoke(args)
                        except Exception as exc:
                            logger.warning("[Agent] 工具 %s 执行失败: %s", name, exc)
                            result = f"工具执行失败：{exc}"
                            tool_errors.append(f"{name}: {type(exc).__name__}")
                    messages.append(ToolMessage(content=str(result), tool_call_id=call.get("id", "")))
                    if name in TERMINAL_TOOLS:
                        terminal = name

                if terminal == "clarify":
                    return {
                        "type": "clarify",
                        "question": state.get("clarification", "请问您能提供更多细节吗？"),
                        "actions": state.get("actions", []),
                    }
                if terminal == "escalate":
                    return {
                        "type": "escalate",
                        "reason": state.get("escalation", "问题超出自动解答范围"),
                        "actions": state.get("actions", []),
                    }
                if terminal == "finish":
                    break
        except Exception as exc:
            logger.error("[Agent] function calling 不可用或执行异常，降级为直接检索: %s", exc)
            fallback_reason = f"function_calling_error: {type(exc).__name__}"

        docs = state.get("docs", [])
        if not docs:
            docs = [doc for doc, _ in self.vs.search(question, k=8, role=role)]
            # Agent 没攒下任何证据、只能退回直检：属于链路降级，需要被追踪
            if not fallback_reason:
                fallback_reason = "agent_no_evidence"

        return {
            "type": "answer",
            "docs": docs,
            "actions": state.get("actions", []),
            "tool_errors": tool_errors,
            "fallback_reason": fallback_reason,
            "tool_used": bool(state.get("actions")),
        }


# 兼容旧调用方
QAAgent = PolicyAgent
