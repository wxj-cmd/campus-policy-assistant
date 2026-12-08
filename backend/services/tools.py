"""Agent 工具注册表。

工具是真实可执行函数，通过 OpenAI 兼容 function calling 暴露给 LLM。
角色权限在构建工具时绑定，LLM 无法越过自己的身份读取教师专属文档。
"""
import json
import logging
from typing import Dict, List

from langchain_core.tools import StructuredTool
from pydantic import BaseModel, Field

from backend.services.vector_store import vector_store

logger = logging.getLogger(__name__)

TERMINAL_TOOLS = {"finish", "clarify", "escalate"}


class SearchPolicyArgs(BaseModel):
    query: str = Field(description="检索关键词或自然语言问题")
    top_k: int = Field(default=5, ge=1, le=10, description="返回文档片段数量")


class GetDocumentArgs(BaseModel):
    source: str = Field(description="文件名或文件名片段，来自搜索结果")
    limit: int = Field(default=3, ge=1, le=8, description="最多返回几个片段")


class CompareArgs(BaseModel):
    topic_a: str = Field(description="第一个政策主题或文件名")
    topic_b: str = Field(description="第二个政策主题或文件名")
    top_k: int = Field(default=3, ge=1, le=5, description="每个主题取几条")


class ListSourcesArgs(BaseModel):
    keyword: str = Field(default="", description="可选的文件名筛选词")


class ClarifyArgs(BaseModel):
    question: str = Field(description="需要向用户追问的具体问题")


class EscalateArgs(BaseModel):
    reason: str = Field(description="为什么无法自动解答，需要人工介入")


class FinishArgs(BaseModel):
    ready: bool = Field(default=True, description="确认信息已充分，可以生成最终回答")


class GraphQueryArgs(BaseModel):
    entity: str = Field(
        description="要查的实体：政策全称或简称、部门名（如“学生处”“教务处”）、业务主题（如“学籍”）"
    )
    relation: str = Field(
        default="",
        description=(
            "关系类型，可填英文键或中文：published_by/发布、responsible_by/负责解释、"
            "based_on/依据、supersedes/替代、belongs_to/属于主题、applies_to/适用对象、"
            "has_clause/关键条款。留空表示返回该实体的全部关系"
        ),
    )


def _compact(docs: List[Dict], limit: int = 8) -> str:
    """把文档片段压缩成工具观察结果，控制 token 消耗。"""
    output = []
    for doc in docs[:limit]:
        metadata = doc.get("metadata", {})
        output.append({
            "source": metadata.get("source", ""),
            "chunk_id": metadata.get("chunk_id", ""),
            "permission": metadata.get("permission", "student"),
            "content": doc.get("content", "")[:600],
        })
    return json.dumps(output, ensure_ascii=False)


