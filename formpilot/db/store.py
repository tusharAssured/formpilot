"""Reading and writing the tables. Small functions, one session per call site."""

from __future__ import annotations

import hashlib
from pathlib import Path

from sqlalchemy import create_engine, func, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from formpilot.costs import CallRecord
from formpilot.db.models import ApiCallRow, Base, FormRow, MappingEntryRow, MappingRow
from formpilot.extract.models import FormStructure
from formpilot.mapping import Mapping


def connect(db_path: Path | str) -> Engine:
    """Open (and create if needed) the SQLite database. ``":memory:"`` works for tests."""
    if str(db_path) != ":memory:":
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(f"sqlite:///{db_path}")
    Base.metadata.create_all(engine)
    return engine


def upsert_form(session: Session, form: FormStructure, pdf_path: Path, name: str) -> FormRow:
    """One row per distinct field structure; re-uploading the same form reuses it."""
    row = session.scalar(select(FormRow).where(FormRow.structure_fingerprint == form.fingerprint))
    if row:
        return row
    row = FormRow(
        name=name,
        structure_fingerprint=form.fingerprint,
        file_sha256=hashlib.sha256(Path(pdf_path).read_bytes()).hexdigest(),
        file_path=str(pdf_path),
        page_count=form.page_count,
        field_count=len(form.fields),
        structure=form.to_dict(),
    )
    session.add(row)
    session.flush()
    return row


def start_mapping(
    session: Session, form_row: FormRow, model: str, prompt_version: str
) -> MappingRow:
    """Reserve the next version number before any API call, so calls can point at it."""
    latest = session.scalar(
        select(func.max(MappingRow.version)).where(MappingRow.form_id == form_row.id)
    )
    row = MappingRow(
        form_id=form_row.id,
        version=(latest or 0) + 1,
        status="compiling",
        model=model,
        prompt_version=prompt_version,
    )
    session.add(row)
    session.flush()
    return row


def log_call(session: Session, record: CallRecord, mapping_id: int | None = None) -> ApiCallRow:
    u = record.usage
    row = ApiCallRow(
        purpose=record.purpose,
        label=record.label,
        mapping_id=mapping_id,
        model_requested=record.model_requested,
        model=record.model or record.model_requested,
        input_tokens=u.input_tokens,
        output_tokens=u.output_tokens,
        cache_read_tokens=u.cache_read_tokens,
        cache_write_tokens=u.cache_write_5m_tokens,
        cache_write_1h_tokens=u.cache_write_1h_tokens,
        est_cost_usd=record.est_cost_usd,
        latency_ms=record.latency_ms,
        stop_reason=record.stop_reason,
        request_id=record.request_id,
        error=record.error,
    )
    session.add(row)
    session.flush()
    return row


def finish_mapping(session: Session, row: MappingRow, mapping: Mapping) -> MappingRow:
    """Store the compiled entries. A compile where every entry is missing is marked failed."""
    for position, e in enumerate(mapping.entries.values()):
        session.add(
            MappingEntryRow(
                mapping_id=row.id,
                position=position,
                field_name=e.field,
                source=e.source,
                path=e.path,
                paths=e.paths,
                same_as=e.same_as,
                constant=e.constant,
                transform=e.transform,
                params=e.params,
                condition=e.condition,
                confidence=e.confidence,
                rationale=e.rationale,
                status=e.status,
                validation_errors=e.errors,
            )
        )
    summary = mapping.summary()
    row.bindings = [b.to_dict() for b in mapping.bindings.values()]
    row.notes = mapping.notes
    row.content_hash = mapping.content_hash()
    row.status = "failed" if summary["missing"] == len(mapping.entries) else "draft"
    session.flush()
    return row


def load_mapping(session: Session, mapping_id: int) -> Mapping:
    row = session.get(MappingRow, mapping_id)
    if row is None:
        raise KeyError(f"no mapping with id {mapping_id}")
    return Mapping.from_dict(
        {
            "form_name": row.form.name,
            "form_fingerprint": row.form.structure_fingerprint,
            "model": row.model,
            "prompt_version": row.prompt_version,
            "notes": row.notes,
            "bindings": row.bindings,
            "entries": [
                {
                    "field": e.field_name,
                    "source": e.source,
                    "path": e.path,
                    "paths": e.paths,
                    "same_as": e.same_as,
                    "constant": e.constant,
                    "transform": e.transform,
                    "params": e.params,
                    "condition": e.condition,
                    "confidence": e.confidence,
                    "rationale": e.rationale,
                    "status": e.status,
                    "errors": e.validation_errors,
                }
                for e in row.entries
            ],
        }
    )
