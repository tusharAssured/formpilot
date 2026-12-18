"""Check a proposed mapping against the form, the profile schema and the transform library.

Nothing Claude proposes is trusted. Every entry is checked here, and anything
that fails becomes ``status="invalid"`` with the reasons attached: it is shown
to the reviewer and never executed.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from functools import cache

from formpilot.extract.models import FormField, FormStructure
from formpilot.mapping.conditions import check_condition, condition_leaves
from formpilot.mapping.model import SOURCES, Binding, MappingEntry
from formpilot.schema import provider_schema
from formpilot.schema.paths import PathError, parse, schema_paths
from formpilot.transforms import CATALOG, TransformError, validate_params

CHECKBOX_TYPES = ("checkbox",)
CHOICE_TYPES = ("radio", "combobox", "listbox")


@cache
def known_paths() -> frozenset[str]:
    return frozenset(schema_paths(provider_schema()))


# --------------------------------------------------------------------------- scopes


def template_fields(form: FormStructure) -> list[FormField]:
    """Fields that get their own entry: everything except slots 2..N of repeat groups.

    Later slots reuse the slot-1 entry of the same role, with ``[i]`` advanced.
    """
    return [f for f in form.fields if f.group_id is None or f.slot_index == 1]


def scope_of(form: FormStructure, f: FormField, extra_scopes: Iterable[str] = ()) -> str | None:
    """The repeat scope a field belongs to: its group, else its nearest copyable section.

    ``extra_scopes`` adds sections bound by the mapping although the form gives
    them no copy instruction of their own (CMS-855I's general instruction says
    to copy "the applicable section as needed", e.g. for a second license).
    """
    if f.group_id:
        return f.group_id
    copyable = {s.path for s in form.sections if s.copyable} | set(extra_scopes)
    parts = f.section_path.split("/") if f.section_path else []
    for n in range(len(parts), 0, -1):
        candidate = "/".join(parts[:n])
        if candidate in copyable:
            return candidate
    return None


def all_scopes(form: FormStructure) -> list[str]:
    """Every scope on the form: repeat groups first, then copyable sections."""
    return [g.group_id for g in form.repeat_groups] + [s.path for s in form.sections if s.copyable]


# --------------------------------------------------------------------------- paths


def _schema_form(path: str) -> str:
    """``reassignments[0].npi`` -> ``reassignments[i].npi`` for lookup in the schema."""
    return re.sub(r"\[\d+\]", "[i]", path)


def check_path(path: str, array_path: str | None) -> list[str]:
    """Problems with a source or condition path for a field whose scope walks ``array_path``."""
    try:
        parts = parse(path)
    except PathError as e:
        return [str(e)]
    if _schema_form(path) not in known_paths():
        return [f"path {path!r} is not in the provider schema"]
    if parts.count("i") > 1:
        return [f"path {path!r} has more than one [i]"]
    if "i" in parts:
        if not array_path:
            return [f"path {path!r} uses [i] but this field is not in a repeated scope"]
        if not path.startswith(array_path + "[i]"):
            return [f"path {path!r} uses [i] but the scope walks {array_path!r}"]
    return []


def check_array_path(array_path: str) -> list[str]:
    try:
        parse(array_path)
    except PathError as e:
        return [str(e)]
    if "[i]" in array_path:
        return [f"array path {array_path!r} must not contain [i]; use a literal index"]
    prefix = _schema_form(array_path) + "[i]"
    if not any(p == prefix or p.startswith(prefix + ".") for p in known_paths()):
        return [f"{array_path!r} is not an array in the provider schema"]
    return []


# --------------------------------------------------------------------------- bindings


def build_binding(raw: dict, expected_scopes: set[str]) -> Binding:
    scope = raw.get("scope", "")
    array_path = raw.get("array_path") or None
    b = Binding(scope=scope, array_path=array_path, rationale=raw.get("rationale", ""))
    if scope not in expected_scopes:
        b.errors.append(f"unknown scope {scope!r}")
    if array_path:
        b.errors += check_array_path(array_path)
    if b.errors:
        b.status = "invalid"
    return b


# --------------------------------------------------------------------------- entries


def build_entry(
    raw: dict,
    form: FormStructure,
    bindings: dict[str, Binding],
) -> MappingEntry:
    """Turn one raw model entry into a checked MappingEntry."""
    name = raw.get("field", "")
    e = MappingEntry(
        field=name,
        source=raw.get("source", "blank"),
        path=raw.get("path") or None,
        paths=[p for p in raw.get("paths") or [] if p],
        same_as=raw.get("same_as") or None,
        constant=raw.get("constant") if raw.get("constant") not in (None, "") else None,
        transform=raw.get("transform") or None,
        confidence=max(0.0, min(1.0, float(raw.get("confidence") or 0.0))),
        rationale=raw.get("rationale", ""),
    )
    errs = e.errors

    e.params = _json_object(raw.get("params_json"), "params_json", errs) or {}
    e.condition = _json_object(raw.get("condition_json"), "condition_json", errs)

    try:
        f = form.field(name)
    except KeyError:
        errs.append(f"no field named {name!r} on this form")
        e.status = "invalid"
        return e

    scope = scope_of(form, f, bindings)
    binding = bindings.get(scope) if scope else None
    array_path = binding.array_path if binding and binding.status == "ok" else None

    if e.source not in SOURCES:
        errs.append(f"unknown source {e.source!r}")
    elif e.source == "blank":
        e.path, e.paths, e.same_as, e.constant, e.transform, e.params = (
            None,
            [],
            None,
            None,
            None,
            {},
        )
    elif e.source == "path":
        if not e.path:
            errs.append("source 'path' needs a path")
        else:
            errs += check_path(e.path, array_path)
    elif e.source == "paths":
        if not e.paths:
            errs.append("source 'paths' needs at least one path")
        for p in e.paths:
            errs += check_path(p, array_path)
        if e.transform != "concat":
            errs.append("source 'paths' must use the concat transform")
    elif e.source == "same_as":
        if not e.same_as:
            errs.append("source 'same_as' needs a field name")
        elif e.same_as == name:
            errs.append("a field cannot be the same as itself")
        else:
            try:
                form.field(e.same_as)
            except KeyError:
                errs.append(f"same_as refers to unknown field {e.same_as!r}")
    elif e.source == "constant":
        errs += _check_constant(e, f)

    if e.source in ("path", "paths", "same_as"):
        errs += _check_transform(e, f)
    elif e.source == "constant" and e.transform:
        errs.append("constants take no transform")

    if e.condition is not None:
        cond_errs = check_condition(e.condition)
        if not cond_errs:
            for leaf in condition_leaves(e.condition):
                cond_errs += check_path(leaf["path"], array_path)
        errs += cond_errs

    if errs:
        e.status = "invalid"
    return e


def missing_entry(name: str, reason: str) -> MappingEntry:
    return MappingEntry(field=name, status="missing", errors=[reason])


def _json_object(text: str | None, label: str, errs: list[str]) -> dict | None:
    if text in (None, "", "null"):
        return None
    try:
        value = json.loads(text)
    except json.JSONDecodeError as exc:
        errs.append(f"{label} is not valid JSON: {exc.msg}")
        return None
    if value is None:
        return None
    if not isinstance(value, dict):
        errs.append(f"{label} must be a JSON object")
        return None
    return value


def _check_constant(e: MappingEntry, f: FormField) -> list[str]:
    value = str(e.constant if e.constant is not None else "")
    if f.type in CHECKBOX_TYPES:
        if value.lower() not in ("true", "false"):
            return [f"checkbox constant must be 'true' or 'false', got {value!r}"]
        e.constant = value.lower() == "true"
        return []
    if f.type in CHOICE_TYPES and f.options and value not in f.options:
        return [f"{value!r} is not one of the field's options {f.options}"]
    if f.type == "signature":
        return ["signature fields must be blank"]
    e.constant = value
    return []


def _check_transform(e: MappingEntry, f: FormField) -> list[str]:
    name = e.transform or "as_is"
    if name not in CATALOG:
        return [f"unknown transform {name!r}"]
    try:
        e.params = validate_params(name, e.params)
    except TransformError as exc:
        return [str(exc)]
    output = CATALOG[name].output
    if f.type in CHECKBOX_TYPES and output != "checkbox":
        return [f"checkbox field needs a checkbox_* transform, not {name!r}"]
    if f.type not in CHECKBOX_TYPES and output == "checkbox":
        return [f"{name!r} produces a checkbox value but {f.name} is a {f.type} field"]
    if f.type == "signature":
        return ["signature fields must be blank"]
    return []
