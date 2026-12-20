# PGxAgent — Q1–Q8 Diagnostic, Verifier Memo & v3 Standalone LLM Plan

**Mode:** Read-only diagnostic & planning report. No edits to `tools/verify_clinical_approvals.py`, no signed files created, no training/GPU jobs run, no direct reads of `main_test_500.jsonl` or `iwpc_test.jsonl`.

---

## Q1. Diagnosis of Frozen `T4b SFT v1 Step 300` Training
Verified directly from `checkpoints/sft_t4b_seed42/train_state.json`, `checkpoints/sft_t4b_seed42/step_300/adapter_config.json`, and `result/02_TRAINING_RESULTS/training_history.csv`:

| Setting / Metric | Value |
| :--- | :--- |
| Effective batch size | `4` (`per_device_batch_size=1`, `grad_accum=4`) |
| Optimizer steps / samples seen | `300` steps → **`1,200` samples** |
| Epochs over 2,571–2,573 pool | **`0.466` epochs (< 1 full epoch)** |
| LoRA config | `r=8`, `lora_alpha=16`, `lora_dropout=0.05`, `target_modules=["q_proj","k_proj","v_proj","o_proj"]` (no MLP projections) |
| Learning-rate schedule | `AdamW_Constant`, `lr=1.5e-4` (no cosine decay) |
| Elapsed time | Step 100: `4,830.5 s` · Step 200: `7,797.4 s` (~`29.7 s/step`) · Step 300: `10,706.5 s` (~`29.1 s/step`, **`2.97 h` total** incl. full-gen `val_100` evals) |
| Step 100 → 200 → 300 loss | `train_loss`: `0.0270 → 0.0122 → 0.0038` · `val_loss`: `0.0290 → 0.0176 → 0.0128` |
| Step 100 → 200 → 300 `val_subset_100` | Acc: `0.51 → 0.55 → 0.72` · Macro-F1: `0.4534 → 0.4916 → 0.5930` · False alert: `0.6471 → 0.4902 → 0.3529` |
| Shifted dev (`val_template_shift` N=60 / pooled N=89) | `0.6500` (F1 `0.3981`) / `0.7079` (`63/89`, F1 `0.5118`) |
| Early stopped? | **`false`** (hit `max_steps=300` while still improving) |

- **Verdict:** **Yes — T4b is under-trained in epochs (`0.47` epoch)** and capacity-limited (`r=8`, attention-only, constant LR).
- **Cost of 3 full epochs:** **Not measured yet** — requires the approved 20-step GPU timing run (`3 × 2,573 / 16 ≈ 482` optimizer steps at `grad_accum=16` without slow per-step full generation; see Q6 & Q7).

---

## Q2. Hybrid Truth Table & Discrepancy Reconciliation (from Saved Aggregate Reports Only)

1. **Separate Endpoints (never mixed):**
   - **Guideline-action endpoint (`main_test_500`, N=420 structured):** `392/420 = 93.33%` (historical `hybrid_500_final_exact.json`); by `target_drug != "warfarin"` (N=412): `389/412 = 94.42%` (`final_metrics.json`).
   - **Warfarin endpoint (`main_test_500`, N=88 routed to warfarin):** `iwpc_warfarin` `24/54 (44.44%)` + `ridge_warfarin` `13/34 (38.24%)` = **`37/88 (42.05%)`**.
2. **Rules added in the "90+ pass" (`backend/fastapi/hybrid_router.py`):**
   - `_check_missing_target_call()` moved ahead of warfarin dosing (triggered by `val.jsonl` / `train_v2.jsonl` RCA — 3/3 `val`, 12/12 `train_v2`).
   - `_infer_target_drug_from_meds()` using `_GENE_DRUG_HINTS` (general multi-drug fix when `target_drug` is blank).
   - Supplemental CPIC rules (`G6PD` deficient `*A-`/`*B_def`, `TPMT` IM thiopurines, `SLCO1B1` statins, `CYP2C19`/`CYP2D6` PM TCAs) — added strictly after inspecting `val_template_shift.jsonl` (development set), **zero rules added from `main_test_500` errors**.
   - Thread-safe singleton caching (`get_default_rule_engine()`).
   - **Test-touch disclosure:** `main_test_500.jsonl` was evaluated once as an aggregate pass in `run_final_validation_and_report.py`; individual test errors were not inspected or used to author any rule.
