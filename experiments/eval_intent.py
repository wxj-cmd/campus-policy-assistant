"""意图识别评测：用标注集量化"意图判得对不对"。

为什么需要它
------------
意图识别此前只有"看起来能跑"没有数字，被问"准确率多少"时只能答"应该是好的"——这不叫验证。本脚本把人工标注的
``expected_intent`` 当作金标准，跑真实分类器（规则 L1 + 语义 L2，不调 LLM），
给出准确率、混淆矩阵与误判明细。

同时评估"路由后果"：意图判错但不影响作答的（如 SIMPLE 被判成 MULTI_INTENT，
仍走单轮检索）与真正改变链路的（SIMPLE ↔ COMPLEX 走错通道）要分开看——
后者才是 ``MISROUTE`` 标签要抓的东西。

用法::

    python -m experiments.eval_intent
"""
from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parent.parent
GOLD = ROOT / "experiments" / "gold_set.json"
DEFAULT_OUT = ROOT / "experiments" / "results" / "intent_eval.json"


def _expected(case: Dict[str, Any]) -> str:
    """标注里没写 expected_intent 时按题型推（single→SIMPLE，multi→MULTI_INTENT）。

    统一返回枚举**值**（小写）：``IntentType`` 是 ``str`` 枚举，分类器返回的
    ``intent_type`` 也是值。标注文件里写的是枚举名（大写），这里做一次对照，
    否则比较的是 "SIMPLE" 与 "simple"，准确率会假性归零。
    """
    from backend.constants import IntentType

    raw = case.get("expected_intent") or (
        "MULTI_INTENT" if case.get("type") == "multi" else "SIMPLE"
    )
    text = str(raw).strip()
    if text.upper() in IntentType.__members__:
        return IntentType[text.upper()].value
    try:
        return IntentType(text.lower()).value
    except ValueError:
        return text.lower()


def evaluate(cases: List[Dict[str, Any]]) -> Dict[str, Any]:
    from backend.services.query_processor import query_processor

    rows = []
    confusion: Dict[str, Counter] = defaultdict(Counter)
    for case in cases:
        expected = _expected(case)
        decision = query_processor.route(case["question"])
        actual = str(decision.get("intent_type", ""))
        correct = expected == actual
        rows.append({
            "id": case["id"],
            "type": case.get("type", "single"),
            "question": case["question"],
            "expected": expected,
            "actual": actual,
            "tier": decision.get("tier"),
            "confidence": decision.get("confidence"),
            "channel": "fast_rag" if decision.get("use_fast_rag") else "agent",
            "correct": correct,
            # 通道判断对错才影响最终链路；同通道内的意图差异只是标签
            "channel_ok": (expected == "COMPLEX") == (not decision.get("use_fast_rag")),
        })
        confusion[expected][actual] += 1

    total = len(rows)
    correct = sum(1 for r in rows if r["correct"])
    channel_ok = sum(1 for r in rows if r["channel_ok"])
    by_type: Dict[str, Dict[str, Any]] = {}
    for type_name in sorted({r["type"] for r in rows}):
        subset = [r for r in rows if r["type"] == type_name]
        by_type[type_name] = {
            "n": len(subset),
            "intent_accuracy": round(sum(1 for r in subset if r["correct"]) / len(subset), 4),
            "channel_accuracy": round(sum(1 for r in subset if r["channel_ok"]) / len(subset), 4),
        }

    return {
        "total": total,
        "intent_accuracy": round(correct / total, 4) if total else 0.0,
        "channel_accuracy": round(channel_ok / total, 4) if total else 0.0,
        "by_type": by_type,
        "confusion": {k: dict(v) for k, v in confusion.items()},
        "errors": [r for r in rows if not r["correct"]],
        "rows": rows,
    }


def render_markdown(report: Dict[str, Any]) -> str:
    lines = [
        "# 意图识别评测",
        "",
        f"- 题目数：{report['total']}",
        f"- 意图准确率：**{report['intent_accuracy']:.3f}**",
        f"- 通道判断准确率：**{report['channel_accuracy']:.3f}**",
        "",
        "| 题型 | 题数 | 意图准确率 | 通道准确率 |",
        "|---|---|---|---|",
    ]
    for type_name, item in report["by_type"].items():
        lines.append(
            f"| {type_name} | {item['n']} | {item['intent_accuracy']:.3f} | "
            f"{item['channel_accuracy']:.3f} |"
        )
    if report["errors"]:
        lines += ["", "## 误判明细", "", "| 题号 | 标注 | 实际 | 置信度 | 问题 |", "|---|---|---|---|---|"]
        for row in report["errors"]:
            conf = row["confidence"] if row["confidence"] is not None else 0.0
            lines.append(
                f"| {row['id']} | {row['expected']} | {row['actual']} | {conf:.2f} | "
                f"{row['question'][:34]} |"
            )
    else:
        lines += ["", "全部判对。"]
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description="意图识别评测")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args()

    gold = json.loads(GOLD.read_text(encoding="utf-8"))
    report = evaluate(gold["cases"])
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    markdown = render_markdown(report)
    args.out.with_suffix(".md").write_text(markdown, encoding="utf-8")
    print(markdown)
    print(f"已写出：{args.out}")


if __name__ == "__main__":
    main()
