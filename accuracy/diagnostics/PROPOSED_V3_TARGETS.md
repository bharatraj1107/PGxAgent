# PROPOSED_V3_TARGETS (Locked Pre-Training Specification)

**Status:** PROPOSED — do NOT modify after hashing.  
**Scope:** Standalone LLM (`Qwen2.5-3B-Instruct` or 7B QLoRA comparator) evaluated with **strict 6-class labels** (`standard`, `lower_dose`, `higher_dose`, `avoid`, `alternative`, `insufficient_data`). No `avoid↔alternative` collapsing in primary metrics.

| Metric | Primary Evaluation Set | Target | Stop / Gate Rule |
| :--- | :--- | :---: | :--- |
| Strict 6-class accuracy | `dev_shift_300` (N≥300, template-disjoint) | **≥90.0%** | Early stop on `dev_shift_300` Macro-F1 |
| Seen-template accuracy | `val_subset_100` (N=100) | **≥90.0%** | `seen − shifted` gap must be **≤5.0 pp** |
| Macro-F1 | `dev_shift_300` | **≥0.90** | Primary checkpoint selection metric |
| `higher_dose` recall | `dev_shift_300` | **≥0.80** (stretch ≥0.90) | Zero collapse (`recall ≥ 0.05` hard guard) |
| Dangerous miss rate | `dev_shift_300` (`{lower_dose, higher_dose, avoid, alternative} → standard`) | **≤2.0%** | Report both with & without `higher_dose` |
| False alert rate | `dev_shift_300` (`standard → high-risk`) | **≤1.0%** | Hard clinical safety bound |
| Evidence correctness | `dev_shift_300` | **100.0%** | Graph-grounded citations only |
| Strict JSON compliance | `dev_shift_300` | **100.0%** | Schema-enforced decoding |
| Warfarin (reported separately) | `iwpc_val` / locked `iwpc_test` | Continuous MAE **<9.7 mg/wk** | Keep legacy 3-bin + report within-20%, under/over rates, conformal width vs bin width |
| Per-epoch stop rule | After every full epoch | — | Stop if `dev_shift_300` Macro-F1 fails to improve for **2 consecutive epochs** or overfitting guard triggers |
