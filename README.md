# PGxAgent — Pharmacogenomics AI Clinical Decision Support System

**Updated:** 2026-12-19  
**Primary Model:** `T4b SFT v1 Step 300` (`Qwen2.5-3B-Instruct`, 4-bit NF4 + LoRA)  
**Manifest (Locked):** `result/16_FINAL_REPORT/FINAL_MODEL_FREEZE_MANIFEST_v2.json` (**45/45** pinned artifacts match; **8** app-layer files locked)  
**GPU Parity (X8):** **0 diffs** across 7 greedy cases (including `warfarin_critical` and `Plavix` synonym)

> **Research Prototype Disclaimer:** For research and educational use only — NOT for clinical prescribing. Safety rule thresholds in `backend/fastapi/safety_config.json` are marked `"needs clinical review"`.

---

## Updated Results, Graphs & Report

- **Final Report:** [PGxAgent_FINAL_UPDATED_REPORT.md](result/FINAL_UPDATED_REPORT/PGxAgent_FINAL_UPDATED_REPORT.md)
- **Summary CSV:** [UPDATED_METRICS_SUMMARY.csv](result/FINAL_UPDATED_REPORT/UPDATED_METRICS_SUMMARY.csv)
- **CSV-Generated Technical Summary:** [PROJECT_SUMMARY_FROM_CSVS.md](docs/PROJECT_SUMMARY_FROM_CSVS.md)
- **Python Environments:** [ENVIRONMENT_ACTUAL.txt](docs/ENVIRONMENT_ACTUAL.txt)
- **Graphs:** `result/FINAL_UPDATED_REPORT/graphs/`
  - `01_model_accuracy_comparison.png`
  - `02_safety_dangerous_miss_wilson_ci.png`
  - `03_per_class_t4b_metrics.png`
  - `04_per_gene_phenotype_accuracy.png`
  - `05_phase10_wording_robustness.png`
  - `06_dataset_real_vs_synthetic.png`

---

## Headline Metrics (`T4b SFT v1 Step 300` & Hybrid Router)

| Metric | Cohort | Result |
|---|---|---:|
| Action Accuracy (standalone LLM) | `val_subset_100` (seen template, N=100) | **72.0%** (Macro-F1: `0.5930`) |
| Action Accuracy (standalone LLM) | `pooled_shift` (reworded dev, N=89) | **70.79%** (63/89, Macro-F1: `0.5118`) |
| Dangerous Misses (standard: includes `higher_dose`) | `main_test_500` (hybrid, N=500) | **48/291 (16.49%)** `[12.67%, 21.19%]` *(excludes `higher_dose`: `23/259 = 8.88%`)* |
| Dangerous Misses (standalone LLM) | `val_subset_100` / `pooled_shift` | **0/34 (0.0%)** `[0.0%, 10.2%]` / **3/79 (3.80%)** `[1.30%, 10.58%]` |
| Guideline-Action Endpoint (hybrid, separated) | `main_test_500` (N=420 structured / N=412 non-warfarin) | **392/420 (93.33%)** / **389/412 (94.42%)** |
| Warfarin Endpoint (hybrid, separated) | `main_test_500` (N=88) / `iwpc_test` formula-complete (N=1,024) | **37/88 (42.05%)** / **678/1,024 (66.21%, MAE 9.70 mg/wk)** |
| `evidence_correctness` | `val_subset_100` / `val_template_shift` | **99.00%** / **96.67%** |
| `evidence_relevance` | `val_template_shift` (59 parsed) | **57/59 (96.61%)** |
| Higher-Dose Failures | `val_subset_100` / Phase 10 IWPC / Live | **0/5** / **0/8** / **0/5** |

---

## Architecture & Startup

- **Frontend (`frontend/`, port `5173`):** React 18 + Vite 5 (`AuditFixedApp.jsx`, re-exported by `App.jsx`)
- **Express API (`backend/express/`, port `4000`):** `server.js` → `hardened_app.js` + `app.js` (gzip compression, stripped list payload, per-`(IP, email)` + per-IP auth limiter, clinician override logging)
- **FastAPI AI Service (`backend/fastapi/`, port `8001`):** `main.py` + `safety_config.json` + `scope.json` (gene/drug whitelist, synonyms, post-model INR/bleeding/dose-increase safety rules)
- **Database:** MongoDB (`127.0.0.1:27017`)

Configure `MONGO_URI`, `JWT_SECRET` (≥32 bytes), and a distinct `PGX_SERVICE_TOKEN` (≥32 bytes) in your environment, then start all services on loopback:

```powershell
.\start_services.ps1
```

## Verification Tests

- **Python suites (`.venv_test`):** `43/43` passed (`test_metrics_t1`, `test_datasets_t2`, `test_structured_t3`, `test_pipeline`, `test_no_phenotype_leak`, `test_p0_p1_fixes`)
- **Frontend unit tests:** `node --test frontend/tests/adrRelevance.test.mjs` (`2/2` passed)
- **Express tests:** `node --test backend/express/warfarin_compression.test.js` (`1/1` passed)
- **Frontend build:** `cd frontend && npm run build` (passed)
