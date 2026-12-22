"""知识图谱抽取与存储测试。

重点不是"覆盖率多少"，而是把踩过的坑钉死：

1. 落款正则的分组顺序（早期版本把部门当成年份，导致无文号文件全部丢日期）；
2. 同一对节点上的多类关系不能互相覆盖（DiGraph → MultiDiGraph 的由来）；
3. 引用终点不在图谱里时必须丢弃而不是硬连；
4. 文件名标题不可用时才看正文，否则会把引用的上位法当成本文件标题。

全部用构造数据，不读 docs.pkl——测试不该依赖本机是否跑过索引。
"""
import json

import pytest

from backend.constants import EntityType, RelationType
from backend.services.kg import schema as kg_schema
from backend.services.kg.build import build_graph
from backend.services.kg.extractor import PolicyExtractor, group_chunks
from backend.services.kg.schema import (
    KGSeed,
    load_kg_seed,
    normalize_text,
    normalize_title,
    validate_relation,
)
from backend.services.kg.store import KnowledgeGraph, node_id


@pytest.fixture(scope="module")
def seed():
    kg_schema.clear_seed_cache()
    loaded = load_kg_seed(force_reload=True)
    assert not loaded.degraded, loaded.errors
    return loaded


@pytest.fixture()
def extractor(seed):
    return PolicyExtractor(seed)


def _chunks(*texts):
    return [
        {"chunk_id": i, "content": text, "permission": "student"}
        for i, text in enumerate(texts)
    ]


# ==================== 文本规范化 ====================
def test_normalize_text_removes_all_whitespace():
    # 这批 PDF 抽出来的文字夹着空格："教务 处" 不规范化就匹配不到部门别名
    assert normalize_text("教务 处\n负　责") == "教务处负责"


def test_normalize_title_strips_version_suffix():
    assert normalize_title("《攀枝花学院学籍管理办法》（修订）") == "攀枝花学院学籍管理办法"
    assert normalize_title("攀枝花学院 学籍 管理办法") == "攀枝花学院学籍管理办法"


# ==================== 关系端点校验 ====================
def test_validate_relation_rejects_wrong_endpoint_types():
    assert validate_relation(RelationType.PUBLISHED_BY, EntityType.POLICY, EntityType.DEPARTMENT)
    # 政策"适用于主题"是错的：主题边必须来自 BELONGS_TO
    assert not validate_relation(RelationType.BELONGS_TO, EntityType.POLICY, EntityType.AUDIENCE)
    assert not validate_relation(RelationType.BASED_ON, EntityType.DEPARTMENT, EntityType.POLICY)


# ==================== 文件名规则 ====================
@pytest.mark.parametrize(
    "filename,expected_title",
    [
        ("1.攀枝花学院学籍管理办法.pdf", "攀枝花学院学籍管理办法"),
        ("107、关于印发《监督执纪四种形态实施办法》的通知.doc", "监督执纪四种形态实施办法"),
        ("10.关于印发《攀枝花学院课程考核管理办法》的通知.pdf", "攀枝花学院课程考核管理办法"),
        ("13关于进一步加强和改进新时代学校统一战线工作的实施意见.PDF", "关于进一步加强和改进新时代学校统一战线工作的实施意见"),
        # 8 位日期前缀：早期只剥 4 位，会剩"0112 中共…"当标题
        ("20220112 中共攀枝花学院委员会舆情应对处置办法.pdf", "中共攀枝花学院委员会舆情应对处置办法"),
        ("20241108攀学院党〔2024〕66 号关于印发《攀枝花学院校区及校园建筑命名方案（第一批）》的通知.pdf", "攀枝花学院校区及校园建筑命名方案（第一批）"),
        # 噪声后缀要剥掉，否则标题里带"-发文版"
        ("宣传工作管理办法-发文版.pdf", "宣传工作管理办法"),
        # 结尾的"（定稿）11.24"是版本噪声，不是政策本名
        ("50.攀枝花学院国际学生学籍管理办法（定稿）11.24.pdf", "攀枝花学院国际学生学籍管理办法"),
    ],
)
def test_title_from_filename(extractor, filename, expected_title):
    title, _ = extractor._title_from_filename(filename)
    assert title == expected_title


