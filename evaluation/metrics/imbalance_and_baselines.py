"""D3 imbalance metrics, simple non-LLM baselines, and D5 unseen-pair / real-vs-synth reporting."""
from __future__ import annotations

import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import numpy as np

ROOT = Path(r"E:\final_year")
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from evaluation.metrics.clinical_metrics import (
    VALID_ACTIONS,
    classify_cpic_action,
    extract_gene_phenotypes,
    extract_gt_and_pred_actions,
    score_prediction,
    wilson_ci95,
)

CPIC_DIR = ROOT / "data" / "raw" / "cpic"
SPLITS = ROOT / "data" / "splits"
RESULT = ROOT / "result"

ALL_ACTION_LABELS = list(VALID_ACTIONS) + ["unknown"]
DANGEROUS_MISS_TRUTHS = {"avoid", "alternative", "lower_dose", "higher_dose"}


def compute_imbalance_metrics(
    y_true: list[str],
    y_pred: list[str],
    labels: tuple[str, ...] | list[str] = VALID_ACTIONS,
) -> dict[str, Any]:
    """Compute macro-F1 (over classes present in y_true), per-class recall, 6x6 confusion matrix, and dangerous_miss_rate."""
    n = len(y_true)
    label_list = list(labels)
    idx_map = {lbl: i for i, lbl in enumerate(label_list)}
    cm = [[0 for _ in label_list] for _ in label_list]
    unknown_preds = 0

    for t, p in zip(y_true, y_pred):
        ti = idx_map.get(t)
        pi = idx_map.get(p)
        if ti is not None and pi is not None:
            cm[ti][pi] += 1
        elif pi is None:
            unknown_preds += 1

    per_class_recall: dict[str, float] = {}
    per_class_f1: dict[str, float] = {}
    support: dict[str, int] = {}
    f1s_present: list[float] = []

    for lbl in label_list:
        tp = sum(1 for t, p in zip(y_true, y_pred) if t == lbl and p == lbl)
        fp = sum(1 for t, p in zip(y_true, y_pred) if t != lbl and p == lbl)
        fn = sum(1 for t, p in zip(y_true, y_pred) if t == lbl and p != lbl)
        sup = tp + fn
        support[lbl] = sup
        rec = (tp / sup) if sup > 0 else 0.0
        prec = (tp / (tp + fp)) if (tp + fp) > 0 else 0.0
        f1 = (2 * prec * rec / (prec + rec)) if (prec + rec) > 0 else 0.0
        per_class_recall[lbl] = round(rec, 4)
        per_class_f1[lbl] = round(f1, 4)
        if sup > 0:
            f1s_present.append(f1)

    macro_f1 = round(sum(f1s_present) / len(f1s_present), 4) if f1s_present else 0.0

    # dangerous_miss_rate: truth in {avoid, alternative, lower_dose, higher_dose} & pred == standard
    n_caution = sum(1 for t in y_true if t in DANGEROUS_MISS_TRUTHS)
    n_dm = sum(1 for t, p in zip(y_true, y_pred) if t in DANGEROUS_MISS_TRUTHS and p == "standard")
    dm_rate = round(n_dm / max(1, n_caution), 4) if n_caution > 0 else 0.0
    dm_overall = round(n_dm / max(1, n), 4) if n > 0 else 0.0

    # G5: false_alert_rate (truth == standard, pred != standard) + Wilson 95% CIs
    n_std = sum(1 for t in y_true if t == "standard")
    n_fa = sum(1 for t, p in zip(y_true, y_pred) if t == "standard" and p != "standard")
    fa_rate = round(n_fa / max(1, n_std), 4) if n_std > 0 else 0.0

    # I2: wrong_direction_rate (opposite dose change: lower_dose <-> higher_dose)
    # and separate standard <-> dose-change confusions
    n_dose_dir = sum(1 for t in y_true if t in {"lower_dose", "higher_dose"})
    n_wd = sum(1 for t, p in zip(y_true, y_pred) if {t, p} == {"lower_dose", "higher_dose"})
    wd_rate = round(n_wd / max(1, n_dose_dir), 4) if n_dose_dir > 0 else 0.0
    n_std_to_dose = sum(1 for t, p in zip(y_true, y_pred) if t == "standard" and p in {"lower_dose", "higher_dose"})
    n_dose_to_std = sum(1 for t, p in zip(y_true, y_pred) if t in {"lower_dose", "higher_dose"} and p == "standard")
    n_std_vs_dose = n_std_to_dose + n_dose_to_std
    n_std_or_dose = n_std + n_dose_dir
    std_vs_dose_rate = round(n_std_vs_dose / max(1, n_std_or_dose), 4) if n_std_or_dose > 0 else 0.0

    # G5: avoid vs alternative clinical equivalence — keep strict 6-class primary AND report
    # partial-credit (0.5 for avoid<->alternative) + 5-class merged avoid_or_alternative metrics.
    partial_scores = [
        1.0 if t == p else (0.5 if {t, p} == {"avoid", "alternative"} else 0.0)
        for t, p in zip(y_true, y_pred)
    ]
    partial_acc = round(sum(partial_scores) / max(1, n), 4)
    def _merge_aa(lbl: str) -> str:
        return "avoid_or_alternative" if lbl in {"avoid", "alternative"} else lbl
    mt = [_merge_aa(t) for t in y_true]
    mp = [_merge_aa(p) for p in y_pred]
    merged_labels = ["standard", "lower_dose", "higher_dose", "avoid_or_alternative", "insufficient_data"]
    merged_f1s = []
    for ml in merged_labels:
        mtp = sum(1 for t, p in zip(mt, mp) if t == ml and p == ml)
        mfp = sum(1 for t, p in zip(mt, mp) if t != ml and p == ml)
        mfn = sum(1 for t, p in zip(mt, mp) if t == ml and p != ml)
        msup = mtp + mfn
        mrec = (mtp / msup) if msup > 0 else 0.0
        mprec = (mtp / (mtp + mfp)) if (mtp + mfp) > 0 else 0.0
        mf1 = (2 * mprec * mrec / (mprec + mrec)) if (mprec + mrec) > 0 else 0.0
        if msup > 0:
            merged_f1s.append(mf1)

    return {
        "n": n,
        "accuracy": round(sum(1 for t, p in zip(y_true, y_pred) if t == p) / max(1, n), 4),
        "macro_f1": macro_f1,
        "per_class_recall": per_class_recall,
        "per_class_f1": per_class_f1,
        "support": support,
        "confusion_labels": label_list,
        "confusion_matrix": cm,
        "dangerous_miss_count": n_dm,
        "dangerous_miss_applicable": n_caution,
        "dangerous_miss_rate": dm_rate,
        "dangerous_miss_ci95": wilson_ci95(n_dm, n_caution),
        "dangerous_miss_rate_all": dm_overall,
        "false_alert_count": n_fa,
        "false_alert_applicable": n_std,
        "false_alert_rate": fa_rate,
        "false_alert_ci95": wilson_ci95(n_fa, n_std),
        "wrong_direction_count": n_wd,
        "wrong_direction_applicable": n_dose_dir,
        "wrong_direction_rate": wd_rate,
        "wrong_direction_ci95": wilson_ci95(n_wd, n_dose_dir),
        "std_vs_dose_count": n_std_vs_dose,
        "std_vs_dose_applicable": n_std_or_dose,
        "std_vs_dose_rate": std_vs_dose_rate,
        "std_to_dose_count": n_std_to_dose,
        "dose_to_std_count": n_dose_to_std,
        "avoid_alt_partial_accuracy": partial_acc,
        "merged_avoid_alt_accuracy": round(sum(1 for t, p in zip(mt, mp) if t == p) / max(1, n), 4),
        "merged_avoid_alt_macro_f1": round(sum(merged_f1s) / len(merged_f1s), 4) if merged_f1s else 0.0,
        "avoid_alt_handling": "partial_0.5_and_merged_5class_auxiliary (strict 6-class kept primary; avoid & alternative are clinically equivalent non-use/contraindication directives differing only in CPIC phrasing)",
        "unknown_pred_count": unknown_preds,
    }


