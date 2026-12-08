"""图谱构建入口：两趟抽取 → 入库 → 质量报告。

跑法::

    python -m backend.services.kg.build            # 读现有切片，重建图谱
    python -m backend.services.kg.build --dry-run  # 只打报告不写盘

只读 ``backend/knowledge/vectors/docs.pkl``（与检索用的是同一份数据），
不重新解析原始 doc/docx/pdf——保证图谱里的 ``source`` 与切片 metadata 完全一致，
否则图谱回指不到原文，证据链就断了。
"""
import argparse
import collections
import json
import math
import pickle
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from backend.config import KG_GRAPH_PATH, KG_REPORT_PATH, VECTOR_DIR
from backend.constants import EntityType, RelationType
from backend.services.kg.extractor import Edge, PolicyExtractor, PolicyRecord, group_chunks
from backend.services.kg.schema import KGSeed, load_kg_seed, normalize_text, normalize_title
from backend.services.kg.store import KnowledgeGraph, node_id

# 关系 → 终点实体类型。终点节点首次出现时按这张表创建。
_TARGET_ENTITY: Dict[RelationType, EntityType] = {
    RelationType.PUBLISHED_BY: EntityType.DEPARTMENT,
    RelationType.RESPONSIBLE_BY: EntityType.DEPARTMENT,
    RelationType.BELONGS_TO: EntityType.TOPIC,
    RelationType.APPLIES_TO: EntityType.AUDIENCE,
    RelationType.PUBLISHED_ON: EntityType.DATE,
    RelationType.HAS_CLAUSE: EntityType.CLAUSE,
}


def compute_keyword_idf(
    grouped: Dict[str, List[Dict[str, Any]]], seed: KGSeed
) -> Dict[str, float]:
    """主题关键词的逆文档频率。

    不这么做的后果是实测过的：``教学`` 类关键词有 23 个、``奖助`` 只有 6 个，
    等权打分下 52/127 份文件被归到"教学"，因为词表本身更长——类别分布成了
    "关键词表长度排行榜"。按 idf 加权后，每个关键词的权重由它在语料里有多常见
    决定，词表长度不再是隐含偏置。

    平滑写法 ``log((N+1)/(df+1)) + 1`` 保证权重恒正：某关键词在全语料出现也不为 0。
    """
    total = max(len(grouped), 1)
    doc_freq: Dict[str, int] = collections.Counter()
    all_keywords = {kw for _, keywords in seed.topics for kw in keywords}
    for chunks in grouped.values():
        text = normalize_text("\n".join(str(c.get("content") or "") for c in chunks))
        for keyword in all_keywords:
            if keyword in text:
                doc_freq[keyword] += 1
    return {
        keyword: round(math.log((total + 1) / (doc_freq[keyword] + 1)) + 1, 4)
        for keyword in all_keywords
    }


def build_graph(
    documents: Sequence[Dict[str, Any]],
    seed: Optional[KGSeed] = None,
) -> Tuple[KnowledgeGraph, Dict[str, Any]]:
    """从切片构建图谱。

    Args:
        documents: 切片列表，每项 ``{"content": str, "metadata": {...}}``，
            metadata 需含 ``source`` / ``chunk_id`` / ``permission``。
        seed: 抽取规则；不传则读外置规则文件。

    Returns:
        (图谱, 质量报告)。报告含覆盖率、实体/关系计数、未解析引用明细——
        实验报告中引用的表格直接来自这里。
    """
    seed = seed or load_kg_seed()
    grouped = group_chunks(documents)
    idf = compute_keyword_idf(grouped, seed)
    extractor = PolicyExtractor(seed, keyword_idf=idf)
    kg = KnowledgeGraph()

    records: List[PolicyRecord] = []
    unresolved: List[Dict[str, Any]] = []
    clause_total = 0

    # ---------- 第一趟：Policy 节点 + 单文档内可确定的边 ----------
    for source, chunks in grouped.items():
        permission = chunks[0].get("permission", "student") if chunks else "student"
        record, edges = extractor.extract_policy(source, chunks, permission=permission)
        records.append(record)
        kg.add_entity(
            EntityType.POLICY,
            record.source,
            name=record.title,
            **{k: v for k, v in record.props().items() if k != "title"},
        )
        for edge in edges:
            if edge.relation is RelationType.HAS_CLAUSE:
                clause_total += 1
            _materialize(kg, edge, clause_seq=clause_total)

    # ---------- 第二趟：跨文档引用 ----------
    kg.index_titles(records)
    for source, chunks in grouped.items():
        edges, misses = extractor.extract_references(
            source, chunks, resolve=kg.resolve_policy
        )
        for edge in edges:
            target = node_id(EntityType.POLICY, edge.target_key)
            kg.add_relation(edge.relation, node_id(EntityType.POLICY, source), target, edge.evidence)
        unresolved.extend(misses)

    report = _build_report(kg, records, unresolved, seed, len(grouped))
    return kg, report


