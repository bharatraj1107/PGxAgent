# Independent Evaluation Report

- **Historical benchmark (`main_test_500`, N=500):** Reported separately from development metrics. Hybrid router with frozen `T4b Step 300` fallback outputs achieved **85.20% (426/500)**, Macro-F1 **0.7991**, CPIC rule engine + missing-call guard **99.21% (376/379)**, and non-warfarin (`target_drug != "warfarin"`) **94.42% (389/412)**.
- **Clinical-site-separated warfarin test (`iwpc_test`, N=1,383):**
  - `Published_IWPC_Formula_complete` (N=1,024): MAE **9.700 mg/wk**, RMSE **13.722**, R² **0.3926**, legacy 3-bin **66.21% (678/1,024)**, opposite-direction errors **1**.
  - `Ridge_sqrt_a50` (N=1,383): MAE **10.040 mg/wk**, RMSE **14.069**, R² **0.3068**, legacy 3-bin **64.21% (888/1,383)**, opposite-direction errors **2**.
  - `SLSQP_Ensemble_sqrt` (N=1,383): MAE **10.044 mg/wk**, RMSE **14.031**, R² **0.3105**, legacy 3-bin **63.56% (879/1,383)**, conformal `q90 = ±19.65 mg/wk` (**88.86%** empirical coverage).
- **Note:** A genuinely new, post-freeze, clinician-adjudicated independent cohort is still required prior to any clinical claim.