def _extract_diplotype_as_map() -> dict[tuple[str, str], str]:
    """Load exact (GENE, diplotype) -> activity score from CPIC api_diplotype.json."""
    dip_path = CPIC_DIR / "api_diplotype.json"
    if not dip_path.exists():
        return {}
    raw = json.loads(dip_path.read_text(encoding="utf-8"))
    out: dict[tuple[str, str], str] = {}
    for r in raw:
        g = str(r.get("genesymbol") or "").strip().upper()
        d = str(r.get("diplotype") or "").strip()
        sc = str(r.get("totalactivityscore") or "").strip()
        if g and d and sc:
            out[(g, d)] = sc
    return out


def _canon_indication_tag(population: str, lookupkey: dict[str, Any] | None, gene: str) -> str:
    """Create canonical disambiguating indication/qualifier tag from CPIC population + lookupkey."""
    parts: list[str] = []
    pop = str(population or "").strip().lower()
    if pop and pop != "general":
        parts.append(f"pop={pop}")
    if isinstance(lookupkey, dict):
        as_val = str(lookupkey.get(gene.upper()) or "").strip()
        if as_val and re.match(r"^\d+(?:\.\d+)?$", as_val):
            parts.append(f"as={as_val}")
        hla = str(lookupkey.get("HLA-B") or "").strip().lower()
        if hla:
            parts.append(f"hlab={hla}")
    return "|".join(parts)