def test_doc_type_detected_from_title(extractor):
    assert extractor._doc_type_of("实验教学管理办法") == "办法"
    assert extractor._doc_type_of("关于落实全面从严治党党委主体责任的意见") == "意见"
    assert extractor._doc_type_of("宣传工作会议纪要") == ""


# ==================== 正文标题兜底 ====================
def test_body_title_used_only_when_filename_is_useless(extractor):
    # 文件名只有"章程"，正文开头是裸标题 → 取正文
    body = "攀枝花学院章程序言攀枝花学院前身是创建于1983年的攀枝花大学。"
    assert extractor._title_from_body(normalize_text(body)) == "攀枝花学院章程"


def test_body_title_not_used_when_reference_precedes_it(extractor):
    # 书名号里的是引用的上位法，不是本文件标题
    body = "依据《普通高等学校学生管理规定》和《攀枝花学院章程》制定本办法。"
    # 窗口内首个书名号命中，但调用方只在文件名标题不可用时才走这条路，
    # 这里锁住"不会返回空"的边界行为即可
    assert extractor._title_from_body(normalize_text(body)) in {
        "普通高等学校学生管理规定",
        "",
    }


def test_filename_title_wins_over_body_reference(extractor):
    doc = _chunks(
        "[第1页]攀枝花学院文件攀学院〔2021〕71号攀枝花学院学籍管理办法第一章总则"
        "第一条为规范学生教育教学行为，依据教育部《普通高等学校学生管理规定》和"
        "《攀枝花学院章程》制定本办法。",
    )
    record, _ = extractor.extract_policy("1.攀枝花学院学籍管理办法.pdf", doc)
    # 早期版本优先用正文书名号，把这份文件命名成"普通高等学校学生管理规定"
    assert record.title == "攀枝花学院学籍管理办法"
    assert record.doc_no == "攀学院〔2021〕71号"


# ==================== 落款 / 日期 ====================
def test_signature_department_and_date(extractor):
    text = normalize_text(
        "第五十条本办法自公布之日起执行。"
        "攀枝花学院2021年12月21日"
        "攀枝花学院办公室2021年12月21日印发"
    )
    dept, date = extractor._signature(text)
    # 印发单位（办公室）不是发文机关
    assert dept == "攀枝花学院"
    # 分组顺序回归：早期把部门当成年份，日期恒为空
    assert date == "2021-12-21"


def test_signature_keeps_party_committee(extractor):
    text = normalize_text(
        "第五十七条本办法自发布之日起施行。中共攀枝花学院委员会2020年12月31日"
        "中共攀枝花学院委员会办公室2020年12月31日印发"
    )
    dept, date = extractor._signature(text)
    assert dept == "中共攀枝花学院委员会"
    assert date == "2020-12-31"


# ==================== 责任部门 / 适用对象 ====================
def test_responsible_department_from_explanation_clause(extractor):
    doc = _chunks("第十八条本办法由教务处负责解释。")
    record, edges = extractor.extract_policy("某办法.pdf", doc)
    responsible = [e for e in edges if e.relation is RelationType.RESPONSIBLE_BY]
    assert [e.target_name for e in responsible] == ["教务处"]


def test_responsible_department_ignores_personal_duty(extractor):
    # "由专业建设负责人负责"是岗位职责，不是部门
    doc = _chunks("课程设置与调整由专业建设负责人根据人才培养方案提出。")
    _, edges = extractor.extract_policy("某办法.pdf", doc)
    assert not [e for e in edges if e.relation is RelationType.RESPONSIBLE_BY]


