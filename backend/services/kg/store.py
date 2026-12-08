"""图谱存储与查询：``networkx.MultiDiGraph`` + 手工 JSON 持久化。

**为什么是 MultiDiGraph**：同一对节点之间可以同时存在多类关系。实测踩过坑——
《处级领导干部选拔任用工作实施办法》既``由中共攀枝花学院委员会发布``，
又``由党委组织部负责解释``，若用 ``DiGraph``（同一对节点只保留一条边），
两条边会互相覆盖，发布机关凭空消失且不报错。多重图把关系类型放在边的 key 上，
同类关系重复抽到也不会重复加边。

**为什么自己序列化**：networkx 3.x 的 link 字段名跨小版本改过，而图谱 JSON 是要进
版本库、会被文档引用的产物，格式必须钉死。自己写反而字段语义可控。
节点 id 统一 ``"类型:标识"``，避免"教务处"（部门）与"教务处"（主题）撞键。

所有写入都过 ``validate_relation``：关系终点必须已存在且类型匹配，否则丢弃计数——
这是"幻觉引用率 = 0"在执行层的保证。
"""
import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

import networkx as nx

from backend.constants import EntityType, RelationType
from backend.services.kg.schema import normalize_title, validate_relation

logger = logging.getLogger(__name__)

_GRAPH_FORMAT_VERSION = 2  # v2：边带 key（多关系），v1 的单边格式不再兼容


def node_id(entity: EntityType, key: str) -> str:
    return f"{entity.value}:{key}"


