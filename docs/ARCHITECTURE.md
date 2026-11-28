# 架构说明

## 请求链路

1. 前端把问题与 Bearer Token 发到 `POST /api/chat`。
2. 依赖注入从数据库读取当前用户，鉴权与角色以数据库为准，不使用 Token 里过期的 role。
3. 敏感词检测在落库前执行；命中时只写入脱敏占位消息，并记录审计。
4. 回答缓存命中直接回放；未命中才进入检索与推理。
5. 输入去噪后由 `RulePreChecker.is_simple_query` 分流：
   - 简单问题：快速 RAG，直接检索 10 条并按查询处理器生成；
   - 复杂问题：`PolicyAgent` 进入 function calling 循环。
6. Agent 每轮把工具返回以 `ToolMessage` 回灌模型，直到 `finish`/`clarify`/`escalate` 或步数上限。无结果时用原问题兜底检索。
7. 两轨共用 `llm.chat` 流式生成；`StreamSanitizer` 按行清除 Markdown 残留，`AnswerCleaner` 在全量文本上做最终清洗。
8. `citation.append_source_block` 补齐参考依据，`verify_citations` 校验引用真实性。
9. 答案、来源、审计、缓存与对话摘要落库。

## 安全边界

- 角色过滤在 `vector_store` 的两路检索中都执行；role 为 `teacher`/`admin`/`super_admin` 可穿透，其他角色只能读公开片段。
- 工具由 `build_tools(role, state)` 构建，函数闭包绑定角色，LLM 无法在参数中指定 `role`。
- 注册接口不接受 `role` 字段，杜绝自助提权。
- 登录限流默认只信任直连 IP；`X-Forwarded-For` 需显式开启 `TRUST_PROXY_HEADERS`。
- 密钥只从环境变量或 `.env` 读取，源码不含默认值。

## 数据模型

| 表 | 用途 |
|---|---|
| users | 用户、角色、状态 |
| conversations / messages | 对话与消息，`sources` 存 JSON 来源 |
| audit_logs | 登录、问答、拦截、管理操作、生成审计 |
| login_attempts | 登录限流 |
| conversation_summaries | 对话长期摘要 |
| escalations | 转人工工单 |

## 关键设计取舍

- **不用 LangGraph**：当前循环是单个 agent 节点 + 工具节点，手写循环更容易控制降级与审计；依赖中已移除未使用的 langgraph。
- **保留快速 RAG**：绝大多数制度问答是单意图事实查询，直接检索比工具循环更快、更稳定。
- **向量归一化**：FAISS `IndexFlatIP` 在未归一化时是内积而非余弦，已统一用 `faiss.normalize_L2`。
- **回答缓存与检索缓存都可由知识库变更清理**：`init_knowledge.py` / `rebuild_index.py` 会清空回答缓存，管理员也有手动清理接口。
