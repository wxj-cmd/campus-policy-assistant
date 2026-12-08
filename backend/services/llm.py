import os
import re
import logging
from typing import List, Dict, AsyncGenerator
from datetime import datetime

# 必须在 import langchain_ollama / ollama 之前清除环境变量，
# 否则 ollama 库会在模块加载时读取 OLLAMA_HOST 并缓存。
for _k in ("OLLAMA_HOST", "OLLAMA_PORT", "OLLAMA_BASE_URL", "OLLAMA_HOST_URL"):
    os.environ.pop(_k, None)

from langchain_core.messages import SystemMessage, HumanMessage, AIMessage
from langchain_ollama import ChatOllama
from langchain_openai import ChatOpenAI

from backend.config import (
    LLM_PROVIDER,
    VLLM_BASE_URL,
    VLLM_MODEL_NAME,
    OLLAMA_BASE_URL,
    OLLAMA_MODEL_NAME,
    DASHSCOPE_API_KEY,
    DASHSCOPE_BASE_URL,
    DASHSCOPE_MODEL_NAME,
    DASHSCOPE_EXTRA_BODY,
    SYSTEM_PROMPT
)

logger = logging.getLogger(__name__)


class OutputCleaner:
    """流式输出清洗器：移除 deepseek-r1 的 <think> 标签"""

    def __init__(self):
        self.buffer = ""
        self.in_think = False

    async def process_chunk(self, chunk: str) -> str:
        """实时过滤 <think>...</think> 标签"""
        self.buffer += chunk
        result = ""

        if not self.in_think:
            if "<think>" in self.buffer:
                parts = self.buffer.split("<think>", 1)
                result += parts[0]
                self.in_think = True
                self.buffer = parts[1]

                if "</think>" in self.buffer:
                    parts = self.buffer.split("</think>", 1)
                    self.in_think = False
                    self.buffer = parts[1]
                    remaining = await self.process_chunk("")
                    result += remaining
            else:
                last_6 = self.buffer[-6:] if len(self.buffer) >= 6 else self.buffer
                if any(last_6.startswith(prefix) for prefix in ["<", "<t", "<th", "<thi", "<thin", "<think"]):
                    pass
                else:
                    result = self.buffer
                    self.buffer = ""
        else:
            if "</think>" in self.buffer:
                parts = self.buffer.split("</think>", 1)
                self.in_think = False
                self.buffer = parts[1]
                remaining = await self.process_chunk("")
                result += remaining
            else:
                self.buffer = ""

        return result

    def flush(self) -> str:
        result = ""
        if self.buffer and not self.in_think:
            result = self.buffer
            self.buffer = ""
        return result


class StreamSanitizer:
    """按行增量清洗流式 token，保证实时输出与落库文本一致。"""

    def __init__(self):
        self.buffer = ""

    @staticmethod
    def _clean_line(line: str) -> str:
        return re.sub(r"^\s*(?:#{1,6}\s+|[-*]\s+)", "", line)

    def feed(self, token: str) -> str:
        self.buffer += token
        output = ""
        while "\n" in self.buffer:
            line, self.buffer = self.buffer.split("\n", 1)
            output += self._clean_line(line) + "\n"
        return output

    def flush(self) -> str:
        if not self.buffer:
            return ""
        remaining = self._clean_line(self.buffer)
        self.buffer = ""
        return remaining


