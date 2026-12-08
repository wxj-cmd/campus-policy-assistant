"""知识图谱子包：抽取 / 存储 / 查询。

图谱构建只提供能力，不直接改主链路：``kg_store`` 是懒加载单例，
检索与 Agent 不会自动调用它。融合（查询扩展、boost、Agent 工具）在独立模块里
实现，这样图谱效果可以单独评估，出问题也不会影响现有链路。

用法::

    from backend.services.kg import get_kg_store
    store = get_kg_store()          # 首次调用加载 JSON，之后复用
    store.get_policies_by_topic("学籍")
"""
import logging
import threading
from typing import Optional

from backend.services.kg.store import KnowledgeGraph

logger = logging.getLogger(__name__)

_LOCK = threading.Lock()
_STORE: Optional[KnowledgeGraph] = None
_LOAD_ATTEMPTED = False


def get_kg_store(force_reload: bool = False) -> Optional[KnowledgeGraph]:
    """取图谱单例；文件不存在返回 None。

    返回 None 而不是空图：调用方据此区分"图谱没建"和"图谱建了但没命中"，
    前者应该走 FALLBACK 标签（降级可观测），后者是正常情况。
    """
    global _STORE, _LOAD_ATTEMPTED
    with _LOCK:
        if _STORE is not None and not force_reload:
            return _STORE
        if _LOAD_ATTEMPTED and not force_reload:
            return _STORE
        _LOAD_ATTEMPTED = True
        _STORE = KnowledgeGraph.load()
        if _STORE is None:
            logger.warning("[KG] 图谱文件不存在，图谱能力不可用（不影响原有检索链路）")
        else:
            logger.info("[KG] 图谱已加载：%s", _STORE.stats()["nodes"])
        return _STORE


def reset_kg_store() -> None:
    """清空单例，测试用。"""
    global _STORE, _LOAD_ATTEMPTED
    with _LOCK:
        _STORE = None
        _LOAD_ATTEMPTED = False


__all__ = ["get_kg_store", "reset_kg_store", "KnowledgeGraph"]
