"""图谱融合消融实验：同一批标注题，比较「纯向量」与「向量 + 图谱」。

为什么单独写一个脚本
--------------------
``run_experiment.py`` 做的是切片参数网格搜索，会重新解析 zsk/ 建临时索引；
本脚本要对比的是**线上同一套索引**下"加不加图谱"的差别，索引必须完全一致，
否则召回差异里混进了切片参数的影响，结论就不可信。

指标口径
--------
- ``doc_recall@k``：期望文档中被 top-k 命中的比例。
- ``evidence_recall@k``：期望事实串在 top-k 片段正文里出现的比例——
  文档召回到了但片段没切到关键条款时，这一项会低，比只看文件名更接近"能不能答"。
- ``mrr@k``：第一个期望文档的倒数排名。

用法::

    python -m experiments.eval_graph_fusion
    python -m experiments.eval_graph_fusion --k 8 --out results.json
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any, Dict, List, Sequence, Tuple

ROOT = Path(__file__).resolve().parent.parent
GOLD = ROOT / "experiments" / "gold_set.json"
DEFAULT_OUT = ROOT / "experiments" / "results" / "graph_fusion.json"

# 各题型的说明写进报告，便于对照
TYPE_LABELS = {
    "single": "单点事实（原有）",
    "multi": "多意图（原有）",
    "relation": "关系型（新增，靠图谱）",
}


def _norm(text: str) -> str:
    """去掉所有空白再比较：PDF 抽取常在词中间断行（"教务 处"）。"""
    return re.sub(r"\s+", "", str(text or ""))


def _sources(results: Sequence[Tuple[Dict, float]]) -> List[str]:
    return [_norm((doc.get("metadata") or {}).get("source", "")) for doc, _ in results]


def _chunks_text(results: Sequence[Tuple[Dict, float]]) -> str:
    return _norm(" ".join(doc.get("content", "") for doc, _ in results))


def score_case(results: Sequence[Tuple[Dict, float]], case: Dict[str, Any], k: int) -> Dict[str, Any]:
    sources = _sources(results[:k])
    text = _chunks_text(results[:k])
    expected_docs = [_norm(x) for x in case.get("expected_docs") or []]
    expected_facts = [_norm(x) for x in case.get("expected_facts") or []]

    doc_hits = [int(any(exp in src for src in sources)) for exp in expected_docs]
    fact_hits = [int(fact in text) for fact in expected_facts]

    ranks = []
    for exp in expected_docs:
        rank = next((i + 1 for i, src in enumerate(sources) if exp in src), None)
        ranks.append(rank)
    first = min((r for r in ranks if r), default=None)

    return {
        "id": case["id"],
        "type": case.get("type", "single"),
        "doc_recall": sum(doc_hits) / len(doc_hits) if doc_hits else 0.0,
        "evidence_recall": sum(fact_hits) / len(fact_hits) if fact_hits else 0.0,
        "mrr": 1.0 / first if first else 0.0,
        "doc_miss": [case["expected_docs"][i] for i, hit in enumerate(doc_hits) if not hit],
    }


def aggregate(rows: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    if not rows:
        return {"n": 0, "doc_recall": 0.0, "evidence_recall": 0.0, "mrr": 0.0}
    n = len(rows)
    return {
        "n": n,
        "doc_recall": round(sum(r["doc_recall"] for r in rows) / n, 4),
        "evidence_recall": round(sum(r["evidence_recall"] for r in rows) / n, 4),
        "mrr": round(sum(r["mrr"] for r in rows) / n, 4),
    }


def run(k: int) -> Dict[str, Any]:
    from backend.config import FAST_RAG_TOP_K
    from backend.services.kg.retriever import get_graph_retriever
    from backend.services.vector_store import vector_store

    gold = json.loads(GOLD.read_text(encoding="utf-8"))
    cases = gold["cases"]
    vector_store.load()
    retriever = get_graph_retriever()
    if retriever.kg is None:
        raise SystemExit("图谱未构建，请先运行 python -m backend.services.kg.build")

    rows: List[Dict[str, Any]] = []
    for case in cases:
        role = case.get("role", "student")
        base, _ = vector_store.search_with_meta(case["question"], k=k, role=role)
        fused, meta = retriever.fuse(case["question"], base, k=k, role=role)
        base_score = score_case(base, case, k)
        fused_score = score_case(fused, case, k)
        rows.append({
            "id": case["id"],
            "type": case.get("type", "single"),
            "role": role,
            "question": case["question"],
            "graph_hits": len(meta.get("graph_hits") or []),
            "graph_relations": sorted({
                h.get("relation", "") for h in (meta.get("graph_hits") or [])
            }),
            "vector": base_score,
            "graph": fused_score,
        })

    by_type: Dict[str, Any] = {}
    for type_name in TYPE_LABELS:
        subset = [r for r in rows if r["type"] == type_name]
        if not subset:
            continue
        by_type[type_name] = {
            "label": TYPE_LABELS[type_name],
            "vector": aggregate([r["vector"] for r in subset]),
            "graph": aggregate([r["graph"] for r in subset]),
            "delta_doc_recall": round(
                aggregate([r["graph"] for r in subset])["doc_recall"]
                - aggregate([r["vector"] for r in subset])["doc_recall"], 4),
            "delta_evidence_recall": round(
                aggregate([r["graph"] for r in subset])["evidence_recall"]
                - aggregate([r["vector"] for r in subset])["evidence_recall"], 4),
        }

    return {
        "gold_version": gold.get("version"),
        "k": k,
        "default_k": FAST_RAG_TOP_K,
        "overall": {
            "vector": aggregate([r["vector"] for r in rows]),
            "graph": aggregate([r["graph"] for r in rows]),
        },
        "by_type": by_type,
        "rows": rows,
    }


def render_markdown(report: Dict[str, Any]) -> str:
    lines = [
        f"# 图谱融合消融实验（k={report['k']}，标注集 v{report['gold_version']}）",
        "",
        "| 题型 | 题数 | 组 | doc_recall | evidence_recall | MRR |",
        "|---|---|---|---|---|---|",
    ]
    for type_name, item in report["by_type"].items():
        for group in ("vector", "graph"):
            m = item[group]
            label = "纯向量" if group == "vector" else "+图谱"
            lines.append(
                f"| {item['label']} | {m['n']} | {label} | {m['doc_recall']:.3f} | "
                f"{m['evidence_recall']:.3f} | {m['mrr']:.3f} |"
            )
    overall = report["overall"]
    for group in ("vector", "graph"):
        m = overall[group]
        label = "纯向量" if group == "vector" else "+图谱"
        lines.append(
            f"| **全部** | {m['n']} | **{label}** | {m['doc_recall']:.3f} | "
            f"{m['evidence_recall']:.3f} | {m['mrr']:.3f} |"
        )

    relation = report["by_type"].get("relation")
    if relation:
        lines += [
            "",
            f"关系型题：doc_recall {relation['vector']['doc_recall']:.3f} → "
            f"{relation['graph']['doc_recall']:.3f}"
            f"（{relation['delta_doc_recall']:+.3f}），"
            f"evidence_recall {relation['vector']['evidence_recall']:.3f} → "
            f"{relation['graph']['evidence_recall']:.3f}"
            f"（{relation['delta_evidence_recall']:+.3f}）。",
        ]
    changed = [r for r in report["rows"] if r["vector"] != r["graph"]]
    if changed:
        lines += ["", "## 发生变化的题", "", "| 题号 | 题型 | 变化 |", "|---|---|---|"]
        for row in changed:
            before, after = row["vector"], row["graph"]
            parts = []
            if before["doc_recall"] != after["doc_recall"]:
                parts.append(f"doc_recall {before['doc_recall']:.2f}→{after['doc_recall']:.2f}")
            if before["evidence_recall"] != after["evidence_recall"]:
                parts.append(
                    f"evidence {before['evidence_recall']:.2f}→{after['evidence_recall']:.2f}")
            lines.append(f"| {row['id']} | {row['type']} | {', '.join(parts)} |")
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description="图谱融合消融实验")
    parser.add_argument("--k", type=int, default=5, help="取前 k 条片段（默认 5）")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="结果 JSON 路径")
    args = parser.parse_args()

    report = run(args.k)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    markdown = render_markdown(report)
    args.out.with_suffix(".md").write_text(markdown, encoding="utf-8")
    print(markdown)
    print(f"已写出：{args.out} 与 {args.out.with_suffix('.md')}")


if __name__ == "__main__":
    main()
