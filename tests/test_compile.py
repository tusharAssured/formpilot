import json
from dataclasses import replace

import anthropic
import httpx2
import pytest
from sqlalchemy.orm import Session

from formpilot.compile import OUTPUT_SCHEMA, CompilePrompts, compile_form, plan_chunks
from formpilot.compile.compiler import select_chunks
from formpilot.compile.prompts import Prompt, load_prompt
from formpilot.config import Settings
from formpilot.costs import Usage, estimate_cost
from formpilot.db import (
    ApiCallRow,
    connect,
    finish_mapping,
    load_mapping,
    log_call,
    start_mapping,
    upsert_form,
)
from formpilot.mapping import template_fields
from formpilot.transforms import CATALOG
from tests.conftest import CMS_855I, EDGE_CASE
from tests.fakes.anthropic_client import (
    FakeClient,
    Reply,
    blank_everything,
    entry,
    requested_fields,
)

SETTINGS = Settings(workers=3)


def edge_answers(request: dict) -> Reply:
    """What a good compile of the edge-case form looks like."""
    by_field = {
        "id_first": entry("id_first", "path", path="identity.name.first"),
        "id_last": entry("id_last", "path", path="identity.name.last"),
        "dob_mm": entry(
            "dob_mm",
            "path",
            path="identity.date_of_birth",
            transform="date_format",
            params_json='{"format": "MM"}',
        ),
        "dob_dd": entry(
            "dob_dd",
            "path",
            path="identity.date_of_birth",
            transform="date_format",
            params_json='{"format": "DD"}',
        ),
        "dob_yyyy": entry(
            "dob_yyyy",
            "path",
            path="identity.date_of_birth",
            transform="date_format",
            params_json='{"format": "YYYY"}',
        ),
        "ssn": entry("ssn", "path", path="identity.ssn", transform="digits"),
        "practice_name": entry(
            "practice_name",
            "path",
            path="practice.legal_business_name",
            transform="truncate",
            params_json='{"max_len": 20}',
        ),
        "billing_same": entry("billing_same", "constant", constant="false"),
        "lic_number_1": entry("lic_number_1", "path", path="licenses[i].number"),
        "lic_state_1": entry("lic_state_1", "path", path="licenses[i].state"),
        "adverse_yes": entry(
            "adverse_yes",
            "path",
            path="adverse_history.has_any",
            transform="checkbox_equals",
            params_json='{"equals": true}',
        ),
        "adverse_no": entry(
            "adverse_no",
            "path",
            path="adverse_history.has_any",
            transform="checkbox_equals",
            params_json='{"equals": false}',
        ),
        "adv_action_1": entry(
            "adv_action_1",
            "path",
            path="adverse_history.items[i].action",
            condition_json='{"path": "adverse_history.has_any", "op": "truthy"}',
        ),
    }
    fields = requested_fields(request)
    scopes = {f.get("scope") for f in fields} - {None}
    arrays = {"2#table1": "licenses", "3#table1": "adverse_history.items", "2": ""}
    return Reply(
        entries=[by_field.get(f["field"], entry(f["field"])) for f in fields],
        bindings=[
            {"scope": s, "array_path": arrays[s], "rationale": "test"} for s in sorted(scopes)
        ],
    )


@pytest.fixture(scope="module")
def edge_compile(edge):
    client = FakeClient(edge_answers)
    result = compile_form(edge, EDGE_CASE.read_bytes(), client, SETTINGS, form_name="edge-case")
    return client, result


# --------------------------------------------------------------------------- planning


def test_cms_parts_cover_every_template_field_once(cms):
    chunks = plan_chunks(cms)
    names = [f.name for c in chunks for f in c.fields]
    assert len(names) == len(set(names))
    assert set(names) == {f.name for f in template_fields(cms)}
    assert 10 <= len(chunks) <= 16
    for c in chunks:
        assert len({u.split("/")[0] for u in c.sections}) == 1, (
            "a part never spans numbered sections"
        )
    scopes = [s for c in chunks for s in c.scopes]
    assert sorted(scopes) == sorted({*scopes}), "each scope is asked for once"
    assert {"4/B", "4/F", "6", "4/E#table1", "4/F#blocks(a,b)"} <= set(scopes)


def test_select_chunks(cms):
    chunks = plan_chunks(cms)
    assert [c.chunk_id for c in select_chunks(chunks, ["4/B"])] == ["4,4/A,4/B,4/C"]
    assert len(select_chunks(chunks, ["2"])) >= 2
    assert select_chunks(chunks, None) == chunks
    assert select_chunks(chunks, ["99"]) == []


# --------------------------------------------------------------------------- prompts


def test_prompts_are_versioned_files():
    p = load_prompt("compile_system")
    assert p.version >= 1 and p.label.startswith("compile_system.v")
    with pytest.raises(FileNotFoundError):
        load_prompt("compile_system", version=999)
    v = CompilePrompts.load().version
    assert v.count("@") == 3 and "compile_section.v" in v