def build_rule_cpic_lookup_table() -> dict[tuple[str, ...], str]:
    """Build exact CPIC action lookup supporting both (GENE, PHENOTYPE, DRUG) and
    G4 indication/activity-score disambiguated keys (GENE, PHENOTYPE, DRUG, QUALIFIER_TAG).
    """
    recs = json.loads((CPIC_DIR / "api_recommendation.json").read_text(encoding="utf-8"))
    drugs = {d["drugid"]: d for d in json.loads((CPIC_DIR / "api_drug.json").read_text(encoding="utf-8"))}
    table: dict[tuple[str, ...], str] = {}
    for r in recs:
        ph = r.get("phenotypes") or {}
        dname = (drugs.get(r.get("drugid"), {}).get("name") or "").lower().strip()
        rec_txt = (r.get("drugrecommendation") or "").strip()
        act = classify_cpic_action(rec_txt)
        if not dname or not rec_txt or act == "unknown":
            continue
        lk = r.get("lookupkey") or {}
        pop = str(r.get("population") or "").strip()
        if len(ph) == 1:
            g, p = next(iter(ph.items()))
            gu, pl = g.upper(), p.strip().lower()
            if pl.startswith("g6pd ") or gu == "G6PD":
                # Align with G6PD patterns extracted by extract_gene_phenotypes
                if pl == "normal":
                    pl = "g6pd normal"
            elif gu == "MT-RNR1":
                if "increased risk" in pl:
                    pl = "increased risk"
                elif "uncertain risk" in pl:
                    pl = "uncertain risk"
                elif "normal risk" in pl:
                    pl = "normal risk"
            tag = _canon_indication_tag(pop, lk, gu)
            if tag:
                table.setdefault((gu, pl, dname, tag), act)
                # Also index by standalone sub-qualifiers for partial prompt matching
                if pop and pop.lower() != "general":
                    table.setdefault((gu, pl, dname, f"pop={pop.lower()}"), act)
                if isinstance(lk, dict) and str(lk.get(gu) or "").strip() and re.match(r"^\d+(?:\.\d+)?$", str(lk.get(gu))):
                    table.setdefault((gu, pl, dname, f"as={lk[gu].strip()}"), act)
            table.setdefault((gu, pl, dname), act)
        elif "TPMT" in ph and "NUDT15" in ph:
            if ph["NUDT15"] == "Normal Metabolizer":
                table.setdefault(("TPMT", ph["TPMT"].strip().lower(), dname), act)
    return table


