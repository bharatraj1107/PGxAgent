"""FastAPI AI Agent & Knowledge Graph Microservice (Port 8001)."""
from __future__ import annotations

import os
import hmac
import json
import re
import math
import sys
from pathlib import Path
from threading import Lock
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent.tools import GraphToolExecutor
from agent.artifact_identity import REFERENCE_ADAPTER, reference_identity
from agent.assessment_contract import SCHEMA_VERSION, strict_decision
from backend.fastapi.hybrid_router import route_hybrid_assessment
from graph.graph_tools import KnowledgeGraphEngine
from evaluation.metrics.clinical_metrics import _extract_tool_edges, _norm_text

def service_auth(x_pgx_service_token: str = Header(default="")) -> None:
    expected = os.environ.get("PGX_SERVICE_TOKEN", "")
    if len(expected) < 32:
        raise HTTPException(503, "AI service credentials are not configured")
    if not hmac.compare_digest(x_pgx_service_token.encode(), expected.encode()):
        raise HTTPException(401, "AI service authentication required")


app = FastAPI(title="PGx AI Clinical Decision Support Service", version="2.0.0",
              dependencies=[Depends(service_auth)], docs_url=None, redoc_url=None, openapi_url=None)
_engine: KnowledgeGraphEngine | None = None
_executor: GraphToolExecutor | None = None
_runner: Any = None
_loaded_identity: dict | None = None
_engine_lock = Lock()
_inference_lock = Lock()
_warfarin_ensemble_lock = Lock()
_warfarin_ensemble_bundle: dict[str, Any] | None = None
_warfarin_ensemble_load_failed = False
SAFETY_CONFIG_PATH = Path(__file__).with_name("safety_config.json")
SCOPE_CONFIG_PATH = Path(__file__).with_name("scope.json")
WARFARIN_ENSEMBLE_PATH = ROOT / "result" / "90_plus_optimization" / "warfarin_best_ensemble.pkl"


def _get_warfarin_ensemble() -> dict[str, Any] | None:
    """Lazy thread-safe loader for the optimized site-CV SLSQP warfarin ensemble."""
    global _warfarin_ensemble_bundle, _warfarin_ensemble_load_failed
    if _warfarin_ensemble_bundle is not None:
        return _warfarin_ensemble_bundle
    if _warfarin_ensemble_load_failed or not WARFARIN_ENSEMBLE_PATH.is_file():
        return None
    with _warfarin_ensemble_lock:
        if _warfarin_ensemble_bundle is not None:
            return _warfarin_ensemble_bundle
        try:
            import pickle
            with WARFARIN_ENSEMBLE_PATH.open("rb") as fh:
                _warfarin_ensemble_bundle = pickle.load(fh)
        except Exception:
            _warfarin_ensemble_load_failed = True
            return None
    return _warfarin_ensemble_bundle


