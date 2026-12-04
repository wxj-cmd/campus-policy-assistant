"""全局配置。

所有密钥只能通过环境变量或项目根目录 .env 提供，源码中不保留任何默认值。
"""
import os
from pathlib import Path

from backend import envloader  # noqa: F401  导入即加载 .env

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
