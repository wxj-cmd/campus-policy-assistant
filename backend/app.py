"""
攀枝花学院智能政策助手 - API 主入口
"""
import sys
import logging
from contextlib import asynccontextmanager
from pathlib import Path

# Windows 控制台强制 UTF-8；测试框架会接管 stdout，此时不要重复包装
if sys.platform == "win32" and "pytest" not in sys.modules:
    import io
    if getattr(sys.stdout, "buffer", None) and sys.stdout.encoding.lower() != "utf-8":
        sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
    if getattr(sys.stderr, "buffer", None) and sys.stderr.encoding.lower() != "utf-8":
        sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fastapi import FastAPI, HTTPException, Depends, Request, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse, FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from pydantic import BaseModel
from typing import List, Optional

from backend.database import init_database
from backend.services.auth_service import (
    login_user, register_user, refresh_access_token,
    get_current_user_from_token, get_client_ip
)
from backend.services.vector_store import vector_store
from backend.services.llm import (
    llm, AnswerCleaner, StreamSanitizer, generation_interrupted,
)
from backend.services.query_processor import query_processor
from backend.services.agent import QAAgent
from backend.services.sensitive_word import contains_sensitive, mask
from backend.services.answer_cache import answer_cache
from backend.services.citation import verify_citations, append_source_block
from backend.services.memory import maybe_summarize, history_pairs
from backend.services.tracing import (
    RequestIdMiddleware, TraceBuilder, install_request_id_logging,
    intent_type_from_processed, new_request_id, tracing_enabled,
)
from backend.constants import (
    ANOMALY_TAG_LABELS, AnomalyTag, IntentType, RouteChannel, TraceStatus,
)
from backend.config import (
    APP_NAME, APP_VERSION, LOG_LEVEL, ALLOWED_ORIGINS,
    SENSITIVE_WORD_ENABLED, validate_config,
    FAST_RAG_TOP_K, SUB_INTENT_TOP_K, CONVERSATION_TITLE_MAX_LEN,
    GRAPH_FUSION_ENABLED, GRAPH_ROUTE_ENABLED,
)
from backend.services.kg.retriever import get_graph_retriever

from backend.database import (
    create_conversation, get_user_conversations, get_conversation,
    update_conversation_title, delete_conversation,
    get_conversation_messages, add_message, add_audit_log, finalize_turn,
    list_users, update_user_status, update_user_role,
    get_audit_logs, get_user_by_username, create_escalation,
    list_escalations, update_escalation_status, get_admin_overview,
    add_query_trace, list_query_traces, get_query_trace, count_anomaly_tags,
)

logging.basicConfig(
    level=getattr(logging, LOG_LEVEL, logging.INFO),
    format="%(asctime)s %(levelname)s [%(request_id)s] %(name)s | %(message)s",
)
logger = logging.getLogger(__name__)
install_request_id_logging()

# ==================== 初始化 ====================
init_database()


@asynccontextmanager
async def lifespan(_app):
    validate_config()
    vector_store.load()
    logger.info("系统启动完成，知识库共 %d 条", len(vector_store.documents))
    yield


app = FastAPI(title=APP_NAME, version=APP_VERSION, lifespan=lifespan)

# 链路追踪中间件：生成/透传 requestId，回显到响应头。放在 CORS 之后添加，
# 使其成为最外层（Starlette 后添加者先执行），保证异常响应也带 X-Request-ID。
app.add_middleware(RequestIdMiddleware)

app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_methods=["GET", "POST", "PUT", "DELETE"],
    allow_headers=["Authorization", "Content-Type"],
    allow_credentials=False,
)

# 前端静态文件
FRONTEND_DIR = ROOT / "frontend" / "dist"
if FRONTEND_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")

security = HTTPBearer(auto_error=False)

# ==================== 依赖注入 ====================

async def get_current_user(credentials: HTTPAuthorizationCredentials = Depends(security)):
    """获取当前登录用户"""
    if not credentials:
        raise HTTPException(status_code=401, detail="请先登录")
    user = get_current_user_from_token(credentials.credentials)
    if not user:
        raise HTTPException(status_code=401, detail="登录已过期或 Token 无效")
    return user


async def require_admin(user: dict = Depends(get_current_user)):
    """要求管理员权限"""
    if user["role"] not in ("admin", "super_admin"):
        raise HTTPException(status_code=403, detail="权限不足，需要管理员权限")
    return user


async def require_super_admin(user: dict = Depends(get_current_user)):
    """要求超级管理员权限"""
    if user["role"] != "super_admin":
        raise HTTPException(status_code=403, detail="权限不足，需要超级管理员权限")
    return user


# ==================== 数据模型 ====================

