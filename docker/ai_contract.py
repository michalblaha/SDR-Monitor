"""Shared validation for untrusted AI output. No tool or shell commands are accepted."""

import math

from common import LEVELS

PROPERTIES = {
    "severity": {"type": "string", "enum": list(LEVELS)},
    "notify": {"type": "boolean"},
    "summary": {"type": "string"},
    "evidence": {"type": "array", "items": {"type": "string"}},
    "uncertainty": {"type": "string"},
    "recommendation": {"type": "string"},
    "rescan_mhz": {"type": ["number", "null"]},
}
SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": PROPERTIES,
    "required": list(PROPERTIES),
}


def validate(result):
    if not isinstance(result, dict) or set(result) != set(PROPERTIES):
        raise ValueError("Chybí pole výsledku nebo výsledek obsahuje další pole")
    if result["severity"] not in LEVELS or type(result["notify"]) is not bool:
        raise ValueError("Neplatná závažnost")
    if not isinstance(result["evidence"], list) or not 1 <= len(result["evidence"]) <= 12:
        raise ValueError("Neplatné důkazy")
    for value in [
        result["summary"],
        result["uncertainty"],
        result["recommendation"],
        *result["evidence"],
    ]:
        if not isinstance(value, str) or not value.strip() or len(value) > 1600:
            raise ValueError("Neplatný text")
    freq = result["rescan_mhz"]
    if freq is not None and (
        type(freq) not in (int, float) or not math.isfinite(freq) or not 1 <= freq < 6000
    ):
        raise ValueError("Frekvence mimo povolené meze")
    if result["notify"] and result["severity"] not in ("high", "critical"):
        raise ValueError("Požadavek na oznámení s nízkou závažností")
    return result
