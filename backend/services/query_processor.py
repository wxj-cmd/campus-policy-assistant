"""
智能查询处理器
采用"规则预检 + 复杂情况调大模型"的分级策略
流程：
1. 输入预处理（规则，零耗时）
2. 规则快速预检（正则，零耗时）
   ├── 简单问题（80%）→ 直接回答，零额外耗时
   └── 复杂问题（20%）→ 调大模型做深度分析
       ├── 多意图 → 分任务生成
       ├── 模糊歧义 → 主动澄清追问
       └── 范围宽泛 → 多方案覆盖
3. 分任务生成输出
优化项：
- 优化一：多意图分独立检索，每个子意图单独召回文档
- 优化二：BGE语义相似度校验，避免近义词误拆
- 优化三：扩充拆分规则 + 子句长度过滤，提升覆盖率
"""
import re
import json
import numpy as np
from typing import List, Dict, Tuple, Optional
from datetime import datetime
from backend.config import SYSTEM_PROMPT
from backend.services.embedding import embedder


class InputPreprocessor:
    """环节1：输入预处理 - 清洗口语噪声、指代消解、历史拼接"""
    NOISE_PREFIX = re.compile(
        r'^(那个|这个|请问|我想问|你好|嗨|喂|嗯|呃|啊|哦|'
        r'那个那个|就是|我想|我有个问题|帮我|麻烦|请教|'
        r'问一下|想问一下|想请问|我想请问|我问问|我咨询)'
    )
    NOISE_SUFFIX = re.compile(
        r'(谢谢|感谢|拜托了|谢谢啦|好的|嗯嗯|好的谢谢|谢谢你|'
        r'麻烦了|多谢|感谢您|谢谢您|辛苦|辛苦了)$'
    )
    REPEATED_PUNCT = re.compile(r'([？?！!。，,\.])\1+')
    REPEATED_WORD = re.compile(r'(.{2,3})\1{1,}')

    @staticmethod
    def clean_noise(text: str) -> str:
        text = re.sub(r'\s+', ' ', text).strip()
        text = InputPreprocessor.NOISE_PREFIX.sub('', text).strip()
        text = InputPreprocessor.NOISE_SUFFIX.sub('', text).strip()
        text = InputPreprocessor.REPEATED_PUNCT.sub(r'\1', text)
        text = InputPreprocessor.REPEATED_WORD.sub(r'\1', text)
        return text.strip()

    @staticmethod
    def resolve_reference(query: str, history: List[Dict]) -> str:
        if not history:
            return query
        reference_words = {'它', '他', '她', '这个', '那个', '这些', '那些',
                          '上面', '刚才', '之前', '上一条', '那', '这', '该', '此', '其'}
        if not any(word in query for word in reference_words):
            return query
        for h in reversed(history[-3:]):
            q = h.get("question", "")
            if q:
                return f"关于「{q}」的问题：{query}"
        return query

    @staticmethod
    def build_enhanced_context(query: str, history: List[Dict]) -> Tuple[str, str]:
        cleaned = InputPreprocessor.clean_noise(query)
        resolved = InputPreprocessor.resolve_reference(cleaned, history)
        context_summary = ""
        if history:
            topics = []
            for h in history[-3:]:
                q = h.get("question", "")
                if q:
                    topics.append(q[:15] + ("..." if len(q) > 15 else ""))
            if topics:
                context_summary = " | ".join(topics)
        return resolved, context_summary


