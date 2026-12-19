"""Token-level JSON constraints for the pinned greedy generation protocol."""
from copy import deepcopy
import re

from lmformatenforcer import JsonSchemaParser, TokenEnforcer, TokenEnforcerTokenizerData

from agent.assessment_contract import SCHEMA


def tokenizer_constraints(tokenizer):
    # The core TokenEnforcer API also works on Transformers versions whose tokenizer
    # classes are no longer exported from the module used by the upstream integration.
    sentinel = tokenizer.encode("0", add_special_tokens=False)
    special = set(tokenizer.all_special_ids)
    pieces = []
    for token in range(len(tokenizer)):
        if token not in special:
            contextual = tokenizer.decode([*sentinel, token], clean_up_tokenization_spaces=False)[1:]
            alone = tokenizer.decode([token], clean_up_tokenization_spaces=False)
            pieces.append((token, contextual, len(contextual) > len(alone)))

    def decode(ids):
        return tokenizer.decode(ids, clean_up_tokenization_spaces=False).rstrip("\ufffd")

    return TokenEnforcerTokenizerData(pieces, decode, tokenizer.eos_token_id, False, len(tokenizer))


def decision_prefix(token_data, genes):
    schema = deepcopy(SCHEMA)
    def strip_incompatible_patterns(node):
        if isinstance(node, dict):
            if "minLength" in node or "maxLength" in node:
                node.pop("pattern", None)
            for child in node.values():
                strip_incompatible_patterns(child)
        elif isinstance(node, list):
            for child in node:
                strip_incompatible_patterns(child)

    strip_incompatible_patterns(schema)
    # Restrict gene key positions explicitly. The downstream strict validator still
    # checks the complete shared schema, including nonblank string constraints.
    keys = sorted(g for g in set(genes) if re.fullmatch(r"[A-Z][A-Z0-9_.-]{0,31}", g))
    if keys:
        schema["properties"]["assessment"] = {
            "type": "object", "required": keys, "additionalProperties": False,
            "properties": {g: {"type": "string", "minLength": 1, "maxLength": 120} for g in keys},
        }
    enforcer = TokenEnforcer(token_data, JsonSchemaParser(schema))
    return lambda _batch_id, token_ids: enforcer.get_allowed_tokens(token_ids.tolist()).allowed_tokens
