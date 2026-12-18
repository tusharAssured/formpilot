import json

import pytest

from formpilot.mapping import (
    Binding,
    Mapping,
    MappingEntry,
    all_scopes,
    build_binding,
    build_entry,
    check_condition,
    evaluate,
    scope_of,
    template_fields,
)
from tests.fakes.anthropic_client import entry

PROFILE = {
    "identity": {"name": {"first": "Avery"}, "ssn": "900-00-0001"},
    "licenses": [{"state": "OR"}, {"state": "WA"}],
    "practice": {"arrangement": "private_only"},
    "billing_agency": None,
}


# --------------------------------------------------------------------------- conditions


@pytest.mark.parametrize(
    "cond, expected",
    [
        (None, True),
        ({"path": "identity.name.first", "op": "exists"}, True),
        ({"path": "billing_agency", "op": "exists"}, False),
        ({"path": "licenses", "op": "non_empty"}, True),
        ({"path": "licenses", "op": "len_gt", "value": 1}, True),
        ({"path": "licenses", "op": "len_gt", "value": 2}, False),
        ({"path": "practice.arrangement", "op": "eq", "value": "private_only"}, True),
        ({"path": "practice.arrangement", "op": "ne", "value": "private_only"}, False),
        ({"path": "practice.arrangement", "op": "in", "value": ["reassign_all"]}, False),
        ({"not": {"path": "billing_agency", "op": "truthy"}}, True),
        (
            {
                "all": [
                    {"path": "licenses", "op": "non_empty"},
                    {"path": "billing_agency", "op": "exists"},
                ]
            },
            False,
        ),
        (
            {
                "any": [
                    {"path": "licenses", "op": "non_empty"},
                    {"path": "billing_agency", "op": "exists"},
                ]
            },
            True,
        ),
    ],
)
def test_evaluate(cond, expected):
    assert evaluate(cond, PROFILE) is expected


def test_evaluate_uses_the_slot():
    cond = {"path": "licenses[i].state", "op": "eq", "value": "WA"}
    assert [evaluate(cond, PROFILE, slot) for slot in (0, 1, 2)] == [False, True, False]


@pytest.mark.parametrize(
    "cond, problem",
    [
        ({"path": "x", "op": "nope"}, "condition"),
        ({"path": "x", "op": "eq"}, "needs a value"),
        ({"path": "x", "op": "in", "value": "a"}, "list value"),
        ({"path": "x", "op": "len_gt", "value": "2"}, "integer"),
        ({"all": []}, "condition"),
        ({"path": "x", "op": "exists", "extra": 1}, "condition"),
    ],
)
def test_check_condition_rejects(cond, problem):
    errors = check_condition(cond)
    assert errors and problem in errors[0]


# --------------------------------------------------------------------------- scopes


def test_template_fields_skip_later_slots(edge):
    names = {f.name for f in template_fields(edge)}
    assert {"lic_number_1", "adv_action_1", "id_first"} <= names
    assert not names & {"lic_number_2", "lic_state_3", "adv_date_2"}


def test_scopes(edge, cms):
    assert scope_of(edge, edge.field("lic_state_1")) == "2#table1"
    assert scope_of(edge, edge.field("id_first")) is None
    assert all_scopes(edge) == ["2#table1", "3#table1", "2"]
    # CMS-855I: practice location fields sit in the copyable section 4/B
    f = next(f for f in cms.fields if f.section_path.startswith("4/B") and not f.group_id)
    assert scope_of(cms, f) == "4/B"
    # A section bound by the mapping becomes a scope even without a copy instruction
    lic = next(f for f in cms.fields if f.section_path == "2/B")
    assert scope_of(cms, lic) is None
    assert scope_of(cms, lic, {"2/B"}) == "2/B"


# --------------------------------------------------------------------------- entries


def _entry(form, raw, bindings=None):
    return build_entry(raw, form, bindings or {})


def test_valid_path_entry_with_transform(edge):
    e = _entry(
        edge,
        entry(
            "dob_mm",
            "path",
            path="identity.date_of_birth",
            transform="date_format",
            params_json='{"format": "MM"}',
        ),
    )
    assert e.status == "ok", e.errors
    assert e.params == {"format": "MM"}
    assert e.condition is None


def test_repeat_path_needs_a_binding(edge):
    raw = entry("lic_state_1", "path", path="licenses[i].state")
    assert _entry(edge, raw).status == "invalid"
    bound = {"2#table1": Binding("2#table1", "licenses")}
    assert _entry(edge, raw, bound).status == "ok"
    wrong = {"2#table1": Binding("2#table1", "adverse_history.items")}
    e = _entry(edge, raw, wrong)
    assert e.status == "invalid" and "walks 'adverse_history.items'" in e.errors[0]


