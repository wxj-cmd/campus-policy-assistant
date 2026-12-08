# 链路追踪与异常定位（traceId）

> 对应代码：`backend/services/tracing.py`、`backend/database.py`（`query_traces`）、
> `backend/app.py`（中间件 + `/api/chat` 埋点 + 管理端接口）
> 最后更新：2026-12-08

## 1. 解决什么问题

一次提问的可观测信息原先散落在四处：路由决策在 `app.py`、检索命中在 `vector_store`、
Agent 工具轨迹只存在内存 `state["actions"]`（回答结束即丢）、引用校验只打一行 warning。
出了问题只能靠时间戳猜。

现在一次问答收敛成一条 `query_traces` 记录，并自动打上异常标签，可以直接回答：

- 这次为什么走了 Agent / 快速 RAG？
- 检索命中了哪几份文件、语义 top-1 是多少？
- Agent 调了哪些工具、有没有失败、有没有降级？
- 引用校验结果如何？有没有引用不存在的文件？
- 一共花了多少毫秒？

## 2. requestId 的生命周期

| 环节 | 行为 |
|---|---|
| 生成 | 中间件读取请求头 `X-Request-ID`；没有则生成 12 位十六进制 |
| 清洗 | 只保留 `[A-Za-z0-9_-]` 并截断 32 位，防止换行注入日志 |
| 传播 | 写入 `contextvars`，日志格式 `%(request_id)s` 自动带上；同时写入 `request.state` |
| 回显 | 响应头返回 `X-Request-ID`，用户报障时可直接提供 |
| 落库 | `query_traces.request_id`、`messages.request_id`、`audit_logs.request_id` |

**为什么不只靠 contextvar**：流式响应的生成器在响应开始后才执行，contextvar 跨任务
传播不可靠。因此 `TraceBuilder` 持有 `request_id` 并一路显式传参到生成器内部。

日志示例（同一 requestId 串起检索、工具调用、模型调用、引用告警）：

```
14:41:04 INFO  [3892958f4fca] httpx | POST https://dashscope.../chat/completions 200
14:41:05 INFO  [3892958f4fca] backend.services.tools | Agent tool search_policy role=student query=休学 退学 差异 hits=5
14:40:54 WARNING [02982cf8f75c] __main__ | 回答包含未验证引用 requestId=02982cf8f75c: ['攀枝花学院国际学生学籍管理办法（暂行）', ...]
```

## 3. 记录字段（query_traces）

| 分组 | 字段 | 说明 |
|---|---|---|
| 标识 | `request_id`, `user_id`, `username`, `role`, `conversation_id` | 谁在哪个会话问的 |
| 问题 | `question` | 原始提问 |
| 路由 | `channel`, `intent_type`, `intent_confidence`, `intent_reason`, `route_reason`, `is_simple`, `intents` | 走哪条链路、为什么、置信度多少、拆出哪些子意图 |
| 检索 | `retrieved_count`, `sources`, `top_semantic_score` | 命中片段数、文件名列表、**语义余弦相似度**（不是 RRF 分） |
| Agent | `tool_actions`, `tool_errors` | 工具调用序列（字符串形式，与原 `actions` 一致）、异常工具名 |
| 图谱 | `graph_hits` | 图谱命中记录（路径、关系、分数） |
| 引用 | `citation_valid`, `citation_unknown` | 合法引用 / 未验证引用 |
| 结论 | `outcome`, `status`, `error`, `fallback_reason`, `latency_ms` | `outcome`：answer / clarify / escalate / refuse / no_context / **out_of_scope** / error |
| 判定 | `anomaly_tags`, `anomaly_reasons` | 自动生成的标签与人类可读理由 |

## 4. 六类异常标签的判定口径

标签枚举在 `backend/constants.py`，判定在 `AnomalyDetector.detect()`，口径统一记录在
`ANOMALY_TAG_RULES`，避免两处漂移。