def predict_warfarin_ensemble_and_interval(pat: dict[str, Any], primary_dose: float | None = None) -> dict[str, Any] | None:
    """Compute SLSQP site-CV ensemble warfarin dose and calibrated q90 conformal interval."""
    bundle = _get_warfarin_ensemble()
    if bundle is None:
        return None
    try:
        import numpy as np
        import pandas as pd
        from tools.evaluate_iwpc_development import bin_dose, cyp_category, vk_category

        def _parse_age(val: Any) -> float:
            if val is None:
                return float("nan")
            if isinstance(val, (int, float)):
                return float(val) if math.isfinite(float(val)) else float("nan")
            s = str(val).strip()
            m = re.match(r"^\s*(\d+)\s*-\s*(\d+)\s*$", s)
            if m:
                return (float(m.group(1)) + float(m.group(2))) / 2.0
            m2 = re.match(r"^\s*(\d+)\s*\+?\s*$", s)
            if m2:
                return float(m2.group(1)) + (5.0 if "+" in s else 0.0)
            return float("nan")

        def _to_float(val: Any) -> float:
            if val is None:
                return float("nan")
            if isinstance(val, (int, float)):
                return float(val) if math.isfinite(float(val)) else float("nan")
            s = str(val).strip().lower()
            if s in ("", "na", "n/a", "none", "null", "unknown"):
                return float("nan")
            try:
                v = float(s)
                return v if math.isfinite(v) else float("nan")
            except ValueError:
                return float("nan")

        labs = pat.get("lab_results") or {}
        geno = pat.get("genotype") or {}
        meds = {str(m).strip().lower() for m in (pat.get("current_medications") or [])}

        age = _parse_age(pat.get("age"))
        ht = _to_float(labs.get("height_cm"))
        wt = _to_float(labs.get("weight_kg"))
        target_inr = _to_float(labs.get("target_inr"))
        if not math.isfinite(target_inr):
            target_inr = 2.5

        bmi = (wt / ((ht / 100.0) ** 2)) if (math.isfinite(wt) and math.isfinite(ht) and ht > 50) else float("nan")
        bsa = math.sqrt((ht * wt) / 3600.0) if (math.isfinite(wt) and math.isfinite(ht) and ht > 0 and wt > 0) else float("nan")

        cyp_cat = str(cyp_category(pat) or "unrecognized")
        vk_cat = str(vk_category(pat) or "unrecognized")
        vk_a_count = {"A/A": 2.0, "A/G": 1.0, "G/A": 1.0, "G/G": 0.0}.get(vk_cat, float("nan"))

        cyp_raw = str(geno.get("CYP2C9") or "").strip()
        n_star2 = float(cyp_raw.count("*2")) if cyp_raw else float("nan")
        n_star3 = float(cyp_raw.count("*3")) if cyp_raw else float("nan")
        cyp_as = float("nan")
        if cyp_raw and "/" in cyp_raw:
            parts = [p.strip() for p in cyp_raw.split("/", 1)]
            as_map = {"*1": 1.0, "*2": 0.5, "*3": 0.0, "*5": 0.0, "*6": 0.0, "*8": 0.5, "*11": 0.5, "*13": 0.0, "*14": 0.5}
            if parts[0] in as_map and parts[1] in as_map:
                cyp_as = as_map[parts[0]] + as_map[parts[1]]

        inducer = float(bool(pat.get("enzyme_inducer_coadmin")) or any(x in meds for x in ("carbamazepine", "phenytoin", "rifampin", "rifampicin")))
        amiod = float(bool(pat.get("amiodarone_coadmin")) or ("amiodarone" in meds))
        statin = float(any("statin" in m for m in meds))
        aspirin = float("aspirin" in meds)
        anc = str(pat.get("ancestry_population") or "Unknown").strip()
        sex = str(pat.get("sex") or "Unknown").strip()

        age_x_vk = age * (vk_a_count if math.isfinite(vk_a_count) else 0.5) if math.isfinite(age) else float("nan")
        bsa_x_cyp = bsa * (cyp_as if math.isfinite(cyp_as) else 1.5) if math.isfinite(bsa) else float("nan")

        row = {
            "age": age, "height_cm": ht, "weight_kg": wt, "bmi": bmi, "bsa": bsa,
            "target_inr": target_inr, "vk_a_count": vk_a_count, "cyp_n_star2": n_star2,
            "cyp_n_star3": n_star3, "cyp_activity_score": cyp_as, "enzyme_inducer": inducer,
            "amiodarone": amiod, "statin": statin, "aspirin": aspirin,
            "ht_missing": float(not math.isfinite(ht)), "wt_missing": float(not math.isfinite(wt)),
            "vk_missing": float(not math.isfinite(vk_a_count)), "cyp_missing": float(not math.isfinite(cyp_as)),
            "age_x_vk": age_x_vk, "bsa_x_cyp": bsa_x_cyp,
            "cyp_cat": cyp_cat, "vk_cat": vk_cat, "ancestry": anc, "sex": sex,
        }
        X_df = pd.DataFrame([row])
        weights = np.asarray(bundle["weights"], dtype=np.float64)
        preds = []
        for name in bundle["top_names"]:
            p_sqrt = bundle["models"][name].predict(X_df)[0]
            preds.append(float(np.clip(p_sqrt, 1.5, 13.5) ** 2))
        ens_dose = float(np.clip(np.dot(weights, preds), 3.5, 175.0))
        q80 = float(bundle["conformal_q80_mg_week"])
        q90 = float(bundle["conformal_q90_mg_week"])
        center = float(primary_dose) if primary_dose is not None else ens_dose
        return {
            "method": "slsqp_site_cv_ensemble_sqrt",
            "predicted_dose_mg_week": round(ens_dose, 2),
            "recommended_bin_action": bin_dose(ens_dose),
            "conformal_q80_half_width_mg_week": round(q80, 2),
            "conformal_q90_half_width_mg_week": round(q90, 2),
            "conformal_q90_interval_mg_week": [
                round(max(3.5, center - q90), 2),
                round(min(175.0, center + q90), 2),
            ],
            "ensemble_q90_interval_mg_week": [
                round(max(3.5, ens_dose - q90), 2),
                round(min(175.0, ens_dose + q90), 2),
            ],
            "artifact_path": "result/90_plus_optimization/warfarin_best_ensemble.pkl",
        }
    except Exception:
        return None


