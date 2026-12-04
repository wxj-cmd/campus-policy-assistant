"""
攀小智参数寻优实验（真实数据版）。

做什么：
  1) 用 experiments/gold_set.json 的人工标注题做检索召回网格搜索；
  2) 用 dev 集选出最佳检索参数，再在 test 集上做无偏验证；
  3) 用 dev 集比较生成温度，再用 test 集验证回答事实准确率；
  4) 把每题原始结果和汇总指标写到 experiments/results/，保证可复现。

口径：
  - doc_recall@k：期望文档在 top-k 中被召回的比例（多跳题按文档数求平均）。
  - hit@k：所有期望文档都在 top-k 中（多跳题必须全中）。
  - MRR@10：首个/最靠后命中文档排名倒数的均值。
  - fact_recall：答案中出现的期望事实比例；strict_acc 为全部事实都出现的比例。

用法：
  python experiments/run_experiment.py --stage all
  python experiments/run_experiment.py --stage retrieval
  python experiments/run_experiment.py --stage answer --best-config results/retrieval_grid.json
"""
import sys
import re
import json
import time
import argparse
import asyncio
from pathlib import Path
from typing import Dict, List, Tuple

if sys.platform == "win32":
    import io
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8",
                                  errors="replace", line_buffering=True)
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8",
                                  errors="replace", line_buffering=True)

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from langchain_text_splitters import RecursiveCharacterTextSplitter

from backend.services.parser import DocumentParser
from backend.services.vector_store import VectorStore, vector_store as persisted_store
from backend.services.llm import llm, AnswerCleaner
from backend.services.citation import append_source_block, verify_citations

GOLD_PATH = Path(__file__).resolve().parent / "gold_set.json"
DEFAULT_OUT = Path(__file__).resolve().parent / "results"
KS = (1, 3, 5, 8, 10)


def _norm(s: str) -> str:
    return re.sub(r'[^一-龥a-zA-Z0-9]', '', s or "")


def load_gold() -> List[Dict]:
    with open(GOLD_PATH, "r", encoding="utf-8") as f:
        return json.load(f)["cases"]


def validate_gold(cases: List[Dict], store: VectorStore) -> List[str]:
    """检查标注事实是否能在期望文档原文中找到，输出警告但不阻断实验。"""
    warnings = []
    for case in cases:
        expected = [_norm(x) for x in case["expected_docs"]]
        corpus = []
        for doc in store.documents:
            src = _norm(doc["metadata"].get("source", ""))
            if any(exp in src for exp in expected):
                corpus.append(_norm(doc["content"]))
        if not corpus:
            warnings.append(f"{case['id']} 期望文档未找到: {case['expected_docs']}")
            continue
        joined = "\n".join(corpus)
        for fact in case["expected_facts"]:
            if _norm(fact) not in joined:
                warnings.append(f"{case['id']} 事实不在原文中: {fact}")
    return warnings


def build_store(chunk_size: int, overlap: int) -> VectorStore:
    """按指定切片参数从 zsk/ 重新解析并构建独立索引，不覆盖线上索引文件。"""
    parser = DocumentParser()
    parser.splitter = RecursiveCharacterTextSplitter(
        chunk_size=chunk_size,
        chunk_overlap=overlap,
        separators=["\n\n", "\n", "。", "；", " ", ""],
        keep_separator=False,
        length_function=len,
    )
    docs = parser.batch_parse_folder(ROOT / "zsk")
    if not docs:
        raise RuntimeError("zsk/ 未解析出任何文档")

    store = VectorStore()
    store.documents = []
    store.index = None
    store.bm25.initialized = False
    store.add_documents(docs, rebuild=True)
    return store


def search_with_config(store: VectorStore, query: str, role: str, k: int,
                       semantic_weight: float, bm25_weight: float,
                       max_per_source: int) -> List[Tuple[Dict, float]]:
    """复刻线上 search 流程，但权重/多样化参数可注入，且绕过缓存。"""
    fetch_k = k * 3
    semantic = store._semantic_search(query, fetch_k, role)
    bm25 = store._bm25_search(query, fetch_k, role)
    if not semantic:
        raw = bm25
    elif not bm25:
        raw = semantic
    else:
        raw = store._rrf_fusion(
            semantic, bm25, fetch_k,
            semantic_weight=semantic_weight, bm25_weight=bm25_weight,
        )
    return store._diversify_sources(raw, k, max_per_source=max_per_source)


