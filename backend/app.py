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
from backend.services.llm import llm, AnswerCleaner, StreamSanitizer
from backend.services.query_processor import query_processor
from backend.services.agent import QAAgent
from backend.services.sensitive_word import contains_sensitive, mask
from backend.services.answer_cache import answer_cache
from backend.services.citation import verify_citations, append_source_block
from backend.services.memory import maybe_summarize, history_pairs
from backend.config import (
    APP_NAME, APP_VERSION, LOG_LEVEL, ALLOWED_ORIGINS,
    SENSITIVE_WORD_ENABLED, validate_config,
)

from backend.database import (
    create_conversation, get_user_conversations, get_conversation,
    update_conversation_title, delete_conversation,
    get_conversation_messages, add_message, add_audit_log,
    list_users, update_user_status, update_user_role,
    get_audit_logs, get_user_by_username, create_escalation,
    list_escalations, update_escalation_status, get_admin_overview,
)

logging.basicConfig(
    level=getattr(logging, LOG_LEVEL, logging.INFO),
    format="%(asctime)s %(levelname)s %(name)s | %(message)s",
)
logger = logging.getLogger(__name__)

# ==================== 初始化 ====================
init_database()


@asynccontextmanager
async def lifespan(_app):
    validate_config()
    vector_store.load()
    logger.info("系统启动完成，知识库共 %d 条", len(vector_store.documents))
    yield


app = FastAPI(title=APP_NAME, version=APP_VERSION, lifespan=lifespan)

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

