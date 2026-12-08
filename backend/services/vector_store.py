import pickle
import faiss
import numpy as np
import re
import time
import jieba
from pathlib import Path
from typing import List, Dict, Tuple, Optional
from backend.config import (
    VECTOR_DIR, TOP_K, NORMALIZE_VECTORS, MAX_PER_SOURCE,
    RRF_K, SEMANTIC_FETCH_MULTIPLIER, HYBRID_FETCH_MULTIPLIER,
)
from backend.services.embedding import embedder


def _embed_text(doc: Dict) -> str:
    """构造用于向量化的文本：文档标题（文件名）+ 正文。

    把文档级标题拼进向量，避免短文档（如只有 5 段的"转专业实施办法"）
    在语义检索里被大文档（如 61 段的"学籍管理办法"）在向量相似度上碾压。
    """
    source = doc["metadata"].get("source", "") or doc["metadata"].get("title", "")
    title = Path(source).stem if source else ""
    content = doc["content"]
    return f"{title}\n{content}" if title else content


class ChineseBM25Retriever:
    """中文 BM25 检索器 - jieba 中文分词"""
    def __init__(self, k1=1.5, b=0.75):
        self.k1 = k1
        self.b = b
        self.documents = []
        self.doc_lengths = []
        self.inverted_index = {}
        self.avg_doc_len = 0
        self.initialized = False

    def _tokenize(self, text: str) -> List[str]:
        # jieba 搜索引擎模式分词：保留复合词（如"转专业"整词），过滤空白和单字
        tokens = [t.strip() for t in jieba.cut_for_search(text) if len(t.strip()) >= 2]
        return tokens

    def _compute_idf(self):
        N = len(self.documents)
        idf = {}
        for term, doc_ids in self.inverted_index.items():
            df = len(doc_ids)
            idf[term] = np.log((N - df + 0.5) / (df + 0.5) + 1)
        return idf

    def build(self, documents: List[Dict], incremental=False):
        if not incremental:
            self.documents = documents
            self.doc_lengths = []
            self.inverted_index = {}
        else:
            start_idx = len(self.documents)
            self.documents.extend(documents)

        for doc_idx, doc in enumerate(documents):
            if incremental:
                doc_idx += start_idx
            content = doc["content"]
            metadata = doc["metadata"]
            full_text = content + " " + metadata.get("source", "") + " " + metadata.get("title", "")

            tokens = self._tokenize(full_text)
            self.doc_lengths.append(len(tokens))

            term_freq = {}
            for token in tokens:
                term_freq[token] = term_freq.get(token, 0) + 1

            for term, freq in term_freq.items():
                if term not in self.inverted_index:
                    self.inverted_index[term] = []
                self.inverted_index[term].append((doc_idx, freq))

        self.avg_doc_len = np.mean(self.doc_lengths) if self.doc_lengths else 0
        self.idf = self._compute_idf()
        self.initialized = True
        print(f"BM25索引构建完成，词汇量: {len(self.inverted_index)}")

    def search(self, query: str, k: int = TOP_K, role: str = "student") -> List[Tuple[Dict, float]]:
        if not self.initialized or not self.documents:
            return []

        query_tokens = self._tokenize(query)
        if not query_tokens:
            return []

        scores = {}
        for token in query_tokens:
            if token not in self.inverted_index:
                continue

            idf = self.idf[token]
            for doc_idx, freq in self.inverted_index[token]:
                doc = self.documents[doc_idx]
                perm = doc["metadata"].get("permission", "student")
                if role not in ("teacher", "admin", "super_admin") and perm not in ("student", "public"):
                    continue

                doc_len = self.doc_lengths[doc_idx]
                if doc_len == 0:
                    continue

                tf = freq
                numerator = tf * (self.k1 + 1)
                denominator = tf + self.k1 * (1 - self.b + self.b * doc_len / self.avg_doc_len)
                score = idf * numerator / denominator

                scores[doc_idx] = scores.get(doc_idx, 0) + score

        sorted_results = sorted(scores.items(), key=lambda x: x[1], reverse=True)[:k]

        results = []
        for doc_idx, score in sorted_results:
            doc = self.documents[doc_idx]
            results.append((doc, float(score)))

        return results