def load_safety_config() -> dict[str, Any]:
    shared_path = ROOT / "shared" / "safety_rules.json"
    if shared_path.exists():
        with shared_path.open("r", encoding="utf-8") as fh:
            return json.load(fh)
    with SAFETY_CONFIG_PATH.open("r", encoding="utf-8") as fh:
        return json.load(fh)


def load_scope_config() -> dict[str, Any]:
    with SCOPE_CONFIG_PATH.open("r", encoding="utf-8") as fh:
        return json.load(fh)


def _extract_inr_status(lab_results: dict[str, Any]) -> tuple[float, bool]:
    """Returns (inr_value_or_nan, inr_key_present)."""
    for key, val in (lab_results or {}).items():
        if str(key).strip().lower() == "inr":
            if val is None or (isinstance(val, str) and not val.strip()):
                return (float("nan"), False)
            try:
                num = float(val)
            except (TypeError, ValueError):
                return (float("nan"), True)
            if not math.isfinite(num):
                return (float("nan"), True)
            return (num, True)
    return (float("nan"), False)


def _has_active_bleeding(text: str, cfg: dict[str, Any]) -> bool:
    if not text:
        return False
    bleed_terms = [re.escape(t) for t in cfg.get("bleeding_terms", []) if t]
    neg_terms = [t for t in cfg.get("negation_terms", []) if t]
    hist_terms = [t for t in cfg.get("historical_patterns", []) if t]
    if not bleed_terms:
        return False
    bleed_re = re.compile(r"\b(?:" + "|".join(bleed_terms) + r")\b", re.I)
    neg_re = re.compile(r"\b(?:" + "|".join(neg_terms) + r")\b", re.I) if neg_terms else None
    hist_re = re.compile(r"\b(?:" + "|".join(hist_terms) + r")\b", re.I) if hist_terms else re.compile(r"\b(?:history of|prior|previous|\d+\s+(?:day|week|month|year)s?\s+ago|years?\s+ago|in\s+(?:19|20)\d{2})\b", re.I)
    for clause in re.split(r"[.;,\n\r()]+|\b(?:with|and|but)\b", text, flags=re.I):
        m = bleed_re.search(clause)
        if not m:
            continue
        if neg_re and neg_re.search(clause[:m.start()]):
            continue
        if hist_re.search(clause):
            continue
        return True
    return False


def _collect_clinical_text(pat: dict[str, Any]) -> str:
    parts: list[str] = []
    if pat.get("symptoms"):
        parts.append(str(pat["symptoms"]))
    if pat.get("clinical_indication"):
        parts.append(str(pat["clinical_indication"]))
    for h in (pat.get("medical_history") or []):
        if isinstance(h, str) and h.strip():
            parts.append(h.strip())
    for v in (pat.get("past_visits") or []):
        if isinstance(v, str) and v.strip():
            parts.append(v.strip())
        elif isinstance(v, dict) and v.get("note"):
            parts.append(str(v["note"]).strip())
    return " ; ".join(parts)


