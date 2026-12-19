"""Four Biomedical Knowledge Graph Search Tools (1-hop, 2-hop, PageRank, Similarity)."""
from __future__ import annotations

import json
import hashlib
import os
import pickle
import re
import tempfile
from collections import defaultdict
from pathlib import Path
from threading import Lock
from typing import Any

import networkx as nx
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_GRAPH_PATH = ROOT / "data" / "processed" / "evidence_graph.pkl"
DEFAULT_EMB_PATH = ROOT / "result" / "PROJECT_IMPROVEMENT" / "runtime_cache" / "kg_embeddings_v2.npz"
DEFAULT_GRAPH_SHA256 = "a2765dcd6a0b8801537f64945c34779b4802184128266389a6d7fb5cfcacf7c0"
EMBEDDING_MODEL = "sentence-transformers/all-MiniLM-L6-v2"
EMBEDDING_REVISION = "c9745ed1d9f207416be6d2e6f8de32d1f16199bf"


class KnowledgeGraphEngine:
    """Thread-safe in-memory query engine for the leakage-free Evidence Knowledge Graph."""

    def __init__(self, graph_path: Path = DEFAULT_GRAPH_PATH, emb_path: Path = DEFAULT_EMB_PATH,
                 expected_graph_sha256: str | None = None) -> None:
        self.graph_path = Path(graph_path)
        self.emb_path = Path(emb_path)
        expected = expected_graph_sha256 or (
            os.environ.get("PGX_GRAPH_SHA256", DEFAULT_GRAPH_SHA256)
            if self.graph_path.resolve() == DEFAULT_GRAPH_PATH.resolve() else None
        )
        with self.graph_path.open("rb") as f:
            self.graph_sha256 = hashlib.file_digest(f, "sha256").hexdigest()
            if self.graph_sha256 != expected:
                raise ValueError("Graph fingerprint differs from the trusted artifact")
            f.seek(0)
            self.g: nx.MultiDiGraph = pickle.load(f)

        self.simple_u: nx.Graph = nx.Graph()
        for u, v, d in self.g.edges(data=True):
            w = 2.0 if "CPIC" in d.get("source", "") or "ClinPGx" in d.get("source", "") else 1.0
            if self.simple_u.has_edge(u, v):
                self.simple_u[u][v]["weight"] = max(self.simple_u[u][v]["weight"], w)
            else:
                self.simple_u.add_edge(u, v, weight=w)
        for nid in self.g.nodes():
            if nid not in self.simple_u:
                self.simple_u.add_node(nid)

        self._name_index: dict[str, list[str]] = defaultdict(list)
        self._node_ids: list[str] = []
        self._node_texts: list[str] = []
        for nid, data in self.g.nodes(data=True):
            name = str(data.get("name", nid)).strip()
            self._name_index[name.lower()].append(nid)
            self._name_index[nid.lower()].append(nid)
            self._node_ids.append(nid)
            ntype = data.get("node_type", "")
            extra = " ".join(
                str(data.get(k, ""))
                for k in ("symbol", "full_name", "hgnc_id", "rxnorm_id", "meddra_id", "clinical_significance")
                if data.get(k)
            )
            self._node_texts.append(f"{ntype}: {name} {extra}".strip())

        self._global_pr: dict[str, float] | None = None
        self._emb_matrix: np.ndarray | None = None
        self._embedder: Any = None
        self._embedding_lock = Lock()
        self.embedding_identity = {
            "format": 2, "graph_sha256": self.graph_sha256,
            "ordered_node_ids_sha256": hashlib.sha256(json.dumps(self._node_ids, ensure_ascii=False).encode()).hexdigest(),
            "model": EMBEDDING_MODEL, "revision": EMBEDDING_REVISION, "dimension": 384,
        }

    def _get_embedder(self) -> Any:
        if self._embedder is None:
            import torch
            from sentence_transformers import SentenceTransformer

            dev = "cuda" if torch.cuda.is_available() else "cpu"
            self._embedder = SentenceTransformer(EMBEDDING_MODEL, revision=EMBEDDING_REVISION,
                                                 device=dev, local_files_only=True, trust_remote_code=False)
        return self._embedder

    def ensure_embeddings(self, force: bool = False) -> None:
        with self._embedding_lock:
            if self._emb_matrix is not None and not force:
                return
            shape = len(self._node_ids), self.embedding_identity["dimension"]
            if self.emb_path.is_file() and not force:
                try:
                    with np.load(self.emb_path, allow_pickle=False) as cache:
                        identity = json.loads(cache["identity"].item())
                        if identity == self.embedding_identity:
                            cached = cache["embeddings"]
                            if cached.shape == shape and cached.dtype == np.float32 and np.isfinite(cached).all():
                                self._emb_matrix = cached
                                return
                except (OSError, ValueError, KeyError, EOFError):
                    pass
            model = self._get_embedder()
            embs = model.encode(self._node_texts, batch_size=128, show_progress_bar=False,
                                normalize_embeddings=True).astype(np.float32)
            if embs.shape != shape or not np.isfinite(embs).all():
                raise ValueError("Embedder returned invalid shape or values")
            self.emb_path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=self.emb_path.parent, suffix=".npz", delete=False) as handle:
                temporary = Path(handle.name)
                try:
                    np.savez(handle, embeddings=embs, identity=json.dumps(self.embedding_identity))
                    handle.close()
                    os.replace(temporary, self.emb_path)
                finally:
                    temporary.unlink(missing_ok=True)
            self._emb_matrix = embs

    def resolve_entity(self, query: str, node_type: str | None = None) -> list[str]:
        q = (query or "").strip()
        if not q:
            return []
        ql = q.lower()

        def filter_type(ids: list[str]) -> list[str]:
            if not node_type:
                return ids
            return [i for i in ids if self.g.nodes[i].get("node_type", "").lower() == node_type.lower()]

        # 1. Exact node ID or exact name
        if q in self.g:
            return [q]
        if ql in self._name_index:
            hits = filter_type(self._name_index[ql])
            if hits:
                return hits

        # 2. Typed prefix check (e.g. "CYP2C19" -> "gene:CYP2C19")
        for prefix in ("gene", "drug", "variant", "phenotype", "pathway", "side_effect"):
            cand = f"{prefix}:{q.upper() if prefix == 'gene' else ql}"
            if cand in self.g:
                hits = filter_type([cand])
                if hits:
                    return hits

        # 3. Substring / token match
        tokens = [t for t in re.split(r"[\s,;]+", ql) if len(t) >= 2]
        scored: list[tuple[float, str]] = []
        for nid, data in self.g.nodes(data=True):
            if node_type and data.get("node_type", "").lower() != node_type.lower():
                continue
            name = str(data.get("name", "")).lower()
            if ql in name:
                scored.append((10.0 - len(name) * 0.01, nid))
            elif tokens and all(t in name for t in tokens):
                scored.append((5.0 - len(name) * 0.01, nid))
        if scored:
            scored.sort(key=lambda x: -x[0])
            return [nid for _, nid in scored[:5]]
        return []

    def _node_summary(self, nid: str) -> dict[str, Any]:
        d = dict(self.g.nodes[nid])
        d["id"] = nid
        return d

    # ------------------------------------------------------------------ TOOL 1
    def one_hop_search(
        self,
        entity: str,
        relation_filter: str | None = None,
        node_type: str | None = None,
        limit: int = 25,
    ) -> dict[str, Any]:
        """Retrieve direct incoming and outgoing relationships for a given biomedical entity."""
        resolved = self.resolve_entity(entity, node_type=node_type)
        if not resolved:
            return {"tool": "one_hop_search", "query": entity, "resolved_nodes": [], "edges": [], "note": "Entity not found"}

        anchor = resolved[0]
        records: list[dict[str, Any]] = []
        rel_f = relation_filter.upper() if relation_filter else None

        for _, dst, edata in self.g.out_edges(anchor, data=True):
            rel = edata.get("relation", "")
            if rel_f and rel != rel_f:
                continue
            records.append({
                "direction": "outgoing",
                "source_id": anchor,
                "source_name": self.g.nodes[anchor].get("name"),
                "relation": rel,
                "target_id": dst,
                "target_name": self.g.nodes[dst].get("name"),
                "target_type": self.g.nodes[dst].get("node_type"),
                "evidence_source": edata.get("source"),
                "attributes": {k: v for k, v in edata.items() if k not in {"relation", "source"}},
            })

        for src, _, edata in self.g.in_edges(anchor, data=True):
            rel = edata.get("relation", "")
            if rel_f and rel != rel_f:
                continue
            records.append({
                "direction": "incoming",
                "source_id": src,
                "source_name": self.g.nodes[src].get("name"),
                "source_type": self.g.nodes[src].get("node_type"),
                "relation": rel,
                "target_id": anchor,
                "target_name": self.g.nodes[anchor].get("name"),
                "evidence_source": edata.get("source"),
                "attributes": {k: v for k, v in edata.items() if k not in {"relation", "source"}},
            })

        # Prioritize CPIC/ClinPGx/OnSIDES edges over raw ClinVar/DGIdb bulk
        def rank_key(r: dict[str, Any]) -> tuple[int, int]:
            src = str(r.get("evidence_source", ""))
            pri = 0 if ("CPIC" in src or "ClinPGx" in src) else (1 if "OnSIDES" in src else 2)
            lc = int(r["attributes"].get("label_count", 0) or 0)
            return (pri, -lc)

        records.sort(key=rank_key)
        return {
            "tool": "one_hop_search",
            "query": entity,
            "anchor": self._node_summary(anchor),
            "total_edges": len(records),
            "edges": records[:limit],
        }

    # ------------------------------------------------------------------ TOOL 2
    def two_hop_search(
        self,
        entity: str,
        target_type: str | None = None,
        relation_filter: str | None = None,
        limit: int = 25,
    ) -> dict[str, Any]:
        """Retrieve 2-step biomedical paths (entity <-> intermediate <-> target)."""
        resolved = self.resolve_entity(entity)
        if not resolved:
            return {"tool": "two_hop_search", "query": entity, "paths": [], "note": "Entity not found"}

        anchor = resolved[0]
        paths: list[dict[str, Any]] = []
        seen_targets: set[tuple[str, str]] = set()
        rel_f = relation_filter.upper() if relation_filter else None

        def neighbors_with_rel(u: str) -> list[tuple[str, str, str]]:
            res = []
            for _, v, d in self.g.out_edges(u, data=True):
                res.append((v, d.get("relation", ""), d.get("source", "")))
            for v, _, d in self.g.in_edges(u, data=True):
                res.append((v, f"REV:{d.get('relation', '')}", d.get("source", "")))
            return res

        hop1 = neighbors_with_rel(anchor)
        # Rank hop1 intermediates to explore highest-evidence nodes first
        hop1.sort(key=lambda x: (0 if ("CPIC" in x[2] or "ClinPGx" in x[2]) else 1, x[0]))

        for mid, r1, s1 in hop1[:60]:
            if mid == anchor:
                continue
            for tgt, r2, s2 in neighbors_with_rel(mid):
                if tgt == anchor or tgt == mid:
                    continue
                if target_type and self.g.nodes[tgt].get("node_type", "").lower() != target_type.lower():
                    continue
                if rel_f and rel_f not in r1 and rel_f not in r2:
                    continue
                key = (mid, tgt)
                if key in seen_targets:
                    continue
                seen_targets.add(key)
                paths.append({
                    "step1": {
                        "from": self.g.nodes[anchor].get("name"),
                        "relation": r1,
                        "to": self.g.nodes[mid].get("name"),
                        "to_id": mid,
                        "to_type": self.g.nodes[mid].get("node_type"),
                        "source": s1,
                    },
                    "step2": {
                        "from": self.g.nodes[mid].get("name"),
                        "relation": r2,
                        "to": self.g.nodes[tgt].get("name"),
                        "to_id": tgt,
                        "to_type": self.g.nodes[tgt].get("node_type"),
                        "source": s2,
                    },
                })
                if len(paths) >= limit * 3:
                    break
            if len(paths) >= limit * 3:
                break

        paths.sort(
            key=lambda p: (
                0 if ("CPIC" in p["step1"]["source"] or "CPIC" in p["step2"]["source"]) else 1,
                0 if ("ClinPGx" in p["step1"]["source"] or "ClinPGx" in p["step2"]["source"]) else 1,
            )
        )
        return {
            "tool": "two_hop_search",
            "query": entity,
            "anchor": self._node_summary(anchor),
            "total_paths_found": len(paths),
            "paths": paths[:limit],
        }

    # ------------------------------------------------------------------ TOOL 3
    def pagerank_search(
        self,
        seed_entities: list[str] | None = None,
        node_type: str | None = None,
        top_k: int = 15,
    ) -> dict[str, Any]:
        """Compute Global or Personalized PageRank to identify important genes, drugs, pathways, or ADRs."""
        pers: dict[str, float] | None = None
        resolved_seeds: list[str] = []
        if seed_entities:
            for s in seed_entities:
                resolved_seeds.extend(self.resolve_entity(s)[:1])
            resolved_seeds = list(dict.fromkeys(resolved_seeds))
            if resolved_seeds:
                pers = {nid: 0.0 for nid in self.simple_u.nodes()}
                w = 1.0 / len(resolved_seeds)
                for sid in resolved_seeds:
                    pers[sid] = w

        if pers is None:
            if self._global_pr is None:
                self._global_pr = nx.pagerank(self.simple_u, alpha=0.85, weight="weight", max_iter=50)
            scores = self._global_pr
        else:
            scores = nx.pagerank(self.simple_u, alpha=0.85, personalization=pers, weight="weight", max_iter=50)

        ranked = []
        seed_set = set(resolved_seeds)
        for nid, sc in sorted(scores.items(), key=lambda x: -x[1]):
            if nid in seed_set:
                continue
            ndata = self.g.nodes[nid]
            if node_type and ndata.get("node_type", "").lower() != node_type.lower():
                continue
            ranked.append({
                "id": nid,
                "name": ndata.get("name"),
                "node_type": ndata.get("node_type"),
                "score": round(float(sc), 6),
            })
            if len(ranked) >= top_k:
                break

        return {
            "tool": "pagerank_search",
            "mode": "personalized" if pers else "global",
            "seeds": resolved_seeds,
            "node_type_filter": node_type,
            "results": ranked,
        }

    # ------------------------------------------------------------------ TOOL 4
    def similarity_search(
        self,
        query: str,
        node_type: str | None = None,
        top_k: int = 10,
    ) -> dict[str, Any]:
        """Find semantically and structurally similar entities (or match clinical profiles) in the KG."""
        self.ensure_embeddings()
        model = self._get_embedder()
        q_emb = model.encode([query], normalize_embeddings=True)[0].astype(np.float32)
        sims = self._emb_matrix @ q_emb

        # Optional structural boost if query matches a node in KG
        anchor_hits = self.resolve_entity(query, node_type=node_type)
        anchor_nbrs: set[str] = set()
        if anchor_hits:
            anchor_nbrs = set(self.simple_u.neighbors(anchor_hits[0]))

        order = np.argsort(-sims)
        results = []
        for idx in order:
            nid = self._node_ids[int(idx)]
            ndata = self.g.nodes[nid]
            if node_type and ndata.get("node_type", "").lower() != node_type.lower():
                continue
            sem_score = float(sims[int(idx)])
            jaccard = 0.0
            if anchor_nbrs and nid != anchor_hits[0]:
                nbrs = set(self.simple_u.neighbors(nid))
                union = anchor_nbrs | nbrs
                if union:
                    jaccard = len(anchor_nbrs & nbrs) / len(union)
            combined = 0.8 * sem_score + 0.2 * jaccard
            results.append({
                "id": nid,
                "name": ndata.get("name"),
                "node_type": ndata.get("node_type"),
                "semantic_similarity": round(sem_score, 4),
                "structural_jaccard": round(jaccard, 4),
                "score": round(combined, 4),
            })
            if len(results) >= top_k * 2:
                break

        results.sort(key=lambda x: -x["score"])
        return {
            "tool": "similarity_search",
            "query": query,
            "node_type_filter": node_type,
            "results": results[:top_k],
        }


if __name__ == "__main__":
    eng = KnowledgeGraphEngine()
    print("Loaded KG:", eng.g.number_of_nodes(), "nodes,", eng.g.number_of_edges(), "edges")
    eng.ensure_embeddings()
    print("One-hop CYP2C19:", json.dumps(eng.one_hop_search("CYP2C19", limit=5), indent=2))
    print("Two-hop clopidogrel:", json.dumps(eng.two_hop_search("clopidogrel", target_type="SideEffect", limit=5), indent=2))
    print("PageRank [CYP2C19, clopidogrel]:", json.dumps(eng.pagerank_search(["CYP2C19", "clopidogrel"], top_k=5), indent=2))
    print("Similarity 'warfarin bleeding risk VKORC1':", json.dumps(eng.similarity_search("warfarin bleeding risk VKORC1", top_k=5), indent=2))
