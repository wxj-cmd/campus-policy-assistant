"""
评测脚本 —— 量化 RAG 系统的检索命中率与回答准确率

用法：
    python backend/eval.py                    # 全量评测（检索 + LLM 回答）
    python backend/eval.py --no-llm           # 只测检索命中率（快，不调 LLM）
    python backend/eval.py --limit 5          # 只跑前 5 条
    python backend/eval.py --json report.json # 结果导出为 JSON

评测口径（务必理解后再对外引用数字）：
- 检索命中率：返回文档的「来源文件名」里是否包含期望来源关键词（最客观、不依赖 LLM）
- 回答关键词命中率：LLM 回答文本里是否包含期望关键词（至少命中一个即算正确）
  注意：这是「关键词命中」口径，不等于人工语义准确率。
  想提升区分度，请把 expected_keywords 换成文档中的具体条款词（如 "30%"、"一、二年级"）。
"""
import sys
import time
import re
import json
import asyncio
import argparse
from pathlib import Path

# Windows 控制台强制 UTF-8 + 行缓冲（否则重定向到文件时看不到中间进度）
if sys.platform == "win32":
    import io
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace', line_buffering=True)
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding='utf-8', errors='replace', line_buffering=True)

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.services.vector_store import vector_store
from backend.services.llm import llm, AnswerCleaner

# ==================== 评测用例 ====================
# question:          用户问题
# role:              提问角色（student / teacher），决定检索权限范围
# expected_sources:  期望命中的「来源文件名关键词」列表（任意一个命中即可）
# expected_keywords: 期望回答中出现的「关键词」列表（任意一个命中即可，可为空跳过回答评测）
# category:          业务分类，用于分组统计
EVAL_CASES = [
    # ---- 学籍 ----
    {"category": "学籍", "role": "student", "question": "学生学籍是怎么管理的？",
     "expected_sources": ["学籍管理办法"], "expected_keywords": ["学籍"]},
    {"category": "学籍", "role": "student", "question": "转专业需要满足什么条件？",
     "expected_sources": ["转专业"], "expected_keywords": ["转专业"]},
    {"category": "学籍", "role": "student", "question": "学士学位授予有什么要求？",
     "expected_sources": ["学士学位"], "expected_keywords": ["学士学位"]},
    # ---- 奖助 ----
    {"category": "奖助", "role": "student", "question": "学生奖励和表彰是怎么评定的？",
     "expected_sources": ["学生奖励表彰"], "expected_keywords": ["奖励"]},
    # ---- 教务 ----
    {"category": "教务", "role": "student", "question": "课程考核是怎么规定的？",
     "expected_sources": ["课程考核"], "expected_keywords": ["考核"]},
    {"category": "教务", "role": "student", "question": "毕业论文或毕业设计怎么管理？",
     "expected_sources": ["毕业论文"], "expected_keywords": ["毕业论文"]},
    {"category": "教务", "role": "student", "question": "教材是怎么选用和建设的？",
     "expected_sources": ["教材"], "expected_keywords": ["教材"]},
    # ---- 竞赛科研 ----
    {"category": "竞赛科研", "role": "student", "question": "大学生创新创业训练计划项目怎么申报？",
     "expected_sources": ["创新创业"], "expected_keywords": ["创新创业"]},
    # ---- 教师 / 教学 ----
    {"category": "教学", "role": "teacher", "question": "实验教学是怎么管理的？",
     "expected_sources": ["实验教学"], "expected_keywords": ["实验"]},
    {"category": "教学", "role": "teacher", "question": "教学事故是怎么认定和处理的？",
     "expected_sources": ["教学事故"], "expected_keywords": ["教学事故"]},
    {"category": "教学", "role": "teacher", "question": "课堂教学听评课是怎么管理的？",
     "expected_sources": ["听评课"], "expected_keywords": ["听评课"]},
]


def _norm(s: str) -> str:
    """规范化：去除空格、标点等特殊字符，仅保留中文/字母/数字，便于子串匹配"""
    return re.sub(r'[^一-龥a-zA-Z0-9]', '', s or "")


def _source_hit(expected_sources: list, contexts: list) -> bool:
    """检索命中：任意一个期望来源关键词出现在返回文档的文件名中"""
    if not expected_sources:
        return True
    sources = [_norm(c["metadata"].get("source", "")) for c in contexts]
    return any(_norm(exp) in s for exp in expected_sources for s in sources)


def _answer_hit(expected_keywords: list, answer: str) -> (bool, list):
    """回答命中：返回 (是否至少命中一个, 命中的关键词列表)"""
    if not expected_keywords:
        return False, []
    norm_answer = _norm(answer)
    hit = [k for k in expected_keywords if _norm(k) in norm_answer]
    return len(hit) > 0, hit


async def _generate_answer(question: str, contexts: list) -> str:
    """走快速 RAG 通道：流式生成回答并清洗"""
    full = ""
    async for token in llm.chat(question, contexts):
        full += token
    return AnswerCleaner.clean(full)


