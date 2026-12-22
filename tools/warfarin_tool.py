"""Deterministic warfarin dosing tool backed by published IWPC formula and preserved Ridge."""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.consolidate_research_evidence import RESULT, load_json
from tools.evaluate_iwpc_development import bin_dose, cyp_category, published_formula, vk_category
from tools.preserve_iwpc_ridge import predict as predict_ridge

RIDGE_SPEC_PATH = RESULT / "PHASE_12_T4D" / "IWPC_RIDGE_RESEARCH_MODEL.json"

WARFARIN_TOOL_SCHEMA: dict[str, Any] = {
    "name": "warfarin_dose_calculator",
    "description": (
        "Compute deterministic weekly warfarin stable-dose estimate (mg/week) and binned action "
        "(lower_dose <=21, standard >21 and <49, higher_dose >=49 mg/week) using the published "
        "IWPC pharmacogenetic formula when covariates are complete or preserved Ridge fallback."
    ),
    "parameters": {
        "age": "Patient age or IWPC decade string (e.g., '50 - 59' or 54)",
        "height_cm": "Height in centimeters (optional if using Ridge fallback)",
        "weight_kg": "Weight in kilograms (optional if using Ridge fallback)",
        "cyp2c9": "CYP2C9 diplotype (e.g., '*1/*1', '*1/*2', '*1/*3')",
        "vkorc1_rs9923231": "VKORC1 rs9923231 genotype ('A/A', 'A/G', 'G/G')",
        "ancestry_population": "Recorded ancestry label",
        "enzyme_inducer_coadmin": "Boolean for CYP inducer co-administration",
        "amiodarone_coadmin": "Boolean for amiodarone co-administration",
    },
}


def compute_warfarin_dose_recommendation(
    record: dict[str, Any],
    *,
    prefer_published_formula: bool = True,
    ridge_spec: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return deterministic IWPC weekly dose estimate, bin action, and provenance without LLM arithmetic."""
    formula_dose = published_formula(record, genetic=True) if prefer_published_formula else None
    spec = ridge_spec if ridge_spec is not None else load_json(RIDGE_SPEC_PATH)
    ridge_dose = float(predict_ridge(spec, record))

    if formula_dose is not None:
        selected_dose = float(formula_dose)
        method = "published_iwpc_pgx_formula"
    else:
        selected_dose = ridge_dose
        method = "preserved_site_cv_ridge_fallback"

    return {
        "tool": "warfarin_dose_calculator",
        "method": method,
        "predicted_dose_mg_week": round(selected_dose, 2),
        "recommended_bin_action": bin_dose(selected_dose),
        "published_formula_mg_week": round(float(formula_dose), 2) if formula_dose is not None else None,
        "preserved_ridge_mg_week": round(ridge_dose, 2),
        "cyp2c9_category": cyp_category(record),
        "vkorc1_rs9923231_category": vk_category(record),
        "endpoint_scope": "iwpc_observed_stable_dose",
    }