def score_case(result: List[Tuple[Dict, float]], case: Dict) -> Dict:
    sources = [_norm(d["metadata"].get("source", "")) for d, _ in result]
    expected = [_norm(x) for x in case["expected_docs"]]
    facts = [_norm(x) for x in case["expected_facts"]]
    out = {}
    for k in KS:
        flags = [any(exp in s for s in sources[:k]) for exp in expected]
        out[f"doc_recall@{k}"] = sum(flags) / len(flags)
        out[f"hit@{k}"] = int(all(flags))
        chunk_text = _norm(" ".join(d.get("content", "") for d, _ in result[:k]))
        ev_flags = [fact in chunk_text for fact in facts]
        out[f"evidence_recall@{k}"] = sum(ev_flags) / len(ev_flags)
    ranks = []
    for exp in expected:
        rank = next((i + 1 for i, s in enumerate(sources) if exp in s), None)
        if rank is None:
            ranks = []
            break
        ranks.append(rank)
    out["mrr@10"] = 1.0 / max(ranks) if ranks else 0.0
    out["top_sources"] = [d["metadata"].get("source", "") for d, _ in result[:3]]
    return out


def aggregate(rows: List[Dict]) -> Dict:
    if not rows:
        return {}
    out = {"n": len(rows)}
    for key in rows[0]:
        if key in ("top_sources", "id"):
            continue
        vals = [r[key] for r in rows]
        if not all(isinstance(v, (int, float)) for v in vals):
            continue
        target = "avg_latency_ms" if key == "latency_ms" else key
        out[target] = round(sum(vals) / len(vals), 4)
    return out


def eval_retrieval(store: VectorStore, cases: List[Dict], semantic_weight: float,
                   bm25_weight: float, max_per_source: int) -> Dict:
    dev, test = [], []
    for case in cases:
        t0 = time.perf_counter()
        result = search_with_config(store, case["question"], case["role"], 10,
                                    semantic_weight, bm25_weight, max_per_source)
        latency = (time.perf_counter() - t0) * 1000
        scored = score_case(result, case)
        scored.update({"id": case["id"], "latency_ms": round(latency, 1)})
        (test if case["split"] == "test" else dev).append(scored)
    return {"dev": aggregate(dev), "test": aggregate(test),
            "dev_rows": dev, "test_rows": test}


def parse_grid(text: str, sep: str = ":") -> List[Tuple]:
    return [tuple(float(x) if "." in x else int(x) for x in part.split(sep))
            for part in text.split(",") if part.strip()]


def run_retrieval_stage(cases: List[Dict], args) -> Dict:
    chunk_grid = parse_grid(args.chunk_grid)
    weight_grid = parse_grid(args.weights)
    mps_grid = [int(x) for x in args.max_per_source.split(",") if x.strip()]

    all_results = []
    stores = {}
    if args.reuse_index:
        print("\n[检索] 复用已持久化索引（512/128）...", flush=True)
        persisted_store.load()
        store_list = [("persisted/512-128", 512, 128, persisted_store)]
    else:
        store_list = []
        for chunk_size, overlap in chunk_grid:
            label = f"{int(chunk_size)}/{int(overlap)}"
            print(f"\n[检索] 构建索引 chunk={label} ...", flush=True)
            store_list.append((label, int(chunk_size), int(overlap),
                               build_store(int(chunk_size), int(overlap))))
    stores = {label: store for label, _, _, store in store_list}

    for label, chunk_size, overlap, store in store_list:
        warnings = validate_gold(cases, store)
        if warnings:
            print(f"  [{label}] 标注校验警告 {len(warnings)} 条（见报告）", flush=True)
        for sw, bw in weight_grid:
            for mps in mps_grid:
                cfg = {"chunk_size": chunk_size, "chunk_overlap": overlap,
                       "semantic_weight": sw, "bm25_weight": bw,
                       "max_per_source": mps}
                metrics = eval_retrieval(store, cases, sw, bw, mps)
                row = {**cfg, "dev": metrics["dev"], "test": metrics["test"]}
                all_results.append(row)
                print(f"  [{label}] sw={sw} bw={bw} mps={mps} -> "
                      f"dev MRR={metrics['dev']['mrr@10']:.4f} "
                      f"recall@5={metrics['dev']['doc_recall@5']:.3f}", flush=True)

    all_results.sort(key=lambda r: (-r["dev"]["evidence_recall@10"],
                                    -r["dev"]["mrr@10"],
                                    -r["dev"]["doc_recall@5"],
                                    -r["dev"]["hit@5"]))
    first_store = next(iter(stores.values()))
    payload = {
        "grid": {"chunk_grid": args.chunk_grid, "weights": args.weights,
                 "max_per_source": args.max_per_source,
                 "reuse_index": bool(args.reuse_index)},
        "warnings": validate_gold(cases, first_store),
        "results": all_results,
    }
    out_path = Path(args.out) / "retrieval_grid.json"
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    print(f"\n检索网格报告已写入: {out_path}")
    return payload


