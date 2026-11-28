"""
重建向量索引 —— 用新的嵌入文本（文档标题+正文）和新的分词器
重新构建 FAISS 索引 + BM25 索引，并持久化。

不改动知识库原始文档（不重新解析），直接复用已解析好的 docs.pkl 片段，
只重新做向量化和分词，速度快。

用法：
    py -3.11 backend/rebuild_index.py
"""
import sys
import pickle
from pathlib import Path

if sys.platform == "win32":
    import io
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8',
                                  errors='replace', line_buffering=True)
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding='utf-8',
                                  errors='replace', line_buffering=True)

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.config import VECTOR_DIR  # noqa: E402
from backend.services.vector_store import vector_store  # noqa: E402
from backend.services.answer_cache import answer_cache  # noqa: E402


def main():
    docs_path = VECTOR_DIR / "docs.pkl"
    if not docs_path.exists():
        print(f"找不到 {docs_path}，请先运行 backend/init_knowledge.py 生成文档片段。")
        return

    with open(docs_path, "rb") as f:
        docs = pickle.load(f)
    print(f"读取到 {len(docs)} 条文档片段，开始重新向量化 + 重建索引...\n")

    # 必须先清空内存中的旧文档，否则 add_documents 会把旧片段再写一遍
    vector_store.documents = []
    vector_store.index = None
    vector_store.bm25.initialized = False
    vector_store.add_documents(docs, rebuild=True)
    vector_store.save()
    answer_cache.clear()
    print("\n重建完成，回答缓存已清空。")


if __name__ == "__main__":
    main()
