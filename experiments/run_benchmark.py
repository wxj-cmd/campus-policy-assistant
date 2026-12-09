"""
攀小智检索与问答对比实验（benchmark）。

在 run_experiment.py 的参数寻优基础上，补齐四组对照实验：
  A. 检索消融：纯向量 / 纯 BM25 / 混合 RRF，验证各模块贡献
  B. 参数网格：切片 × 融合权重 × 每源片段数
  C. 生成模型对比：云端 qwen-plus / 本地 qwen3:8b / 本地 qwen2.5:3b
  D. 架构对比：全快速 RAG / 全 Agent / 双轨路由

口径与 dev/test 划分沿用 gold_set.json；所有原始结果落盘到 results/benchmark/。

用法：
  python experiments/run_benchmark.py --group ablation
  python experiments/run_benchmark.py --group grid
  python experiments/run_benchmark.py --group model
  python experiments/run_benchmark.py --group arch
  python experiments/run_benchmark.py --group all
  python experiments/run_benchmark.py --group report
"""
import sys
import re
import json
import time
import argparse
import asyncio
import os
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
from langchain_openai import ChatOpenAI
from langchain_ollama import ChatOllama
import httpx

from backend.services.parser import DocumentParser
from backend.services.vector_store import VectorStore, vector_store as persisted_store
from backend.services.llm import LLMService, llm, AnswerCleaner
from backend.services.citation import append_source_block, verify_citations
from backend.services.agent import PolicyAgent
from backend.config import (
    DASHSCOPE_API_KEY, DASHSCOPE_BASE_URL, OLLAMA_BASE_URL, SYSTEM_PROMPT,
)
from run_experiment import (
    GOLD_PATH, load_gold, build_store, search_with_config, score_case,
    aggregate, validate_gold, _norm,
)

OUT_DIR = Path(__file__).resolve().parent / "results" / "benchmark"


# ---------------------------------------------------------------- 检索消融

def search_pure(store: VectorStore, query: str, role: str, k: int,
                mode: str) -> List[Tuple[Dict, float]]:
    """纯向量或纯 BM25 检索，用于消融实验。"""
    fetch_k = k * 3
    if mode == "vector":
        raw = store._semantic_search(query, fetch_k, role)
    elif mode == "bm25":
        raw = store._bm25_search(query, fetch_k, role)
    else:
        raise ValueError(mode)
    return store._diversify_sources(raw, k, max_per_source=3)


def run_ablation(store: VectorStore, cases: List[Dict]) -> Dict:
    """A 组：检索消融。对比纯向量 / 纯 BM25 / 混合 RRF。"""
    modes = [
        ("vector_only", lambda q, r: search_pure(store, q, r, 10, "vector")),
        ("bm25_only", lambda q, r: search_pure(store, q, r, 10, "bm25")),
        ("hybrid_1_1", lambda q, r: search_with_config(store, q, r, 10, 1.0, 1.0, 3)),
        ("hybrid_2_1", lambda q, r: search_with_config(store, q, r, 10, 2.0, 1.0, 3)),
        ("hybrid_3_1", lambda q, r: search_with_config(store, q, r, 10, 3.0, 1.0, 3)),
    ]
    results = []
    for name, searcher in modes:
        dev, test = [], []
        for case in cases:
            t0 = time.perf_counter()
            result = searcher(case["question"], case["role"])
            latency = (time.perf_counter() - t0) * 1000
            scored = score_case(result, case)
            scored.update({"id": case["id"], "latency_ms": round(latency, 1)})
            (test if case["split"] == "test" else dev).append(scored)
        row = {
            "strategy": name,
            "dev": aggregate(dev), "test": aggregate(test),
        }
        results.append(row)
        print(f"  {name:12s} dev 证据召回@10={row['dev']['evidence_recall@10']:.3f} "
              f"MRR@10={row['dev']['mrr@10']:.4f} "
              f"| test 证据召回@10={row['test']['evidence_recall@10']:.3f}", flush=True)
    return {"group": "ablation", "results": results}


# ---------------------------------------------------------------- 参数网格

def parse_grid(text: str) -> List[Tuple]:
    return [tuple(float(x) if "." in x else int(x) for x in part.split(":"))
            for part in text.split(",") if part.strip()]