def fit_majority_per_gene(train_rows: list[dict[str, Any]]) -> tuple[dict[str, str], str]:
    """Fit majority class per primary gene STRICTLY from train_rows (never peeking at val/test)."""
    by_gene: dict[str, Counter] = defaultdict(Counter)
    overall: Counter = Counter()
    for r in train_rows:
        act = str(r.get("cpic_action") or "").strip().lower()
        if act not in VALID_ACTIONS:
            continue
        gene = str(r.get("gene") or "").split(",")[0].strip().upper()
        if gene:
            by_gene[gene][act] += 1
        overall[act] += 1
    global_maj = overall.most_common(1)[0][0] if overall else "standard"
    per_gene = {g: cnt.most_common(1)[0][0] for g, cnt in by_gene.items()}
    return per_gene, global_maj


def _predict_rule_cpic(
    pat: dict[str, Any],
    lookup_table: dict[tuple[str, ...], str],
    fallback_per_gene: dict[str, str],
    global_fallback: str,
    diplotype_as_map: dict[tuple[str, str], str] | None = None,
) -> str:
    """Rule-based CPIC ceiling baseline: uses input gene/phenotype + indication/AS + target_drug (G4)."""
    geno = pat.get("genotype") or {}
    if any("?" in str(v) or "indeterminate" in str(v).lower() or "missing_call" in str(v).lower() for v in geno.values()):
        return "insufficient_data"

    drug = str(pat.get("target_drug") or "").strip().lower()
    raw_pheno = str(pat.get("metabolizer_phenotype") or "")
    if "indeterminate" in raw_pheno.lower() or "unknown" in raw_pheno.lower():
        return "insufficient_data"
    ind_str = str(pat.get("clinical_indication") or "").lower()
    if "conflicting" in ind_str or "discrepancy" in ind_str or "confirm" in ind_str:
        return "insufficient_data"

    gmap = extract_gene_phenotypes(raw_pheno, default_genes=pat.get("gene"))
    # Handle G6PD Normal explicitly if raw string says "G6PD: Normal"
    for g in [x.strip().upper() for x in str(pat.get("gene") or "").split(",") if x.strip()]:
        if g == "G6PD" and g not in gmap and "normal" in raw_pheno.lower():
            gmap["G6PD"] = "g6pd normal"

    for g, p in gmap.items():
        if "indeterminate" in p or "unknown" in p:
            return "insufficient_data"
        gu = g.upper()
        pl = p.lower()

        # Derive G4 qualifier cues ONLY from observable prompt fields (clinical_indication, age, genotype)
        cand_tags: list[str] = []
        pop_tag = ""
        if "acs" in ind_str or "pci" in ind_str:
            pop_tag = "cvi acs pci"
        elif "neurovascular" in ind_str or "nvi" in ind_str:
            pop_tag = "nvi"
        elif "pediatric" in ind_str or (isinstance(pat.get("age"), (int, float)) and pat["age"] < 18):
            pop_tag = "pediatrics"
        elif "adult" in ind_str:
            pop_tag = "adults"
        elif "pht naive" in ind_str or "naive" in ind_str:
            pop_tag = "pht naive"
        elif ">3" in ind_str or "chronic" in ind_str:
            pop_tag = "pht use >3mos"

        as_match = re.search(r"\bas\s*[:=]?\s*(\d+(?:\.\d+)?)\b", ind_str)
        as_tag = as_match.group(1) if as_match else ""
        if not as_tag and diplotype_as_map and isinstance(geno, dict) and gu in geno:
            as_tag = diplotype_as_map.get((gu, str(geno[gu]).strip()), "")

        hla_tag = ""
        if "hla-b*15:02 positive" in ind_str or "*15:02 positive" in json.dumps(geno).lower():
            hla_tag = "*15:02 positive"
        elif "hla-b*15:02 negative" in ind_str or "*15:02 negative" in json.dumps(geno).lower():
            hla_tag = "*15:02 negative"
        elif "hla-b: no result" in ind_str or "hla-b no result" in ind_str:
            hla_tag = "no result"

        full_parts = []
        if pop_tag and pop_tag != "general":
            full_parts.append(f"pop={pop_tag}")
        if as_tag:
            full_parts.append(f"as={as_tag}")
        if hla_tag:
            full_parts.append(f"hlab={hla_tag}")
        if full_parts:
            cand_tags.append("|".join(full_parts))
        if pop_tag:
            cand_tags.append(f"pop={pop_tag}")
        if as_tag:
            cand_tags.append(f"as={as_tag}")

        for tg in cand_tags:
            hit_q = lookup_table.get((gu, pl, drug, tg))
            if hit_q:
                return hit_q
        hit = lookup_table.get((gu, pl, drug))
        if hit:
            return hit

    primary_gene = str(pat.get("gene") or "").split(",")[0].strip().upper()
    return fallback_per_gene.get(primary_gene, global_fallback)


