"""
真实检索评测 —— 基于知识库内容、不泄露答案标准

与 ab_retrieval.py 的区别：
  - 题目是「换说法」的自然问法，题干里不出现标准文档名的关键词，
    检索必须靠语义理解才能映射到正确文档（非泄露评测）。
  - 标准答案（doc 字段）由人工根据知识库正文标注，指「该题应当召回的文档」。
  - 覆盖学生可访问（perm=student）的常见主题，难度适中。

口径：
  - hit@k：标准答案文档名（doc 关键字）是否出现在 top-k 返回文档的文件名里。
  - MRR：首个命中来源的倒数排名均值（越接近 1 越好）。
  - 自动自检：题干归一化后若包含 doc 关键字 → 判为「泄露题」，会在报告里标出。

用法：
  py -3.11 backend/real_eval.py
  py -3.11 backend/real_eval.py --out r.json
"""
import sys
import time
import json
import re
import argparse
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

from backend.services.vector_store import vector_store  # noqa: E402


# ============ 评测集：题目 → 标准答案文档关键字 ============
# doc 字段是「应当召回的文档」文件名里能唯一识别的关键字，
# 且【不】出现在题干里（脚本会自动校验）。
QUESTIONS = [
    # —— 转专业 ——
    ("我想换到另一个专业读，需要满足哪些条件？", "转专业"),
    ("大二了还能申请换个专业吗？", "转专业"),
    # —— 学籍 ——
    ("身体原因想暂时休学，手续要去哪里办？", "学籍"),
    ("休学后想回来继续上课，要找哪个部门办复学？", "学籍"),
    # —— 学士学位 ——
    ("毕业的时候拿不到学位证，一般是什么原因？", "学士学位"),
    ("受过处分会不会影响最后拿学位？", "学士学位"),
    # —— 课程考核 ——
    ("期末考试挂科了，还有补考的机会吗？", "课程考核"),
    ("考试的时候作弊被发现了，会怎么处理？", "课程考核"),
    # —— 教材 ——
    ("上课用的教材是自己买，还是学校统一安排？", "教材"),
    # —— 毕业论文 ——
    ("毕业设计论文要做到什么程度才算合格？", "毕业论文"),
    # —— 实习实训 ——
    ("学校会统一安排到外面的单位实习吗？", "实习实训"),
    # —— 创新创业 ——
    ("在校期间想做创业项目，学校有资金支持吗？", "创新创业"),
    # —— 学科竞赛 ——
    ("参加学科比赛拿了奖，学校会有什么奖励？", "学科竞赛"),
    # —— 奖励表彰 ——
    ("想评奖学金，主要看哪些方面的表现？", "奖励表彰"),
    ("优秀学生、三好学生这些荣誉是怎么评选的？", "奖励表彰"),
    # —— 综合素质测评 ——
    ("综测的分数是怎么算出来的？", "综合素质测评"),
    # —— 食堂 ——
    ("学校食堂几点开门、几点关门？", "食堂"),
    ("食堂的食品安全有人监督吗？", "食堂"),
    # —— 入党 ——
    ("在大学里想入党，需要走哪些流程？", "发展党员"),
    # —— 学业预警 ——
    ("成绩不达标会被学校约谈或者提醒吗？", "学业预警"),
    # —— 第二课堂 ——
    ("除了上课，学校还要求参加哪些课外活动？", "第二课堂"),
    # —— 辅修 ——
    ("可以同时修两个专业、拿两个学位吗？", "辅修"),
    # —— 通识选修 ——
    ("选修课要修够多少学分才能毕业？", "通识选修"),
    # —— 晚自习 ——
    ("大一新生晚上必须去教室上自习吗？", "晚自习"),
    # —— 实验室开放 ——
    ("课余时间学生能自己去实验室做实验吗？", "实验室"),
    # —— 课外成果学分认定 ——
    ("做完大创项目，能换算成课程学分吗？", "课外学习成果"),
]


def _norm(s: str) -> str:
    return re.sub(r'[^一-龥a-zA-Z0-9]', '', s or "")