| 标签 | 判定条件 | 用途 |
|---|---|---|
| `hallucinated_citation` | `citation_unknown` 非空 | 定位模型编造文件名 |
| `no_context` | `outcome == no_context`（检索 0 命中兜底） | 定位知识库未覆盖 |
| `low_relevance` | `outcome == answer` 且语义 top-1 < `LOW_RELEVANCE_SEMANTIC_SCORE` | 定位"答了但不对题" |
| `tool_failure` | `tool_errors` 非空（Agent 捕获到的工具异常） | 定位工具链故障 |
| `fallback` | `fallback_reason` 非空（function calling 异常、Agent 无证据、规则文件降级、**大模型生成中断**） | 定位降级 |
| `misroute` | ① 进 Agent 却零工具调用（过度路由）② 规则判非简单却走单轮快速 RAG（路由不足） | 定位意图误判 |

**只对 `outcome == answer` 判定 `low_relevance` / `misroute`**：追问和转人工本来就不靠
检索作答，标成低相关或误路由是噪音。

**生成中断必须打标**：`llm.chat_with_messages` 调用失败时不抛异常，而是往流里写
`[生成中断: ...]`。早期版本没识别这个标记，失败记录会显示 `outcome=answer`、
无任何异常标签——用户看到报错、管理端却一切正常。现在由
`_mark_generation_outcome()` 统一判定：含标记则 `outcome=error` 并写
`fallback_reason`，从而命中 `fallback` 标签。实测（2026-12-08 云端欠费期间）
三条请求全部被正确标出。

## 5. 事务边界

`finalize_turn()` 在**同一个事务**里写入：助手消息 + 审计日志 + trace + 会话标题。
原先这四步是四次独立提交，任一步失败会出现「消息存了但审计没存」「trace 有记录却没有
对应消息」，事后无法还原。

有单测验证回滚（`tests/test_tracing.py::test_finalize_turn_rolls_back_on_failure`）。

**例外**：`maybe_summarize()` 会调用大模型，必须放在事务之外——在事务里调模型会长时间
持有 SQLite 写锁，阻塞其他写请求。

## 6. 管理端接口（前端不展示）

```bash
# 列表：按异常标签/通道/时间筛选
GET /api/admin/traces?anomaly_tag=hallucinated_citation&page=1&page_size=20
GET /api/admin/traces?channel=agent&since=2026-12-01

# 单条完整链路：trace + 本次请求的消息 + 审计日志
GET /api/admin/traces/{request_id}

# 概览里附带近 7 天异常统计
GET /api/admin/overview  →  anomalies: {"hallucinated_citation": 2}
```

非法标签返回 400，避免拼写错误静默返回空列表。

## 7. 实测记录（2026-12-08，2291 个切片）

| 场景 | 通道 | 命中 | 语义 top-1 | 标签 |
|---|---|---|---|---|
| 「学生转专业需要满足什么条件？」 | fast_rag | 10 | 0.737 | 无 |
| 「休学和退学有什么区别」 | agent（3 次工具调用） | 5 | — | 无 |
| 「请对比学籍管理办法和转专业实施办法…」 | fast_rag（规则拆多意图） | 10 | — | `hallucinated_citation`×3 |
| 「今天攀枝花的天气怎么样？」 | fast_rag | 10 | 0.551 | `hallucinated_citation` |

## 8. 已知局限

1. **`no_context` 在现有知识库规模下几乎不触发**：FAISS 永远返回 top-k，即使问天气也能
   召回 10 条、相似度 0.55。真正区分"知识库外问题"要靠 `out_of_scope` 判定，
   不能只依赖"检索为空"。
2. **`LOW_RELEVANCE_SEMANTIC_SCORE=0.45` 偏低**：实测无关问题 0.551、相关问题 0.737，
   0.45 无法区分。该值需用标注集校准，当前仅作兜底。
3. **`misroute` 只覆盖两类可判定的偏差**，不是完整的路由准确率评估；完整的路由准确率
   要靠标注集离线统计。
4. **未引入 OpenTelemetry/Jaeger**：单机部署没有采集端，落库 + SQL 查询足够；若将来
   多机部署，应换成 OTLP 上报而不是继续扩表。
5. **`anomaly_tags` 用 LIKE 匹配 JSON 文本**：万级数据下够用，若需要多标签组合查询，
   应拆 `trace_anomalies` 关联表。