class LoginRequest(BaseModel):
    username: str
    password: str


class RegisterRequest(BaseModel):
    username: str
    password: str
    display_name: str
    college: str
    email: str = ""
    phone: str = ""


class RefreshTokenRequest(BaseModel):
    refresh_token: str


class ChatRequest(BaseModel):
    question: str
    conversation_id: Optional[int] = None
    stream: bool = True


class CreateConversationRequest(BaseModel):
    title: str = "新对话"


class UpdateTitleRequest(BaseModel):
    title: str


class EscalationRequest(BaseModel):
    question: str = ""
    reason: str = "用户请求人工协助"
    conversation_id: Optional[int] = None


class UpdateEscalationRequest(BaseModel):
    status: str


# ==================== 认证接口 ====================

@app.post("/api/auth/login")
async def login(req: LoginRequest, request: Request):
    """用户登录"""
    ip = get_client_ip(request)
    result = login_user(req.username, req.password, ip)
    if not result["success"]:
        raise HTTPException(status_code=401, detail=result["message"])
    return result


@app.post("/api/auth/register")
async def register(req: RegisterRequest, request: Request):
    """用户注册"""
    ip = get_client_ip(request)
    result = register_user(
        username=req.username,
        password=req.password,
        display_name=req.display_name,
        college=req.college,
        email=req.email,
        phone=req.phone,
        ip_address=ip
    )
    if not result["success"]:
        raise HTTPException(status_code=400, detail=result["message"])
    return result


@app.post("/api/auth/refresh")
async def refresh_token(req: RefreshTokenRequest):
    """刷新 Token"""
    result = refresh_access_token(req.refresh_token)
    if not result:
        raise HTTPException(status_code=401, detail="Refresh Token 无效或已过期")
    return result


@app.get("/api/auth/me")
async def get_me(user: dict = Depends(get_current_user)):
    """获取当前用户信息"""
    return user


# ==================== 对话管理接口 ====================

@app.post("/api/conversations")
async def new_conversation(req: CreateConversationRequest, user: dict = Depends(get_current_user)):
    """新建对话"""
    conv = create_conversation(user["id"], req.title)
    return conv


@app.get("/api/conversations")
async def list_conversations(user: dict = Depends(get_current_user)):
    """获取用户的对话列表"""
    convs = get_user_conversations(user["id"])
    return convs


@app.get("/api/conversations/{conv_id}")
async def get_conversation_detail(conv_id: int, user: dict = Depends(get_current_user)):
    """获取对话详情及消息"""
    conv = get_conversation(conv_id)
    if not conv:
        raise HTTPException(status_code=404, detail="对话不存在")
    if conv["user_id"] != user["id"] and user["role"] not in ("admin", "super_admin"):
        raise HTTPException(status_code=403, detail="无权访问该对话")

    messages = get_conversation_messages(conv_id)
    return {"conversation": conv, "messages": messages}


@app.put("/api/conversations/{conv_id}/title")
async def update_title(conv_id: int, req: UpdateTitleRequest, user: dict = Depends(get_current_user)):
    """更新对话标题"""
    conv = get_conversation(conv_id)
    if not conv:
        raise HTTPException(status_code=404, detail="对话不存在")
    if conv["user_id"] != user["id"]:
        raise HTTPException(status_code=403, detail="无权修改该对话")
    update_conversation_title(conv_id, req.title)
    return {"success": True}


@app.delete("/api/conversations/{conv_id}")
async def delete_conversation_api(conv_id: int, user: dict = Depends(get_current_user),
                                   request: Request = None):
    """删除对话"""
    conv = get_conversation(conv_id)
    if not conv:
        raise HTTPException(status_code=404, detail="对话不存在")
    if conv["user_id"] != user["id"] and user["role"] not in ("admin", "super_admin"):
        raise HTTPException(status_code=403, detail="无权删除该对话")

    delete_conversation(conv_id)

    # 审计日志
    ip = get_client_ip(request) if request else ""
    add_audit_log(user["id"], user["username"], "delete_conversation",
                  {"conversation_id": conv_id}, ip)

    return {"success": True}


# ==================== 问答接口 ====================

def _make_title(question: str) -> str:
    limit = CONVERSATION_TITLE_MAX_LEN
    return question[:limit] + ("..." if len(question) > limit else "")


def _pending_title(conv: Optional[dict], question: str) -> Optional[str]:
    """会话仍是默认标题时返回新标题；随收尾事务一起提交，少一次独立写库。"""
    if conv and conv.get("title") == "新对话":
        return _make_title(question)
    return None