class CacheManager:
    def __init__(self, max_size=1000, ttl=3600):
        self.cache = {}
        self.max_size = max_size
        self.ttl = ttl

    def get(self, key: str) -> Optional[List[Tuple[Dict, float]]]:
        if key in self.cache:
            data, timestamp = self.cache[key]
            if time.time() - timestamp < self.ttl:
                return data
            else:
                del self.cache[key]
        return None

    def set(self, key: str, value: List[Tuple[Dict, float]]):
        if len(self.cache) >= self.max_size:
            oldest_key = min(self.cache.keys(), key=lambda k: self.cache[k][1])
            del self.cache[oldest_key]
        self.cache[key] = (value, time.time())

    def clear(self):
        self.cache.clear()


class VectorStore:
    """
    混合检索向量库
    - 语义检索：FAISS + LangChain OllamaEmbeddings (bge-m3, 1024维)
    - 关键词检索：手写中文 BM25Retriever
    - 融合算法：RRF (Reciprocal Rank Fusion)
    - 持久化：faiss.write_index + pickle
    """
    def __init__(self):
        self.index = None
        self.documents: List[Dict] = []
        self.index_path = VECTOR_DIR / "index.faiss"
        self.doc_path = VECTOR_DIR / "docs.pkl"
        self.bm25_path = VECTOR_DIR / "bm25.pkl"
        self.dim = embedder.dim
        self.bm25 = ChineseBM25Retriever()
        self.cache = CacheManager()
        self.use_ivf = False
        self.nlist = 100
        self.nprobe = 10

    def _create_index(self, use_ivf=None):
        if use_ivf is None:
            use_ivf = len(self.documents) > 100
        if use_ivf and len(self.documents) > 100:
            self.use_ivf = True
            quantizer = faiss.IndexFlatIP(self.dim)
            self.nlist = min(100, max(10, len(self.documents) // 100))
            self.index = faiss.IndexIVFFlat(quantizer, self.dim, self.nlist)
            self.index.nprobe = self.nprobe
            print(f"创建 IVF 索引: nlist={self.nlist}, nprobe={self.nprobe}")
        else:
            self.use_ivf = False
            self.index = faiss.IndexFlatIP(self.dim)
            print("创建 Flat 索引")

    def add_documents(self, docs: List[Dict], rebuild=False):
        if not docs:
            return

        if self.index is None or rebuild:
            self._create_index()

        # 分批嵌入，避免一次性发送全部文本导致长时间无响应
        BATCH_SIZE = 50
        total = len(docs)
        all_vectors = []

        for i in range(0, total, BATCH_SIZE):
            batch = docs[i:i + BATCH_SIZE]
            texts = [_embed_text(d) for d in batch]
            vectors = embedder.encode(texts).astype('float32')
            if NORMALIZE_VECTORS:
                faiss.normalize_L2(vectors)
            all_vectors.append(vectors)
            done = min(i + BATCH_SIZE, total)
            print(f"  ⏳ 嵌入进度: {done}/{total} ({done * 100 // total}%)")

        # 合并所有向量
        vectors = np.vstack(all_vectors)

        if self.use_ivf and not self.index.is_trained:
            sample_size = min(1000, len(vectors))
            self.index.train(vectors[:sample_size])
            print("  ✅ IVF 索引训练完成")

        self.index.add(vectors)
        self.documents.extend(docs)
        print(f"向量库新增 {len(docs)} 条，总计 {len(self.documents)} 条")

        print("  🔨 正在构建 BM25 索引...")
        if rebuild or not self.bm25.initialized:
            self.bm25.build(self.documents)
        else:
            self.bm25.build(docs, incremental=True)

        self.cache.clear()

    def _semantic_search(self, query: str, k: int, role: str) -> List[Tuple[Dict, float]]:
        if self.index is None or len(self.documents) == 0:
            return []

        query_vec = embedder.encode([query]).astype('float32')
        if NORMALIZE_VECTORS:
            faiss.normalize_L2(query_vec)
        search_k = k * SEMANTIC_FETCH_MULTIPLIER

        scores, indices = self.index.search(query_vec, search_k)

        seen_indices = set()
        results = []
        for score, idx in zip(scores[0], indices[0]):
            if idx < 0 or idx >= len(self.documents):
                continue

            doc = self.documents[idx]
            perm = doc["metadata"].get("permission", "student")

            if role in ("teacher", "admin", "super_admin") or perm in ("student", "public"):
                if idx not in seen_indices:
                    seen_indices.add(idx)
                    results.append((doc, float(score)))

            if len(results) >= k:
                break

        return results

    def _bm25_search(self, query: str, k: int, role: str) -> List[Tuple[Dict, float]]:
        return self.bm25.search(query, k, role)

    def _rrf_fusion(self, semantic_results: List[Tuple[Dict, float]],
                    bm25_results: List[Tuple[Dict, float]], k: int = TOP_K,
                    semantic_weight: float = 2.0, bm25_weight: float = 1.0) -> List[Tuple[Dict, float]]:
        """加权 RRF 融合：语义检索权重更高，BM25 作为召回补充。

        语义向量通常更准；等权融合会被较弱的关键词信号稀释，
        把语义命中的正确文档挤出 top-k（见 backend/ab_retrieval.py 的 A/B 评测）。
        """
        fused_scores = {}

        for rank, (doc, score) in enumerate(semantic_results):
            doc_key = id(doc)
            fused_scores[doc_key] = fused_scores.get(doc_key, 0) + semantic_weight / (rank + RRF_K)

        for rank, (doc, score) in enumerate(bm25_results):
            doc_key = id(doc)
            fused_scores[doc_key] = fused_scores.get(doc_key, 0) + bm25_weight / (rank + RRF_K)

        doc_map = {id(doc): doc for doc, _ in semantic_results + bm25_results}

        sorted_results = sorted(fused_scores.items(), key=lambda x: x[1], reverse=True)[:k]

        results = []
        for doc_key, score in sorted_results:
            doc = doc_map[doc_key]
            results.append((doc, score))

        return results

    def search(self, query: str, k: int = TOP_K, role: str = "student") -> List[Tuple[Dict, float]]:
        """返回检索结果，保持原有契约（既有调用方无需改动）。"""
        return self.search_with_meta(query, k, role)[0]

    def search_with_meta(self, query: str, k: int = TOP_K,
                         role: str = "student") -> Tuple[List[Tuple[Dict, float]], Dict]:
        """检索并附带观测信息，供链路追踪判断「相关性是否过低」。

        观测信息（语义 top-1 相似度、两路召回命中数、是否融合）必须和结果一起缓存，
        否则缓存命中时 trace 会缺字段，异常标签判定会退化。

        注意：``semantic_top`` 是**余弦相似度**（归一化后的内积，0~1），不是 RRF 融合分
        ——后者量级只有 权重/RRF_K ≈ 0.0x，拿它和阈值比较会永远判为低相关。
        """
        cache_key = f"{query}_{role}_{k}"
        cached = self.cache.get(cache_key)
        if cached:
            return cached

        if self.index is None or len(self.documents) == 0:
            return [], {
                "semantic_top": None, "semantic_hits": 0, "bm25_hits": 0,
                "fused": False, "empty_index": True,
            }

        # 召回过量候选，再按来源去重，保证文件多样性
        fetch_k = k * HYBRID_FETCH_MULTIPLIER
        semantic_results = self._semantic_search(query, fetch_k, role)
        bm25_results = self._bm25_search(query, fetch_k, role)

        fused = bool(semantic_results and bm25_results)
        if not semantic_results:
            raw_results = bm25_results
        elif not bm25_results:
            raw_results = semantic_results
        else:
            raw_results = self._rrf_fusion(semantic_results, bm25_results, fetch_k)

        # 来源多样化：每个文件最多取 MAX_PER_SOURCE 条，剩余按分数补足
        results = self._diversify_sources(raw_results, k, max_per_source=MAX_PER_SOURCE)

        meta = {
            "semantic_top": float(semantic_results[0][1]) if semantic_results else None,
            "semantic_hits": len(semantic_results),
            "bm25_hits": len(bm25_results),
            "fused": fused,
            "empty_index": False,
        }
        payload = (results, meta)
        self.cache.set(cache_key, payload)
        return payload

    def _diversify_sources(self, results, k, max_per_source=2):
        """确保搜索结果中每个来源文件最多出现 max_per_source 次"""
        if not results:
            return []

        by_source = {}
        for doc, score in results:
            source = doc["metadata"].get("source", "unknown")
            if source not in by_source:
                by_source[source] = []
            by_source[source].append((doc, score))

        diversified = []
        for source in by_source:
            diversified.extend(by_source[source][:max_per_source])

        diversified.sort(key=lambda x: x[1], reverse=True)
        return diversified[:k]

    def get_by_source(self, source_query: str, role: str = "student",
                      limit: int = 5) -> List[Tuple[Dict, float]]:
        """按文件名（支持部分匹配）取回文档片段，供 Agent 深入阅读。"""
        results = []
        needle = source_query.strip().lower()
        for doc in self.documents:
            perm = doc["metadata"].get("permission", "student")
            if role not in ("teacher", "admin", "super_admin") and perm not in ("student", "public"):
                continue
            source = doc["metadata"].get("source", "")
            if needle and needle not in source.lower() and needle not in Path(source).stem.lower():
                continue
            results.append((doc, 1.0))
            if len(results) >= limit:
                break
        return results

    def list_sources(self, role: str = "student", keyword: str = "") -> List[str]:
        """列出当前角色可见的文档文件名。"""
        sources = []
        for doc in self.documents:
            perm = doc["metadata"].get("permission", "student")
            if role not in ("teacher", "admin", "super_admin") and perm not in ("student", "public"):
                continue
            source = doc["metadata"].get("source", "")
            if keyword and keyword.lower() not in source.lower():
                continue
            if source and source not in sources:
                sources.append(source)
        return sources

    def save(self):
        if self.index is not None:
            faiss.write_index(self.index, str(self.index_path))

        with open(self.doc_path, 'wb') as f:
            pickle.dump(self.documents, f)

        with open(self.bm25_path, 'wb') as f:
            pickle.dump({
                'documents': self.bm25.documents,
                'doc_lengths': self.bm25.doc_lengths,
                'inverted_index': self.bm25.inverted_index,
                'avg_doc_len': self.bm25.avg_doc_len,
                'idf': self.bm25.idf,
                'k1': self.bm25.k1,
                'b': self.bm25.b
            }, f)

        print("向量库已保存")

    def load(self):
        if self.index_path.exists():
            self.index = faiss.read_index(str(self.index_path))
            self.use_ivf = isinstance(self.index, faiss.IndexIVFFlat)
            if self.use_ivf:
                self.nlist = self.index.nlist
                self.index.nprobe = self.nprobe

        if self.doc_path.exists():
            with open(self.doc_path, 'rb') as f:
                self.documents = pickle.load(f)

        if self.bm25_path.exists():
            with open(self.bm25_path, 'rb') as f:
                bm25_data = pickle.load(f)
                self.bm25.documents = bm25_data['documents']
                self.bm25.doc_lengths = bm25_data['doc_lengths']
                self.bm25.inverted_index = bm25_data['inverted_index']
                self.bm25.avg_doc_len = bm25_data['avg_doc_len']
                self.bm25.idf = bm25_data['idf']
                self.bm25.k1 = bm25_data['k1']
                self.bm25.b = bm25_data['b']
                self.bm25.initialized = True
        elif self.documents:
            # BM25 索引文件缺失（如分词方式变更导致），从已有文档重建
            print("[REBUILD] BM25 索引缺失，用 jieba 分词重建...")
            self.bm25.build(self.documents)

        print(f"向量库已加载: {len(self.documents)} 条文档, BM25词汇量: {len(self.bm25.inverted_index)}")


vector_store = VectorStore()
