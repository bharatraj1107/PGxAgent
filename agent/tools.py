"""Tool wrappers and JSON schemas for the 4 Biomedical Knowledge Graph tools."""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(r"E:\final_year")
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from graph.graph_tools import KnowledgeGraphEngine

TOOL_SCHEMAS = [
    {
        "name": "one_hop_search",
        "description": "Retrieve direct 1-hop relationships for a gene, variant, drug, phenotype, pathway, or side effect.",
        "parameters": {
            "entity": "Entity name or ID (e.g., 'CYP2C19', 'warfarin', 'rs4244285')",
            "relation_filter": "Optional relation type (GENE_HAS_VARIANT, GENE_AFFECTS_DRUG_RESPONSE, DRUG_CAUSES_ADVERSE_EFFECT, DRUG_TREATS_CONDITION, GENE_PARTICIPATES_IN_PATHWAY, DRUG_INTERACTS_WITH_DRUG, VARIANT_ASSOCIATED_WITH_PHENOTYPE)",
            "limit": "Max edges to return (default 12)",
        },
    },
    {
        "name": "two_hop_search",
        "description": "Retrieve 2-hop biomedical paths linking an entity through intermediates to a target type.",
        "parameters": {
            "entity": "Starting entity name (e.g., 'clopidogrel', 'CYP2C9')",
            "target_type": "Optional target node type (Gene, Drug, Phenotype, BiologicalPathway, SideEffect, GeneticVariant)",
            "limit": "Max paths to return (default 10)",
        },
    },
    {
        "name": "pagerank_search",
        "description": "Run Personalized PageRank from seed entities to find the most central genes, drugs, pathways, or side effects.",
        "parameters": {
            "seed_entities": "List of seed entity names (e.g., ['CYP2C9', 'VKORC1', 'warfarin'])",
            "node_type": "Optional node type filter",
            "top_k": "Number of ranked entities (default 8)",
        },
    },
    {
        "name": "similarity_search",
        "description": "Find semantically and structurally similar biomedical entities or clinical profiles in the knowledge graph.",
        "parameters": {
            "query": "Clinical text or entity query (e.g., 'statin myopathy SLCO1B1')",
            "node_type": "Optional node type filter",
            "top_k": "Number of similar results (default 8)",
        },
    },
]


