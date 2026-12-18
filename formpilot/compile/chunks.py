"""Split a form into the parts sent to Claude one request at a time.

One request per lettered subsection would be ~30 calls for CMS-855I; one per
numbered section would put 200 fields in a single answer. So we start from
subsections and merge neighbours within the same numbered section until a
part has about ``target`` fields to map. Repeat groups count only their first
slot, because later slots reuse it.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from formpilot.extract.models import FormField, FormStructure
from formpilot.mapping import all_scopes, scope_of, template_fields

DEFAULT_TARGET = 60


@dataclass
class Chunk:
    index: int  # 1-based
    sections: list[str]  # section paths at the unit level, e.g. ["2/A", "2/B"]
    fields: list[FormField] = field(default_factory=list)
    scopes: list[str] = field(default_factory=list)

    @property
    def chunk_id(self) -> str:
        return ",".join(self.sections)

    def bindable_sections(self, form: FormStructure) -> set[str]:
        """Sections in this part that a binding may name even if not listed as copyable."""
        out = set()
        for s in form.sections:
            if s.level == 1 and s.path not in self.sections:
                continue  # binding a whole numbered section would reach into other parts
            if any(
                f.section_path == s.path or f.section_path.startswith(s.path + "/")
                for f in self.fields
            ):
                out.add(s.path)
        return out


def unit_of(f: FormField) -> str:
    """The subsection a field is planned under: ``"4/F/a"`` -> ``"4/F"``."""
    return "/".join(f.section_path.split("/")[:2]) if f.section_path else "(no section)"


def plan_chunks(form: FormStructure, target: int = DEFAULT_TARGET) -> list[Chunk]:
    units: dict[str, list[FormField]] = {}
    for f in template_fields(form):
        units.setdefault(unit_of(f), []).append(f)

    chunks: list[Chunk] = []
    for unit, fields in units.items():
        top = unit.split("/")[0]
        last = chunks[-1] if chunks else None
        if (
            last is not None
            and last.sections[-1].split("/")[0] == top
            and len(last.fields) + len(fields) <= target
        ):
            last.sections.append(unit)
            last.fields.extend(fields)
        else:
            chunks.append(Chunk(index=len(chunks) + 1, sections=[unit], fields=list(fields)))

    order = all_scopes(form)
    for c in chunks:
        used = {s for f in c.fields if (s := scope_of(form, f))}
        c.scopes = [s for s in order if s in used]
    return chunks


def field_context(form: FormStructure, f: FormField) -> dict:
    """What Claude sees about one field. Compact: one JSON line per field."""
    d: dict = {"field": f.name, "type": f.type, "page": f.page, "section": f.section_path}
    if f.label:
        d["label"] = f.label
    if f.nearby_text and f.nearby_text != f.label:
        d["printed"] = f.nearby_text
    if f.label_conflict:
        d["label_conflict"] = True
    if f.max_len:
        d["max_len"] = f.max_len
    if f.is_comb:
        d["comb"] = True
    if f.options:
        d["options"] = f.options
    if f.on_state and f.type == "radio":
        d["on_state"] = f.on_state
    if scope := scope_of(form, f):
        d["scope"] = scope
    if f.group_id:
        d["role"] = f.template_role
    for s in form.exclusive_sets:
        if f.name in s.members.values():
            option = next(k for k, v in s.members.items() if v == f.name)
            d["set"] = {"id": s.set_id, "option": option}  # members are listed in the outline
            break
    return d


def render_fields(form: FormStructure, chunk: Chunk) -> str:
    return "\n".join(json.dumps(field_context(form, f), ensure_ascii=False) for f in chunk.fields)