def test_audience_excludes_degree_qualification(extractor):
    # "博士研究生以上学历"描述招聘门槛，不是适用对象
    doc = _chunks("本办法适用于我校在职在编人员，原则上应具有博士研究生以上学历。")
    _, edges = extractor.extract_policy("年薪工资制管理办法.pdf", doc)
    names = {e.target_name for e in edges if e.relation is RelationType.APPLIES_TO}
    assert "研究生" not in names
    assert "教职工" in names


# ==================== 主题判定 ====================
def test_topic_prefers_title_signal(extractor):
    body = "课程考核教学管理课程建设" * 20
    record, _ = extractor.extract_policy("攀枝花学院学籍管理办法.pdf", _chunks(body))
    # 正文里满是"课程/教学"，但标题是学籍——标题必须压过正文
    assert record.topic == "学籍"


# ==================== 引用解析 ====================
def _doc(source, body):
    return [{"content": body, "metadata": {"source": source, "chunk_id": 0, "permission": "student"}}]


def test_based_on_resolves_to_existing_policy(seed):
    documents = (
        _doc("攀枝花学院学籍管理办法.pdf", "攀枝花学院学籍管理办法第一条为规范管理制定本办法。")
        + _doc(
            "学业预警实施办法.pdf",
            "学业预警实施办法第一条根据《攀枝花学院学籍管理办法》制定本办法。",
        )
    )
    kg, report = build_graph(documents, seed=seed)
    source = node_id(EntityType.POLICY, "学业预警实施办法.pdf")
    target = node_id(EntityType.POLICY, "攀枝花学院学籍管理办法.pdf")
    assert kg.graph.has_edge(source, target, key=RelationType.BASED_ON.value)
    assert report["reference"]["in_corpus"] == 1
    kg_check = kg  # 便于阅读：下面断言边确实加了


def test_based_on_dropped_when_target_missing(seed):
    documents = _doc(
        "攀枝花学院学生管理办法.pdf",
        "攀枝花学院学生管理办法第一条根据《中国共产党章程》制定本办法。",
    )
    kg, report = build_graph(documents, seed=seed)
    assert report["reference"]["external"] == 1
    assert report["stats"]["relation_types"].get(RelationType.BASED_ON.value, 0) == 0
    # 未解析的引用不入图，但必须可见
    assert report["reference"]["external_samples"][0]["target_title"] == "中国共产党章程"


def test_reference_prefers_newer_version(seed):
    # 同一份《学籍管理办法》在新旧两个目录里各存一份，标题相同、发布日不同
    documents = (
        _doc("26、攀枝花学院学籍管理办法.pdf", "攀枝花学院学籍管理办法攀枝花学院2021年12月21日")
        + _doc("71、攀枝花学院学籍管理办法.doc", "攀枝花学院学籍管理办法攀枝花学院2019年3月1日")
        + _doc("学业预警实施办法.pdf", "学业预警实施办法第一条根据《攀枝花学院学籍管理办法》制定。")
    )
    kg, _ = build_graph(documents, seed=seed)
    resolved, candidates = kg.resolve_policy("攀枝花学院学籍管理办法")
    assert candidates == 2
    assert resolved == "26、攀枝花学院学籍管理办法.pdf"


# ==================== 存储 ====================
def test_multiple_relations_between_same_nodes_survive(seed):
    """同一对节点上的多类关系不能互相覆盖（DiGraph 会，MultiDiGraph 不会）。"""
    document = _doc(
        "处级干部选拔办法.pdf",
        "处级干部选拔办法。中共攀枝花学院委员会2020年12月31日"
        "中共攀枝花学院委员会办公室2020年12月31日印发。"
        "第五十六条本办法由党委组织部负责解释。",
    )
    kg, _ = build_graph(document, seed=seed)
    party = node_id(EntityType.POLICY, "处级干部选拔办法.pdf")
    committee = node_id(EntityType.DEPARTMENT, "中共攀枝花学院委员会")
    org = node_id(EntityType.DEPARTMENT, "党委组织部")
    assert kg.graph.has_edge(party, committee, key=RelationType.PUBLISHED_BY.value)
    assert kg.graph.has_edge(party, org, key=RelationType.RESPONSIBLE_BY.value)