def check_leak(questions):
    """返回泄露题列表：题干里出现了标准答案关键字"""
    leaks = []
    for q, doc in questions:
        qn, dn = _norm(q), _norm(doc)
        if dn and dn in qn:
            leaks.append((q, doc))
    return leaks


def _hit(sources_norm, doc_key):
    dn = _norm(doc_key)
    return any(dn in s for s in sources_norm)


def _mrr(sources_norm, doc_key):
    dn = _norm(doc_key)
    for i, s in enumerate(sources_norm):
        if dn in s:
            return 1.0 / (i + 1)
    return 0.0


def run_method(name, func, questions, role):
    per_k = {1: 0, 3: 0, 5: 0, 8: 0}
    mrr_sum = 0.0
    total_time = 0.0
    misses = []
    n = len(questions)

    for q, doc in questions:
        t0 = time.time()
        results = func(q, k=8, role=role)
        total_time += time.time() - t0

        sources = [_norm(r[0]["metadata"]["source"]) for r in results]
        mrr_sum += _mrr(sources, doc)
        for k in per_k:
            if _hit(sources[:k], doc):
                per_k[k] += 1
        if not _hit(sources, doc):
            misses.append((q, doc,
                           [Path(r[0]["metadata"]["source"]).stem for r in results[:3]]))

    return {
        "hit": per_k,
        "total": n,
        "mrr": mrr_sum / n,
        "avg_ms": round(total_time / n * 1000, 1),
        "misses": misses,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=str, default="")
    ap.add_argument("--role", type=str, default="student")
    args = ap.parse_args()

    # 泄露自检
    leaks = check_leak(QUESTIONS)
    print("=" * 70)
    print("真实检索评测报告（非泄露，基于知识库内容）")
    print("=" * 70)
    print(f"题目数 : {len(QUESTIONS)}")
    print(f"角色   : {args.role}")
    print(f"泄露自检: {'❌ 发现 ' + str(len(leaks)) + ' 道泄露题' if leaks else '✅ 全部通过（题干不含答案关键字）'}")
    for q, doc in leaks:
        print(f"    [泄露] {q}  →  {doc}")

    print("\n加载知识库...")
    vector_store.load()
    print(f"知识库 {len(vector_store.documents)} 条片段\n")

    methods = [
        ("语义(FAISS)", vector_store._semantic_search),
        ("关键词(BM25)", vector_store._bm25_search),
        ("混合(RRF)",   vector_store.search),
    ]

    results = {}
    for name, func in methods:
        results[name] = run_method(name, func, QUESTIONS, args.role)

    print(f"{'方法':<14}{'hit@1':<10}{'hit@3':<10}{'hit@5':<10}{'hit@8':<16}{'MRR':<10}{'耗时'}")
    print("-" * 70)
    for name, r in results.items():
        n = r["total"]
        h = r["hit"]
        print(f"{name:<14}{h[1]/n*100:>5.1f}%  {h[3]/n*100:>5.1f}%  "
              f"{h[5]/n*100:>5.1f}%  {h[8]}/{n} ({h[8]/n*100:.1f}%)  "
              f"{r['mrr']:.4f}   {r['avg_ms']}ms")
    print("=" * 70)

    # 打印混合检索未命中的题（便于复盘）
    print("\n混合(RRF) 未命中的题：")
    if results["混合(RRF)"]["misses"]:
        for q, doc, top3 in results["混合(RRF)"]["misses"]:
            print(f"  ✗ {q}  期望={doc}")
            print(f"       top3: {top3}")
    else:
        print("  （全部命中）")

    if args.out:
        payload = {
            "role": args.role,
            "total": len(QUESTIONS),
            "leak_check": {"violations": len(leaks)},
            "summary": {n: {kk: vv for kk, vv in r.items() if kk != "misses"}
                        for n, r in results.items()},
            "misses": {n: r["misses"] for n, r in results.items()},
            "questions": QUESTIONS,
        }
        with open(args.out, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        print(f"\n结果已导出: {args.out}")


if __name__ == "__main__":
    main()
