# 攀枝花学院智能政策助手

面向全校师生的制度政策问答助手，基于 **RAG + 原生 Function Calling Agent** 双轨架构，所有回答均可追溯到学校官方制度文件。

> 版本：**v4.0.0** ｜ 许可证：MIT ｜ 状态：校内生产就绪版

## 核心能力

- **真实 Agent**：通过 OpenAI 兼容 function calling 调用工具，而不是解析 `Action: search(...)` 文本。工具包括知识库检索、按文件名深读、政策对比、文件清单、追问、转人工、结束决策。
- **权限绑定在服务端**：工具在构建时就绑定当前用户角色，模型无法伪造身份读取教师专属文档。
- **可追溯回答**：回答末尾自动补齐 `参考依据：《文件名》`，并校验引用是否来自本次检索结果，编造出处会写入告警日志。
- **长期记忆**：对话超过阈值后自动生成摘要落库，Agent 可在后续轮次使用。
- **混合检索**：FAISS 向量（归一化内积）+ 中文 BM25 + 加权 RRF（2:1）+ 每文件最多 2 条的来源多样化。
- **完整用户体系**：bcrypt + JWT 双 Token、注册登录、角色与状态管理、审计日志、登录限流、敏感词输入拦截与输出脱敏。
- **流式输出**：实时逐块渲染，流式阶段即做行级清洗，避免 Markdown 残留闪现。
- **工程化**：配置集中校验、结构化日志、pytest 测试、GitHub Actions CI、Docker 镜像、一键重建索引。

## 架构

```text
Vue 3 前端 ──HTTPS──> FastAPI
                       │
                       ├─ 认证 / RBAC / 限流 / 敏感词拦截
                       ├─ 规则分流
                       │    ├─ 简单问题 → 快速 RAG
                       │    └─ 复杂问题 → Function Calling Agent
                       │                    ├─ search_policy
                       │                    ├─ get_document_chunks
                       │                    ├─ compare_policies
                       │                    ├─ list_available_policies
                       │                    ├─ clarify / escalate / finish
                       ├─ FAISS + BM25 + RRF → 角色过滤 → 来源多样化
                       ├─ LLM 流式生成 → 行级清洗 → 引用校验 → 脱敏
                       └─ SQLite(WAL)：用户 / 对话 / 消息 / 审计 / 摘要 / 工单
```

## 目录结构

```text
backend/
  app.py                    API 路由与问答编排
  config.py                 配置与启动校验
  envloader.py              轻量 .env 加载
  database.py               SQLite 数据模型与 CRUD
  init_admin.py             创建超级管理员
  init_knowledge.py         全量重建知识库索引
  rebuild_index.py          仅重建向量/BM25 索引
  services/
    agent.py                Function Calling Agent 循环
    tools.py                工具注册表（服务端绑定角色）
    vector_store.py         混合检索与持久化
    llm.py                  多模型提供方、流式清洗
    memory.py               对话长期摘要
    citation.py             引用校验与规范化
    answer_cache.py         回答缓存
    auth_service.py         认证、注册、限流
    parser.py               PDF/DOC/DOCX 解析与切块
    query_processor.py      输入预处理与快速通道规则
    sensitive_word.py       敏感词热加载与脱敏
  eval.py / real_eval.py / ab_retrieval.py   检索评测脚本
frontend/
  src/                      Vue 3 源码
  dist/                     构建产物（后端托管）
tests/                      pytest 测试
zsk/                        原始制度文档（不入库，需自行放置）
```

## 快速开始

```bash
# 1. 配置
cp .env.example .env
# 编辑 .env：填入 DASHSCOPE_API_KEY 与 JWT_SECRET

# 2. 后端依赖
python -m pip install -r requirements-dev.txt

# 3. 前端构建
cd frontend && npm install && npm run build && cd ..

# 4. 初始化管理员与知识库
python backend/init_admin.py --username admin --password 你的强密码
# 将制度文档放入 zsk/student/ 与 zsk/teacher/ 后执行：
python backend/init_knowledge.py

# 5. 启动
python backend/app.py
# 访问 http://localhost:5001
```

生产环境建议使用反向代理 + HTTPS，并显式设置 `ALLOWED_ORIGINS`、`TRUST_PROXY_HEADERS=true`。

## 环境变量

见 [.env.example](.env.example)。关键项：

| 变量 | 说明 |
|---|---|
| `LLM_PROVIDER` | `dashscope`（默认）/ `ollama` / `vllm` |
| `DASHSCOPE_API_KEY` | 云端模型密钥，源码中无默认值 |
| `JWT_SECRET` | 生产必须设置，否则重启后 Token 失效 |
| `ALLOWED_ORIGINS` | 允许的前端来源，逗号分隔 |
| `TRUST_PROXY_HEADERS` | 仅在可信反向代理后设为 `true` |

## Agent 工具

| 工具 | 作用 |
|---|---|
| `search_policy` | 检索知识库，结果包含来源与片段 |
| `get_document_chunks` | 按文件名读取更多片段，用于核实条款 |
| `compare_policies` | 对比两个主题或新旧版本制度 |
| `list_available_policies` | 列出当前角色可见的制度文件 |
| `clarify` | 信息不足时追问用户 |
| `escalate` | 创建人工服务工单 |
| `finish` | 证据充分，结束工具阶段进入回答生成 |

## 权限

| 角色 | 可见文档 |
|---|---|
| student | `zsk/student/` 公开文档 |
| teacher / admin / super_admin | 全部文档（含教师专属） |

注册接口**只创建 student 账号**；教师与管理员身份由超级管理员在后台提升。

## API

主要接口：

- `POST /api/auth/login` / `register` / `refresh`
- `POST /api/chat`（流式纯文本）
- `GET|POST|DELETE /api/conversations`
- `GET /api/admin/users`、`PUT /api/admin/users/{id}/role`
- `GET /api/admin/logs`、`POST /api/admin/cache/clear`
- `GET /api/health`

## 测试

```bash
python -m pytest -q tests
```

CI 会在每次 push / pull request 时运行编译检查与测试，见 `.github/workflows/ci.yml`。

## 知识库治理

`zsk/` 已加入 `.gitignore`，不会把学校制度原文提交到 GitHub。部署时请：

1. 删除逐字节重复文件与过期版本；
2. 对同一制度的多版本明确“现行/废止”，必要时在文件名中标注生效日期；
3. 每次变更后运行 `python backend/init_knowledge.py` 全量重建索引（不要重复增量导入）。

## 查看每天的改动

```bash
git log --since="today" --oneline --stat
git diff HEAD~1 --stat          # 最近一次提交改了哪些文件
git diff HEAD~1 -- backend/app.py  # 查看某个文件的具体改动
```

## 文档

- [架构说明](docs/ARCHITECTURE.md)
- [部署指南](docs/DEPLOYMENT.md)
- [安全说明](SECURITY.md)
- [贡献指南](CONTRIBUTING.md)
- [变更记录](CHANGELOG.md)