SYNTHETIC_ONLY_GENES = {"CYP2D6", "CYP3A5", "UGT1A1"}


def is_synthetic_record(row: dict[str, Any]) -> bool:
    """Return True if a patient record is synthetic or carries synthetic-only genes (CYP2D6, CYP3A5, UGT1A1)."""
    if bool(row.get("is_synthetic", False)) or bool(row.get("synthetic_only", False)):
        return True
    if str(row.get("data_origin") or "").lower().startswith("synthetic"):
        return True
    genes = {g.strip().upper() for g in str(row.get("gene") or "").split(",") if g.strip()}
    gt_obj = row.get("genotype")
    gt_genes = {str(k).strip().upper() for k in gt_obj.keys()} if isinstance(gt_obj, dict) else set()
    return bool((genes | gt_genes) & SYNTHETIC_ONLY_GENES)


def stratify_real_vs_synthetic(
    rows: list[dict[str, Any]],
    y_true: list[str],
    y_pred: list[str],
) -> dict[str, Any]:
    """Report overall, real (non-synthetic and non-synthetic-only genes), and synthetic metrics separately (D5/H5)."""
    real_idx = [i for i, r in enumerate(rows) if not is_synthetic_record(r)]
    synth_idx = [i for i, r in enumerate(rows) if is_synthetic_record(r)]

    out: dict[str, Any] = {"overall": compute_imbalance_metrics(y_true, y_pred)}
    if real_idx:
        out["real"] = compute_imbalance_metrics([y_true[i] for i in real_idx], [y_pred[i] for i in real_idx])
    else:
        out["real"] = None
    if synth_idx:
        out["synthetic"] = compute_imbalance_metrics([y_true[i] for i in synth_idx], [y_pred[i] for i in synth_idx])
    else:
        out["synthetic"] = None
    return out


