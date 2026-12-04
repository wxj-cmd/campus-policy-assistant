"""Agent 工具证据累积测试：多轮调用不得覆盖先前证据。"""
import asyncio

from backend.services import tools as tools_module


class FakeVectorStore:
    """不同检索词返回不同来源，用于检测证据是否被覆盖。"""

    def search(self, query, k=8, role="student"):
        return [({"metadata": {"source": f"{query}.pdf"}, "content": query}, 1.0)]

    def get_by_source(self, source, role="student", limit=5):
        return [({"metadata": {"source": source}, "content": source}, 1.0)]


def test_evidence_accumulates_across_tool_calls(monkeypatch):
    monkeypatch.setattr(tools_module, "vector_store", FakeVectorStore())
    state = {}
    built = {t.name: t for t in tools_module.build_tools("student", state)}

    async def run():
        await built["search_policy"].ainvoke({"query": "奖学金", "top_k": 3})
        await built["search_policy"].ainvoke({"query": "转专业", "top_k": 3})
        await built["get_document_chunks"].ainvoke({"source": "学籍管理办法"})

    asyncio.run(run())

    sources = {d["metadata"]["source"] for d in state["docs"]}
    assert sources == {"奖学金.pdf", "转专业.pdf", "学籍管理办法"}, (
        f"多轮工具调用后应保留全部证据，实际只剩 {sources}"
    )
    assert len(state["actions"]) == 3


def test_evidence_dedup_across_tool_calls(monkeypatch):
    monkeypatch.setattr(tools_module, "vector_store", FakeVectorStore())
    state = {}
    built = {t.name: t for t in tools_module.build_tools("student", state)}

    async def run():
        await built["search_policy"].ainvoke({"query": "奖学金", "top_k": 3})
        await built["search_policy"].ainvoke({"query": "奖学金", "top_k": 3})

    asyncio.run(run())

    assert len(state["docs"]) == 1, "相同片段重复检索应去重"