class RulePreChecker:
    """
    环节2：规则快速预检
    用正则和关键词判断问题是否复杂，零耗时
    """
    # 优化三：扩充多意图连接词，覆盖显性并列、口语分隔、标点分隔
    INTENT_CONNECTORS = re.compile(
        r'(?:，|；|和|与|以及|还有|同时|并且|而且|另外|此外|顺便|还有就是|以及还有)'
    )
    # 学校相关主题词（有文档支撑的）
    TOPIC_KEYWORDS = [
        '大创', '竞赛', '奖学金', '助学金', '转专业', '毕业', '选课',
        '考试', '请假', '宿舍', '食堂', '图书馆', '入党', '社团',
        '实习', '论文', '答辩', '休学', '退学', '复学', '处分',
        '违纪', '贷款', '补助', '补贴', '学分', '成绩', '课程',
        '校园卡', '学生会', '入党', '考研', '就业', '创业',
        '报销', '经费', '项目', '申请', '审批', '流程',
        '费用', '参赛', '报名', '培训',
        '奖励', '资助', '资金', '奖金',
        '条件', '要求', '标准', '规定', '办法', '细则',
        '手续', '材料', '表格', '模板',
        '时间', '地点', '部门', '科室', '办公室',
        '电话', '联系', '咨询', '办理', '处理',
        '能否', '可以', '怎么', '如何', '哪些', '什么',
    ]
    # 宽泛词（单独出现时表示问题太泛）
    VAGUE_WORDS = {'奖学金', '助学金', '转专业', '休学', '退学', '毕业',
                   '竞赛', '大创', '处分', '请假', '报销', '贷款'}

    @staticmethod
    def _cosine_similarity(vec1: np.ndarray, vec2: np.ndarray) -> float:
        """计算两个向量的余弦相似度（优化二：语义校验工具函数，兼容(512,) / (1,512)维度）"""
        # 统一展平为一维向量，消除批量维度带来的矩阵乘法错位问题
        v1 = np.asarray(vec1).ravel()
        v2 = np.asarray(vec2).ravel()
        norm1 = np.linalg.norm(v1)
        norm2 = np.linalg.norm(v2)
        if norm1 == 0 or norm2 == 0:
            return 0.0
        return float(np.dot(v1, v2) / (norm1 * norm2))

    @staticmethod
    def is_simple_query(query: str) -> bool:
        """
        判断是否为简单问题（80%的问题属于此类）
        简单问题特征：单一主题、信息完整、无歧义
        """
        # 1. 检测多意图：包含连接词且连接的是不同主题
        if RulePreChecker.INTENT_CONNECTORS.search(query):
            parts = RulePreChecker.INTENT_CONNECTORS.split(query)
            topics = []
            for p in parts:
                matched = [t for t in RulePreChecker.TOPIC_KEYWORDS if t in p]
                topics.extend(matched)
            # 如果连接了多个不同主题 → 复杂问题
            unique_topics = set(topics)
            if len(unique_topics) >= 2:
                return False
        # 2. 检测范围宽泛：问题太短且是宽泛词
        if len(query) <= 6:
            for word in RulePreChecker.VAGUE_WORDS:
                if query == word or query.endswith(word):
                    return False
        # 3. 检测是否包含明确主题
        has_topic = any(t in query for t in RulePreChecker.TOPIC_KEYWORDS)
        if not has_topic and len(query) < 10:
            return False
        # 其余情况视为简单问题
        return True

    @staticmethod
    def detect_multi_intent(query: str) -> List[Dict]:
        """检测多意图，返回拆分后的子意图列表
        优化二：新增BGE语义相似度校验，避免近义词误拆
        优化三：新增子句长度过滤，避免碎片误拆；超过3个意图放行给大模型
        """
        if not RulePreChecker.INTENT_CONNECTORS.search(query):
            return []

        parts = RulePreChecker.INTENT_CONNECTORS.split(query)
        parts = [p.strip() for p in parts if p.strip()]

        # 优化三：过滤过短的碎片子句，必须包含主题关键词才算有效意图
        valid_parts = []
        for p in parts:
            if len(p) >= 6 and any(t in p for t in RulePreChecker.TOPIC_KEYWORDS):
                valid_parts.append(p)

        if len(valid_parts) <= 1:
            return []

        # 优化二：BGE语义相似度校验，近义主题不拆分
        vec1 = embedder.encode(valid_parts[0], use_preprocess=False)
        vec2 = embedder.encode(valid_parts[1], use_preprocess=False)
        sim = RulePreChecker._cosine_similarity(vec1, vec2)
        # 相似度>0.75 判定为同一主题，不拆分
        if sim > 0.75:
            return []

        # 超过3个意图，规则层不处理，放行给大模型深度分析
        if len(valid_parts) > 3:
            return []

        intents = []
        for i, part in enumerate(valid_parts):
            intents.append({
                "id": i + 1,
                "subject": part,
                "priority": "high" if i == 0 else "medium",
                "description": part[:30]
            })
        return intents

    @staticmethod
    def detect_vague(query: str) -> bool:
        """检测是否为宽泛问题"""
        if len(query) <= 6:
            for word in RulePreChecker.VAGUE_WORDS:
                if query == word or query.endswith(word):
                    return True
        return False

    @staticmethod
    def get_suggested_approaches(query: str) -> List[str]:
        """针对宽泛问题提供多套方案"""
        if '奖学金' in query:
            return [
                "奖学金评定标准（成绩要求、评选条件）",
                "奖学金申请流程（申请时间、所需材料）",
                "奖学金种类及金额（各类奖学金介绍）"
            ]
        if '转专业' in query:
            return [
                "转专业申请条件（成绩要求、年级限制）",
                "转专业办理流程（申请时间、审批流程）",
                "转专业注意事项（名额限制、考试要求）"
            ]
        if '竞赛' in query or '大创' in query:
            return [
                "大创项目申请流程",
                "竞赛参赛流程及要求",
                "竞赛费用报销政策"
            ]
        if '毕业' in query:
            return [
                "毕业条件（学分要求、论文要求）",
                "毕业流程（答辩、离校手续）",
                "延期毕业相关规定"
            ]
        if '处分' in query or '违纪' in query:
            return [
                "违纪处分种类及标准",
                "处分申诉流程",
                "解除处分相关规定"
            ]
        if '请假' in query:
            return [
                "请假流程及审批权限",
                "请假时长规定",
                "销假手续"
            ]
        return []


