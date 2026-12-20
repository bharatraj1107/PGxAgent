# Clinical Safety Validation Report

- **Phenotype leakage:** Zero. `strip_leak_fields()` strips `metabolizer_phenotype`, `cpic_action`, `cpic_classification`, `drug_response`, `clinical_assessment`, and `evidence_supported_plan` before routing or model inference.
- **Patient ID leakage:** Zero across all 8 audited split pairs (`leak_audit_dev.json`).
- **Missing/partial genotype safety:** Fixed critical warfarin safety bug where `CYP2C9: '*1/?'` / `'missing_call'` routed to Ridge and returned `"standard"`. All missing-call cases now safely return `insufficient_data` (**36/36 on `val`**, **160/160 on `train_v2`**, **30/30 on `val_template_shift`**, **9/9 on `main_test_500`**).
- **Warfarin opposite-direction errors:**
  - `Published_IWPC_Formula_complete` (`iwpc_test`, N=1,024): **1/1,024 (0.10%)**
  - `Ridge_sqrt_a50` (`iwpc_test`, N=1,383): **2/1,383 (0.14%)** (down from 3/1,383 baseline)
- **Evidence correctness (LLM fallback N=33):** **33/33 (100.0%)**
- **Strict JSON compliance (LLM fallback N=33):** **33/33 (100.0%)**
- **Clinical review queue:** Preserved via `PENDING_CLINICAL_REVIEW` in `CPICRuleEngine` (`allow_pending_review=False`) and `review_block_reasons` in `backend/fastapi/main.py`.
- **Deployment disclaimer:** Research decision-support prototype only — NOT approved for clinical prescribing.