def evaluate_unseen_pair_breakdown(
    rows: list[dict[str, Any]],
    preds: list[dict[str, Any]],
    kg: Any = None,
    n_boot: int = 1000,
    seed: int = 42,
) -> dict[str, Any]:
    """D5: Report per-pair results for the 17 unseen pairs, real vs synthetic breakdown, and cluster bootstrap CI resampled by pair."""
    by_pair: dict[str, list[tuple[dict[str, Any], dict[str, Any], dict[str, float], str, str]]] = defaultdict(list)

    y_true_all: list[str] = []
    y_pred_all: list[str] = []
    for pat, pred in zip(rows, preds):
        gt, pr = extract_gt_and_pred_actions(pat, pred)
        sc = score_prediction(pat, pred, kg=kg)
        pair_key = f"{str(pat.get('gene') or '').split(',')[0].strip().upper()}:{str(pat.get('target_drug') or '').strip().lower()}"
        by_pair[pair_key].append((pat, pred, sc, gt, pr))
        y_true_all.append(gt)
        y_pred_all.append(pr)

    per_pair: list[dict[str, Any]] = []
    pair_accs: list[float] = []
    pair_f1s: list[float] = []
    for pair_key in sorted(by_pair.keys()):
        items = by_pair[pair_key]
        pt_t = [x[3] for x in items]
        pt_p = [x[4] for x in items]
        imb = compute_imbalance_metrics(pt_t, pt_p)
        n_real = sum(1 for x in items if not is_synthetic_record(x[0]))
        n_synth = sum(1 for x in items if is_synthetic_record(x[0]))
        real_acc = (
            round(sum(x[2]["drug_gene_accuracy"] for x in items if not is_synthetic_record(x[0])) / n_real, 4)
            if n_real
            else None
        )
        synth_acc = (
            round(sum(x[2]["drug_gene_accuracy"] for x in items if is_synthetic_record(x[0])) / n_synth, 4)
            if n_synth
            else None
        )
        dg_acc = round(sum(x[2]["drug_gene_accuracy"] for x in items) / len(items), 4)
        ph_acc = round(sum(x[2]["phenotype_accuracy"] for x in items) / len(items), 4)
        pair_accs.append(dg_acc)
        pair_f1s.append(imb["macro_f1"])
        per_pair.append({
            "pair": pair_key,
            "n_total": len(items),
            "n_real": n_real,
            "n_synth": n_synth,
            "drug_gene_accuracy": dg_acc,
            "real_accuracy": real_acc,
            "synth_accuracy": synth_acc,
            "phenotype_accuracy": ph_acc,
            "macro_f1": imb["macro_f1"],
            "dangerous_miss_rate": imb["dangerous_miss_rate"],
        })

    # Cluster bootstrap 95% CI resampled by (gene, drug) pair
    rng = np.random.default_rng(seed)
    pair_keys = sorted(by_pair.keys())
    boot_accs: list[float] = []
    boot_macro_f1s: list[float] = []
    if pair_keys:
        k = len(pair_keys)
        for _ in range(n_boot):
            sampled_pairs = rng.choice(pair_keys, size=k, replace=True)
            bt_t: list[str] = []
            bt_p: list[str] = []
            bt_dg: list[float] = []
            for pk in sampled_pairs:
                for item in by_pair[str(pk)]:
                    bt_dg.append(item[2]["drug_gene_accuracy"])
                    bt_t.append(item[3])
                    bt_p.append(item[4])
            boot_accs.append(float(np.mean(bt_dg)))
            boot_macro_f1s.append(compute_imbalance_metrics(bt_t, bt_p)["macro_f1"])

    return {
        "n_pairs": len(pair_keys),
        "pairs_list": pair_keys,
        "real_vs_synthetic": stratify_real_vs_synthetic(rows, y_true_all, y_pred_all),
        "cluster_bootstrap_by_pair": {
            "n_boot": n_boot,
            "accuracy_mean": round(float(np.mean(boot_accs)), 4) if boot_accs else 0.0,
            "accuracy_ci95": [
                round(float(np.percentile(boot_accs, 2.5)), 4),
                round(float(np.percentile(boot_accs, 97.5)), 4),
            ]
            if boot_accs
            else [0.0, 0.0],
            "macro_f1_mean": round(float(np.mean(boot_macro_f1s)), 4) if boot_macro_f1s else 0.0,
            "macro_f1_ci95": [
                round(float(np.percentile(boot_macro_f1s, 2.5)), 4),
                round(float(np.percentile(boot_macro_f1s, 97.5)), 4),
            ]
            if boot_macro_f1s
            else [0.0, 0.0],
        },
        "per_pair": per_pair,
    }