class DeepAnalyzer:
    """
    环节2（进阶）：大模型深度分析
    仅对复杂问题调用，分析多意图和模糊歧义
    """
    ANALYSIS_PROMPT = """你是一个智能问答系统的意图分析专家。分析用户输入，只输出JSON。
用户身份：{role}
用户输入：{query}
对话上下文：{context}
输出格式（只输出JSON，不要任何其他内容）：
{{
  "intents": [
    {{"id": 1, "subject": "子意图1", "priority": "high"}},
    {{"id": 2, "subject": "子意图2", "priority": "medium"}}
  ],
  "ambiguity": {{
    "has_ambiguity": true/false,
    "missing_params": ["缺失参数"],
    "polysemy": ["一词多义"],
    "vague_scope": ["范围宽泛"]
  }},
  "clarification_needed": true/false,
  "clarification_questions": ["追问1", "追问2"],
  "suggested_approaches": ["方案1", "方案2"]
}}
规则：
1. 多意图：拆分为原子化子意图，第一个为high优先级
2. 模糊检测：检查缺失参数、一词多义、范围宽泛
3. 需要澄清时提供1-2个简洁追问
4. 范围宽泛时提供多套方案"""

    @staticmethod
    def build_prompt(query: str, context: str, role: str) -> List[Dict]:
        user_prompt = DeepAnalyzer.ANALYSIS_PROMPT.format(
            role=role, query=query, context=context or "无"
        )
        return [
            {"role": "system", "content": "你只输出JSON，不要任何其他内容。"},
            {"role": "user", "content": user_prompt}
        ]

    @staticmethod
    def parse_response(response: str) -> Dict:
        """解析大模型返回的JSON"""
        # 尝试提取JSON
        json_match = re.search(r'\{.*\}', response, re.DOTALL)
        if json_match:
            try:
                return json.loads(json_match.group(0))
            except json.JSONDecodeError:
                pass
        # 兜底
        return {
            "intents": [],
            "ambiguity": {"has_ambiguity": False, "missing_params": [],
                         "polysemy": [], "vague_scope": []},
            "clarification_needed": False,
            "clarification_questions": [],
            "suggested_approaches": []
        }