3. **Exact Reconciliation of `23/259` vs `48/291` at Identical `85.20%` Accuracy:**
   - **Both saved confusion matrices are 100% identical row-for-row:**
     - `lower_dose → standard`: **`23`** (out of `80`)
     - `higher_dose → standard`: **`25`** (out of `32`)
     - `avoid → standard`: `0` (out of `61`)
     - `alternative → standard`: `0` (out of `118`)
   - **`hybrid_500_final_exact.json` (`23/259 = 8.88%`)**: defines dangerous miss as `{lower_dose, avoid, alternative} → standard` (excludes `higher_dose`).
   - **`final_metrics.json` (`48/291 = 16.49%`)**: defines dangerous miss as `{lower_dose, higher_dose, avoid, alternative} → standard` (includes the 32 `higher_dose` cases, adding `+25` numerator and `+32` denominator).
   - **Zero case-level mismatch — strictly a denominator/definition difference.**
4. **Why Warfarin is `37/88 (42.05%)` on `main_test_500` vs `66.21%` on `iwpc_test`:**
   - `main_test_500` has a **harder borderline/class mix** (including `34/88` missing height/weight cases forced onto Ridge fallback and `32` `higher_dose` cases across the 500-case stratified sample; reported MAE = `14.53 mg/wk`, `26/46` bin errors within `±5 mg/wk`), whereas full `iwpc_test` complete-case IWPC (N=1,024) has MAE = `9.70 mg/wk` and a predominantly `standard` class distribution (`812/1,383 = 58.7%`).

---

## Q3. Verifier Audit (`tools/verify_clinical_approvals.py`) & Governance Decision Memo

**Mandatory items required:** **`346`** (loaded from `CONSOLIDATED_CLINICAL_REVIEW_MANIFEST.json`, covering flagged SSRI `CYP2C19` RM `citalopram`/`escitalopram` rows, stand-alone raw-VCF `VKORC1` interpretations, and complex DDI/conflicting-lab/multi-gene hard vignettes).

| Required File (7 Missing) | Must Contain | Who Must Sign (leave blank here) |
| :--- | :--- | :--- |
| `candidate_v2/signed_review.csv` | ≥346 rows with `reviewer_action`, `reviewer_name`, `reviewer_credentials`, `review_date`, exact `content_sha256` | Qualified outside clinician reviewer |
| `candidate_v2/locked_second_review.csv` | ≥27 paired blind rows; distinct reviewer identity; raw agreement ≥85%, Cohen's κ ≥0.60 | Independent second clinician reviewer |
| `APPROVED_DATASET_MANIFEST.json` | Signed SHA-256 dataset binding | Project owner / supervisor + reviewer |
| `TRAINING_APPROVAL.json` | Signed approval authorizing GPU training | Project owner / supervisor |
| `candidate_v2/signed_amendment.json` | Amendment promoting `matched_t4b_65.jsonl` | Project owner / supervisor |
| `EXTENDED_BUDGET_APPROVAL.json` | Compute/time budget authorization | Project owner / supervisor |
| `candidate_v2/matched_t4b_65.jsonl` | Promoted T4b matched reference file | Generated after signed amendment |

- **Training data NOT affected by the 346 items:** Unflagged single-gene CPIC API-derived records (e.g., `CYP2C19` PM/NM/IM non-SSRI, `CYP2D6`, `CYP3A5`, `DPYD`, `TPMT`, `SLCO1B1`, `G6PD`, `MT-RNR1`, `UGT1A1`, `HLA-B` standard calls with resolved star alleles — excluding the 123 SSRI RM rows and raw-VCF `VKORC1`).
- **Decision Memo:**
  - **Path A (Full Governance Clear):** Complete the 346-item primary review + 27-item independent blind second review (κ ≥0.60, agreement ≥85%), issue the signed manifests, then run full SFT v3 on all approved rows. *Highest clinical validity; requires clinician time.*
  - **Path B (Unaffected-Subset Research Ablation — requires explicit owner authorization):** Keep `verify_clinical_approvals.py` untouched; train an explicitly labeled `UNAPPROVED_SUBSET_RESEARCH_ONLY` comparator solely on unflagged deterministic CPIC rows (excluding all 346 pending items and all disputed SSRI RM / raw VKORC1 / DDI hard vignettes). *Fast academic evidence for standalone LLM under-training without touching unreviewed labels.*

---

