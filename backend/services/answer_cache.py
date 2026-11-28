"""回答缓存。

独立成模块，便于知识库更新脚本与服务进程共同清理，
避免“知识库变了但缓存仍在返回旧答案”的问题。
"""
import threading
import time
from typing import Optional

from backend.config import ANSWER_CACHE_SIZE, ANSWER_CACHE_TTL


class AnswerCache:
    """线程安全的短期回答缓存（按用户隔离）。"""

    def __init__(self, max_size: int = ANSWER_CACHE_SIZE, ttl: int = ANSWER_CACHE_TTL):
        self._cache = {}
        self._lock = threading.Lock()
        self.max_size = max_size
        self.ttl = ttl

    @staticmethod
    def _key(user_id: int, question: str) -> str:
        normalized = " ".join(question.strip().split())
        return f"{user_id}:{normalized}"

    def get(self, user_id: int, question: str) -> Optional[str]:
        key = self._key(user_id, question)
        with self._lock:
            entry = self._cache.get(key)
            if entry is None:
                return None
            answer, ts = entry
            if time.time() - ts >= self.ttl:
                del self._cache[key]
                return None
            return answer

    def set(self, user_id: int, question: str, answer: str) -> None:
        key = self._key(user_id, question)
        with self._lock:
            if len(self._cache) >= self.max_size:
                oldest = min(self._cache, key=lambda k: self._cache[k][1])
                del self._cache[oldest]
            self._cache[key] = (answer, time.time())

    def clear(self) -> None:
        with self._lock:
            self._cache.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._cache)


answer_cache = AnswerCache()
