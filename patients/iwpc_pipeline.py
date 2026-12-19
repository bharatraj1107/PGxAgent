"""Process the IWPC Warfarin Pharmacogenetics dataset as an independent real-world test set.

Action-Label Derivation (Klein et al., N Engl J Med 2009; 360:753-764; PMID 19228618; DOI 10.1056/NEJMoa0809329):
Observed stable weekly therapeutic warfarin dose is benchmarked against the standard adult starting regimen
of 35 mg/week (5 mg/day) using the published IWPC three-tier clinical sensitivity thresholds:
  - <= 21.0 mg/week (<= 3 mg/day): High warfarin sensitivity / low dose requirement -> cpic_action = "lower_dose"
  - 21.0 < dose < 49.0 mg/week (3-7 mg/day): Standard intermediate dose -> cpic_action = "standard"
  - >= 49.0 mg/week (>= 7 mg/day): Low warfarin sensitivity / high dose requirement -> cpic_action = "higher_dose"
"""
from __future__ import annotations

import hashlib
import json
import math
from collections import Counter
from pathlib import Path

try:
    import xlrd
except ImportError:
    xlrd = None

ROOT = Path(r"E:\final_year")
IWPC_XLS = ROOT / "data" / "raw" / "iwpc" / "PS206767-553247439.xls"
IWPC_TEST_SITES = {"7.0", "14.0", "6.0", "9.0", "2.0"}   # 5 clinical sites (zero train/val overlap)
IWPC_VAL_SITES = {"15.0", "17.0", "19.0"}                 # 3 clinical sites (zero train/test overlap)
# Remaining 13 sites -> iwpc_train

INDICATION_MAP = {
    "1": "Deep Vein Thrombosis (DVT)",
    "2": "Pulmonary Embolism (PE)",
    "3": "Atrial Fibrillation / Flutter",
    "4": "Heart Valve Replacement",
    "5": "Cardiomyopathy / LV Dysfunction",
    "6": "Cerebrovascular Accident / TIA",
    "7": "Prophylaxis / Other Thromboembolism",
    "8": "Other Cardiovascular Indication",
}


def cyp2c9_phenotype(diplotype: str) -> str:
    d = (diplotype or "").strip()
    if not d or d.upper() in {"NA", "N/A", "UNKNOWN"}:
        return "Indeterminate"
    if d == "*1/*1":
        return "Normal Metabolizer"
    if d in {"*1/*2", "*1/*3", "*2/*2"}:
        return "Intermediate Metabolizer"
    if d in {"*2/*3", "*3/*3", "*1/*5", "*1/*6", "*1/*11"}:
        return "Poor Metabolizer" if d in {"*2/*3", "*3/*3"} else "Intermediate Metabolizer"
    return "Intermediate Metabolizer" if ("*2" in d or "*3" in d) else "Indeterminate"


def vkorc1_sensitivity(gt: str) -> str:
    g = (gt or "").strip().upper()
    if g == "A/A":
        return "High Warfarin Sensitivity (VKORC1 -1639 A/A)"
    if g in {"A/G", "G/A"}:
        return "Intermediate Warfarin Sensitivity (VKORC1 -1639 A/G)"
    if g == "G/G":
        return "Normal Warfarin Sensitivity (VKORC1 -1639 G/G)"
    return "Indeterminate"


def iwpc_expected_dose_mg_wk(age_decade: float, height_cm: float, weight_kg: float, race: str, enzyme_inducer: bool, amiodarone: bool, cyp2c9: str, vkorc1: str) -> float | None:
    """Published IWPC pharmacogenetic dosing algorithm (NEJM 2009) for weekly warfarin dose (mg/week)."""
    if any(v is None or math.isnan(v) for v in (age_decade, height_cm, weight_kg)):
        return None
    sqrt_dose = 5.6044 - 0.2614 * age_decade + 0.0087 * height_cm + 0.0128 * weight_kg
    if vkorc1 in {"A/G", "G/A"}:
        sqrt_dose -= 0.8677
    elif vkorc1 == "A/A":
        sqrt_dose -= 1.6974
    elif vkorc1 != "G/G":
        sqrt_dose -= 0.4854
    if cyp2c9 == "*1/*2":
        sqrt_dose -= 0.5211
    elif cyp2c9 == "*1/*3":
        sqrt_dose -= 0.9357
    elif cyp2c9 == "*2/*2":
        sqrt_dose -= 1.0616
    elif cyp2c9 == "*2/*3":
        sqrt_dose -= 1.9206
    elif cyp2c9 == "*3/*3":
        sqrt_dose -= 2.3312
    rl = (race or "").lower()
    if "asian" in rl:
        sqrt_dose -= 0.1092
    elif "black" in rl or "african" in rl:
        sqrt_dose -= 0.2760
    elif "missing" in rl or "unknown" in rl:
        sqrt_dose -= 0.1032
    if enzyme_inducer:
        sqrt_dose += 1.1816
    if amiodarone:
        sqrt_dose -= 0.5503
    return round(max(0.0, sqrt_dose) ** 2, 2)


