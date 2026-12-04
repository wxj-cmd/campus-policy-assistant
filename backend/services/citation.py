"""来源引用校验与规范化。

企业问答场景的核心要求：答案必须可追溯到知识库文档，且不凭空编造文件名。
"""
import re
from pathlib import Path
from typing import Dict, List

_RE_SOURCE = re.compile(r"《([^》]{2,160})》")


def canonical_sources(contexts: List[Dict]) -> List[str]:
    """按首次出现顺序返回本次检索实际使用的文件名。"""
    sources = []
    for ctx in contexts:
        source = ctx.get("metadata", {}).get("source", "")
        if source and source not in sources:
            sources.append(source)
    return sources


def cited_sources(answer: str) -> List[str]:
    """从回答文本中提取被《》包裹的引用。"""
    return [name.strip() for name in _RE_SOURCE.findall(answer)]


def _normalized(name: str) -> str:
    """规范化文件名用于宽松比对：去扩展名、去前导序号、去标点空白。

    知识库文件名带序号前缀，如「26、攀枝花学院学籍管理办法.pdf」，
    而模型通常引用去掉序号和扩展名的展示名「攀枝花学院学籍管理办法」。
    只比对完整文件名会让合法引用被误判为捏造（寻优实验里 citation_valid 恒为 0）。
    """
    stem = Path(name).stem
    stem = re.sub(r"^\s*\d+\s*[、.\-－]\s*", "", stem)  # 去「26、」「1.」「3-」等前缀
    return re.sub(r"[^\w\u4e00-\u9fff]", "", stem).lower()


def _is_known(cited: str, known_norms: List[str]) -> bool:
    """命中判定：完全相等，或一方是另一方的子串（短名至少 6 字才允许包含）。"""
    c = _normalized(cited)
    if not c:
        return False
    for k in known_norms:
        if not k:
            continue
        if c == k:
            return True
        shorter, longer = (c, k) if len(c) <= len(k) else (k, c)
        if len(shorter) >= 6 and shorter in longer:
            return True
    return False


def verify_citations(answer: str, contexts: List[Dict]) -> Dict:
    """检查回答中的引用是否都能在参考文档里找到。"""
    cited = cited_sources(answer)
    known = canonical_sources(contexts)
    known_norms = [_normalized(name) for name in known]
    unknown = [name for name in cited if not _is_known(name, known_norms)]
    return {
        "cited": cited,
        "known": known,
        "unknown": unknown,
        "valid": not unknown and bool(known),
    }


def append_source_block(answer: str, contexts: List[Dict]) -> str:
    """在回答末尾补齐规范的参考依据块，避免模型漏写或写错。"""
    sources = canonical_sources(contexts)
    if not sources:
        return answer
    if "参考依据" in answer:
        return answer
    block = "参考依据：" + "；".join(f"《{name}》" for name in sources)
    return answer.rstrip() + "\n\n" + block
