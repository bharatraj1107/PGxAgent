# PGxAgent Accuracy Graphs, Metrics & Reports

Verified evaluation artifacts (excluding large binary model weights).

## Quick Summary
- **CPIC Rule Engine:** `99.21%` (376/379) on `main_test_500`, `100.0%` (305/305) on `val`
- **Development Hybrid (`val`, N=387):** `92.51%` (358/387), Macro-F1 `0.8373`, False Alert Rate `0.00%`
- **Template-Shift Dev (`val_template_shift`, N=60):** `88.33%` (53/60) strict / `93.33%` (`avoid↔alternative` equivalence)
- **Frozen Hybrid Test (`main_test_500`, N=500):** `85.20%` (426/500), Macro-F1 `0.7991`
- **Warfarin (`iwpc_test`, site-separated):** IWPC formula-complete (N=1,024) `66.21%`, MAE `9.70 mg/wk`; `Ridge_sqrt_a50` (N=1,383) `64.21%`, MAE `10.04 mg/wk`; conformal `q90 = ±19.65 mg/wk`
- **Standalone LLM (`T4b Step 300`, Qwen2.5-3B-Instruct):** `72.0%` seen (`val_subset_100`), `70.79%` shifted (N=89), `39.39%` fallback (N=33, `100%` evidence & JSON compliance)

## Folder Contents
- `graphs/` — 7 high-resolution (300 DPI) accuracy & comparison charts
- `confusion_matrices/` — 3 confusion matrices (`main_test_500`, `val`, `val_template_shift`)
- `metrics/` — verified JSON & CSV metrics (`current_metrics.json`, `final_metrics.json`, `baseline_metrics.json`, `model_comparison.csv`, `classwise_metrics.csv`, `warfarin_model_comparison.csv`, `warfarin_best_model_report.json`)
- `reports/` — summary, safety, leakage audit, and viva defense markdown reports

## Key Graphs
![Current Accuracy Overview](graphs/01_current_accuracy_overview.png)
![Route Breakdown main_test_500](graphs/02_route_breakdown_main500.png)
![Warfarin Models and Conformal Intervals](graphs/03_warfarin_models_and_conformal.png)
![Safety and Generalization](graphs/04_safety_and_generalization.png)