class AnswerCleaner:
    """
    全量答案清洗器：确保输出为纯文本 + **加粗**，前端无需 marked.js。
    处理小模型常见输出缺陷：Markdown 残留、undefined 占位、空壳段落等。
    """

    # 行级：整行只有 undefined / null / None 字样（大小写不敏感）
    RE_UNDEFINED_LINE = re.compile(r'^\s*(undefined|null|none|NaN)\s*$', re.IGNORECASE)

    @staticmethod
    def clean(text: str) -> str:
        # 1. 统一换行符
        text = text.replace('\r\n', '\n').replace('\r', '\n')

        # 2. 移除 Markdown 标题：## text → text
        text = re.sub(r'^#{1,6}\s+', '', text, flags=re.MULTILINE)

        # 3. 移除 Markdown 无序列表：- / * item → item
        text = re.sub(r'^(\s*)[-*]\s+', r'\1', text, flags=re.MULTILINE)

        # 4. 修复有序列表缺空格：1.text → 1. text
        text = re.sub(r'^(\s*\d+)\.(\S)', r'\1. \2', text, flags=re.MULTILINE)

        # 5. 删除空壳加粗：**** 或 ** **
        text = re.sub(r'\*\*\s*\*\*', '', text)

        # 6. 规范化加粗：去掉 ** 与内容之间的空格
        text = re.sub(r'\*\*\s+(.+?)\s+\*\*', r'**\1**', text)

        # 7. 移除不成对的孤立 **
        text = AnswerCleaner._remove_orphan_bold(text)

        # 8. 按行过滤：删除整行就是 undefined/null/none 的占位行
        lines = text.split('\n')
        lines = [l for l in lines if not AnswerCleaner.RE_UNDEFINED_LINE.match(l)]

        # 9. 删除连续空行之后紧跟的纯标点行（如孤立的 "："）
        cleaned_lines = []
        for i, line in enumerate(lines):
            stripped = line.strip()
            # 跳过纯标点/空白行（长度 ≤ 2 且只有标点符号）
            if stripped and len(stripped) <= 2:
                if all(c in '：:，,。.!！?？、；;…——' for c in stripped):
                    # 前一行是空行则跳过（避免悬挂标点）
                    if i > 0 and not lines[i-1].strip():
                        continue
            cleaned_lines.append(line)
        lines = cleaned_lines

        # 10. 压缩多余空行（3+ → 2）
        text = '\n'.join(lines)
        text = re.sub(r'\n{3,}', '\n\n', text)

        # 11. 去除行尾空白
        text = '\n'.join(line.rstrip() for line in text.split('\n'))

        return text.strip()

    @staticmethod
    def _remove_orphan_bold(text: str) -> str:
        """移除不成对的 ** 标记（模型输出不完整的加粗语法）"""
        result = []
        i = 0
        open_idx = -1
        while i < len(text):
            if text[i:i+2] == '**':
                if open_idx >= 0:
                    # 闭合一个配对
                    result.append(text[open_idx:i])  # 不含开头的 **
                    result.append(text[i:i+2])       # 闭合 **
                    open_idx = -1
                    i += 2
                else:
                    # 开启一个候选配对
                    open_idx = i
                    i += 2
            else:
                if open_idx < 0:
                    result.append(text[i])
                i += 1

        # 末尾未闭合：丢弃 open_idx 位置的 **，原样输出后续内容
        if open_idx >= 0:
            result.append(text[open_idx + 2:])

        return ''.join(result)


def _to_langchain_messages(messages: List[Dict]):
    result = []
    for m in messages:
        role = m["role"]
        content = m["content"]
        if role == "system":
            result.append(SystemMessage(content=content))
        elif role == "user":
            result.append(HumanMessage(content=content))
        elif role == "assistant":
            result.append(AIMessage(content=content))
    return result


# 生成中断标记：大模型调用失败时把错误写进回答流，让用户明确知道"这段不是答案"。
# app.py 据此把 trace 标成 error + FALLBACK——否则一次失败会被记成"正常回答且无
# 任何异常标签"，管理端看起来一切正常，这正是"回答不精准却查不出原因"的典型。
GENERATION_INTERRUPTED_MARK = "[生成中断"


def generation_interrupted(text: str) -> bool:
    """判断回答文本是否包含生成中断标记。"""
    return GENERATION_INTERRUPTED_MARK in (text or "")