def run_grid(args, cases: List[Dict]) -> Dict:
    """B 组：切片 × 权重 × 每源片段数网格。"""
    chunk_grid = parse_grid(args.chunk_grid)
    weight_grid = parse_grid(args.weights)
    mps_grid = [int(x) for x in args.max_per_source.split(",") if x.strip()]

    if args.reuse_index:
        print("\n[grid] 复用持久化索引（512/128）", flush=True)
        persisted_store.load()
        stores = [("persisted/512-128", 512, 128, persisted_store)]
    else:
        stores = []
        for cs, ov in chunk_grid:
            label = f"{cs}/{ov}"
            print(f"\n[grid] 构建索引 chunk={label} ...", flush=True)
            stores.append((label, cs, ov, build_store(cs, ov)))

    results = []
    for label, cs, ov, store in stores:
        for sw, bw in weight_grid:
            for mps in mps_grid:
                dev, test = [], []
                for case in cases:
                    result = search_with_config(store, case["question"], case["role"],
                                                10, sw, bw, mps)
                    scored = score_case(result, case)
                    scored["id"] = case["id"]
                    (test if case["split"] == "test" else dev).append(scored)
                results.append({
                    "chunk_size": cs, "chunk_overlap": ov,
                    "semantic_weight": sw, "bm25_weight": bw,
                    "max_per_source": mps,
                    "dev": aggregate(dev), "test": aggregate(test),
                })
        print(f"  [{label}] 完成 {len(weight_grid) * len(mps_grid)} 组配置", flush=True)

    results.sort(key=lambda r: (-r["dev"]["evidence_recall@10"],
                                -r["dev"]["mrr@10"], -r["dev"]["doc_recall@5"]))
    return {"group": "grid", "grid": {"chunk": args.chunk_grid,
                                      "weights": args.weights,
                                      "max_per_source": args.max_per_source,
                                      "reuse_index": args.reuse_index},
            "results": results}


# ---------------------------------------------------------------- 模型对比

class NativeOllamaService:
    """用 httpx 直调 Ollama /api/chat，支持 think=false 关闭 qwen3 推理阶段。

    接口对齐 LLMService.chat(query, contexts, history)，供实验脚本复用。
    """

    def __init__(self, model: str, think: bool = False):
        self.model = model
        self.think = think

    async def chat(self, query: str, contexts: List[Dict],
                   history: List[Dict] = None):
        parts = [f"来源：{d['metadata'].get('source', '')}\n{d.get('content', '')}"
                 for d in contexts]
        prompt = SYSTEM_PROMPT + "\n\n" + "\n\n".join(parts) + "\n\n问题：" + query
        payload = {
            "model": self.model,
            "messages": [{"role": "user", "content": prompt}],
            "think": self.think,
            "stream": False,
            "options": {"temperature": 0.7, "num_predict": 1024},
        }
        async with httpx.AsyncClient(timeout=90) as client:
            resp = await client.post(f"{OLLAMA_BASE_URL}/api/chat", json=payload)
            resp.raise_for_status()
        yield resp.json().get("message", {}).get("content", "")


def build_llm(model_key: str) -> LLMService:
    """按 key 构造独立 LLM 服务，不改全局单例。"""
    if model_key in ("qwen3:8b", "qwen2.5:3b"):
        # qwen3 是推理模型，LangChain 路径未关闭 think 会长时间卡住；
        # qwen2.5:3b 走 LangChain 也偏慢。统一改原生 API 加速。
        return NativeOllamaService(model_key, think=False)
    service = LLMService.__new__(LLMService)
    service.provider = model_key
    if model_key == "qwen-plus":
        if not DASHSCOPE_API_KEY:
            raise RuntimeError("DASHSCOPE_API_KEY 未配置，无法评测云端模型")
        service.llm = ChatOpenAI(
            model="qwen-plus", base_url=DASHSCOPE_BASE_URL,
            api_key=DASHSCOPE_API_KEY, temperature=0.7,
            max_tokens=2048, top_p=0.9, streaming=True,
        )
    elif model_key == "qwen2.5:3b":
        service.llm = ChatOllama(
            model=model_key, base_url=OLLAMA_BASE_URL,
            temperature=0.7, num_ctx=8192, top_p=0.9,
        )
    else:
        raise ValueError(model_key)
    return service


