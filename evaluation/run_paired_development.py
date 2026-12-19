"""Paired development-only inference. The original 500-case test is never opened."""
from __future__ import annotations

import argparse
from collections import defaultdict
import hashlib
import json
import os
from pathlib import Path
import time

from agent.artifact_identity import ROOT, REFERENCE_ADAPTER, reference_identity, sha256
from agent.assessment_contract import ACTIONS
from agent.model import load_qwen_model
from agent.reasoning import PGxReasoningAgent
from agent.tools import GraphToolExecutor

DEV = ROOT / "training/data/t4d_v1/dev_template_shift_pairs.jsonl"
OUT = ROOT / "result/PROJECT_IMPROVEMENT"
CHECKPOINTS = {
    "t4b_300": REFERENCE_ADAPTER,
    "t4c_200": Path("checkpoints/sft_t4c_seed42/step_200"),
    "t4c_300": Path("checkpoints/sft_t4c_seed42/step_300"),
}


def records(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def select_panel(cases_per_action):
    manifest = json.loads(DEV.with_name("manifest.json").read_text(encoding="utf-8"))
    if sha256(DEV) != manifest["output_sha256"][DEV.name]:
        raise ValueError("Development panel SHA-256 mismatch")
    grouped = defaultdict(list)
    for case in records(DEV):
        if case["source_split"] not in {"val", "iwpc_val"}:
            raise ValueError("Non-development case in paired panel")
        grouped[case["reference"]["cpic_action"]].append(case)
    out = []
    for action in ACTIONS:
        ordered = sorted(grouped[action], key=lambda r: hashlib.sha256(
            ("42:" + r["patient_id"]).encode()).hexdigest())
        if len(ordered) < cases_per_action:
            raise ValueError("Insufficient development cases")
        out.extend(ordered[:cases_per_action])
    return out


def _enable_kv_cache(model):
    for cfg in (
        getattr(model, "config", None),
        getattr(model, "generation_config", None),
        getattr(getattr(getattr(model, "base_model", None), "model", None), "config", None),
        getattr(getattr(getattr(model, "base_model", None), "model", None), "generation_config", None),
    ):
        if cfg is not None and hasattr(cfg, "use_cache"):
            cfg.use_cache = True


def main():
    import torch

    parser = argparse.ArgumentParser()
    parser.add_argument("--cases-per-action", type=int, choices=range(1, 9), default=8)
    parser.add_argument("--limit-patients", type=int, default=0, help="Optional patient cap for smoke tests")
    parser.add_argument("--checkpoints", nargs="+", default=list(CHECKPOINTS.keys()), choices=list(CHECKPOINTS.keys()))
    parser.add_argument("--output-tag", default="", help="Optional output filename tag (e.g. abc_smoke)")
    args = parser.parse_args()
    if not torch.cuda.is_available():
        raise RuntimeError("Use the CUDA inference runtime for this experiment")
    paths = {name: ROOT / CHECKPOINTS[name] for name in args.checkpoints}
    reference_identity()
    hashes = {name: sha256(path / "adapter_model.safetensors") for name, path in paths.items()}
    manifest = {
        "development_sha256": sha256(DEV),
        "adapter_sha256": hashes,
        "batch_size": 1,
        "cases_per_action": args.cases_per_action,
        "limit_patients": args.limit_patients,
        "seed_sampling": 42,
        "protocol": "paired-greedy-180-280-rp1-v2-abc",
        "branches": {
            "A_unconstrained": "original prompt + tool calls + unconstrained rationale/JSON",
            "B_constrained_direct": "same tool transcript + original prompt + final-output schema constraints only",
            "C_rationale_constrained": "same tool transcript + model rationale prefix + constrained JSON output",
        },
    }
    OUT.mkdir(parents=True, exist_ok=True)
    stem = f"paired_development_{args.output_tag}" if args.output_tag else f"paired_development_abc_{args.cases_per_action}_per_action"
    location = OUT / f"{stem}.jsonl"
    metadata = location.with_suffix(".manifest.json")
    if metadata.exists() and json.loads(metadata.read_text(encoding="utf-8")) != manifest:
        raise ValueError("Existing run has incompatible provenance")
    metadata.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    done = {(r["checkpoint"], r["patient_id"], r["prompt"]) for r in records(location)} if location.exists() else set()
    panel = select_panel(args.cases_per_action)
    if args.limit_patients > 0:
        panel = panel[: args.limit_patients]
    total_planned = len(panel) * len(paths) * 2
    print(f"Running {len(panel)} paired patients ({total_planned} prompt runs, {len(done)} already done) across {list(paths)}", flush=True)
    first_name = next(iter(paths))
    model, tokenizer = load_qwen_model(adapter_path=paths[first_name])
    _enable_kv_cache(model)
    executor = GraphToolExecutor(use_cache=False)
    agent = PGxReasoningAgent(model, tokenizer, executor)
    with location.open("a", encoding="utf-8", buffering=1) as handle:
        for name, adapter in paths.items():
            selected = "default" if name == first_name else name
            if selected not in model.peft_config:
                model.load_adapter(str(adapter), adapter_name=selected, local_files_only=True, is_trainable=False)
            model.set_adapter(selected)
            model.eval()
            for case in panel:
                for label in ("canonical", "shifted"):
                    key = name, case["patient_id"], label
                    if key in done:
                        continue
                    start = time.perf_counter()
                    pred = agent.run(case["reference"], prompt_override=case[f"{label}_prompt"], compare_abc=True)
                    handle.write(json.dumps({
                        "checkpoint": name,
                        "patient_id": case["patient_id"],
                        "prompt": label,
                        "ref_action": case["reference"]["cpic_action"],
                        "source_split": case["source_split"],
                        "duration_sec": round(time.perf_counter() - start, 3),
                        **pred,
                    }, ensure_ascii=False) + "\n")
                    handle.flush()
                    os.fsync(handle.fileno())
                    print(name, case["patient_id"], label, round(time.perf_counter() - start, 2), flush=True)


if __name__ == "__main__":
    main()