def evaluate_simple_baselines(
    train_rows: list[dict[str, Any]],
    splits: dict[str, list[dict[str, Any]]],
) -> dict[str, Any]:
    """Evaluate D3 baselines (Always-Standard, Majority-Per-Gene, Rule-Based CPIC Lookup ceiling) across all splits."""
    per_gene_maj, global_maj = fit_majority_per_gene(train_rows)
    cpic_table = build_rule_cpic_lookup_table()
    dip_as_map = _extract_diplotype_as_map()

    results: dict[str, Any] = {
        "majority_per_gene_train_mapping": per_gene_maj,
        "global_majority_train": global_maj,
        "cpic_lookup_entries": len(cpic_table),
        "splits": {},
    }

    for sp_name, rows in splits.items():
        y_true = [str(r.get("cpic_action") or "unknown").strip().lower() for r in rows]

        pred_always = ["standard" for _ in rows]
        pred_maj = [
            per_gene_maj.get(str(r.get("gene") or "").split(",")[0].strip().upper(), global_maj)
            for r in rows
        ]
        pred_rule = [_predict_rule_cpic(r, cpic_table, per_gene_maj, global_maj, diplotype_as_map=dip_as_map) for r in rows]

        if sp_name == "iwpc_test":
            algo_all: list[str] = []
            cov_idx: list[int] = []
            for idx_i, r in enumerate(rows):
                d = r.get("iwpc_algorithm_dose_mg_week")
                if d is None:
                    algo_all.append("standard")
                else:
                    cov_idx.append(idx_i)
                    dv = float(d)
                    if dv <= 21.0:
                        algo_all.append("lower_dose")
                    elif dv >= 49.0:
                        algo_all.append("higher_dose")
                    else:
                        algo_all.append("standard")

            sp_out = {
                "n_cases": len(rows),
                "always_standard": stratify_real_vs_synthetic(rows, y_true, pred_always),
                "majority_per_gene": stratify_real_vs_synthetic(rows, y_true, pred_maj),
                "iwpc_pharmacogenetic_klein2009": stratify_real_vs_synthetic(rows, y_true, algo_all),
                "iwpc_pharmacogenetic_klein2009_complete_covariates": compute_imbalance_metrics(
                    [y_true[i] for i in cov_idx], [algo_all[i] for i in cov_idx]
                ),
                "not_applicable": {
                    "note": "not applicable: IWPC warfarin dose tiers depend on Klein 2009 clinical covariates + VKORC1/CYP2C9, not single-gene CPIC lookup."
                },
            }
        else:
            sp_out = {
                "n_cases": len(rows),
                "always_standard": stratify_real_vs_synthetic(rows, y_true, pred_always),
                "majority_per_gene": stratify_real_vs_synthetic(rows, y_true, pred_maj),
                "rule_based_cpic_ceiling": stratify_real_vs_synthetic(rows, y_true, pred_rule),
            }

        # Add D5 pair cluster-bootstrap CIs on test_unseen_pair for baselines too
        if sp_name == "test_unseen_pair":
            unseen_details = {}
            for bname, bpreds in [
                ("always_standard", pred_always),
                ("majority_per_gene", pred_maj),
                ("rule_based_cpic_ceiling", pred_rule),
            ]:
                pseudo_preds = [
                    {
                        "response": json.dumps({
                            "assessment": {
                                g.strip().upper(): "unknown"
                                for g in str(r.get("gene") or "").split(",")
                                if g.strip()
                            } or {"PGX": "unknown"},
                            "drug": r.get("target_drug", ""),
                            "action": p,
                            "evidence": [],
                            "risk_flags": [],
                        }),
                        "tool_calls": [],
                    }
                    for r, p in zip(rows, bpreds)
                ]
                unseen_details[bname] = evaluate_unseen_pair_breakdown(rows, pseudo_preds, kg=None)
            sp_out["unseen_pair_breakdown"] = unseen_details

        results["splits"][sp_name] = sp_out
    return results


