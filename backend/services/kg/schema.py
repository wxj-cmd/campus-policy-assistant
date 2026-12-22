"""知识图谱 schema：实体/关系类型约束、抽取规则加载、文本规范化。

三件事分不开，所以放一个文件：

1. **类型约束**：什么关系允许连哪两类实体（``RELATION_ENDPOINTS``）。抽取出错
   最常见的形式不是"没抽到"，而是"抽到了但连错了"（比如把日期当成部门）。
   入库前按这张表校验，连错方向的边直接丢弃。
2. **规则外置**：正则、部门别名、主题词表全在 ``backend/data/kg_seed.json``。
   教务老师加一个部门别名不需要改代码，也不会有第二份词表在代码里漂移。
3. **文本规范化**：这批 PDF 抽出来的文字里夹着大量空格（``教务 处``、
   ``攀枝花学院教学事故认定及处理办 法``），不先去掉空白，部门别名和书名号引用
   会有近三成匹配不上。规范化在这里统一做，抽取器不再各自处理。

**失败不崩**：规则文件缺失或损坏时退回最小可用默认值并置 ``degraded``，
抽取器照常跑但会在报告里标注降级原因。
"""
import hashlib
import json
import logging
import re
from pathlib import Path
from typing import Any, Dict, FrozenSet, List, Optional, Pattern, Tuple

from backend.config import KG_SEED_PATH, ROOT_DIR
from backend.constants import EntityType, RelationType

logger = logging.getLogger(__name__)

# 关系两端允许的实体类型。入库前的最后一道闸门，也是"幻觉引用率=0"的实现方式：
# 关系终点必须是图谱里真实存在的节点，且类型对得上。
RELATION_ENDPOINTS: Dict[RelationType, Tuple[EntityType, EntityType]] = {
    RelationType.PUBLISHED_BY: (EntityType.POLICY, EntityType.DEPARTMENT),
    RelationType.RESPONSIBLE_BY: (EntityType.POLICY, EntityType.DEPARTMENT),
    RelationType.BELONGS_TO: (EntityType.POLICY, EntityType.TOPIC),
    RelationType.APPLIES_TO: (EntityType.POLICY, EntityType.AUDIENCE),
    RelationType.BASED_ON: (EntityType.POLICY, EntityType.POLICY),
    RelationType.SUPERSEDES: (EntityType.POLICY, EntityType.POLICY),
    RelationType.PUBLISHED_ON: (EntityType.POLICY, EntityType.DATE),
    RelationType.HAS_CLAUSE: (EntityType.POLICY, EntityType.CLAUSE),
}

# 关系反向读法：管理端展示「谁发布了 X」而不是「X → 发布」，需要正反两种句式。
RELATION_INVERSE_HINT: Dict[RelationType, str] = {
    RelationType.PUBLISHED_BY: "由…发布",
    RelationType.RESPONSIBLE_BY: "由…负责解释",
    RelationType.BELONGS_TO: "属于主题",
    RelationType.APPLIES_TO: "适用于",
    RelationType.BASED_ON: "依据",
    RelationType.SUPERSEDES: "替代",
    RelationType.PUBLISHED_ON: "发布于",
    RelationType.HAS_CLAUSE: "包含条款",
}

_NEVER_MATCH = re.compile(r"(?!)")

# 降级默认规则：只保证"能跑出 Policy 节点"，不保证关系质量。
# 宁可少抽（少几条边）也不能抽错——错边会污染主题聚合与答案溯源。
_FALLBACK_RAW: Dict[str, Any] = {
    "version": 0,
    "filename": {},
    "body": {},
    "departments": [],
    "relations": {},
    "audiences": [],
    "topics": [],
    "quality": {},
}


def normalize_text(text: str) -> str:
    """去掉所有空白（含全角空格、换行）。

    抽取与匹配都在规范化后的文本上做；证据片段（evidence snippet）也从这里取，
    因此报告里看到的引文是"挤掉空格"的版本——比保留错位空格更可读，
    需要原文时可凭 ``source + chunk_id`` 回查切片。
    """
    if not text:
        return ""
    return re.sub(r"[\s\u3000]+", "", text)


