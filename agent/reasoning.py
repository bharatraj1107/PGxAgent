"""Tool-calling clinical reasoning loop and structured output formatter for PGxAgent."""
from __future__ import annotations

import json
import re
import time
from typing import Any

import torch

from agent.tools import GraphToolExecutor, TOOL_SCHEMAS
from evaluation.metrics.clinical_metrics import (
    check_assessment_gene_keys,
    extract_gene_phenotypes,
    parse_structured_output,
)

SYSTEM_PROMPT = (
    "You are a Pharmacogenomics Clinical Decision Support AI. Tools: one_hop_search, two_hop_search, pagerank_search, similarity_search. "
    'Call tools via <tool_call>{"name":"...","arguments":{...}}</tool_call>. Never fabricate facts; require clinician approval. '
    "After tool use, write a concise phenotype-specific rationale (<=120 tokens) followed by one ```json block: "
    '{"assessment": {"GENE": "phenotype_class"}, "drug": "...", '
    '"action": "standard|lower_dose|higher_dose|avoid|alternative|insufficient_data", '
    '"evidence": [["GENE", "RELATION", "DRUG"]], "risk_flags": [...]}. Total output <300 tokens.'
)

TOOL_CALL_RE = re.compile(r"<tool_call>\s*(\{.*?\})\s*</tool_call>", re.DOTALL)


def build_structured_inputs(patient: dict[str, Any]) -> tuple[dict[str, str], dict[str, str]]:
    """Return structured (genotype_dict, phenotype_dict) fields aligned on the patient's primary gene keys."""
    geno = patient.get("genotype") or {}
    gene_str = str(patient.get("gene") or "").strip()
    primary_genes = [g.strip().upper() for g in gene_str.split(",") if g.strip()]
    primary_set = set(primary_genes)

    compact_geno: dict[str, str] = {
        str(k): str(v)
        for k, v in geno.items()
        if (str(k).split("_")[0].upper() in primary_set)
        or ("*1/*1" not in str(v) and "reference/reference" not in str(v).lower())
    }
    if not compact_geno and isinstance(geno, dict):
        compact_geno = {str(k): str(v) for k, v in geno.items()}

    raw_pheno = str(patient.get("metabolizer_phenotype") or "").strip()
    parsed_phenos = extract_gene_phenotypes(raw_pheno, default_genes=primary_genes or None)
    pheno_out: dict[str, str] = {}
    target_genes = primary_genes or [str(k).split("_")[0].upper() for k in compact_geno.keys()]
    for g in target_genes:
        if g in parsed_phenos:
            pheno_out[g] = parsed_phenos[g]
        elif "indeterminate" in raw_pheno.lower():
            pheno_out[g] = "indeterminate"
        elif "vkorc1" in g.lower() and "sensitivity" in raw_pheno.lower():
            pheno_out[g] = "high sensitivity" if "high" in raw_pheno.lower() else raw_pheno.lower()
        elif raw_pheno and len(target_genes) == 1:
            pheno_out[g] = raw_pheno.lower()
        else:
            pheno_out[g] = "unknown"
    return compact_geno, pheno_out


_PROMPT_LEAK_SCRUB_RE = re.compile(
    r"(?:Hard\s+evaluation\s+vignette[^.;\n]*|variation\s*#\d+|\b(?:missing_genotype|conflicting_inputs|two_genes|several_drugs|enzyme_inhibitor|rare_alleles|g1000_pharmcat|cpic_synthetic|hard_case_curated|synthetic_only|iwpc_warfarin_real|test_unseen_pair|val_subset_100|test_id|hard_test|test_rare|iwpc_test|iwpc_train|iwpc_val)\b|\b(?:G1K|SYN|HARD|RARE|IWPC)_[A-Z0-9_]+|\b(?:HG|NA)\d{5}\b)",
    flags=re.IGNORECASE,
)


