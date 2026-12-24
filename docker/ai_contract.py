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


# The model can select numerical parameters only. File selection belongs to the user.
RAW_FIELDS = {
    "fft": {"type": "integer", "enum": [256, 1024, 4096, 16384]},
    "segments": {"type": "integer", "enum": [1, 4, 8, 16]},
    "center_hz": {"type": "integer"},
    "span_hz": {"type": "integer"},
}
RAW_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": RAW_FIELDS,
    "required": list(RAW_FIELDS),
}
DEFAULT_PLAN = dict(fft=4096, segments=8, center_hz=0, span_hz=0)


def validate_plan(plan):
    if (
        not isinstance(plan, dict)
        or set(plan) != set(RAW_FIELDS)
        or not all(type(v) is int for v in plan.values())
        or any(plan[k] not in RAW_FIELDS[k]["enum"] for k in ("fft", "segments"))
        or not 0 <= plan["center_hz"] <= 100_000_000_000
        or not 0 <= plan["span_hz"] <= 100_000_000
    ):
        raise ValueError("Chybná volba výpočtu RAW")
    return plan
