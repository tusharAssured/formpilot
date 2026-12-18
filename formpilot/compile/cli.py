"""``formpilot compile`` and ``formpilot calls``."""

from __future__ import annotations

import sys
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from formpilot.compile.chunks import plan_chunks
from formpilot.compile.compiler import compile_form, select_chunks
from formpilot.compile.request import CompilePrompts, render_form, render_section, render_system
from formpilot.config import ROOT, Settings, has_credentials
from formpilot.db import ApiCallRow, connect, finish_mapping, log_call, start_mapping, upsert_form
from formpilot.extract import inspect_pdf

# Rough planning numbers for --dry-run only; the real figures come from the API's usage.
CHARS_PER_TOKEN = 3.5
TOKENS_PER_PDF_PAGE = 2500


def add_parsers(sub) -> None:
    p = sub.add_parser("compile", help="Ask Claude for a draft mapping of a form (costs money).")
    p.add_argument("pdf", type=Path)
    p.add_argument("--name", help="Form name to store (default: file name).")
    p.add_argument("--only", help="Comma-separated section prefixes to compile, e.g. 2/A,4/B.")
    p.add_argument(
        "--dry-run", action="store_true", help="Show the plan and prompt sizes; no API calls."
    )
    p.add_argument(
        "--dump", type=Path, metavar="DIR", help="With --dry-run, write the rendered prompts here."
    )
    p.add_argument("--out", type=Path, metavar="FILE", help="Also write the draft mapping as JSON.")
    p.add_argument(
        "--db", type=Path, help="SQLite file (default from FORMPILOT_DB or data/formpilot.db)."
    )
    p.add_argument("--model", help="Override FORMPILOT_MODEL.")
    p.add_argument("--effort", choices=["low", "medium", "high", "xhigh", "max"])

    c = sub.add_parser("calls", help="List logged API calls with tokens and cost.")
    c.add_argument("--db", type=Path)
    c.add_argument("--mapping", type=int, help="Only calls for this mapping id.")


def run(args) -> int:
    settings = Settings.from_env()
    overrides = (
        {k: v for k, v in (("model", args.model), ("effort", args.effort)) if v}
        if args.command == "compile"
        else {}
    )
    if args.db:
        overrides["db_path"] = args.db
    if overrides:
        settings = Settings(**{**settings.__dict__, **overrides})
    if args.command == "calls":
        return list_calls(settings, args.mapping)
    return compile_command(args, settings)


def compile_command(args, settings: Settings) -> int:
    form = inspect_pdf(args.pdf)
    only = [s.strip() for s in args.only.split(",")] if args.only else None
    chunks = select_chunks(plan_chunks(form), only)
    if not chunks:
        print(f"No sections match {args.only!r}.", file=sys.stderr)
        return 2
    prompts = CompilePrompts.load()

    if args.dry_run:
        return dry_run(form, chunks, prompts, settings, args.dump)

    if not has_credentials():
        print(
            "No Anthropic credentials found. Run `ant auth login`, or put ANTHROPIC_API_KEY in .env "
            "(it is a secret: .env is git-ignored, never commit it).",
            file=sys.stderr,
        )
        return 2

    from formpilot.compile.client import make_client

    engine = connect(settings.db_path)
    name = args.name or args.pdf.stem
    with Session(engine) as session:
        form_row = upsert_form(session, form, args.pdf, name)
        mapping_row = start_mapping(session, form_row, settings.model, prompts.version)
        session.commit()
        mapping_id = mapping_row.id
        print(
            f"Compiling {name} as mapping #{mapping_id} (v{mapping_row.version}) with {settings.model}, "
            f"effort {settings.effort}, {len(chunks)} parts..."
        )

        def on_call(record) -> None:
            log_call(session, record, mapping_id)
            session.commit()
            u = record.usage
            cost = f"${record.est_cost_usd:.4f}" if record.est_cost_usd is not None else "n/a"
            status = record.error or record.stop_reason
            print(
                f"  {record.label:<22} in {u.input_tokens:>6}  cache r/w {u.cache_read_tokens:>6}/"
                f"{u.cache_write_tokens:>6}  out {u.output_tokens:>6}  {cost:>9}  "
                f"{record.latency_ms / 1000:5.1f}s  {status}"
            )

        result = compile_form(
            form,
            args.pdf.read_bytes(),
            make_client(),
            settings,
            form_name=name,
            only=only,
            on_call=on_call,
            prompts=prompts,
        )
        finish_mapping(session, mapping_row, result.mapping)
        session.commit()
        status = mapping_row.status

    s = result.mapping.summary()
    print(
        f"\nMapping #{mapping_id}: {status}. Entries: {s['ok']} ok, {s['invalid']} invalid, "
        f"{s['missing']} missing. Bindings: "
        + ", ".join(f"{b.scope}->{b.array_path or '-'}" for b in result.mapping.bindings.values())
    )
    print(f"API calls: {len(result.calls)}, estimated cost ${result.total_cost:.4f}")
    for note in result.mapping.notes:
        print(f"  note: {note}")
    out = args.out or ROOT / "out" / f"{name}-mapping-{mapping_id}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(result.mapping.to_json())
    print(f"Wrote {out}")
    return 0 if status == "draft" else 1


def dry_run(form, chunks, prompts, settings: Settings, dump: Path | None) -> int:
    system = render_system(prompts)
    form_text = render_form(prompts, form)
    prefix = (
        len(system) + len(form_text)
    ) / CHARS_PER_TOKEN + form.page_count * TOKENS_PER_PDF_PAGE
    print(f"Model {settings.model}, effort {settings.effort}, prompts {prompts.version}")
    print(
        f"Cached prefix: system {len(system):,} chars, form outline {len(form_text):,} chars, "
        f"PDF {form.page_count} pages; roughly {prefix:,.0f} tokens (estimate)"
    )
    total = len(plan_chunks(form))
    for c in chunks:
        text = render_section(prompts, form, c, total)
        print(
            f"  part {c.index:>2}: {c.chunk_id:<22} {len(c.fields):>3} fields, {len(text):>6,} chars"
            + (f", scopes {', '.join(c.scopes)}" if c.scopes else "")
        )
        if dump:
            dump.mkdir(parents=True, exist_ok=True)
            (dump / f"part-{c.index:02d}.md").write_text(text)
    if dump:
        (dump / "system.md").write_text(system)
        (dump / "form.md").write_text(form_text)
        print(f"Wrote prompts to {dump}")
    print("No API calls made.")
    return 0


def list_calls(settings: Settings, mapping_id: int | None) -> int:
    engine = connect(settings.db_path)
    with Session(engine) as session:
        q = select(ApiCallRow).order_by(ApiCallRow.id)
        if mapping_id is not None:
            q = q.where(ApiCallRow.mapping_id == mapping_id)
        rows = session.scalars(q).all()
        total = 0.0
        for r in rows:
            total += r.est_cost_usd or 0.0
            cost = f"${r.est_cost_usd:.4f}" if r.est_cost_usd is not None else "n/a"
            print(
                f"#{r.id:<4} {r.purpose:<8} m{r.mapping_id or '-':<4} {r.label:<22} {r.model:<18} "
                f"in {r.input_tokens:>6} cr {r.cache_read_tokens:>6} cw {r.cache_write_tokens + r.cache_write_1h_tokens:>6} "
                f"out {r.output_tokens:>6} {cost:>9} {r.latency_ms / 1000:5.1f}s {r.error or r.stop_reason or ''}"
            )
        print(f"{len(rows)} calls, estimated ${total:.4f}")
    return 0
