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


def verify_citations(answer: str, contexts: List[Dict]) -> Dict:
    """检查回答中的引用是否都能在参考文档里找到。"""
    cited = cited_sources(answer)
    known = canonical_sources(contexts)
    aliases = set(known) | {Path(name).stem for name in known}
    unknown = [name for name in cited if name not in aliases]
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
