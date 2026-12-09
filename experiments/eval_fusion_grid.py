"""图谱融合权重网格：验证 2.0/2.0 是不是"平顶最优"，而不是拍出来的。

为什么单独跑这一组
------------------
线上权重（``kg_seed.json`` 的 ``retrieval.fusion``）取 ``vector=2.0 / graph=2.0 /
rrf_k=60``，前面的理由是**量级推导**：RRF 分数是 ``w/(rank+k)``，权重不等时图谱
第一名会被向量的一百多名压住。推导能排除明显错误的取值，但证明不了"2.0 最好"。
此前权重只有量级推导、"未做网格搜索"这一缺口，由这个脚本补上。

实验设计
--------
- 固定：索引、切片、题型、k=5、向量权重 2.0（线上值）。
- 变化：图谱权重 ∈ {1.0, 1.5, 2.0, 3.0}，平滑常数 rrf_k ∈ {30, 60, 100}，共 12 组。
- 对照：同一批题目的纯向量结果（不融合），用于算增量。
- 指标：doc_recall@5 / evidence_recall@5 / MRR@5，按题型与全体分别聚合。

用法::

    python -m experiments.eval_fusion_grid
    python -m experiments.eval_fusion_grid --k 5 --out experiments/results/fusion_grid.json

依赖已构建的向量索引与图谱：图谱缺失时直接报错退出，不产出半套数字。
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Dict, List

from experiments.eval_graph_fusion import GOLD, aggregate, score_case

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT = ROOT / "experiments" / "results" / "fusion_grid.json"

GRAPH_WEIGHTS = (1.0, 1.5, 2.0, 3.0)
RRF_KS = (30, 60, 100)


def _floats(text: str) -> List[float]:
    return [float(x) for x in text.split(",") if x.strip()]


def run(k: int, graph_weights=GRAPH_WEIGHTS, rrf_ks=RRF_KS) -> Dict[str, Any]:
    from backend.services.kg.retriever import get_graph_retriever
    from backend.services.vector_store import vector_store

    gold = json.loads(GOLD.read_text(encoding="utf-8"))
    cases = gold["cases"]
    vector_store.load()
    retriever = get_graph_retriever()
    if retriever.kg is None:
        raise SystemExit("图谱未构建，请先运行 python -m backend.services.kg.build")

    # 纯向量基线与问题级缓存只算一次：融合的变量只有权重，底稿必须完全一致，
    # 否则差异里会混进检索随机性。graph_hits 也一并缓存，避免 12 次重复查图。
    base_rows: List[Dict[str, Any]] = []
    base_by_case: Dict[str, Any] = {}
    graph_hits_by_case: Dict[str, List[Dict[str, Any]]] = {}
    for case in cases:
        role = case.get("role", "student")
        base, _ = vector_store.search_with_meta(case["question"], k=k, role=role)
        base_by_case[case["id"]] = base
        base_rows.append({
            "id": case["id"],
            "type": case.get("type", "single"),
            "role": role,
            "score": score_case(base, case, k),
        })
        hits = retriever.retrieve(case["question"], role=role)
        graph_hits_by_case[case["id"]] = [h.to_meta() for h in hits]

    baseline = {
        "overall": aggregate([r["score"] for r in base_rows]),
        "by_type": {
            t: aggregate([r["score"] for r in base_rows if r["type"] == t])
            for t in sorted({r["type"] for r in base_rows})
        },
    }

    configs: List[Dict[str, Any]] = []
    for graph_w in graph_weights:
        for rrf_k in rrf_ks:
            rows: List[Dict[str, Any]] = []
            for case in cases:
                role = case.get("role", "student")
                base = base_by_case[case["id"]]
                fused, _meta = retriever.fuse(
                    case["question"], base, k=k, role=role,
                    vector_weight=2.0, graph_weight=graph_w, rrf_k=rrf_k,
                )
                rows.append({
                    "id": case["id"],
                    "type": case.get("type", "single"),
                    "score": score_case(fused, case, k),
                })
            overall = aggregate([r["score"] for r in rows])
            relation = aggregate([r["score"] for r in rows if r["type"] == "relation"])
            configs.append({
                "vector_weight": 2.0,
                "graph_weight": graph_w,
                "rrf_k": rrf_k,
                "overall": overall,
                "relation": relation,
                "is_default": graph_w == 2.0 and rrf_k == 60,
                # 与纯向量的增量，"提升多少"直接看这一列
                "delta_overall_doc": round(overall["doc_recall"] - baseline["overall"]["doc_recall"], 4),
                "delta_relation_doc": round(
                    relation["doc_recall"] - baseline["by_type"]["relation"]["doc_recall"], 4),
                "delta_relation_evidence": round(
                    relation["evidence_recall"] - baseline["by_type"]["relation"]["evidence_recall"], 4),
            })

    # 排名口径：先看关系型证据召回（这是图谱唯一能起作用的地方），再看全体的文档召回
    ranked = sorted(
        configs,
        key=lambda c: (c["relation"]["evidence_recall"], c["overall"]["doc_recall"],
                       c["relation"]["doc_recall"], -c["graph_weight"]),
        reverse=True,
    )
    return {
        "gold_version": gold.get("version"),
        "k": k,
        "n": len(cases),
        "baseline_vector_only": baseline,
        "graph_weights": list(graph_weights),
        "rrf_ks": list(rrf_ks),
        "configs": configs,
        "best": ranked[0],
        "default_config": next(c for c in configs if c["is_default"]),
    }


def render_markdown(report: Dict[str, Any]) -> str:
    base = report["baseline_vector_only"]
    rel_base = base["by_type"]["relation"]
    lines = [
        f"# 图谱融合权重网格（k={report['k']}，{report['n']} 题，标注集 v{report['gold_version']}）",
        "",
        "固定向量权重 2.0，变化图谱权重与 RRF 平滑常数。",
        "",
        f"纯向量基线：全体 doc_recall {base['overall']['doc_recall']:.3f} / "
        f"evidence {base['overall']['evidence_recall']:.3f}；"
        f"关系型 doc_recall {rel_base['doc_recall']:.3f} / evidence {rel_base['evidence_recall']:.3f}。",
        "",
        "| 图谱权重 | rrf_k | 关系型 evidence | 关系型 doc | 全体 doc | 全体 evidence | 关系型 doc 增量 |",
        "|---|---|---|---|---|---|---|",
    ]
    for cfg in report["configs"]:
        mark = " ◀ 线上值" if cfg["is_default"] else ""
        lines.append(
            f"| {cfg['graph_weight']:g}{mark} | {cfg['rrf_k']} | "
            f"{cfg['relation']['evidence_recall']:.3f} | {cfg['relation']['doc_recall']:.3f} | "
            f"{cfg['overall']['doc_recall']:.3f} | {cfg['overall']['evidence_recall']:.3f} | "
            f"{cfg['delta_relation_doc']:+.3f} |"
        )
    best = report["best"]
    default = report["default_config"]
    lines += [
        "",
        f"最优组合：图谱权重 {best['graph_weight']:g}、rrf_k {best['rrf_k']}，"
        f"关系型 evidence {best['relation']['evidence_recall']:.3f}、doc {best['relation']['doc_recall']:.3f}。",
        f"线上值（2.0 / 60）：关系型 evidence {default['relation']['evidence_recall']:.3f}、"
        f"doc {default['relation']['doc_recall']:.3f}。",
    ]
    if (best["relation"]["evidence_recall"] == default["relation"]["evidence_recall"]
            and best["overall"]["doc_recall"] == default["overall"]["doc_recall"]
            and best["relation"]["doc_recall"] == default["relation"]["doc_recall"]):
        lines.append("结论：线上值与最优值在全部指标上一致——2.0/2.0 处于平顶，不是巧合。")
    else:
        lines.append("结论：线上值并非最优，需说明是否切换到最优组合。")
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description="图谱融合权重网格")
    parser.add_argument("--k", type=int, default=5, help="取前 k 条片段（默认 5）")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="结果 JSON 路径")
    parser.add_argument("--weights", type=_floats, default=list(GRAPH_WEIGHTS),
                        help="图谱权重列表，逗号分隔，如 1.6,1.7,1.8")
    parser.add_argument("--rrf-ks", type=_floats, default=list(RRF_KS),
                        help="RRF 平滑常数列表，逗号分隔")
    args = parser.parse_args()

    report = run(args.k, args.weights, [int(x) for x in args.rrf_ks])
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    markdown = render_markdown(report)
    args.out.with_suffix(".md").write_text(markdown, encoding="utf-8")
    print(markdown)
    print(f"已写出：{args.out} 与 {args.out.with_suffix('.md')}")


if __name__ == "__main__":
    main()
