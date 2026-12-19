"""Assemble PGxAgent research evidence through the completed development validation."""
from collections import Counter
import csv
import hashlib
import json
from pathlib import Path
import sqlite3

ROOT = Path(__file__).resolve().parents[1]
RESULT = ROOT / "result"
OUT = RESULT / "16_FINAL_REPORT"
PHASE10 = RESULT / "PHASE_10_GENERALIZATION"
AUDIT = RESULT / "11_GENERALIZATION_AUDIT"
LABELS = {"t4b_300": "T4b step 300", "t4c_200": "T4c step 200", "t4c_300": "T4c step 300"}


def csv_rows(path):
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def csv_out(path, rows):
    fields = list(dict.fromkeys(k for r in rows for k in r))
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def load_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def log_text(path):
    raw = path.read_bytes()
    return raw.decode("utf-16" if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig")


def sha(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def matched_baselines():
    from evaluation.metrics.imbalance_and_baselines import (
        _extract_diplotype_as_map, _predict_iwpc_formula, _predict_rule_cpic,
        build_rule_cpic_lookup_table, compute_imbalance_metrics, fit_majority_per_gene,
    )
    from evaluation.metrics.clinical_metrics import wilson_ci95

    def jsonl(path):
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]

    dev = ROOT / "training/data/t4d_v1/dev_template_shift_pairs.jsonl"
    manifest = load_json(PHASE10 / "evaluation_manifest.json")
    if sha(dev) != manifest["development_sha256"]:
        raise ValueError("Development source hash mismatch")
    rows = jsonl(dev)
    pgx = [r["reference"] for r in rows if r["source_split"] == "val"]
    iwpc = [r["reference"] for r in rows if r["source_split"] == "iwpc_val"]
    assert len(pgx) == 40 and len(iwpc) == 8
    train = jsonl(ROOT / "data/splits/train_v2.jsonl")
    majority, default = fit_majority_per_gene(train)
    cpic = build_rule_cpic_lookup_table()
    activities = _extract_diplotype_as_map()
    results = []

    def add(name, endpoint, cases, pred, interpretation):
        truth = [r["cpic_action"] for r in cases]
        counts = compute_imbalance_metrics(truth, pred)
        hits = sum(a == b for a, b in zip(truth, pred))
        lo, hi = wilson_ci95(hits, len(cases))
        false_alert = sum(a == "standard" and b in {"avoid", "alternative", "lower_dose", "higher_dose"}
                          for a, b in zip(truth, pred))
        results.append({"cohort": "phase10_development", "endpoint": endpoint, "baseline": name, "n": len(cases),
                        "correct": hits, "accuracy": hits / len(cases), "macro_f1": counts["macro_f1"],
                        "accuracy_wilson_low": lo, "accuracy_wilson_high": hi,
                        "dangerous_miss_k": counts["dangerous_miss_count"],
                        "dangerous_miss_n": counts["dangerous_miss_applicable"], "false_alert_k": false_alert,
                        "false_alert_n": counts["false_alert_applicable"],
                        "wrong_direction_k": counts["wrong_direction_count"],
                        "wrong_direction_n": counts["wrong_direction_applicable"], "interpretation": interpretation})

    for label, endpoint_cases in (("pgx_guideline_action", pgx), ("iwpc_observed_dose_bin", iwpc)):
        add("Always standard", label, endpoint_cases, ["standard"] * len(endpoint_cases),
            "Constant policy, independent of wording")
    add("Training majority per gene", "pgx_guideline_action", pgx,
        [majority.get(str(r["gene"]).split(",")[0].strip().upper(), default) for r in pgx],
        "Uses training labels and observed gene, independent of wording")
    add("CPIC rule lookup ceiling", "pgx_guideline_action", pgx,
        [_predict_rule_cpic(r, cpic, majority, default, diplotype_as_map=activities) for r in pgx],
        "Reference-assisted ceiling. Lookup can use the stored phenotype. Input parity with the LLM is not assumed.")
    complete = [r for r in iwpc if r.get("iwpc_algorithm_dose_mg_week") is not None]
    add("IWPC formula", "iwpc_observed_dose_bin", iwpc, [_predict_iwpc_formula(r) for r in iwpc],
        f"Observed dose categories with {len(complete)}/{len(iwpc)} available formula estimates. Missing estimates default to standard.")
    return results


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    progress = load_json(PHASE10 / "progress.json")
    assert progress["status"] == "full complete" and progress["completed_prompt_runs"] == 288
    manifest = load_json(PHASE10 / "evaluation_manifest.json")
    dbp = PHASE10 / "evaluation.sqlite3"
    with sqlite3.connect(f"{dbp.as_uri()}?mode=ro", uri=True) as db:
        assert db.execute("PRAGMA quick_check").fetchone() == ("ok",)
        counts = dict(db.execute("SELECT checkpoint, COUNT(*) FROM predictions GROUP BY checkpoint"))
        assert counts == dict.fromkeys(LABELS, 96)
        assert db.execute("SELECT COUNT(DISTINCT patient) FROM predictions").fetchone() == (48,)

    dataset = load_json(ROOT / "data/splits/split_manifest.json")["output_hashes"]
    assert all(sha(ROOT / "data/splits" / name) == checksum for name, checksum in dataset.items())
    checkpoints = csv_rows(RESULT / "FULL_PROJECT_AUDIT/checkpoint_inventory.csv")
    for row in checkpoints:
        assert sha(ROOT / row["checkpoint"] / "adapter_model.safetensors") == row["weights_sha256"]
    assert sha(ROOT / "data/processed/evidence_graph.pkl") == manifest["graph_sha256"]
    assert all(sha(ROOT / p) == v for p, v in manifest["implementation_sha256"].items())
    assert sha(ROOT / "shared/assessment.schema.json") == manifest["schema_sha256"]
    assert sha(RESULT / "PROJECT_IMPROVEMENT/runtime_cache/kg_embeddings_v2.npz") == manifest["embeddings_sha256"]
    assert sha(ROOT / "training/data/t4d_v1/dev_template_shift_pairs.jsonl") == manifest["development_sha256"]
    for identifier, adapter in (("t4b_300", "sft_t4b_seed42/step_300"), ("t4c_200", "sft_t4c_seed42/step_200"),
                                ("t4c_300", "sft_t4c_seed42/step_300")):
        assert sha(ROOT / "checkpoints" / adapter / "adapter_config.json") == manifest["adapter_config_sha256"][identifier]

    metrics = csv_rows(PHASE10 / "metrics_summary.csv")
    case_rows = csv_rows(PHASE10 / "case_level_metrics.csv")
    assert len(metrics) == 36 and len(case_rows) == 576
    strict_accuracy = Counter()
    schema = Counter()
    for row in case_rows:
        group = (row["checkpoint"], row["prompt"], row["mode"])
        strict_accuracy[group] += row["strict_accuracy"] == "True"
        schema[group] += row["schema_valid"] == "True"
    for row in metrics:
        if row["endpoint"] == "all_descriptive":
            key = (row["checkpoint"], row["prompt"], row["mode"])
            assert abs(strict_accuracy[key] / 48 - float(row["strict_accuracy"])) < 1e-12
            assert abs(schema[key] / 48 - float(row["schema_valid"])) < 1e-12
    ranking = csv_rows(PHASE10 / "checkpoint_safety_ranking.csv")
    assert ranking[0]["checkpoint"] == "t4b_300"

    testlog = RESULT / "PROJECT_IMPROVEMENT"
    test_evidence = [
        ("Python remediation suite", "Completed", 46, 0, "PROJECT_IMPROVEMENT/pytest_latest.log"),
        ("Phase 10 focused Python suite", "Completed", 7, 0, "PHASE_10_GENERALIZATION/focused_tests.log"),
        ("Synthetic backend and API integration", "Completed", 1, 0, "PROJECT_IMPROVEMENT/application_test_latest.log"),
        ("Synthetic Chrome browser integration", "Completed", 1, 0, "PROJECT_IMPROVEMENT/browser_e2e_verified.log"),
        ("Frontend production build", "Completed", "", "", "PROJECT_IMPROVEMENT/TEST_RESULTS.md"),
        ("Live CUDA adapter load", "Completed", "", "", "PROJECT_IMPROVEMENT/real_adapter_attestation.log"),
        ("Split hash recheck", "Completed", len(dataset), 0, "data/splits/split_manifest.json"),
        ("Adapter SHA-256 recheck", "Completed", len(checkpoints), 0, "FULL_PROJECT_AUDIT/checkpoint_inventory.csv"),
        ("Evaluation artifact integrity and score recheck", "Completed", "", "", "PHASE_10_GENERALIZATION/evaluation_manifest.json"),
        ("Final independent model validation", "Approval pending", "", "", "Approval after model and protocol freeze"),
        ("Post-cleanup tests", "Blocked", "", "", "Final validation and approved cleanup required"),
    ]
    assert "46 passed" in log_text(testlog / "pytest_latest.log")
    assert "7 passed" in log_text(PHASE10 / "focused_tests.log")
    for filename in ("application_test_latest.log", "browser_e2e_verified.log"):
        assert "# pass 1" in log_text(testlog / filename)
    validation = [dict(check=name, status=state, passed=p, failed=f, evidence=src) for name, state, p, f, src in test_evidence]
    csv_out(OUT / "FINAL_VALIDATION_RESULTS.csv", validation)
    baselines = matched_baselines()
    csv_out(OUT / "MATCHED_DEVELOPMENT_BASELINES.csv", baselines)

    comparison = [
        {"protocol": "Phase 10 strict development", "model": LABELS[r["checkpoint"]], "cohort_or_endpoint": r["endpoint"],
         "prompt": r["prompt"], "decoder": r["mode"], "n": r["patients"], "accuracy": r["strict_accuracy"],
         "macro_f1": r["macro_f1"], "dangerous_miss_rate": r["dangerous_miss"], "false_alert_rate": r["false_alert"],
         "wrong_direction_rate": r["wrong_direction"], "incorrect_abstention_rate": r["incorrect_abstention"],
         "schema_valid_fraction": r["schema_valid"], "phenotype_accuracy": r["phenotype_accuracy"],
         "evidence_correct_if_cited": r["evidence_correct_if_cited"], "hallucination_proxy": r["hallucination_proxy"],
         "mean_latency_seconds": r["mean_latency_seconds"], "source": "PHASE_10_GENERALIZATION/metrics_summary.csv"}
        for r in metrics
    ]
    for r in csv_rows(AUDIT / "checkpoint_comparison.csv"):
        comparison.append({"protocol": "Archived template cohorts with legacy fallback", "model": r["checkpoint"],
                           "cohort_or_endpoint": r["cohort"], "n": r["n"], "accuracy": r["action_accuracy"],
                           "macro_f1": r["macro_f1"], "legacy_dangerous_miss": f'{r["dangerous_miss_k"]}/{r["dangerous_miss_n"]}',
                           "legacy_false_alert": f'{r["false_alert_k"]}/{r["false_alert_n"]}',
                           "legacy_wrong_direction": f'{r["wrong_direction_k"]}/{r["wrong_direction_n"]}',
                           "legacy_json_failures": r["json_failures"], "source": r["metrics_source"]})
    for r in csv_rows(RESULT / "02_TRAINING_RESULTS/checkpoint_comparison.csv"):
        comparison.append({"protocol": r["protocol_epoch"], "model": r["checkpoint"],
                           "cohort_or_endpoint": "historical checkpoint selection", "accuracy": r["val_accuracy_or_action_acc"],
                           "macro_f1": r["macro_f1"], "legacy_dangerous_miss_rate": r["dangerous_miss_rate"],
                           "legacy_false_alert_rate": r["false_alert_rate"], "recorded_step": r["step"],
                           "source": "02_TRAINING_RESULTS/checkpoint_comparison.csv"})
    for r in csv_rows(RESULT / "07_ABLATION_RESULTS/ablation_results.csv"):
        comparison.append({"protocol": r["ablation_suite"], "model": r["model_config"],
                           "cohort_or_endpoint": "historical ablation", "n": r["n_cases"],
                           "drug_gene_accuracy": r["drug_gene_accuracy"], "macro_f1": r["macro_f1"],
                           "legacy_dangerous_miss_rate": r["dangerous_miss_rate"], "legacy_json_failure_rate": r["json_parse_failure_rate"],
                           "source": "07_ABLATION_RESULTS/ablation_results.csv"})
    csv_out(OUT / "FINAL_MODEL_COMPARISON.csv", comparison)

    sources = {
        "Dataset sources": "01_DATASET_RESULTS/dataset_inventory.csv",
        "Dataset statistics": "01_DATASET_RESULTS/dataset_statistics.csv",
        "Split distributions": "01_DATASET_RESULTS/patient_distribution.csv",
        "Graph statistics": "04_KNOWLEDGE_GRAPH_RESULTS/graph_statistics.csv",
        "Graph relationships": "04_KNOWLEDGE_GRAPH_RESULTS/relationship_distribution.csv",
        "Graph nodes": "04_KNOWLEDGE_GRAPH_RESULTS/node_distribution.csv",
        "Training history": "02_TRAINING_RESULTS/training_history.csv",
        "Checkpoint inventory": "FULL_PROJECT_AUDIT/checkpoint_inventory.csv",
        "Model comparison": "16_FINAL_REPORT/FINAL_MODEL_COMPARISON.csv",
        "Phase 10 accuracy": "PHASE_10_GENERALIZATION/metrics_summary.csv",
        "Phase 10 safety and CI": "PHASE_10_GENERALIZATION/rates_and_wilson_intervals.csv",
        "Paired changes": "PHASE_10_GENERALIZATION/paired_contrasts.csv",
        "Per action": "PHASE_10_GENERALIZATION/per_class_metrics.csv",
        "Per gene": "PHASE_10_GENERALIZATION/per_gene_phenotype.csv",
        "Confusion counts": "PHASE_10_GENERALIZATION/confusion_matrices.csv",
        "Tool usage": "PHASE_10_GENERALIZATION/tool_usage.csv",
        "Historical baselines": "09_BASELINE_COMPARISON/baseline_metrics.csv",
        "Matched baselines": "16_FINAL_REPORT/MATCHED_DEVELOPMENT_BASELINES.csv",
        "Historical ablations": "07_ABLATION_RESULTS/ablation_results.csv",
        "Decoder ablation": "PHASE_10_GENERALIZATION/archived_decoder_ablation.csv",
        "Validation evidence": "16_FINAL_REPORT/FINAL_VALIDATION_RESULTS.csv",
        "Engineering assessment": "PROJECT_IMPROVEMENT/updated_project_status.csv",
        "Artifact index": "16_FINAL_REPORT/RESEARCH_EVIDENCE_INDEX.csv",
    }
    excluded = {"16_FINAL_REPORT", "15_ALL_GRAPHS"}
    extensions = {".csv", ".json", ".jsonl", ".pdf", ".md", ".log", ".txt", ".docx", ".png", ".sqlite3"}
    paths = [
        p for p in RESULT.rglob("*")
        if p.is_file() and p.suffix.lower() in extensions and not excluded.intersection(p.relative_to(RESULT).parts)
        and not any(part.startswith(("pytest", "frontend_build")) or part in {"__pycache__", "node_modules"}
                    for part in p.relative_to(RESULT).parts)
    ]
    historical_roots = (ROOT / "PGxAgent_FINAL_DELIVERY", ROOT / "evaluation/reports", ROOT / "logs")
    for folder in historical_roots:
        paths.extend(p for p in folder.rglob("*") if p.is_file() and p.suffix.lower() in extensions)
    index = [{"project_relative_path": p.relative_to(ROOT).as_posix(), "format": p.suffix[1:],
              "bytes": p.stat().st_size,
              "scope": "Phase 10 development" if p.is_relative_to(PHASE10) else
              "Phase 11 readiness" if "PHASE_11_DATASET_REVIEW" in p.parts else "archived or supporting evidence"}
             for p in sorted(set(paths))]
    csv_out(OUT / "RESEARCH_EVIDENCE_INDEX.csv", index)
    workbook = {name: {"source": path, "rows": csv_rows(RESULT / path)} for name, path in sources.items()}
    (OUT / "workbook_sources.json").write_text(json.dumps(workbook, ensure_ascii=False), encoding="utf-8")
    manifest_out = {
        "scope": "completed development evaluation and technical verification",
        "phase10": progress, "verified_split_hashes": len(dataset), "verified_adapter_hashes": len(checkpoints),
        "canonical_sources": {path: sha(RESULT / path) for path in sources.values()},
        "source_artifact_index_rows": len(index), "historical_work_reused": True,
        "independent_model_evaluation_run": False, "cleanup_applied": False,
    }
    (OUT / "research_package_manifest.json").write_text(json.dumps(manifest_out, indent=2) + "\n", encoding="utf-8")
    print(f"Verified {len(dataset)} split hashes, {len(checkpoints)} adapter hashes and 288 committed predictions")
    print(f"Indexed {len(index)} existing evidence files and wrote {len(comparison)} model results")


if __name__ == "__main__":
    main()