async def run_model_compare(store: VectorStore, cases: List[Dict],
                            models: List[str], config: Dict) -> Dict:
    """C 组：同一检索上下文下比较不同生成模型。"""
    contexts = {}
    for case in cases:
        contexts[case["id"]] = [
            d for d, _ in search_with_config(
                store, case["question"], case["role"], config["top_k"],
                config["semantic_weight"], config["bm25_weight"],
                config["max_per_source"])
        ]

    all_rows = []
    for model_key in models:
        print(f"\n[model] {model_key} ...", flush=True)
        try:
            service = build_llm(model_key)
        except Exception as exc:
            print(f"  跳过（初始化失败）: {exc}", flush=True)
            continue
        for case in cases:
            ctx = contexts[case["id"]]
            t0 = time.perf_counter()
            full, error = "", ""

            async def _collect(agen):
                buf = ""
                async for token in agen:
                    buf += token
                    if len(buf) > 6000:  # 防止推理模型无限生成
                        break
                return buf

            try:
                full = await asyncio.wait_for(
                    _collect(service.chat(case["question"], ctx)), timeout=40)
            except asyncio.TimeoutError:
                error = "生成超时(40s，疑似推理模型think阶段过长)"
            except Exception as exc:
                error = str(exc)[:160]
            cleaned = AnswerCleaner.clean(full)
            with_sources = append_source_block(cleaned, ctx)
            citation = verify_citations(with_sources, ctx)
            answer_norm = _norm(cleaned)
            facts = [_norm(x) for x in case["expected_facts"]]
            hits = [f in answer_norm for f in facts]
            all_rows.append({
                "model": model_key, "id": case["id"], "split": case["split"],
                "fact_hits": hits,
                "fact_recall": sum(hits) / len(hits),
                "strict_acc": int(all(hits)),
                "citation_valid": int(citation["valid"]),
                "latency_ms": round((time.perf_counter() - t0) * 1000, 1),
                "answer": cleaned[:600], "error": error,
            })
        print(f"  完成 {model_key}", flush=True)

    by_model = {}
    for mk in models:
        rows = [r for r in all_rows if r["model"] == mk]
        if not rows:
            continue
        by_model[mk] = {
            "dev": _summarize_gen([r for r in rows if r["split"] == "dev"]),
            "test": _summarize_gen([r for r in rows if r["split"] == "test"]),
        }
    return {"group": "model", "config": config,
            "models": [m for m in models if m in by_model],
            "by_model": by_model, "rows": all_rows}


def _summarize_gen(rows: List[Dict]) -> Dict:
    if not rows:
        return {}
    keys = ["fact_recall", "strict_acc", "citation_valid"]
    out = {"n": len(rows)}
    for k in keys:
        out[k] = round(sum(r[k] for r in rows) / len(rows), 4)
    out["avg_latency_ms"] = round(sum(r["latency_ms"] for r in rows) / len(rows), 1)
    return out


# ---------------------------------------------------------------- 架构对比

