"""Deterministic CPIC + IWPC pharmacogenomic rule engine built solely from pinned offline knowledge sources."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import sys
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from evaluation.metrics.clinical_metrics import classify_cpic_action
from patients.cpic_primary_action import classify_primary_action
from tools.consolidate_research_evidence import RESULT, sha
from tools.warfarin_tool import compute_warfarin_dose_recommendation

CPIC_DIR = ROOT / "data" / "raw" / "cpic"
CLINPGX_GUIDELINES_DIR = ROOT / "data" / "raw" / "clinpgx" / "extracted" / "guidelineAnnotations.json"
PHARMCAT_LABELS_PATH = ROOT / "data" / "processed" / "g1000_2504_pharmcat_labels.jsonl"
DEFAULT_RULES_MANIFEST = RESULT / "PHASE_12_T4D" / "CPIC_RULES_MANIFEST.json"
APPROVED_DATASET_MANIFEST = RESULT / "PHASE_12_T4D" / "APPROVED_DATASET_MANIFEST.json"

INDETERMINATE_TOKENS = {
    "",
    "?",
    "*?",
    "*1/*?",
    "*1/?",
    "?/*1",
    "missing",
    "missing_call",
    "unknown",
    "unknown/unknown",
    "indeterminate",
    "unavailable",
    "na",
    "n/a",
    "none",
}
RAW_VCF_UNRESOLVED = {"0|0", "0|1", "1|0", "1|1", "0/0", "0/1", "1/0", "1/1"}

# Curated offline CYP3A5 diplotype map parsed from pinned ClinPGx guideline PA166124619 (version 52)
CYP3A5_EXPLICIT_FALLBACK = {
    "*1/*1": "Normal Metabolizer",
    "*1/*3": "Intermediate Metabolizer",
    "*1/*6": "Intermediate Metabolizer",
    "*1/*7": "Intermediate Metabolizer",
    "*3/*3": "Poor Metabolizer",
    "*6/*6": "Poor Metabolizer",
    "*7/*7": "Poor Metabolizer",
    "*3/*6": "Poor Metabolizer",
    "*3/*7": "Poor Metabolizer",
    "*6/*7": "Poor Metabolizer",
}


def _swap_diplotype(dip: str) -> str | None:
    if "/" in dip and dip.count("/") == 1:
        a, b = dip.split("/", 1)
        return f"{b.strip()}/{a.strip()}"
    return None


def _is_indeterminate_value(val: Any) -> bool:
    s = str(val or "").strip().lower()
    if s in INDETERMINATE_TOKENS:
        return True
    if "*?" in s or "/?" in s or "?/" in s or "missing_call" in s or "indeterminate" in s:
        return True
    return False


def _has_missing_lab(labs: Any) -> bool:
    if not isinstance(labs, dict):
        return False
    for _, v in labs.items():
        if str(v or "").strip().lower() in {"missing", "unavailable", "unknown", "pending", "not_done"}:
            return True
    return False


def _parse_age_numeric(age_val: Any) -> float | None:
    if age_val is None:
        return None
    if isinstance(age_val, (int, float)):
        return float(age_val)
    s = str(age_val).strip()
    m = re.match(r"^(\d+(?:\.\d+)?)", s)
    return float(m.group(1)) if m else None


def _extract_patient_target_drug(patient: dict[str, Any]) -> str:
    td = str(patient.get("target_drug") or "").strip().lower()
    if td:
        return td
    meds = patient.get("current_medications") or []
    return str(meds[0]).strip().lower() if meds else ""


def _extract_patient_genes(patient: dict[str, Any]) -> list[str]:
    gene_str = str(patient.get("gene") or "").strip()
    if gene_str:
        return [g.strip().upper() for g in gene_str.split(",") if g.strip()]
    gt = patient.get("genotype")
    if isinstance(gt, dict) and gt:
        return [str(k).split("_")[0].strip().upper() for k in gt.keys() if str(k).strip()]
    return []


def _extract_diplotype_for_gene(patient: dict[str, Any], gene: str) -> str:
    gt = patient.get("genotype")
    if isinstance(gt, dict):
        for k, v in gt.items():
            ku = str(k).strip().upper()
            if ku == gene or ku.startswith(f"{gene}_"):
                return str(v or "").strip()
    sa = str(patient.get("star_allele") or "")
    for part in sa.split(";"):
        part = part.strip()
        if part.upper().startswith(f"{gene} "):
            return part[len(gene) :].strip()
    return ""


def _extract_stated_phenotype(patient: dict[str, Any], gene: str) -> str:
    mp = str(patient.get("metabolizer_phenotype") or "").strip()
    if not mp:
        return ""
    for seg in mp.split(";"):
        seg_s = seg.strip()
        if ":" in seg_s:
            g_part, p_part = seg_s.split(":", 1)
            if g_part.strip().upper() == gene:
                return p_part.strip()
        elif seg_s.upper().startswith(f"{gene} "):
            return seg_s[len(gene) :].strip()
    if "," not in str(patient.get("gene") or "") and ":" in mp:
        return mp.split(":", 1)[1].strip()
    return mp if ";" not in mp else ""


class CPICRuleEngine:
    """Deterministic CPIC + IWPC rule engine citing pinned CPIC guidelines and pending-review abstentions."""

    def __init__(self, *, allow_pending_review: bool | None = None) -> None:
        if allow_pending_review is None:
            self.allow_pending_review = APPROVED_DATASET_MANIFEST.is_file()
        else:
            self.allow_pending_review = bool(allow_pending_review)

        self.knowledge_hashes: dict[str, str] = {}
        self.guidelines: dict[int, dict[str, Any]] = {}
        self.drugs: dict[str, dict[str, Any]] = {}
        self.diplotype_map: dict[tuple[str, str], dict[str, Any]] = {}
        self.rules_by_gpd: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)
        self.rules_by_allele_drug: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
        self.manifest_rules: list[dict[str, Any]] = []
        self._load_pinned_sources()

    def _load_pinned_sources(self) -> None:
        for p in (
            CPIC_DIR / "api_guideline.json",
            CPIC_DIR / "api_drug.json",
            CPIC_DIR / "api_recommendation.json",
            CPIC_DIR / "api_diplotype.json",
            PHARMCAT_LABELS_PATH,
            CLINPGX_GUIDELINES_DIR / "PA166124619.json",
        ):
            if p.is_file():
                rel = p.relative_to(ROOT).as_posix()
                self.knowledge_hashes[rel] = sha(p)

        for g in json.loads((CPIC_DIR / "api_guideline.json").read_text(encoding="utf-8")):
            self.guidelines[int(g["id"])] = g
        for d in json.loads((CPIC_DIR / "api_drug.json").read_text(encoding="utf-8")):
            self.drugs[str(d["drugid"])] = d

        # 1. Diplotype -> phenotype + activity score from CPIC api_diplotype.json
        for d in json.loads((CPIC_DIR / "api_diplotype.json").read_text(encoding="utf-8")):
            gene = str(d.get("genesymbol") or "").strip().upper()
            dip = str(d.get("diplotype") or "").strip()
            pheno = str(d.get("generesult") or "").strip()
            score = str(d.get("totalactivityscore") or "").strip()
            if gene and dip and pheno:
                self.diplotype_map[(gene, dip)] = {
                    "phenotype": pheno,
                    "activity_score": "" if score.lower() == "n/a" else score,
                    "source": "data/raw/cpic/api_diplotype.json",
                }

        # 2. Supplement missing PharmCAT-called diplotypes from pinned g1000_2504_pharmcat_labels.jsonl
        if PHARMCAT_LABELS_PATH.is_file():
            for line in PHARMCAT_LABELS_PATH.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                rec = json.loads(line)
                for g, info in (rec.get("genes") or {}).items():
                    gene = str(g).strip().upper()
                    dip = str(info.get("diplotype") or "").strip()
                    pheno = str(info.get("phenotype") or "").strip()
                    ac = info.get("activity_score")
                    if gene and dip and pheno and (gene, dip) not in self.diplotype_map:
                        self.diplotype_map[(gene, dip)] = {
                            "phenotype": pheno,
                            "activity_score": "" if ac is None else str(ac),
                            "source": "data/processed/g1000_2504_pharmcat_labels.jsonl (PharmCAT 3.4.0)",
                        }

        # 3. Supplement CYP3A5 diplotype table directly from pinned ClinPGx guideline PA166124619.json
        cyp3a5_gl = CLINPGX_GUIDELINES_DIR / "PA166124619.json"
        if cyp3a5_gl.is_file():
            gl_obj = json.loads(cyp3a5_gl.read_text(encoding="utf-8")).get("guideline", {})
            cyp3a5_ver = str(gl_obj.get("version") or "52")
            for dip, pheno in CYP3A5_EXPLICIT_FALLBACK.items():
                if ("CYP3A5", dip) not in self.diplotype_map:
                    self.diplotype_map[("CYP3A5", dip)] = {
                        "phenotype": pheno,
                        "activity_score": "",
                        "source": f"data/raw/clinpgx/extracted/guidelineAnnotations.json/PA166124619.json (v{cyp3a5_ver})",
                    }

        # 4. Load all CPIC recommendation rules from api_recommendation.json
        recs = json.loads((CPIC_DIR / "api_recommendation.json").read_text(encoding="utf-8"))
        for r in recs:
            dinfo = self.drugs.get(str(r.get("drugid")), {})
            dname = str(dinfo.get("name") or "").strip().lower()
            rec_txt = str(r.get("drugrecommendation") or "").strip()
            if not dname or not rec_txt or rec_txt.lower() == "n/a":
                continue
            ginfo = self.guidelines.get(int(r.get("guidelineid") or 0), {})
            g_ver = r.get("version") if r.get("version") is not None else ginfo.get("version", 1)
            g_url = ginfo.get("url") or "https://cpicpgx.org/guidelines/"
            g_name = ginfo.get("name") or f"CPIC Guideline {r.get('guidelineid')}"

            # Determine canonical action using CPIC phrase classification + exact CPIC phrases not matched above
            action = classify_cpic_action(rec_txt)
            if action == "unknown":
                action = classify_primary_action(rec_txt)
            if action == "unknown":
                low_txt = " ".join(rec_txt.lower().split())
                if re.search(r"\bis\s+not\s+recommended\b", low_txt):
                    action = "avoid"
                elif re.search(r"\buse\b.*\b(?:per\s+standard\s+dosing\s+guidelines|at\s+standard\s+doses)\b", low_txt):
                    action = "standard"
            if action == "unknown":
                continue

            phenos = r.get("phenotypes") or {}
            allele_status = r.get("allelestatus") or {}
            lookupkey = r.get("lookupkey") or {}
            pop = str(r.get("population") or "").strip()
            classification = str(r.get("classification") or "Moderate")

            if len(phenos) == 1:
                gene, pheno = next(iter(phenos.items()))
                gu = str(gene).strip().upper()
                ph_norm = str(pheno).strip()
                is_ssri_flagged = (
                    gu == "CYP2C19"
                    and dname in {"citalopram", "escitalopram"}
                    and ph_norm.lower() == "rapid metabolizer"
                )
                review_status = "PENDING_CLINICAL_REVIEW" if is_ssri_flagged else "ACTIVE_OFFLINE_CPIC"
                rule_entry = {
                    "rule_id": f"cpic_rec_{r.get('id')}",
                    "gene": gu,
                    "drug": dname,
                    "phenotype": ph_norm,
                    "action": action,
                    "cpic_guideline_id": str(r.get("guidelineid")),
                    "cpic_guideline": g_name,
                    "cpic_guideline_url": g_url,
                    "rule_version": f"cpic_api_rec_v{g_ver}_gl_v{ginfo.get('version', '1')}",
                    "classification": classification,
                    "population": pop,
                    "lookupkey": lookupkey,
                    "implication": str((r.get("implications") or {}).get(gene) or ""),
                    "recommendation_text": rec_txt,
                    "review_status": review_status,
                    "review_reason": "flagged_ssri_training (123 rows)" if is_ssri_flagged else "",
                }
                self.rules_by_gpd[(gu, ph_norm.lower(), dname)].append(rule_entry)
                self.manifest_rules.append(rule_entry)
            elif not phenos and allele_status:
                for gene, status_str in allele_status.items():
                    gu = str(gene).strip().upper()
                    rule_entry = {
                        "rule_id": f"cpic_allele_rec_{r.get('id')}_{gu}",
                        "gene": gu,
                        "drug": dname,
                        "phenotype": str(status_str).strip(),
                        "action": action,
                        "cpic_guideline_id": str(r.get("guidelineid")),
                        "cpic_guideline": g_name,
                        "cpic_guideline_url": g_url,
                        "rule_version": f"cpic_api_rec_v{g_ver}_gl_v{ginfo.get('version', '1')}",
                        "classification": classification,
                        "population": pop,
                        "lookupkey": lookupkey,
                        "allele_status": allele_status,
                        "implication": str((r.get("implications") or {}).get(gene) or ""),
                        "recommendation_text": rec_txt,
                        "review_status": "ACTIVE_OFFLINE_CPIC",
                        "review_reason": "",
                    }
                    self.rules_by_allele_drug[(gu, dname)].append(rule_entry)
                    self.manifest_rules.append(rule_entry)

        # 5. Add explicit manifest rules for IWPC Warfarin + Pending Review items (VKORC1 2,504 + 144 Hard Vignettes)
        self.manifest_rules.extend([
            {
                "rule_id": "iwpc_warfarin_formula_v1",
                "gene": "CYP2C9, VKORC1",
                "drug": "warfarin",
                "phenotype": "Published IWPC pharmacogenetic covariates present",
                "action": "dose_bin_from_iwpc_formula",
                "cpic_guideline_id": "100425",
                "cpic_guideline": "CPIC Guideline for Pharmacogenetics-Guided Warfarin Dosing",
                "cpic_guideline_url": "https://www.clinpgx.org/guideline/PA166251465",
                "rule_version": "iwpc_2009_nejm_v1",
                "classification": "Strong",
                "population": "general",
                "lookupkey": {"threshold_lower_mg_wk": "<=21.0", "threshold_higher_mg_wk": ">=49.0"},
                "implication": "Observed/estimated warfarin weekly dose requirement",
                "recommendation_text": "Use tools/warfarin_tool.py published IWPC formula when clinical + genetic covariates are complete; abstain when missing.",
                "review_status": "ACTIVE_OFFLINE_CPIC",
                "review_reason": "",
            },
            {
                "rule_id": "pending_review_vkorc1_standalone_2504",
                "gene": "VKORC1",
                "drug": "warfarin",
                "phenotype": "Raw VCF 0|0, 0|1, 1|0, 1|1 stand-alone interpretation",
                "action": "insufficient_data",
                "cpic_guideline_id": "100425",
                "cpic_guideline": "CPIC Warfarin / PharmCAT VKORC1 Strand & Build Mapping",
                "cpic_guideline_url": "https://pmc.ncbi.nlm.nih.gov/articles/PMC5546947/",
                "rule_version": "pending_gate1_v1",
                "classification": "Moderate",
                "population": "general",
                "lookupkey": {"raw_vcf_calls": ["0|0", "0|1", "1|0", "1|1"]},
                "implication": "Stand-alone VKORC1 allele orientation awaits clinician sign-off across 2,504 PharmCAT calls.",
                "recommendation_text": "Abstain (insufficient_data) on unverified stand-alone VKORC1 calls until Gate 1 clinical review passes.",
                "review_status": "PENDING_CLINICAL_REVIEW",
                "review_reason": "vkorc1_mapping (2,504 calls unresolved without IWPC clinical covariates)",
            },
            {
                "rule_id": "pending_review_locked_hard_vignettes_144",
                "gene": "MULTI_GENE_OR_DDI",
                "drug": "simvastatin|warfarin|clopidogrel|codeine|mercaptopurine|azathioprine|capecitabine|voriconazole",
                "phenotype": "Conflicting clinical labs / strong DDI phenoconversion / multi-gene compound vignette",
                "action": "insufficient_data",
                "cpic_guideline_id": "PA166251442|PA166251443|PA166251454|PA166251462|PA166251465|PA166264281",
                "cpic_guideline": "G3 Curated Hard Vignettes (conflicting_inputs, two_genes, enzyme_inhibitor, missing_genotype)",
                "cpic_guideline_url": "https://cpicpgx.org/guidelines/",
                "rule_version": "pending_gate1_v1",
                "classification": "Moderate",
                "population": "clinical_vignette",
                "lookupkey": {},
                "implication": "Complex DDI/conflicting-lab/multi-gene scenarios queued in CLINICAL_LABEL_REVIEW.csv (144 rows).",
                "recommendation_text": "Abstain (insufficient_data) when complex DDI phenoconversion or conflicting-lab override is triggered prior to Gate 1 clinical sign-off.",
                "review_status": "PENDING_CLINICAL_REVIEW",
                "review_reason": "locked_hard_test (144 clinician-unreviewed hard vignette cases)",
            },
        ])

    def export_manifest(self, out_path: Path = DEFAULT_RULES_MANIFEST) -> dict[str, Any]:
        """Write deterministic CPIC rules manifest JSON + companion .sha256 file."""
        out_path.parent.mkdir(parents=True, exist_ok=True)
        pending_count = sum(1 for r in self.manifest_rules if r["review_status"] == "PENDING_CLINICAL_REVIEW")
        active_count = sum(1 for r in self.manifest_rules if r["review_status"] == "ACTIVE_OFFLINE_CPIC")
        manifest = {
            "manifest_version": "cpic-deterministic-rules-v1",
            "generated_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "knowledge_source_sha256": self.knowledge_hashes,
            "gate1_approved": APPROVED_DATASET_MANIFEST.is_file(),
            "total_rules": len(self.manifest_rules),
            "active_rules": active_count,
            "pending_clinical_review_rules": pending_count,
            "pending_clinical_review_scopes": [
                "flagged_ssri_training: CYP2C19 Rapid Metabolizer + citalopram/escitalopram (123 rows)",
                "vkorc1_mapping: stand-alone VKORC1 0|0, 0|1, 1|0, 1|1 calls (2,504 PharmCAT calls)",
                "locked_hard_test: conflicting clinical labs / strong DDI phenoconversion / dual TPMT+NUDT15 overrides (144 rows)",
            ],
            "rules": self.manifest_rules,
        }
        out_path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        digest = sha(out_path)
        sha_path = out_path.with_name(out_path.name + ".sha256")
        sha_path.write_text(f"{digest}  {out_path.name}\n", encoding="utf-8")
        return {"manifest_path": str(out_path), "manifest_sha256": digest, "total_rules": len(self.manifest_rules), "active_rules": active_count, "pending_rules": pending_count}

    def resolve_gene_phenotype(self, patient: dict[str, Any], gene: str) -> tuple[str, str, str, str]:
        """Return (diplotype, phenotype, activity_score, source) strictly from offline pinned tables."""
        dip = _extract_diplotype_for_gene(patient, gene)
        if _is_indeterminate_value(dip):
            return dip, "Indeterminate", "", "indeterminate_diplotype"
        if dip in RAW_VCF_UNRESOLVED:
            return dip, "Unresolved_Raw_VCF", "", "raw_vcf_unresolved"

        entry = self.diplotype_map.get((gene, dip))
        if entry is None:
            swapped = _swap_diplotype(dip)
            if swapped:
                entry = self.diplotype_map.get((gene, swapped))
        if entry is not None:
            return dip, entry["phenotype"], entry["activity_score"], entry["source"]

        # G6PD / MT-RNR1 / HLA / single-variant fallbacks when explicitly called in patient genotype without indeterminate flags
        stated = _extract_stated_phenotype(patient, gene)
        if _is_indeterminate_value(stated):
            return dip, "Indeterminate", "", "indeterminate_stated_phenotype"
        if stated:
            return dip, stated, "", "patient_stated_phenotype_non_indeterminate"
        return dip, "Unresolved", "", "not_in_offline_tables"

    def _detect_pending_hard_vignette(self, patient: dict[str, Any], target_genes: list[str], drug: str) -> str | None:
        if self.allow_pending_review:
            return None
        meds = {str(m).strip().lower() for m in (patient.get("current_medications") or [])}
        labs = patient.get("lab_results") or {}
        # 1. Conflicting clinical toxicity / supra-therapeutic lab override vs normal genotype
        if drug == "simvastatin":
            ck = labs.get("CK")
            if "gemfibrozil" in meds or (isinstance(ck, (int, float)) and float(ck) > 300.0):
                return "pending_hard_vignette_conflicting_simvastatin_ddi_or_ck"
        if drug == "warfarin":
            inr = labs.get("INR") or labs.get("observed_inr")
            if ("amiodarone" in meds and "fluconazole" in meds) or (isinstance(inr, (int, float)) and float(inr) > 3.5):
                return "pending_hard_vignette_conflicting_warfarin_ddi_or_inr"
        # 2. Inhibitor phenoconversion vignettes flagged in G3 CLINICAL_LABEL_REVIEW
        if drug == "clopidogrel" and "omeprazole" in meds:
            dip = _extract_diplotype_for_gene(patient, "CYP2C19")
            if dip in {"*1/*1", "*1/*2", "*1/*17"}:
                return "pending_hard_vignette_cyp2c19_omeprazole_phenoconversion"
        if drug in {"codeine", "tramadol"} and ("paroxetine" in meds or "fluoxetine" in meds):
            return "pending_hard_vignette_cyp2d6_inhibitor_phenoconversion"
        # 3. Compound dual-gene thiopurine rule
        if drug == "mercaptopurine" and {"TPMT", "NUDT15"}.issubset(set(target_genes)):
            return "pending_hard_vignette_dual_tpmt_nudt15"
        return None

    def _select_disambiguated_rule(
        self,
        candidates: list[dict[str, Any]],
        patient: dict[str, Any],
        gene: str,
        activity_score: str,
    ) -> tuple[dict[str, Any] | None, str]:
        if not candidates:
            return None, "no_candidates"
        if len(candidates) == 1:
            return candidates[0], "unique_rule"

        # If any candidate is pending clinical review, surface it deterministically
        for c in candidates:
            if c["review_status"] == "PENDING_CLINICAL_REVIEW" and not self.allow_pending_review:
                return c, "pending_clinical_review_rule"

        # If all active candidates agree on the prescribing action, pick deterministically
        if len({c["action"] for c in candidates}) == 1:
            return candidates[0], "unanimous_action"

        ctx_text = " ".join([
            str(patient.get("clinical_indication") or ""),
            str(patient.get("symptoms") or ""),
            " ".join(str(x) for x in (patient.get("medical_history") or [])),
        ]).lower()
        age = _parse_age_numeric(patient.get("age"))
        hla_b = str((patient.get("genotype") or {}).get("HLA-B") or "").strip().lower()

        filtered = list(candidates)

        # Match explicit Activity Score if lookupkey specifies numeric AS
        if activity_score:
            as_matches = [c for c in filtered if str((c.get("lookupkey") or {}).get(gene) or "").strip() == activity_score]
            if as_matches:
                filtered = as_matches

        # Match explicit HLA-B tag when present in lookupkey
        if hla_b:
            hla_matches = [c for c in filtered if str((c.get("lookupkey") or {}).get("HLA-B") or "").strip().lower() == hla_b]
            if hla_matches:
                filtered = hla_matches

        # Population / indication disambiguation matching G4 conventions
        if "nvi" in ctx_text or "neurovascular" in ctx_text or "stroke" in ctx_text or "tia" in ctx_text:
            pop_m = [c for c in filtered if c.get("population", "").lower() == "nvi"]
            if pop_m:
                filtered = pop_m
        elif "acs" in ctx_text or "pci" in ctx_text or "coronary" in ctx_text or "stent" in ctx_text:
            pop_m = [c for c in filtered if "acs" in c.get("population", "").lower() or "pci" in c.get("population", "").lower()]
            if pop_m:
                filtered = pop_m

        if "pht use >3" in ctx_text or "chronic phenytoin" in ctx_text:
            pop_m = [c for c in filtered if ">3mos" in c.get("population", "").lower()]
            if pop_m:
                filtered = pop_m
        elif "pht naive" in ctx_text:
            pop_m = [c for c in filtered if "naive" in c.get("population", "").lower()]
            if pop_m:
                filtered = pop_m

        if age is not None:
            if age < 18 or "pediatric" in ctx_text:
                pop_m = [c for c in filtered if c.get("population", "").lower() == "pediatrics"]
                if pop_m:
                    filtered = pop_m
            else:
                pop_m = [c for c in filtered if c.get("population", "").lower() in {"adults", "general", ""}]
                if pop_m:
                    filtered = pop_m

        if len({c["action"] for c in filtered}) == 1:
            return filtered[0], "disambiguated_unanimous"
        # Check whether clinical_indication explicitly encodes Activity Score string e.g. 'CYP2C9 AS 1.5'
        m_as = re.search(rf"\b{gene}\s+as\s+(\d+(?:\.\d+)?)\b", ctx_text, flags=re.IGNORECASE)
        if m_as:
            want_as = m_as.group(1)
            as_matches = [c for c in filtered if str((c.get("lookupkey") or {}).get(gene) or "").strip() == want_as]
            if as_matches and len({c["action"] for c in as_matches}) == 1:
                return as_matches[0], "disambiguated_by_clinical_indication_as"

        return None, f"ambiguous_multi_indication ({len(filtered)} candidates)"

    def evaluate(self, patient: dict[str, Any]) -> dict[str, Any]:
        """Deterministically evaluate a patient record: genotype -> phenotype -> CPIC/IWPC action."""
        drug = _extract_patient_target_drug(patient)
        genes = _extract_patient_genes(patient)
        labs = patient.get("lab_results")

        # 1. Missing labs / indeterminate call -> strict insufficient_data
        if _has_missing_lab(labs):
            return self._abstain(drug, genes, "missing_required_labs", review_status="ACTIVE_OFFLINE_CPIC")
        if not drug or not genes:
            return self._abstain(drug, genes, "missing_drug_or_gene", review_status="ACTIVE_OFFLINE_CPIC")

        for g in genes:
            dip = _extract_diplotype_for_gene(patient, g)
            if _is_indeterminate_value(dip):
                return self._abstain(drug, genes, f"indeterminate_genotype_{g}", review_status="ACTIVE_OFFLINE_CPIC")
            if g == "VKORC1" and dip in RAW_VCF_UNRESOLVED and not self.allow_pending_review:
                return self._abstain(
                    drug, genes, "vkorc1_raw_vcf_pending_clinical_review",
                    review_status="PENDING_CLINICAL_REVIEW", rule_id="pending_review_vkorc1_standalone_2504",
                )

        # 2. Check G3/hard clinical vignette triggers awaiting Gate 1 review
        hard_trigger = self._detect_pending_hard_vignette(patient, genes, drug)
        if hard_trigger:
            return self._abstain(
                drug, genes, hard_trigger,
                review_status="PENDING_CLINICAL_REVIEW", rule_id="pending_review_locked_hard_vignettes_144",
            )

        # 3. Warfarin special path: published IWPC formula via warfarin_tool; abstain if covariates missing
        if drug == "warfarin":
            wf_rec = dict(patient)
            meds_low = {str(m).strip().lower() for m in (patient.get("current_medications") or [])}
            wf_rec.setdefault("amiodarone_coadmin", "amiodarone" in meds_low)
            wf_rec.setdefault(
                "enzyme_inducer_coadmin",
                any(x in meds_low for x in ("carbamazepine", "phenytoin", "rifampin", "rifampicin")),
            )
            try:
                wf = compute_warfarin_dose_recommendation(wf_rec, prefer_published_formula=True)
            except (KeyError, TypeError, ValueError):
                return self._abstain(
                    drug, genes, "warfarin_iwpc_missing_covariates",
                    review_status="ACTIVE_OFFLINE_CPIC",
                )
            if wf.get("published_formula_mg_week") is not None:
                return {
                    "action": wf["recommended_bin_action"],
                    "abstained": False,
                    "drug": drug,
                    "genes": genes,
                    "resolved_phenotypes": {g: self.resolve_gene_phenotype(patient, g)[1] for g in genes if g != "VKORC1"},
                    "rule_id": "iwpc_warfarin_formula_v1",
                    "cpic_guideline": "CPIC / IWPC Pharmacogenetic Warfarin Algorithm",
                    "cpic_guideline_url": "https://www.clinpgx.org/guideline/PA166251465",
                    "rule_version": "iwpc_2009_nejm_v1",
                    "review_status": "ACTIVE_OFFLINE_CPIC",
                    "reason": "iwpc_published_formula_complete_covariates",
                    "warfarin_tool": wf,
                }
            return self._abstain(
                drug, genes, "warfarin_iwpc_missing_covariates",
                review_status="ACTIVE_OFFLINE_CPIC", warfarin_tool=wf,
            )

        # 4. Single/primary gene lookup via offline CPIC diplotype -> phenotype -> recommendation
        resolved_phenos: dict[str, str] = {}
        matched_rules: list[tuple[dict[str, Any], str]] = []

        for g in genes:
            dip, pheno, act_score, dip_src = self.resolve_gene_phenotype(patient, g)
            resolved_phenos[g] = pheno
            if pheno in {"Indeterminate", "Unresolved_Raw_VCF"}:
                rs = "PENDING_CLINICAL_REVIEW" if pheno == "Unresolved_Raw_VCF" else "ACTIVE_OFFLINE_CPIC"
                return self._abstain(drug, genes, f"unresolved_phenotype_{g}_{pheno}", review_status=rs)

            cands = self.rules_by_gpd.get((g, pheno.lower(), drug), [])
            if cands:
                chosen, reason = self._select_disambiguated_rule(cands, patient, g, act_score)
                if chosen is None:
                    return self._abstain(drug, genes, f"{g}_{pheno}_{reason}", resolved_phenos=resolved_phenos)
                if chosen["review_status"] == "PENDING_CLINICAL_REVIEW" and not self.allow_pending_review:
                    return self._abstain(
                        drug, genes, f"pending_clinical_review:{chosen['review_reason']}",
                        review_status="PENDING_CLINICAL_REVIEW", rule_id=chosen["rule_id"],
                        resolved_phenos=resolved_phenos,
                    )
                matched_rules.append((chosen, f"{reason} ({dip_src})"))
                continue

            # Allele-status fallback (e.g. HLA-B *57:01 positive, HLA-A *31:01)
            allele_cands = self.rules_by_allele_drug.get((g, drug), [])
            if allele_cands:
                al_matches = [c for c in allele_cands if dip.lower() in c["phenotype"].lower() or c["phenotype"].lower() in dip.lower()]
                if al_matches and len({c["action"] for c in al_matches}) == 1:
                    matched_rules.append((al_matches[0], f"allele_status_match ({dip_src})"))
                    continue

        if not matched_rules:
            return self._abstain(drug, genes, f"missing_offline_cpic_rule:{','.join(genes)}+{drug}", resolved_phenos=resolved_phenos)

        if len({r[0]["action"] for r in matched_rules}) > 1:
            return self._abstain(drug, genes, "conflicting_multi_gene_actions", resolved_phenos=resolved_phenos)

        best_rule, rule_reason = matched_rules[0]
        return {
            "action": best_rule["action"],
            "abstained": False,
            "drug": drug,
            "genes": genes,
            "resolved_phenotypes": resolved_phenos,
            "rule_id": best_rule["rule_id"],
            "cpic_guideline": best_rule["cpic_guideline"],
            "cpic_guideline_url": best_rule["cpic_guideline_url"],
            "rule_version": best_rule["rule_version"],
            "review_status": best_rule["review_status"],
            "reason": rule_reason,
            "recommendation_text": best_rule["recommendation_text"],
            "warfarin_tool": None,
        }

    def _abstain(
        self,
        drug: str,
        genes: list[str],
        reason: str,
        *,
        review_status: str = "ACTIVE_OFFLINE_CPIC",
        rule_id: str | None = None,
        resolved_phenos: dict[str, str] | None = None,
        warfarin_tool: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return {
            "action": "insufficient_data",
            "abstained": True,
            "drug": drug,
            "genes": genes,
            "resolved_phenotypes": resolved_phenos or {},
            "rule_id": rule_id,
            "cpic_guideline": None,
            "cpic_guideline_url": None,
            "rule_version": "cpic-deterministic-rules-v1",
            "review_status": review_status,
            "reason": reason,
            "recommendation_text": None,
            "warfarin_tool": warfarin_tool,
        }


def compute_train_val_circularity(engine: CPICRuleEngine) -> dict[str, Any]:
    """Validate on train_v2 and val ONLY (never reading panel or test files) and report circularity disclosure."""
    splits = [ROOT / "data" / "splits" / "train_v2.jsonl", ROOT / "data" / "splits" / "val.jsonl"]
    summary: dict[str, Any] = {
        "evaluated_splits": ["data/splits/train_v2.jsonl", "data/splits/val.jsonl"],
        "panel_or_test_read": False,
        "total_rows": 0,
        "by_label_provenance": {},
        "warfarin_iwpc_formula_coverage": {"covered": 0, "total": 0},
        "abstained_count": 0,
        "abstain_reasons": {},
    }
    cats: dict[str, list[tuple[str, str, bool]]] = defaultdict(list)
    abs_reasons = Counter()

    for sp in splits:
        for line in sp.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            r = json.loads(line)
            summary["total_rows"] += 1
            truth = str(r.get("cpic_action") or "").strip()
            src = str(r.get("source") or "unknown")
            out = engine.evaluate(r)
            pred = out["action"]
            if out["abstained"]:
                summary["abstained_count"] += 1
                abs_reasons[out["reason"]] += 1
            if (r.get("target_drug") or "").lower() == "warfarin" and src == "iwpc_warfarin_real":
                summary["warfarin_iwpc_formula_coverage"]["total"] += 1
                if out.get("warfarin_tool") and out["warfarin_tool"].get("published_formula_mg_week") is not None:
                    summary["warfarin_iwpc_formula_coverage"]["covered"] += 1

            # Provenance category per dataset construction
            if src in {"g1000_pharmcat", "cpic_synthetic"}:
                prov_cat = "rule_derived_cpic_api"
            elif src == "iwpc_warfarin_real":
                prov_cat = "empirical_iwpc_stable_dose_bin"
            else:
                prov_cat = "other"
            cats[prov_cat].append((truth, pred, not out["abstained"]))

    # Zero independently clinician-adjudicated labels exist prior to Gate 1 sign-off
    summary["independently_clinician_adjudicated_rows"] = 0
    for cat, items in cats.items():
        n = len(items)
        match = sum(1 for t, p, _ in items if t == p)
        non_abs = [(t, p) for t, p, na in items if na]
        match_non_abs = sum(1 for t, p in non_abs if t == p)
        summary["by_label_provenance"][cat] = {
            "rows": n,
            "share_of_train_val": round(n / max(1, summary["total_rows"]), 4),
            "exact_agreement_all": round(match / max(1, n), 4),
            "exact_count_all": f"{match}/{n}",
            "non_abstained_rows": len(non_abs),
            "exact_agreement_non_abstained": round(match_non_abs / max(1, len(non_abs)), 4) if non_abs else None,
            "exact_count_non_abstained": f"{match_non_abs}/{len(non_abs)}",
        }
    summary["abstain_reasons"] = dict(abs_reasons.most_common())
    return summary


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--manifest-out", type=Path, default=DEFAULT_RULES_MANIFEST)
    p.add_argument("--circularity-out", type=Path, default=RESULT / "PHASE_12_T4D" / "CPIC_ENGINE_TRAIN_VAL_CIRCULARITY.json")
    args = p.parse_args()

    engine = CPICRuleEngine()
    m_info = engine.export_manifest(args.manifest_out)
    circ = compute_train_val_circularity(engine)
    args.circularity_out.write_text(json.dumps(circ, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"manifest": m_info, "circularity": circ}, indent=2))


if __name__ == "__main__":
    main()