class KnowledgeGraph:
    """政策知识图谱。

    边方向遵循 schema：``Policy -[关系]-> 目标实体``。查询时按需反查，
    不存双向边（同一事实存两条早晚会不一致）。
    """

    def __init__(self) -> None:
        self.graph = nx.MultiDiGraph()
        # 被丢弃的边按原因计数，直接进质量报告——降级要可观测
        self.dropped: Dict[str, int] = {}
        # 标题索引：normalized_title -> [policy source]，用于 BASED_ON / SUPERSEDES 解析
        self._title_index: Dict[str, List[str]] = {}

    # ==================== 写入 ====================
    def add_entity(self, entity: EntityType, key: str, name: str = "", **props: Any) -> str:
        nid = node_id(entity, key)
        if self.graph.has_node(nid):
            # 已存在则合并属性，重复抽取不产生重复节点
            self.graph.nodes[nid].update(
                {k: v for k, v in props.items() if v not in (None, "")}
            )
            return nid
        self.graph.add_node(nid, type=entity.value, key=key, name=name or key, **props)
        return nid

    def add_relation(
        self,
        relation: RelationType,
        source_id: str,
        target_id: str,
        evidence: Optional[Dict[str, Any]] = None,
    ) -> bool:
        """加一条边。类型不符 / 端点不存在 → 丢弃并计数，返回 False。"""
        if source_id not in self.graph or target_id not in self.graph:
            self._drop("endpoint_missing")
            return False
        src_type = EntityType(self.graph.nodes[source_id]["type"])
        dst_type = EntityType(self.graph.nodes[target_id]["type"])
        if not validate_relation(relation, src_type, dst_type):
            self._drop(f"type_mismatch:{relation}:{src_type}->{dst_type}")
            return False
        # key = 关系类型：同一对节点可并存多条不同关系，相同关系自然幂等
        self.graph.add_edge(
            source_id,
            target_id,
            key=relation.value,
            relation=relation.value,
            evidence=evidence or {},
        )
        return True

    def _drop(self, reason: str) -> None:
        self.dropped[reason] = self.dropped.get(reason, 0) + 1

    # ==================== 标题索引 ====================
    def index_titles(self, records: Iterable[Any]) -> None:
        """建立 normalized_title → source 列表。同名多份文件（新旧版本）都保留。"""
        self._title_index.clear()
        for record in records:
            key = normalize_title(record.title)
            if key:
                self._title_index.setdefault(key, []).append(record.source)
            # 文件名本身也作为别名：正文里可能直接引用文件名
            alt = normalize_title(str(record.source).rsplit(".", 1)[0])
            if alt and alt != key:
                self._title_index.setdefault(alt, []).append(record.source)

    def rebuild_title_index(self) -> None:
        """从已入库的 Policy 节点重建标题索引（加载 JSON 后调用）。"""
        self._title_index.clear()
        for nid, data in self.graph.nodes(data=True):
            if data.get("type") != EntityType.POLICY.value:
                continue
            key = normalize_title(str(data.get("title") or data.get("name") or ""))
            if key:
                self._title_index.setdefault(key, []).append(str(data.get("key")))

    def resolve_policy(self, title: str) -> Tuple[Optional[str], int]:
        """标题 → 唯一 Policy source。

        同名多份时取"看起来更新"的那份：先比发布日，再比切片数（更完整）。
        这样"《学籍管理办法》"不会随文件遍历顺序随机指到旧版。
        """
        candidates = self._title_index.get(normalize_title(title), [])
        if not candidates:
            return None, 0
        if len(candidates) == 1:
            return candidates[0], 1

        def sort_key(source: str):
            props = self.graph.nodes.get(node_id(EntityType.POLICY, source), {})
            return (props.get("publish_date") or "", props.get("chunk_count") or 0)

        return max(candidates, key=sort_key), len(candidates)

    # ==================== 查询 ====================
    def get_policies_by_topic(self, topic: str) -> List[Dict[str, Any]]:
        return self._policies_via(EntityType.TOPIC, topic, RelationType.BELONGS_TO)

    def get_policies_by_department(
        self, department: str, relation: RelationType = RelationType.PUBLISHED_BY
    ) -> List[Dict[str, Any]]:
        return self._policies_via(EntityType.DEPARTMENT, department, relation)

    def _policies_via(
        self, entity: EntityType, key: str, relation: RelationType
    ) -> List[Dict[str, Any]]:
        target = node_id(entity, key)
        if target not in self.graph:
            return []
        results = []
        for source_id in self.graph.predecessors(target):
            if self.graph.has_edge(source_id, target, key=relation.value):
                results.append(self._node_view(source_id))
        return sorted(results, key=lambda r: r.get("title") or "")

    def query_neighbors(
        self, entity: str, relation: Optional[RelationType] = None
    ) -> List[Dict[str, Any]]:
        """按实体名或 id 查一跳邻居。

        Args:
            entity: 规范名（如"教务处"）或节点 id；两者都支持，方便调用方少写映射。
            relation: 只看某类关系；None 表示全部。
        """
        nid = self._locate(entity)
        if not nid:
            return []
        out: List[Dict[str, Any]] = []
        for _, target, key, data in self.graph.out_edges(nid, keys=True, data=True):
            if relation and key != relation.value:
                continue
            item = self._node_view(target)
            item["relation"] = key
            item["evidence"] = data.get("evidence")
            out.append(item)
        return out

    def query_by_relation(
        self, entity: str, relation: RelationType, direction: str = "out"
    ) -> List[Dict[str, Any]]:
        """按关系反查：``direction="in"`` 用来回答"谁替代了我""谁在引用我"。"""
        nid = self._locate(entity)
        if not nid:
            return []
        edges = (
            self.graph.out_edges(nid, keys=True, data=True)
            if direction == "out"
            else self.graph.in_edges(nid, keys=True, data=True)
        )
        out = []
        for source, target, key, data in edges:
            if key != relation.value:
                continue
            other = target if direction == "out" else source
            item = self._node_view(other)
            item["relation"] = key
            item["evidence"] = data.get("evidence")
            out.append(item)
        return out

    def locate(self, entity: str) -> Optional[str]:
        """把"政策全称 / 部门名 / 主题名 / 适用对象名"解析成节点 id。

        对外公开的入口：调用方（如 Agent 工具）拿到的是用户或模型随口说的名字，
        需要先落到图上。定位不到返回 None，由调用方决定是降级还是报错。
        """
        return self._locate(entity)

    def _locate(self, entity: str) -> Optional[str]:
        if entity in self.graph:
            return entity
        for candidate in (
            node_id(EntityType.POLICY, entity),
            node_id(EntityType.DEPARTMENT, entity),
            node_id(EntityType.TOPIC, entity),
            node_id(EntityType.AUDIENCE, entity),
        ):
            if candidate in self.graph:
                return candidate
        target = normalize_title(entity)
        for nid, data in self.graph.nodes(data=True):
            if normalize_title(str(data.get("name") or "")) == target:
                return nid
        return None

    def find_superseded(self, policy: str) -> List[Dict[str, Any]]:
        """本政策替代了哪些旧文件。版本冲突消解用。"""
        return self.query_by_relation(policy, RelationType.SUPERSEDES, "out")

    def find_superseding(self, policy: str) -> List[Dict[str, Any]]:
        """本政策被哪些新文件替代。"""
        return self.query_by_relation(policy, RelationType.SUPERSEDES, "in")

    def neighbors_of(self, nid: str, depth: int = 1, max_nodes: int = 60) -> Set[str]:
        """BFS 取 n 跳邻居（无向看待）。MultiDiGraph 不能直接用 ego_graph，手写更快也更可控。"""
        if nid not in self.graph:
            return set()
        undirected = self.graph.to_undirected(as_view=True)
        seen = {nid}
        frontier = {nid}
        for _ in range(max(depth, 0)):
            nxt: Set[str] = set()
            for node in frontier:
                for neighbor in undirected.neighbors(node):
                    if neighbor not in seen and len(seen) < max_nodes:
                        seen.add(neighbor)
                        nxt.add(neighbor)
            frontier = nxt
            if not frontier:
                break
        return seen

    def graph_view(self, entity: str, depth: int = 1, max_nodes: int = 60) -> Dict[str, Any]:
        """给管理端/前端画图的子图导出：以某实体为中心的 ego 图。"""
        nid = self._locate(entity)
        if not nid:
            return {"nodes": [], "edges": []}
        keep = self.neighbors_of(nid, depth=depth, max_nodes=max_nodes)
        return {
            "nodes": [self._node_view(n) for n in keep],
            "edges": [
                {
                    "source": source,
                    "target": target,
                    "relation": key,
                    "evidence": data.get("evidence"),
                }
                for source, target, key, data in self.graph.edges(keys=True, data=True)
                if source in keep and target in keep
            ],
        }

    def _node_view(self, nid: str) -> Dict[str, Any]:
        data = dict(self.graph.nodes.get(nid, {}))
        return {
            "id": nid,
            "type": data.get("type"),
            "name": data.get("name"),
            "title": data.get("title") or data.get("name"),
            "source": data.get("key") if data.get("type") == EntityType.POLICY.value else None,
            "publish_date": data.get("publish_date"),
            "doc_no": data.get("doc_no"),
            "chunk_count": data.get("chunk_count"),
        }

    # ==================== 统计 ====================
    def stats(self) -> Dict[str, Any]:
        type_counts: Dict[str, int] = {}
        for _, data in self.graph.nodes(data=True):
            key = str(data.get("type"))
            type_counts[key] = type_counts.get(key, 0) + 1
        relation_counts: Dict[str, int] = {}
        for _, _, key, _ in self.graph.edges(keys=True, data=True):
            relation_counts[str(key)] = relation_counts.get(str(key), 0) + 1
        return {
            "nodes": self.graph.number_of_nodes(),
            "edges": self.graph.number_of_edges(),
            "node_types": type_counts,
            "relation_types": relation_counts,
            "dropped": dict(self.dropped),
        }

    # ==================== 持久化 ====================
    def to_dict(self) -> Dict[str, Any]:
        return {
            "format_version": _GRAPH_FORMAT_VERSION,
            "built_at": datetime.now().isoformat(timespec="seconds"),
            "nodes": [
                {"id": nid, **dict(data)} for nid, data in self.graph.nodes(data=True)
            ],
            "edges": [
                {
                    "source": source,
                    "target": target,
                    "relation": key,
                    "evidence": data.get("evidence") or {},
                }
                for source, target, key, data in self.graph.edges(keys=True, data=True)
            ],
        }

    @classmethod
    def from_dict(cls, payload: Dict[str, Any]) -> "KnowledgeGraph":
        kg = cls()
        for node in payload.get("nodes") or []:
            nid = node.get("id")
            if not nid:
                continue
            attrs = {k: v for k, v in node.items() if k != "id"}
            kg.graph.add_node(nid, **attrs)
        for edge in payload.get("edges") or []:
            source, target = edge.get("source"), edge.get("target")
            relation = edge.get("relation")
            if not source or not target or not relation:
                continue
            if source not in kg.graph or target not in kg.graph:
                kg._drop("load_endpoint_missing")
                continue
            kg.graph.add_edge(
                source,
                target,
                key=str(relation),
                relation=str(relation),
                evidence=edge.get("evidence") or {},
            )
        kg.rebuild_title_index()
        return kg

    def save(self, path: Optional[str] = None) -> str:
        from backend.config import KG_GRAPH_PATH

        target = Path(path or KG_GRAPH_PATH)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            json.dumps(self.to_dict(), ensure_ascii=False, indent=1), encoding="utf-8"
        )
        return str(target)

    @classmethod
    def load(cls, path: Optional[str] = None) -> Optional["KnowledgeGraph"]:
        """加载图谱；文件不存在或格式过期返回 None（调用方据此决定是否走图谱增强）。"""
        from backend.config import KG_GRAPH_PATH

        target = Path(path or KG_GRAPH_PATH)
        if not target.exists():
            return None
        try:
            payload = json.loads(target.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as exc:
            logger.error("[KG] 图谱加载失败：%s", exc)
            return None
        if int(payload.get("format_version", 0) or 0) != _GRAPH_FORMAT_VERSION:
            logger.error(
                "[KG] 图谱格式版本不匹配（文件 %s，期望 %s），请重新运行 "
                "python -m backend.services.kg.build",
                payload.get("format_version"),
                _GRAPH_FORMAT_VERSION,
            )
            return None
        return cls.from_dict(payload)