def _materialize(kg: KnowledgeGraph, edge: Edge, *, clause_seq: int) -> None:
    """把一条 Edge 落成图谱：先确保终点节点存在，再加边。"""
    target_entity = _TARGET_ENTITY.get(edge.relation)
    if target_entity is None:
        return
    if target_entity is EntityType.CLAUSE:
        key = f"{edge.source_key}#{clause_seq}"
        kg.add_entity(EntityType.CLAUSE, key, name=edge.target_name, content=edge.target_name)
    else:
        key = edge.target_name
        kg.add_entity(target_entity, key, name=key)
    kg.add_relation(
        edge.relation,
        node_id(EntityType.POLICY, edge.source_key),
        node_id(target_entity, key),
        edge.evidence,
    )


def _build_report(
    kg: KnowledgeGraph,
    records: List[PolicyRecord],
    unresolved: List[Dict[str, Any]],
    seed: KGSeed,
    source_total: int,
) -> Dict[str, Any]:
    stats = kg.stats()
    policy_sources = {
        str(data.get("key"))
        for _, data in kg.graph.nodes(data=True)
        if data.get("type") == EntityType.POLICY.value
    }
    coverage = len(policy_sources) / source_total if source_total else 0.0

    # 同名标题（新旧版本/重复入库）单独统计：它们既是"版本冲突"的真实素材，
    # 也是引用解析歧义的来源，必须显式可见而不是悄悄挑一份。
    title_map: Dict[str, List[str]] = collections.defaultdict(list)
    for record in records:
        title_map[normalize_title(record.title)].append(record.source)
    collisions = {
        title: sources for title, sources in title_map.items() if len(sources) > 1
    }

    ref_total = stats["relation_types"].get(RelationType.BASED_ON.value, 0) + stats[
        "relation_types"
    ].get(RelationType.SUPERSEDES.value, 0) + len(unresolved)
    external_rate = len(unresolved) / ref_total if ref_total else 0.0
    dangling = sum(stats.get("dropped", {}).values())

    topic_dist = collections.Counter(r.topic for r in records if r.topic)
    dept_dist: Dict[str, int] = collections.Counter()
    for _, target, key, data in kg.graph.edges(keys=True, data=True):
        if key in (
            RelationType.PUBLISHED_BY.value,
            RelationType.RESPONSIBLE_BY.value,
        ):
            dept_dist[kg.graph.nodes[target].get("name", "")] += 1

    no_doc_no = [r.source for r in records if not r.doc_no]
    no_date = [r.source for r in records if not r.publish_date]
    no_topic = [r.source for r in records if not r.topic]

    return {
        "seed": seed.describe(),
        "sources": source_total,
        "policy_nodes": len(policy_sources),
        "policy_coverage": round(coverage, 4),
        "stats": stats,
        "reference": {
            "total": ref_total,
            "in_corpus": ref_total - len(unresolved),
            "external": len(unresolved),
            "external_rate": round(external_rate, 4),
            "external_samples": unresolved[:20],
            "note": "未解析的引用终点多为国家/省级上位法（如《中国共产党章程》），"
            "语料库内无对应文件，属正常外部引用；仅终点存在于语料库时才建边。",
        },
        "completeness": {
            "with_doc_no": source_total - len(no_doc_no),
            "with_publish_date": source_total - len(no_date),
            "with_topic": source_total - len(no_topic),
            "without_doc_no": no_doc_no[:10],
            "without_publish_date": no_date[:10],
            "without_topic": no_topic[:10],
        },
        "topic_distribution": dict(topic_dist),
        "department_distribution": dict(dept_dist),
        "title_collisions": collisions,
        "quality_gates": _check_gates(coverage, external_rate, dangling, seed),
    }


