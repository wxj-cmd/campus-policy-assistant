# 部署指南

## 单机 Docker

先构建前端产物（`frontend/dist/` 不入库）：

```bash
cd frontend && npm ci && npm run build && cd ..
cp .env.example .env
# 填入 DASHSCOPE_API_KEY、JWT_SECRET、ALLOWED_ORIGINS
docker build -t pzh-policy-assistant .
docker run -d --name pzh-qa \
  --env-file .env \
  -v "$PWD/zsk:/app/zsk:ro" \
  -v "$PWD/backend/knowledge:/app/backend/knowledge" \
  -v "$PWD/backend/users.db:/app/backend/users.db" \
  -p 5001:5001 \
  pzh-policy-assistant
```

首次部署需要在容器里执行一次：

```bash
docker exec -it pzh-qa python backend/init_admin.py --username admin --password 强密码
docker exec -it pzh-qa python backend/init_knowledge.py
```

## 直接部署

```bash
python -m pip install -r requirements.txt
cd frontend && npm install && npm run build && cd ..
python backend/init_admin.py --username admin --password 强密码
python backend/init_knowledge.py
uvicorn backend.app:app --host 127.0.0.1 --port 5001
```

## 反向代理

推荐使用 Nginx 终止 TLS，并把请求转发到 127.0.0.1:5001。此时设置：

```text
TRUST_PROXY_HEADERS=true
ALLOWED_ORIGINS=https://你的域名
```

注意：`TRUST_PROXY_HEADERS=true` 只能在代理确实覆盖直连访问时开启，否则登录限流可被伪造头绕过。

## 模型选择

| provider | 适用 | 说明 |
|---|---|---|
| dashscope | 全校开放（推荐） | 无需本地 GPU，延迟稳定 |
| ollama | 内网离线 | 需要本地模型 `qwen3:8b` 与 `bge-m3` |
| vllm | 自有 GPU 服务器 | OpenAI 兼容接口，需模型支持 function calling |

Agent 依赖模型的工具调用能力，建议使用 qwen-plus 或 8B 以上本地模型。

## 运维

- `GET /api/health` 返回版本、文档数、缓存条目数。
- 知识库更新后运行 `python backend/init_knowledge.py`，或调用 `POST /api/admin/cache/clear`。
- 审计日志可从 `/api/admin/logs` 查询；转人工工单写入 `escalations` 表。
