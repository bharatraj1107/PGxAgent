# Reproducibility Report

- **OS:** Windows (`e:\final_year`)
- **CPU Test Env:** `e:\final_year\.venv_test\Scripts\python.exe` (Python 3.11.9, pytest 9.1.1)
- **GPU Eval Env:** `e:\final_year.venv_eval\Scripts\python.exe` (Python 3.11.9, PyTorch 2.5.1+cu121, RTX 4050 Laptop GPU 6 GB VRAM)
- **Preserved Checkpoints:**
  - `checkpoints/sft_t4b_seed42/step_300` (unchanged, SHA-256 recorded in `checkpoint_manifest.json`)
  - `result/PHASE_12_T4D/IWPC_RIDGE_RESEARCH_MODEL.json` (unchanged)
- **Scripts Added:**
  - `scripts/audit_and_rca_90plus.py`
  - `scripts/optimize_warfarin_models.py`
  - `scripts/train_sft_v2_ready.py`
  - `scripts/run_final_validation_and_report.py`
- **Unit Test Verification:** `tests/test_hybrid_router.py` — **10/10 passed**.
- **Backups:** All modified/critical source files backed up in `result/90_plus_optimization/backups/` with SHA-256 hashes recorded in `baseline_metrics.json`.