def test_literal_index_outside_a_scope_is_fine(edge):
    e = _entry(edge, entry("practice_name", "path", path="licenses[0].number"))
    assert e.status == "ok", e.errors


@pytest.mark.parametrize(
    "raw, problem",
    [
        (entry("nope", "path", path="identity.ssn"), "no field named"),
        (entry("ssn", "path", path="identity.social"), "not in the provider schema"),
        (entry("ssn", "path", path="identity..ssn"), "empty segment"),
        (entry("ssn", "path"), "needs a path"),
        (entry("ssn", "path", path="identity.ssn", transform="nonexistent"), "unknown transform"),
        (
            entry(
                "ssn", "path", path="identity.ssn", transform="split", params_json='{"bogus": 1}'
            ),
            "invalid params",
        ),
        (entry("ssn", "path", path="identity.ssn", params_json="{not json"), "not valid JSON"),
        (entry("ssn", "path", path="identity.ssn", params_json="[1]"), "must be a JSON object"),
        (entry("billing_same", "path", path="billing_agency"), "needs a checkbox_* transform"),
        (
            entry("ssn", "path", path="identity.ssn", transform="checkbox_present"),
            "produces a checkbox value",
        ),
        (entry("billing_same", "constant", constant="yes"), "'true' or 'false'"),
        (entry("practice_state", "constant", constant="ZZ"), "not one of the field's options"),
        (entry("ssn", "constant", constant="1", transform="upper"), "constants take no transform"),
        (entry("ssn", "same_as", same_as="ssn"), "same as itself"),
        (entry("ssn", "same_as", same_as="ghost"), "unknown field"),
        (entry("ssn", "paths", paths=["identity.ssn"]), "concat"),
        (
            entry(
                "ssn",
                "path",
                path="identity.ssn",
                condition_json='{"path": "nope.x", "op": "exists"}',
            ),
            "not in the provider schema",
        ),
        (entry("ssn", "teleport"), "unknown source"),
    ],
)
def test_invalid_entries(edge, raw, problem):
    e = _entry(edge, raw)
    assert e.status == "invalid"
    assert any(problem in err for err in e.errors), e.errors


def test_checkbox_constant_becomes_bool(edge):
    e = _entry(edge, entry("billing_same", "constant", constant="TRUE"))
    assert e.status == "ok" and e.constant is True


def test_blank_drops_everything_else(edge):
    e = _entry(edge, entry("ssn", "blank", path="identity.ssn", transform="digits"))
    assert e.status == "ok" and e.path is None and e.transform is None


def test_confidence_is_clamped(edge):
    assert _entry(edge, entry("ssn", confidence=7)).confidence == 1.0


def test_bindings():
    assert (
        build_binding({"scope": "4/B", "array_path": "practice_locations"}, {"4/B"}).status == "ok"
    )
    assert build_binding({"scope": "4/B", "array_path": ""}, {"4/B"}).array_path is None
    assert build_binding({"scope": "9/Z", "array_path": "licenses"}, {"4/B"}).status == "invalid"
    assert (
        build_binding({"scope": "4/B", "array_path": "identity.name"}, {"4/B"}).status == "invalid"
    )
    assert build_binding({"scope": "4/B", "array_path": "licenses[i]"}, {"4/B"}).status == "invalid"
    nested = build_binding(
        {"scope": "x", "array_path": "reassignments[0].practice_locations"}, {"x"}
    )
    assert nested.status == "ok", nested.errors


# --------------------------------------------------------------------------- mapping


def test_content_hash_ignores_rationale_and_review_state():
    a = Mapping(
        "f", "v1:x", {"a": MappingEntry("a", "path", path="identity.ssn", rationale="one")}, {}
    )
    b = Mapping(
        "f",
        "v1:x",
        {"a": MappingEntry("a", "path", path="identity.ssn", rationale="two", confidence=0.1)},
        {},
    )
    c = Mapping("f", "v1:x", {"a": MappingEntry("a", "path", path="identity.npi")}, {})
    assert a.content_hash() == b.content_hash() != c.content_hash()


def test_mapping_json_round_trip():
    m = Mapping(
        "f",
        "v1:x",
        {
            "a": MappingEntry("a", "constant", constant=True),
            "b": MappingEntry("b", status="missing", errors=["x"]),
        },
        {"s": Binding("s", "licenses")},
        model="claude-opus-5-5",
        prompt_version="p",
        notes=["n"],
    )
    again = Mapping.from_dict(json.loads(m.to_json()))
    assert again == m
    assert again.summary() == {"ok": 1, "invalid": 0, "missing": 1}
