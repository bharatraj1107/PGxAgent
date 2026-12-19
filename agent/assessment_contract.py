"""Strict PGx decision schema, separate from the historical fallback scorer."""
import json
import re
from pathlib import Path

from jsonschema import Draft7Validator

SCHEMA = json.loads((Path(__file__).resolve().parents[1] / "shared/assessment.schema.json").read_text(encoding="utf-8"))
SCHEMA_VERSION = "pgx-assessment.v1"
ACTIONS = tuple(SCHEMA["properties"]["action"]["enum"])
VALIDATOR = Draft7Validator(SCHEMA)
FENCE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.IGNORECASE | re.DOTALL)


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _invalid_constant(_value):
    raise ValueError("non-JSON number")


def strict_decision(text: str) -> tuple[dict | None, str | None]:
    """Accept a bare JSON object or exactly one terminal fenced JSON object."""
    matches = list(FENCE.finditer(text))
    if matches and (len(matches) != 1 or text[matches[-1].end():].strip()):
        return None, "ambiguous_json"
    try:
        payload = json.loads(
            matches[0][1] if matches else text,
            object_pairs_hook=_unique_object,
            parse_constant=_invalid_constant,
        )
    except (ValueError, RecursionError):
        return None, "invalid_json"
    if not VALIDATOR.is_valid(payload):
        return None, "schema_violation"
    return payload, None
