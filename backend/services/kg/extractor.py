"""图谱抽取器：文件名规则 → 正文规则 → 候选实体/关系。

分两趟跑，因为两类信息依赖关系不同：

- **第一趟（单文档内）**：标题、文种、文号、发布日、发文机关、责任部门、主题、
  适用对象、关键条款——每份文件自己就能定，不需要别的文件。
- **第二趟（跨文档）**：``BASED_ON`` / ``SUPERSEDES`` 的终点是另一份文件，
  必须等全部 Policy 节点入库、标题索引建好之后才能解析。解析不到终点的引用
  直接丢弃并记入 ``unresolved``，这就是"幻觉引用率 = 0"的落地方式。

抽取原则：**确定性优先**。文件名规则 > 正文句式规则 > 人工词典；LLM 辅助抽取
留了接口（``llm_assist``），但默认关闭——规则已经能覆盖主要关系，而 LLM 抽取
在无标注数据时无法验证精度，宁可不进图谱。
"""
import logging
import re
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from backend.config import KG_CLAUSE_MAX_PER_POLICY, KG_TOPIC_BODY_WEIGHT, KG_TOPIC_MIN_SCORE, KG_TOPIC_TITLE_WEIGHT
from backend.constants import EntityType, RelationType
from backend.services.kg.schema import KGSeed, normalize_text, normalize_title

logger = logging.getLogger(__name__)


@dataclass
class PolicyRecord:
    """一份文件在第一趟抽取中的全部结构化信息。"""

    source: str
    title: str
    doc_type: str = ""
    doc_no: str = ""
    publish_date: str = ""
    permission: str = "student"
    chunk_count: int = 0
    issuer: str = ""
    issuer_evidence: str = ""
    topic: str = ""
    topic_score: float = 0.0
    unresolved: List[str] = field(default_factory=list)

    @property
    def key(self) -> str:
        return self.source

    def props(self) -> Dict[str, Any]:
        return {
            "title": self.title,
            "doc_type": self.doc_type,
            "doc_no": self.doc_no,
            "publish_date": self.publish_date,
            "permission": self.permission,
            "chunk_count": self.chunk_count,
            "issuer": self.issuer,
            "topic": self.topic,
        }


@dataclass
class Edge:
    """待入库的一条边（终点可能还没解析出来，用 target_name 暂存）。"""

    relation: RelationType
    source_key: str
    target_name: str
    target_key: str = ""
    evidence: Dict[str, Any] = field(default_factory=dict)