def build_tools(role: str, state: Dict) -> List[StructuredTool]:
    """按当前用户角色构建工具集。state 用于累计 Agent 检索到的文档。"""
    docs: List[Dict] = state.setdefault("docs", [])
    actions: List[str] = state.setdefault("actions", [])

    def remember(new_docs: List[Dict]) -> List[Dict]:
        # 必须原地更新：docs 是闭包持有的同一个 list，state["docs"] 也指向它。
        # 若改成 state["docs"] = unique 重新绑定，闭包里的 docs 仍指向旧 list，
        # 下一轮工具调用会丢失之前累积的证据（多跳/对比类问题会缺文档）。
        seen = set()
        unique = []
        for doc in list(docs) + new_docs:
            key = (doc.get("metadata", {}).get("source", ""), doc.get("content", "")[:80])
            if key not in seen:
                seen.add(key)
                unique.append(doc)
        docs[:] = unique
        return docs

    async def search_policy(query: str, top_k: int = 5) -> str:
        actions.append(f"search_policy({query})")
        results = vector_store.search(query, k=top_k, role=role)
        found = [doc for doc, _ in results]
        remember(found)
        logger.info("Agent tool search_policy role=%s query=%s hits=%d", role, query, len(found))
        return _compact(found, top_k) if found else "未检索到相关文档，请换一种说法或扩大关键词。"

    async def get_document_chunks(source: str, limit: int = 3) -> str:
        actions.append(f"get_document_chunks({source})")
        found = [doc for doc, _ in vector_store.get_by_source(source, role=role, limit=limit)]
        remember(found)
        return _compact(found, limit) if found else f"未找到名为“{source}”的可见文档。"

    async def compare_policies(topic_a: str, topic_b: str, top_k: int = 3) -> str:
        actions.append(f"compare_policies({topic_a} / {topic_b})")
        left = [doc for doc, _ in vector_store.search(topic_a, k=top_k, role=role)]
        right = [doc for doc, _ in vector_store.search(topic_b, k=top_k, role=role)]
        remember(left + right)
        return json.dumps({
            "topic_a": {"query": topic_a, "evidence": json.loads(_compact(left, top_k))},
            "topic_b": {"query": topic_b, "evidence": json.loads(_compact(right, top_k))},
        }, ensure_ascii=False)

    async def list_available_policies(keyword: str = "") -> str:
        actions.append(f"list_available_policies({keyword})")
        sources = vector_store.list_sources(role=role, keyword=keyword)
        return json.dumps(sources[:80], ensure_ascii=False) if sources else "当前角色没有可见文档。"

    async def query_knowledge_graph(entity: str, relation: str = "") -> str:
        actions.append(f"query_knowledge_graph({entity}/{relation})")
        from backend.services.kg.retriever import get_graph_retriever

        try:
            retriever = get_graph_retriever()
        except Exception as exc:  # noqa: BLE001 - 图谱不可用时不影响其它工具
            logger.warning("图谱工具不可用：%s", exc)
            return "图谱服务当前不可用，请改用 search_policy 检索。"

        result = retriever.query_entity(entity, relation, role=role)
        if not result.hits and not result.facts:
            return (
                f"图谱中没有找到与“{entity}”相关的节点。"
                "请确认实体名称，或改用 search_policy 做全文检索。"
            )

        # 命中的政策要进证据池：引用校验只认检索到的片段，图谱单独查到的东西
        # 若不 remember，模型据此作答会被判成幻觉引用。
        chunks = retriever.evidence_chunks(result.hits, entity, role=role)
        remember(chunks)
        logger.info(
            "Agent tool query_knowledge_graph role=%s entity=%s rel=%s hits=%d facts=%d",
            role, entity, relation or "*", len(result.hits), len(result.facts),
        )
        return json.dumps({
            "anchor": result.anchor,
            "facts": result.facts,
            "policies": [
                {"source": h.source, "title": h.title, "relation": h.relation}
                for h in result.hits
            ],
            "evidence": json.loads(_compact(chunks, 4)),
            "note": (
                "请求的指定关系在图上没有边，已退回全部关系；"
                "facts 中给出的是真实关系，请勿改写"
                if result.relation_fallback else ""
            ),
        }, ensure_ascii=False)

    async def clarify(question: str) -> str:
        actions.append(f"clarify({question})")
        state["clarification"] = question
        return "已向用户追问。"

    async def escalate(reason: str) -> str:
        actions.append(f"escalate({reason})")
        state["escalation"] = reason
        return "已创建人工服务请求。"

    async def finish(ready: bool = True) -> str:
        actions.append("finish()")
        state["finished"] = ready
        return "可以生成回答。"

    return [
        StructuredTool.from_function(
            coroutine=search_policy, name="search_policy",
            description="搜索学校制度知识库。需要具体条款、条件、流程时优先调用。",
            args_schema=SearchPolicyArgs,
        ),
        StructuredTool.from_function(
            coroutine=get_document_chunks, name="get_document_chunks",
            description="按文件名深入读取某份制度文档的多个片段，用于核实细节。",
            args_schema=GetDocumentArgs,
        ),
        StructuredTool.from_function(
            coroutine=compare_policies, name="compare_policies",
            description="对比两份制度或两种口径，例如新旧学籍管理办法。",
            args_schema=CompareArgs,
        ),
        StructuredTool.from_function(
            coroutine=list_available_policies, name="list_available_policies",
            description="列出当前身份可见的规章制度文件名，用于确认范围。",
            args_schema=ListSourcesArgs,
        ),
        StructuredTool.from_function(
            coroutine=query_knowledge_graph, name="query_knowledge_graph",
            description=(
                "按结构化关系查知识图谱，适合关系型问题：某部门发布了/负责解释哪些文件、"
                "某办法依据了哪些文件、某主题下有哪些规定、某办法替代了哪些旧文件。"
                "这类问题靠文本相似度检索答不准，必须查图。"
            ),
            args_schema=GraphQueryArgs,
        ),
        StructuredTool.from_function(
            coroutine=clarify, name="clarify",
            description="信息不足时向用户追问，调用后本轮结束。",
            args_schema=ClarifyArgs,
        ),
        StructuredTool.from_function(
            coroutine=escalate, name="escalate",
            description="涉及申诉、处分认定、跨部门协调或知识库无法覆盖时转人工，调用后本轮结束。",
            args_schema=EscalateArgs,
        ),
        StructuredTool.from_function(
            coroutine=finish, name="finish",
            description="信息充分时结束工具调用，进入回答生成。",
            args_schema=FinishArgs,
        ),
    ]


def get_tools() -> List[StructuredTool]:
    """兼容旧代码的工厂函数；实际使用前应调用 build_tools(role, state)。"""
    return build_tools("student", {})