def parse_age_decade(age_str: str) -> float | None:
    s = str(age_str or "").strip()
    if "-" in s:
        try:
            lo = int(s.split("-")[0].strip())
            return lo / 10.0
        except Exception:
            return None
    if s.startswith("90"):
        return 9.0
    try:
        return float(s) // 10
    except Exception:
        return None


def main() -> None:
    wb = xlrd.open_workbook(str(IWPC_XLS))
    sheet = wb.sheet_by_name("Subject Data")
    hdr = [str(sheet.cell_value(0, c)).strip() for c in range(sheet.ncols)]

    records = []
    for r_idx in range(1, sheet.nrows):
        row = {hdr[c]: sheet.cell_value(r_idx, c) for c in range(sheet.ncols)}
        dose = row.get("Therapeutic Dose of Warfarin")
        try:
            dose_val = float(dose)
        except Exception:
            continue
        if dose_val <= 0:
            continue

        cyp2c9 = str(row.get("CYP2C9 consensus") or "").strip()
        vkorc1 = str(row.get("VKORC1 -1639 consensus") or "").strip()
        if cyp2c9 in {"", "NA"} and vkorc1 in {"", "NA"}:
            continue

        age_str = str(row.get("Age") or "").strip()
        age_dec = parse_age_decade(age_str)
        try:
            ht = float(row.get("Height (cm)"))
            wt = float(row.get("Weight (kg)"))
        except Exception:
            ht, wt = float("nan"), float("nan")

        amio = str(row.get("Amiodarone (Cordarone)") or "").strip() in {"1", "1.0", "Yes", "yes"}
        enz_ind = any(
            str(row.get(col) or "").strip() in {"1", "1.0", "Yes", "yes"}
            for col in ("Carbamazepine (Tegretol)", "Phenytoin (Dilantin)", "Rifampin or Rifampicin")
        )
        race = str(row.get("Race (OMB)") or row.get("Race (Reported)") or "Unknown").strip()
        ind_raw = str(row.get("Indication for Warfarin Treatment") or "").split(".")[0].strip()
        ind_txt = INDICATION_MAP.get(ind_raw, "Thromboembolic prophylaxis")

        try:
            inr = float(row.get("INR on Reported Therapeutic Dose of Warfarin"))
        except Exception:
            inr = None
        target_inr = str(row.get("Target INR") or "2.0-3.0").strip()

        cyp_pheno = cyp2c9_phenotype(cyp2c9)
        vk_sens = vkorc1_sensitivity(vkorc1)
        algo_dose = iwpc_expected_dose_mg_wk(age_dec, ht, wt, race, enz_ind, amio, cyp2c9, vkorc1)

        if dose_val <= 21.0:
            dose_tier = "Low dose requirement (<=21 mg/week; high sensitivity)"
            cpic_action = "lower_dose"
            plan_txt = (
                f"Reduce initial warfarin dose per CPIC/IWPC pharmacogenetic algorithm (low dose requirement <=21 mg/week; "
                f"observed stable dose {dose_val} mg/week). Monitor INR closely and review concomitant CYP2C9 inhibitors such as amiodarone."
            )
        elif dose_val >= 49.0:
            dose_tier = "High dose requirement (>=49 mg/week; normal/low sensitivity)"
            cpic_action = "higher_dose"
            plan_txt = (
                f"Use higher initial/maintenance warfarin dosing (>=49 mg/week; low warfarin sensitivity) per CPIC/IWPC algorithm; "
                f"observed stable dose {dose_val} mg/week. Monitor INR closely and review enzyme inducers/CYP2C9 inhibitors."
            )
        else:
            dose_tier = "Standard intermediate dose (21-49 mg/week)"
            cpic_action = "standard"
            plan_txt = (
                f"Initiate standard warfarin dosing with INR-guided titration per CPIC/IWPC algorithm (intermediate dose 21-49 mg/week; "
                f"observed stable dose {dose_val} mg/week). Monitor INR closely and review concomitant CYP2C9 inhibitors such as amiodarone."
            )

        meds = ["warfarin"]
        if amio:
            meds.append("amiodarone")
        if str(row.get("Simvastatin (Zocor)") or "").strip() in {"1", "1.0"}:
            meds.append("simvastatin")
        if str(row.get("Aspirin") or "").strip() in {"1", "1.0"}:
            meds.append("aspirin")

        site_id = str(row.get("Project Site") or "UNK").strip()
        if site_id in IWPC_TEST_SITES:
            sp_name = "iwpc_test"
        elif site_id in IWPC_VAL_SITES:
            sp_name = "iwpc_val"
        else:
            sp_name = "iwpc_train"

        src_subj = str(row.get("PharmGKB Subject ID") or f"SITE{site_id}_R{r_idx}")
        opaque_pid = "pt_" + hashlib.sha256(f"iwpc:{src_subj}:{r_idx}".encode("utf-8")).hexdigest()[:10]
        rec = {
            "patient_id": opaque_pid,
            "opaque_id": opaque_pid,
            "source_patient_id": src_subj,
            "clinical_site": site_id,
            "source": "iwpc_warfarin_real",
            "is_synthetic": False,
            "is_real_genotype": True,
            "synthetic_only": False,
            "data_origin": "real",
            "split": sp_name,
            "age": age_str or "Unknown",
            "sex": str(row.get("Gender") or "Unknown").capitalize(),
            "ancestry_population": race,
            "symptoms": f"Anticoagulation evaluation for {ind_txt}",
            "lab_results": {
                "target_inr": target_inr,
                "observed_inr": inr,
                "height_cm": None if math.isnan(ht) else round(ht, 1),
                "weight_kg": None if math.isnan(wt) else round(wt, 1),
            },
            "genotype": {"CYP2C9": cyp2c9 or "Unknown", "VKORC1_rs9923231": vkorc1 or "Unknown"},
            "gene": "CYP2C9, VKORC1",
            "star_allele": f"CYP2C9 {cyp2c9}; VKORC1 {vkorc1}",
            "metabolizer_phenotype": f"CYP2C9 {cyp_pheno}; {vk_sens}",
            "current_medications": meds,
            "medical_history": [ind_txt],
            "past_visits": [],
            "drug_response": dose_tier,
            "cpic_action": cpic_action,
            "target_drug": "warfarin",
            "adverse_drug_reactions": ["Hemorrhage / supratherapeutic INR risk" if ("*2" in cyp2c9 or "*3" in cyp2c9 or "A" in vkorc1 or amio) else "Standard bleeding monitoring"],
            "therapeutic_dose_mg_week": dose_val,
            "iwpc_algorithm_dose_mg_week": algo_dose,
            "amiodarone_coadmin": amio,
            "enzyme_inducer_coadmin": enz_ind,
            "clinical_assessment": (
                f"Real-world IWPC warfarin patient ({race}, age {age_str}, {ind_txt}) carrying CYP2C9 {cyp2c9} "
                f"({cyp_pheno}) and VKORC1 -1639G>A {vkorc1} ({vk_sens})."
            ),
            "evidence_supported_plan": plan_txt,
        }
        records.append(rec)

    splits_dir = ROOT / "data" / "splits"
    splits_dir.mkdir(parents=True, exist_ok=True)
    by_split = {"iwpc_train": [], "iwpc_val": [], "iwpc_test": []}
    for r in records:
        by_split[r["split"]].append(r)
    for sp_name, sp_rows in by_split.items():
        with open(splits_dir / f"{sp_name}.jsonl", "w", encoding="utf-8") as f:
            for r in sp_rows:
                f.write(json.dumps(r) + "\n")

    test_recs = by_split["iwpc_test"]
    summary = {
        "total_iwpc_kept_records": len(records),
        "site_split_counts": {k: len(v) for k, v in by_split.items()},
        "site_split_class_counts": {k: dict(Counter(r["cpic_action"] for r in v)) for k, v in by_split.items()},
        "site_split_sites": {
            "iwpc_test": sorted(IWPC_TEST_SITES),
            "iwpc_val": sorted(IWPC_VAL_SITES),
            "iwpc_train": sorted({r["clinical_site"] for r in by_split["iwpc_train"]}),
        },
        "total_iwpc_test_records": len(test_recs),
        "mean_therapeutic_dose_mg_week": round(sum(r["therapeutic_dose_mg_week"] for r in test_recs) / max(1, len(test_recs)), 2),
        "amiodarone_cases": sum(1 for r in test_recs if r["amiodarone_coadmin"]),
        "lower_dose_cases": sum(1 for r in test_recs if r["cpic_action"] == "lower_dose"),
        "standard_dose_cases": sum(1 for r in test_recs if r["cpic_action"] == "standard"),
        "higher_dose_cases": sum(1 for r in test_recs if r["cpic_action"] == "higher_dose"),
    }
    (splits_dir / "iwpc_test_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