@app.post("/api/chat")
async def chat(req: ChatRequest, user: dict = Depends(get_current_user), request: Request = None):
    """发送消息并获取回答（支持智能查询处理）"""
    if not req.question.strip():
        raise HTTPException(status_code=400, detail="问题不能为空")

    # 如果没有指定对话，创建一个新的
    conversation_id = req.conversation_id
    if not conversation_id:
        title = req.question[:30] + ("..." if len(req.question) > 30 else "")
        conv = create_conversation(user["id"], title)
        conversation_id = conv["id"]
    else:
        conv = get_conversation(conversation_id)
        if not conv:
            raise HTTPException(status_code=404, detail="对话不存在")
        if conv["user_id"] != user["id"]:
            raise HTTPException(status_code=403, detail="无权在该对话中提问")

    # ===== 敏感词检测：先拦截，再决定是否落库，避免原文入库 =====
    if SENSITIVE_WORD_ENABLED:
        hit, blocked_word = contains_sensitive(req.question)
        if hit:
            refuse_answer = "抱歉，您的问题涉及敏感内容，系统已拦截。请规范提问后重试。"
            add_message(conversation_id, "user", "[已拦截的敏感提问]")
            add_message(conversation_id, "assistant", refuse_answer)
            async def refuse_response():
                yield refuse_answer
            ip = get_client_ip(request) if request else ""
            add_audit_log(user["id"], user["username"], "chat_blocked",
                          {"conversation_id": conversation_id,
                           "question": mask(req.question)[:100],
                           "blocked_word": blocked_word}, ip)
            if conv and conv["title"] == "新对话":
                update_conversation_title(conversation_id,
                    req.question[:30] + ("..." if len(req.question) > 30 else ""))
            return StreamingResponse(refuse_response(), media_type="text/plain")

    # ===== 回答缓存检查：相同问题短期内直接返回已有回答，跳过检索与推理 =====
    cached_answer = answer_cache.get(user["id"], req.question)
    if cached_answer:
        add_message(conversation_id, "user", req.question)
        add_message(conversation_id, "assistant", cached_answer)

        async def cached_response():
            yield cached_answer

        ip = get_client_ip(request) if request else ""
        add_audit_log(user["id"], user["username"], "chat",
                      {"conversation_id": conversation_id,
                       "question": req.question[:100],
                       "cached": True}, ip)

        if conv and conv["title"] == "新对话":
            update_conversation_title(conversation_id,
                                      req.question[:30] + ("..." if len(req.question) > 30 else ""))

        return StreamingResponse(cached_response(), media_type="text/plain")

    # 正常提问落库
    add_message(conversation_id, "user", req.question)

    # ===== 公共预处理 =====
    role = user.get("role", "student")
    cleaned_query = query_processor.preprocessor.clean_noise(req.question)

    # 记录审计日志
    ip = get_client_ip(request) if request else ""
    add_audit_log(user["id"], user["username"], "chat",
                  {"conversation_id": conversation_id, "question": req.question[:100]}, ip)

    # 获取历史消息（提取最近 4 轮问答对）
    all_messages = get_conversation_messages(conversation_id)
    history = history_pairs(all_messages)

    # ===== 路由：简单问题/规则可拆多意图 → 快速RAG，其余复杂问题 → Agent =====
    route_decision = query_processor.route(cleaned_query)
    use_fast_rag = route_decision["use_fast_rag"]
    final_query = cleaned_query
    contexts = []

    if use_fast_rag:
        # ========== 快速RAG通道（~80%请求，零额外LLM开销） ==========
        results = vector_store.search(cleaned_query, k=10, role=role)
        contexts = [r[0] for r in results]

        if not contexts:
            hint = "（当前身份：学生，仅可检索公开文档）" if role == "student" else ""
            no_kb_answer = f"抱歉，未找到与您问题相关的文档。{hint}" if role == "student" else "抱歉，未找到与您问题相关的文档。"
            async def no_knowledge():
                yield no_kb_answer
            add_message(conversation_id, "assistant", no_kb_answer)
            answer_cache.set(user["id"], req.question, no_kb_answer)
            return StreamingResponse(no_knowledge(), media_type="text/plain")

        # 智能查询处理（多意图拆分、模糊追问等）
        async def retrieve_for_intent(subject: str):
            sub_results = vector_store.search(subject, k=5, role=role)
            return [r[0] for r in sub_results]

        processed = await query_processor.process(
            query=req.question,
            contexts=contexts,
            history=history,
            role=role,
            llm_chat_func=llm.chat_with_messages,
            retrieve_func=retrieve_for_intent
        )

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
            add_message(conversation_id, "assistant", clarify_text)
            answer_cache.set(user["id"], req.question, clarify_text)
            return StreamingResponse(clarify_response(), media_type="text/plain")

        # RAG-多意图/多方案
        if processed["type"] in ("multi_intent", "multi_scheme"):
            messages = processed["messages"]
            async def generate_processed():
                full_answer = ""
                sanitizer = StreamSanitizer()
                async for token in llm.chat_with_messages(messages, stream=True):
                    full_answer += token
                    visible = sanitizer.feed(token)
                    if visible:
                        yield visible
                tail = sanitizer.flush()
                if tail:
                    yield tail
                cleaned = append_source_block(mask(AnswerCleaner.clean(full_answer)), contexts)
                citation = verify_citations(cleaned, contexts)
                if citation["unknown"]:
                    logger.warning("回答包含未验证引用: %s", citation["unknown"])
                add_message(conversation_id, "assistant", cleaned,
                            sources=[ctx["metadata"] for ctx in contexts])
                answer_cache.set(user["id"], req.question, cleaned)
                if conv and conv["title"] == "新对话":
                    update_conversation_title(conversation_id,
                        req.question[:30] + ("..." if len(req.question) > 30 else ""))
            return StreamingResponse(generate_processed(), media_type="text/plain")

        final_query = processed.get("query", cleaned_query)

    else:
        # ========== Agent 通道：真实 function calling 工具循环 ==========
        agent = QAAgent(llm, vector_store)
        agent_result = await agent.run(
            cleaned_query, history, role, conversation_id=conversation_id
        )

        if agent_result["type"] == "clarify":
            clarify_text = "🤔 " + agent_result["question"]
            add_message(conversation_id, "assistant", clarify_text)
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
            add_message(conversation_id, "assistant", escalate_text)
            add_audit_log(user["id"], user["username"], "escalation",
                          {"ticket_id": ticket_id, "reason": agent_result["reason"]}, ip)
            async def agent_escalate():
                yield escalate_text
            return StreamingResponse(agent_escalate(), media_type="text/plain")

        contexts = agent_result["docs"]
        if not contexts:
            no_kb_answer = "抱歉，未找到与您问题相关的文档。请尝试更换关键词或提供更多细节。"
            async def no_knowledge():
                yield no_kb_answer
            add_message(conversation_id, "assistant", no_kb_answer)
            answer_cache.set(user["id"], req.question, no_kb_answer)
            return StreamingResponse(no_knowledge(), media_type="text/plain")

    # ========== 直接生成（两个通道汇聚于此） ==========
    async def generate():
        full_answer = ""
        sanitizer = StreamSanitizer()
        async for token in llm.chat(final_query, contexts, history):
            full_answer += token
            visible = sanitizer.feed(token)
            if visible:
                yield visible
        tail = sanitizer.flush()
        if tail:
            yield tail

        cleaned = mask(AnswerCleaner.clean(full_answer))
        cleaned = append_source_block(cleaned, contexts)
        citation = verify_citations(cleaned, contexts)
        if citation["unknown"]:
            logger.warning("回答包含未在参考文档中出现的引用: %s", citation["unknown"])
        add_message(conversation_id, "assistant", cleaned,
                    sources=[ctx["metadata"] for ctx in contexts])
        answer_cache.set(user["id"], req.question, cleaned)
        add_audit_log(user["id"], user["username"], "answer_generated",
                      {"conversation_id": conversation_id,
                       "citation_valid": citation["valid"],
                       "sources": citation["known"]}, ip)
        if conv and conv["title"] == "新对话":
            update_conversation_title(conversation_id,
                req.question[:30] + ("..." if len(req.question) > 30 else ""))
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


@app.get("/api/admin/overview")
async def admin_overview(admin: dict = Depends(require_admin)):
    """后台数据概览"""
    data = get_admin_overview()
    data["documents"] = len(vector_store.documents)
    data["pendingEscalations"] = list_escalations(page=1, page_size=1, status="open")["total"]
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
