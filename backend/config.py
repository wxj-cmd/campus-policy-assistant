"""全局配置。

所有密钥只能通过环境变量或项目根目录 .env 提供，源码中不保留任何默认值。
"""
import json
import logging
import os
from pathlib import Path
from typing import Any, Dict

from backend import envloader  # noqa: F401  导入即加载 .env

logger = logging.getLogger(__name__)

BASE_DIR = Path(__file__).parent
ROOT_DIR = BASE_DIR.parent
KNOWLEDGE_DIR = BASE_DIR / "knowledge"
VECTOR_DIR = KNOWLEDGE_DIR / "vectors"

for directory in (KNOWLEDGE_DIR, VECTOR_DIR):
    directory.mkdir(parents=True, exist_ok=True)

# ==================== 应用 ====================
APP_NAME = "攀枝花学院智能政策助手"
APP_VERSION = "4.0.0"
LOG_LEVEL = os.environ.get("LOG_LEVEL", "INFO").upper()

# 允许的浏览器来源；逗号分隔。生产环境不要使用 "*"。
ALLOWED_ORIGINS = [
    origin.strip()
    for origin in os.environ.get(
        "ALLOWED_ORIGINS", "http://localhost:3000,http://localhost:5001"
    ).split(",")
    if origin.strip()
]

# 只有部署在可信反向代理之后才开启，否则攻击者可伪造 X-Forwarded-For 绕过限流。
TRUST_PROXY_HEADERS = os.environ.get("TRUST_PROXY_HEADERS", "false").lower() == "true"

# ==================== LLM ====================
# ollama / vllm / dashscope
LLM_PROVIDER = os.environ.get("LLM_PROVIDER", "dashscope").lower()

# 主动清除会干扰 ollama-python 客户端的宿主环境变量。
for _key in ("OLLAMA_HOST", "OLLAMA_PORT", "OLLAMA_BASE_URL", "OLLAMA_HOST_URL"):
    os.environ.pop(_key, None)

OLLAMA_BASE_URL = os.environ.get("OLLAMA_URL_OVERRIDE", "http://127.0.0.1:11434")
OLLAMA_MODEL_NAME = os.environ.get("OLLAMA_MODEL_NAME", "qwen3:8b")

VLLM_BASE_URL = os.environ.get("VLLM_BASE_URL", "http://localhost:8001/v1")
VLLM_MODEL_NAME = os.environ.get("VLLM_MODEL_NAME", "Qwen3-4B-Instruct-2507")

DASHSCOPE_API_KEY = os.environ.get("DASHSCOPE_API_KEY", "")
DASHSCOPE_BASE_URL = os.environ.get(
    "DASHSCOPE_BASE_URL",
    "https://dashscope.aliyuncs.com/compatible-mode/v1",
)
DASHSCOPE_MODEL_NAME = os.environ.get("DASHSCOPE_MODEL_NAME", "qwen-plus")


def _parse_extra_body(raw: str) -> Dict[str, Any]:
    """解析透传给模型请求体的额外参数。

    放在配置里而不是写死在 ``llm.py``，是因为不同模型的开关不一样：
    qwen3.x 默认开思维链，单轮问答实测延迟 17.8s / 805 token，关掉后
    4.1s / 166 token；换模型或换供应商时只改 .env，不动代码。

    解析失败只告警不抛错：一个可选参数配错不该让整个服务起不来。
    """
    text = (raw or "").strip()
    if not text:
        return {}
    try:
        value = json.loads(text)
    except json.JSONDecodeError as exc:
        logger.warning(f"DASHSCOPE_EXTRA_BODY 不是合法 JSON，已忽略：{exc}")
        return {}
    if not isinstance(value, dict):
        logger.warning("DASHSCOPE_EXTRA_BODY 必须是 JSON 对象，已忽略")
        return {}
    return value


# 默认关闭思维链：政策问答要的是"照着文档答"，思维链只会让它自己发挥，
# 还白白多花 4 倍 token、4 倍延迟。
DASHSCOPE_EXTRA_BODY: Dict[str, Any] = _parse_extra_body(
    os.environ.get("DASHSCOPE_EXTRA_BODY", '{"enable_thinking": false}')
)

# ==================== 嵌入与检索 ====================
OLLAMA_EMBEDDING_MODEL = os.environ.get("OLLAMA_EMBEDDING_MODEL", "bge-m3:latest")
EMBEDDING_DIM = int(os.environ.get("EMBEDDING_DIM", "1024"))

TOP_K = 8
CHUNK_SIZE = 512
CHUNK_OVERLAP = 128
NORMALIZE_VECTORS = True  # FAISS IndexFlatIP 需归一化后才等价于余弦相似度
# 检索来源多样化：每个源文件最多保留的片段数。
# 参数寻优实验（experiments/results/report.md）显示每源 3 片段时证据召回@10
# 在 dev=0.941 / test=1.000，优于每源 2 片段的 0.882，故与实验结论对齐。
MAX_PER_SOURCE = 3

