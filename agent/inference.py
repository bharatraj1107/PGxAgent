"""High-level inference CLI and FastAPI-ready runner for PGxAgent."""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(r"E:\final_year")
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent.model import BASE_MODEL_ID, load_qwen_model
from agent.reasoning import PGxReasoningAgent
from agent.tools import GraphToolExecutor
from evaluation.metrics.clinical_metrics import check_assessment_gene_keys, parse_structured_output
from evaluation.phase10_generalization import repair_policy
from evaluation.run_paired_development import _enable_kv_cache


class PGxAgentRunner:
    def __init__(
        self,
        adapter_path: str | Path | None = None,
        use_kg: bool = True,
        allowed_tools: set[str] | None = None,
        executor: GraphToolExecutor | None = None,
    ) -> None:
        self.executor = executor if executor is not None else GraphToolExecutor()
        self.model, self.tokenizer = load_qwen_model(
            base_model_id=BASE_MODEL_ID,
            adapter_path=adapter_path,
            use_4bit=True,
            for_training=False,
        )
        _enable_kv_cache(self.model)
        self.agent = PGxReasoningAgent(
            model=self.model,
            tokenizer=self.tokenizer,
            tool_executor=self.executor,
            use_kg=use_kg,
            allowed_tools=allowed_tools,
        )

    def assess_patient(self, patient: dict[str, Any]) -> dict[str, Any]:
        result = self.agent.run(patient, repair_invalid_final=True)
        repair = result.get("constrained_response")
        response, outcome = repair_policy(result["response"], repair["response"] if repair else None)
        result["repair_outcome"] = outcome
        if repair:
            result["tokens_total"] += repair["tokens_total"]
        if outcome == "accepted_repair":
            parsed, valid, method = parse_structured_output(response)
            gene_key_ok, mismatches = check_assessment_gene_keys(patient, parsed)
            result.update(response=response, parsed_json=parsed, json_valid=valid, parse_method=method,
                          gene_key_ok=gene_key_ok, gene_key_mismatches=mismatches,
                          gene_key_mismatch=not gene_key_ok)
        return result


if __name__ == "__main__":
    sample_path = ROOT / "data" / "splits" / "hard_test.jsonl"
    if sample_path.exists():
        sample = json.loads(open(sample_path, encoding="utf-8").readline())
    else:
        sample = {
            "patient_id": "DEMO_001",
            "age": 62,
            "sex": "Male",
            "symptoms": "Recent PCI with stent placement; chest tightness",
            "lab_results": {"eGFR": 72, "ALT": 24},
            "genotype": {"CYP2C19": "*1/*2"},
            "gene": "CYP2C19",
            "star_allele": "CYP2C19 *1/*2",
            "current_medications": ["clopidogrel", "aspirin"],
        }
    from agent.artifact_identity import REFERENCE_ADAPTER, reference_identity

    reference_identity()
    runner = PGxAgentRunner(adapter_path=ROOT / REFERENCE_ADAPTER)
    print(json.dumps(runner.assess_patient(sample), indent=2))