def test_missing_placeholder_is_an_error():
    with pytest.raises(KeyError):
        Prompt("x", 1, "hello $name").render()


# --------------------------------------------------------------------------- requests


def test_request_shape(edge_compile):
    client, _ = edge_compile
    r = client.requests[0]
    assert r["model"] == "claude-opus-5-5"
    assert r["output_config"]["effort"] == "high"
    assert r["output_config"]["format"] == {"type": "json_schema", "schema": OUTPUT_SCHEMA}
    assert r["fallbacks"] == "default" and r["betas"] == ["server-side-fallback-2026-07-01"]
    assert "tool_choice" not in r and "tools" not in r  # forced tool_choice 400s on Opus 5.5
    assert "thinking" not in r  # adaptive by default; it can't be disabled on Opus 5.5

    assert r["system"][0]["cache_control"] == {"type": "ephemeral"}
    doc, form_text, section = r["messages"][0]["content"]
    assert doc["type"] == "document" and doc["source"]["media_type"] == "application/pdf"
    assert form_text["cache_control"] == {"type": "ephemeral"}
    assert "cache_control" not in section
    assert "Map part" in section["text"]


def test_cached_prefix_is_identical_across_parts(edge_compile):
    client, _ = edge_compile
    assert len(client.requests) == 3
    prefixes = {
        json.dumps(
            [r["system"], r["messages"][0]["content"][:2], r["output_config"]], sort_keys=True
        )
        for r in client.requests
    }
    assert len(prefixes) == 1
    assert len({r["messages"][0]["content"][2]["text"] for r in client.requests}) == 3


def test_one_hour_cache_option(edge):
    client = FakeClient(blank_everything)
    compile_form(
        edge, b"%PDF", client, replace(SETTINGS, cache_ttl="1h"), form_name="e", only=["3"]
    )
    assert client.requests[0]["system"][0]["cache_control"] == {"type": "ephemeral", "ttl": "1h"}


def test_output_schema_is_strict():
    """Structured outputs need every object closed and every property required."""

    def walk(node):
        if node.get("type") == "object":
            assert node["additionalProperties"] is False
            assert set(node["required"]) == set(node["properties"])
        for child in node.get("properties", {}).values():
            walk(child)
        if "items" in node:
            walk(node["items"])

    walk(OUTPUT_SCHEMA)
    enum = OUTPUT_SCHEMA["properties"]["entries"]["items"]["properties"]["transform"]["enum"]
    assert set(enum) == {"", *CATALOG}


# --------------------------------------------------------------------------- results


def test_good_compile(edge, edge_compile):
    _, result = edge_compile
    m = result.mapping
    assert m.form_fingerprint == edge.fingerprint
    assert list(m.entries) == [f.name for f in template_fields(edge)]
    assert m.summary() == {"ok": len(m.entries), "invalid": 0, "missing": 0}, [
        (e.field, e.errors) for e in m.entries.values() if e.errors
    ]
    assert m.bindings["2#table1"].array_path == "licenses"
    assert m.bindings["3#table1"].array_path == "adverse_history.items"
    assert "2" not in m.bindings  # every field of section 2 sits in its table group
    assert m.entries["dob_mm"].params == {"format": "MM"}
    assert m.entries["billing_same"].constant is False
    assert m.entries["adv_action_1"].condition == {
        "path": "adverse_history.has_any",
        "op": "truthy",
    }
    assert m.prompt_version == CompilePrompts.load().version
    assert m.notes == []


def test_call_records_and_cost(edge_compile):
    _, result = edge_compile
    calls = result.calls
    assert [c.purpose for c in calls] == ["compile"] * 3
    first, *rest = calls
    assert first.usage.cache_write_tokens == 70000 and first.usage.cache_read_tokens == 0
    assert all(c.usage.cache_read_tokens == 70000 for c in rest)
    # 900 in * $4 + 70000 write * $5 + 4000 out * $20, per million
    assert first.est_cost_usd == pytest.approx((900 * 4 + 70000 * 5 + 4000 * 20) / 1e6)
    assert rest[0].est_cost_usd == pytest.approx((900 * 4 + 70000 * 0.2 + 4000 * 20) / 1e6)
    assert result.total_cost == pytest.approx(sum(c.est_cost_usd for c in calls), abs=1e-4)
    assert all(c.request_id == "req_fake" and c.error is None for c in calls)


def test_cost_of_unknown_model_is_none():
    assert estimate_cost("some-other-model", Usage(input_tokens=10)) is None