def format_patient_prompt(patient: dict[str, Any]) -> str:
    """Format model prompt strictly from observable clinical inputs with opaque IDs (G1/E1).
    Excludes leaky patient IDs/prefixes, split names, source tags, hard_type strings,
    metabolizer_phenotype, cpic_action, and evidence_supported_plan.
    """
    import hashlib

    labs = patient.get("lab_results") or {}
    compact_geno, _ = build_structured_inputs(patient)
    clean_geno = {
        k: ("missing_call" if "indeterminate" in str(v).lower() else v)
        for k, v in compact_geno.items()
    }
    gene_str = str(patient.get("gene") or "").strip()
    star_str = re.sub(r"\bindeterminate\b", "missing_call", str(patient.get("star_allele") or "Unknown"), flags=re.I)
    meds = patient.get("current_medications") or []
    hist = patient.get("medical_history") or []
    visits = patient.get("past_visits") or []
    drug_target = str(patient.get("target_drug") or (meds[0] if meds else "Unknown")).strip()
    indication = str(patient.get("clinical_indication") or "").strip()

    def _clean_free(txt: str) -> str:
        s = re.sub(
            r"\b(?:ultra[-\s]?rapid|likely\s+poor|possible\s+intermediate|likely\s+intermediate|poor|intermediate|rapid|normal|decreased|increased)\s+(?:metabolizer|function)\b\s*",
            "",
            txt or "",
            flags=re.I,
        )
        s = _PROMPT_LEAK_SCRUB_RE.sub("", s)
        return re.sub(r"\s+", " ", s).strip(" |;,")

    symp_clean = _clean_free(str(patient.get("symptoms", "Not reported"))) or "Clinical PGx evaluation"
    hist_clean = _clean_free("; ".join(str(x) for x in hist))
    visits_clean = _clean_free(" | ".join(str(x) for x in visits))
    opaque_id = str(patient.get("opaque_id") or "").strip()
    if not opaque_id:
        opaque_id = "pt_" + hashlib.sha256(str(patient.get("patient_id") or "anon").encode("utf-8")).hexdigest()[:10]
    ind_line = f"Indication: {indication}\n" if indication else ""
    return (
        f"Case: {opaque_id} | Age {patient.get('age', '?')}, {patient.get('sex', '?')}, {patient.get('ancestry_population', '?')}\n"
        f"Drug: {drug_target} | Meds: {', '.join(meds) if meds else 'None'}\n"
        f"{ind_line}"
        f"Genotype: {json.dumps(clean_geno)}\n"
        f"Gene/Allele: {gene_str or 'Unknown'} | {star_str}\n"
        f"Symptoms: {symp_clean[:95]}\n"
        f"Labs: {json.dumps(labs)}\n"
        f"Hist/Visits: {hist_clean[:65]} | {visits_clean[:65]}\n"
        "Use KG tools if needed, then output a brief rationale (<=120 tokens) and the final ```json PGx decision block (<300 tokens total)."
    )


def parse_tool_calls(text: str) -> list[dict[str, Any]]:
    calls = []
    for match in TOOL_CALL_RE.findall(text or ""):
        try:
            obj = json.loads(match)
            if isinstance(obj, dict) and "name" in obj:
                calls.append({"name": obj["name"], "arguments": obj.get("arguments") or {}})
        except Exception:
            continue
    return calls


