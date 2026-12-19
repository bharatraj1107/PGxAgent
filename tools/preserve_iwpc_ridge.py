"""Recover the already selected Ridge coefficients without re-running model selection."""
import json
import math

import numpy as np
import sklearn

from tools.consolidate_research_evidence import ROOT, RESULT, csv_rows, load_json, sha
from tools.evaluate_iwpc_development import feature_matrix, read_jsonl, ridge_pipeline

OUT = RESULT / "PHASE_12_T4D"
SOURCE = RESULT / "PHASE_11_DATASET_REVIEW"
TRAIN = ROOT / "data/splits/iwpc_train.jsonl"


def predict(specification, record):
    """Return a research stable-dose estimate from the portable artifact."""
    values = feature_matrix([record])[0]
    missing = [not np.isfinite(float(v)) for v in values[:3]]
    spec = specification["preprocessing"]
    filled = [median if miss else float(value) for value, miss, median
              in zip(values[:3], missing, spec["training_medians"])]
    filled.extend(float(missing[i]) for i in spec["missing_indicator_indices"])
    continuous = [(x-mean)/scale for x,mean,scale in zip(filled,spec["means"],spec["scales"])]
    categories = [float(v==category) for v, vocab in zip(values[5:],spec["category_values"])
                  for category in vocab]
    x = [*continuous, *values[3:5], *categories]
    return max(0.0, specification["intercept"] + sum(c*v for c,v in zip(specification["coefficients"],x,strict=True)))


def main():
    target = OUT / "IWPC_RIDGE_RESEARCH_MODEL.json"
    protocol = load_json(SOURCE / "IWPC_METHOD_PROVENANCE.json")
    if sha(TRAIN) != protocol["training_sha256"]:
        raise ValueError("Saved training cohort hash mismatch.")
    if sha(ROOT/"data/splits/iwpc_val.jsonl") != protocol["development_sha256"]:
        raise ValueError("Saved development cohort hash mismatch.")
    if target.is_file():
        artifact = load_json(target)
    else:
        train = read_jsonl(TRAIN)
        estimator = ridge_pipeline(alpha=protocol["cv_alpha"])
        estimator.fit(feature_matrix(train), [r["therapeutic_dose_mg_week"] for r in train])
        prep = estimator.named_steps["columntransformer"]
        cont = prep.named_transformers_["continuous"]
        imputer = cont.named_steps["simpleimputer"]
        scaler = cont.named_steps["standardscaler"]
        ridge = estimator.named_steps["ridge"]
        artifact = {
            "scope":"Research estimate of observed stable dose. Separate from guideline action.",
            "preservation":"Reconstructed fixed-alpha estimator from pinned training rows. Prior CV and development results reused.",
            "sklearn_version":sklearn.__version__,"training_sha256":protocol["training_sha256"],
            "alpha":protocol["cv_alpha"],"training_cases":protocol["training_cases"],
            "training_sites":protocol["training_sites"],"selection":protocol["selection"],
            "original_selection_cv_mae":protocol["cv_mae"],
            "feature_order":["age_decade","height_cm","weight_kg","enzyme_inducer","amiodarone",
                             "recorded_race_category","CYP2C9_category","VKORC1_rs9923231_category"],
            "preprocessing":{"training_medians":imputer.statistics_.tolist(),
                             "missing_indicator_indices":imputer.indicator_.features_.tolist(),
                             "means":scaler.mean_.tolist(),"scales":scaler.scale_.tolist(),
                             "category_values":[arr.tolist() for arr in prep.named_transformers_["categories"].categories_]},
            "coefficients":ridge.coef_.tolist(),"intercept":float(ridge.intercept_),
        }
    if (artifact["training_sha256"],artifact["alpha"]) != (protocol["training_sha256"],protocol["cv_alpha"]):
        raise ValueError("Existing preserved estimator differs from selection evidence.")
    cases = {r["patient_id"]:r for r in read_jsonl(ROOT/"data/splits/iwpc_val.jsonl")}
    checks = csv_rows(SOURCE/"IWPC_STRESS_CASES.csv")
    assert len(checks)==8
    differences = [abs(predict(artifact,cases[r["patient_id"]])-float(r["site_CV_ridge"])) for r in checks]
    if not all(math.isfinite(d) and d < 1e-8 for d in differences):
        raise ValueError("Recovered estimator failed to reproduce archived predictions.")
    artifact["verification"]={"archived_predictions_matched":len(differences),
                              "maximum_absolute_discrepancy_mg_week":max(differences)}
    if not target.exists():
        target.write_text(json.dumps(artifact,indent=2)+"\n",encoding="utf-8")
    print("IWPC estimator preserved and reproduced all eight archived predictions.")


if __name__=="__main__":
    main()