def normalize_title(title: str) -> str:
    """标题规范化：去空白、去书名号、去尾部版本标注。

    ```《攀枝花学院学籍管理办法》（修订）`` 与 ``攀枝花学院学籍管理办法``
    指向同一份文件，不归一化就解析不到引用终点。
    """
    t = normalize_text(title)
    # 全删而不是 strip：``《X》（修订）`` 的右书名号夹在中间，strip 只去首尾会残留
    t = t.replace("《", "").replace("》", "")
    t = re.sub(r"[（(](修订|试行|暂行|定稿|第一批|第二批|暂用|草案)[）)]$", "", t)
    return t


class KGSeed:
    """已编译、只读的图谱抽取规则。

    Attributes:
        degraded: 规则文件缺失/损坏/部分无效。
        errors: 降级原因，写进抽取报告。
        source_sha256: 规则文件哈希前 12 位，用于把图谱变化和规则变更对应起来。
    """

    __slots__ = (
        "version", "degraded", "errors", "source_path", "source_sha256",
        "strip_serial", "strip_ext", "strip_noise", "strip_trailing_date",
        "booktitle", "doc_no", "date8", "date_cn", "doc_type", "min_title_len",
        "doc_no_prefix_strip",
        "signature", "clause_split", "clause_signal",
        "title_max_len", "body_title_head_window", "body_title_stop_words",
        "body_title_exclude_prefix", "body_title_exclude_window",
        "signature_window", "clause_min_len", "clause_max_len",
        "issuer_exclude_suffix", "issuer_fallback",
        "dept_aliases", "dept_names",
        "based_on_pattern", "based_on_triggers", "based_on_max",
        "supersedes_pattern", "supersedes_triggers", "supersedes_max",
        "responsible_pattern", "responsible_max",
        "applies_pattern", "applies_max",
        "audience_patterns", "topics", "quality",
        "relation_intents", "relation_weights", "relation_intent_fallback",
        "retrieval_max_hits", "retrieval_max_chunks", "retrieval_min_title_len",
        "fusion_weights",
    )

    def __init__(
        self,
        raw: Dict[str, Any],
        *,
        source_path: str = "",
        source_sha256: str = "",
        errors: Optional[List[str]] = None,
    ) -> None:
        self.errors: List[str] = list(errors or [])
        self.source_path = source_path
        self.source_sha256 = source_sha256
        self.degraded = bool(self.errors)
        self.version = int(raw.get("version", 0) or 0)

        fn = raw.get("filename") or {}
        self.strip_serial = self._compile(fn.get("strip_serial_pattern"), "strip_serial")
        self.strip_ext = self._compile(fn.get("strip_ext_pattern"), "strip_ext")
        self.strip_noise = self._compile(
            fn.get("strip_noise_suffix_pattern"), "strip_noise_suffix"
        )
        self.strip_trailing_date = self._compile(
            fn.get("strip_trailing_date_pattern"), "strip_trailing_date"
        )
        self.booktitle = self._compile(fn.get("booktitle_pattern"), "booktitle")
        self.doc_no = self._compile(fn.get("doc_no_pattern"), "doc_no")
        self.doc_no_prefix_strip: Tuple[str, ...] = tuple(
            normalize_text(str(w)) for w in fn.get("doc_no_prefix_strip") or [] if w
        )
        self.date8 = self._compile(fn.get("date8_pattern"), "date8")
        self.date_cn = self._compile(fn.get("date_cn_pattern"), "date_cn")
        self.doc_type = self._compile(fn.get("doc_type_pattern"), "doc_type")
        self.min_title_len = int(fn.get("min_title_len", 4) or 4)

        body = raw.get("body") or {}
        self.signature = self._compile(body.get("signature_pattern"), "signature")
        self.clause_split = self._compile(body.get("clause_sentence_split"), "clause_split")
        self.clause_signal = self._compile(body.get("clause_signal_pattern"), "clause_signal")
        self.title_max_len = int(body.get("title_max_len", 60) or 60)
        self.body_title_head_window = int(body.get("body_title_head_window", 40) or 40)
        self.body_title_stop_words: FrozenSet[str] = frozenset(
            str(w) for w in body.get("body_title_stop_words") or []
        )
        self.body_title_exclude_prefix: Tuple[str, ...] = tuple(
            normalize_text(str(w)) for w in body.get("body_title_exclude_prefix") or []
        )
        self.body_title_exclude_window = int(body.get("body_title_exclude_window", 12) or 12)
        self.signature_window = int(body.get("signature_window", 400) or 400)
        self.clause_min_len = int(body.get("clause_min_len", 12) or 12)
        self.clause_max_len = int(body.get("clause_max_len", 120) or 120)
        self.issuer_exclude_suffix: Tuple[str, ...] = tuple(
            body.get("issuer_exclude_suffix") or ["印发", "办公室"]
        )
        self.issuer_fallback = str(body.get("issuer_fallback") or "攀枝花学院")

        # 部门别名：alias → canonical。按别名长度倒序建索引，保证"党委学生工作部"
        # 优先于"学生工作部"命中，避免长名被短名截断。
        dept_aliases: Dict[str, str] = {}
        dept_names: List[str] = []
        for item in raw.get("departments") or []:
            if not isinstance(item, dict):
                self._degrade("departments 中存在非对象条目，已跳过")
                continue
            name = normalize_text(str(item.get("name") or ""))
            if not name:
                self._degrade("departments 中存在 name 为空的条目，已跳过")
                continue
            dept_names.append(name)
            dept_aliases[name] = name
            for alias in item.get("aliases") or []:
                key = normalize_text(str(alias))
                if key:
                    dept_aliases[key] = name
        if not dept_aliases:
            self._degrade("部门别名表为空，责任部门将无法抽取")
        self.dept_aliases: Dict[str, str] = dept_aliases
        self.dept_names: Tuple[str, ...] = tuple(dept_names)

        rel = raw.get("relations") or {}
        based = rel.get("based_on") or {}
        self.based_on_pattern = self._compile(based.get("pattern"), "based_on.pattern")
        self.based_on_triggers: FrozenSet[str] = frozenset(
            str(t) for t in based.get("triggers") or []
        )
        self.based_on_max = int(based.get("max_per_policy", 12) or 12)

        sup = rel.get("supersedes") or {}
        self.supersedes_pattern = self._compile(sup.get("pattern"), "supersedes.pattern")
        self.supersedes_triggers: FrozenSet[str] = frozenset(
            str(t) for t in sup.get("triggers") or []
        )
        self.supersedes_max = int(sup.get("max_per_policy", 6) or 6)

        resp = rel.get("responsible_by") or {}
        self.responsible_pattern = self._compile(resp.get("pattern"), "responsible_by.pattern")
        self.responsible_max = int(resp.get("max_per_policy", 4) or 4)

        app = rel.get("applies_to") or {}
        self.applies_pattern = self._compile(app.get("pattern"), "applies_to.pattern")
        self.applies_max = int(app.get("max_per_policy", 4) or 4)

        audiences: List[Tuple[str, Tuple[str, ...], Tuple[str, ...]]] = []
        for item in raw.get("audiences") or []:
            if not isinstance(item, dict) or not item.get("name"):
                continue
            audiences.append(
                (
                    normalize_text(str(item["name"])),
                    tuple(normalize_text(str(p)) for p in item.get("patterns") or [] if p),
                    # 排除前缀：如"博士研究生以上学历"里的"研究生"不是适用对象
                    tuple(
                        normalize_text(str(p))
                        for p in item.get("exclude_prefix") or []
                        if p
                    ),
                )
            )
        self.audience_patterns: Tuple[Tuple[str, Tuple[str, ...], Tuple[str, ...]], ...] = tuple(
            audiences
        )

        topics: List[Tuple[str, Tuple[str, ...]]] = []
        for item in raw.get("topics") or []:
            if not isinstance(item, dict) or not item.get("name"):
                self._degrade("topics 中存在缺少 name 的条目，已跳过")
                continue
            keywords = tuple(
                normalize_text(str(k)) for k in item.get("keywords") or [] if k
            )
            if not keywords:
                self._degrade(f"主题 {item.get('name')} 无关键词，已跳过")
                continue
            topics.append((normalize_text(str(item["name"])), keywords))
        if not topics:
            self._degrade("主题词表为空，BELONGS_TO 边将全部缺失")
        self.topics: Tuple[Tuple[str, Tuple[str, ...]], ...] = tuple(topics)

        self.quality: Dict[str, float] = dict(raw.get("quality") or {})

        # ---------- 检索期配置（图谱融合） ----------
        # 问法 → 关系映射：让"哪个部门发布"这类问题能确定该走哪条边，
        # 否则只能全图遍历，命中率低还会引入无关文件。
        ret = raw.get("retrieval") or {}
        intents: List[Tuple[str, str, str, float, Tuple[Pattern[str], ...]]] = []
        self.relation_intent_fallback: Dict[str, str] = {}
        for item in ret.get("relation_intents") or []:
            if not isinstance(item, dict) or not item.get("relation"):
                self._degrade("retrieval.relation_intents 存在缺 relation 的条目，已跳过")
                continue
            relation = str(item["relation"])
            if relation not in {r.value for r in RelationType}:
                self._degrade(f"retrieval 中的关系 {relation} 不在 RelationType 内，已跳过")
                continue
            patterns = tuple(
                self._compile(p, f"relation_intents.{item.get('id')}")
                for p in item.get("patterns") or []
                if p
            )
            intents.append(
                (
                    str(item.get("id") or relation),
                    relation,
                    str(item.get("direction") or "out"),
                    float(item.get("weight", 1.0) or 1.0),
                    patterns,
                )
            )
            fallback = str(item.get("fallback_relation") or "")
            if fallback:
                if fallback in {r.value for r in RelationType}:
                    self.relation_intent_fallback[str(item.get("id") or relation)] = fallback
                else:
                    self._degrade(f"retrieval.fallback_relation={fallback} 不在 RelationType 内，已忽略")
        self.relation_intents = tuple(intents)
        self.relation_weights: Dict[str, float] = {
            str(k): float(v) for k, v in (ret.get("relation_weights") or {}).items()
        }
        self.retrieval_max_hits = int(ret.get("max_hits", 6) or 6)
        self.retrieval_max_chunks = int(ret.get("max_chunks_per_source", 2) or 2)
        self.retrieval_min_title_len = int(ret.get("min_title_len_for_link", 6) or 6)
        fusion = ret.get("fusion") or {}
        self.fusion_weights: Dict[str, float] = {
            "vector_weight": float(fusion.get("vector_weight", 2.0) or 2.0),
            "graph_weight": float(fusion.get("graph_weight", 1.0) or 1.0),
            "rrf_k": float(fusion.get("rrf_k", 60) or 60),
        }

    # ---------- 构造辅助 ----------
    def _degrade(self, reason: str) -> None:
        self.degraded = True
        self.errors.append(reason)
        logger.warning("[KG] 规则降级：%s", reason)

    def _compile(self, pattern: Any, field: str) -> Pattern[str]:
        if not pattern:
            return _NEVER_MATCH
        try:
            return re.compile(str(pattern))
        except re.error as exc:
            self._degrade(f"{field} 正则无法编译（{exc}），已禁用该规则")
            return _NEVER_MATCH

    # ---------- 查询接口 ----------
    def canonical_department(self, text: str) -> Optional[str]:
        """把正文里的部门写法归一到规范名；未知部门返回 None（宁缺勿滥）。"""
        key = normalize_text(text)
        if not key:
            return None
        if key in self.dept_aliases:
            return self.dept_aliases[key]
        # 长名优先：在文本里找最长的已知别名，避免"教务处"被"教务"类子串抢先
        best: Optional[str] = None
        for alias in sorted(self.dept_aliases, key=len, reverse=True):
            if alias and alias in key:
                best = self.dept_aliases[alias]
                break
        return best

    def departments_in(self, text: str) -> List[str]:
        """抽出文本中出现的全部规范部门名（按出现位置顺序，去重）。"""
        key = normalize_text(text)
        hits: List[Tuple[int, str]] = []
        for alias, canonical in self.dept_aliases.items():
            start = key.find(alias)
            while start >= 0 and alias:
                hits.append((start, canonical))
                start = key.find(alias, start + len(alias))
        hits.sort()
        ordered: List[str] = []
        for _, canonical in hits:
            if canonical not in ordered:
                ordered.append(canonical)
        return ordered

    def audience_hits(self, scope: str) -> List[str]:
        """从"适用"句范围里识别适用对象。

        ``exclude_prefix`` 用来挡掉描述学历/身份的修饰：``博士研究生以上学历``
        说的是招聘门槛，不是这份办法的适用对象——不排除的话会把《年薪工资制
        管理办法》错标成"适用于研究生"。
        """
        text = normalize_text(scope)
        hits: List[str] = []
        for name, patterns, excludes in self.audience_patterns:
            matched = False
            for pattern in patterns:
                start = text.find(pattern)
                while start >= 0 and pattern:
                    prefix_ok = not any(
                        text[:start].endswith(bad) for bad in excludes
                    )
                    if prefix_ok:
                        matched = True
                        break
                    start = text.find(pattern, start + len(pattern))
                if matched:
                    break
            if matched:
                hits.append(name)
        return hits

    def describe(self) -> Dict[str, Any]:
        # 报告里只暴露仓库内相对路径，避免把本机绝对路径写进公开产物
        source = self.source_path
        if source:
            try:
                source = str(Path(source).resolve().relative_to(ROOT_DIR.resolve()))
            except (ValueError, OSError):
                source = Path(source).name
        return {
            "version": self.version,
            "degraded": self.degraded,
            "errors": self.errors,
            "source": source,
            "sha256_12": self.source_sha256,
            "departments": len(self.dept_names),
            "topics": len(self.topics),
            "audiences": len(self.audience_patterns),
        }