class TaskGenerator:
    """环节5：分任务生成输出"""
    @staticmethod
    def build_multi_intent_prompt(query: str, intents: List[Dict],
                                   contexts: List[Dict], history: List[Dict]) -> List[Dict]:
        system = SYSTEM_PROMPT
        priority_order = {"high": 0, "medium": 1, "low": 2}
        sorted_intents = sorted(intents, key=lambda x: priority_order.get(x.get("priority", "medium"), 1))
        intents_text = ""
        for i, intent in enumerate(sorted_intents, 1):
            tag = "【核心】" if intent.get("priority") == "high" else "【次要】"
            intents_text += f"\n{i}. {tag} {intent['subject']}"
        context_text = ""
        for i, ctx in enumerate(contexts, 1):
            source = ctx['metadata']['source']
            context_text += f"\n【参考文档{i}】来源：{source}\n{ctx['content']}\n"
        user_prompt = f"""用户的问题包含多个子意图，请按优先级依次回答。

用户原始问题：{query}

识别到的子意图（按优先级排序）：
{intents_text}

【参考文档】
{context_text}

回答时请使用自然段落文字，仅用 **文字** 强调关键信息，不要使用 Markdown 格式符号。如果某个子意图缺乏文档支持，明确说明"""
        messages = [{"role": "system", "content": system}]
        if history:
            for h in history[-4:]:
                messages.append({"role": "user", "content": h.get("question", "")})
                messages.append({"role": "assistant", "content": h.get("answer", "")})
        messages.append({"role": "user", "content": user_prompt})
        return messages

    @staticmethod
    def build_multi_scheme_prompt(query: str, approaches: List[str],
                                   contexts: List[Dict], history: List[Dict]) -> List[Dict]:
        system = SYSTEM_PROMPT
        context_text = ""
        for i, ctx in enumerate(contexts, 1):
            source = ctx['metadata']['source']
            context_text += f"\n【参考文档{i}】来源：{source}\n{ctx['content']}\n"
        schemes_text = "\n".join([f"{i+1}. {s}" for i, s in enumerate(approaches)])
        user_prompt = f"""用户的问题「{query}」涉及范围较广，请从以下几个角度分别回答：

{schemes_text}

【参考文档】
{context_text}

回答时请使用自然段落文字，仅用 **文字** 强调关键信息，不要使用 Markdown 格式符号。如果某个方案缺乏文档支持，明确说明"""
        messages = [{"role": "system", "content": system}]
        if history:
            for h in history[-4:]:
                messages.append({"role": "user", "content": h.get("question", "")})
                messages.append({"role": "assistant", "content": h.get("answer", "")})
        messages.append({"role": "user", "content": user_prompt})
        return messages