def _check_gates(
    coverage: float, external_rate: float, dangling: int, seed: KGSeed
) -> List[Dict[str, Any]]:
    """质量门自检。精度类指标要人工抽检，这里只自动校验可自动判定的项。

    口径说明：

    - **悬空边数**：关系终点不在图谱里或类型不符的边数，必须为 0。
      这是"幻觉引用率 = 0"的可自动验证形式。
    - **外部引用率**：引用终点不在语料库内的比例。高是正常的——校内文件大量
      引用国家/省级上位法，语料库里没有这些文件；它反而证明抽取器没瞎猜。
      只有接近 1.0 才说明标题解析整体失效。
    """
    q = seed.quality or {}
    coverage_target = float(q.get("policy_coverage_target", 1.0))
    dangling_max = int(q.get("dangling_edge_max", 0))
    external_max = float(q.get("external_reference_max_rate", 0.95))
    return [
        {
            "item": "Policy 节点覆盖率",
            "value": round(coverage, 4),
            "target": f"= {coverage_target}",
            "pass": coverage >= coverage_target,
        },
        {
            "item": "悬空边数（终点不存在/类型不符）",
            "value": dangling,
            "target": f"= {dangling_max}",
            "pass": dangling <= dangling_max,
        },
        {
            "item": "外部引用率（终点不在语料库）",
            "value": round(external_rate, 4),
            "target": f"<= {external_max}",
            "pass": external_rate <= external_max,
        },
        {
            "item": "实体/关系精度",
            "value": "需人工抽检 20 份",
            "target": f">= {q.get('entity_precision_target', 0.85)} / "
            f"{q.get('relation_precision_target', 0.75)}",
            "pass": None,
        },
    ]


def load_documents(path: Optional[str] = None) -> List[Dict[str, Any]]:
    """读切片。与向量库同一份 pkl，保证 source 对齐。"""
    target = Path(path or (VECTOR_DIR / "docs.pkl"))
    if not target.exists():
        raise FileNotFoundError(f"切片文件不存在：{target}")
    with open(target, "rb") as handle:
        return pickle.load(handle)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="构建攀枝花学院政策知识图谱")
    parser.add_argument("--docs", default=None, help="切片 pkl 路径")
    parser.add_argument("--graph-out", default=KG_GRAPH_PATH, help="图谱 JSON 输出路径")
    parser.add_argument("--report-out", default=KG_REPORT_PATH, help="质量报告输出路径")
    parser.add_argument("--dry-run", action="store_true", help="只打印摘要，不写盘")
    args = parser.parse_args(argv)

    documents = load_documents(args.docs)
    kg, report = build_graph(documents)

    summary = {
        "sources": report["sources"],
        "policy_coverage": report["policy_coverage"],
        "nodes": report["stats"]["nodes"],
        "edges": report["stats"]["edges"],
        "relation_types": report["stats"]["relation_types"],
        "external_reference_rate": report["reference"]["external_rate"],
        "dropped": report["stats"]["dropped"],
        "degraded": report["seed"]["degraded"],
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))

    if not args.dry_run:
        graph_path = kg.save(args.graph_out)
        Path(args.report_out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.report_out).write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(f"图谱写入 {graph_path}")
        print(f"报告写入 {args.report_out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