def validate_gene_and_drug_whitelist(pat: dict[str, Any], scope: dict[str, Any] | None = None) -> dict[str, str]:
    """Reject unknown genes or target drugs before invoking the model (V5/W4)."""
    scope = scope or load_scope_config()
    genes_map = {g.strip().upper(): lvl for g, lvl in (scope.get("genes") or {}).items()}
    gene_syn = {k.strip().upper(): v.strip().upper() for k, v in (scope.get("gene_synonyms") or {}).items()}
    drug_syn = {k.strip().lower(): v.strip().lower() for k, v in (scope.get("drug_synonyms") or {}).items()}
    allowed_drugs = {d.strip().lower() for d in scope.get("allowed_drugs", [])}

    def norm_gene(g: str) -> str:
        up = g.strip().upper()
        return gene_syn.get(up, up)

    def norm_drug(d: str) -> str:
        lo = d.strip().lower()
        return drug_syn.get(lo, lo)

    genes_to_check: list[str] = []
    if pat.get("gene"):
        genes_to_check.extend(g.strip() for g in str(pat["gene"]).split(",") if g.strip())
    if isinstance(pat.get("genotype"), dict):
        genes_to_check.extend(str(g).strip() for g in pat["genotype"].keys() if str(g).strip())

    unknown_genes = sorted({g for g in genes_to_check if norm_gene(g) not in genes_map})
    if unknown_genes:
        raise HTTPException(
            status_code=422,
            detail=f"Unknown or unsupported gene(s): {', '.join(unknown_genes)}. Supported genes are listed in backend/fastapi/scope.json.",
        )

    target_drug = str(pat.get("target_drug") or "").strip()
    if target_drug and norm_drug(target_drug) not in allowed_drugs:
        raise HTTPException(
            status_code=422,
            detail=f"Unknown or unsupported target drug: '{target_drug}'. Supported drugs are listed in backend/fastapi/scope.json.",
        )
    return {norm_gene(g): genes_map[norm_gene(g)] for g in genes_to_check if norm_gene(g) in genes_map}


def apply_post_model_safety_rules(
    pat: dict[str, Any],
    decision: dict[str, Any] | None,
    blocks: list[str],
    cfg: dict[str, Any] | None = None,
    scope: dict[str, Any] | None = None,
) -> list[str]:
    """Post-model deterministic safety checks applied to ANY action (G3/X2)."""
    cfg = cfg or load_safety_config()
    scope = scope or load_scope_config()
    drug_syn = {k.strip().lower(): v.strip().lower() for k, v in (scope.get("drug_synonyms") or {}).items()}
    updated = list(blocks)

    def norm_drug(d: str) -> str:
        lo = str(d).strip().lower()
        return drug_syn.get(lo, lo)

    raw_meds = [str(m).strip().lower() for m in (pat.get("current_medications") or []) if str(m).strip()]
    meds_norm = [norm_drug(m) for m in raw_meds]
    raw_target = str(pat.get("target_drug") or (raw_meds[0] if raw_meds else "")).strip().lower()
    target_norm = norm_drug(raw_target)
    codes = cfg.get("reason_codes") or {}
    vka_set = {norm_drug(a) for a in cfg.get("vitamin_k_antagonists", ["warfarin", "warfarin sodium", "s-warfarin", "coumadin", "jantoven"])}
    anticoagulants = {norm_drug(a) for a in cfg.get("anticoagulants", [])}
    on_vka = (
        raw_target in vka_set
        or target_norm in vka_set
        or any(m in vka_set or mn in vka_set for m, mn in zip(raw_meds, meds_norm))
    )
    on_anticoagulant = (
        on_vka
        or raw_target in anticoagulants
        or target_norm in anticoagulants
        or any(m in anticoagulants or mn in anticoagulants for m, mn in zip(raw_meds, meds_norm))
    )

    inr_limit = float(cfg.get("inr_upper_limit", cfg.get("anticoagulant_inr_upper_limit", 3.5)))
    inr, inr_present = _extract_inr_status(pat.get("lab_results") or {})
    inr_unreadable = on_vka and inr_present and not math.isfinite(inr)
    high_inr = on_vka and math.isfinite(inr) and inr > inr_limit
    bleeding = on_anticoagulant and _has_active_bleeding(_collect_clinical_text(pat), cfg)

    if high_inr or bleeding or inr_unreadable:
        c_lab = codes.get("critical_lab", "critical_lab_review_required")
        if c_lab not in updated:
            updated.append(c_lab)
        if inr_unreadable:
            c_unr = codes.get("unreadable_inr", "inr_unreadable_review")
            if c_unr not in updated:
                updated.append(c_unr)
        if high_inr:
            c_hi = codes.get("high_inr", "anticoagulant_inr_above_limit")
            if c_hi not in updated:
                updated.append(c_hi)
        if bleeding:
            c_bl = codes.get("active_bleeding", "active_bleeding_symptoms")
            if c_bl not in updated:
                updated.append(c_bl)

    if decision and decision.get("action") == "higher_dose":
        c_di = codes.get("dose_increase", "dose_increase_requires_clinician_review")
        if c_di not in updated:
            updated.append(c_di)

    return updated