class PolicyExtractor:
    """基于规则的抽取器。所有正则与词表来自 ``KGSeed``，本文件不含业务字面量。"""

    def __init__(self, seed: KGSeed, keyword_idf: Optional[Dict[str, float]] = None) -> None:
        """Args:
            seed: 外置规则。
            keyword_idf: 主题关键词的逆文档频率。传入后主题判定按 idf 加权——
                否则 23 个关键词的"教学"会碾压 4 个关键词的"奖助"，
                类别分布会变成"关键词表长度排行榜"。
                不传则每个关键词等权（1.0），仅用于单文件测试。
        """
        self.seed = seed
        self.keyword_idf = keyword_idf or {}

    # ==================== 第一趟：单文档 ====================
    def extract_policy(
        self,
        source: str,
        chunks: Sequence[Dict[str, Any]],
        *,
        permission: str = "student",
    ) -> Tuple[PolicyRecord, List[Edge]]:
        """抽一份文件的 Policy 节点属性与"单文档内就能确定"的边。

        Args:
            source: 文件名（与切片 metadata.source 完全一致，作为 Policy 主键）。
            chunks: 该文件的切片列表，每项含 ``chunk_id`` / ``content``。
            permission: 权限级别，沿用切片 metadata。

        Returns:
            (PolicyRecord, 可以直接入库的边列表)。跨文档引用放在
            ``PolicyRecord.unresolved`` 之外的返回值里由调用方解析。
        """
        ordered = sorted(chunks, key=lambda c: c.get("chunk_id", 0))
        full = normalize_text("\n".join(str(c.get("content") or "") for c in ordered))
        # chunk 边界保留给证据回溯：条款、关系都要能落回具体切片
        boundaries: List[Tuple[int, int]] = []  # (chunk_id, 该切片在 full 中的结束偏移)
        cursor = 0
        for chunk in ordered:
            cursor += len(normalize_text(str(chunk.get("content") or "")))
            boundaries.append((int(chunk.get("chunk_id", 0) or 0), cursor))

        title, doc_type = self._title_from_filename(source)
        if len(title) < self.seed.min_title_len:
            # 文件名给不出可用标题（如"章程标准版""新建文档"）时才看正文首页，
            # 否则正文里的书名号大概率是引用别家文件的（"依据《普通高等学校学生管理规定》"），
            # 用它当标题会把整份文件的身份搞错。
            body_title = self._title_from_body(full)
            if body_title:
                title = body_title
                doc_type = self._doc_type_of(title) or doc_type

        doc_no, doc_date = self._doc_no(full)
        sign_dept, sign_date = self._signature(full)

        record = PolicyRecord(
            source=source,
            title=title,
            doc_type=doc_type,
            doc_no=doc_no,
            publish_date=doc_date or sign_date,
            permission=permission,
            chunk_count=len(ordered),
            issuer=sign_dept or self.seed.issuer_fallback,
            issuer_evidence=sign_dept,
        )
        topic, score = self._topic(title, full)
        record.topic, record.topic_score = topic, score

        edges: List[Edge] = []
        if record.issuer:
            edges.append(
                Edge(
                    relation=RelationType.PUBLISHED_BY,
                    source_key=source,
                    target_name=record.issuer,
                    evidence={
                        "source": source,
                        "chunk_id": 0,
                        "trigger": "落款",
                        "snippet": sign_dept or self.seed.issuer_fallback,
                    },
                )
            )
        if record.publish_date:
            edges.append(
                Edge(
                    relation=RelationType.PUBLISHED_ON,
                    source_key=source,
                    target_name=record.publish_date,
                    evidence={"source": source, "chunk_id": 0, "trigger": "落款日期", "snippet": record.publish_date},
                )
            )
        if record.topic:
            edges.append(
                Edge(
                    relation=RelationType.BELONGS_TO,
                    source_key=source,
                    target_name=record.topic,
                    evidence={
                        "source": source,
                        "chunk_id": 0,
                        "trigger": "主题词匹配",
                        "snippet": f"score={score}",
                    },
                )
            )

        edges.extend(self._responsible_edges(source, full, boundaries))
        edges.extend(self._audience_edges(source, full, boundaries))
        edges.extend(self._clause_edges(source, full, boundaries))
        return record, edges

    # ==================== 第二趟：跨文档引用 ====================
    def extract_references(
        self,
        source: str,
        chunks: Sequence[Dict[str, Any]],
        resolve,
    ) -> Tuple[List[Edge], List[Dict[str, Any]]]:
        """抽 ``BASED_ON`` / ``SUPERSEDES``，终点用 ``resolve(title)`` 解析。

        Args:
            resolve: 调用方提供的标题解析函数，返回 ``(source|None, 候选数)``。

        Returns:
            (边列表, 未解析引用列表)。未解析的不入库，只进报告——
            这是"关系终点必须存在于图谱"这条质量门的执行处。
        """
        ordered = sorted(chunks, key=lambda c: c.get("chunk_id", 0))
        text = normalize_text("\n".join(str(c.get("content") or "") for c in ordered))
        edges: List[Edge] = []
        unresolved: List[Dict[str, Any]] = []

        for edge, title, trigger, snippet in self._reference_hits(text, ordered):
            target_source, candidates = resolve(title)
            if not target_source:
                unresolved.append(
                    {
                        "source": source,
                        "relation": str(edge),
                        "target_title": title,
                        "trigger": trigger,
                        "snippet": snippet,
                        "candidates": candidates,
                    }
                )
                continue
            if target_source == source:
                continue  # 自引用（文件引用自己的名字）无意义，跳过
            edges.append(
                Edge(
                    relation=edge,
                    source_key=source,
                    target_name=title,
                    target_key=target_source,
                    evidence={"source": source, "trigger": trigger, "snippet": snippet},
                )
            )
        return edges, unresolved

    # ==================== 文件名 ====================
    def _title_from_filename(self, source: str) -> Tuple[str, str]:
        stem = self.seed.strip_ext.sub("", source)
        stem = self.seed.strip_serial.sub("", stem)
        stem = self.seed.strip_trailing_date.sub("", stem)
        stem = self.seed.strip_noise.sub("", stem).strip()
        book = self.seed.booktitle.search(stem)
        # 文件名形如"关于印发《X》的通知"时，X 才是政策本名
        title = normalize_text(book.group(1)) if book else normalize_text(stem)
        title = title[: self.seed.title_max_len] or normalize_text(source)
        return title, self._doc_type_of(title)

    def _doc_type_of(self, title: str) -> str:
        matches = self.seed.doc_type.findall(title)
        return matches[-1] if matches else ""

    # ==================== 正文：标题 / 文号 / 落款 ====================
    def _title_from_body(self, text: str) -> str:
        """只在文件名标题不可用时兜底：取文件最开头的政策名。

        两种形态都见得到：``章程标准版.docx`` 开头是裸标题"攀枝花学院章程"，
        另一些是首页书名号 ``关于印发《X》的通知``。都限定在开头一小段内，
        避免把正文中段引用的上位法当成本文件标题。
        """
        head = text[: self.seed.body_title_head_window]
        if not head:
            return ""
        # 只看第一个书名号：它要么是本文件标题（"关于印发《X》的通知"），
        # 要么是引用的上位法（"依据《X》制定本办法"），二者必居其一。
        # 若是引用，说明首页没有自己的书名号标题，直接放弃——继续往后找
        # 只会把正文中段引用的别家文件当成本文件标题。
        book = self.seed.booktitle.search(head)
        if book:
            prefix = head[max(0, book.start() - self.seed.body_title_exclude_window): book.start()]
            if any(word in prefix for word in self.seed.body_title_exclude_prefix):
                return ""
            candidate = normalize_text(book.group(1))
            if candidate and len(candidate) <= self.seed.title_max_len:
                return candidate
            return ""
        # 裸标题：截到第一个结构词之前（"攀枝花学院章程序言…" → "攀枝花学院章程"）
        cut = len(head)
        for word in self.seed.body_title_stop_words:
            pos = head.find(word)
            if pos > 0:
                cut = min(cut, pos)
        candidate = head[:cut].strip()
        if self.seed.min_title_len <= len(candidate) <= self.seed.title_max_len:
            return candidate
        return ""

    def _doc_no(self, text: str) -> Tuple[str, str]:
        match = self.seed.doc_no.search(text)
        if not match:
            return "", ""
        prefix = match.group(1) or ""
        # 文号前缀正则只能按"汉字 + 学院/党委…"猜，遇到"攀枝花学院文件攀学院〔2021〕71号"
        # 会把"院文件"一起吞进来。这里按噪音词从左侧截断，只留真前缀。
        for noise in self.seed.doc_no_prefix_strip:
            if noise and noise in prefix:
                prefix = prefix.rsplit(noise, 1)[-1]
        doc_no = f"{prefix}〔{match.group(2)}〕{match.group(3)}号"
        date = self.seed.date_cn.search(text)
        publish = self._format_date(date) if date else ""
        return doc_no, publish

    def _signature(self, text: str) -> Tuple[str, str]:
        """落款：文末倒数第一处"部门 + 年月日"，排除"…办公室 X年X月X日印发"。"""
        tail_start = max(0, len(text) - self.seed.signature_window)
        tail = text[tail_start:]
        best: Tuple[str, str] = ("", "")
        for match in self.seed.signature.finditer(tail):
            dept_raw = normalize_text(match.group(1))
            after = tail[match.end(): match.end() + 4]
            if any(suffix in after for suffix in self.seed.issuer_exclude_suffix):
                continue  # 印发单位不是发文机关
            if any(suffix in dept_raw for suffix in self.seed.issuer_exclude_suffix):
                continue
            canonical = self.seed.canonical_department(dept_raw)
            if canonical:
                # 落款正则的分组是 (部门, 年, 月, 日)，与文号日期正则分组不同，
                # 这里显式取 2/3/4——早期版本按 1/2/3 取，导致无文号的文件全丢日期
                best = (canonical, self._format_date(match, 2, 3, 4))
        return best

    @staticmethod
    def _format_date(match, y: int = 1, m: int = 2, d: int = 3) -> str:
        year, month, day = match.group(y), match.group(m), match.group(d)
        try:
            return f"{int(year):04d}-{int(month):02d}-{int(day):02d}"
        except (TypeError, ValueError):
            return ""

    # ==================== 正文：主题 ====================
    def _topic(self, title: str, text: str) -> Tuple[str, float]:
        """主题判定：标题优先，标题无信号才看正文。

        规则很简单，但两处踩过坑：

        1. **标题优先**：标题是人写的、经过审核的，``通识选修课程管理办法``
           一定属于教学类。若把标题分和正文分直接相加，一份学籍文件的正文里
           出现十几次"课程""考核"就能把它拽进教学类——实测这样会把 15 份
           非教学文件错分。
        2. **idf 加权**：正文打分用关键词逆文档频率求和。不加权时关键词表越长
           的类别越占便宜（``教学`` 23 个词 vs ``奖助`` 6 个词），类别分布会变成
           "词表长度排行榜"。

        正文分低于阈值则不建边：错的主题边把文件挂到错误的聚合下，比缺失更难发现。
        """
        best_title: Tuple[str, float, float] = ("", 0.0, 0.0)  # (主题, 标题分, 正文分)
        best_body: Tuple[str, float] = ("", 0.0)
        for name, keywords in self.seed.topics:
            title_score = sum(
                self.keyword_idf.get(kw, 1.0) for kw in keywords if kw in title
            )
            body_score = sum(
                self.keyword_idf.get(kw, 1.0) for kw in keywords if kw in text
            )
            weighted_title = title_score * KG_TOPIC_TITLE_WEIGHT
            if weighted_title > best_title[1] or (
                weighted_title == best_title[1] and body_score > best_title[2]
            ):
                best_title = (name, weighted_title, body_score)
            if body_score > best_body[1]:
                best_body = (name, body_score)

        if best_title[1] > 0:
            return best_title[0], round(best_title[1] + best_title[2], 2)
        if best_body[1] >= KG_TOPIC_MIN_SCORE:
            return best_body[0], round(best_body[1] * KG_TOPIC_BODY_WEIGHT, 2)
        return "", round(best_body[1] * KG_TOPIC_BODY_WEIGHT, 2)

    # ==================== 正文：责任部门 / 适用对象 ====================
    def _responsible_edges(
        self, source: str, text: str, boundaries: List[Tuple[int, int]]
    ) -> List[Edge]:
        """「本办法由教务处负责解释」→ RESPONSIBLE_BY。

        只认含 ``负责解释`` 的句子：单看"由X负责"会把"由专业建设负责人负责"这类
        岗位职责错当成部门，实测噪声超过一半。
        """
        edges: List[Edge] = []
        if not self.seed.responsible_pattern.pattern:
            return edges
        seen: set = set()
        for match in self.seed.responsible_pattern.finditer(text):
            depts = self.seed.departments_in(match.group(1))
            for dept in depts:
                if dept in seen:
                    continue
                seen.add(dept)
                edges.append(
                    Edge(
                        relation=RelationType.RESPONSIBLE_BY,
                        source_key=source,
                        target_name=dept,
                        evidence={
                            "source": source,
                            "chunk_id": self._chunk_of(match.start(), boundaries),
                            "trigger": "负责解释",
                            "snippet": match.group(0)[:80],
                        },
                    )
                )
                if len(edges) >= self.seed.responsible_max:
                    return edges
        return edges

    def _audience_edges(
        self, source: str, text: str, boundaries: List[Tuple[int, int]]
    ) -> List[Edge]:
        """「本办法适用于我校本专科学生」→ APPLIES_TO。

        仅在"适用"句里取对象，不在全文做命中统计：全文统计会把顺带出现的
        "教师"也算成适用对象，实测精度不到 0.6。
        """
        edges: List[Edge] = []
        if not self.seed.applies_pattern.pattern:
            return edges
        seen: set = set()
        for match in self.seed.applies_pattern.finditer(text):
            scope = match.group(1)
            for name in self.seed.audience_hits(scope):
                if name in seen:
                    continue
                seen.add(name)
                edges.append(
                    Edge(
                        relation=RelationType.APPLIES_TO,
                        source_key=source,
                        target_name=name,
                        evidence={
                            "source": source,
                            "chunk_id": self._chunk_of(match.start(), boundaries),
                            "trigger": "适用条款",
                            "snippet": match.group(0)[:80],
                        },
                    )
                )
                if len(edges) >= self.seed.applies_max:
                    return edges
        return edges

    # ==================== 正文：关键条款 ====================
    def _clause_edges(
        self, source: str, text: str, boundaries: List[Tuple[int, int]]
    ) -> List[Edge]:
        """含数字/比例/期限的条件句 → Clause 节点。

        上限 ``KG_CLAUSE_MAX_PER_POLICY``：条款是证据锚点，不是全文副本，
        存全量会和向量库重复，还让图 JSON 膨胀十倍。
        """
        edges: List[Edge] = []
        if not self.seed.clause_split.pattern:
            return edges
        seen: set = set()
        offset = 0
        for sentence in self.seed.clause_split.split(text):
            start = text.find(sentence, offset)
            offset = start + len(sentence) if start >= 0 else offset
            clause = sentence.strip()
            if not clause:
                continue
            if not (self.seed.clause_min_len <= len(clause) <= self.seed.clause_max_len):
                continue
            if not self.seed.clause_signal.search(clause):
                continue
            if clause in seen:
                continue
            seen.add(clause)
            edges.append(
                Edge(
                    relation=RelationType.HAS_CLAUSE,
                    source_key=source,
                    target_name=clause,
                    evidence={
                        "source": source,
                        "chunk_id": self._chunk_of(max(start, 0), boundaries),
                        "trigger": "条款信号",
                        "snippet": clause,
                    },
                )
            )
            if len(edges) >= KG_CLAUSE_MAX_PER_POLICY:
                break
        return edges

    # ==================== 引用（供第二趟使用） ====================
    def _reference_hits(
        self, text: str, chunks: Sequence[Dict[str, Any]]
    ) -> Iterable[Tuple[RelationType, str, str, str]]:
        """按"依据/参照"与"废止/替代"两组触发词产出候选引用。

        必须保留触发词：正文出现《X》不等于引用，可能是"废止"或单纯列举。
        """
        for match in self.seed.based_on_pattern.finditer(text):
            trigger = match.group(1)
            if self.seed.based_on_triggers and trigger not in self.seed.based_on_triggers:
                continue
            title = normalize_title(match.group(2))
            if title:
                yield RelationType.BASED_ON, title, trigger, match.group(0)[:80]
        for match in self.seed.supersedes_pattern.finditer(text):
            trigger = match.group(2) or match.group(4) or ""
            if self.seed.supersedes_triggers and trigger not in self.seed.supersedes_triggers:
                continue
            title = normalize_title(match.group(1) or match.group(3) or "")
            if title:
                yield RelationType.SUPERSEDES, title, trigger, match.group(0)[:80]

    # ==================== 工具 ====================
    @staticmethod
    def _chunk_of(position: int, boundaries: List[Tuple[int, int]]) -> int:
        """字符偏移 → 切片 id，用于证据回溯到原文切片。"""
        for chunk_id, end in boundaries:
            if position < end:
                return chunk_id
        return boundaries[-1][0] if boundaries else 0


def group_chunks(documents: Sequence[Dict[str, Any]]) -> Dict[str, List[Dict[str, Any]]]:
    """把切片按 ``metadata.source`` 分组。分组顺序按首次出现，保证构建可复现。"""
    grouped: Dict[str, List[Dict[str, Any]]] = {}
    for doc in documents:
        meta = doc.get("metadata") or {}
        source = str(meta.get("source") or "").strip()
        if not source:
            continue
        grouped.setdefault(source, []).append(
            {
                "chunk_id": int(meta.get("chunk_id", 0) or 0),
                "content": doc.get("content") or "",
                "permission": meta.get("permission", "student"),
            }
        )
    return grouped
