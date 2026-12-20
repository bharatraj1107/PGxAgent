# Data Leakage Audit

Audited via `scripts/audit_and_rca_90plus.py` and saved to `result/90_plus_optimization/leak_audit_dev.json`:

| Split Pair | Patient ID Overlap | Status |
| :--- | :---: | :--- |
| `train_v2.jsonl` vs `val.jsonl` | 0 | PASS |
| `train_v2.jsonl` vs `main_test_500.jsonl` | 0 | PASS |
| `val.jsonl` vs `main_test_500.jsonl` | 0 | PASS |
| `iwpc_train.jsonl` vs `iwpc_val.jsonl` | 0 | PASS |
| `iwpc_train.jsonl` vs `iwpc_test.jsonl` | 0 | PASS |
| `iwpc_val.jsonl` vs `iwpc_test.jsonl` | 0 | PASS |
| `val_subset_100.jsonl` vs `train_v2.jsonl` | 0 | PASS |
| `val_template_shift.jsonl` vs `train_v2.jsonl` | 0 | PASS |

- **Warfarin feature hygiene:** Strictly excluded `observed_inr`, `therapeutic_dose_mg_week`, `clinical_site`, and `iwpc_algorithm_dose_mg_week` from model features.
- **Frozen test protection:** `main_test_500.jsonl` and `iwpc_test.jsonl` were NOT used for hyperparameter tuning, feature selection, or rule authoring.
