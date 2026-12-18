"""Mappings: the reviewed, deterministic recipe for filling a form.

Shared by the compiler (which proposes one) and the fill engine (which applies
one). Must never import the Anthropic SDK.
"""

from formpilot.mapping.conditions import check_condition, evaluate
from formpilot.mapping.model import Binding, Mapping, MappingEntry
from formpilot.mapping.validate import (
    all_scopes,
    build_binding,
    build_entry,
    missing_entry,
    scope_of,
    template_fields,
)

__all__ = [
    "Binding",
    "Mapping",
    "MappingEntry",
    "all_scopes",
    "build_binding",
    "build_entry",
    "check_condition",
    "evaluate",
    "missing_entry",
    "scope_of",
    "template_fields",
]
