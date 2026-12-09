"""图谱检索：把关系型问题变成「该看哪几个文件」的确定性答案。

为什么需要这一层
----------------
向量检索按"文本像不像"排序，回答"学生处发布了哪些文件"这类问题时，它会去找
提到"学生处"的段落——但那多半是某份文件里"由学生处负责"的一句话，而不是
学生处发布的那批文件本身。关系型问题的答案在**图的边上**，不在文本相似度里。

职责边界
--------
本模块只做三件事：把问题链接到图谱实体、按关系遍历、把命中的政策展开成可喂给
模型的上下文片段。它不生成答案，也不改向量库——融合在 ``fuse()`` 里以 RRF
形式完成，权重全部来自 ``kg_seed.json`` 的 ``retrieval`` 段。

可解释性
--------
每个命中都带 ``path``（政策 → 部门 这样的路径）和 ``relation``。这些信息会写进
trace 的 ``graph_hits``，管理端能看到"这个文件是因为哪条边被召回的"，
也能据此解释图谱到底起了什么作用。
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

import jieba

from backend.config import MAX_PER_SOURCE
from backend.constants import RELATION_LABELS, EntityType, RelationType
from backend.services.kg.schema import KGSeed, load_kg_seed, normalize_text, normalize_title
from backend.services.kg.store import KnowledgeGraph, node_id

logger = logging.getLogger(__name__)

# 通用虚词，与业务无关：切词后这些词在几乎每句话里都出现，用它们算重合度
# 只会让所有片段得分相同。业务词表一律放 kg_seed.json。
_QUERY_STOPWORDS = frozenset(
    "的 了 是 在 和 与 及 或 有 无 为 对 从 到 由 被 把 就 都 也 还 又 而 但 如果 "
    "哪些 哪个 什么 怎么 怎样 如何 是否 可以 需要 应该 这个 那个 这些 那些 我们 "
    "请问 一下 老师 同学 学院 学校".split()
)

# 落款类关系（谁发布/谁解释/何时发布）的答案通常在文末，正文关键词重合度
# 反而低。这类关系在按关键词挑片段失败时优先取文末片段。
_TAIL_PREFERRED_RELATIONS = frozenset(
    {RelationType.PUBLISHED_BY.value, RelationType.RESPONSIBLE_BY.value,
     RelationType.PUBLISHED_ON.value}
)


@dataclass(frozen=True)
class PolicyLink:
    """问题中识别出的政策引用。"""

    source: str
    title: str
    matched: str  # 问题里实际出现的写法（可能是简称）


@dataclass
class RelationIntent:
    """问题问的是哪一类关系。"""

    intent_id: str
    relation: RelationType
    direction: str  # out：从政策出发；in：从部门/主题反查政策
    weight: float


@dataclass
class LinkedQuery:
    """一次实体链接的全部结果。"""

    policies: Tuple[PolicyLink, ...] = ()
    departments: Tuple[str, ...] = ()
    topics: Tuple[str, ...] = ()
    audiences: Tuple[str, ...] = ()
    relations: Tuple[RelationIntent, ...] = ()

    @property
    def empty(self) -> bool:
        return not (self.policies or self.departments or self.topics or self.relations)


@dataclass
class GraphHit:
    """一条图谱召回：某份政策因为某条关系被选中。"""

    source: str
    title: str
    relation: str
    score: float
    path: Tuple[str, ...] = ()
    evidence: Dict[str, Any] = field(default_factory=dict)

    def to_meta(self) -> Dict[str, Any]:
        """trace 落库用的精简形式（不带正文，避免把库撑大）。"""
        return {
            "source": self.source,
            "title": self.title,
            "relation": self.relation,
            "score": round(self.score, 4),
            "path": list(self.path),
        }


@dataclass
class GraphQueryResult:
    """一次结构化图查询的结果。

    ``relation_fallback`` 为 True 表示请求的指定关系在图上没有边，已退回全部关系：
    这时 ``facts`` 里每条记录带的仍是被命中的**真实**关系，不能把"负责解释"
    说成"发布"——那正是幻觉的来源。
    """

    anchor: str = ""
    hits: List["GraphHit"] = field(default_factory=list)
    facts: List[Dict[str, Any]] = field(default_factory=list)
    relation_fallback: bool = False

    def to_meta(self) -> Dict[str, Any]:
        return {
            "anchor": self.anchor,
            "sources": len(self.hits),
            "facts": len(self.facts),
            "relation_fallback": self.relation_fallback,
            "hits": [h.to_meta() for h in self.hits],
        }


class GraphRetriever:
    """基于知识图谱的关系型检索。

    Args:
        kg: 已加载的图谱。
        seed: 规则（关系问法、权重、上限）。
        documents: 切片列表，须与向量库同一份对象——融合阶段靠对象身份去重，
            重新 pickle 出来的副本会让同一片段被算两次。
    """

    def __init__(
        self,
        kg: Optional[KnowledgeGraph],
        seed: Optional[KGSeed] = None,
        documents: Optional[Sequence[Dict[str, Any]]] = None,
    ) -> None:
        self.kg = kg
        self.seed = seed or load_kg_seed()
        self._chunks: Dict[str, List[Dict[str, Any]]] = {}
        self._policy_aliases: List[Tuple[str, str, str]] = []  # (alias, title, source)
        if documents:
            self._index_documents(documents)
        if kg is not None:
            self._index_policies()

    # ==================== 索引 ====================
    def _index_documents(self, documents: Sequence[Dict[str, Any]]) -> None:
        for doc in documents:
            source = str((doc.get("metadata") or {}).get("source") or "")
            if source:
                self._chunks.setdefault(source, []).append(doc)
        for source, chunks in self._chunks.items():
            chunks.sort(key=lambda d: int((d.get("metadata") or {}).get("chunk_id") or 0))

    def _index_policies(self) -> None:
        """建标题别名表。

        别名去掉机构名前缀："攀枝花学院学籍管理办法" → "学籍管理办法"。
        学生提问时几乎不会说全称，只按全称匹配等于放弃一半问题。
        """
        prefix = normalize_text(str(getattr(self.seed, "issuer_fallback", "") or ""))
        aliases: List[Tuple[str, str, str]] = []
        if self.kg is None:
            self._policy_aliases = []
            return
        for _, data in self.kg.graph.nodes(data=True):
            if data.get("type") != EntityType.POLICY.value:
                continue
            source = str(data.get("key") or "")
            title = str(data.get("name") or "")
            if not source or not title:
                continue
            norm_title = normalize_text(title)
            aliases.append((norm_title, title, source))
            if prefix and norm_title.startswith(prefix):
                short = norm_title[len(prefix):]
                if short and short != norm_title:
                    aliases.append((short, title, source))
        # 长别名优先，避免"学籍管理办法"抢走"国际学生学籍管理办法"
        aliases.sort(key=lambda item: len(item[0]), reverse=True)
        self._policy_aliases = aliases

    # ==================== 实体链接 ====================
    def link(self, question: str) -> LinkedQuery:
        q = normalize_text(question)
        if not q:
            return LinkedQuery()

        policies, spans = self._link_policies(q)
        # 政策标题里常含机构名与主题词（"攀枝花学院学籍管理办法"含"攀枝花学院""学籍"）。
        # 若直接在原句上链接部门/主题，会把标题内部成分当成独立锚点，
        # 于是"《X》是哪个部门发布的"被判成"攀枝花学院发布了哪些文件"，
        # 召回整校文件。先把标题占位掩掉，再链接其他实体。
        masked = self._mask(q, spans)
        departments = self._link_departments(masked)
        topics = self._link_topics(masked)
        audiences = self._link_audiences(masked)
        relations = self._link_relations(q)
        return LinkedQuery(
            policies=policies,
            departments=departments,
            topics=topics,
            audiences=audiences,
            relations=relations,
        )

    @staticmethod
    def _mask(text: str, spans: Iterable[Tuple[int, int]]) -> str:
        chars = list(text)
        for start, end in spans:
            for i in range(max(0, start), min(len(chars), end)):
                chars[i] = "＿"
        return "".join(chars)

    def _link_policies(self, q: str) -> Tuple[Tuple[PolicyLink, ...], List[Tuple[int, int]]]:
        """最长匹配优先，且已占用的字不再参与后续匹配。"""
        min_len = self.seed.retrieval_min_title_len
        consumed = [False] * len(q)
        matched: List[Tuple[str, str, str, int, int]] = []
        for alias, title, source in self._policy_aliases:  # 已按长度倒序
            if len(alias) < min_len:
                continue
            start = q.find(alias)
            while start >= 0:
                end = start + len(alias)
                if not any(consumed[start:end]):
                    for i in range(start, end):
                        consumed[i] = True
                    matched.append((alias, title, source, start, end))
                start = q.find(alias, start + 1)

        # 同一标题可能有新旧两版，交给 resolve 取较新那份，避免随机命中旧版
        out: Dict[str, PolicyLink] = {}
        spans: List[Tuple[int, int]] = []
        for alias, title, source, start, end in matched:
            resolved, _ = self.kg.resolve_policy(title) if self.kg else (None, 0)
            target = resolved or source
            out.setdefault(target, PolicyLink(source=target, title=title, matched=alias))
            spans.append((start, end))
        return tuple(out.values()), spans

    def _link_departments(self, q: str) -> Tuple[str, ...]:
        found: List[str] = []
        for alias in sorted(self.seed.dept_aliases, key=len, reverse=True):
            if alias and alias in q and self.seed.dept_aliases[alias] not in found:
                found.append(self.seed.dept_aliases[alias])
        return tuple(found)

    def _link_topics(self, q: str) -> Tuple[str, ...]:
        found: List[str] = []
        for name, keywords in self.seed.topics:
            if any(kw and kw in q for kw in keywords):
                found.append(name)
        return tuple(found)

    def _link_audiences(self, q: str) -> Tuple[str, ...]:
        found: List[str] = []
        for name, patterns, exclude in self.seed.audience_patterns:
            for pattern in patterns:
                pos = q.find(pattern) if pattern else -1
                if pos < 0:
                    continue
                if any(ex and ex in q[max(0, pos - len(ex)): pos] for ex in exclude):
                    continue
                found.append(name)
                break
        return tuple(found)

    def _link_relations(self, q: str) -> Tuple[RelationIntent, ...]:
        found: List[RelationIntent] = []
        for intent_id, relation, direction, weight, patterns in self.seed.relation_intents:
            if any(p.pattern and p.search(q) for p in patterns):
                found.append(
                    RelationIntent(
                        intent_id=intent_id,
                        relation=RelationType(relation),
                        direction=direction,
                        weight=weight,
                    )
                )
        return tuple(found)

    # ==================== 图遍历 ====================
    def retrieve(
        self, question: str, role: str = "student", limit: Optional[int] = None
    ) -> List[GraphHit]:
        """返回按分数降序的图谱命中。无实体可链接时返回空列表（宁缺勿滥）。"""
        if self.kg is None:
            return []
        links = self.link(question)
        if links.empty:
            return []

        hits: Dict[str, GraphHit] = {}

        def add(source: str, title: str, relation: str, score: float,
                path: Iterable[str] = (), evidence: Optional[Dict] = None) -> None:
            if not source or not self._visible(source, role):
                return
            current = hits.get(source)
            if current and current.score >= score:
                return
            hits[source] = GraphHit(
                source=source,
                title=title or source,
                relation=relation,
                score=score,
                path=tuple(path),
                evidence=evidence or {},
            )

        for intent in links.relations:
            rel = intent.relation
            # 部门反查由"问题里出现部门"决定，而不是由意图声明的 direction 决定。
            # 同一个部门问法可能命中不同的意图条目（"学生处发布"配 in，
            # "学生处负责解释的"配 out），只看 direction 会漏掉一半问法。
            # 但若问题同时点了具体文件，就不再铺开部门的全部文件——
            # 那会把上下文从"这份文件怎么规定"稀释成"这个部门管什么"。
            if (rel in (RelationType.PUBLISHED_BY, RelationType.RESPONSIBLE_BY)
                    and links.departments
                    and (intent.direction == "in" or not links.policies)):
                # "学生处发布了哪些文件"：从部门反查政策（向量检索做不了的事）
                for dept in links.departments:
                    items = self.kg.get_policies_by_department(dept, rel)
                    if not items:
                        # 校内公文实际只由"攀枝花学院/校党委"署名发文，教务处、学生处
                        # 更多出现在"负责解释"边上。这里退到 fallback 关系，但命中里
                        # 记录的 relation 仍是真实那条边——不能把"负责解释"说成"发布"。
                        alt = self.seed.relation_intent_fallback.get(intent.intent_id)
                        if alt:
                            rel_alt = RelationType(alt)
                            items = self.kg.get_policies_by_department(dept, rel_alt)
                            for item in items:
                                add(item.get("source") or "", item.get("title") or "",
                                    rel_alt.value, intent.weight * 0.95,
                                    path=(dept, item.get("title") or ""))
                            continue
                    for item in items:
                        add(item.get("source") or "", item.get("title") or "", rel.value,
                            intent.weight, path=(dept, item.get("title") or ""))

            if rel is RelationType.BELONGS_TO and intent.direction == "in":
                # "学籍方面有哪些规定"：按主题聚合
                for topic in links.topics:
                    for item in self.kg.get_policies_by_topic(topic):
                        add(item.get("source") or "", item.get("title") or "", rel.value,
                            intent.weight * 0.9, path=(topic, item.get("title") or ""))

            for pol in links.policies:
                if intent.direction == "out":
                    # 证据在锚点文件自己身上：落款、依据条款都写在它正文里，
                    # 所以锚点必须算命中，否则模型看到一堆被引文件却看不到"依据"二字
                    add(pol.source, pol.title, rel.value, intent.weight, path=(pol.title,))
                    for item in self.kg.query_by_relation(pol.source, rel, "out"):
                        if item.get("type") != EntityType.POLICY.value:
                            continue
                        add(item.get("source") or "", item.get("title") or "", rel.value,
                            intent.weight * 0.9, path=(pol.title, item.get("title") or ""),
                            evidence=item.get("evidence"))
                else:
                    for item in self.kg.query_by_relation(pol.source, rel, "in"):
                        if item.get("type") != EntityType.POLICY.value:
                            continue
                        add(item.get("source") or "", item.get("title") or "", rel.value,
                            intent.weight * 0.85, path=(item.get("title") or "", pol.title))

        # 没识别出关系问法，但问题里点了某份文件：把它作为较弱命中带上，
        # 让"《X》规定……"这类问题至少能锁定到正确的文件
        if not links.relations:
            anchor_weight = self.seed.relation_weights.get(
                RelationType.BELONGS_TO.value, 0.7
            ) * 0.7
            for pol in links.policies:
                add(pol.source, pol.title, RelationType.BELONGS_TO.value,
                    anchor_weight, path=(pol.title,))

        ordered = sorted(hits.values(), key=lambda h: (-h.score, h.source))
        # 同一政策常有 .doc/.pdf 两份，标题相同：都塞进上下文等于重复占用预算。
        # 按标题去重，保留分数最高的那份（高分那份通常是更新的）。
        deduped: List[GraphHit] = []
        seen_titles: set = set()
        for hit in ordered:
            key = normalize_title(hit.title) or hit.source
            if key in seen_titles:
                continue
            seen_titles.add(key)
            deduped.append(hit)
        return deduped[: (limit or self.seed.retrieval_max_hits)]

    # ==================== 结构化查询（供 Agent 工具调用） ====================
    def locate_node(self, entity: str) -> Optional[str]:
        """把模型给的实体名解析成图节点 id（精确 → 别名 → 包含匹配）。"""
        if self.kg is None:
            return None
        text = normalize_text(entity)
        if not text:
            return None
        nid = self.kg.locate(text)
        if nid:
            return nid
        # 模型会说简称："学籍管理办法" 而不是 "攀枝花学院学籍管理办法"。
        # 先要精确相等，其次"多出来的字最少"——反向按最长匹配会让
        # "学籍管理办法" 命中"国际学生学籍管理办法"，锚点直接跑偏。
        best: Optional[Tuple[int, int, str]] = None
        for alias, _title, source in self._policy_aliases:
            if len(alias) < self.seed.retrieval_min_title_len:
                continue
            if not (alias in text or text in alias):
                continue
            key = (0 if alias == text else 1, len(alias), node_id(EntityType.POLICY, source))
            if best is None or key < best:
                best = key
        if best:
            return best[2]
        for alias, canonical in self.seed.dept_aliases.items():
            if alias and (alias in text):
                return node_id(EntityType.DEPARTMENT, canonical)
        for name, keywords in self.seed.topics:
            if any(kw and kw in text for kw in keywords):
                return node_id(EntityType.TOPIC, name)
        return None

    def query_entity(
        self,
        entity: str,
        relation: str = "",
        role: str = "student",
        limit: Optional[int] = None,
    ) -> GraphQueryResult:
        """按「实体 + 关系」直接查图。

        与 :meth:`retrieve` 的分工：``retrieve`` 自己从自然语言里猜实体和意图，
        这里不做猜测——Agent 已经明确知道要查谁、查什么关系，猜错反而是引入错误。
        事实明细是给模型看的结构化证据（``学生处 --负责解释--> 某办法``），
        政策命中则用来取正文片段，保证引用的仍是原文。

        Args:
            entity: 政策全称/简称、部门名、业务主题或适用对象。
            relation: ``RelationType`` 的值（也接受中文标签）；留空表示所有关系。
            role: 用于权限过滤，与向量检索同一口径。
            limit: 政策命中上限。
        """
        if self.kg is None:
            return GraphQueryResult()
        nid = self.locate_node(entity)
        if not nid:
            return GraphQueryResult()

        wanted = ""
        if relation:
            try:
                wanted = RelationType(str(relation).strip()).value
            except ValueError:
                # 模型可能传中文标签（"发布"），也接受；实在认不出就当没限定
                for rel, label in RELATION_LABELS.items():
                    if str(relation).strip() in (label, rel.value):
                        wanted = rel.value
                        break

        hits: Dict[str, GraphHit] = {}
        facts: List[Dict[str, Any]] = []
        fact_seen: set = set()

        def relation_weight(rel_value: str) -> float:
            return float(self.seed.relation_weights.get(rel_value, 0.5))

        def record(other_id: str, rel_value: str, arrow: str,
                   evidence: Optional[Dict[str, Any]]) -> None:
            other = self.kg.graph.nodes[other_id] if other_id in self.kg.graph else {}
            label = RELATION_LABELS.get(RelationType(rel_value), rel_value)
            here = self.kg.graph.nodes[nid].get("name") or entity
            there = other.get("name") or ""
            fact = {
                "relation": rel_value,
                "relation_label": label,
                "from": here if arrow == "out" else there,
                "to": there if arrow == "out" else here,
                "entity_type": other.get("type") or "",
                "evidence": (evidence or {}).get("snippet", "")[:80],
            }
            # 同一份政策常有 .doc/.pdf 两个载体节点，同一条关系会被遍历两次。
            # 给模型看的事实列表里重复出现，会浪费上下文还显得混乱。
            dedupe_key = (fact["relation"], fact["from"], fact["to"])
            if dedupe_key not in fact_seen:
                fact_seen.add(dedupe_key)
                facts.append(fact)
            if other.get("type") != EntityType.POLICY.value:
                return
            source = str(other.get("key") or "")
            if not source or not self._visible(source, role):
                return
            score = relation_weight(rel_value)
            current = hits.get(source)
            if current and current.score >= score:
                return
            hits[source] = GraphHit(
                source=source,
                title=str(other.get("name") or source),
                relation=rel_value,
                score=score,
                path=(here, there) if arrow == "out" else (there, here),
                evidence=evidence or {},
            )

        # 锚点本身是政策时也算命中：问"某办法依据什么"要能引用它自己的正文
        anchor = self.kg.graph.nodes[nid]
        if anchor.get("type") == EntityType.POLICY.value:
            source = str(anchor.get("key") or "")
            if source and self._visible(source, role):
                hits[source] = GraphHit(
                    source=source,
                    title=str(anchor.get("name") or source),
                    relation=wanted or RelationType.BELONGS_TO.value,
                    score=max(relation_weight(wanted or RelationType.BELONGS_TO.value), 0.5),
                    path=(str(anchor.get("name") or source),),
                )

        def walk(rel_value: str) -> None:
            for _src, target_id, key, data in self.kg.graph.out_edges(
                nid, keys=True, data=True
            ):
                if rel_value and key != rel_value:
                    continue
                record(target_id, key, "out", data.get("evidence"))
            for src, _dst, key, data in self.kg.graph.in_edges(
                nid, keys=True, data=True
            ):
                if rel_value and key != rel_value:
                    continue
                record(src, key, "in", data.get("evidence"))

        walk(wanted)
        # 指定关系一条边都没有时，退回全部关系再走一遍：校内公文的"发布"几乎都
        # 署在"攀枝花学院/校党委"名下，教务处、学生处更多出现在"负责解释"边上。
        # 直接返回空会让模型以为"查无此事"，比给每条事实标明真实关系更糟。
        fallback = False
        if wanted and not facts:
            walk("")
            fallback = bool(facts)

        ordered = sorted(hits.values(), key=lambda h: (-h.score, h.source))
        # 同一政策常有 .doc/.pdf 两份，标题相同：都给出去等于重复占上下文
        seen_titles: set = set()
        deduped: List[GraphHit] = []
        for hit in ordered:
            key = normalize_title(hit.title) or hit.source
            if key in seen_titles:
                continue
            seen_titles.add(key)
            deduped.append(hit)
        return GraphQueryResult(
            anchor=str(self.kg.graph.nodes[nid].get("name") or entity),
            hits=deduped[: (limit or self.seed.retrieval_max_hits)],
            facts=facts[:24],
            relation_fallback=fallback,
        )

    # ==================== 片段展开 ====================
    def _visible(self, source: str, role: str) -> bool:
        """权限过滤：与向量检索保持同一口径，否则图谱会成为越权后门。"""
        chunks = self._chunks.get(source) or []
        if not chunks:
            return False
        if role in ("teacher", "admin", "super_admin"):
            return True
        return any(
            (c.get("metadata") or {}).get("permission", "student") in ("student", "public")
            for c in chunks
        )

    def _chunks_for(
        self, hit: GraphHit, question: str, role: str, limit: Optional[int] = None
    ) -> List[Dict[str, Any]]:
        """从命中的政策里挑最相关的片段。

        图谱只负责"选文件"，片段仍要挑：把整份文件塞进上下文会挤掉其他证据。
        挑法是与问题做词重合度打分，落款类关系退化为取文末。
        """
        chunks = [
            c for c in (self._chunks.get(hit.source) or [])
            if role in ("teacher", "admin", "super_admin")
            or (c.get("metadata") or {}).get("permission", "student") in ("student", "public")
        ]
        if not chunks:
            return []
        limit = limit or self.seed.retrieval_max_chunks
        tokens = [t for t in jieba.lcut(question) if len(t) > 1 and t not in _QUERY_STOPWORDS]
        if not tokens:
            return chunks[:limit]

        scored = []
        for chunk in chunks:
            text = str(chunk.get("content") or "")
            overlap = sum(1 for token in tokens if token in text)
            scored.append((overlap, chunk))
        if all(overlap == 0 for overlap, _ in scored) and hit.relation in _TAIL_PREFERRED_RELATIONS:
            # 问"谁发布/谁解释"时关键词往往不在落款段，直接取文末
            return chunks[-limit:]
        scored.sort(key=lambda pair: -pair[0])
        picked = [chunk for overlap, chunk in scored[:limit] if overlap > 0]
        return picked or chunks[:limit]

    # ==================== 融合 ====================
    def evidence_chunks(
        self, hits: Sequence[GraphHit], question: str, role: str = "student"
    ) -> List[Dict[str, Any]]:
        """把图谱命中展开成可喂给模型的正文片段（带权限过滤、按来源限流）。"""
        out: List[Dict[str, Any]] = []
        for hit in hits:
            for chunk in self._chunks_for(hit, question, role):
                out.append(chunk)
        return out

    def fuse(
        self,
        question: str,
        vector_results: List[Tuple[Dict[str, Any], float]],
        k: int,
        role: str = "student",
        *,
        vector_weight: Optional[float] = None,
        graph_weight: Optional[float] = None,
        rrf_k: Optional[float] = None,
    ) -> Tuple[List[Tuple[Dict[str, Any], float]], Dict[str, Any]]:
        """把图谱命中与向量结果做加权 RRF 融合。

        Args:
            vector_weight / graph_weight / rrf_k: 仅用于权重网格实验的覆盖参数。
                传 ``None`` 表示沿用 ``kg_seed.json`` 的 ``retrieval.fusion`` 配置——
                线上链路一律不传，避免实验参数渗进业务代码。

        Returns:
            (融合后的结果, 观测信息)。观测信息里 ``graph_hits`` 会写进 trace，
            用来回答"这条召回来自图谱还是向量"。
        """
        hits = self.retrieve(question, role=role)
        if not hits:
            return vector_results, {"graph_hits": [], "graph_sources": 0}

        graph_pairs: List[Tuple[Dict[str, Any], GraphHit]] = []
        for hit in hits:
            for chunk in self._chunks_for(hit, question, role):
                graph_pairs.append((chunk, hit))

        meta: Dict[str, Any] = {
            "graph_hits": [h.to_meta() for h in hits],
            "graph_sources": len({h.source for h in hits}),
            "graph_chunk_hits": len(graph_pairs),
        }
        if not graph_pairs:
            return vector_results, meta

        weights = self.seed.fusion_weights or {}
        vector_w = float(weights.get("vector_weight", 2.0)) if vector_weight is None else float(vector_weight)
        graph_w = float(weights.get("graph_weight", 1.0)) if graph_weight is None else float(graph_weight)
        rrf_k = float(weights.get("rrf_k", 60.0)) if rrf_k is None else float(rrf_k)
        if not rrf_k:
            rrf_k = 60.0

        scores: Dict[int, float] = {}
        doc_map: Dict[int, Dict[str, Any]] = {}
        from_graph: set = set()
        for rank, (doc, _score) in enumerate(vector_results):
            key = id(doc)
            scores[key] = scores.get(key, 0.0) + vector_w / (rank + rrf_k)
            doc_map[key] = doc
        for rank, (doc, _hit) in enumerate(graph_pairs):
            key = id(doc)
            scores[key] = scores.get(key, 0.0) + graph_w / (rank + rrf_k)
            doc_map[key] = doc
            from_graph.add(key)

        # 同分时图谱优先：图上选出的片段是"这份文件确实和问题有关"的确定证据，
        # 向量同分只代表"文字相似"，证据强度不一样。
        ordered = sorted(
            scores.items(), key=lambda item: (-item[1], 0 if item[0] in from_graph else 1)
        )
        results: List[Tuple[Dict[str, Any], float]] = []
        per_source: Dict[str, int] = {}
        for key, score in ordered:
            doc = doc_map[key]
            source = str((doc.get("metadata") or {}).get("source") or "")
            if per_source.get(source, 0) >= MAX_PER_SOURCE:
                continue
            per_source[source] = per_source.get(source, 0) + 1
            results.append((doc, score))
            if len(results) >= k:
                break
        return results, meta


# ==================== 惰性单例 ====================
_retriever: Optional[GraphRetriever] = None


def get_graph_retriever() -> GraphRetriever:
    """按需构造：图谱文件缺失时返回空检索器，不影响纯向量链路。"""
    global _retriever
    if _retriever is None:
        from backend.services.kg import get_kg_store
        from backend.services.vector_store import vector_store

        kg = get_kg_store()
        if kg is None:
            logger.warning("图谱未构建，图谱检索降级为空（纯向量检索）")
        _retriever = GraphRetriever(kg, documents=vector_store.documents)
    return _retriever


def reset_graph_retriever() -> None:
    """测试用：丢弃单例，下次重新加载。"""
    global _retriever
    _retriever = None