def get_executor() -> GraphToolExecutor:
    global _engine, _executor
    with _engine_lock:
        if _executor is None:
            _engine = KnowledgeGraphEngine()
            _executor = GraphToolExecutor(_engine, use_cache=False)
    return _executor


def get_runner():
    global _runner, _loaded_identity
    if _runner is None and os.environ.get("PGX_LOAD_LLM", "1") == "1":
        from agent.inference import PGxAgentRunner

        try:
            identity = reference_identity()
            runner = PGxAgentRunner(adapter_path=ROOT / REFERENCE_ADAPTER, executor=get_executor())
            if not runner.model.active_adapters or reference_identity() != identity:
                raise ValueError("Reference adapter could not be attested after loading")
        except (OSError, ValueError, RuntimeError, AttributeError) as exc:
            raise HTTPException(503, "Pinned reference model could not be loaded") from exc
        _runner, _loaded_identity = runner, identity
    return _runner


class PatientPayload(BaseModel):
    """
    Patient data payload for AI assessment.
    
    SECURITY NOTE: metabolizer_phenotype is intentionally EXCLUDED.
    The phenotype is derived from genotype and must NOT be sent to the model
    to prevent data leakage during training/evaluation (A2 requirement).
    """
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    patient_id: str = Field(min_length=1, max_length=80)
    age: int = Field(ge=0, le=130, strict=True)
    sex: str = Field(default="Unknown", max_length=32)
    ancestry_population: str = Field(default="Unknown", max_length=100)
    symptoms: str = Field(default="", max_length=1000)
    lab_results: dict[str, Any] = Field(default_factory=dict)
    genotype: dict[str, Any] = Field(default_factory=dict)
    gene: str = Field(default="", max_length=160)
    star_allele: str = Field(default="", max_length=200)
    target_drug: str = Field(default="", max_length=128)
    clinical_indication: str = Field(default="", max_length=250)
    # metabolizer_phenotype: REMOVED - must not be sent to model (A2)
    current_medications: list[str] = Field(default_factory=list, max_length=30)
    medical_history: list[str] = Field(default_factory=list, max_length=30)
    past_visits: list[str] = Field(default_factory=list, max_length=30)


class PageRankPayload(BaseModel):
    seed_entities: list[str] = Field(default_factory=list)
    node_type: str | None = None
    top_k: int = Field(default=8, ge=1, le=25)


@app.get("/health")
def health() -> dict[str, Any]:
    import torch

    kg_nodes = 0
    kg_edges = 0
    kg_available = False
    try:
        ex = get_executor()
        kg_nodes = ex.engine.g.number_of_nodes()
        kg_edges = ex.engine.g.number_of_edges()
        kg_available = True
    except Exception:
        pass

    return {
        "status": "ok",
        "model_mode": "hybrid_with_llm" if os.environ.get("PGX_LOAD_LLM", "1") == "1" else "rules_and_warfarin_only",
        "kg_available": kg_available,
        "kg_nodes": kg_nodes,
        "kg_edges": kg_edges,
        "cuda_available": torch.cuda.is_available(),
        "model": _loaded_identity,
        "configured_checkpoint": REFERENCE_ADAPTER.as_posix(),
    }


@app.get("/kg/search")
def kg_search(q: str = Query(..., min_length=1, max_length=180), node_type: str | None = None) -> dict[str, Any]:
    ex = get_executor()
    hits = ex.engine.resolve_entity(q, node_type=node_type)
    return {"query": q, "matches": [ex.engine._node_summary(h) for h in hits[:25]]}