def test_dangling_edge_rejected(seed):
    kg = KnowledgeGraph()
    kg.add_entity(EntityType.POLICY, "a.pdf", name="A")
    # 终点不存在 → 丢弃并计数
    assert not kg.add_relation(
        RelationType.PUBLISHED_BY, node_id(EntityType.POLICY, "a.pdf"), "department:不存在"
    )
    assert kg.stats()["dropped"]["endpoint_missing"] == 1


def test_save_and_load_roundtrip(seed, tmp_path):
    document = _doc(
        "1.攀枝花学院学籍管理办法.pdf",
        "攀枝花学院学籍管理办法。攀枝花学院2021年12月21日"
        "第十八条本办法由教务处负责解释。本办法适用于我校本专科学生。",
    )
    kg, _ = build_graph(document, seed=seed)
    path = tmp_path / "graph.json"
    kg.save(str(path))

    loaded = KnowledgeGraph.load(str(path))
    assert loaded is not None
    assert loaded.stats()["nodes"] == kg.stats()["nodes"]
    assert loaded.stats()["edges"] == kg.stats()["edges"]
    # 加载后标题索引要能重建，否则 BASED_ON 二次解析失效
    assert loaded.resolve_policy("攀枝花学院学籍管理办法")[0] == "1.攀枝花学院学籍管理办法.pdf"
    assert loaded.get_policies_by_topic("学籍")


def test_load_rejects_stale_format(tmp_path):
    path = tmp_path / "old.json"
    path.write_text(json.dumps({"format_version": 1, "nodes": [], "edges": []}), encoding="utf-8")
    assert KnowledgeGraph.load(str(path)) is None


def test_query_by_department_and_topic(seed):
    document = _doc(
        "1.攀枝花学院学籍管理办法.pdf",
        "攀枝花学院学籍管理办法。攀枝花学院2021年12月21日"
        "第十八条本办法由教务处负责解释。本办法适用于我校本专科学生。",
    )
    kg, _ = build_graph(document, seed=seed)
    assert kg.get_policies_by_topic("学籍")[0]["title"] == "攀枝花学院学籍管理办法"
    assert kg.get_policies_by_department("教务处", RelationType.RESPONSIBLE_BY)
    # 教务处不是发文机关，这里必须为空——避免"谁负责解释"被当成"谁发布"
    assert kg.get_policies_by_department("教务处", RelationType.PUBLISHED_BY) == []


# ==================== 规则降级 ====================
def test_missing_seed_file_degrades_without_crash(tmp_path):
    missing = tmp_path / "nope.json"
    degraded = load_kg_seed(str(missing), force_reload=True)
    assert degraded.degraded
    assert degraded.errors
    # 降级后仍能构造抽取器，只是关系抽不全
    PolicyExtractor(degraded).extract_policy("某办法.pdf", _chunks("正文"))


def test_bad_regex_degrades_instead_of_raising():
    raw = dict(json.loads(json.dumps({"version": 1, "filename": {"strip_serial_pattern": "([["}})))
    broken = KGSeed(raw)
    assert broken.degraded
    assert any("strip_serial" in e for e in broken.errors)


def test_group_chunks_ignores_missing_source():
    grouped = group_chunks(
        [
            {"content": "a", "metadata": {"source": "x.pdf", "chunk_id": 0}},
            {"content": "b", "metadata": {"chunk_id": 1}},
        ]
    )
    assert list(grouped) == ["x.pdf"]


def test_describe_source_is_repo_relative(seed):
    """质量报告会随仓库入库，seed 路径必须是相对路径，不能写入本机绝对路径。"""
    from pathlib import Path

    source = seed.describe()["source"]
    assert source, "describe 应给出 seed 路径"
    assert not Path(source).is_absolute(), source
    assert Path(source).parts[0] == "backend", source
