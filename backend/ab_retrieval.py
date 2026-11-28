"""
检索 A/B 评测 —— 语义(FAISS) vs 关键词(BM25) vs 混合(RRF)

从知识库真实文件名生成约 80 道测试题，覆盖 5 类题型：
  直白 / 近义 / 口语 / 反问 / 多跳
每道题都带「预期来源关键词」，用来客观计算检索命中率（不依赖 LLM）。

三种检索通道对比：
  - 语义   ：vector_store._semantic_search   (FAISS + bge-m3 向量)
  - 关键词 ：vector_store._bm25_search       (手写中文 BM25 + jieba)
  - 混合   ：vector_store.search             (语义 + BM25 + RRF + 来源多样化)

用法：
  py -3.11 backend/ab_retrieval.py              # 默认 top-k=8
  py -3.11 backend/ab_retrieval.py --k 10       # 自定义 top-k
  py -3.11 backend/ab_retrieval.py --out r.json # 导出完整结果 JSON

口径（引用数字前务必理解）：
  - hit@k：预期来源关键词是否出现在 top-k 返回文档的文件名里。
      单主题 = 命中其一即可；多跳 = 两个来源都必须命中。
  - MRR：首个命中来源的倒数排名均值（越接近 1 越好），比命中率更敏感，
      能反映「正确答案排第几」，而不仅是「在不在 top-k 里」。
  - 这些指标衡量的是「检索是否找对了文档」，不是答案语义准确性。
"""
import sys
import time
import json
import re
import argparse
from pathlib import Path

# Windows 控制台强制 UTF-8（否则中文乱码）
if sys.platform == "win32":
    import io
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8',
                                  errors='replace', line_buffering=True)
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding='utf-8',
                                  errors='replace', line_buffering=True)

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.services.vector_store import vector_store  # noqa: E402


# ==================== 题型模板 ====================
# 每个主题(key)有：匹配关键词 key、题目里展示的名称 label、近义说法 syn
# key 必须能匹配到知识库真实文件名（生成时会校验，匹配不到就跳过）
TOPICS = [
    ("学籍",       "学籍",       "学生档案"),
    ("转专业",     "转专业",     "换专业"),
    ("学士学位",   "学士学位",   "学位授予"),
    ("课程考核",   "课程考核",   "期末考"),
    ("教材",       "教材",       "课本"),
    ("毕业论文",   "毕业论文",   "毕业设计"),
    ("实验教学",   "实验教学",   "实验课"),
    ("教学事故",   "教学事故",   "教学差错"),
    ("听评课",     "听评课",     "听课评课"),
    ("奖励表彰",   "奖励表彰",   "评奖评优"),
    ("创新创业",   "创新创业",   "大创"),
    ("学科竞赛",   "学科竞赛",   "学科比赛"),
    ("实习实训",   "实习实训",   "顶岗实习"),
    ("课程建设",   "课程建设",   "课程体系"),
    ("教学工作规范", "教学规范",  "教学要求"),
    ("食堂",       "食堂",       "餐厅"),
    ("发展党员",   "发展党员",   "入党"),
    ("综合素质测评", "综合素质测评", "综测"),
]

# 多跳题：引用两个主题（用 TOPICS 下标），两个来源都要召回
MULTI_HOP = [
    (1, 0),    # 转专业 + 学籍
    (3, 2),    # 课程考核 + 学士学位
    (5, 2),    # 毕业论文 + 学士学位
    (11, 10),  # 学科竞赛 + 创新创业
    (9, 17),   # 奖励表彰 + 综合素质测评
    (7, 14),   # 教学事故 + 教学规范
    (6, 13),   # 实验教学 + 课程建设
    (12, 3),   # 实习实训 + 课程考核
]


def _norm(s: str) -> str:
    """仅保留中文/字母/数字，用于子串匹配"""
    return re.sub(r'[^一-龥a-zA-Z0-9]', '', s or "")


def build_questions(source_names):
    """根据 TOPICS + MULTI_HOP 生成题目，并校验预期来源真实存在"""
    sources_norm = [_norm(s) for s in source_names]

    questions = []
    skipped = []

    for key, label, syn in TOPICS:
        key_norm = _norm(key)
        if not any(key_norm in s for s in sources_norm):
            skipped.append(key)
            continue
        questions.append({"type": "直白", "question": f"{label}需要满足什么条件？",
                          "expected": [key]})
        questions.append({"type": "近义", "question": f"{syn}方面有什么要求？",
                          "expected": [key]})
        questions.append({"type": "口语", "question": f"诶，问一下{label}这个事儿，到底咋弄啊？",
                          "expected": [key]})
        questions.append({"type": "反问", "question": f"{label}是不是挺麻烦的？想先了解一下",
                          "expected": [key]})

    for i1, i2 in MULTI_HOP:
        k1, l1, _ = TOPICS[i1]
        k2, l2, _ = TOPICS[i2]
        if not any(_norm(k1) in s for s in sources_norm) or \
           not any(_norm(k2) in s for s in sources_norm):
            skipped.append(f"{k1}+{k2}")
            continue
        questions.append({"type": "多跳", "question": f"{l1}和{l2}分别需要满足什么条件？",
                          "expected": [k1, k2]})

    return questions, skipped