async def run_answer_stage(cases: List[Dict], store: VectorStore, config: Dict,
                           temps: List[float], out_dir: Path) -> Dict:
    all_rows = []
    original_temp = getattr(llm.llm, "temperature", None)
    try:
        for temp in temps:
            llm.llm.temperature = temp
            print(f"\n[回答] temperature={temp} ...", flush=True)
            for case in cases:
                t0 = time.perf_counter()
                contexts = search_with_config(
                    store, case["question"], case["role"], config["top_k"],
                    config["semantic_weight"], config["bm25_weight"],
                    config["max_per_source"],
                )
                ctx_docs = [d for d, _ in contexts]
                full = ""
                error = ""
                try:
                    async for token in llm.chat(case["question"], ctx_docs):
                        full += token
                except Exception as exc:
                    error = str(exc)[:160]
                cleaned = AnswerCleaner.clean(full)
                with_sources = append_source_block(cleaned, ctx_docs)
                citation = verify_citations(with_sources, ctx_docs)
                answer_norm = _norm(cleaned)
                facts = [_norm(x) for x in case["expected_facts"]]
                fact_hits = [f in answer_norm for f in facts]
                expected_doc_hit = any(
                    _norm(exp) in answer_norm for exp in case["expected_docs"]
                )
                row = {
                    "id": case["id"], "split": case["split"], "temperature": temp,
                    "fact_hits": fact_hits,
                    "fact_recall": sum(fact_hits) / len(facts),
                    "strict_acc": int(all(fact_hits)),
                    "lenient_acc": int(any(fact_hits)),
                    "expected_doc_in_answer": int(expected_doc_hit),
                    "citation_valid": int(citation["valid"]),
                    "latency_ms": round((time.perf_counter() - t0) * 1000, 1),
                    "answer": cleaned[:1000], "error": error,
                    "sources": [d["metadata"].get("source", "") for d in ctx_docs],
                }
                all_rows.append(row)
                print(f"  {case['id']} [{case['split']}] fact_recall="
                      f"{row['fact_recall']:.2f} strict={row['strict_acc']}", flush=True)
    finally:
        if original_temp is not None:
            llm.llm.temperature = original_temp

    dev = [r for r in all_rows if r["split"] == "dev"]
    test = [r for r in all_rows if r["split"] == "test"]

    def summarize(rows):
        if not rows:
            return {}
        keys = ["fact_recall", "strict_acc", "lenient_acc",
                "expected_doc_in_answer", "citation_valid"]
        out = {"n": len(rows)}
        for key in keys:
            out[key] = round(sum(r[key] for r in rows) / len(rows), 4)
        out["avg_latency_ms"] = round(sum(r["latency_ms"] for r in rows) / len(rows), 1)
        return out

    by_temp = {}
    for temp in temps:
        by_temp[str(temp)] = {
            "dev": summarize([r for r in dev if r["temperature"] == temp]),
            "test": summarize([r for r in test if r["temperature"] == temp]),
        }
    best_temp = max(temps, key=lambda t: by_temp[str(t)]["dev"]["fact_recall"])
    payload = {
        "best_temperature": best_temp,
        "best_by_dev_metric": "fact_recall",
        "config": config,
        "by_temperature": by_temp,
        "rows": all_rows,
    }
    out_path = out_dir / "answer_grid.json"
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    print(f"\n回答评测原始数据已写入: {out_path}")
    return payload


