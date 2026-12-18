"""Compile a form into a draft mapping: one Claude request per part of the form.

    plan parts -> first part alone (writes the cache) -> the rest in parallel
    -> check every proposed entry -> assemble one draft Mapping

The result is only a draft. Nothing here is applied to a form until a person
approves it, and invalid entries never run.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from formpilot.compile.chunks import DEFAULT_TARGET, Chunk, plan_chunks
from formpilot.compile.client import CallResult, call_streaming
from formpilot.compile.request import (
    CompilePrompts,
    build_request,
    render_form,
    render_section,
    render_system,
)
from formpilot.config import Settings
from formpilot.costs import CallRecord
from formpilot.extract.models import FormStructure
from formpilot.mapping import (
    Binding,
    Mapping,
    MappingEntry,
    build_binding,
    build_entry,
    missing_entry,
    template_fields,
)


@dataclass
class ChunkReport:
    chunk: Chunk
    record: CallRecord
    entries: dict[str, MappingEntry] = field(default_factory=dict)
    bindings: dict[str, Binding] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.record.error is None


@dataclass
class CompileResult:
    mapping: Mapping
    reports: list[ChunkReport]

    @property
    def calls(self) -> list[CallRecord]:
        return [r.record for r in self.reports]

    @property
    def total_cost(self) -> float:
        return round(sum(c.est_cost_usd or 0.0 for c in self.calls), 4)


def select_chunks(chunks: list[Chunk], only: list[str] | None) -> list[Chunk]:
    """Keep parts that touch any of the given section prefixes (e.g. ``["2", "4/B"]``)."""
    if not only:
        return chunks

    def hit(unit: str) -> bool:
        return any(unit == o or unit.startswith(o + "/") or o.startswith(unit + "/") for o in only)

    return [c for c in chunks if any(hit(u) for u in c.sections)]


def compile_form(
    form: FormStructure,
    pdf_bytes: bytes,
    client,
    settings: Settings,
    *,
    form_name: str,
    only: list[str] | None = None,
    target: int = DEFAULT_TARGET,
    on_call: Callable[[CallRecord], None] | None = None,
    prompts: CompilePrompts | None = None,
) -> CompileResult:
    prompts = prompts or CompilePrompts.load()
    all_chunks = plan_chunks(form, target)
    chunks = select_chunks(all_chunks, only)
    system_text = render_system(prompts)
    form_text = render_form(prompts, form)

    def run(chunk: Chunk) -> ChunkReport:
        request = build_request(
            settings=settings,
            system_text=system_text,
            form_text=form_text,
            section_text=render_section(prompts, form, chunk, len(all_chunks)),
            pdf_bytes=pdf_bytes,
            pdf_title=form.title,
        )
        result = call_streaming(client, request, purpose="compile", label=chunk.chunk_id)
        return read_answer(form, chunk, result)

    reports: list[ChunkReport] = []

    def done(report: ChunkReport) -> None:
        reports.append(report)
        if on_call:
            on_call(report.record)

    if chunks:
        # The first call writes the cached prefix; the rest read it.
        done(run(chunks[0]))
        with ThreadPoolExecutor(max_workers=max(1, settings.workers)) as pool:
            for report in pool.map(run, chunks[1:]):
                done(report)

    reports.sort(key=lambda r: r.chunk.index)
    mapping = assemble(
        form, form_name, reports, settings.model, prompts.version, partial=bool(only)
    )
    return CompileResult(mapping, reports)


def read_answer(form: FormStructure, chunk: Chunk, result: CallResult) -> ChunkReport:
    """Check one part's answer and turn it into entries and bindings."""
    report = ChunkReport(chunk, result.record)
    expected = [f.name for f in chunk.fields]

    data = None
    if result.text is not None:
        try:
            data = json.loads(result.text)
        except json.JSONDecodeError as e:
            result.record.error = f"answer is not valid JSON: {e.msg}"

    if data is None:
        reason = result.record.error or "no answer"
        report.entries = {
            n: missing_entry(n, f"compile failed for this part: {reason}") for n in expected
        }
        report.bindings = {
            s: Binding(s, None, status="missing", errors=[reason]) for s in chunk.scopes
        }
        return report

    allowed = set(chunk.scopes) | chunk.bindable_sections(form)
    for raw in data.get("bindings", []):
        b = build_binding(raw, allowed)
        if b.scope in report.bindings:
            report.notes.append(f"duplicate binding for {b.scope!r} ignored")
            continue
        if b.scope not in allowed:
            report.notes.append(f"binding for unknown scope {b.scope!r} ignored")
            continue
        if b.scope not in chunk.scopes and not b.array_path:
            continue  # an optional section binding that binds nothing
        report.bindings[b.scope] = b
    for scope in chunk.scopes:
        if scope not in report.bindings:
            report.bindings[scope] = Binding(
                scope, None, status="missing", errors=["not returned by the model"]
            )

    wanted = set(expected)
    for raw in data.get("entries", []):
        name = raw.get("field", "")
        if name not in wanted:
            report.notes.append(f"entry for {name!r} ignored: not a field in this part")
            continue
        if name in report.entries:
            report.notes.append(f"duplicate entry for {name!r} ignored")
            continue
        report.entries[name] = build_entry(raw, form, report.bindings)
    for name in expected:
        if name not in report.entries:
            report.entries[name] = missing_entry(name, "not returned by the model")
    return report


def assemble(
    form: FormStructure,
    form_name: str,
    reports: list[ChunkReport],
    model: str,
    prompt_version: str,
    partial: bool = False,
) -> Mapping:
    entries: dict[str, MappingEntry] = {}
    bindings: dict[str, Binding] = {}
    notes: list[str] = []
    found = {name: e for r in reports for name, e in r.entries.items()}
    for f in template_fields(form):
        if f.name in found:
            entries[f.name] = found[f.name]
        elif not partial:
            entries[f.name] = missing_entry(f.name, "not part of any compiled section")
    for r in reports:
        notes += [f"[{r.chunk.chunk_id}] {n}" for n in r.notes]
        if r.record.error:
            notes.append(f"[{r.chunk.chunk_id}] call failed: {r.record.error}")
        for scope, b in r.bindings.items():
            prior = bindings.get(scope)
            if prior is None or (prior.status != "ok" and b.status == "ok"):
                bindings[scope] = b
            elif b.status == "ok" and prior.array_path != b.array_path:
                notes.append(
                    f"scope {scope!r}: parts disagree ({prior.array_path!r} vs {b.array_path!r}); kept the first"
                )
    if partial:
        notes.append("partial compile: only some sections were requested")
    return Mapping(
        form_name=form_name,
        form_fingerprint=form.fingerprint,
        entries=entries,
        bindings=bindings,
        model=model,
        prompt_version=prompt_version,
        notes=notes,
    )
