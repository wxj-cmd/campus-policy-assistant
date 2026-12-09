"""图谱检索与融合测试。

钉死的是"图谱到底在什么条件下才该出手"这件事：

1. 政策标题里的机构名不能被当成部门锚点（否则问"某办法谁发布"会召回整校文件）；
2. 部门反查由"问题里出现部门"决定，而不是由意图声明的方向决定；
3. 指定关系查不到边时退回全部关系，但每条事实必须带**真实**关系名；
4. 图谱没有命中时必须原样返回向量结果（增量增强，不是替换）；
5. 权限口径与向量检索一致，否则图谱会成为越权后门。

全部用构造数据，不读 docs.pkl / kg.json——测试不该依赖本机是否跑过索引。
"""
import pytest

from backend.constants import (
    SINGLE_TURN_CHANNELS,
    AnomalyTag,
    EntityType,
    RelationType,
    RouteChannel,
)
from backend.services.intent.out_of_scope import OutOfScopeDetector
from backend.services.kg import schema as kg_schema
from backend.services.kg.retriever import GraphRetriever
from backend.services.kg.schema import load_kg_seed
from backend.services.kg.store import KnowledgeGraph, node_id
from backend.services.tracing import AnomalyDetector, TraceBuilder

XJ = "1.攀枝花学院学籍管理办法.pdf"
GJ = "50.攀枝花学院国际学生学籍管理办法.pdf"
KS = "10.攀枝花学院课程考核管理办法.pdf"
TS = "4.通识选修课程管理办法.pdf"
JL = "29、攀枝花学院学生奖励表彰办法.pdf"
SECRET = "内部审计工作规定.pdf"


@pytest.fixture(scope="module")
def seed():
    kg_schema.clear_seed_cache()
    loaded = load_kg_seed(force_reload=True)
    assert not loaded.degraded, loaded.errors
    return loaded


def _doc(source, text, permission="student", chunk_id=0):
    return {
        "content": text,
        "metadata": {"source": source, "chunk_id": chunk_id, "permission": permission},
    }


def _build_kg():
    """两份同名不同版 + 一份国际学生版本 + 部门与引用边。"""
    kg = KnowledgeGraph()
    policies = [
        (XJ, "攀枝花学院学籍管理办法", "攀学院〔2021〕71号", "2021-12-21"),
        (GJ, "攀枝花学院国际学生学籍管理办法", "", "2021-11-24"),
        (KS, "攀枝花学院课程考核管理办法", "", "2020-07-01"),
        (TS, "通识选修课程管理办法", "", "2022-03-01"),
        (JL, "攀枝花学院学生奖励表彰办法", "", "2021-12-07"),
        (SECRET, "内部审计工作规定", "", "2023-01-01"),
    ]
    for source, title, doc_no, date in policies:
        kg.add_entity(
            EntityType.POLICY, source, name=title, title=title,
            doc_no=doc_no, publish_date=date,
        )
    kg.add_entity(EntityType.DEPARTMENT, "教务处")
    kg.add_entity(EntityType.DEPARTMENT, "学生处")
    kg.add_entity(EntityType.TOPIC, "学籍")
    kg.add_entity(EntityType.AUDIENCE, "本专科学生")

    def rel(relation, source, target, snippet=""):
        kg.add_relation(
            relation,
            node_id(EntityType.POLICY, source),
            node_id(EntityType.DEPARTMENT, target),
            {"snippet": snippet},
        )

    # 校内公文的"发布"统一署名到校党委/学校，教务处、学生处出现在"负责解释"上
    rel(RelationType.RESPONSIBLE_BY, XJ, "教务处", "学校授权教务处负责解释")
    rel(RelationType.RESPONSIBLE_BY, TS, "教务处", "本办法由教务处负责解释")
    # 学生处没有"发布"边，只有"负责解释"边：用于验证关系回退
    rel(RelationType.RESPONSIBLE_BY, JL, "学生处", "本办法由学生工作部（处）负责解释")
    rel(RelationType.RESPONSIBLE_BY, SECRET, "学生处", "本办法由学生处负责解释")

    kg.add_relation(
        RelationType.BELONGS_TO,
        node_id(EntityType.POLICY, XJ),
        node_id(EntityType.TOPIC, "学籍"),
        {"score": 41.7},
    )
    kg.add_relation(
        RelationType.APPLIES_TO,
        node_id(EntityType.POLICY, XJ),
        node_id(EntityType.AUDIENCE, "本专科学生"),
        {"snippet": "本办法适用于我校本专科学生"},
    )
    # 依据链：通识选修 → 课程考核
    kg.add_relation(
        RelationType.BASED_ON,
        node_id(EntityType.POLICY, TS),
        node_id(EntityType.POLICY, KS),
        {"snippet": "按照《攀枝花学院课程考核管理办法》"},
    )
    kg.rebuild_title_index()
    return kg


