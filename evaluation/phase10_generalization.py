"""Resumable 48-patient paired development evaluation with selective JSON repair."""
from __future__ import annotations

import argparse
from hashlib import sha256 as digest
import json
import os
from pathlib import Path
import sqlite3
import time

from agent.artifact_identity import sha256
from agent.assessment_contract import strict_decision
from agent.reasoning import PGxReasoningAgent, format_patient_prompt
from evaluation.metrics.clinical_metrics import parse_structured_output
from evaluation.run_paired_development import CHECKPOINTS, DEV, ROOT, _enable_kv_cache, records, select_panel
from graph.graph_tools import DEFAULT_EMB_PATH, DEFAULT_GRAPH_PATH

OUT = ROOT / "result/PHASE_10_GENERALIZATION"
PRIOR = ROOT / "result/PROJECT_IMPROVEMENT"
PROMPTS = ("canonical", "shifted")
ARCHIVES = {
    "paired_development_1_per_action": "paired-greedy-180-280-rp1-v1",
    "paired_development_abc_smoke": "paired-greedy-180-280-rp1-v2-abc",
    "paired_development_abc_8_per_action": "paired-greedy-180-280-rp1-v2-abc",
}
PLANNING_SECONDS = 58.0


def atomic_json(path, obj):
    pending = path.with_suffix(".tmp")
    with pending.open("w", encoding="utf-8") as handle:
        json.dump(obj, handle, indent=2, ensure_ascii=False)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    pending.replace(path)


def validated_panel():
    panel = select_panel(8)
    if len({case["patient_id"] for case in panel}) != 48:
        raise ValueError("Expected 48 distinct development patients")
    for case in panel:
        canonical = case["canonical_prompt"].splitlines()
        shifted = case["shifted_prompt"].splitlines()
        if case["canonical_prompt"] != format_patient_prompt(case["reference"]):
            raise ValueError(f"Canonical patient prompt drift: {case['patient_id']}")
        if sorted(canonical[:-1]) != sorted(line[2:] for line in shifted[1:-1]):
            raise ValueError(f"Clinical facts differ across prompt pair: {case['patient_id']}")
    return panel


def key_for(row):
    return row["checkpoint"], row["patient_id"], row["prompt"]


def repair_policy(original, candidate):
    """Preserve every valid answer and reject a repair that changes an explicit action."""
    if strict_decision(original)[0] is not None:
        return original, "valid_passthrough"
    if candidate is None:
        return original, "missing_repair"
    fixed, _ = strict_decision(candidate)
    if fixed is None:
        return original, "repair_failed_schema"
    original_object, _, _ = parse_structured_output(original)
    if original_object and original_object["action"] != fixed["action"]:
        return original, "repair_changed_explicit_action"
    return candidate, "accepted_repair"


def from_trace(row, provenance, repair):
    response, outcome = repair_policy(row["response"], repair["response"] if repair else None)
    extra = repair["additional_latency_sec"] if repair else 0
    baseline_seconds = row.get("baseline_latency_sec")
    if baseline_seconds is None:
        baseline_seconds = row["latency_sec"] - sum(
            row[k]["additional_latency_sec"]
            for k in ("config_b", "config_c", "constrained_response") if row.get(k)
        )
    return {
        "checkpoint": row["checkpoint"], "patient_id": row["patient_id"], "prompt": row["prompt"],
        "ref_action": row["ref_action"], "source_split": row["source_split"],
        "baseline_response": row["response"], "selective_response": response,
        "attempted_repair": repair, "repair_outcome": outcome,
        "baseline_seconds": round(baseline_seconds, 3), "repair_seconds": extra,
        "tool_calls": row["tool_calls"], "provenance": provenance,
    }


def historical_rows(panel, manifest):
    valid = {case["patient_id"]: case for case in panel}
    archived = {}
    for name, protocol in ARCHIVES.items():
        path = PRIOR / f"{name}.jsonl"
        old = json.loads(path.with_suffix(".manifest.json").read_text(encoding="utf-8"))
        if (old["protocol"] != protocol or old["batch_size"] != 1 or old["seed_sampling"] != 42
                or old["development_sha256"] != manifest["development_sha256"]
                or any(manifest["adapter_sha256"].get(k) != v for k, v in old["adapter_sha256"].items())):
            raise ValueError(f"Incompatible historical trace: {name}")
        for row in records(path):
            case = valid.get(row["patient_id"])
            if case is None or row["checkpoint"] not in old["adapter_sha256"]:
                continue
            if row["source_split"] != case["source_split"] or row["ref_action"] != case["reference"]["cpic_action"]:
                raise ValueError(f"Archived reference mismatch: {key_for(row)}")
            repair = row.get("config_c") if strict_decision(row["response"])[0] is None else None
            entry = from_trace(row, name, repair)
            if entry["repair_outcome"] != "missing_repair":
                archived[key_for(entry)] = entry
    return archived