def _graph_fuse(
    query: str, results: List, k: int, role: str
) -> tuple:
    """把图谱召回融进向量检索结果。

    图谱是**增量**而非替代：它只在能链接到实体时出手，链接不到就原样返回向量
    结果。这样普通事实问题不会因为图谱没命中而变差——消融实验里这一点必须成立，
    否则"融合有效"可能只是"向量被图谱拖累"的反面。

    Returns:
        (融合后结果, 供 trace 使用的观测信息)。任何异常都不抛出——图谱是增强项，
        不该让整条问答链路失败。
    """
    if not GRAPH_FUSION_ENABLED:
        return results, {}
    try:
        fused, meta = get_graph_retriever().fuse(query, results, k=k, role=role)
        return fused, meta
    except Exception as exc:  # noqa: BLE001 - 图谱异常降级，不影响主链路
        logger.warning("图谱融合失败，退回纯向量检索：%s", exc, exc_info=True)
        return results, {"graph_error": str(exc)[:200]}


def _trace_row(trace: TraceBuilder, status: TraceStatus = TraceStatus.COMPLETED):
    """生成待落库的 trace 行；追踪关闭时返回 None（业务写入不受影响）。"""
    row = trace.finish(status)
    return row if tracing_enabled() else None


def _mark_generation_outcome(trace: TraceBuilder, full_answer: str) -> None:
    """按生成结果标记 outcome。

    ``llm.chat_with_messages`` 在调用失败时不抛异常，而是往流里写一段
    ``[生成中断: ...]``。若不识别这个标记，一次失败会被记成"正常回答且无异常
    标签"——用户看到报错、管理端却一切正常，等于追踪失效。
    """
    if generation_interrupted(full_answer):
        trace.outcome = "error"
        trace.error = "大模型生成中断"
        trace.fallback_reason = "大模型生成中断（调用失败），回答内容不可用"
    else:
        trace.outcome = "answer"