def write_report(out_dir: Path, retrieval: Dict, answers: Dict | None) -> Path:
    lines = ["# 攀小智参数寻优实验报告", "", "## 检索召回（dev 调参）", "",
             "| 排名 | 切片 | sw:bw | 每源文件片段 | 证据召回@10 | MRR@10 | 文档召回@5 | hit@5 | 延迟(ms) |",
             "|---|---|---|---|---|---|---|---|---|"]
    for i, r in enumerate(retrieval["results"][:10], 1):
        d = r["dev"]
        lines.append(
            f"| {i} | {r['chunk_size']}/{r['chunk_overlap']} | "
            f"{r['semantic_weight']}:{r['bm25_weight']} | {r['max_per_source']} | "
            f"{d['evidence_recall@10']:.3f} | {d['mrr@10']:.4f} | "
            f"{d['doc_recall@5']:.3f} | {d['hit@5']:.3f} | "
            f"{d['avg_latency_ms']:.0f} |"
        )
    best = retrieval["results"][0]
    lines += ["", "## 最佳检索配置（test 无偏验证）", "",
              f"- 切片 {best['chunk_size']}/{best['chunk_overlap']}，"
              f"语义:BM25={best['semantic_weight']}:{best['bm25_weight']}，"
              f"每源最多 {best['max_per_source']} 片段",
              f"- test 证据召回@10={best['test']['evidence_recall@10']:.3f}，"
              f"MRR@10={best['test']['mrr@10']:.4f}，"
              f"文档召回@5={best['test']['doc_recall@5']:.3f}，"
              f"hit@5={best['test']['hit@5']:.3f}"]
    if answers:
        lines += ["", "## 回答准确率", "", "| 温度 | 集合 | fact_recall | strict_acc | 引用合法率 |",
                  "|---|---|---|---|---|"]
        for temp, data in answers["by_temperature"].items():
            for split in ("dev", "test"):
                m = data[split]
                lines.append(f"| {temp} | {split} | {m.get('fact_recall', 0):.3f} | "
                             f"{m.get('strict_acc', 0):.3f} | "
                             f"{m.get('citation_valid', 0):.3f} |")
        lines += ["", f"按 dev fact_recall 选出的温度：**{answers['best_temperature']}**"]
    lines += ["", "## 口径提醒", "",
              "- dev 用于调参，test 仅用于最终报告，不能反复拿 test 调参。",
              "- 22 道题是小样本，结论用于方向性决策；扩大标注集后可重复本脚本。",
              "- fact_recall 是原文事实覆盖，不等于人工语义打分；建议对失败题人工复核。"]
    path = out_dir / "report.md"
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    return path


async def main_async():
    ap = argparse.ArgumentParser(description="攀小智检索召回与回答准确率参数寻优")
    ap.add_argument("--stage", choices=["retrieval", "answer", "all"], default="all")
    ap.add_argument("--chunk-grid", default="512:128,256:64,768:192")
    ap.add_argument("--weights", default="1:1,2:1,3:1")
    ap.add_argument("--max-per-source", default="1,2,3")
    ap.add_argument("--temps", default="0.2,0.7")
    ap.add_argument("--reuse-index", action="store_true",
                    help="复用已持久化的 512/128 索引（跳过昂贵的重新嵌入）")
    ap.add_argument("--out", default=str(DEFAULT_OUT))
    args = ap.parse_args()

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    cases = load_gold()
    print(f"标注题 {len(cases)} 道（dev {sum(c['split']=='dev' for c in cases)} / "
          f"test {sum(c['split']=='test' for c in cases)}）")

    retrieval = None
    answers = None

    if args.stage in ("retrieval", "all"):
        retrieval = run_retrieval_stage(cases, args)

    if args.stage in ("answer", "all"):
        if retrieval is None:
            with open(out_dir / "retrieval_grid.json", "r", encoding="utf-8") as f:
                retrieval = json.load(f)
        best = retrieval["results"][0]
        config = {
            "top_k": 10,
            "chunk_size": best["chunk_size"],
            "chunk_overlap": best["chunk_overlap"],
            "semantic_weight": best["semantic_weight"],
            "bm25_weight": best["bm25_weight"],
            "max_per_source": best["max_per_source"],
        }
        print(f"\n[回答] 使用最佳检索配置: {config}", flush=True)
        if args.reuse_index:
            if not persisted_store.documents:
                persisted_store.load()
            store = persisted_store
        else:
            store = build_store(config["chunk_size"], config["chunk_overlap"])
        temps = [float(x) for x in args.temps.split(",") if x.strip()]
        answers = await run_answer_stage(cases, store, config, temps, out_dir)

    if retrieval:
        # 只跑 retrieval 阶段时，复用已有的 answer_grid.json 填充报告的准确率部分，
        # 避免覆盖掉之前跑过的回答评测结果。
        if answers is None and (out_dir / "answer_grid.json").exists():
            with open(out_dir / "answer_grid.json", "r", encoding="utf-8") as f:
                cached_answers = json.load(f)
            best = retrieval["results"][0]
            cached_cfg = cached_answers.get("config", {})
            same_config = (
                cached_cfg.get("chunk_size") == best["chunk_size"]
                and cached_cfg.get("chunk_overlap") == best["chunk_overlap"]
                and cached_cfg.get("semantic_weight") == best["semantic_weight"]
                and cached_cfg.get("bm25_weight") == best["bm25_weight"]
                and cached_cfg.get("max_per_source") == best["max_per_source"]
            )
            if same_config:
                answers = cached_answers
                print("报告沿用已有 answer_grid.json 的回答评测结果")
            else:
                print("警告：新最佳检索配置与已有回答评测的配置不同，"
                      "报告不沿用旧准确率数据，请重跑 answer 阶段")
        report = write_report(out_dir, retrieval, answers)
        print(f"报告已生成: {report}")


if __name__ == "__main__":
    asyncio.run(main_async())
