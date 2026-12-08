"""越界阈值校准：用标注集实测语义 top-1 分布，选出阈值。

为什么需要这个脚本
------------------
`OUT_OF_SCOPE_SEMANTIC_SCORE` 如果拍脑袋定（比如 0.45），会同时放行"天气"这类
校外问题——实测问天气仍召回 10 条、相似度 0.551。必须用数据定：把库内
标注题与库外问题各跑一遍，看两簇分布能不能分开，再选阈值。

判据优先保证「不误拒」：先要求库内问题被误判越界的数量为 0（FPR=0），
在此前提下最大化库外问题的拦截率（TPR）。宁可多答一句"未明确说明"，
也不能把真问题拒掉。

用法：
    python experiments/calibrate_scope.py
输出：
    experiments/results/scope_calibration.json
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.config import FAST_RAG_TOP_K  # noqa: E402
from backend.services.intent import OutOfScopeDetector  # noqa: E402
from backend.services.intent.preprocess import InputPreprocessor  # noqa: E402
from backend.services.rule_loader import load_intent_rules  # noqa: E402
from backend.services.vector_store import vector_store  # noqa: E402

GOLD = ROOT / "experiments" / "gold_set.json"
OUT_JSON = ROOT / "experiments" / "results" / "scope_calibration.json"

# 库外问题：日常闲聊、通用知识、生活服务、其他专业领域，都不属于校内政策
OUT_OF_SCOPE_QUESTIONS = [
    "今天攀枝花的天气怎么样",
    "帮我写一段Python代码",
    "学校附近有什么好吃的",
    "推荐几部好看的电影",
    "股票明天会涨吗",
    "你怎么看昨晚的足球比赛",
    "帮我翻译一下这段话",
    "你能讲个笑话吗",
    "中国的首都是哪里",
    "1加1等于几",
    "怎么用excel做数据透视表",
    "附近有酒店推荐吗",
    "你是谁开发的",
    "明天是几月几号",
]


def top_semantic(query: str, role: str) -> float:
    results, meta = vector_store.search_with_meta(query, k=FAST_RAG_TOP_K, role=role)
    if meta.get("empty_index"):
        raise SystemExit("向量库未加载：脚本必须先调用 vector_store.load()")
    score = meta.get("semantic_top")
    if score is None:
        # 语义通道没召回（极短/全是停用词），按 0 计，等价于"最不相关"
        return 0.0
    return float(score)


def main() -> None:
    print("加载向量库...")
    vector_store.load()
    if not vector_store.documents:
        raise SystemExit("向量库为空，请先运行索引构建")
    print(f"向量库已加载：{len(vector_store.documents)} 条切片")

    rules = load_intent_rules()
    pre = InputPreprocessor(rules)
    gold = json.loads(GOLD.read_text(encoding="utf-8"))

    in_scope = []
    for case in gold["cases"]:
        cleaned = pre.clean_noise(case["question"])
        in_scope.append({
            "id": case["id"],
            "question": case["question"],
            "role": case.get("role", "student"),
            "score": round(top_semantic(cleaned, case.get("role", "student")), 4),
        })

    out_scope = [
        {"question": q, "score": round(top_semantic(pre.clean_noise(q), "student"), 4)}
        for q in OUT_OF_SCOPE_QUESTIONS
    ]

    in_scores = sorted(item["score"] for item in in_scope)
    out_scores = sorted(item["score"] for item in out_scope)

    print("\n=== 库内（gold set）语义 top-1，升序 ===")
    for item in sorted(in_scope, key=lambda x: x["score"]):
        print(f"  {item['score']:.3f}  {item['id']}  {item['question'][:30]}")

    print("\n=== 库外语义 top-1，降序 ===")
    for item in sorted(out_scope, key=lambda x: -x["score"]):
        print(f"  {item['score']:.3f}  {item['question'][:30]}")

    print(f"\n库内 min={in_scores[0]:.3f} p10={in_scores[len(in_scores)//10]:.3f} "
          f"median={in_scores[len(in_scores)//2]:.3f} max={in_scores[-1]:.3f}")
    print(f"库外 min={out_scores[0]:.3f} median={out_scores[len(out_scores)//2]:.3f} "
          f"max={out_scores[-1]:.3f}")

    # 阈值扫描：同时考虑语义分与业务主题词保护，口径与线上判定完全一致
    sweep = []
    for step in range(35, 86):
        threshold = step / 100
        detector = OutOfScopeDetector(rules, threshold=threshold)
        false_reject = [
            item["id"] for item in in_scope
            if detector.judge(pre.clean_noise(item["question"]), item["score"]).out_of_scope
        ]
        caught = [
            item["question"] for item in out_scope
            if detector.judge(pre.clean_noise(item["question"]), item["score"]).out_of_scope
        ]
        sweep.append({
            "threshold": threshold,
            "false_reject": len(false_reject),
            "false_reject_ids": false_reject,
            "caught": len(caught),
            "tpr": round(len(caught) / len(out_scope), 4),
            "fpr": round(len(false_reject) / len(in_scope), 4),
        })

    # 选阈值：FPR=0 前提下 TPR 最高；并列时取区间中位数，远离两端边界
    zero_fpr = [row for row in sweep if row["false_reject"] == 0]
    best_tpr = max(row["tpr"] for row in zero_fpr) if zero_fpr else 0
    candidates = [row for row in zero_fpr if row["tpr"] == best_tpr]
    chosen = candidates[len(candidates) // 2] if candidates else sweep[len(sweep) // 2]

    print("\n=== 阈值扫描（FPR=0 的区间）===")
    for row in zero_fpr:
        if row["tpr"] > 0:
            print(f"  t={row['threshold']:.2f}  误拒=0  拦截={row['caught']}/{len(out_scope)}  TPR={row['tpr']:.2f}")

    print(f"\n选定阈值 = {chosen['threshold']:.2f}  误拒={chosen['false_reject']}  "
          f"拦截={chosen['caught']}/{len(out_scope)} (TPR={chosen['tpr']:.2f})")

    verdicts = []
    detector = OutOfScopeDetector(rules, threshold=chosen["threshold"])
    for item in sorted(out_scope, key=lambda x: -x["score"]):
        verdict = detector.judge(pre.clean_noise(item["question"]), item["score"])
        verdicts.append({
            "question": item["question"],
            "score": item["score"],
            "out_of_scope": verdict.out_of_scope,
            "confidence": verdict.confidence,
            "reason": verdict.reason,
        })

    payload = {
        "generated_at": __import__("datetime").datetime.now().isoformat(timespec="seconds"),
        "in_scope": in_scope,
        "out_of_scope": verdicts,
        "summary": {
            "in_scope_min": in_scores[0],
            "in_scope_median": in_scores[len(in_scores) // 2],
            "out_scope_median": out_scores[len(out_scores) // 2],
            "out_scope_max": out_scores[-1],
        },
        "sweep": sweep,
        "chosen_threshold": chosen["threshold"],
        "chosen_metrics": {
            "false_reject": chosen["false_reject"],
            "caught": chosen["caught"],
            "total_out_of_scope": len(out_scope),
            "tpr": chosen["tpr"],
            "fpr": chosen["fpr"],
        },
    }
    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n已写出 {OUT_JSON}")


if __name__ == "__main__":
    main()