@app.get("/kg/one-hop")
def kg_one_hop(entity: str, relation_filter: str | None = None, limit: int = Query(15, ge=1, le=25)) -> dict[str, Any]:
    return get_executor().execute("one_hop_search", {"entity": entity, "relation_filter": relation_filter, "limit": limit})


@app.get("/kg/two-hop")
def kg_two_hop(entity: str, target_type: str | None = None, limit: int = Query(12, ge=1, le=25)) -> dict[str, Any]:
    return get_executor().execute("two_hop_search", {"entity": entity, "target_type": target_type, "limit": limit})


@app.post("/kg/pagerank")
def kg_pagerank(payload: PageRankPayload) -> dict[str, Any]:
    return get_executor().execute("pagerank_search", payload.model_dump())


@app.get("/kg/similarity")
def kg_similarity(query: str, node_type: str | None = None, top_k: int = Query(8, ge=1, le=25)) -> dict[str, Any]:
    return get_executor().execute("similarity_search", {"query": query, "node_type": node_type, "top_k": top_k})


@app.get("/kg/subgraph")
def kg_subgraph(entities: str = Query("CYP2C19,clopidogrel", max_length=600)) -> dict[str, Any]:
    ex = get_executor()
    g = ex.engine.g
    seeds = []
    for tok in entities.split(",")[:8]:
        seeds.extend(ex.engine.resolve_entity(tok.strip())[:1])
    keep = set(seeds)
    for s in sorted(keep):
        for _, dst, d in list(g.out_edges(s, data=True))[:12]:
            keep.add(dst)
        for src, _, d in list(g.in_edges(s, data=True))[:8]:
            keep.add(src)
    nodes = [{"id": n, "label": g.nodes[n].get("name", n), "type": g.nodes[n].get("node_type", "Unknown")} for n in sorted(keep)]
    edges = [
        {"source": u, "target": v, "relation": d.get("relation", ""), "source_db": d.get("source", "")}
        for u, v, d in g.out_edges(sorted(keep), data=True)
        if v in keep
    ]
    return {"nodes": nodes, "edges": edges[:120]}


def parse_sections(text: str) -> dict[str, str]:
    headings = ["PATIENT ASSESSMENT:", "EVIDENCE:", "PLAN:", "SAFETY:"]
    sections = {h[:-1]: "" for h in headings}
    cur = None
    for line in text.splitlines():
        matched = False
        for h in headings:
            if line.strip().startswith(h):
                cur = h[:-1]
                rest = line.strip()[len(h):].strip()
                if rest:
                    sections[cur] += rest + "\n"
                matched = True
                break
        if not matched and cur:
            sections[cur] += line + "\n"
    return {k: v.strip() for k, v in sections.items()}


