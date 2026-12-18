"""Conditions: when a mapping entry applies.

A condition is a small JSON expression, never code. The fill engine fills the
field only when the condition holds and leaves it blank otherwise.

    {"path": "practice.arrangement", "op": "in", "value": ["private_only", "private_and_reassign"]}
    {"all": [{"path": "billing_agency", "op": "exists"}, {"not": {"path": "self_managed", "op": "truthy"}}]}

Ops:
    exists      the path resolves to something other than null
    non_empty   exists and is not "", [] or {}
    truthy      Python truthiness of the value
    eq / ne     equal / not equal to ``value``
    in          value at path is one of ``value`` (a list)
    len_gt      a list at path is longer than ``value`` (an integer)

``[i]`` in a path means the current repeat slot, the same as in a source path.
"""

from __future__ import annotations

from typing import Any

import jsonschema

from formpilot.schema.paths import get

OPS = ("exists", "non_empty", "truthy", "eq", "ne", "in", "len_gt")

CONDITION_SCHEMA: dict = {
    "$defs": {
        "condition": {
            "oneOf": [
                {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["path", "op"],
                    "properties": {
                        "path": {"type": "string", "minLength": 1},
                        "op": {"enum": list(OPS)},
                        "value": {},
                    },
                },
                {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["all"],
                    "properties": {
                        "all": {
                            "type": "array",
                            "minItems": 1,
                            "items": {"$ref": "#/$defs/condition"},
                        }
                    },
                },
                {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["any"],
                    "properties": {
                        "any": {
                            "type": "array",
                            "minItems": 1,
                            "items": {"$ref": "#/$defs/condition"},
                        }
                    },
                },
                {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["not"],
                    "properties": {"not": {"$ref": "#/$defs/condition"}},
                },
            ]
        }
    },
    "$ref": "#/$defs/condition",
}


class ConditionError(ValueError):
    pass


def check_condition(cond: dict) -> list[str]:
    """Structural problems with ``cond`` (empty list when it is well formed)."""
    validator = jsonschema.Draft202012Validator(CONDITION_SCHEMA)
    errors = [e.message for e in validator.iter_errors(cond)]
    if errors:
        return [f"condition: {m}" for m in errors[:3]]
    out: list[str] = []
    for leaf in condition_leaves(cond):
        op, has_value = leaf["op"], "value" in leaf
        if op in ("eq", "ne", "in", "len_gt") and not has_value:
            out.append(f"condition op {op!r} needs a value")
        if op == "in" and has_value and not isinstance(leaf["value"], list):
            out.append("condition op 'in' needs a list value")
        if op == "len_gt" and has_value and not isinstance(leaf["value"], int):
            out.append("condition op 'len_gt' needs an integer value")
    return out


def condition_leaves(cond: dict) -> list[dict]:
    """The ``{"path", "op"}`` tests inside a condition, in order."""
    if "path" in cond:
        return [cond]
    if "not" in cond:
        return condition_leaves(cond["not"])
    return [leaf for c in cond.get("all", cond.get("any", [])) for leaf in condition_leaves(c)]


def evaluate(cond: dict | None, profile: dict, slot: int | None = None) -> bool:
    """True when ``cond`` holds for ``profile`` (no condition always holds)."""
    if cond is None:
        return True
    if "all" in cond:
        return all(evaluate(c, profile, slot) for c in cond["all"])
    if "any" in cond:
        return any(evaluate(c, profile, slot) for c in cond["any"])
    if "not" in cond:
        return not evaluate(cond["not"], profile, slot)
    value = get(profile, cond["path"], slot)
    return _test(cond["op"], value, cond.get("value"))


def _test(op: str, value: Any, expected: Any) -> bool:
    if op == "exists":
        return value is not None
    if op == "non_empty":
        return value not in (None, "", [], {})
    if op == "truthy":
        return bool(value)
    if op == "eq":
        return value == expected
    if op == "ne":
        return value != expected
    if op == "in":
        return value in expected
    if op == "len_gt":
        return isinstance(value, list) and len(value) > expected
    raise ConditionError(f"unknown op {op!r}")