@app.post("/api/chat")
async def chat(req: ChatRequest, user: dict = Depends(get_current_user), request: Request = None):
    """发送消息并获取回答（支持智能查询处理）。

    trace 生命周期：入口创建 → 各分支填充 → 收尾时与助手消息、审计日志同事务落库。
    requestId 必须显式传进流式生成器：生成器在响应开始后才执行，contextvar 未必还在。
    """
    if not req.question.strip():
        raise HTTPException(status_code=400, detail="问题不能为空")

    request_id = getattr(getattr(request, "state", None), "request_id", "") or new_request_id()
    ip = get_client_ip(request) if request else ""
    role = user.get("role", "student")

    # 如果没有指定对话，创建一个新的
    conversation_id = req.conversation_id
    if not conversation_id:
        conv = create_conversation(user["id"], _make_title(req.question))
        conversation_id = conv["id"]
    else:
        conv = get_conversation(conversation_id)
        if not conv:
            raise HTTPException(status_code=404, detail="对话不存在")
        if conv["user_id"] != user["id"]:
            raise HTTPException(status_code=403, detail="无权在该对话中提问")

    trace = TraceBuilder(
        request_id=request_id,
        question=req.question,
        user_id=user["id"],
        username=user["username"],
        role=role,
        conversation_id=conversation_id,
    )

    # ===== 敏感词检测：先拦截，再决定是否落库，避免原文入库 =====
    if SENSITIVE_WORD_ENABLED:
        hit, blocked_word = contains_sensitive(req.question)
        if hit:
            refuse_answer = "抱歉，您的问题涉及敏感内容，系统已拦截。请规范提问后重试。"
            add_message(conversation_id, "user", "[已拦截的敏感提问]", request_id=request_id)
            add_message(conversation_id, "assistant", refuse_answer, request_id=request_id)
            async def refuse_response():
                yield refuse_answer
            add_audit_log(user["id"], user["username"], "chat_blocked",
                          {"conversation_id": conversation_id,
                           "question": mask(req.question)[:100],
                           "blocked_word": blocked_word}, ip, request_id=request_id)
            trace.route_reason = "sensitive_blocked"
            trace.outcome = "refuse"
            add_query_trace(_trace_row(trace))
            new_title = _pending_title(conv, req.question)
            if new_title:
                update_conversation_title(conversation_id, new_title)
            return StreamingResponse(refuse_response(), media_type="text/plain")

    # ===== 回答缓存检查：相同问题短期内直接返回已有回答，跳过检索与推理 =====
    cached_answer = answer_cache.get(user["id"], req.question)
    if cached_answer:
        add_message(conversation_id, "user", req.question, request_id=request_id)
        add_message(conversation_id, "assistant", cached_answer, request_id=request_id)

        async def cached_response():
            yield cached_answer

        add_audit_log(user["id"], user["username"], "chat",
                      {"conversation_id": conversation_id,
                       "question": req.question[:100],
                       "cached": True}, ip, request_id=request_id)

        # 缓存命中没有走检索，如实记 cached 通道；否则统计"各通道耗时/命中"
        # 时会把缓存请求的平均延迟也算进检索通道，得出反直觉的数字
        trace.set_route(RouteChannel.CACHED, "answer_cache_hit")
        trace.outcome = "answer"
        add_query_trace(_trace_row(trace))

        new_title = _pending_title(conv, req.question)
        if new_title:
            update_conversation_title(conversation_id, new_title)

        return StreamingResponse(cached_response(), media_type="text/plain")

    # 正常提问落库
    add_message(conversation_id, "user", req.question, request_id=request_id)

    # ===== 公共预处理 =====
    cleaned_query = query_processor.preprocessor.clean_noise(req.question)

    # 记录审计日志
    add_audit_log(user["id"], user["username"], "chat",
                  {"conversation_id": conversation_id, "question": req.question[:100]},
                  ip, request_id=request_id)

    # 获取历史消息（提取最近 4 轮问答对）
    all_messages = get_conversation_messages(conversation_id)
    history = history_pairs(all_messages)

    # ===== 路由：SIMPLE/MULTI_INTENT/VAGUE → 快速RAG，COMPLEX → Agent =====
    route_decision = query_processor.route(cleaned_query)
    use_fast_rag = route_decision["use_fast_rag"]
    is_simple = route_decision["is_simple"]
    rule_intents = route_decision["rule_intents"]
    route_intent_type = route_decision["intent_type"]
    route_reason = route_decision["reason"]
    final_query = cleaned_query
    contexts = []
    retrieval_meta: dict = {}

    # 规则文件降级时要能在 trace 里看到，否则会静默按简单问题处理
    if route_decision.get("fallback_reason"):
        trace.fallback_reason = route_decision["fallback_reason"]

    if use_fast_rag:
        trace.set_route(RouteChannel.FAST_RAG, route_reason, is_simple, rule_intents,
                        route_intent_type, route_decision["confidence"], route_reason)
    else:
        trace.set_route(RouteChannel.AGENT, route_reason, is_simple, rule_intents,
                        route_intent_type, route_decision["confidence"], route_reason)

    if use_fast_rag:
        # ========== 快速RAG通道（~80%请求，零额外LLM开销） ==========
        results, retrieval_meta = vector_store.search_with_meta(
            cleaned_query, k=FAST_RAG_TOP_K, role=role
        )
        # 图谱融合：关系型问题（"哪个部门发布""依据哪些文件"）靠向量检索答不了，
        # 这里按图上的边补召回；链接不到实体时原样返回，不影响普通问题。
        results, graph_meta = _graph_fuse(cleaned_query, results, FAST_RAG_TOP_K, role)
        retrieval_meta.update(graph_meta)
        contexts = [r[0] for r in results]
        trace.set_retrieval(contexts, retrieval_meta)

        # 图谱真的出了力才改通道标签：trace 上要能一眼看出这次答案的依据来自图上。
        # 用 relabel 而非 set_route——意图字段已经写过，不能再被重置一次。
        graph_hits = graph_meta.get("graph_hits") or []
        if GRAPH_ROUTE_ENABLED and graph_hits:
            relations = sorted({h.get("relation", "") for h in graph_hits})
            trace.relabel_channel(
                RouteChannel.GRAPH_RAG,
                f"图谱召回 {len(graph_hits)} 份文件（关系：{'/'.join(relations)}）",
            )

        # ===== 越界判定：语义分低且未命中业务主题词 → 直接引导，不进生成 =====
        scope = query_processor.check_scope(
            cleaned_query, retrieval_meta.get("semantic_top"),
            structural_hit=bool(graph_hits),
        )
        if scope.out_of_scope:
            refuse_text = query_processor.out_of_scope_answer()
            async def out_of_scope_response():
                yield refuse_text
            add_message(conversation_id, "assistant", refuse_text, request_id=request_id)
            answer_cache.set(user["id"], req.question, refuse_text)
            trace.intent_type = IntentType.OUT_OF_SCOPE.value
            trace.intent_reason = scope.reason
            trace.route_reason = f"越界拒答（置信度 {scope.confidence:.2f}）：{scope.reason}"
            trace.outcome = "out_of_scope"
            add_query_trace(_trace_row(trace))
            return StreamingResponse(out_of_scope_response(), media_type="text/plain")

        if not contexts:
            hint = "（当前身份：学生，仅可检索公开文档）" if role == "student" else ""
            no_kb_answer = f"抱歉，未找到与您问题相关的文档。{hint}" if role == "student" else "抱歉，未找到与您问题相关的文档。"
            async def no_knowledge():
                yield no_kb_answer
            add_message(conversation_id, "assistant", no_kb_answer, request_id=request_id)
            answer_cache.set(user["id"], req.question, no_kb_answer)
            trace.outcome = "no_context"
            add_query_trace(_trace_row(trace))
            return StreamingResponse(no_knowledge(), media_type="text/plain")

        # 智能查询处理（多意图拆分、模糊追问等）
        async def retrieve_for_intent(subject: str):
            sub_results = vector_store.search(subject, k=SUB_INTENT_TOP_K, role=role)
            return [r[0] for r in sub_results]

        processed = await query_processor.process(
            query=req.question,
            contexts=contexts,
            history=history,
            role=role,
            llm_chat_func=llm.chat_with_messages,
            retrieve_func=retrieve_for_intent
        )
        trace.intent_type = intent_type_from_processed(processed["type"])
        # L3 大模型分析降级时记录原因，FALLBACK 标签据此生成
        if processed.get("fallback_reason"):
            trace.fallback_reason = processed["fallback_reason"]

        # RAG-追问
        if processed["type"] == "clarify":
            clarification = processed["clarification"]
            questions = clarification.get("questions", [])
            ambiguity = clarification.get("ambiguity", {})
            clarify_text = "🤔 我需要确认一下：\n\n"
            for q in questions:
                clarify_text += f"- {q}\n"
            if ambiguity.get("missing_params"):
                clarify_text += "\n💡 提示：请补充以下信息：\n"
                for p in ambiguity["missing_params"]:
                    clarify_text += f"  - {p}\n"
            async def clarify_response():
                yield clarify_text
            add_message(conversation_id, "assistant", clarify_text, request_id=request_id)
            answer_cache.set(user["id"], req.question, clarify_text)
            trace.outcome = "clarify"
            add_query_trace(_trace_row(trace))
            return StreamingResponse(clarify_response(), media_type="text/plain")

        # RAG-多意图/多方案
        if processed["type"] in ("multi_intent", "multi_scheme"):
            messages = processed["messages"]
            async def generate_processed():
                full_answer = ""
                sanitizer = StreamSanitizer()
                try:
                    async for token in llm.chat_with_messages(messages, stream=True):
                        full_answer += token
                        visible = sanitizer.feed(token)
                        if visible:
                            yield visible
                    tail = sanitizer.flush()
                    if tail:
                        yield tail
                except Exception as exc:
                    logger.exception("多意图回答生成失败 requestId=%s", request_id)
                    trace.error = f"{type(exc).__name__}: {exc}"[:500]
                    trace.outcome = "error"
                    add_query_trace(_trace_row(trace, TraceStatus.FAILED))
                    raise

                cleaned = append_source_block(mask(AnswerCleaner.clean(full_answer)), contexts)
                citation = verify_citations(cleaned, contexts)
                if citation["unknown"]:
                    logger.warning("回答包含未验证引用 requestId=%s: %s",
                                   request_id, citation["unknown"])
                trace.set_citation(citation)
                _mark_generation_outcome(trace, full_answer)
                finalize_turn(
                    conversation_id=conversation_id,
                    assistant_content=cleaned,
                    sources=[ctx["metadata"] for ctx in contexts],
                    trace=_trace_row(trace),
                    user_id=user["id"],
                    username=user["username"],
                    new_title=_pending_title(conv, req.question),
                )
                answer_cache.set(user["id"], req.question, cleaned)
            return StreamingResponse(generate_processed(), media_type="text/plain")

        final_query = processed.get("query", cleaned_query)

    else:
        # ========== Agent 通道：真实 function calling 工具循环 ==========
        agent = QAAgent(llm, vector_store)
        agent_result = await agent.run(
            cleaned_query, history, role, conversation_id=conversation_id
        )
        trace.set_agent(agent_result)
        trace.set_retrieval(agent_result.get("docs") or [], retrieval_meta)

        if agent_result["type"] == "clarify":
            clarify_text = "🤔 " + agent_result["question"]
            finalize_turn(
                conversation_id=conversation_id,
                assistant_content=clarify_text,
                sources=[],
                trace=_trace_row(trace),
                user_id=user["id"],
                username=user["username"],
            )
            trace.outcome = "clarify"
            answer_cache.set(user["id"], req.question, clarify_text)
            async def agent_clarify():
                yield clarify_text
            return StreamingResponse(agent_clarify(), media_type="text/plain")

        if agent_result["type"] == "escalate":
            ticket_id = create_escalation(
                user["id"], conversation_id, req.question, agent_result["reason"]
            )
            escalate_text = (
                "这个问题需要人工老师进一步核实，已为您登记服务请求"
                f"（工单号 #{ticket_id}）。请留意后续通知。"
            )
            trace.outcome = "escalate"
            finalize_turn(
                conversation_id=conversation_id,
                assistant_content=escalate_text,
                sources=[],
                trace=_trace_row(trace),
                user_id=user["id"],
                username=user["username"],
                audit_action="escalation",
                audit_detail={"ticket_id": ticket_id, "reason": agent_result["reason"]},
                ip_address=ip,
            )
            async def agent_escalate():
                yield escalate_text
            return StreamingResponse(agent_escalate(), media_type="text/plain")

        contexts = agent_result["docs"]
        if not contexts:
            no_kb_answer = "抱歉，未找到与您问题相关的文档。请尝试更换关键词或提供更多细节。"
            async def no_knowledge():
                yield no_kb_answer
            add_message(conversation_id, "assistant", no_kb_answer, request_id=request_id)
            answer_cache.set(user["id"], req.question, no_kb_answer)
            trace.outcome = "no_context"
            add_query_trace(_trace_row(trace))
            return StreamingResponse(no_knowledge(), media_type="text/plain")

    # ========== 直接生成（两个通道汇聚于此） ==========
    async def generate():
        full_answer = ""
        sanitizer = StreamSanitizer()
        try:
            async for token in llm.chat(final_query, contexts, history):
                full_answer += token
                visible = sanitizer.feed(token)
                if visible:
                    yield visible
            tail = sanitizer.flush()
            if tail:
                yield tail
        except Exception as exc:
            # 生成中断也要留痕：这是"为什么没答出来"的唯一证据
            logger.exception("回答生成失败 requestId=%s", request_id)
            trace.error = f"{type(exc).__name__}: {exc}"[:500]
            trace.outcome = "error"
            add_query_trace(_trace_row(trace, TraceStatus.FAILED))
            raise

        cleaned = mask(AnswerCleaner.clean(full_answer))
        cleaned = append_source_block(cleaned, contexts)
        citation = verify_citations(cleaned, contexts)
        if citation["unknown"]:
            logger.warning("回答包含未在参考文档中出现的引用 requestId=%s: %s",
                           request_id, citation["unknown"])
        trace.set_citation(citation)
        _mark_generation_outcome(trace, full_answer)
        finalize_turn(
            conversation_id=conversation_id,
            assistant_content=cleaned,
            sources=[ctx["metadata"] for ctx in contexts],
            trace=_trace_row(trace),
            user_id=user["id"],
            username=user["username"],
            audit_action="answer_generated",
            audit_detail={"conversation_id": conversation_id,
                          "citation_valid": citation["valid"],
                          "sources": citation["known"]},
            ip_address=ip,
            new_title=_pending_title(conv, req.question),
        )
        answer_cache.set(user["id"], req.question, cleaned)
        # LLM 摘要调用放在事务之外：在事务里调模型会长时间持有 SQLite 写锁
        await maybe_summarize(conversation_id, llm)

    return StreamingResponse(generate(), media_type="text/plain")


