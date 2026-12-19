"""Compare research-only IWPC dose models on site-held-out development data."""
from collections import Counter
import json

import numpy as np
from sklearn.compose import ColumnTransformer
from sklearn.impute import SimpleImputer
from sklearn.linear_model import Ridge
from sklearn.metrics import mean_absolute_error, mean_squared_error
from sklearn.model_selection import GroupKFold, GridSearchCV
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import OneHotEncoder, StandardScaler

from evaluation.metrics.clinical_metrics import wilson_ci95
from evaluation.metrics.imbalance_and_baselines import compute_imbalance_metrics
from patients.iwpc_pipeline import parse_age_decade
from tools.consolidate_research_evidence import ROOT, RESULT, PHASE10, csv_rows, csv_out, load_json, sha

OUT = RESULT / "PHASE_11_DATASET_REVIEW"
SOURCE = "https://www.nejm.org/doi/suppl/10.1056/NEJMoa0809329/suppl_file/nejm_intwarfpharmacons_753sa1.pdf#page=5"
SPLITS = ROOT / "data/splits"
PANEL = ROOT / "training/data/t4d_v1/dev_template_shift_pairs.jsonl"
CYP_OFFSETS = {"*1/*1": 0, "*1/*2": -.5211, "*1/*3": -.9357, "*2/*2": -1.0616,
               "*2/*3": -1.9206, "*3/*3": -2.3312}


def read_jsonl(path):
    return [json.loads(s) for s in path.read_text(encoding="utf-8").splitlines() if s.strip()]


def bin_dose(x):
    return "lower_dose" if x <= 21 else "higher_dose" if x >= 49 else "standard"


def cyp_category(r):
    called = "/".join(sorted(r["genotype"].get("CYP2C9", "").split("/")))
    return called if called in CYP_OFFSETS else "unrecognized"


def vk_category(r):
    called = "/".join(sorted(r["genotype"].get("VKORC1_rs9923231", "").upper().split("/")))
    return called if called in {"A/A", "A/G", "G/G"} else "unrecognized"


def race_category(r):
    label = str(r.get("ancestry_population", "")).casefold()
    if "mixed" in label or "unknown" in label or not label or "missing" in label or "not reported" in label:
        return "unknown_or_mixed"
    if "asian" in label:
        return "asian"
    if "black" in label or "african" in label:
        return "black"
    return "other"


def covariates(r):
    age = parse_age_decade(r["age"])
    labs = r["lab_results"]
    return age, labs.get("height_cm"), labs.get("weight_kg")


def published_formula(r, genetic):
    age, height, weight = covariates(r)
    if any(x is None or not np.isfinite(x) for x in (age, height, weight)):
        return None
    enzyme, amio = bool(r["enzyme_inducer_coadmin"]), bool(r["amiodarone_coadmin"])
    race = race_category(r)
    if genetic:
        ancestry = {"asian": -.1092, "black": -.2760, "unknown_or_mixed": -.1032}.get(race, 0)
        vkorc = {"A/A": -1.6974, "A/G": -.8677, "G/G": 0}.get(vk_category(r), -.4854)
        cyp = CYP_OFFSETS.get(cyp_category(r), -.2188)
        root = 5.6044-.2614*age+.0087*height+.0128*weight+ancestry+vkorc+cyp+1.1816*enzyme-.5503*amio
    else:
        ancestry = {"asian": -.6752, "black": .4060, "unknown_or_mixed": .0443}.get(race, 0)
        root = 4.0376-.2546*age+.0118*height+.0134*weight+ancestry+1.2799*enzyme-.5695*amio
    return root**2


def feature_matrix(rows):
    return np.array([(*[np.nan if x is None else x for x in covariates(r)],
                      int(r["enzyme_inducer_coadmin"]), int(r["amiodarone_coadmin"]),
                      race_category(r), cyp_category(r), vk_category(r)) for r in rows], dtype=object)