# ==================== 混合检索融合 ====================
# RRF 常数：原写死在 vector_store._rrf_fusion 中（两处）；沿用 RRF 原始论文的默认值 60，未做消融。
# 依据与强度见 docs/THRESHOLDS.md。
RRF_K = int(os.environ.get("RRF_K", "60"))
# 语义 / BM25 各自的候选召回倍数：原为 k*5 与 k*3 的硬编码。
SEMANTIC_FETCH_MULTIPLIER = int(os.environ.get("SEMANTIC_FETCH_MULTIPLIER", "5"))
HYBRID_FETCH_MULTIPLIER = int(os.environ.get("HYBRID_FETCH_MULTIPLIER", "3"))
# 快速RAG通道召回片段数（原 app.py 中 k=10 硬编码，与 Agent 默认 TOP_K=8 不同）
FAST_RAG_TOP_K = int(os.environ.get("FAST_RAG_TOP_K", "10"))
# 多意图拆分后每个子问题的召回数（原 k=5）
SUB_INTENT_TOP_K = int(os.environ.get("SUB_INTENT_TOP_K", "5"))
# 新建对话标题截断长度（原 [:30] 在 app.py 中重复出现 5 次）
CONVERSATION_TITLE_MAX_LEN = int(os.environ.get("CONVERSATION_TITLE_MAX_LEN", "30"))

# ==================== 意图识别（分级路由） ====================
# 以下阈值原先以魔法数字形式散落在 query_processor.py，抽出后便于统一调整、
# 与文档口径对齐、以及在测试中直接引用。来源与强度见 docs/THRESHOLDS.md 第三节。
# 注意：仍是经验值/弱验证值，改动后必须重跑 tests/ 与 gold set 回归。
INTENT_MIN_SUBQUERY_LEN = int(os.environ.get("INTENT_MIN_SUBQUERY_LEN", "6"))
INTENT_SIM_THRESHOLD = float(os.environ.get("INTENT_SIM_THRESHOLD", "0.75"))
INTENT_MAX_SUBQUERIES = int(os.environ.get("INTENT_MAX_SUBQUERIES", "3"))
INTENT_MIN_DISTINCT_TOPICS = int(os.environ.get("INTENT_MIN_DISTINCT_TOPICS", "2"))
VAGUE_QUERY_MAX_LEN = int(os.environ.get("VAGUE_QUERY_MAX_LEN", "6"))
NO_TOPIC_QUERY_MAX_LEN = int(os.environ.get("NO_TOPIC_QUERY_MAX_LEN", "10"))
HISTORY_REFERENCE_LOOKBACK = int(os.environ.get("HISTORY_REFERENCE_LOOKBACK", "3"))
HISTORY_TOPIC_MAX_LEN = int(os.environ.get("HISTORY_TOPIC_MAX_LEN", "15"))
PROMPT_HISTORY_TURNS = int(os.environ.get("PROMPT_HISTORY_TURNS", "4"))

# 意图规则外置文件：关键词、噪声正则、宽泛词、多方案建议都在这里，改规则不用改代码。
INTENT_RULES_PATH = os.environ.get(
    "INTENT_RULES_PATH", str(BASE_DIR / "data" / "intent_rules.json")
)

# ==================== 链路追踪 ====================
TRACE_ENABLED = os.environ.get("TRACE_ENABLED", "true").lower() == "true"
TRACE_TITLE_MAX_LEN = int(os.environ.get("TRACE_TITLE_MAX_LEN", "30"))

# 低相关判定阈值：作用于**语义相似度**（0~1，bge-m3 向量归一化后的内积），
# 不是 RRF 融合分——后者量级只有 0.0x（权重/60），拿它做阈值会永远判为低相关。
# 数值来自 30 道库内题的实测分布：最低 0.579，次低 0.622，两者之间有空档，
# 取空档上沿 0.62 —— 只标记"最弱的那一档"（1/30），不误伤其余题目。
# 旧值 0.45 低于库内最低分，等于死标签（永远不会打上）。
# 依据见 experiments/results/scope_calibration.json 与 docs/THRESHOLDS.md。
LOW_RELEVANCE_SEMANTIC_SCORE = float(
    os.environ.get("LOW_RELEVANCE_SEMANTIC_SCORE", "0.62")
)

# ==================== 越界判定（知识库外问题） ====================
# 语义 top-1 低于该值 **且** 未命中任何业务领域词 → 判为越界。
# 数值来自实测校准：库内 22 题最低 0.579、库外 14 条最高 0.542，
# 阈值在 [0.55, 0.62] 区间内误拒=0 且全部拦截，取区间中点 0.59。
# 依据见 experiments/results/scope_calibration.json 与 docs/THRESHOLDS.md 第六节。
OUT_OF_SCOPE_SEMANTIC_SCORE = float(
    os.environ.get("OUT_OF_SCOPE_SEMANTIC_SCORE", "0.59")
)
# 越界置信度的归一口径：低于阈值达到该幅度即视为"确定越界"（置信度封顶）。
OUT_OF_SCOPE_CONFIDENCE_SPAN = float(
    os.environ.get("OUT_OF_SCOPE_CONFIDENCE_SPAN", "0.20")
)