# ==================== 政策浏览接口 ====================

@app.get("/api/policies")
async def list_policies(keyword: str = "", user: dict = Depends(get_current_user)):
    """列出当前角色可见的政策文件（含片段数与权限标记）"""
    role = user.get("role", "student")
    sources = vector_store.list_sources(role=role, keyword=keyword)
    result = []
    for source in sources:
        chunks = 0
        permission = "student"
        for doc in vector_store.documents:
            meta = doc.get("metadata", {})
            if meta.get("source") == source:
                chunks += 1
                permission = meta.get("permission", "student")
        result.append({
            "source": source,
            "chunks": chunks,
            "permission": permission,
        })
    return {"policies": result, "total": len(result)}


@app.get("/api/docs")
async def get_document_detail(source: str = Query(..., description="文件名"),
                              user: dict = Depends(get_current_user)):
    """查看单个政策文件的片段内容（按角色过滤）"""
    role = user.get("role", "student")
    chunks = []
    for doc in vector_store.documents:
        meta = doc.get("metadata", {})
        if meta.get("source") != source:
            continue
        perm = meta.get("permission", "student")
        if role not in ("teacher", "admin", "super_admin") and perm not in ("student", "public"):
            continue
        chunks.append({
            "content": doc.get("content", ""),
            "page": meta.get("page", ""),
            "permission": perm,
        })
    if not chunks:
        raise HTTPException(status_code=404, detail="文件不存在或无权访问")
    return {"source": source, "chunks": chunks, "total": len(chunks)}