class QueryProcessor:
    """
    智能查询处理器 - 主入口
    规则预检 + 复杂情况调大模型
    """
    def __init__(self):
        self.preprocessor = InputPreprocessor()
        self.checker = RulePreChecker()
        self.deep_analyzer = DeepAnalyzer()
        self.generator = TaskGenerator()

    def route(self, query: str) -> Dict:
        """决定走快速RAG还是Agent通道。

        关键点：混合问题（如「奖学金申请条件和转专业流程」）会被 is_simple_query
        判为 False。若仅按该结果路由，问题会直接进 Agent，导致 process() 内的
        多意图拆分 + 分意图独立检索逻辑永远不执行（死代码）。
        因此规则若能确定拆出多意图，即使 is_simple=False 也走快速RAG通道。
        """
        is_simple = self.checker.is_simple_query(query)
        rule_intents = [] if is_simple else self.checker.detect_multi_intent(query)
        return {
            "use_fast_rag": is_simple or bool(rule_intents),
            "is_simple": is_simple,
            "rule_intents": rule_intents,
        }

    async def process(
        self,
        query: str,
        contexts: List[Dict],
        history: List[Dict],
        role: str,
        llm_chat_func=None,
        retrieve_func=None  # 优化一：新增检索函数参数，不传则沿用原有全局上下文
    ) -> Dict:
        """
        处理用户查询
        返回:
        {
            "type": "direct" | "clarify" | "multi_scheme" | "multi_intent",
            "query": 处理后的查询,
            "messages": 用于生成回答的messages,
            "clarification": 追问信息,
        }
        """
        # ===== 环节1：输入预处理（规则，零耗时） =====
        cleaned_query, context_summary = self.preprocessor.build_enhanced_context(query, history)

        # ===== 环节2：规则快速预检（正则，零耗时） =====
        # 先检测多意图
        rule_intents = self.checker.detect_multi_intent(cleaned_query)
        # 检测宽泛问题
        is_vague = self.checker.detect_vague(cleaned_query)
        # 判断是否为简单问题
        is_simple = self.checker.is_simple_query(cleaned_query)

        # ===== 决策路由 =====
        # 情况A：规则明确检测到多意图 → 分意图独立检索 → 分任务生成
        if rule_intents:
            # 优化一：分意图独立检索 + 结果去重
            if retrieve_func:
                all_contexts = []
                seen_keys = set()
                for intent in rule_intents:
                    # 每个子意图单独召回文档
                    sub_docs = await retrieve_func(intent["subject"])
                    for doc in sub_docs:
                        # 按「来源文件 + 内容前50字符哈希」去重
                        source = doc["metadata"]["source"]
                        content_key = hash(doc["content"][:50])
                        unique_key = (source, content_key)
                        if unique_key not in seen_keys:
                            seen_keys.add(unique_key)
                            all_contexts.append(doc)
                # 用分意图检索合并后的结果替换全局上下文
                contexts = all_contexts

            messages = self.generator.build_multi_intent_prompt(
                cleaned_query, rule_intents, contexts, history
            )
            return {
                "type": "multi_intent",
                "query": cleaned_query,
                "messages": messages
            }

        # 情况B：规则检测到宽泛问题 → 多方案覆盖
        if is_vague:
            approaches = self.checker.get_suggested_approaches(cleaned_query)
            if approaches:
                messages = self.generator.build_multi_scheme_prompt(
                    cleaned_query, approaches, contexts, history
                )
                return {
                    "type": "multi_scheme",
                    "query": cleaned_query,
                    "messages": messages
                }

        # 情况C：简单问题 → 直接回答，零额外耗时
        if is_simple:
            return {
                "type": "direct",
                "query": cleaned_query
            }

        # 情况D：复杂问题 → 调大模型做深度分析
        if llm_chat_func:
            analysis_messages = self.deep_analyzer.build_prompt(
                cleaned_query, context_summary, role
            )
            analysis_text = ""
            async for token in llm_chat_func(analysis_messages, stream=False):
                analysis_text += token
            analysis = self.deep_analyzer.parse_response(analysis_text)

            deep_intents = analysis.get("intents", [])
            ambiguity = analysis.get("ambiguity", {})
            needs_clarify = analysis.get("clarification_needed", False)
            questions = analysis.get("clarification_questions", [])
            approaches = analysis.get("suggested_approaches", [])

            # 深度分析后路由
            if needs_clarify and ambiguity.get("has_ambiguity") and questions:
                return {
                    "type": "clarify",
                    "query": cleaned_query,
                    "clarification": {
                        "questions": questions,
                        "ambiguity": ambiguity
                    }
                }

            if len(deep_intents) > 1:
                messages = self.generator.build_multi_intent_prompt(
                    cleaned_query, deep_intents, contexts, history
                )
                return {
                    "type": "multi_intent",
                    "query": cleaned_query,
                    "messages": messages
                }

            if approaches:
                messages = self.generator.build_multi_scheme_prompt(
                    cleaned_query, approaches, contexts, history
                )
                return {
                    "type": "multi_scheme",
                    "query": cleaned_query,
                    "messages": messages
                }

        # 兜底：直接回答
        return {
            "type": "direct",
            "query": cleaned_query
        }


# 全局实例
query_processor = QueryProcessor()