@app.post("/assess")
def assess_patient(payload: PatientPayload) -> dict[str, Any]:
    pat = payload.model_dump()
    if not pat["gene"] and pat["genotype"]:
        pat["gene"] = ", ".join(pat["genotype"].keys())

    safety_cfg = load_safety_config()
    scope_cfg = load_scope_config()
    gene_support_levels = validate_gene_and_drug_whitelist(pat, scope_cfg)

    # Task 2: Zero-leak hybrid routing (IWPC warfarin -> CPIC rules -> LLM fallback)
    hybrid = route_hybrid_assessment(pat, llm_fallback=None)
    if not hybrid.get("abstained") and hybrid.get("route") in ("deterministic_iwpc_warfarin", "deterministic_cpic_rule_engine", "cpic_missing_call_guard"):
        expected_drug = (
            pat["target_drug"]
            or hybrid.get("inferred_target_drug")
            or (pat["current_medications"][0] if pat["current_medications"] else "unknown")
        )
        gene_key = next(iter(pat["genotype"].keys()), pat["gene"].split(",")[0].strip() if pat["gene"] else "PGX")
        warfarin_ensemble_detail = None
        warfarin_q90_interval = None
        warfarin_q90_half_width = None
        if hybrid["route"] == "deterministic_iwpc_warfarin":
            w = hybrid["warfarin_detail"]
            routing_source = "iwpc_warfarin" if w["method"] == "published_iwpc_pgx_formula" else "ridge_warfarin"
            numeric_dose = w["predicted_dose_mg_week"]
            chosen_action = hybrid["action"]
            chosen_method = w["method"]

            warfarin_ensemble_detail = predict_warfarin_ensemble_and_interval(pat, primary_dose=numeric_dose)
            if warfarin_ensemble_detail is not None:
                warfarin_q90_half_width = warfarin_ensemble_detail["conformal_q90_half_width_mg_week"]
                if os.environ.get("PGX_USE_WARFARIN_ENSEMBLE", "0") == "1":
                    routing_source = "ensemble_warfarin"
                    numeric_dose = warfarin_ensemble_detail["predicted_dose_mg_week"]
                    chosen_action = warfarin_ensemble_detail["recommended_bin_action"]
                    chosen_method = warfarin_ensemble_detail["method"]
                    warfarin_q90_interval = warfarin_ensemble_detail["ensemble_q90_interval_mg_week"]
                else:
                    warfarin_q90_interval = warfarin_ensemble_detail["conformal_q90_interval_mg_week"]

            interval_txt = (
                f" (90% conformal interval: {warfarin_q90_interval[0]}-{warfarin_q90_interval[1]} mg/week, ±{warfarin_q90_half_width} mg/week)"
                if warfarin_q90_interval is not None
                else ""
            )
            resp_text = (
                f"Deterministic warfarin dosing ({chosen_method}): {numeric_dose} mg/week{interval_txt} "
                f"-> binned action={chosen_action}."
            )
            evidence = [[chosen_method, f"recommends_{chosen_action}_for", "warfarin"]]
            risk_flags = ["clinician_approval_required", "warfarin_requires_dose_tool_review"]
            decision = {
                "assessment": {gene_key.upper()[:32]: f"CYP2C9={w['cyp2c9_category']}, VKORC1={w['vkorc1_rs9923231_category']}"},
                "drug": expected_drug,
                "action": chosen_action,
                "evidence": evidence,
                "risk_flags": risk_flags,
            }
        else:
            routing_source = "cpic_rule_engine"
            numeric_dose = None
            ed = hybrid.get("engine_detail") or {
                "reason": hybrid.get("reason", ""),
                "resolved_phenotypes": {gene_key: "missing_or_incomplete_call"},
            }
            rule_id = str(hybrid.get("rule_id") or "cpic_rule")
            resp_text = f"Deterministic CPIC rule engine ({rule_id}): action={hybrid['action']} ({ed.get('reason', '')})."
            decision = {
                "assessment": {k.upper()[:32]: str(v)[:120] for k, v in (ed.get("resolved_phenotypes") or {gene_key: "resolved"}).items()},
                "drug": expected_drug,
                "action": hybrid["action"],
                "evidence": [[rule_id, f"recommends_{hybrid['action']}_for", expected_drug]],
                "risk_flags": ["clinician_approval_required"],
            }
        blocks = apply_post_model_safety_rules(pat, decision, [], safety_cfg, scope_cfg)
        payload_out: dict[str, Any] = {
            "schema_version": SCHEMA_VERSION,
            "model": _loaded_identity,
            "model_mode": "hybrid_with_llm" if os.environ.get("PGX_LOAD_LLM", "1") == "1" else "rules_and_warfarin_only",
            "routing_source": routing_source,
            "numeric_dose_mg_week": numeric_dose,
            "decision": decision,
            "review_block_reasons": blocks,
            "response": resp_text,
            "tool_calls": [],
            "num_tool_calls": 0,
            "tokens_total": 0,
            "latency_sec": 0.0,
            "adr_alerts": [],
            "drug_gene_interactions": [],
            "evidence_scope": {"medications_checked": 0, "medications_total": len(pat["current_medications"]), "results_capped": False},
            "subgraph": {"nodes": [], "edges": []},
            "research_disclaimer": "Research decision-support output only — NOT a medical prescription. Qualified clinician approval is required.",
        }
        if warfarin_ensemble_detail is not None:
            payload_out["warfarin_conformal_q90_half_width_mg_week"] = warfarin_q90_half_width
            payload_out["warfarin_conformal_interval_q90_mg_week"] = warfarin_q90_interval
            payload_out["warfarin_ensemble_detail"] = warfarin_ensemble_detail
        return payload_out

    ex = get_executor()
    if not _inference_lock.acquire(blocking=False):
        raise HTTPException(status_code=503, detail="AI service is busy")
    try:
        runner = get_runner()
        if runner is None:
            raise HTTPException(status_code=503, detail="LLM agent unavailable")
        result = runner.assess_patient(pat)
        identity = _loaded_identity
    finally:
        _inference_lock.release()

    # Gather structured DDI, ADR alerts, and subgraph for UI panels
    genes = [g.strip() for g in pat["gene"].split(",") if g.strip()]
    meds = pat["current_medications"]
    adr_alerts = []
    drug_gene_links = []
    for m in meds[:4]:
        adr_hop = ex.execute("one_hop_search", {"entity": m, "relation_filter": "DRUG_CAUSES_ADVERSE_EFFECT", "limit": 10})
        for e in adr_hop.get("edges", []):
            adr_alerts.append({"drug": m, "adverse_effect": e.get("target_name"), "source": e.get("evidence_source"), "attributes": e.get("attributes")})
        dgi_hop = ex.execute("one_hop_search", {"entity": m, "relation_filter": "GENE_AFFECTS_DRUG_RESPONSE", "limit": 10})
        for e in dgi_hop.get("edges", []):
            drug_gene_links.append({"gene": e.get("source_name"), "drug": m, "source": e.get("evidence_source"), "attributes": e.get("attributes")})

    subgraph = kg_subgraph(",".join(genes[:3] + meds[:3]) or "CYP2C19,clopidogrel")
    decision, error = strict_decision(result["response"])
    expected_drug = pat["target_drug"] or (meds[0] if meds else "")
    blocks = []
    if error:
        blocks.append(error)
    elif decision:
        if not result["gene_key_ok"]:
            blocks.append("gene_key_mismatch")
        if not expected_drug or decision["drug"].strip().casefold() != expected_drug.strip().casefold():
            blocks.append("target_drug_mismatch")
        if decision["action"] == "insufficient_data" or any(
            re.search(r"unknown|uncertain|indeterminate|missing|confirm|insufficient|unresolved", value, re.I)
            for value in [*decision["assessment"].values(), *decision["risk_flags"]]
        ):
            blocks.append("uncertain_assessment")
        if not decision["evidence"]:
            blocks.append("missing_evidence")
        else:
            retrieved, _, _ = _extract_tool_edges(result["tool_calls"])
            if any((_norm_text(a), relation.strip().upper(), _norm_text(b)) not in retrieved
                   for a, relation, b in decision["evidence"]):
                blocks.append("unverified_cited_evidence")
        if expected_drug.casefold() == "warfarin" and decision["action"] == "higher_dose":
            try:
                inr = float(pat["lab_results"].get("INR"))
            except (TypeError, ValueError):
                inr = float("nan")
            if not math.isfinite(inr) or inr <= 0:
                blocks.append("missing_valid_inr")
            if inr > 3.5 or re.search(r"bleed|epistaxis", pat["symptoms"], re.I):
                blocks.append("warfarin_safety_conflict")
    blocks = apply_post_model_safety_rules(pat, decision, blocks, safety_cfg)
    return {
        "schema_version": SCHEMA_VERSION,
        "model": identity,
        "model_mode": "hybrid_with_llm",
        "routing_source": "llm_fallback",
        "numeric_dose_mg_week": None,
        "decision": decision,
        "review_block_reasons": blocks,
        "response": result["response"],
        "tool_calls": result["tool_calls"],
        "num_tool_calls": result["num_tool_calls"],
        "tokens_total": result["tokens_total"],
        "latency_sec": result["latency_sec"],
        "adr_alerts": adr_alerts[:15],
        "drug_gene_interactions": drug_gene_links[:15],
        "evidence_scope": {"medications_checked": len(meds[:4]), "medications_total": len(meds),
                           "results_capped": len(adr_alerts) > 15 or len(drug_gene_links) > 15},
        "subgraph": subgraph,
        "research_disclaimer": "Research decision-support output only — NOT a medical prescription. Qualified clinician approval is required.",
    }