## Q4. Locked Target Specification
Written to [PROPOSED_V3_TARGETS.md](file:///e:/final_year/result/90_plus_optimization/PROPOSED_V3_TARGETS.md) with companion `.sha256` hash file (no later edits).

---

## Q5. Data Plan v3 (Design Only — Nothing Built Yet)
Measured baseline coverage in `training/data/sft_train_v2.jsonl`: **N=2,737**, **11 genes**, **72 `(gene, drug)` pairs** (`CYP2C19`: 1,844 [67.4%]; `CYP2D6`: 324; `CYP2C9, VKORC1`: 320; `G6PD`: 133; `CYP3A5`: 38; `SLCO1B1`: 24; `MT-RNR1`: 14; `CYP2C9`: 12; `TPMT`: 12; `DPYD`: 12; `UGT1A1`: 4). **44/72 pairs (61.1%) have `n ≤ 5`.**
- **Paraphrases:** 8–10 distinct clinical prompt templates per `(gene, drug, phenotype)` key, strictly disjoint from `val_template_shift`, `dev_shift_300`, and benchmark templates.
- **Allele-to-phenotype examples:** Explicit two-step reasoning (`diplotype → activity score / phenotype → CPIC action`) targeting rare genes (`UGT1A1`, `TPMT`, `DPYD`, `MT-RNR1`, `SLCO1B1`, `CYP3A5`).
- **Contrast sets:** Minimal pairs differing only by one allele (e.g., `*1/*1` vs `*1/*2` vs `*2/*2`) or one interacting drug (inhibitor/inducer).
- **Label version v2:** Audit & freeze official CPIC API wording (resolving the 3 `avoid↔alternative` synthetic template mismatches cleanly as `label_version=v2`).
- **Remove fixed extra evidence edge:** Strip any boilerplate/non-relevant cited edge so `evidence_relevance` approaches 100%.
- **New `dev_shift_300`:** ≥300 reworded cases across all 6 classes (≥25 `higher_dose`) with `0` template overlap and `0` patient-ID overlap against train and benchmarks.
- **Expected sizes:** `train_v3`: ~8,000–12,000 balanced examples; `dev_shift_300`: 300–350 examples.
- **Leak checks:** SHA-256 template-signature check, patient-ID disjointness, source-ID alias check, and phenotype-field strip check.

---

## Q6. Fast Dev Evaluation Design (Action-Likelihood Scoring)
- **Bottleneck:** Full autoregressive generation takes `29.2–57.1 s/case` (~48–95 min for `val_100`).
- **Design:** Cache deterministic `GraphToolExecutor` tool outputs per dev case, append the shared JSON prefix up to `"action": "`, and score a **single forward pass** log-probability over the 6 canonical action tokens (`standard`, `lower_dose`, `higher_dose`, `avoid`, `alternative`, `insufficient_data`).
- **Estimated speed:** **~0.08–0.20 s/case** (~10–25 s for `dev_shift_300` — **~200× faster**), enabling per-epoch scoring!
- **Validation requirement (post-approval):** Measure exact agreement vs. full greedy generation on 50 dev cases before using it as the inner-loop checkpoint selector; always confirm final best checkpoint with full generation.

---

## Q7. Training Plan & Compute Estimate Table
- **Protocol:** Staged QLoRA, per-epoch `dev_shift_300` action-likelihood scoring, **action-token-weighted cross-entropy** (upweighting the `"action"` JSON value tokens + `higher_dose`), cosine LR (`warmup_ratio=0.10`), `early_stop_patience=2` on `dev_shift_300` Macro-F1, and a **new freeze manifest** for any promoted model (preserving `T4b Step 300`).

| Model / GPU | Config | Est. Time / Epoch *(to verify with 20-step timing run)* | Est. 3 Epochs |
| :--- | :--- | :---: | :---: |
| `Qwen2.5-3B-Instruct` on **RTX 4050 (6 GB)** | 4-bit NF4 QLoRA, `r=16`, `grad_accum=16`, fast likelihood eval | ~25–45 min *(unverified estimate)* | ~1.3–2.3 h |
| `Qwen2.5-7B-Instruct` on **16 GB GPU (e.g. T4/A10)** | 4-bit NF4 QLoRA, `r=16`, `grad_accum=16`, fast likelihood eval | ~35–60 min *(unverified estimate)* | ~1.8–3.0 h |

---

## Q8. Warfarin Reporting (`iwpc_test`, Site-Separated)

| Model | N | MAE (mg/wk) | Within 20% | Legacy 3-Bin | Opp-Dir | Conformal `q90` Half-Width vs Bin Width |
| :--- | :---: | :---: | :---: | :---: | :---: | :--- |
| `Published_IWPC_Formula_complete` | 1,024 | **9.700** | **41.80%** | **66.21%** | 1 | — |
| `Ridge_sqrt_a50` | 1,383 | **10.040** | 40.06% | **64.21%** | 2 | — |
| `SLSQP_Ensemble_sqrt` | 1,383 | 10.044 | 39.62% | 63.56% | 4 | **`±19.65 mg/wk`** (full width **`39.30 mg/wk`** vs `standard` bin width **`28.0 mg/wk` [21–49]**) |

- **Empirical `q90` test coverage:** **`88.86%`** — **strictly below the 90.0% nominal target (NOT presented as meeting 90%).**
- **Note:** Under-/over-estimation split rates should be added to `scripts/optimize_warfarin_models.py` on the next authorized run without modifying frozen `iwpc_test`.
