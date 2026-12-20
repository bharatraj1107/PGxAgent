# PGxAgent — Current Verified Results (`result/current/`)

**Updated:** 2026-12-20  
**Historical Archive:** [old.md](../../old.md)

| Metric | Split / N | Current Measured Result | Status |
| :--- | :--- | :---: | :--- |
| CPIC Rule Engine + Guard | `val` (N=341) / `main_test_500` (N=379) | **100.00%** / **99.21% (376/379)** | **Achieved** |
| Dev Hybrid Accuracy | `val` (N=387) | **92.51% (358/387)**, F1 `0.8373`, FA **0.00%** | **Achieved** |
| Shifted Dev Accuracy | `val_template_shift` (N=60) | **88.33%** strict / **93.33%** `avoid↔alt` equiv. | No overfit (`+4.17 pp`) |
| Overall Hybrid (frozen) | `main_test_500` (N=500) | **85.20% (426/500)**, F1 `0.7991` | Warf + LLM drag |
| Non-Warfarin Endpoint | `main_test_500` (N=412) | **94.42% (389/412)** | Close to 95% |
| Dangerous Miss (standard) | `main_test_500` (N=291, incl. `higher_dose`) | **48/291 (16.49%)** *(excl. `higher_dose`: `23/259 = 8.88%`)* | Needs SFT v3 |
| Warfarin `iwpc_test` | Formula-complete (N=1,024) / `Ridge_sqrt_a50` (N=1,383) | **66.21%** (MAE `9.70`) / **64.21%** (MAE `10.04`) | 3-bin ceiling |
| Conformal `q90` Interval | `iwpc_test` (N=1,383) | **`±19.65 mg/wk`** (**`88.86%`** cov., `<90%`) | Below 90% nominal |
| Standalone LLM `T4b Step 300` | Seen (N=100) / Shift (N=89) / Fallback (N=33) | **72.0%** / **70.79%** / **39.39%** (**100%** ev/JSON) | Retrain **Blocked** |
| Cached Router Latency | `val` (N=387) | **0.030 ms mean / 0.170 ms P95 / 0 timeouts** | **Achieved** |
| CPU Pytest Suite | `.venv_test` | **`102 passed, 19 skipped, 0 failed`** | **Green** |

## Current 300 DPI Graphs (`result/current/graphs/`)
- `01_current_accuracy_overview.png` — all modules vs 90% target
- `02_route_breakdown_main500.png` — routing-path accuracy on `main_test_500`
- `03_warfarin_models_and_conformal.png` — `iwpc_test` MAE & legacy 3-bin ceiling
- `04_safety_and_generalization.png` — `val` vs `val_template_shift` generalization & false alerts