def ridge_pipeline(alpha=1.0):
    preprocessing = ColumnTransformer([
        ("continuous", make_pipeline(SimpleImputer(strategy="median", add_indicator=True), StandardScaler()), [0,1,2]),
        ("medications", "passthrough", [3,4]),
        ("categories", OneHotEncoder(handle_unknown="ignore", sparse_output=False), [5,6,7]),
    ])
    return make_pipeline(preprocessing, Ridge(alpha=alpha))


def summarize(cohort, method, cases, choices, continuous=None):
    applicable = [i for i, choice in enumerate(choices) if choice is not None]
    truth = [cases[i]["cpic_action"] for i in applicable]
    preds = [choices[i] for i in applicable]
    hits = sum(a == b for a, b in zip(truth, preds))
    n = len(truth)
    m = compute_imbalance_metrics(truth, preds) if n else {}
    lo, hi = wilson_ci95(hits, n) if n else (None, None)
    row = {"cohort": cohort, "method": method, "n_cases": len(cases), "n_scored": n, "correct": hits,
           "accuracy_scored": hits/n if n else None, "accuracy_all_missing_counted_wrong": hits/len(cases),
           "wilson_low": lo, "wilson_high": hi, "macro_f1_scored": m.get("macro_f1"),
           "higher_dose_recall_scored": m.get("higher_dose_recall"), "predicted_higher_dose": preds.count("higher_dose"),
           "recorded_low": sum(r["cpic_action"] == "lower_dose" for r in cases),
           "recorded_standard": sum(r["cpic_action"] == "standard" for r in cases),
           "recorded_high": sum(r["cpic_action"] == "higher_dose" for r in cases)}
    row["higher_dose_recall_scored"] = m["per_class_recall"]["higher_dose"] if "higher_dose" in truth else None
    if continuous is not None and n:
        observed = [cases[i]["therapeutic_dose_mg_week"] for i in applicable]
        doses = [continuous[i] for i in applicable]
        row.update(mae_mg_week=mean_absolute_error(observed, doses),
                   rmse_mg_week=mean_squared_error(observed, doses)**.5)
    return row