def build_adaptive_tool_plan(
    patient: dict[str, Any],
    one_hop_res: dict[str, Any] | None = None,
    exec_fn: Any | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    """T4.1 deterministic 1-4 call sufficiency plan using observable inputs + one_hop edge coverage only:
    - Always call one_hop_search on primary drug (or gene if no drug).
    - Call two_hop_search (SideEffect) when carrier has variant/non-*1*1 genotype, polypharmacy, risk symptoms,
      missing/abnormal labs, hard_type, or missing gene-drug edge.
    - Call pagerank_search when polypharmacy (>=2 meds), multi-gene, hard_type, missing labs, or missing edge.
    - Call similarity_search when edges are missing, hard_type, missing labs, >=3 meds, or compound non-*1 alleles + polypharmacy.
    """
    genes = [g.strip().upper() for g in str(patient.get("gene", "")).split(",") if g.strip()]
    if not genes and isinstance(patient.get("genotype"), dict):
        genes = [str(k).split("_")[0].upper() for k in patient["genotype"].keys()]
    meds = [str(m).strip() for m in (patient.get("current_medications") or []) if m]

    first_call = (
        {"name": "one_hop_search", "arguments": {"entity": meds[0], "relation_filter": "GENE_AFFECTS_DRUG_RESPONSE"}}
        if meds
        else {"name": "one_hop_search", "arguments": {"entity": genes[0] if genes else "CYP2C19", "relation_filter": "GENE_AFFECTS_DRUG_RESPONSE"}}
    )
    if one_hop_res is None and exec_fn is not None:
        one_hop_res = exec_fn(first_call["name"], first_call["arguments"])

    edges = (one_hop_res or {}).get("edges") or []
    edges_blob = json.dumps(edges).upper()
    missing_edge = (len(edges) == 0) or any(g not in edges_blob for g in genes)

    geno = patient.get("genotype") or {}
    dip = str(geno.get(genes[0], "")) if genes and isinstance(geno, dict) else ""
    is_wt = ("*1/*1" in dip or "reference/reference" in dip.lower()) and not any(
        tok in dip for tok in ("*2", "*3", "*4", "*5", "*6", "*9", "*10", "*15", "*17", "*28", "*41", "?", "missing")
    )
    sym = str(patient.get("symptoms") or "").lower()
    asks_risk = any(
        k in sym
        for k in ("risk", "toxic", "adverse", "side", "myopathy", "bleed", "hemoly", "rash", "neutro", "angina", "flare")
    )
    labs = patient.get("lab_results") or {}
    has_missing_lab = any(str(v).lower() in {"missing", "none", "unknown", ""} for v in labs.values())
    is_hard = bool(patient.get("hard_type"))

    calls = [first_call]
    if (not is_wt) or len(meds) >= 2 or asks_risk or missing_edge or is_hard or has_missing_lab:
        calls.append({"name": "two_hop_search", "arguments": {"entity": meds[0] if meds else genes[0], "target_type": "SideEffect"}})
    seeds = genes[:2] + meds[:2]
    if seeds and (len(meds) >= 2 or len(genes) > 1 or missing_edge or is_hard or has_missing_lab):
        calls.append({"name": "pagerank_search", "arguments": {"seed_entities": seeds}})
    q = f"{' '.join(genes[:2])} {' '.join(meds[:2])}".strip()
    is_homozygous_or_rare_poly = len(meds) >= 2 and "*1" not in dip
    if q and (missing_edge or is_hard or has_missing_lab or len(meds) >= 3 or is_homozygous_or_rare_poly):
        calls.append({"name": "similarity_search", "arguments": {"query": q[:80]}})
    return calls, one_hop_res


def build_heuristic_tool_plan(patient: dict[str, Any]) -> list[dict[str, Any]]:
    """Legacy static 4-tool sequence (kept for backward compatibility)."""
    genes = [g.strip() for g in str(patient.get("gene", "")).split(",") if g.strip()]
    if not genes and isinstance(patient.get("genotype"), dict):
        genes = list(patient["genotype"].keys())
    meds = list(patient.get("current_medications") or [])
    calls: list[dict[str, Any]] = []
    if meds:
        calls.append({"name": "one_hop_search", "arguments": {"entity": meds[0], "relation_filter": "GENE_AFFECTS_DRUG_RESPONSE"}})
        calls.append({"name": "two_hop_search", "arguments": {"entity": meds[0], "target_type": "SideEffect"}})
    elif genes:
        calls.append({"name": "one_hop_search", "arguments": {"entity": genes[0], "relation_filter": "GENE_AFFECTS_DRUG_RESPONSE"}})
        calls.append({"name": "two_hop_search", "arguments": {"entity": genes[0], "target_type": "SideEffect"}})
    seeds = (genes[:2] + meds[:2])
    if seeds:
        calls.append({"name": "pagerank_search", "arguments": {"seed_entities": seeds}})
    q = f"{' '.join(genes[:2])} {' '.join(meds[:2])}".strip()
    if q:
        calls.append({"name": "similarity_search", "arguments": {"query": q[:80]}})
    return calls


class PGxReasoningAgent:
    """Runs multi-turn tool-calling inference with Qwen2.5-3B + LoRA and KG evidence grounding."""

    def __init__(
        self,
        model: Any | None,
        tokenizer: Any | None,
        tool_executor: GraphToolExecutor,
        max_tool_calls: int = 4,
        use_kg: bool = True,
        allowed_tools: set[str] | None = None,
    ) -> None:
        self.model = model
        self.tokenizer = tokenizer
        self.tool_executor = tool_executor
        self.max_tool_calls = max_tool_calls
        self.use_kg = use_kg
        self.allowed_tools = allowed_tools or {s["name"] for s in TOOL_SCHEMAS}
        self._token_constraints = None

    def _generate_text(self, prompt_text: str, max_new_tokens: int = 512,
                       *, prefix_allowed_tokens_fn=None) -> tuple[str, int]:
        inputs = self.tokenizer(prompt_text, return_tensors="pt", truncation=True, max_length=2048)
        dev = next(self.model.parameters()).device
        inputs = {k: v.to(dev) for k, v in inputs.items()}
        in_len = inputs["input_ids"].shape[1]
        with torch.no_grad():
            out = self.model.generate(
                **inputs,
                max_new_tokens=max_new_tokens,
                do_sample=False,
                repetition_penalty=1.0,
                top_p=1.0,
                top_k=0,
                temperature=1.0,
                num_beams=1,
                pad_token_id=self.tokenizer.pad_token_id,
                eos_token_id=self.tokenizer.eos_token_id,
                prefix_allowed_tokens_fn=prefix_allowed_tokens_fn,
            )
        gen_ids = out[0][in_len:]
        return self.tokenizer.decode(gen_ids, skip_special_tokens=True).strip(), int(len(gen_ids) + in_len)

    def _generate(self, messages: list[dict[str, str]], max_new_tokens: int = 512,
                  *, prefix_allowed_tokens_fn=None) -> tuple[str, int]:
        prompt_text = self.tokenizer.apply_chat_template(messages, tokenize=False, add_generation_prompt=True)
        return self._generate_text(prompt_text, max_new_tokens=max_new_tokens,
                                   prefix_allowed_tokens_fn=prefix_allowed_tokens_fn)

    @staticmethod
    def _extract_rationale_prefix(text: str) -> str:
        fence = re.search(r"```(?:json)?", text or "", re.IGNORECASE)
        if fence:
            return (text or "")[:fence.start()].strip()
        brace = (text or "").find("{")
        if brace != -1:
            return (text or "")[:brace].strip()
        return (text or "").strip()

    def run(self, patient: dict[str, Any], max_new_tokens: int = 280, *,
            prompt_override: str | None = None, strict_final: bool = False,
            compare_constrained: bool = False, compare_abc: bool = False,
            repair_invalid_final: bool = False) -> dict[str, Any]:
        t0 = time.perf_counter()
        user_prompt = format_patient_prompt(patient) if prompt_override is None else prompt_override
        messages: list[dict[str, str]] = [
            {
                "role": "system",
                "content": SYSTEM_PROMPT
                if self.use_kg
                else (
                    "You are a Pharmacogenomics Clinical Decision Support AI without KG tools. "
                    "Write a concise rationale (<=120 tokens) and a final ```json block: "
                    '{"assessment": {"GENE": "phenotype_class"}, "drug": "...", '
                    '"action": "standard|lower_dose|higher_dose|avoid|alternative|insufficient_data", '
                    '"evidence": [], "risk_flags": ["clinician_approval_required"]}. Total output <300 tokens.'
                ),
            },
            {"role": "user", "content": user_prompt},
        ]

        tool_trace: list[dict[str, Any]] = []
        total_tokens = 0
        final_text = ""

        for turn_idx in range(self.max_tool_calls):
            turn_budget = 180 if (self.use_kg and turn_idx == 0 and len(tool_trace) == 0) else max(280, max_new_tokens)
            reply, toks = self._generate(messages, max_new_tokens=turn_budget)
            total_tokens += toks
            calls = parse_tool_calls(reply) if self.use_kg else []
            if not calls:
                final_text = TOOL_CALL_RE.sub("", reply).strip()
                break

            messages.append({"role": "assistant", "content": reply})
            obs_blocks = []
            for c in calls[: max(1, self.max_tool_calls - len(tool_trace))]:
                if c["name"] not in self.allowed_tools:
                    res = {"tool": c["name"], "error": f"Tool {c['name']} disabled in this ablation."}
                else:
                    res = self.tool_executor.execute(c["name"], c["arguments"])
                tool_trace.append({"name": c["name"], "arguments": c["arguments"], "result": res})
                obs_blocks.append(f"<tool_response>\n{self.tool_executor.compact_format(res, max_chars=260)}\n</tool_response>")
            prompt_tail = "\nNow write the concise rationale (<=120 tokens) and final ```json decision block without calling more tools." if len(tool_trace) >= self.max_tool_calls else ""
            messages.append({"role": "user", "content": "\n".join(obs_blocks) + prompt_tail})
            if len(tool_trace) >= self.max_tool_calls:
                break

        if not final_text:
            reply, toks = self._generate(messages, max_new_tokens=max(280, max_new_tokens))
            total_tokens += toks
            final_text = TOOL_CALL_RE.sub("", reply).strip()

        baseline_latency = round(time.perf_counter() - t0, 3)
        if repair_invalid_final:
            from agent.assessment_contract import strict_decision

            repair_invalid_final = strict_decision(final_text)[0] is None
        comparison = None
        config_b = None
        config_c = None
        if strict_final or compare_constrained or compare_abc or repair_invalid_final:
            from agent.assessment_contract import strict_decision
            from agent.structured_generation import decision_prefix, tokenizer_constraints

            if self._token_constraints is None:
                self._token_constraints = tokenizer_constraints(self.tokenizer)
            genes = [g.strip().upper() for g in str(patient.get("gene", "")).split(",") if g.strip()]
            if not genes:
                genes = [str(g).split("_")[0].upper() for g in (patient.get("genotype") or {})]

            if compare_abc:
                b_start = time.perf_counter()
                b_text, b_tokens = self._generate(
                    messages,
                    max_new_tokens=max(220, max_new_tokens),
                    prefix_allowed_tokens_fn=decision_prefix(self._token_constraints, genes),
                )
                b_parsed, b_error = strict_decision(b_text)
                config_b = {
                    "response": b_text, "parsed_json": b_parsed, "schema_error": b_error,
                    "tokens_total": b_tokens, "additional_latency_sec": round(time.perf_counter() - b_start, 3),
                }

            c_start = time.perf_counter()
            base_prompt = self.tokenizer.apply_chat_template(messages, tokenize=False, add_generation_prompt=True)
            rationale_prefix = self._extract_rationale_prefix(final_text)
            assistant_prefix = (rationale_prefix + "\n```json\n") if rationale_prefix else "```json\n"
            c_json, c_tokens = self._generate_text(
                base_prompt + assistant_prefix,
                max_new_tokens=max(220, max_new_tokens),
                prefix_allowed_tokens_fn=decision_prefix(self._token_constraints, genes),
            )
            c_json_clean = c_json.strip()
            c_text = assistant_prefix + c_json_clean + ("\n```" if not c_json_clean.endswith("```") else "")
            c_parsed, c_error = strict_decision(c_text)
            config_c = {
                "response": c_text, "parsed_json": c_parsed, "schema_error": c_error,
                "tokens_total": c_tokens, "additional_latency_sec": round(time.perf_counter() - c_start, 3),
            }
            if strict_final:
                final_text = c_text
                total_tokens += c_tokens
            elif repair_invalid_final or (compare_constrained and not compare_abc):
                comparison = config_c
        parsed_json, json_valid, parse_method = parse_structured_output(final_text)
        gene_key_ok, gene_key_mismatches = check_assessment_gene_keys(patient, parsed_json)

        elapsed = round(time.perf_counter() - t0, 3)
        return {
            "patient_id": patient.get("patient_id"),
            "response": final_text,
            "parsed_json": parsed_json,
            "json_valid": json_valid,
            "parse_method": parse_method,
            "gene_key_ok": gene_key_ok,
            "gene_key_mismatches": gene_key_mismatches,
            "gene_key_mismatch": not gene_key_ok,
            "tool_calls": tool_trace,
            "num_tool_calls": len(tool_trace),
            "tokens_total": total_tokens,
            "latency_sec": elapsed,
            "baseline_latency_sec": baseline_latency,
            **({"constrained_response": comparison} if comparison is not None else {}),
            **({"config_b": config_b, "config_c": config_c} if compare_abc else {}),
        }

    def _generate_batch(self, messages_list: list[list[dict[str, str]]], max_new_tokens: int = 280) -> list[tuple[str, int]]:
        """Left-padded greedy batched generation with explicit attention_mask & position_ids (G6)."""
        prompts = [self.tokenizer.apply_chat_template(m, tokenize=False, add_generation_prompt=True) for m in messages_list]
        old_side = getattr(self.tokenizer, "padding_side", "right")
        self.tokenizer.padding_side = "left"
        try:
            if self.tokenizer.pad_token_id is None:
                self.tokenizer.pad_token_id = self.tokenizer.eos_token_id
            inputs = self.tokenizer(prompts, return_tensors="pt", padding=True, truncation=True, max_length=2048)
            dev = next(self.model.parameters()).device
            inputs = {k: v.to(dev) for k, v in inputs.items()}
            attn = inputs["attention_mask"]
            padded_in_len = inputs["input_ids"].shape[1]
            with torch.no_grad():
                out = self.model.generate(
                    input_ids=inputs["input_ids"],
                    attention_mask=attn,
                    max_new_tokens=max_new_tokens,
                    do_sample=False,
                    repetition_penalty=1.0,
                    top_p=1.0,
                    top_k=0,
                    temperature=1.0,
                    num_beams=1,
                    pad_token_id=self.tokenizer.pad_token_id,
                    eos_token_id=self.tokenizer.eos_token_id,
                )
            results: list[tuple[str, int]] = []
            for i in range(len(prompts)):
                gen_ids = out[i][padded_in_len:]
                real_in = int(attn[i].sum().item())
                non_pad = int((gen_ids != self.tokenizer.pad_token_id).sum().item())
                txt = self.tokenizer.decode(gen_ids, skip_special_tokens=True).strip()
                results.append((txt, real_in + non_pad))
            return results
        finally:
            self.tokenizer.padding_side = old_side

    def run_batch(self, patients: list[dict[str, Any]], batch_size: int = 4, max_new_tokens: int = 280) -> list[dict[str, Any]]:
        """Experimental vectorized inference. Use batch size 1 for scored comparisons."""
        if batch_size < 1:
            raise ValueError("batch_size must be positive")
        if batch_size == 1:
            return [self.run(patient, max_new_tokens=max_new_tokens) for patient in patients]
        states = []
        no_kg_sys = (
            "You are a Pharmacogenomics Clinical Decision Support AI without KG tools. "
            "Write a concise rationale (<=120 tokens) and a final ```json block: "
            '{"assessment": {"GENE": "phenotype_class"}, "drug": "...", '
            '"action": "standard|lower_dose|higher_dose|avoid|alternative|insufficient_data", '
            '"evidence": [], "risk_flags": ["clinician_approval_required"]}. Total output <300 tokens.'
        )
        for pat in patients:
            states.append({
                "patient": pat,
                "messages": [
                    {"role": "system", "content": SYSTEM_PROMPT if self.use_kg else no_kg_sys},
                    {"role": "user", "content": format_patient_prompt(pat)},
                ],
                "tool_trace": [],
                "total_tokens": 0,
                "final_text": "",
                "done": False,
                "t0": time.perf_counter(),
            })

        for turn_idx in range(self.max_tool_calls):
            active = [st for st in states if not st["done"]]
            if not active:
                break
            turn_budget = 180 if (self.use_kg and turn_idx == 0) else max(280, max_new_tokens)
            for start in range(0, len(active), batch_size):
                chunk = active[start : start + batch_size]
                outs = self._generate_batch([st["messages"] for st in chunk], max_new_tokens=turn_budget)
                for st, (reply, toks) in zip(chunk, outs):
                    st["total_tokens"] += toks
                    calls = parse_tool_calls(reply) if self.use_kg else []
                    if not calls:
                        st["final_text"] = TOOL_CALL_RE.sub("", reply).strip()
                        st["done"] = True
                        continue
                    st["messages"].append({"role": "assistant", "content": reply})
                    obs_blocks = []
                    rem = max(1, self.max_tool_calls - len(st["tool_trace"]))
                    for c in calls[:rem]:
                        if c["name"] not in self.allowed_tools:
                            res = {"tool": c["name"], "error": f"Tool {c['name']} disabled in this ablation."}
                        else:
                            res = self.tool_executor.execute(c["name"], c["arguments"])
                        st["tool_trace"].append({"name": c["name"], "arguments": c["arguments"], "result": res})
                        obs_blocks.append(f"<tool_response>\n{self.tool_executor.compact_format(res, max_chars=260)}\n</tool_response>")
                    hit_cap = len(st["tool_trace"]) >= self.max_tool_calls
                    prompt_tail = "\nNow write the concise rationale (<=120 tokens) and final ```json decision block without calling more tools." if hit_cap else ""
                    st["messages"].append({"role": "user", "content": "\n".join(obs_blocks) + prompt_tail})
                    if hit_cap:
                        st["done"] = True

        pending_final = [st for st in states if not st["final_text"]]
        for start in range(0, len(pending_final), batch_size):
            chunk = pending_final[start : start + batch_size]
            outs = self._generate_batch([st["messages"] for st in chunk], max_new_tokens=max(280, max_new_tokens))
            for st, (reply, toks) in zip(chunk, outs):
                st["total_tokens"] += toks
                st["final_text"] = TOOL_CALL_RE.sub("", reply).strip()
                st["done"] = True

        out_list: list[dict[str, Any]] = []
        for st in states:
            pat = st["patient"]
            parsed_json, json_valid, parse_method = parse_structured_output(st["final_text"])
            gene_key_ok, gene_key_mismatches = check_assessment_gene_keys(pat, parsed_json)
            out_list.append({
                "patient_id": pat.get("patient_id"),
                "response": st["final_text"],
                "parsed_json": parsed_json,
                "json_valid": json_valid,
                "parse_method": parse_method,
                "gene_key_ok": gene_key_ok,
                "gene_key_mismatches": gene_key_mismatches,
                "gene_key_mismatch": not gene_key_ok,
                "tool_calls": st["tool_trace"],
                "num_tool_calls": len(st["tool_trace"]),
                "tokens_total": st["total_tokens"],
                "latency_sec": round((time.perf_counter() - st["t0"]) / max(1, len(states)), 3),
            })
        return out_list
