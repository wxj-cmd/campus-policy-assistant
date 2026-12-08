# 阈值与参数依据清单

本文件记录系统中各阈值的来源：是实验验证、真实数据校准，还是经验值。
目的是清楚区分「有数据支撑」和「拍脑袋」，避免臆造依据。

更新日期：2026-12-08

## 一、有参数寻优实验支撑

来源：`experiments/results/report.md` + 原始数据 `retrieval_grid.json` / `answer_grid.json`。

| 参数 | 线上值 | 依据 | 强度 |
|---|---|---|---|
| 语义:BM25 权重 (RRF) | 2:1 | 1:1 / 2:1 / 3:1 三档网格对比 | 中：22 题小样本，dev 上证据召回均为 0.941，靠 MRR 与稳定性选出 |
| 每源片段数 MAX_PER_SOURCE | 3 | 1 / 2 / 3 三档对比 | 中：dev 证据召回 0.765→0.882→0.941，test 每源 3 为 1.000 |
| 生成温度 | 0.7 | 0.2 vs 0.7 | 中：dev fact_recall 0.882→0.912，test 均为 1.000 |

注意：实验只有 22 题（17 dev / 5 test），结论是方向性的，不是强统计验证。
test 集仅用于最终报告，不用于调参。

## 二、切片参数：原报告表述有误，正在补实验

`report.md` 曾写「切片 512/128 最优」，但原始 `retrieval_grid.json` 中 9 行全部是
512/128 —— 当时用 `--reuse-index` 复用了线上索引，**从未对比其他切片尺寸**。
该结论不成立。

本轮补跑 `--chunk-grid 512:128,256:64,768:192` 完整模式，结果写入
`experiments/results/chunk_sweep.json` 与 `chunk_sweep.log`，完成后需更新报告。

## 三、规则路由阈值：真实数据校准 + 经验值混合

来源：`backend/services/query_processor.py`，用 `experiments/gold_set.json` 的 22 题实测
（`python` 调用 `query_processor.route()`）。

| 阈值 | 值 | 依据 | 强度 |
|---|---|---|---|
| `len(query) <= 6` 判宽泛词 | 6 | 实测：len=3 的「奖学金」「转专业」判复杂进 Agent；len≥7 的「奖学金的申请条件」「大二能转专业吗」判简单 | 弱：仅边界样例，未做灵敏度扫描 |
| `unique_topics >= 2` 判多意图 | 2 | 逻辑必然（两个主题才算多意图），无需实验 | 强：定义性 |
| 子句 `len(p) >= 6` | 6 | 实测：混合问句「奖学金申请条件和转专业流程是什么？」能正确拆出 2 个子意图 | 弱：无反例集，存在短子句漏拆风险 |
| 语义相似度 `> 0.75` 不拆 | 0.75 | **纯经验值**，仅在代码注释中声称「避免近义词误拆」，无标注数据验证 | 无：待建近义问句对标注集校准 |
| 意图数 `> 3` 放行大模型 | 3 | **纯经验值**，无实验 | 无 |

标注集现状：22 题全部是单意图题，`route()` 实测 22/22 判为简单、0 题进 Agent、
0 题触发多意图。因此**标注集无法验证多意图拆分阈值**，上面的多意图相关结论来自
另外构造的样例，不是来自 gold set。要严谨验证需扩充带并列连接词的多意图题目。

### 阈值已外置（2026-12-08）

原先散落在代码里的魔法数字已抽到 `backend/config.py`，关键词/正则/宽泛词/多方案
建议抽到 `backend/data/intent_rules.json`（改规则不必改代码，加载失败自动降级并打
`FALLBACK` 标签）。对应关系如下，看到数字可直接定位：

| 原代码写法 | 现常量 / 文件 |
|---|---|
| `sim > 0.75` | `INTENT_SIM_THRESHOLD` |
| `len(p) >= 6` | `INTENT_MIN_SUBQUERY_LEN` |
| `len(valid_parts) > 3` | `INTENT_MAX_SUBQUERIES` |
| `len(unique_topics) >= 2` | `INTENT_MIN_DISTINCT_TOPICS` |
| `len(query) <= 6` | `VAGUE_QUERY_MAX_LEN` |
| `not has_topic and len(query) < 10` | `NO_TOPIC_QUERY_MAX_LEN` |
| `history[-3:]` | `HISTORY_REFERENCE_LOOKBACK` |
| `q[:15]` | `HISTORY_TOPIC_MAX_LEN` |
| `history[-4:]` | `PROMPT_HISTORY_TURNS` |
| RRF `rank + 60`（两处） | `RRF_K` |
| `search_k = k * 5` | `SEMANTIC_FETCH_MULTIPLIER` |
| `fetch_k = k * 3` | `HYBRID_FETCH_MULTIPLIER` |
| 类属性里的关键词/正则/宽泛词/多方案 | `backend/data/intent_rules.json` |

状态说明：常量与规则文件已抽出并有单测守护（`tests/test_constants_and_rules.py`
断言外置内容与旧代码逐项一致），**但接线在意图重构时完成**——在此之前线上行为与改动
前完全相同，避免"既重构又改行为"导致无法归因。

## 四、Agent 与系统阈值：全部经验值，无实验

| 参数 | 值 | 依据 |
|---|---|---|
| `AGENT_MAX_STEPS` | 8 | 经验值，防止工具循环失控；无对比测试 |
| `AGENT_MAX_PARSE_FAILS` | 2 | 经验值 |
| `AGENT_TIMEOUT_SECONDS` | 90 | 经验值 |
| `TOP_K` | 8 | 经验值；A/B 脚本默认 k=8，但未跑过不同 k 的对比 |
| 快速 RAG `k` | 10 | 经验值 |
| 缓存 TTL（检索 3600 / 回答 600） | 3600/600 | 经验值 |

## 五、链路追踪阈值：新增，待校准

| 参数 | 值 | 依据 | 强度 |
|---|---|---|---|
| `LOW_RELEVANCE_SEMANTIC_SCORE` | 0.45 | 首次实测（2026-12-08，2 条样本）：无关问题「今天天气怎么样」语义 top-1=**0.551**，相关问题上转专业=**0.737** | 无：0.45 区分不开这两类，明显偏低，需在阶段③用标注集校准 |

注意口径：该阈值作用于**语义余弦相似度**（0~1），不是 RRF 融合分——后者量级只有
`权重/RRF_K ≈ 0.0x`，用它做阈值会永远判为低相关。判定逻辑见 `docs/TRACE.md` 第 4 节。

另一个实测结论：现有 2291 个切片下 FAISS 永远返回 top-k，**"检索为空"几乎不发生**，
因此 `no_context` 不能作为"知识库外问题"的判据，需要阶段③的 `out_of_scope` 判定。

## 六、结论与优先级

- 真正做过对比的只有 3 个参数：RRF 权重、每源片段数、生成温度。
- 切片实验正在补跑，完成后更新第二节。
- 意图拆分里的 0.75 相似度、len 阈值、>3 意图放行，是误差最集中的地方，
  应优先补标注集：加入带并列连接词的混合题 + 近义问句对。
- Agent 步数/超时/缓存 TTL 属工程保守值，不必强行包装成「实验得出」，如实说明即可。