async def run_arch_compare(store: VectorStore, cases: List[Dict],
                           config: Dict, generator: LLMService = None) -> Dict:
    """D 组：全快速 RAG / 全 Agent / 双轨路由。

    generator 允许注入本地模型服务，避免云端欠费时无法评测。
    """
    gen = generator or llm
    agent = PolicyAgent(gen, store)
    rows = []
    for case in cases:
        row = {"id": case["id"], "split": case["split"]}

        # 路径 1：快速 RAG
        ctx = [d for d, _ in search_with_config(
            store, case["question"], case["role"], config["top_k"],
            config["semantic_weight"], config["bm25_weight"],
            config["max_per_source"])]
        full = ""

        async def _collect(agen):
            buf = ""
            async for token in agen:
                buf += token
                if len(buf) > 6000:
                    break
            return buf

        try:
            full = await asyncio.wait_for(
                _collect(gen.chat(case["question"], ctx)), timeout=40)
        except asyncio.TimeoutError:
            row["rag_error"] = "生成超时(40s)"
        except Exception as exc:
            row["rag_error"] = str(exc)[:120]
        rag_norm = _norm(AnswerCleaner.clean(full))
        rag_facts = [_norm(x) for x in case["expected_facts"]]
        rag_hits = [f in rag_norm for f in rag_facts]
        row["rag"] = {
            "fact_recall": sum(rag_hits) / len(rag_hits),
            "strict_acc": int(all(rag_hits)),
            "doc_count": len({d["metadata"].get("source", "") for d in ctx}),
        }

        # 路径 2：Agent
        try:
            result = await asyncio.wait_for(
                agent.run(case["question"], [], case["role"]), timeout=90)
            agent_docs = result.get("docs", [])
            agent_text = _norm(" ".join(d.get("content", "") for d in agent_docs))
            agent_hits = [f in agent_text for f in rag_facts]
            row["agent"] = {
                "type": result.get("type"),
                "tool_used": bool(result.get("tool_used")),
                "step_count": len(result.get("actions", [])),
                "evidence_recall": sum(agent_hits) / len(agent_hits),
                "doc_count": len({d["metadata"].get("source", "") for d in agent_docs}),
            }
        except Exception as exc:
            row["agent"] = {"type": "error", "error": str(exc)[:120]}
        rows.append(row)
        print(f"  {case['id']} RAG fact={row['rag']['fact_recall']:.2f} "
              f"| Agent 证据={row['agent'].get('evidence_recall', 0):.2f} "
              f"步数={row['agent'].get('step_count', 0)}", flush=True)

    def summarize(fieldkeys, prefix):
        out = {}
        for mk in fieldkeys:
            vals = [r[prefix].get(mk, 0) for r in rows
                    if isinstance(r[prefix].get(mk, 0), (int, float))]
            if vals:
                out[mk] = round(sum(vals) / len(vals), 4)
        return out

    return {"group": "arch", "config": config, "rows": rows,
            "summary": {
                "rag": summarize(["fact_recall", "strict_acc", "doc_count"], "rag"),
                "agent": summarize(["evidence_recall", "step_count", "doc_count"], "agent"),
                "agent_tool_used_rate": round(
                    sum(1 for r in rows if r["agent"].get("tool_used")) / len(rows), 4),
                "agent_type_dist": {
                    t: sum(1 for r in rows if r["agent"].get("type") == t)
                    for t in {r["agent"].get("type") for r in rows}
                },
            }}


# ---------------------------------------------------------------- 报告

def write_benchmark_report(out_dir: Path, groups: Dict[str, Dict]) -> Path:
    L = ["# 攀小智对比实验报告", "",
         "本报告汇总四组对照实验。dev 集用于调参，test 集仅作无偏验证；",
         "样本量 22 题（dev 17 / test 5），结论为方向性结论，不构成强统计显著性。", ""]

    if "ablation" in groups:
        g = groups["ablation"]
        L += ["## 实验 A：检索模块消融", "",
              "| 策略 | dev 证据召回@10 | dev MRR@10 | dev 文档召回@5 | test 证据召回@10 | 延迟(ms) |",
              "|---|---|---|---|---|---|"]
        for r in g["results"]:
            d, t = r["dev"], r["test"]
            L.append(f"| {r['strategy']} | {d['evidence_recall@10']:.3f} | "
                     f"{d['mrr@10']:.4f} | {d['doc_recall@5']:.3f} | "
                     f"{t['evidence_recall@10']:.3f} | {d['avg_latency_ms']:.0f} |")
        L.append("")

    if "grid" in groups:
        g = groups["grid"]
        L += ["## 实验 B：参数网格（切片 × 权重 × 每源片段）", "",
              "| 切片 | 语义:BM25 | 每源片段 | dev 证据召回@10 | dev MRR@10 | test 证据召回@10 |",
              "|---|---|---|---|---|---|"]
        for r in g["results"][:12]:
            d, t = r["dev"], r["test"]
            L.append(f"| {r['chunk_size']}/{r['chunk_overlap']} | "
                     f"{r['semantic_weight']}:{r['bm25_weight']} | {r['max_per_source']} | "
                     f"{d['evidence_recall@10']:.3f} | {d['mrr@10']:.4f} | "
                     f"{t['evidence_recall@10']:.3f} |")
        L.append("")

    if "model" in groups:
        g = groups["model"]
        L += ["## 实验 C：生成模型对比（同一检索上下文）", "",
              "| 模型 | 集合 | fact_recall | strict_acc | 引用合法率 | 平均延迟(ms) |",
              "|---|---|---|---|---|---|"]
        for mk, data in g["by_model"].items():
            for split in ("dev", "test"):
                m = data[split]
                L.append(f"| {mk} | {split} | {m.get('fact_recall', 0):.3f} | "
                         f"{m.get('strict_acc', 0):.3f} | {m.get('citation_valid', 0):.3f} | "
                         f"{m.get('avg_latency_ms', 0):.0f} |")
        L.append("")

    if "arch" in groups:
        g = groups["arch"]
        s = g["summary"]
        L += ["## 实验 D：架构对比", "",
              "| 路径 | 指标 | 值 |", "|---|---|---|"]
        for k, v in s["rag"].items():
            L.append(f"| 快速 RAG | {k} | {v} |")
        for k, v in s["agent"].items():
            L.append(f"| Agent | {k} | {v} |")
        L += [f"| Agent | 工具调用率 | {s['agent_tool_used_rate']} |",
              f"| Agent | 终态分布 | {json.dumps(s['agent_type_dist'], ensure_ascii=False)} |", ""]

    L += ["## 复现说明", "",
          "```bash", "python experiments/run_benchmark.py --group all --reuse-index", "```",
          "", "原始数据见 `results/benchmark/*.json`；每题逐条结果保留在对应 JSON 的 rows/results 字段。"]
    path = out_dir / "report.md"
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(L) + "\n")
    return path