def _predict_iwpc_formula(r: dict[str, Any]) -> str:
    d = r.get("iwpc_algorithm_dose_mg_week")
    if d is None:
        return "standard"
    dv = float(d)
    if dv <= 21.0:
        return "lower_dose"
    if dv >= 49.0:
        return "higher_dose"
    return "standard"


def main() -> None:
    splits: dict[str, list[dict[str, Any]]] = {}
    for name in ("train", "val", "val_subset_100", "test_id", "test_unseen_pair", "hard_test", "test_rare", "iwpc_test", "main_test_500"):
        p = SPLITS / f"{name}.jsonl"
        if p.exists():
            splits[name] = [json.loads(l) for l in open(p, encoding="utf-8") if l.strip()]

    train_rows = splits.pop("train")
    res = evaluate_simple_baselines(train_rows, splits)
    # Add mixed IWPC+CPIC hybrid baseline on main_test_500 (Klein 2009 on IWPC rows, CPIC lookup on CPIC rows)
    if "main_test_500" in splits:
        m5 = splits["main_test_500"]
        yt = [str(r.get("cpic_action") or "unknown").strip().lower() for r in m5]
        per_g_maj, g_maj = fit_majority_per_gene(train_rows)
        cpic_tbl = build_rule_cpic_lookup_table()
        das = _extract_diplotype_as_map()
        hybrid_pred = [
            _predict_iwpc_formula(r) if r.get("source") == "iwpc_warfarin_real" else _predict_rule_cpic(r, cpic_tbl, per_g_maj, g_maj, das)
            for r in m5
        ]
        iwpc_only_idx = [i for i, r in enumerate(m5) if r.get("source") == "iwpc_warfarin_real"]
        cpic_only_idx = [i for i, r in enumerate(m5) if r.get("source") != "iwpc_warfarin_real"]
        res["splits"]["main_test_500"]["iwpc_plus_cpic_rule_hybrid"] = stratify_real_vs_synthetic(m5, yt, hybrid_pred)
        if iwpc_only_idx:
            res["splits"]["main_test_500"]["iwpc_formula_on_iwpc_subset"] = compute_imbalance_metrics(
                [yt[i] for i in iwpc_only_idx], [_predict_iwpc_formula(m5[i]) for i in iwpc_only_idx]
            )
        if cpic_only_idx:
            res["splits"]["main_test_500"]["rule_lookup_on_cpic_subset"] = compute_imbalance_metrics(
                [yt[i] for i in cpic_only_idx],
                [_predict_rule_cpic(m5[i], cpic_tbl, per_g_maj, g_maj, das) for i in cpic_only_idx],
            )
    RESULT.mkdir(parents=True, exist_ok=True)
    out_path = RESULT / "d3_baselines_and_imbalance.json"
    out_path.write_text(json.dumps(res, indent=2), encoding="utf-8")

    # Compact console summary
    for sp, sp_res in res["splits"].items():
        print(f"=== Split: {sp} (n={sp_res['n_cases']}) ===")
        for bname, sp_val in sp_res.items():
            if bname in {"n_cases", "unseen_pair_breakdown"}:
                continue
            if bname == "not_applicable":
                print(f"  not_applicable           : {sp_val.get('note')}")
                continue
            if "overall" in sp_val:
                ov = sp_val["overall"]
                rl = sp_val.get("real")
                sy = sp_val.get("synthetic")
            else:
                ov = sp_val
                rl = None
                sy = None
            rl_str = f"real_acc={rl['accuracy']}/F1={rl['macro_f1']}" if rl else "real=None"
            sy_str = f"synth_acc={sy['accuracy']}/F1={sy['macro_f1']}" if sy else "synth=None"
            print(
                f"  {bname:25s}: acc={ov['accuracy']:.4f} | macro_F1={ov['macro_f1']:.4f} | "
                f"dm_rate={ov['dangerous_miss_rate']:.4f} ({ov['dangerous_miss_count']}/{ov['dangerous_miss_applicable']}) | "
                f"{rl_str} | {sy_str}"
            )


if __name__ == "__main__":
    main()