def validate_relation(
    relation: RelationType, source_type: EntityType, target_type: EntityType
) -> bool:
    """关系两端类型是否合法。非法即丢弃，实现"幻觉引用率 = 0"。"""
    expected = RELATION_ENDPOINTS.get(relation)
    if not expected:
        return False
    return expected == (source_type, target_type)


_CACHE: Dict[str, Tuple[float, KGSeed]] = {}


def _load_from_path(path: Path) -> KGSeed:
    if not path.exists():
        msg = f"图谱规则文件不存在：{path}，已降级"
        logger.error("[KG] %s", msg)
        return KGSeed(_FALLBACK_RAW, source_path=str(path), errors=[msg])

    text = path.read_text(encoding="utf-8")
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]
    try:
        raw = json.loads(text)
    except json.JSONDecodeError as exc:
        msg = f"图谱规则文件 JSON 解析失败（第 {exc.lineno} 行）：{exc.msg}，已降级"
        logger.error("[KG] %s", msg)
        return KGSeed(_FALLBACK_RAW, source_path=str(path), source_sha256=digest, errors=[msg])

    if not isinstance(raw, dict):
        msg = "图谱规则文件顶层必须是 JSON 对象，已降级"
        logger.error("[KG] %s", msg)
        return KGSeed(_FALLBACK_RAW, source_path=str(path), source_sha256=digest, errors=[msg])

    return KGSeed(raw, source_path=str(path), source_sha256=digest)


def load_kg_seed(path: Optional[str] = None, force_reload: bool = False) -> KGSeed:
    """加载图谱抽取规则（按 mtime 缓存，失败不抛异常）。"""
    target = Path(path or KG_SEED_PATH)
    key = str(target)
    try:
        mtime = target.stat().st_mtime
    except OSError:
        mtime = -1.0
    cached = _CACHE.get(key)
    if cached and not force_reload and cached[0] == mtime:
        return cached[1]
    seed = _load_from_path(target)
    _CACHE[key] = (mtime, seed)
    return seed


def clear_seed_cache() -> None:
    """清空缓存，测试用。"""
    _CACHE.clear()