@app.get("/api/docs/preview")
async def preview_source_file(source: str = Query(..., description="文件名"),
                              user: dict = Depends(get_current_user)):
    """预览源文件内容：PDF 直接返回，Word 转 PDF 后返回。按角色过滤。"""
    from backend.services.file_preview import find_source_file, ensure_pdf

    role = user.get("role", "student")
    # 权限判定与检索一致：以向量库里该文件的 permission 为准
    perm = None
    for doc in vector_store.documents:
        meta = doc.get("metadata", {})
        if meta.get("source") == source:
            perm = meta.get("permission", "student")
            break
    if perm is None:
        raise HTTPException(status_code=404, detail="文件不存在")
    if role not in ("teacher", "admin", "super_admin") and perm not in ("student", "public"):
        raise HTTPException(status_code=403, detail="无权访问该文件")

    path = find_source_file(source)
    if not path:
        raise HTTPException(status_code=404, detail="源文件不存在")

    pdf = ensure_pdf(path)
    if pdf and pdf.exists():
        return FileResponse(str(pdf), media_type="application/pdf",
                            headers={"Content-Disposition": "inline"})
    raise HTTPException(status_code=415, detail="该文件暂不支持在线预览，请下载原文件查看")


@app.get("/api/docs/file")
async def download_source_file(source: str = Query(..., description="文件名"),
                               user: dict = Depends(get_current_user)):
    """下载源文件。权限判定与检索一致。"""
    from backend.services.file_preview import find_source_file

    role = user.get("role", "student")
    perm = None
    for doc in vector_store.documents:
        meta = doc.get("metadata", {})
        if meta.get("source") == source:
            perm = meta.get("permission", "student")
            break
    if perm is None:
        raise HTTPException(status_code=404, detail="文件不存在")
    if role not in ("teacher", "admin", "super_admin") and perm not in ("student", "public"):
        raise HTTPException(status_code=403, detail="无权访问该文件")

    path = find_source_file(source)
    if not path:
        raise HTTPException(status_code=404, detail="源文件不存在")
    return FileResponse(str(path), filename=source, media_type="application/octet-stream")


