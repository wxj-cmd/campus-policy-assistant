"""从 zsk/ 原始文档全量重建知识库索引。

默认采用全量重建而非增量追加，避免重复运行导致文档片段翻倍。
运行前请确认 zsk/ 中已经清理掉重复/过期版本。
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.services.parser import parser
from backend.services.vector_store import vector_store
from backend.services.answer_cache import answer_cache

KNOWLEDGE_FOLDER = ROOT / "zsk"


def batch_import(folder_path):
    folder = Path(folder_path)
    if not folder.exists():
        print(f"文件夹不存在 -> {folder}")
        return

    docs = parser.batch_parse_folder(str(folder))
    if not docs:
        print("未读取到有效文档内容")
        return

    # 全量重建：先清空内存索引状态，再写入解析结果
    vector_store.documents = []
    vector_store.index = None
    vector_store.bm25.initialized = False
    vector_store.add_documents(docs, rebuild=True)
    vector_store.save()
    answer_cache.clear()
    print(f"知识库重建完成，共 {len(vector_store.documents)} 条片段，缓存已清空")


if __name__ == "__main__":
    print("=" * 50)
    print("全量重建知识库索引")
    print("=" * 50)
    batch_import(KNOWLEDGE_FOLDER)