def _hit(sources_norm, expected):
    """单主题：命中其一；多跳：全部命中"""
    if len(expected) == 1:
        k = _norm(expected[0])
        return any(k in s for s in sources_norm)
    return all(any(_norm(k) in s for s in sources_norm) for k in expected)


def _mrr(sources_norm, expected):
    """MRR：需要的最靠后那个来源的倒数排名；单主题即首个命中来源"""
    ranks = []
    for k in expected:
        k_norm = _norm(k)
        found = False
        for i, s in enumerate(sources_norm):
            if k_norm in s:
                ranks.append(i + 1)  # 1-based rank
                found = True
                break
        if not found:
            return 0.0
    # 多跳取最靠后的排名（因为两个都要）
    return 1.0 / max(ranks) if ranks else 0.0


def run_method(name, func, questions, k, role):
    """对某一检索通道跑全部题目，返回 (每题结果, 汇总)"""
    hits = 0
    mrr_sum = 0.0
    total_time = 0.0
    per = {}

    for q in questions:
        t0 = time.time()
        results = func(q["question"], k=k, role=role)
        total_time += time.time() - t0

        sources = [_norm(r[0]["metadata"]["source"]) for r in results]
        hit = _hit(sources, q["expected"])
        mrr = _mrr(sources, q["expected"])
        hits += hit
        mrr_sum += mrr

        per.setdefault(q["type"], {"total": 0, "hit": 0})
        per[q["type"]]["total"] += 1
        per[q["type"]]["hit"] += hit

    n = len(questions)
    return {
        "per_question": per,
        "hit": hits,
        "total": n,
        "hit_rate": hits / n if n else 0,
        "mrr": mrr_sum / n if n else 0,
        "avg_ms": round(total_time / n * 1000, 1) if n else 0,
    }


def print_report(questions, results, k):
    line = "=" * 66
    print(line)
    print("检索 A/B 评测报告")
    print(line)
    print(f"题目总数 : {len(questions)}")
    print(f"top-k    : {k}")
    print()
    print(f"{'方法':<14}{'命中率':<20}{'MRR':<10}{'平均耗时'}")
    print("-" * 66)
    for name, r in results.items():
        print(f"{name:<14}{r['hit']}/{r['total']} ({r['hit_rate']*100:.1f}%)"
              f"{'':<4}{r['mrr']:.4f}    {r['avg_ms']}ms")
    print(line)

    # 分题型命中率
    types = ["直白", "近义", "口语", "反问", "多跳"]
    print("\n分题型命中率：")
    header = f"{'题型':<8}{'题数':<6}" + "".join(
        f"{name:<14}" for name in results)
    print(header)
    print("-" * 66)
    for t in types:
        if not any(t in r["per_question"] for r in results.values()):
            continue
        total = next(r["per_question"][t]["total"]
                     for r in results.values() if t in r["per_question"])
        row = f"{t:<8}{total:<6}"
        for name, r in results.items():
            p = r["per_question"].get(t)
            hit = p["hit"] if p else 0
            row += f"{hit}/{total:<12}"
        print(row)
    print(line)


def main():
    ap = argparse.ArgumentParser(description="检索 A/B 评测")
    ap.add_argument("--k", type=int, default=8, help="top-k，默认 8")
    ap.add_argument("--out", type=str, default="", help="导出 JSON 路径")
    ap.add_argument("--role", type=str, default="student",
                    help="权限角色 student/teacher，默认 student")
    args = ap.parse_args()

    # 加载知识库
    print("加载知识库...")
    vector_store.load()

    # 提取真实文件名（去重保序），供生成题目时校验预期来源
    source_names = list(dict.fromkeys(
        d["metadata"].get("source", "") for d in vector_store.documents))
    print(f"知识库 {len(vector_store.documents)} 条片段，"
          f"{len(source_names)} 个文件\n")

    # 生成题目
    questions, skipped = build_questions(source_names)
    if skipped:
        print(f"[跳过 {len(skipped)} 个未匹配到文件的主题: {skipped}]\n")
    print(f"生成 {len(questions)} 道测试题\n")

    if not questions:
        print("没有可用题目，退出。")
        return

    # 三种通道 A/B
    methods = [
        ("语义(FAISS)", vector_store._semantic_search),
        ("关键词(BM25)", vector_store._bm25_search),
        ("混合(RRF)",   vector_store.search),
    ]
    results = {}
    for name, func in methods:
        results[name] = run_method(name, func, questions, args.k, args.role)

    print_report(questions, results, args.k)

    if args.out:
        payload = {
            "k": args.k,
            "role": args.role,
            "total_questions": len(questions),
            "summary": {n: {kk: vv for kk, vv in r.items()
                            if kk != "per_question"}
                        for n, r in results.items()},
            "questions": questions,
        }
        with open(args.out, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        print(f"\n结果已导出: {args.out}")


if __name__ == "__main__":
    main()