class LLMService:
    def __init__(self):
        self.provider = LLM_PROVIDER
        self.llm = None

        if self.provider == "ollama":
            self.llm = ChatOllama(
                model=OLLAMA_MODEL_NAME,
                base_url=OLLAMA_BASE_URL,
                temperature=0.7,
                num_ctx=8192,
                top_p=0.9,
            )
            logger.info(f"LLM: Ollama/{OLLAMA_MODEL_NAME} @ {OLLAMA_BASE_URL}")
        elif self.provider == "dashscope":
            if not DASHSCOPE_API_KEY:
                raise ValueError(
                    "LLM_PROVIDER=dashscope 时需要设置环境变量 DASHSCOPE_API_KEY "
                    "（在阿里云百炼控制台获取：https://bailian.console.aliyun.com/）"
                )
            self.llm = ChatOpenAI(
                model=DASHSCOPE_MODEL_NAME,
                base_url=DASHSCOPE_BASE_URL,
                api_key=DASHSCOPE_API_KEY,
                temperature=0.7,
                max_tokens=2048,
                top_p=0.9,
                streaming=True,
                # 思维链开关等厂商私有参数由配置透传，代码里不写死
                extra_body=DASHSCOPE_EXTRA_BODY or None,
            )
            logger.info(
                f"LLM: DashScope/{DASHSCOPE_MODEL_NAME} @ {DASHSCOPE_BASE_URL} "
                f"extra_body={DASHSCOPE_EXTRA_BODY}"
            )
        else:
            self.llm = ChatOpenAI(
                model=VLLM_MODEL_NAME,
                base_url=VLLM_BASE_URL,
                api_key="dummy",
                temperature=0.7,
                max_tokens=2048,
                top_p=0.9,
                streaming=True,
            )
            logger.info(f"LLM: vLLM/{VLLM_MODEL_NAME} @ {VLLM_BASE_URL}")

    def build_prompt(self, query: str, contexts: List[Dict], history: List[Dict] = None):
        system = SYSTEM_PROMPT

        context_text = ""
        source_files = []
        seen_sources = set()

        for i, ctx in enumerate(contexts, 1):
            source = ctx['metadata']['source']
            context_text += f"\n【参考文档{i}】来源：{source}\n{ctx['content']}\n"
            if source not in seen_sources:
                seen_sources.add(source)
                source_files.append(source)

        source_list_str = "、".join([f"《{s}》" for s in source_files])

        user_prompt = """请基于以下参考文档回答问题。

【参考文档】
""" + context_text + f"""

【用户问题】
{query}

本次参考文档：{source_list_str}
"""

        messages = [{"role": "system", "content": system}]

        if history:
            for h in history[-4:]:
                messages.append({"role": "user", "content": h.get("question", "")})
                messages.append({"role": "assistant", "content": h.get("answer", "")})

        messages.append({"role": "user", "content": user_prompt})
        return messages, source_files

    async def chat(self, query: str, contexts: List[Dict], history: List[Dict] = None) -> AsyncGenerator[str, None]:
        messages, sources = self.build_prompt(query, contexts, history)
        async for token in self._stream(messages):
            yield token

    async def chat_with_messages(self, messages: List[Dict], stream: bool = True) -> AsyncGenerator[str, None]:
        if stream:
            async for token in self._stream(messages):
                yield token
        else:
            full_response = ""
            async for token in self._stream(messages):
                full_response += token
            yield full_response

    async def think(self, messages: List[Dict]) -> str:
        """非流式获取 LLM 短响应（用于对话摘要等辅助任务）"""
        full = ""
        async for token in self._stream(messages):
            full += token
        return full.strip()

    async def ainvoke_lc(self, messages, tools=None):
        """供 Agent 使用：原生 LangChain 消息 + function calling。"""
        model = self.llm.bind_tools(tools) if tools else self.llm
        return await model.ainvoke(messages)

    async def _stream(self, messages: List[Dict]) -> AsyncGenerator[str, None]:
        lc_messages = _to_langchain_messages(messages)
        cleaner = OutputCleaner()

        try:
            async for chunk in self.llm.astream(lc_messages):
                token = chunk.content
                if not token:
                    continue

                cleaned = await cleaner.process_chunk(token)
                if cleaned:
                    yield cleaned

            remaining = cleaner.flush()
            if remaining:
                yield remaining
        except Exception as e:
            logger.error(f"LLM stream error: {e}")
            yield f"\n\n{GENERATION_INTERRUPTED_MARK}: {str(e)[:100]}]"


llm = LLMService()