@pytest.fixture()
def documents():
    return [
        _doc(XJ, "第一条 本办法适用于我校本专科学生。", chunk_id=0),
        _doc(XJ, "第四十九条 学校授权教务处负责解释。", chunk_id=1),
        _doc(GJ, "第二条 本办法由对外交流与合作处负责解释。", chunk_id=0),
        _doc(KS, "第三条 课程考核应遵循公平公正原则。", chunk_id=0),
        _doc(TS, "第一条 按照《攀枝花学院课程考核管理办法》制定本办法。", chunk_id=0),
        _doc(JL, "第三十七条 本办法由学生工作部（处）负责解释。", chunk_id=0),
        # 教师专属文件：学生身份不得检索到
        _doc(SECRET, "审计工作实行内部监督。", permission="teacher", chunk_id=0),
    ]


@pytest.fixture()
def retriever(seed, documents):
    return GraphRetriever(_build_kg(), seed=seed, documents=documents)


# ==================== 实体链接 ====================
def test_policy_title_is_masked_before_department_linking(retriever):
    """政策标题含机构名时，不能把标题里的字当成部门锚点。

    "《攀枝花学院学籍管理办法》是哪个部门发布的" 若不去掩码，会被读成
    "攀枝花学院（部门）发布了哪些文件"，召回整校文件。
    """
    links = retriever.link("《攀枝花学院学籍管理办法》是哪个部门发布的？")
    assert [p.title for p in links.policies] == ["攀枝花学院学籍管理办法"]
    assert "攀枝花学院" not in links.departments
    assert links.departments == ()


def test_locate_node_prefers_exact_alias_over_longer_one(retriever):
    """先精确、再最短：否则"学籍管理办法"会命中"国际学生学籍管理办法"。"""
    assert retriever.locate_node("学籍管理办法") == node_id(EntityType.POLICY, XJ)
    assert retriever.locate_node("国际学生学籍管理办法") == node_id(EntityType.POLICY, GJ)
    assert retriever.locate_node("教务处") == node_id(EntityType.DEPARTMENT, "教务处")
    assert retriever.locate_node("完全不存在的东西") is None


# ==================== 图遍历 ====================
def test_department_reverse_lookup_uses_linked_department(retriever):
    """部门反查由"问题里出现部门"触发，不受意图声明的方向限制。"""
    hits = retriever.retrieve("学生处负责解释的制度有哪些？")
    assert hits, "应能反查到学生处负责解释的文件"
    assert JL in [h.source for h in hits]
    assert {h.relation for h in hits} == {RelationType.RESPONSIBLE_BY.value}


def test_relation_fallback_keeps_real_relation_name(retriever):
    """指定"发布"但图上只有"负责解释"边时，回退可以，改关系名不行。"""
    result = retriever.query_entity("学生处", RelationType.PUBLISHED_BY.value)
    assert result.relation_fallback is True
    assert result.facts
    assert {f["relation"] for f in result.facts} == {RelationType.RESPONSIBLE_BY.value}
    assert all(f["relation_label"] == "负责解释" for f in result.facts)


def test_query_entity_returns_both_ends_of_relation(retriever):
    result = retriever.query_entity("通识选修课程管理办法", RelationType.BASED_ON.value)
    assert result.anchor == "通识选修课程管理办法"
    assert node_id(EntityType.POLICY, KS) in [
        node_id(EntityType.POLICY, h.source) for h in result.hits
    ], "依据链的终点应作为命中返回"
    assert result.facts[0]["to"] == "攀枝花学院课程考核管理办法"


def test_permission_filter_keeps_graph_from_leaking(retriever):
    """学生身份查不到教师专属文件——图谱不能成为越权后门。"""
    student = retriever.query_entity("学生处", RelationType.RESPONSIBLE_BY.value, role="student")
    teacher = retriever.query_entity("学生处", RelationType.RESPONSIBLE_BY.value, role="teacher")
    assert JL in [h.source for h in student.hits]
    assert SECRET not in [h.source for h in student.hits]
    assert SECRET in [h.source for h in teacher.hits]


# ==================== 融合 ====================
def test_fuse_returns_vector_result_untouched_without_hits(retriever):
    """图谱没命中时必须原样返回——融合是增量，不能让普通问题变差。"""
    vector_results = [(_doc(KS, "课程考核原则"), 0.8), (_doc(XJ, "学籍"), 0.6)]
    fused, meta = retriever.fuse("食堂的营业时间是什么时候", vector_results, k=2)
    assert fused is vector_results
    assert meta["graph_hits"] == []


def test_fuse_injects_graph_only_source(retriever, documents):
    """向量结果里没有的文件，靠图上关系补进来。"""
    vector_results = [(_doc(KS, "课程考核应遵循公平公正原则。"), 0.9)]
    fused, meta = retriever.fuse("通识选修课程管理办法依据哪份文件制定？", vector_results, k=3)
    sources = [d["metadata"]["source"] for d, _ in fused]
    assert TS in sources
    assert meta["graph_hits"], "应记录图谱命中，供 trace 落库"


def test_fuse_respects_per_source_cap(retriever):
    """同一文件最多贡献 MAX_PER_SOURCE 个片段，避免单一来源挤满上下文。"""
    from backend.config import MAX_PER_SOURCE

    many = [_doc(XJ, f"学籍片段{i}", chunk_id=i) for i in range(8)]
    fused, _ = retriever.fuse("学籍管理办法由哪个部门负责解释？", [(d, 0.9) for d in many], k=8)
    assert sum(1 for d, _ in fused if d["metadata"]["source"] == XJ) <= MAX_PER_SOURCE