class GraphToolExecutor:
    """Executes the 4 KG tools with call tracing, timing, and compact serialization."""

    def __init__(self, engine: KnowledgeGraphEngine | None = None, use_cache: bool = True) -> None:
        self.engine = engine or KnowledgeGraphEngine()
        self.use_cache = use_cache
        self._cache: dict[str, dict[str, Any]] = {}
        self.cache_hits = 0
        self.cache_misses = 0
        self._cache_file = ROOT / "result/PROJECT_IMPROVEMENT/runtime_cache/tool_cache_v2.json"
        if use_cache and self._cache_file.exists():
            try:
                loaded = json.loads(self._cache_file.read_text(encoding="utf-8"))
                if loaded.get("identity") == self.engine.embedding_identity and isinstance(loaded.get("entries"), dict):
                    self._cache.update(loaded["entries"])
            except (OSError, ValueError, AttributeError):
                pass

    def execute(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(arguments, dict):
            return {"tool": name, "error": "Expected object arguments"}
        for key in ("limit", "top_k"):
            if key in arguments and (type(arguments[key]) is not int or not 1 <= arguments[key] <= 25):
                return {"tool": name, "error": f"{key} must be an integer between 1 and 25"}
        if any(key in arguments and arguments[key] is not None and
               (not isinstance(arguments[key], str) or len(arguments[key]) > 240)
               for key in ("entity", "query", "node_type", "target_type", "relation_filter")):
            return {"tool": name, "error": "Invalid text argument"}
        seeds = arguments.get("seed_entities")
        if isinstance(seeds, str):
            seeds = [s.strip() for s in seeds.split(",") if s.strip()]
        if seeds is not None and (not isinstance(seeds, list) or len(seeds) > 8 or
                                  any(not isinstance(s, str) or len(s) > 100 for s in seeds)):
            return {"tool": name, "error": "Invalid seed entities"}
        ck = f"{name}:{json.dumps(arguments or {}, sort_keys=True)}"
        if self.use_cache and ck in self._cache:
            self.cache_hits += 1
            return dict(self._cache[ck])
        self.cache_misses += 1
        t0 = time.perf_counter()
        if name == "one_hop_search":
            res = self.engine.one_hop_search(
                entity=str(arguments.get("entity", "")),
                relation_filter=arguments.get("relation_filter"),
                node_type=arguments.get("node_type"),
                limit=int(arguments.get("limit", 12)),
            )
        elif name == "two_hop_search":
            res = self.engine.two_hop_search(
                entity=str(arguments.get("entity", "")),
                target_type=arguments.get("target_type"),
                relation_filter=arguments.get("relation_filter"),
                limit=int(arguments.get("limit", 10)),
            )
        elif name == "pagerank_search":
            res = self.engine.pagerank_search(
                seed_entities=seeds,
                node_type=arguments.get("node_type"),
                top_k=int(arguments.get("top_k", 8)),
            )
        elif name == "similarity_search":
            res = self.engine.similarity_search(
                query=str(arguments.get("query", "")),
                node_type=arguments.get("node_type"),
                top_k=int(arguments.get("top_k", 8)),
            )
        else:
            res = {"error": f"Unknown tool: {name}"}

        res["latency_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
        if self.use_cache and len(self._cache) < 20000:
            self._cache[ck] = dict(res)
        return res

    def cache_stats(self) -> dict[str, int | float]:
        tot = self.cache_hits + self.cache_misses
        return {
            "entries": len(self._cache),
            "hits": self.cache_hits,
            "misses": self.cache_misses,
            "hit_rate": round(self.cache_hits / tot, 4) if tot else 0.0,
        }

    def save_cache(self, path: Path | None = None) -> int:
        out_p = path or self._cache_file
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps({"identity": self.engine.embedding_identity, "entries": self._cache}), encoding="utf-8")
        return len(self._cache)

    @staticmethod
    def compact_format(result: dict[str, Any], max_chars: int = 1600) -> str:
        """Compress tool output for LLM prompt injection without losing key biomedical identifiers."""
        tool = result.get("tool", "")
        lines = [f"[{tool}]"]
        if tool == "one_hop_search":
            anc = result.get("anchor") or {}
            if anc and max_chars > 200:
                lines.append(f"Anchor: {anc.get('name')} ({anc.get('node_type')}, id={anc.get('id')})")
            for e in result.get("edges", [])[:12]:
                attrs = e.get("attributes") or {}
                extra = " ".join(f"{k}={v}" for k, v in list(attrs.items())[:2] if v) if max_chars > 200 else ""
                src_db = str(e.get("evidence_source") or "").split(";")[0]
                lines.append(f"- {e.get('source_name')} --[{e.get('relation')}]--> {e.get('target_name')} ({src_db} {extra})".strip())
        elif tool == "two_hop_search":
            for p in result.get("paths", [])[:10]:
                s1, s2 = p["step1"], p["step2"]
                lines.append(f"- {s1['from']} --[{s1['relation']}]--> {s1['to']} -> {s2['to']} ({s2['to_type']})")
        elif tool == "pagerank_search":
            if max_chars > 200:
                lines.append(f"Mode={result.get('mode')}, Seeds={result.get('seeds')}")
            for r in result.get("results", [])[:10]:
                lines.append(f"- {r['name']} ({r['node_type']}, score={r['score']})")
        elif tool == "similarity_search":
            for r in result.get("results", [])[:10]:
                lines.append(f"- {r['name']} ({r['node_type']}, sim={r['score']})")
        else:
            lines.append(json.dumps(result))
        txt = "\n".join(lines)
        return txt[:max_chars]
