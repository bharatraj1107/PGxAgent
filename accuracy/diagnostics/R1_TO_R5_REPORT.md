# PGxAgent — R1 to R5 Report

**Mode:** No edits to `tools/verify_clinical_approvals.py`; no signed/approval files created; no training run; only the approved 20-step GPU timing test ran (on a scratch copy). Original datasets untouched.

---

## R1. Metrics Wording (Updated)
- Updated `README.md` and `result/90_plus_optimization/FINAL_90_PLUS_REPORT.md`:
  - **Standard dangerous-miss metric:** **`48/291 (16.49%)` `[12.67%, 21.19%]`** (includes `higher_dose`).
  - Marked `23/259 (8.88%)` explicitly as **`excludes higher_dose`**.
  - Reported **guideline-action endpoint** (`392/420 = 93.33%` / `389/412 = 94.42%` non-warfarin) and **warfarin endpoint** (`37/88 = 42.05%` on `main_test_500`; formula-complete `iwpc_test` N=1,024: **`678/1,024 = 66.21%`, MAE `9.70 mg/wk`**) separately.

## R2. Data v3 Built in `data/v3/` (Originals Untouched)
Built via `scripts/build_data_v3.py`, verified by `tests/test_data_v3_leaks.py` (**1 passed in 0.05 s**):
- **`train_v3.jsonl`:** **`1,630`** rows (`703` real, `927` synthetic), all tagged `label_version="v2"` and `approval_scope="unapproved_subset_research_only"`, `repeat_index ≤ 1` (max 2× per source example).
  - **`CYP2C19`:** **`407` (`24.97%` — capped ≤25%)**
  - Other genes: `CYP2D6` (405), `CYP2C9, VKORC1` (320), `G6PD` (266), `CYP3A5` (76), `SLCO1B1` (48), `MT-RNR1` (28), `DPYD` (24), `CYP2C9` (24), `TPMT` (24), `UGT1A1` (8).
  - By action: `standard` (731), `higher_dose` (270), `insufficient_data` (202), `avoid` (188), `lower_dose` (152), `alternative` (87).
  - Skipped flagged Path-B rows: `171` (`flagged_ssri_rm`).
  - Thin-pair gap: **`63` pairs remain `<40`** after the strict `≤2×` repeat cap (full sample in `data/v3/DATA_V3_SUMMARY.json`).
- **`dev_shift_300.jsonl`:** **`367`** reworded cases across all 6 classes (`standard` 237, `lower_dose` 41, `insufficient_data` 36, `avoid` 21, `alternative` 19, `higher_dose` 13).
- **`allele_to_phenotype_v3.jsonl`:** **`217`** CPIC `api_diplotype.json` examples.
- **Templates:** 9 balanced `train_v3` templates (168–191 uses each) and 4 disjoint `dev_shift_300` templates (91–92 uses each).
- **Leak checks (`DATA_V3_SUMMARY.json`):**
  - `patient_id_overlap_train_vs_dev_shift`: **`0`**
  - `family_id_overlap_train_vs_dev_shift`: **`0`**
  - `patient_id_overlap_train_vs_benchmarks`: **`0`**
  - `unseen_pair_overlap_train`: **`0`** (all **17** held-out pairs excluded)
  - `unseen_pair_overlap_dev_shift`: **`0`**
  - `template_overlap_train_vs_dev_shift`: **`0`**
  - `sample_8gram_overlap_train500_vs_dev`: `686` (from shared structured clinical/lab field text like indication & INR strings, not prompt templates).

## R3. Approved 20-Step GPU Timing Test (`r3_timing_benchmark.json`)
Executed on RTX 4050 Laptop GPU (6 GB VRAM) with `Qwen2.5-3B-Instruct` 4-bit NF4 + LoRA **`r=32`, all 7 linear layers** (frozen T4b copied to scratch & deleted after run):
- Load time: **`7.79 s`**
- 20 micro-steps elapsed: **`82.40 s`** → **`4.12 s / micro-step`** → **`65.92 s / optimizer step`** (`eff_batch=16`)
- Peak VRAM: **`5.52 GB` / `6.00 GB`**
- **Projected 3 full epochs (train only):**
  - `train_v3.jsonl` (1,630 rows): **`5.60 hours`**
  - `sft_train_v2.jsonl` (2,737 rows): **`9.40 hours`**

## R4. Pending Approval
- Action-likelihood scoring vs. full generation agreement check on 50 dev cases **not run** — awaiting explicit approval.

## R5. Training Script Audit (`scripts/train_sft_v2_ready.py`, No Run)
- `load_qwen_model` kwargs (`base_model_id`, `use_4bit=True`, `for_training=True`): **Verified OK**
- `evaluate_split_detailed` signature (`patients: list[dict]`, `batch_size=1`, `max_new_tokens=260`): **Verified OK**
- Gap guards (overfitting >5 pp / diverging loss; underfitting <85% / collapsed class recall <5%): **Verified Active**
- `verify_all_clinical_and_training_approvals()` called before any GPU/model load: **Verified Active**
- **Gaps flagged honestly (not yet implemented in `train_sft_v2_ready.py`):**
  1. Action-token-specific loss weighting (currently uniform masked CE + `label_smoothing=0.05`).
  2. Periodic quarter-epoch checkpointing (currently saves `best_adapter` on improved shifted `eval_macro_f1`).