def main():
    manifest = load_json(SPLITS / "split_manifest.json")["output_hashes"]
    for name in ("iwpc_train", "iwpc_val"):
        assert sha(SPLITS / f"{name}.jsonl") == manifest[f"{name}.jsonl"]
    assert sha(PANEL) == load_json(PHASE10 / "evaluation_manifest.json")["development_sha256"]
    train, dev = (read_jsonl(SPLITS / f"iwpc_{s}.jsonl") for s in ("train", "val"))
    assert not {r["clinical_site"] for r in train} & {r["clinical_site"] for r in dev}
    assert not {r["source_patient_id"] for r in train} & {r["source_patient_id"] for r in dev}
    for r in train+dev:
        assert bin_dose(r["therapeutic_dose_mg_week"]) == r["cpic_action"]
    stress = [r["reference"] for r in read_jsonl(PANEL) if r["source_split"] == "iwpc_val"]
    assert len(stress) == 8 and {r["patient_id"] for r in stress} <= {r["patient_id"] for r in dev}
    groups = [r["clinical_site"] for r in train]
    fit = GridSearchCV(ridge_pipeline(), {"ridge__alpha": [.1, 1, 10, 100]},
                       cv=GroupKFold(n_splits=min(5,len(set(groups)))), scoring="neg_mean_absolute_error")
    y = [r["therapeutic_dose_mg_week"] for r in train]
    fit.fit(feature_matrix(train), y, groups=groups)
    results, case_details = [], []
    for cohort, cases in (("site_held_out_development",dev), ("phase10_high_dose_stress",stress)):
        predictions = {
            "fixed_35_mg_week": [35.0]*len(cases),
            "training_median": [float(np.median(y))]*len(cases),
            "archived_pg_formula": [r.get("iwpc_algorithm_dose_mg_week") for r in cases],
            "published_clinical_formula": [published_formula(r, False) for r in cases],
            "published_pg_formula": [published_formula(r, True) for r in cases],
            "site_CV_ridge": [float(x) for x in np.maximum(0,fit.predict(feature_matrix(cases)))],
        }
        complete = [i for i,r in enumerate(cases) if all(xs[i] is not None for xs in predictions.values())]
        for name, doses in predictions.items():
            choices = [bin_dose(x) if x is not None else None for x in doses]
            results.append(summarize(cohort,name,cases,choices,doses))
            results.append(summarize(cohort+"_common_complete",name,[cases[i] for i in complete],
                                     [choices[i] for i in complete],[doses[i] for i in complete]))
        if cohort == "phase10_high_dose_stress":
            existing = csv_rows(PHASE10/"case_level_metrics.csv")
            for checkpoint in ("t4b_300","t4c_200","t4c_300"):
                for prompt in ("canonical","shifted"):
                    index = {r["patient_id"]:r["prediction"] for r in existing if r["mode"]=="selective"
                             and r["endpoint"]=="iwpc_observed_dose_bin" and r["checkpoint"]==checkpoint and r["prompt"]==prompt}
                    results.append(summarize(cohort,f"{checkpoint}_{prompt}",cases,[index[r["patient_id"]] for r in cases]))
            phase10 = {r["patient_id"]:r for r in read_jsonl(PANEL) if r["source_split"]=="iwpc_val"}
            for i,r in enumerate(cases):
                pr = phase10[r["patient_id"]]["canonical_prompt"]
                actors = {f'{x["checkpoint"]}_{x["prompt"]}':x["prediction"] for x in existing
                          if x["patient_id"]==r["patient_id"] and x["mode"]=="selective"}
                case_details.append({"patient_id":r["patient_id"],"site":r["clinical_site"],
                                     "observed_dose_mg_week":r["therapeutic_dose_mg_week"],"expected_bin":r["cpic_action"],
                                     "CYP2C9":cyp_category(r),"VKORC1_rs9923231":vk_category(r),
                                     "missing_covariates":"|".join(k for k,v in zip(("age","height","weight"),covariates(r)) if v is None),
                                     "inducer_field_explicit_in_prompt":"inducer" in pr.casefold(),
                                     "amiodarone_mentioned":"amiodarone" in pr.casefold(),
                                     **actors,**{name:ds[i] for name,ds in predictions.items()}})
    csv_out(OUT/"IWPC_DEVELOPMENT_COMPARISON.csv",results)
    csv_out(OUT/"IWPC_STRESS_CASES.csv",case_details)
    changed = sum(abs(float(r["iwpc_algorithm_dose_mg_week"])-published_formula(r,True))>.05 for r in dev
                  if r.get("iwpc_algorithm_dose_mg_week") is not None and published_formula(r,True) is not None)
    stats = {"training_cases":len(train),"training_sites":len(set(groups)),"dev_cases":len(dev),
             "dev_sites":len({r["clinical_site"] for r in dev}),"cv_alpha":fit.best_params_["ridge__alpha"],
             "cv_mae":-fit.best_score_,"dev_archived_formula_diff_gt_0.05_mg_week":changed,
             "dev_class_counts":dict(Counter(r["cpic_action"] for r in dev)),
             "train_class_counts":dict(Counter(r["cpic_action"] for r in train)),
             "stress_complete":sum(not r["missing_covariates"] for r in case_details),
             "training_sha256":manifest["iwpc_train.jsonl"],"development_sha256":manifest["iwpc_val.jsonl"],
             "feature_definition":"Age decade, height, weight, medication flags, and grouped recorded race/genotypes",
             "selection":"GroupKFold by training site, candidate Ridge alpha .1/1/10/100, mean training-CV MAE"}
    (OUT/"IWPC_METHOD_PROVENANCE.json").write_text(json.dumps(stats,indent=2)+"\n",encoding="utf-8")
    print(json.dumps(stats,indent=2))


if __name__ == "__main__":
    main()
