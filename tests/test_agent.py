"""Agent function calling 闭环测试（不依赖真实模型）。"""
import asyncio

from langchain_core.messages import AIMessage

from backend.services.agent import PolicyAgent


class FakeVectorStore:
    def __init__(self):
        self.calls = []

    def search(self, query, k=8, role="student"):
        self.calls.append((query, role))
        return [({"metadata": {"source": "学籍管理办法.pdf"}, "content": "内容"}, 1.0)]

    def get_by_source(self, source, role="student", limit=5):
        return self.search(source, limit, role)

    def list_sources(self, role="student", keyword=""):
        return ["学籍管理办法.pdf"]


class FakeLLM:
    """第一轮调用 search_policy，第二轮调用 finish。"""

    def __init__(self):
        self.step = 0

    async def ainvoke_lc(self, messages, tools=None):
        self.step += 1
        if self.step == 1:
            return AIMessage(
                content="",
                tool_calls=[{"name": "search_policy", "args": {"query": "学籍条件", "top_k": 3}, "id": "c1"}],
            )
        return AIMessage(content="", tool_calls=[])


def test_agent_uses_tool_and_returns_docs():
    agent = PolicyAgent(FakeLLM(), FakeVectorStore())
    result = asyncio.run(agent.run("学籍条件是什么", [], "student"))
    assert result["type"] == "answer"
    assert result["tool_used"] is True
    assert result["docs"][0]["metadata"]["source"] == "学籍管理办法.pdf"