# ==================== 转人工工单接口 ====================

@app.post("/api/escalations")
async def submit_escalation(req: EscalationRequest,
                            user: dict = Depends(get_current_user),
                            request: Request = None):
    """用户提交转人工请求"""
    eid = create_escalation(user["id"], req.conversation_id,
                            req.question, req.reason)
    ip = get_client_ip(request) if request else ""
    add_audit_log(user["id"], user["username"], "escalation",
                  {"escalation_id": eid, "reason": req.reason}, ip)
    return {"success": True, "id": eid}


# ==================== 后台管理接口 ====================

@app.get("/api/admin/users")
async def admin_list_users(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    role: str = None,
    status: str = None,
    keyword: str = "",
    admin: dict = Depends(require_admin)
):
    """用户列表"""
    return list_users(page, page_size, role, status, keyword)


@app.put("/api/admin/users/{user_id}/status")
async def admin_update_user_status(
    user_id: int,
    status: str,
    admin: dict = Depends(require_admin),
    request: Request = None
):
    """更新用户状态"""
    if status not in ("active", "disabled"):
        raise HTTPException(status_code=400, detail="无效的状态值")
    success = update_user_status(user_id, status)
    if not success:
        raise HTTPException(status_code=400, detail="操作失败")

    ip = get_client_ip(request) if request else ""
    add_audit_log(admin["id"], admin["username"], "admin_action",
                  {"action": "update_status", "user_id": user_id, "status": status}, ip)
    return {"success": True}


@app.put("/api/admin/users/{user_id}/role")
async def admin_update_user_role(
    user_id: int,
    role: str,
    admin: dict = Depends(require_super_admin),
    request: Request = None
):
    """更新用户角色（仅超级管理员）"""
    if role not in ("student", "teacher", "admin"):
        raise HTTPException(status_code=400, detail="无效的角色值")
    success = update_user_role(user_id, role)
    if not success:
        raise HTTPException(status_code=400, detail="操作失败")

    ip = get_client_ip(request) if request else ""
    add_audit_log(admin["id"], admin["username"], "admin_action",
                  {"action": "update_role", "user_id": user_id, "role": role}, ip)
    return {"success": True}


@app.get("/api/admin/conversations")
async def admin_list_user_conversations(
    username: str = Query(..., description="要查询的用户名"),
    admin: dict = Depends(require_admin)
):
    """查询指定用户的对话列表"""
    user = get_user_by_username(username)
    if not user:
        raise HTTPException(status_code=404, detail="用户不存在")
    convs = get_user_conversations(user["id"])
    return {"username": username, "conversations": convs}


