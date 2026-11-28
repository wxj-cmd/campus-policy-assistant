import os
import numpy as np

# 必须在 import langchain_ollama / ollama 之前清除环境变量，
# 否则 ollama 库会在模块加载时读取 OLLAMA_HOST 并缓存，
# config.py 里的清理来不及生效。
for _k in ("OLLAMA_HOST", "OLLAMA_PORT", "OLLAMA_BASE_URL", "OLLAMA_HOST_URL"):
    os.environ.pop(_k, None)

from langchain_ollama import OllamaEmbeddings
from backend.config import OLLAMA_BASE_URL, OLLAMA_EMBEDDING_MODEL


class EmbeddingService:
    def __init__(self):
        print(f"初始化 Ollama 嵌入模型: {OLLAMA_EMBEDDING_MODEL} @ {OLLAMA_BASE_URL}")
        self.embeddings = OllamaEmbeddings(
            model=OLLAMA_EMBEDDING_MODEL,
            base_url=OLLAMA_BASE_URL,
        )
        self.dim = 1024
        print(f"嵌入维度: {self.dim}")

    def embed_query(self, text: str) -> np.ndarray:
        vec = self.embeddings.embed_query(text)
        return np.array(vec, dtype=np.float32)

    def embed_documents(self, texts: list) -> np.ndarray:
        if isinstance(texts, str):
            texts = [texts]
        vecs = self.embeddings.embed_documents(texts)
        return np.array(vecs, dtype=np.float32)

    def encode(self, texts, use_preprocess=True) -> np.ndarray:
        single = isinstance(texts, str)
        if single:
            texts = [texts]
        vecs = self.embed_documents(texts)
        if single:
            return vecs[0]
        return vecs


embedder = EmbeddingService()
