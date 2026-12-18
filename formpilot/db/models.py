"""Database tables (SQLAlchemy 2, SQLite by default).

Milestone 3 needs forms, mappings with their entries, and the API call log.
Profiles, fill runs and eval results arrive with the milestones that use them.
Tables are created with ``create_all``; Alembic migrations come in once the
schema settles (before the web UI).
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import JSON, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def utcnow() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    pass


class FormRow(Base):
    __tablename__ = "forms"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    structure_fingerprint: Mapped[str] = mapped_column(String(80), unique=True)
    file_sha256: Mapped[str] = mapped_column(String(64))
    file_path: Mapped[str] = mapped_column(Text)
    page_count: Mapped[int] = mapped_column(Integer)
    field_count: Mapped[int] = mapped_column(Integer)
    structure: Mapped[dict] = mapped_column(JSON)  # FormStructure.to_dict()
    parent_form_id: Mapped[int | None] = mapped_column(ForeignKey("forms.id"))
    uploaded_at: Mapped[datetime] = mapped_column(default=utcnow)

    mappings: Mapped[list[MappingRow]] = relationship(back_populates="form")


class MappingRow(Base):
    __tablename__ = "mappings"
    __table_args__ = (UniqueConstraint("form_id", "version"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    form_id: Mapped[int] = mapped_column(ForeignKey("forms.id"))
    version: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(20))  # compiling, draft, failed, approved
    model: Mapped[str] = mapped_column(String(80))
    prompt_version: Mapped[str] = mapped_column(Text)
    parent_mapping_id: Mapped[int | None] = mapped_column(ForeignKey("mappings.id"))
    content_hash: Mapped[str | None] = mapped_column(String(80))
    bindings: Mapped[list] = mapped_column(JSON, default=list)
    notes: Mapped[list] = mapped_column(JSON, default=list)
    eval_accuracy: Mapped[float | None] = mapped_column(Float)
    gate_passed: Mapped[bool | None]
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    approved_at: Mapped[datetime | None]
    approved_by: Mapped[str | None] = mapped_column(String(200))

    form: Mapped[FormRow] = relationship(back_populates="mappings")
    entries: Mapped[list[MappingEntryRow]] = relationship(
        back_populates="mapping", order_by="MappingEntryRow.position"
    )
    api_calls: Mapped[list[ApiCallRow]] = relationship(back_populates="mapping")


class MappingEntryRow(Base):
    __tablename__ = "mapping_entries"
    __table_args__ = (UniqueConstraint("mapping_id", "field_name"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    mapping_id: Mapped[int] = mapped_column(ForeignKey("mappings.id"))
    position: Mapped[int] = mapped_column(Integer)
    field_name: Mapped[str] = mapped_column(String(100))
    source: Mapped[str] = mapped_column(String(20))
    path: Mapped[str | None] = mapped_column(Text)
    paths: Mapped[list] = mapped_column(JSON, default=list)
    same_as: Mapped[str | None] = mapped_column(String(100))
    constant: Mapped[str | bool | None] = mapped_column(JSON)
    transform: Mapped[str | None] = mapped_column(String(50))
    params: Mapped[dict] = mapped_column(JSON, default=dict)
    condition: Mapped[dict | None] = mapped_column(JSON)
    confidence: Mapped[float] = mapped_column(Float, default=0.0)
    rationale: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(20))  # ok, invalid, missing
    validation_errors: Mapped[list] = mapped_column(JSON, default=list)
    reviewer_action: Mapped[str | None] = mapped_column(String(20))  # set in the review UI

    mapping: Mapped[MappingRow] = relationship(back_populates="entries")


class ApiCallRow(Base):
    """Every request to the Anthropic API, with tokens and estimated cost."""

    __tablename__ = "api_calls"

    id: Mapped[int] = mapped_column(primary_key=True)
    purpose: Mapped[str] = mapped_column(String(20))  # compile, runtime, diff_compile
    label: Mapped[str] = mapped_column(Text)
    mapping_id: Mapped[int | None] = mapped_column(ForeignKey("mappings.id"))
    fill_run_id: Mapped[int | None] = mapped_column(Integer)
    model_requested: Mapped[str] = mapped_column(String(80))
    model: Mapped[str] = mapped_column(String(80))
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cache_read_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cache_write_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cache_write_1h_tokens: Mapped[int] = mapped_column(Integer, default=0)
    est_cost_usd: Mapped[float | None] = mapped_column(Float)
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    stop_reason: Mapped[str | None] = mapped_column(String(40))
    request_id: Mapped[str | None] = mapped_column(String(100))
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)

    mapping: Mapped[MappingRow | None] = relationship(back_populates="api_calls")