# ==================== 知识图谱 ====================
# 抽取规则外置：正则、部门别名、主题词表、关系触发词、质量阈值都在 JSON 里。
KG_SEED_PATH = os.environ.get("KG_SEED_PATH", str(BASE_DIR / "data" / "kg_seed.json"))
KG_GRAPH_DIR = KNOWLEDGE_DIR / "kg"
KG_GRAPH_PATH = os.environ.get("KG_GRAPH_PATH", str(KG_GRAPH_DIR / "graph.json"))
# 抽取产出的质量报告（实体/关系计数、未解析引用、覆盖率），供实验报告引用。
KG_REPORT_PATH = os.environ.get(
    "KG_REPORT_PATH", str(ROOT_DIR / "experiments" / "results" / "kg_report.json")
)
# 主题判定：标题命中权重高于正文（标题是人工起的，信号最强）；
# 加权分低于阈值则不建 BELONGS_TO 边，宁缺勿滥——错的主题边会污染主题聚合。
KG_TOPIC_TITLE_WEIGHT = float(os.environ.get("KG_TOPIC_TITLE_WEIGHT", "2.0"))
KG_TOPIC_BODY_WEIGHT = float(os.environ.get("KG_TOPIC_BODY_WEIGHT", "1.0"))
# 阈值用 idf 加权分（不是命中次数），标定见 experiments/results/kg_report.json
KG_TOPIC_MIN_SCORE = float(os.environ.get("KG_TOPIC_MIN_SCORE", "1.0"))

# 图谱融合开关：关掉即退回纯向量+BM25 检索，用于消融实验对比
# （"图谱带来多少提升"的消融对照数据来自它）。
GRAPH_FUSION_ENABLED = os.environ.get("GRAPH_FUSION_ENABLED", "true").lower() == "true"
# 关系型问题（"哪个部门发布""依据哪些文件"）路由到图谱通道；
# 关掉后这类问题仍走向量检索，只是拿不到图上的确定性答案。
GRAPH_ROUTE_ENABLED = os.environ.get("GRAPH_ROUTE_ENABLED", "true").lower() == "true"
# 关键条款抽取上限：条款节点只做证据锚点，不做全文复制，避免与向量库重复存一遍。
KG_CLAUSE_MAX_PER_POLICY = int(os.environ.get("KG_CLAUSE_MAX_PER_POLICY", "8"))
# 引用解析：同一标题对应多份文件时（如新旧两版《学籍管理办法》），
# 取发布日最新的一份视为当前版本；无日期时按切片数取更完整的一份。
KG_REFERENCE_AMBIGUITY_LIMIT = int(os.environ.get("KG_REFERENCE_AMBIGUITY_LIMIT", "5"))

# ==================== Agent ====================
AGENT_MAX_STEPS = 8
AGENT_MAX_PARSE_FAILS = 2
AGENT_TIMEOUT_SECONDS = 90

# ==================== 缓存 ====================
RETRIEVAL_CACHE_TTL = 3600
RETRIEVAL_CACHE_SIZE = 1000
ANSWER_CACHE_TTL = 600
ANSWER_CACHE_SIZE = 200

# ==================== 敏感词 ====================
SENSITIVE_WORD_ENABLED = os.environ.get("SENSITIVE_WORD_ENABLED", "true").lower() == "true"

SYSTEM_PROMPT = """你是攀枝花学院官方智能政策助手“攀小智”，面向全校师生提供规章制度问答服务。

## 回答准则
1. 只依据提供的参考文档回答。文档中没有的信息，必须明确说“现有制度文件未明确说明”，不得凭常识编造。
2. 涉及具体条件、期限、比例、流程、责任部门时，用 **文字** 强调关键结论。
3. 在回答末尾用“参考依据：《文件名全称》”列出实际使用的文档；每份文档只列一次。
4. 用自然段落作答，禁止输出 Markdown 标题、列表符号和代码块。
5. 遇到多种政策口径或文件版本冲突时，指出冲突并建议以学校最新发布文件为准。
6. 用户问题缺少必要信息（如年级、身份、学院、时间）时，优先追问，不要猜。

## 格式示范
根据《攀枝花学院学生转专业管理办法》，申请者须为全日制本科**一、二年级**在校学生，第一学年综合成绩排名需在专业前**30%**。

参考依据：《攀枝花学院学生转专业管理办法》
"""


def validate_config() -> None:
    """启动前校验配置，失败时给出可操作的错误信息。"""
    errors = []
    if LLM_PROVIDER not in ("ollama", "vllm", "dashscope"):
        errors.append(
            f"LLM_PROVIDER={LLM_PROVIDER!r} 无效，只能是 ollama / vllm / dashscope"
        )
    if LLM_PROVIDER == "dashscope" and not DASHSCOPE_API_KEY:
        errors.append(
            "使用 dashscope 时必须设置 DASHSCOPE_API_KEY："
            "复制 .env.example 为 .env 并填入密钥，或由部署平台注入环境变量"
        )
    if LOG_LEVEL not in ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"):
        errors.append(f"LOG_LEVEL={LOG_LEVEL!r} 无效")
    if errors:
        raise RuntimeError("配置校验失败：\n- " + "\n- ".join(errors))
