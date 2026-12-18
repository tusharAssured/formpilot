"""Build the Messages API requests for a compile.

Layout of every request (stable parts first, so they cache):

    system   compile_system prompt: rules, transform library, profile schema   <- cache breakpoint 1
    user     the PDF + compile_form prompt (outline, groups, sets)              <- cache breakpoint 2
             compile_section prompt: the fields of this part                    (changes per call)

Breakpoint 1 is shared by every form; breakpoint 2 by every part of one form.
The answer is constrained by structured outputs (``output_config.format``),
not by a forced tool call, which Claude Opus 5.5 rejects.
"""

from __future__ import annotations

import base64
import json
from dataclasses import dataclass

from formpilot.compile.chunks import Chunk, render_fields
from formpilot.compile.prompts import COMPILE_PROMPTS, Prompt, load_prompt, prompt_set_version
from formpilot.config import Settings
from formpilot.extract.models import FormStructure
from formpilot.mapping.conditions import OPS
from formpilot.mapping.model import SOURCES
from formpilot.schema import provider_schema
from formpilot.transforms import CATALOG, catalog_for_prompt

FALLBACK_BETA = "server-side-fallback-2026-07-01"

# Kept identical for every call so it never disturbs the cache. Free-form
# objects (params, conditions) travel as JSON strings and are checked after.
OUTPUT_SCHEMA: dict = {
    "type": "object",
    "additionalProperties": False,
    "required": ["entries", "bindings"],
    "properties": {
        "entries": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "field",
                    "source",
                    "path",
                    "paths",
                    "same_as",
                    "constant",
                    "transform",
                    "params_json",
                    "condition_json",
                    "confidence",
                    "rationale",
                ],
                "properties": {
                    "field": {"type": "string"},
                    "source": {"type": "string", "enum": list(SOURCES)},
                    "path": {"type": "string"},
                    "paths": {"type": "array", "items": {"type": "string"}},
                    "same_as": {"type": "string"},
                    "constant": {"type": "string"},
                    "transform": {"type": "string", "enum": ["", *CATALOG]},
                    "params_json": {"type": "string"},
                    "condition_json": {"type": "string"},
                    "confidence": {"type": "number"},
                    "rationale": {"type": "string"},
                },
            },
        },
        "bindings": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["scope", "array_path", "rationale"],
                "properties": {
                    "scope": {"type": "string"},
                    "array_path": {"type": "string"},
                    "rationale": {"type": "string"},
                },
            },
        },
    },
}


@dataclass
class CompilePrompts:
    system: Prompt
    form: Prompt
    section: Prompt

    @classmethod
    def load(cls) -> CompilePrompts:
        return cls(*(load_prompt(name) for name in COMPILE_PROMPTS))

    @property
    def version(self) -> str:
        return prompt_set_version([self.system, self.form, self.section])


def render_system(prompts: CompilePrompts) -> str:
    return prompts.system.render(
        condition_ops=", ".join(OPS),
        transform_catalog=json.dumps(catalog_for_prompt(), indent=1, ensure_ascii=False),
        provider_schema=json.dumps(provider_schema(), separators=(",", ":"), ensure_ascii=False),
    )


def render_form(prompts: CompilePrompts, form: FormStructure) -> str:
    outline = []
    for s in form.sections:
        pages = (
            f"p{s.page_start}" if s.page_start == s.page_end else f"p{s.page_start}-{s.page_end}"
        )
        line = f"{'  ' * (s.level - 1)}{s.path}  {s.title}  [{pages}]"
        if s.copyable:
            line += f'  copyable: "{s.copy_instruction}"'
        outline.append(line)
    groups = [
        f"{g.group_id}: {g.kind}, {g.slot_count} slots, page {g.page}, roles: {', '.join(g.roles)}"
        for g in form.repeat_groups
    ]
    sets = [
        f"{s.set_id} ({s.kind}, page {s.page}): "
        + ", ".join(f"{k}={v}" for k, v in s.members.items())
        + (f'  question: "{s.question}"' if s.question else "")
        for s in form.exclusive_sets
    ]
    return prompts.form.render(
        form_title=form.title,
        page_count=form.page_count,
        field_count=len(form.fields),
        outline="\n".join(outline),
        groups="\n".join(groups) or "(none)",
        exclusive_sets="\n".join(sets) or "(none)",
    )


def render_section(prompts: CompilePrompts, form: FormStructure, chunk: Chunk, total: int) -> str:
    titles = []
    for path in chunk.sections:
        try:
            titles.append(f"{path} {form.section(path).title}")
        except KeyError:
            titles.append(path)
    scopes = []
    for scope in chunk.scopes:
        group = next((g for g in form.repeat_groups if g.group_id == scope), None)
        if group:
            scopes.append(
                f"- {scope}: repeat group, {group.slot_count} printed slots (you see slot 1)"
            )
        else:
            s = form.section(scope)
            scopes.append(f'- {scope}: copyable section ("{s.copy_instruction}")')
    return prompts.section.render(
        chunk_index=chunk.index,
        chunk_count=total,
        chunk_title=titles[0] if len(titles) == 1 else f"{titles[0]} to {titles[-1]}",
        section_list="; ".join(titles),
        scopes="\n".join(scopes) or "(none in this part)",
        fields=render_fields(form, chunk),
        field_count=len(chunk.fields),
    )


def build_request(
    *,
    settings: Settings,
    system_text: str,
    form_text: str,
    section_text: str,
    pdf_bytes: bytes,
    pdf_title: str,
) -> dict:
    """Keyword arguments for ``client.beta.messages.stream``."""
    cache = {"type": "ephemeral"}
    if settings.cache_ttl == "1h":
        cache["ttl"] = "1h"
    return {
        "model": settings.model,
        "max_tokens": settings.max_tokens,
        "betas": [FALLBACK_BETA],
        "fallbacks": "default",
        "output_config": {
            "effort": settings.effort,
            "format": {"type": "json_schema", "schema": OUTPUT_SCHEMA},
        },
        "system": [{"type": "text", "text": system_text, "cache_control": cache}],
        "messages": [
            {
                "role": "user",
                "content": [
                    {
                        "type": "document",
                        "source": {
                            "type": "base64",
                            "media_type": "application/pdf",
                            "data": base64.b64encode(pdf_bytes).decode(),
                        },
                        "title": pdf_title,
                    },
                    {"type": "text", "text": form_text, "cache_control": cache},
                    {"type": "text", "text": section_text},
                ],
            }
        ],
    }