def read_rows(db):
    return {
        (a, b, c): json.loads(payload)
        for a, b, c, payload in db.execute("SELECT checkpoint, patient, prompt, payload FROM predictions")
    }


def save_row(db, row):
    with db:
        db.execute("INSERT OR IGNORE INTO predictions VALUES (?, ?, ?, ?)", (*key_for(row), json.dumps(row)))


def set_progress(db, start, process_rows, status):
    rows = read_rows(db)
    completed = len(rows)
    pairs = sum((name, pid, "shifted") in rows for name, pid, prompt in rows if prompt == "canonical")
    done_patients = sum(all((name, pid, prompt) in rows for name in CHECKPOINTS for prompt in PROMPTS)
                        for pid in {key[1] for key in rows})
    hours = (time.perf_counter() - start) / 3600
    live = [r["baseline_seconds"] + r["repair_seconds"] for r in process_rows]
    seconds_per_prompt = sum(live) / len(live) if live else PLANNING_SECONDS
    eta = (288 - completed) * seconds_per_prompt / 3600
    obj = {"status": status, "completed_prompt_runs": completed, "total_prompt_runs": 288,
           "completed_checkpoint_patient_pairs": pairs, "total_checkpoint_patient_pairs": 144,
           "complete_patients_all_checkpoints": done_patients, "total_patients": 48,
           "archived_prompt_runs": sum(r["provenance"] != "phase10_cuda" for r in rows.values()),
           "inference_seconds_across_current_run_and_resumptions": round(sum(
               r["baseline_seconds"] + r["repair_seconds"] for r in rows.values()
               if r["provenance"] == "phase10_cuda"), 3),
           "session_elapsed_hours": round(hours, 3), "eta_hours": round(eta, 2)}
    atomic_json(OUT / "progress.json", obj)
    print(f"{status}: {completed}/288 prompts, {pairs}/144 checkpoint-patient pairs, "
          f"{done_patients}/48 complete across checkpoints | elapsed {hours:.2f}h | remaining ~{eta:.2f}h",
          flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("estimate", "smoke", "full"))
    args = parser.parse_args()
    begin = time.perf_counter()
    OUT.mkdir(parents=True, exist_ok=True)
    panel = validated_panel()
    paths = {name: ROOT / adapter for name, adapter in CHECKPOINTS.items()}
    manifest = {
        "protocol": "phase10-greedy-selective-rationale-preserving-v1",
        "batch_size": 1, "sampling": False, "seed": 42,
        "development_sha256": sha256(DEV),
        "adapter_sha256": {name: sha256(path / "adapter_model.safetensors") for name, path in paths.items()},
        "adapter_config_sha256": {name: sha256(path / "adapter_config.json") for name, path in paths.items()},
        "graph_sha256": sha256(DEFAULT_GRAPH_PATH), "embeddings_sha256": sha256(DEFAULT_EMB_PATH),
        "schema_sha256": sha256(ROOT / "shared/assessment.schema.json"),
        "implementation_sha256": {
            path: sha256(ROOT / path) for path in ("agent/reasoning.py", "agent/structured_generation.py",
                                                  "agent/model.py", "agent/tools.py", "graph/graph_tools.py",
                                                  "evaluation/phase10_generalization.py")
        },
    }
    metadata_path = OUT / "evaluation_manifest.json"
    if metadata_path.exists() and json.loads(metadata_path.read_text(encoding="utf-8")) != manifest:
        raise ValueError("Existing Phase 10 results use a different protocol or artifact")
    atomic_json(metadata_path, manifest)
    archive = historical_rows(panel, manifest)
    if args.stage == "estimate":
        fresh = 288 - len(archive)
        estimate = {"planned_prompt_runs": 288, "reusable_prompt_runs": len(archive),
                    "new_prompt_runs": fresh, "planning_seconds_per_prompt": PLANNING_SECONDS,
                    "estimated_gpu_hours": round(fresh * PLANNING_SECONDS / 3600, 2),
                    "planning_range_gpu_hours": [round(fresh * sec / 3600, 2) for sec in (45, 75)],
                    "basis": "Compatible archived baseline mean 53.7 seconds per prompt, plus allowance for JSON repair. Model loading overhead is separate."}
        atomic_json(OUT / "runtime_estimate.json", estimate)
        print(json.dumps(estimate, indent=2), flush=True)
        return

    import torch
    from agent.model import load_qwen_model
    from agent.tools import GraphToolExecutor

    if not (OUT / "runtime_estimate.json").is_file():
        raise RuntimeError("Run the runtime estimate before starting GPU work")
    if args.stage == "full" and not (OUT / "smoke_summary.json").is_file():
        raise RuntimeError("Complete the smoke test before running the full panel")
    if not torch.cuda.is_available():
        raise RuntimeError("CUDA runtime required")
    torch.manual_seed(42)
    torch.cuda.manual_seed_all(42)
    torch.backends.cudnn.benchmark = False
    process_rows = []
    with sqlite3.connect(OUT / "evaluation.sqlite3", timeout=45) as db:
        db.execute("PRAGMA synchronous=FULL")
        db.execute("CREATE TABLE IF NOT EXISTS predictions (checkpoint TEXT, patient TEXT, prompt TEXT, "
                   "payload TEXT NOT NULL, PRIMARY KEY (checkpoint, patient, prompt))")
        for row in archive.values():
            save_row(db, row)
        rows = read_rows(db)
        smoke_cases = [case for case in panel if any(
            (row := archive.get(("t4b_300", case["patient_id"], prompt))) and row["attempted_repair"]
            for prompt in PROMPTS
        )]
        smoke_cases.append(next(case for case in panel if (case["reference"]["cpic_action"] == "avoid" and
            all(("t4b_300", case["patient_id"], prompt) not in archive for prompt in PROMPTS))))
        target = {"t4b_300": smoke_cases} if args.stage == "smoke" else dict.fromkeys(CHECKPOINTS, panel)
        set_progress(db, begin, process_rows, f"{args.stage} started")
        model = None
        for name, cases in target.items():
            pending = [(case, prompt) for case in cases for prompt in PROMPTS
                       if (name, case["patient_id"], prompt) not in rows]
            if not pending:
                continue
            if model is None:
                model, tokenizer = load_qwen_model(adapter_path=paths[name])
                _enable_kv_cache(model)
                agent = PGxReasoningAgent(model, tokenizer, GraphToolExecutor(use_cache=False))
                loaded_name = name
            else:
                model.load_adapter(str(paths[name]), adapter_name=name, local_files_only=True, is_trainable=False)
            model.set_adapter("default" if name == loaded_name else name)
            model.eval()
            for case, prompt in pending:
                pred = agent.run(case["reference"], prompt_override=case[f"{prompt}_prompt"], repair_invalid_final=True)
                pred.update(checkpoint=name, patient_id=case["patient_id"], prompt=prompt,
                            source_split=case["source_split"], ref_action=case["reference"]["cpic_action"])
                row = from_trace(pred, "phase10_cuda", pred.get("constrained_response"))
                save_row(db, row)
                process_rows.append(row)
                set_progress(db, begin, process_rows, f"{name} {case['patient_id']} {prompt} saved")
        rows = read_rows(db)
        if args.stage == "smoke":
            tested = [rows["t4b_300", case["patient_id"], prompt] for case in smoke_cases for prompt in PROMPTS]
            if (len(tested) < 6 or sum(r["attempted_repair"] is not None for r in tested) < 2
                    or sum(r["provenance"] == "phase10_cuda" for r in tested) < 2
                    or any(strict_decision(r["baseline_response"])[0] is not None and
                           r["baseline_response"] != r["selective_response"] for r in tested)):
                raise RuntimeError("Smoke protocol coverage or passthrough integrity failed")
            atomic_json(OUT / "smoke_summary.json", {
                "status": "passed", "patients": len(smoke_cases), "prompt_runs": len(tested),
                "fresh_prompt_runs": sum(r["provenance"] == "phase10_cuda" for r in tested),
                "rows": [{k: r[k] for k in ("patient_id", "prompt", "provenance", "repair_outcome",
                                            "baseline_seconds", "repair_seconds")} for r in tested],
            })
        elif len(rows) != 288:
            raise RuntimeError("Full-panel run ended with missing results")
        set_progress(db, begin, process_rows, f"{args.stage} complete")


if __name__ == "__main__":
    main()
