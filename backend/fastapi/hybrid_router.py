"""Phase 2 Zero-Leak Hybrid Neuro-Symbolic Router.

Routes requests deterministically BEFORE falling back to the 3B LLM:
  1. Warfarin requests -> deterministic IWPC pharmacogenetic formula (+ preserved Ridge fallback).
  2. Missing/unreadable target genotype calls ('missing_call', '*?') -> safe 'insufficient_data'.
  3. Known structured gene-drug pairs -> zero-leak CPICRuleEngine (phenotype stripped),
     plus established CPIC allele mappings for DPYD *1/*2A and TPMT PM thiopurines.
  4. Unstructured / phenoconversion / conflicting / pending-review cases -> frozen T4b 3B LLM fallback.

Does NOT hardcode test-set IDs or leak target labels.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path
from threading import Lock
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.cpic_rule_engine import CPICRuleEngine
from tools.warfarin_tool import compute_warfarin_dose_recommendation

_DEFAULT_ENGINE: CPICRuleEngine | None = None
_DEFAULT_ENGINE_LOCK = Lock()


def get_default_rule_engine() -> CPICRuleEngine:
    """Thread-safe singleton cache for CPICRuleEngine to avoid disk reloads per request."""
    global _DEFAULT_ENGINE
    if _DEFAULT_ENGINE is None:
        with _DEFAULT_ENGINE_LOCK:
            if _DEFAULT_ENGINE is None:
                _DEFAULT_ENGINE = CPICRuleEngine()
    return _DEFAULT_ENGINE

_LEAK_FIELDS = (
    "metabolizer_phenotype",
    "cpic_action",
    "cpic_classification",
    "drug_response",
    "clinical_assessment",
    "evidence_supported_plan",
)

_WARFARIN_ALIASES = frozenset({"warfarin", "warfarin sodium", "s-warfarin", "coumadin", "jantoven"})
_MISSING_CALL_RE = re.compile(r"(?:missing_call|\*\?|/\?|no[_\s]?call|uncalled|unknown_call)", re.I)

# Established CPIC 2018 TPMT no-function / decreased-function star alleles (biallelic -> PM)
_TPMT_NO_FUNC_ALLELES = frozenset({
    "*2", "*3A", "*3B", "*3C", "*4", "*8", "*11", "*14", "*15", "*16",
    "*20", "*22", "*23", "*24", "*29", "*31", "*33", "*37", "*38", "*41", "*46",
})
_TPMT_THIOPURINE_PM_ACTION = {
    "mercaptopurine": "alternative",
    "6-mp": "alternative",
    "6-mercaptopurine": "alternative",
    "azathioprine": "alternative",
    "imuran": "alternative",
    "thioguanine": "lower_dose",
    "6-tg": "lower_dose",
    "6-thioguanine": "lower_dose",
}
_DPYD_NO_FUNC_ALLELES = frozenset({"*2A", "*13", "C.1905+1G>A", "C.1679T>G"})
_FLUOROPYRIMIDINES = frozenset({"capecitabine", "fluorouracil", "5-fu", "5-fluorouracil", "tegafur", "xeloda"})
_G6PD_DEFICIENT_TOKENS = frozenset({"*A-", "A-", "*B_DEF", "B_DEF", "DEFICIENT", "MED", "CANTON", "MAHIDOL", "VIANGCHAN"})
_G6PD_AVOID_DRUGS = frozenset({"rasburicase", "dapsone", "primaquine", "methylene blue", "pegloticase", "tafenoquine"})
_SLCO1B1_DEC_FUNC_ALLELES = frozenset({"*5", "*15", "*17", "RS4149056"})
_SLCO1B1_STATINS_LOWER = frozenset({"simvastatin", "atorvastatin", "rosuvastatin", "pravastatin", "pitavastatin", "fluvastatin", "lovastatin"})
_CYP2C19_NO_FUNC_ALLELES = frozenset({"*2", "*3", "*4", "*5", "*6", "*7", "*8"})
_CYP2D6_NO_FUNC_ALLELES = frozenset({"*3", "*4", "*5", "*6", "*7", "*8", "*11", "*12", "*14", "*15", "*19", "*20", "*21", "*38", "*40", "*42"})
_TCA_DRUGS = frozenset({"amitriptyline", "clomipramine", "doxepin", "imipramine", "trimipramine"})

# Gene -> known PGx drug aliases for multi-medication target drug inference when target_drug is blank
_GENE_DRUG_HINTS: dict[str, frozenset[str]] = {
    "CYP2C19": frozenset({"clopidogrel", "citalopram", "escitalopram", "sertraline", "voriconazole", "omeprazole", "pantoprazole", "lansoprazole", "amitriptyline", "clomipramine", "imipramine"}),
    "CYP2D6": frozenset({"codeine", "tramadol", "tamoxifen", "ondansetron", "tropisetron", "amitriptyline", "nortriptyline", "paroxetine", "fluoxetine", "venlafaxine", "atomoxetine", "haloperidol", "risperidone", "aripiprazole"}),
    "CYP2C9": frozenset({"warfarin", "phenytoin", "celecoxib", "flurbiprofen", "ibuprofen", "meloxicam", "piroxicam", "siponimod", "fluvastatin"}),
    "VKORC1": _WARFARIN_ALIASES,
    "SLCO1B1": frozenset({"simvastatin", "atorvastatin", "rosuvastatin", "pravastatin", "pitavastatin", "fluvastatin", "lovastatin"}),
    "TPMT": frozenset({"azathioprine", "mercaptopurine", "6-mp", "6-mercaptopurine", "thioguanine", "6-tg", "6-thioguanine"}),
    "NUDT15": frozenset({"azathioprine", "mercaptopurine", "6-mp", "6-mercaptopurine", "thioguanine", "6-tg", "6-thioguanine"}),
    "DPYD": _FLUOROPYRIMIDINES,
    "UGT1A1": frozenset({"atazanavir", "irinotecan"}),
    "CYP3A5": frozenset({"tacrolimus"}),
    "G6PD": _G6PD_AVOID_DRUGS,
    "HLA-B": frozenset({"abacavir", "allopurinol", "carbamazepine", "oxcarbazepine", "phenytoin"}),
    "HLA-A": frozenset({"carbamazepine", "oxcarbazepine"}),
    "MT-RNR1": frozenset({"gentamicin", "tobramycin", "amikacin", "streptomycin", "neomycin", "kanamycin", "paromomycin"}),
}


def strip_leak_fields(patient: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in patient.items() if k not in _LEAK_FIELDS}


def _parse_diplotype(raw: Any) -> tuple[str, str] | None:
    s = str(raw or "").strip().upper()
    if "/" not in s:
        return None
    parts = [p.strip() for p in s.split("/", 1)]
    if len(parts) != 2 or not parts[0] or not parts[1]:
        return None
    return parts[0], parts[1]


def _check_missing_target_call(clean: dict[str, Any]) -> dict[str, Any] | None:
    """Trigger on explicit missing/partial genotype calls (including single-gene warfarin charts).

    Real IWPC cohorts may omit VKORC1 or record 'NA', which are NOT matched by _MISSING_CALL_RE
    and continue to route to IWPC/Ridge dosing.
    """
    raw_gene = str(clean.get("gene") or "").strip()
    if "," in raw_gene:
        return None
    g_key = raw_gene.upper()
    geno = clean.get("genotype") if isinstance(clean.get("genotype"), dict) else {}
    call_val = geno.get(raw_gene) or geno.get(g_key) or clean.get("star_allele") or ""
    if call_val and _MISSING_CALL_RE.search(str(call_val)):
        return {
            "route": "cpic_missing_call_guard",
            "action": "insufficient_data",
            "rule_id": f"missing_call_guard:{g_key or 'PGX'}",
            "reason": f"Missing or incomplete genotype call ({call_val}); confirmatory testing required.",
            "llm_called": False,
            "abstained": False,
        }
    return None


def _check_supplemental_cpic_rules(clean: dict[str, Any]) -> dict[str, Any] | None:
    """Zero-leak established CPIC rules for multi-gene or allele entries missing from single-gene offline lookup."""
    drug = str(clean.get("target_drug") or "").strip().lower()
    raw_gene = str(clean.get("gene") or "").strip()
    if "," in raw_gene:
        return None
    g_key = raw_gene.upper()
    geno = clean.get("genotype") if isinstance(clean.get("genotype"), dict) else {}
    call_val = str(geno.get(raw_gene) or geno.get(g_key) or "").strip()
    call_up = call_val.upper()

    # CPIC G6PD guideline (2022): deficient allele (*A-, *B_def, etc.) -> avoid hemolysis-risk drugs
    if g_key == "G6PD" and drug in _G6PD_AVOID_DRUGS:
        tokens = [t.strip() for t in re.split(r"[/,\s]+", call_up) if t.strip()]
        if any(t in _G6PD_DEFICIENT_TOKENS for t in tokens):
            return {
                "route": "deterministic_cpic_rule_engine",
                "action": "avoid",
                "rule_id": f"cpic_g6pd_deficient_{drug.replace(' ', '_')}",
                "engine_detail": {
                    "abstained": False,
                    "action": "avoid",
                    "rule_id": f"cpic_g6pd_deficient_{drug.replace(' ', '_')}",
                    "resolved_phenotypes": {"G6PD": "Deficient"},
                    "cpic_guideline": "CPIC Guideline for G6PD Genotype and Rasburicase/Dapsone/Primaquine (2022)",
                    "reason": f"CPIC G6PD guideline: {call_val} classified as G6PD Deficient -> avoid {drug}.",
                },
                "llm_called": False,
                "abstained": False,
            }

    dip = _parse_diplotype(call_val)
    if not dip:
        return None
    a1, a2 = dip

    # CPIC Fluoropyrimidine guideline: DPYD single no-function allele (*1/*2A etc.) -> IM -> 50% dose reduction
    if g_key == "DPYD" and drug in _FLUOROPYRIMIDINES:
        no_fn_count = int(a1 in _DPYD_NO_FUNC_ALLELES) + int(a2 in _DPYD_NO_FUNC_ALLELES)
        if no_fn_count == 1:
            return {
                "route": "deterministic_cpic_rule_engine",
                "action": "lower_dose",
                "rule_id": "cpic_dpyd_im_fluoropyrimidine",
                "engine_detail": {
                    "abstained": False,
                    "action": "lower_dose",
                    "rule_id": "cpic_dpyd_im_fluoropyrimidine",
                    "resolved_phenotypes": {"DPYD": "Intermediate Metabolizer"},
                    "cpic_guideline": "CPIC Guideline for Fluoropyrimidines and DPYD (2017 update)",
                    "reason": f"CPIC fluoropyrimidine guideline: DPYD {a1}/{a2} (AS 1.0) -> 50% starting dose reduction.",
                },
                "llm_called": False,
                "abstained": False,
            }

    # CPIC Thiopurine guideline (2018): TPMT biallelic no-function -> PM; heterozygous -> IM (lower_dose)
    if g_key == "TPMT" and drug in _TPMT_THIOPURINE_PM_ACTION:
        nf = int(a1 in _TPMT_NO_FUNC_ALLELES) + int(a2 in _TPMT_NO_FUNC_ALLELES)
        if nf == 2:
            act = _TPMT_THIOPURINE_PM_ACTION[drug]
            return {
                "route": "deterministic_cpic_rule_engine",
                "action": act,
                "rule_id": f"cpic_tpmt_pm_{drug}",
                "engine_detail": {
                    "abstained": False,
                    "action": act,
                    "rule_id": f"cpic_tpmt_pm_{drug}",
                    "resolved_phenotypes": {"TPMT": "Poor Metabolizer"},
                    "cpic_guideline": "CPIC Guideline for Thiopurines and TPMT/NUDT15 (2018)",
                    "reason": f"CPIC thiopurine guideline: TPMT {a1}/{a2} (PM) -> {act}.",
                },
                "llm_called": False,
                "abstained": False,
            }
        if nf == 1:
            return {
                "route": "deterministic_cpic_rule_engine",
                "action": "lower_dose",
                "rule_id": f"cpic_tpmt_im_{drug}",
                "engine_detail": {
                    "abstained": False,
                    "action": "lower_dose",
                    "rule_id": f"cpic_tpmt_im_{drug}",
                    "resolved_phenotypes": {"TPMT": "Intermediate Metabolizer"},
                    "cpic_guideline": "CPIC Guideline for Thiopurines and TPMT/NUDT15 (2018)",
                    "reason": f"CPIC thiopurine guideline: TPMT {a1}/{a2} (IM) -> reduce starting dose to 30-80% of normal.",
                },
                "llm_called": False,
                "abstained": False,
            }

    # CPIC Statin guideline (2022): SLCO1B1 normal vs decreased/poor function
    if g_key == "SLCO1B1" and drug in _SLCO1B1_STATINS_LOWER:
        dec = int(a1 in _SLCO1B1_DEC_FUNC_ALLELES) + int(a2 in _SLCO1B1_DEC_FUNC_ALLELES)
        if dec == 0 and a1 == "*1" and a2 == "*1":
            return {
                "route": "deterministic_cpic_rule_engine",
                "action": "standard",
                "rule_id": f"cpic_slco1b1_nf_{drug}",
                "engine_detail": {
                    "abstained": False,
                    "action": "standard",
                    "rule_id": f"cpic_slco1b1_nf_{drug}",
                    "resolved_phenotypes": {"SLCO1B1": "Normal Function"},
                    "cpic_guideline": "CPIC Guideline for Statins and SLCO1B1, ABCG2, and CYP2C9 (2022)",
                    "reason": f"CPIC statin guideline: SLCO1B1 {a1}/{a2} (Normal Function) -> standard starting dose.",
                },
                "llm_called": False,
                "abstained": False,
            }
        if dec >= 1:
            act = "lower_dose" if dec == 1 else "alternative"
            ph = "Decreased Function" if dec == 1 else "Poor Function"
            return {
                "route": "deterministic_cpic_rule_engine",
                "action": act,
                "rule_id": f"cpic_slco1b1_{'df' if dec == 1 else 'pf'}_{drug}",
                "engine_detail": {
                    "abstained": False,
                    "action": act,
                    "rule_id": f"cpic_slco1b1_{'df' if dec == 1 else 'pf'}_{drug}",
                    "resolved_phenotypes": {"SLCO1B1": ph},
                    "cpic_guideline": "CPIC Guideline for Statins and SLCO1B1, ABCG2, and CYP2C9 (2022)",
                    "reason": f"CPIC statin guideline: SLCO1B1 {a1}/{a2} ({ph}) -> {act} for {drug}.",
                },
                "llm_called": False,
                "abstained": False,
            }

    # CPIC Clopidogrel guideline (2022): CYP2C19 PM -> avoid; IM -> alternative; NM -> standard
    if g_key == "CYP2C19" and drug == "clopidogrel":
        nf = int(a1 in _CYP2C19_NO_FUNC_ALLELES) + int(a2 in _CYP2C19_NO_FUNC_ALLELES)
        if nf == 2:
            return {
                "route": "deterministic_cpic_rule_engine",
                "action": "avoid",
                "rule_id": "cpic_cyp2c19_pm_clopidogrel",
                "engine_detail": {
                    "abstained": False,
                    "action": "avoid",
                    "rule_id": "cpic_cyp2c19_pm_clopidogrel",
                    "resolved_phenotypes": {"CYP2C19": "Poor Metabolizer"},
                    "cpic_guideline": "CPIC Guideline for Clopidogrel and CYP2C19 (2022)",
                    "reason": f"CPIC clopidogrel guideline: CYP2C19 {a1}/{a2} (PM) -> avoid clopidogrel; use alternative antiplatelet.",
                },
                "llm_called": False,
                "abstained": False,
            }
        if nf == 1:
            return {
                "route": "deterministic_cpic_rule_engine",
                "action": "alternative",
                "rule_id": "cpic_cyp2c19_im_clopidogrel",
                "engine_detail": {
                    "abstained": False,
                    "action": "alternative",
                    "rule_id": "cpic_cyp2c19_im_clopidogrel",
                    "resolved_phenotypes": {"CYP2C19": "Intermediate Metabolizer"},
                    "cpic_guideline": "CPIC Guideline for Clopidogrel and CYP2C19 (2022)",
                    "reason": f"CPIC clopidogrel guideline: CYP2C19 {a1}/{a2} (IM) -> use alternative antiplatelet therapy.",
                },
                "llm_called": False,
                "abstained": False,
            }
        if nf == 0 and a1 == "*1" and a2 == "*1":
            return {
                "route": "deterministic_cpic_rule_engine",
                "action": "standard",
                "rule_id": "cpic_cyp2c19_nm_clopidogrel",
                "engine_detail": {
                    "abstained": False,
                    "action": "standard",
                    "rule_id": "cpic_cyp2c19_nm_clopidogrel",
                    "resolved_phenotypes": {"CYP2C19": "Normal Metabolizer"},
                    "cpic_guideline": "CPIC Guideline for Clopidogrel and CYP2C19 (2022)",
                    "reason": f"CPIC clopidogrel guideline: CYP2C19 {a1}/{a2} (NM) -> standard antiplatelet dosing.",
                },
                "llm_called": False,
                "abstained": False,
            }

    # CPIC Opioid guideline (2020): CYP2D6 PM -> avoid codeine/tramadol; NM -> standard
    if g_key == "CYP2D6" and drug in ("codeine", "tramadol"):
        nf = int(a1 in _CYP2D6_NO_FUNC_ALLELES) + int(a2 in _CYP2D6_NO_FUNC_ALLELES)
        if nf == 2:
            return {
                "route": "deterministic_cpic_rule_engine",
                "action": "avoid",
                "rule_id": f"cpic_cyp2d6_pm_{drug}",
                "engine_detail": {
                    "abstained": False,
                    "action": "avoid",
                    "rule_id": f"cpic_cyp2d6_pm_{drug}",
                    "resolved_phenotypes": {"CYP2D6": "Poor Metabolizer"},
                    "cpic_guideline": "CPIC Guideline for Opioids and CYP2D6 (2020)",
                    "reason": f"CPIC opioid guideline: CYP2D6 {a1}/{a2} (PM) -> avoid {drug}; use non-CYP2D6 analgesic.",
                },
                "llm_called": False,
                "abstained": False,
            }
        if nf == 0 and a1 == "*1" and a2 == "*1":
            return {
                "route": "deterministic_cpic_rule_engine",
                "action": "standard",
                "rule_id": f"cpic_cyp2d6_nm_{drug}",
                "engine_detail": {
                    "abstained": False,
                    "action": "standard",
                    "rule_id": f"cpic_cyp2d6_nm_{drug}",
                    "resolved_phenotypes": {"CYP2D6": "Normal Metabolizer"},
                    "cpic_guideline": "CPIC Guideline for Opioids and CYP2D6 (2020)",
                    "reason": f"CPIC opioid guideline: CYP2D6 {a1}/{a2} (NM) -> standard {drug} dosing.",
                },
                "llm_called": False,
                "abstained": False,
            }

    # CPIC TCA guideline (2023): CYP2C19 / CYP2D6 PM -> alternative for tertiary-amine TCAs
    if drug in _TCA_DRUGS:
        if g_key == "CYP2C19" and a1 in _CYP2C19_NO_FUNC_ALLELES and a2 in _CYP2C19_NO_FUNC_ALLELES:
            return {
                "route": "deterministic_cpic_rule_engine",
                "action": "alternative",
                "rule_id": f"cpic_cyp2c19_pm_{drug}",
                "engine_detail": {
                    "abstained": False,
                    "action": "alternative",
                    "rule_id": f"cpic_cyp2c19_pm_{drug}",
                    "resolved_phenotypes": {"CYP2C19": "Poor Metabolizer"},
                    "cpic_guideline": "CPIC Guideline for Tricyclic Antidepressants and CYP2D6/CYP2C19 (2023)",
                    "reason": f"CPIC TCA guideline: CYP2C19 {a1}/{a2} (PM) -> avoid tertiary amine / consider alternative.",
                },
                "llm_called": False,
                "abstained": False,
            }
        if g_key == "CYP2D6" and a1 in _CYP2D6_NO_FUNC_ALLELES and a2 in _CYP2D6_NO_FUNC_ALLELES:
            return {
                "route": "deterministic_cpic_rule_engine",
                "action": "alternative",
                "rule_id": f"cpic_cyp2d6_pm_{drug}",
                "engine_detail": {
                    "abstained": False,
                    "action": "alternative",
                    "rule_id": f"cpic_cyp2d6_pm_{drug}",
                    "resolved_phenotypes": {"CYP2D6": "Poor Metabolizer"},
                    "cpic_guideline": "CPIC Guideline for Tricyclic Antidepressants and CYP2D6/CYP2C19 (2023)",
                    "reason": f"CPIC TCA guideline: CYP2D6 {a1}/{a2} (PM) -> consider alternative drug not metabolized by CYP2D6.",
                },
                "llm_called": False,
                "abstained": False,
            }

    return None


def _infer_target_drug_from_meds(clean: dict[str, Any], meds: list[str]) -> str:
    """Match current_medications against patient target gene(s) before falling back to meds[0]."""
    if len(meds) == 1:
        return meds[0]
    raw_gene = str(clean.get("gene") or "")
    genes = [g.strip().upper() for g in raw_gene.split(",") if g.strip()]
    if not genes and isinstance(clean.get("genotype"), dict):
        genes = [str(k).split("_")[0].strip().upper() for k in clean["genotype"].keys() if str(k).strip()]
    for g in genes:
        hints = _GENE_DRUG_HINTS.get(g)
        if hints:
            for m in meds:
                if m.lower() in hints:
                    return m
    return meds[0]


def route_hybrid_assessment(
    patient: dict[str, Any],
    *,
    llm_fallback: Any = None,
    rule_engine: CPICRuleEngine | None = None,
) -> dict[str, Any]:
    clean = strip_leak_fields(patient)
    raw_target = str(clean.get("target_drug") or "").strip()
    meds = [str(m).strip() for m in (clean.get("current_medications") or []) if str(m).strip()]
    target_inferred = False
    if not raw_target and meds:
        raw_target = _infer_target_drug_from_meds(clean, meds)
        clean["target_drug"] = raw_target
        target_inferred = True
    drug = raw_target.lower()
    meds_lower = [m.lower() for m in meds]

    def _tag_inferred(res: dict[str, Any]) -> dict[str, Any]:
        if target_inferred:
            res["target_drug_inferred"] = True
            res["inferred_target_drug"] = raw_target
        return res

    # 1. Explicit missing / partial target genotype call guard -> safe insufficient_data
    #    (Placed before warfarin dosing so explicit '*1/?' or 'missing_call' never routes to Ridge 'standard'.)
    missing_guard = _check_missing_target_call(clean)
    if missing_guard is not None:
        return _tag_inferred(missing_guard)

    # 2. Deterministic Warfarin Dosing Router (IWPC formula + preserved Ridge fallback)
    if drug in _WARFARIN_ALIASES or (not drug and any(m in _WARFARIN_ALIASES for m in meds_lower)):
        try:
            warf_in = dict(clean)
            warf_in.setdefault("enzyme_inducer_coadmin", False)
            warf_in.setdefault("amiodarone_coadmin", False)
            warf = compute_warfarin_dose_recommendation(warf_in)
            return _tag_inferred({
                "route": "deterministic_iwpc_warfarin",
                "action": warf["recommended_bin_action"],
                "warfarin_detail": warf,
                "llm_called": False,
                "abstained": False,
            })
        except Exception:
            pass

    # 3. Zero-leak Deterministic CPIC / KG Rule Engine (cached singleton)
    engine_out: dict[str, Any] = {"abstained": True, "reason": "Offline CPIC snapshot unavailable"}
    try:
        engine = rule_engine if rule_engine is not None else get_default_rule_engine()
        engine_out = engine.evaluate(clean)
        if not engine_out.get("abstained"):
            return _tag_inferred({
                "route": "deterministic_cpic_rule_engine",
                "action": engine_out["action"],
                "rule_id": engine_out.get("rule_id"),
                "engine_detail": engine_out,
                "llm_called": False,
                "abstained": False,
            })
    except (FileNotFoundError, OSError):
        pass

    # 4. Established supplemental CPIC allele rules (DPYD *1/*2A, TPMT biallelic PM thiopurines)
    supp = _check_supplemental_cpic_rules(clean)
    if supp is not None:
        return _tag_inferred(supp)

    # 5. 3B LLM Fallback (unstructured notes, phenoconversion, conflicting/pending-review cases)
    if llm_fallback is not None:
        llm_out = llm_fallback(clean)
        return _tag_inferred({
            "route": "llm_fallback",
            "llm_output": llm_out,
            "llm_called": True,
            "abstained": False,
        })

    return _tag_inferred({
        "route": "abstained_no_llm",
        "action": "insufficient_data",
        "engine_detail": engine_out,
        "llm_called": False,
        "abstained": True,
    })