def test_fuse_overrides_are_opt_in(retriever):
    """权重覆盖参数只给实验用，不传时必须与 seed 配置逐位一致。

    线上链路一律不传这三个参数；一旦哪天默认值漂移，这里会先炸。
    """
    vector_results = [(_doc(KS, "课程考核应遵循公平公正原则。"), 0.9)]
    question = "通识选修课程管理办法依据哪份文件制定？"
    default, _ = retriever.fuse(question, list(vector_results), k=3)
    explicit, _ = retriever.fuse(
        question, list(vector_results), k=3,
        vector_weight=2.0, graph_weight=2.0, rrf_k=60,
    )
    assert [d["metadata"]["source"] for d, _ in default] == [
        d["metadata"]["source"] for d, _ in explicit
    ]
    assert [round(s, 6) for _, s in default] == [round(s, 6) for _, s in explicit]


def test_fuse_weight_below_threshold_cannot_displace_vector(retriever):
    """图谱权重低于门限 w_v(1+k)/(K+k)≈1.877 时，图谱命中挤不进 top-K。

    这是"等权不是可调超参、而是门限"的回归保护：若不设这条，
    有人把 graph_weight 调成 1.0 会得到"融合已开启但毫无效果"的静默失败。
    """
    question = "通识选修课程管理办法依据哪份文件制定？"
    # 造 5 条来自不同文件的向量结果，占满 k=5
    fillers = [_doc(f"占位{i}.pdf", f"片段{i}", chunk_id=i) for i in range(5)]
    vector_results = [(d, 0.9 - 0.01 * i) for i, d in enumerate(fillers)]

    below, _ = retriever.fuse(question, list(vector_results), k=5, graph_weight=1.0)
    above, _ = retriever.fuse(question, list(vector_results), k=5, graph_weight=3.0)

    below_sources = [d["metadata"]["source"] for d, _ in below]
    above_sources = [d["metadata"]["source"] for d, _ in above]
    assert TS not in below_sources, "低于门限时图谱文件不该出现"
    assert TS in above_sources, "高于门限时图谱文件应挤进 top-K"


# ==================== 越界与追踪联动 ====================
def test_structural_hit_bypasses_scope_judgement():
    """关系型问题语义分天然低，图上有命中就不该判越界。"""
    detector = OutOfScopeDetector()
    query = "学生处负责解释的制度有哪些？"
    assert detector.judge(query, 0.10).out_of_scope is True
    assert detector.judge(query, 0.10, structural_hit=True).out_of_scope is False


def test_relabel_channel_keeps_intent_fields():
    """二次改写通道不能抹掉已经写好的意图字段。"""
    trace = TraceBuilder(request_id="rid", question="q")
    trace.set_route(RouteChannel.FAST_RAG, "简单问题", True, [], "simple", 0.9, "规则命中")
    trace.relabel_channel(RouteChannel.GRAPH_RAG, "图谱召回 3 份文件")
    assert trace.channel == RouteChannel.GRAPH_RAG.value
    assert trace.is_simple is True
    assert trace.intent_type == "simple"
    assert trace.intent_confidence == 0.9
    assert trace.route_reason == "图谱召回 3 份文件"


def test_graph_channel_is_single_turn_for_misroute():
    """图谱通道仍是单轮 RAG：该走 Agent 却走它，同样算误路由。"""
    assert RouteChannel.GRAPH_RAG.value in SINGLE_TURN_CHANNELS
    trace = TraceBuilder(request_id="rid", question="q")
    trace.set_route(RouteChannel.GRAPH_RAG, "图谱召回", False, [], "simple", 0.9, "规则")
    trace.set_retrieval([{"metadata": {"source": XJ}}], {"semantic_top": 0.7})
    trace.outcome = "answer"
    row = trace.finish()
    assert AnomalyTag.MISROUTE.value in row["anomaly_tags"]


def test_graph_hit_suppresses_low_relevance_tag():
    """有图谱证据时不标"相关性低"：那是按语义分算出来的假警报。"""
    trace = TraceBuilder(request_id="rid", question="q")
    trace.set_route(RouteChannel.GRAPH_RAG, "图谱召回", True, [], "simple", 0.9, "规则")
    trace.set_retrieval(
        [{"metadata": {"source": XJ}}],
        {"semantic_top": 0.10, "graph_hits": [{"source": XJ, "relation": "responsible_by"}]},
    )
    trace.outcome = "answer"
    row = trace.finish()
    assert AnomalyTag.LOW_RELEVANCE.value not in row["anomaly_tags"]


def test_trace_records_graph_hits():
    trace = TraceBuilder(request_id="rid", question="q")
    trace.set_retrieval(
        [{"metadata": {"source": XJ}}],
        {"semantic_top": 0.5, "graph_hits": [{"source": XJ, "relation": "based_on", "score": 0.9}]},
    )
    row = trace.finish()
    assert row["graph_hits"][0]["relation"] == "based_on"