def test_failures_become_missing_entries(edge):
    def flaky(request):
        names = [f["field"] for f in requested_fields(request)]
        if "ssn" in names:
            return Reply(stop_reason="refusal")
        if "lic_number_1" in names:
            return Reply(text="{not json")
        reply = edge_answers(request)
        reply.entries = [e for e in reply.entries if e["field"] != "adv_date_1"]  # omitted
        reply.entries.append(entry("id_first"))  # not in this part
        return reply

    result = compile_form(edge, b"%PDF", FakeClient(flaky), SETTINGS, form_name="e")
    m = result.mapping
    assert m.entries["ssn"].status == "missing"
    assert "declined" in m.entries["ssn"].errors[0]
    assert m.entries["lic_state_1"].status == "missing"
    assert "not valid JSON" in m.entries["lic_state_1"].errors[0]
    assert m.bindings["2#table1"].status == "missing"
    assert m.entries["adv_date_1"].errors == ["not returned by the model"]
    assert m.entries["adverse_yes"].status == "ok"
    assert any("not a field in this part" in n for n in m.notes)
    assert sum("call failed" in n for n in m.notes) == 2


def test_cut_off_answer(edge):
    result = compile_form(
        edge,
        b"%PDF",
        FakeClient(lambda r: Reply(stop_reason="max_tokens")),
        SETTINGS,
        form_name="e",
        only=["3"],
    )
    assert result.calls[0].error == "the answer was cut off at max_tokens"
    assert {e.status for e in result.mapping.entries.values()} == {"missing"}


def test_api_error_is_recorded_not_raised(edge):
    def boom(request):
        raise anthropic.APIConnectionError(
            request=httpx2.Request("POST", "https://api.anthropic.com")
        )

    result = compile_form(edge, b"%PDF", FakeClient(boom), SETTINGS, form_name="e", only=["3"])
    assert "APIConnectionError" in result.calls[0].error


def test_model_may_bind_a_section_without_copy_instruction(cms):
    """CMS-855I says to copy "the applicable section as needed": 2/B for extra licenses."""

    def answers(request):
        fields = requested_fields(request)
        reply = blank_everything(request)
        if any(f["section"] == "2/B" for f in fields):
            lic = next(f["field"] for f in fields if f["section"] == "2/B" and f["type"] == "text")
            reply.entries = [
                entry(f["field"], "path", path="licenses[i].number")
                if f["field"] == lic
                else entry(f["field"])
                for f in fields
            ]
            reply.bindings.append(
                {"scope": "2/B", "array_path": "licenses", "rationale": "copy as needed"}
            )
            reply.bindings.append(
                {"scope": "4/B", "array_path": "practice_locations", "rationale": "wrong part"}
            )
        return reply

    result = compile_form(
        cms, b"%PDF", FakeClient(answers), SETTINGS, form_name="cms", only=["2/B"]
    )
    m = result.mapping
    assert m.bindings["2/B"].array_path == "licenses"
    assert "4/B" not in m.bindings
    lic = next(e for e in m.entries.values() if e.path == "licenses[i].number")
    assert lic.status == "ok", lic.errors
    assert any("unknown scope '4/B'" in n for n in m.notes)
    assert "partial compile" in m.notes[-1]


def test_full_cms_compile_with_blank_answers(cms):
    client = FakeClient(blank_everything)
    result = compile_form(cms, CMS_855I.read_bytes(), client, SETTINGS, form_name="cms-855i")
    assert len(client.requests) == len(plan_chunks(cms))
    assert result.mapping.summary()["ok"] == len(template_fields(cms))


# --------------------------------------------------------------------------- database


def test_database_round_trip(edge, edge_compile):
    _, result = edge_compile
    engine = connect(":memory:")
    with Session(engine) as s:
        form_row = upsert_form(s, edge, EDGE_CASE, "edge-case")
        assert upsert_form(s, edge, EDGE_CASE, "again").id == form_row.id
        row = start_mapping(s, form_row, "claude-opus-5-5", result.mapping.prompt_version)
        assert row.status == "compiling" and row.version == 1
        for record in result.calls:
            log_call(s, record, row.id)
        finish_mapping(s, row, result.mapping)
        s.commit()
        assert row.status == "draft"
        assert row.content_hash == result.mapping.content_hash()
        assert start_mapping(s, form_row, "m", "p").version == 2
        assert load_mapping(s, row.id) == result.mapping
        calls = s.query(ApiCallRow).all()
        assert len(calls) == 3 and all(c.mapping_id == row.id for c in calls)
        assert calls[0].cache_write_tokens == 70000 and calls[1].cache_read_tokens == 70000


def test_all_missing_marks_the_mapping_failed(edge):
    result = compile_form(
        edge, b"%PDF", FakeClient(lambda r: Reply(stop_reason="refusal")), SETTINGS, form_name="e"
    )
    with Session(connect(":memory:")) as s:
        row = start_mapping(s, upsert_form(s, edge, EDGE_CASE, "e"), "m", "p")
        assert finish_mapping(s, row, result.mapping).status == "failed"