# ---------------------------------------------------------------- 主流程

async def main_async():
    ap = argparse.ArgumentParser(description="攀小智对比实验")
    ap.add_argument("--group", choices=["ablation", "grid", "model", "arch", "all", "report"],
                    default="all")
    ap.add_argument("--chunk-grid", default="512:128,256:64,768:192")
    ap.add_argument("--weights", default="1:1,2:1,3:1")
    ap.add_argument("--max-per-source", default="1,2,3")
    ap.add_argument("--models", default="qwen-plus,qwen3:8b,qwen2.5:3b")
    ap.add_argument("--reuse-index", action="store_true",
                    help="复用持久化 512/128 索引，跳过昂贵的重新嵌入")
    ap.add_argument("--arch-model", default="qwen3:8b",
                    help="D 组架构对比使用的生成模型，默认本地 qwen3:8b（云端欠费时避免失败）")
    args = ap.parse_args()

    out_dir = OUT_DIR
    out_dir.mkdir(parents=True, exist_ok=True)
    cases = load_gold()
    print(f"标注题 {len(cases)} 道（dev {sum(c['split']=='dev' for c in cases)} / "
          f"test {sum(c['split']=='test' for c in cases)}）", flush=True)

    groups: Dict[str, Dict] = {}

    def load_group(name):
        p = out_dir / f"{name}.json"
        if p.exists():
            with open(p, "r", encoding="utf-8") as f:
                return json.load(f)
        return None

    def save_group(name, data):
        with open(out_dir / f"{name}.json", "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        groups[name] = data
        print(f"已写入 {out_dir / (name + '.json')}", flush=True)

    need_store = args.group in ("ablation", "grid", "model", "arch", "all")
    store = None
    if need_store:
        if args.reuse_index:
            print("\n加载持久化索引 ...", flush=True)
            persisted_store.load()
            store = persisted_store
        else:
            print("\n构建默认索引 512/128 ...", flush=True)
            store = build_store(512, 128)

    config = {"top_k": 10, "chunk_size": 512, "chunk_overlap": 128,
              "semantic_weight": 2.0, "bm25_weight": 1.0, "max_per_source": 3}

    if args.group in ("ablation", "all"):
        print("\n===== 实验 A：检索消融 =====", flush=True)
        save_group("ablation", run_ablation(store, cases))

    if args.group in ("grid", "all"):
        print("\n===== 实验 B：参数网格 =====", flush=True)
        save_group("grid", run_grid(args, cases))

    if args.group in ("model", "all"):
        print("\n===== 实验 C：模型对比 =====", flush=True)
        models = [m.strip() for m in args.models.split(",") if m.strip()]
        save_group("model", await run_model_compare(store, cases, models, config))

    if args.group in ("arch", "all"):
        print("\n===== 实验 D：架构对比 =====", flush=True)
        print(f"使用生成模型: {args.arch_model}", flush=True)
        try:
            arch_gen = build_llm(args.arch_model)
        except Exception as exc:
            print(f"本地模型 {args.arch_model} 初始化失败，回退全局模型: {exc}", flush=True)
            arch_gen = llm
        save_group("arch", await run_arch_compare(store, cases, config, arch_gen))

    if args.group == "report" or args.group == "all":
        for name in ("ablation", "grid", "model", "arch"):
            if name not in groups:
                cached = load_group(name)
                if cached:
                    groups[name] = cached
        if groups:
            path = write_benchmark_report(out_dir, groups)
            print(f"\n对比实验报告已生成: {path}", flush=True)


if __name__ == "__main__":
    asyncio.run(main_async())