async def run_case(case: dict, use_llm: bool) -> dict:
    """跑单个用例，返回评测结果"""
    question = case["question"]
    role = case.get("role", "student")
    result = {"question": question, "category": case.get("category", ""), "role": role}

    # 1. 检索
    t0 = time.time()
    results = vector_store.search(question, k=10, role=role)
    contexts = [r[0] for r in results]
    result["retrieval_time"] = round(time.time() - t0, 3)

    result["sources_found"] = [c["metadata"].get("source", "") for c in contexts[:5]]
    result["source_hit"] = _source_hit(case.get("expected_sources", []), contexts)

    # 2. 生成回答（可选）
    if use_llm:
        t0 = time.time()
        try:
            answer = await _generate_answer(question, contexts)
            result["answer"] = answer
            result["answer_error"] = ""
        except Exception as e:
            answer = ""
            result["answer"] = ""
            result["answer_error"] = str(e)[:120]
        result["generation_time"] = round(time.time() - t0, 3)

        hit, hit_kw = _answer_hit(case.get("expected_keywords", []), answer)
        result["answer_hit"] = hit
        result["hit_keywords"] = hit_kw
        result["total_keywords"] = len(case.get("expected_keywords", []))
    else:
        result["answer_hit"] = None  # 未评测
        result["generation_time"] = 0.0

    return result


def summarize(results: list) -> dict:
    """汇总统计"""
    total = len(results)
    src_total = sum(1 for r in results if r["source_hit"])
    ans_evaled = [r for r in results if r.get("answer_hit") is not None]
    ans_total = sum(1 for r in ans_evaled if r["answer_hit"])

    avg_retrieval = sum(r["retrieval_time"] for r in results) / total if total else 0
    gen_evals = [r for r in results if r.get("generation_time", 0) > 0]
    avg_gen = sum(r["generation_time"] for r in gen_evals) / len(gen_evals) if gen_evals else 0

    summary = {
        "total": total,
        "source_hit": src_total,
        "source_hit_rate": round(src_total / total * 100, 1) if total else 0,
        "answer_hit": ans_total,
        "answer_evaled": len(ans_evaled),
        "answer_hit_rate": round(ans_total / len(ans_evaled) * 100, 1) if ans_evaled else 0,
        "avg_retrieval_time": round(avg_retrieval, 3),
        "avg_generation_time": round(avg_gen, 3),
        "avg_total_time": round(avg_retrieval + avg_gen, 3),
    }
    return summary


def print_report(results: list, summary: dict, use_llm: bool):
    """打印可读报告"""
    line = "=" * 60
    print(line)
    print("RAG 系统评测报告")
    print(line)
    print(f"用例总数          : {summary['total']}")
    print(f"检索命中率        : {summary['source_hit']}/{summary['total']} "
          f"({summary['source_hit_rate']}%)")
    if use_llm:
        print(f"回答关键词命中率  : {summary['answer_hit']}/{summary['answer_evaled']} "
              f"({summary['answer_hit_rate']}%)")
    print(f"平均检索耗时      : {summary['avg_retrieval_time']}s")
    if use_llm:
        print(f"平均生成耗时      : {summary['avg_generation_time']}s")
        print(f"平均端到端耗时    : {summary['avg_total_time']}s")
    print(line)

    # 按分类分组
    by_cat = {}
    for r in results:
        by_cat.setdefault(r["category"] or "其他", []).append(r)
    print("按分类统计：")
    for cat, items in by_cat.items():
        s_hit = sum(1 for r in items if r["source_hit"])
        a_ev = [r for r in items if r.get("answer_hit") is not None]
        a_hit = sum(1 for r in a_ev if r["answer_hit"])
        print(f"  {cat:8s} 检索 {s_hit}/{len(items)}  回答 {a_hit}/{len(a_ev)}")
    print(line)

    # 失败明细
    misses = [r for r in results if not r["source_hit"] or r.get("answer_hit") is False]
    if misses:
        print("未达标用例：")
        for r in misses:
            flag = []
            if not r["source_hit"]:
                flag.append("检索未命中")
            if r.get("answer_hit") is False:
                flag.append(f"关键词未命中(命中 {r.get('hit_keywords', [])}/{r.get('total_keywords', 0)})")
            if r.get("answer_error"):
                flag.append(f"生成错误: {r['answer_error']}")
            print(f"  - [{r['category']}] {r['question']}  -> {'; '.join(flag)}")
    print(line)


async def main():
    parser = argparse.ArgumentParser(description="RAG 系统评测")
    parser.add_argument("--no-llm", action="store_true", help="只测检索命中率，不调 LLM")
    parser.add_argument("--limit", type=int, default=0, help="只跑前 N 条用例")
    parser.add_argument("--json", type=str, default="", help="导出 JSON 报告路径")
    args = parser.parse_args()

    # 加载知识库
    print("加载知识库...")
    vector_store.load()
    print(f"知识库共 {len(vector_store.documents)} 条文档片段\n")

    cases = EVAL_CASES[:args.limit] if args.limit > 0 else EVAL_CASES
    results = []
    for i, case in enumerate(cases, 1):
        r = await run_case(case, use_llm=not args.no_llm)
        results.append(r)
        status = "✅" if r["source_hit"] else "❌"
        print(f"[{i}/{len(cases)}] {status} {case['question']}  "
              f"(检索 {r['retrieval_time']}s)")
        if not args.no_llm:
            if r.get("answer_error"):
                print(f"         ⚠️  生成失败: {r['answer_error']}")
            elif r.get("answer_hit") is False:
                print(f"         ❌ 关键词未命中: {r.get('hit_keywords', [])}")

    summary = summarize(results)
    print()
    print_report(results, summary, use_llm=not args.no_llm)

    if args.json:
        payload = {"summary": summary, "results": results}
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        print(f"报告已导出: {args.json}")


if __name__ == "__main__":
    asyncio.run(main())