@app.get("/api/admin/conversations/{conv_id}")
async def admin_get_conversation_detail(
    conv_id: int,
    admin: dict = Depends(require_admin)
):
    """查看指定对话的详细内容"""
    conv = get_conversation(conv_id)
    if not conv:
        raise HTTPException(status_code=404, detail="对话不存在")
    messages = get_conversation_messages(conv_id)
    return {"conversation": conv, "messages": messages}


@app.get("/api/admin/logs")
async def admin_get_logs(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    action: str = None,
    username: str = None,
    admin: dict = Depends(require_admin)
):
    """获取审计日志"""
    return get_audit_logs(page, page_size, action, username)


@app.get("/api/admin/traces")
async def admin_list_traces(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    anomaly_tag: str = None,
    channel: str = None,
    status: str = None,
    username: str = None,
    request_id: str = None,
    since: str = None,
    admin: dict = Depends(require_admin)
):
    """问答链路追踪列表（按异常标签/通道/时间筛选）。

    用途：把"答得不对"的记录筛出来，再点进单条看完整链路。前端不展示，
    属于运维/演示用的内部接口。
    """
    if anomaly_tag and anomaly_tag not in {tag.value for tag in AnomalyTag}:
        raise HTTPException(status_code=400, detail="无效的异常标签")
    data = list_query_traces(page, page_size, anomaly_tag, channel, username,
                             request_id, status, since)
    data["tag_labels"] = {tag.value: ANOMALY_TAG_LABELS[tag] for tag in AnomalyTag}
    return data


@app.get("/api/admin/traces/{request_id}")
async def admin_get_trace(request_id: str, admin: dict = Depends(require_admin)):
    """单条问答的完整链路：trace + 本次请求的消息 + 审计日志。"""
    data = get_query_trace(request_id)
    if not data:
        raise HTTPException(status_code=404, detail="未找到该 requestId 的追踪记录")
    data["tag_labels"] = {tag.value: ANOMALY_TAG_LABELS[tag] for tag in AnomalyTag}
    return data


@app.get("/api/admin/overview")
async def admin_overview(admin: dict = Depends(require_admin)):
    """后台数据概览"""
    data = get_admin_overview()
    data["documents"] = len(vector_store.documents)
    data["pendingEscalations"] = list_escalations(page=1, page_size=1, status="open")["total"]
    data["anomalies"] = count_anomaly_tags(days=7)
    return data


@app.get("/api/admin/escalations")
async def admin_list_escalations(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    status: str = None,
    admin: dict = Depends(require_admin)
):
    """转人工工单列表"""
    return list_escalations(page, page_size, status)


@app.put("/api/admin/escalations/{escalation_id}")
async def admin_update_escalation(
    escalation_id: int,
    req: UpdateEscalationRequest,
    admin: dict = Depends(require_admin),
    request: Request = None
):
    """更新工单状态"""
    if not update_escalation_status(escalation_id, req.status):
        raise HTTPException(status_code=400, detail="更新失败或状态值无效")
    ip = get_client_ip(request) if request else ""
    add_audit_log(admin["id"], admin["username"], "admin_action",
                  {"action": "update_escalation", "id": escalation_id, "status": req.status}, ip)
    return {"success": True}


# ==================== 健康检查 ====================

@app.post("/api/admin/cache/clear")
async def clear_caches(admin: dict = Depends(require_admin),
                       request: Request = None):
    """清空回答缓存与检索缓存（知识库更新后调用）"""
    answer_cache.clear()
    vector_store.cache.clear()
    ip = get_client_ip(request) if request else ""
    add_audit_log(admin["id"], admin["username"], "admin_action",
                  {"action": "clear_cache"}, ip)
    return {"success": True}


@app.get("/api/health")
async def health():
    return {
        "status": "ok",
        "app": APP_NAME,
        "version": APP_VERSION,
        "documents": len(vector_store.documents),
        "cached_answers": len(answer_cache),
    }


# ==================== 前端路由 ====================

@app.get("/")
async def root():
    index_file = FRONTEND_DIR / "index.html"
    if index_file.exists():
        return FileResponse(str(index_file))
    return {"message": "攀枝花学院智能问答系统 API 服务运行中"}


@app.get("/{full_path:path}")
async def catch_all(request: Request, full_path: str):
    if full_path.startswith("api/"):
        raise HTTPException(status_code=404, detail="API 路径不存在")

    file_path = FRONTEND_DIR / full_path
    if file_path.exists() and file_path.is_file():
        return FileResponse(str(file_path))

    index_file = FRONTEND_DIR / "index.html"
    if index_file.exists():
        return FileResponse(str(index_file))
    raise HTTPException(status_code=404, detail="页面不存在")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=5001)
