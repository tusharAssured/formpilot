"""A mapping: how to fill every field of one form from a provider profile.

Claude proposes a mapping once (``formpilot.compile``), a person reviews and
approves it, and the fill engine applies it with no model calls. This module is
the shared, dependency-free shape of that mapping.

An entry says where a field's value comes from:

    source="path"      one profile path, e.g. "identity.name.first"
    source="paths"     several paths, joined by the ``concat`` transform
    source="same_as"   the value another field ends up with, e.g. "5-3"
    source="constant"  a fixed value ("true"/"false" for checkboxes)
    source="blank"     always left empty (signatures, office-use boxes, Change boxes)

then optionally a transform (by name, from the closed library) and a condition.

Repeats: a field inside a repeat group or a copyable section belongs to a
*scope* (the group id or the section path). A scope's *binding* names the
profile array it walks, e.g. ``"4/B" -> "practice_locations"``. Paths in that
scope use ``[i]`` for the current item: slot 1 of a group (or the original
pages of a copyable section) is item 0, the next slot or copy is item 1, and so on.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field
from typing import Literal

Source = Literal["path", "paths", "same_as", "constant", "blank"]
SOURCES: tuple[str, ...] = ("path", "paths", "same_as", "constant", "blank")
EntryStatus = Literal["ok", "invalid", "missing"]


@dataclass
class MappingEntry:
    field: str
    source: Source = "blank"
    path: str | None = None
    paths: list[str] = field(default_factory=list)
    same_as: str | None = None
    constant: str | bool | None = None
    transform: str | None = None
    params: dict = field(default_factory=dict)
    condition: dict | None = None
    confidence: float = 0.0
    rationale: str = ""
    status: EntryStatus = "ok"  # "invalid" and "missing" entries never run
    errors: list[str] = field(default_factory=list)

    @property
    def usable(self) -> bool:
        return self.status == "ok"

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> MappingEntry:
        return cls(**d)

    def semantic_dict(self) -> dict:
        """What the fill engine acts on (no rationale, confidence or review state)."""
        return {
            "field": self.field,
            "source": self.source,
            "path": self.path,
            "paths": self.paths,
            "same_as": self.same_as,
            "constant": self.constant,
            "transform": self.transform,
            "params": self.params,
            "condition": self.condition,
        }


@dataclass
class Binding:
    """A repeat scope and the profile array it walks (``array_path`` None = not repeated)."""

    scope: str
    array_path: str | None
    rationale: str = ""
    status: EntryStatus = "ok"
    errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> Binding:
        return cls(**d)


@dataclass
class Mapping:
    form_name: str
    form_fingerprint: str
    entries: dict[str, MappingEntry]  # by field name, in form order
    bindings: dict[str, Binding]  # by scope
    model: str = ""
    prompt_version: str = ""
    notes: list[str] = field(default_factory=list)

    def content_hash(self) -> str:
        """Hash of what the fill engine would do. Identical hashes fill identically."""
        payload = {
            "form": self.form_fingerprint,
            "entries": [self.entries[k].semantic_dict() for k in sorted(self.entries)],
            "bindings": {
                k: self.bindings[k].array_path
                for k in sorted(self.bindings)
                if self.bindings[k].status == "ok"
            },
        }
        blob = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()
        return "sha256:" + hashlib.sha256(blob).hexdigest()

    def summary(self) -> dict[str, int]:
        out = {"ok": 0, "invalid": 0, "missing": 0}
        for e in self.entries.values():
            out[e.status] += 1
        return out

    def to_dict(self) -> dict:
        return {
            "form_name": self.form_name,
            "form_fingerprint": self.form_fingerprint,
            "model": self.model,
            "prompt_version": self.prompt_version,
            "content_hash": self.content_hash(),
            "notes": self.notes,
            "bindings": [b.to_dict() for b in self.bindings.values()],
            "entries": [e.to_dict() for e in self.entries.values()],
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2, ensure_ascii=False)

    @classmethod
    def from_dict(cls, d: dict) -> Mapping:
        return cls(
            form_name=d["form_name"],
            form_fingerprint=d["form_fingerprint"],
            model=d.get("model", ""),
            prompt_version=d.get("prompt_version", ""),
            notes=d.get("notes", []),
            bindings={b["scope"]: Binding.from_dict(b) for b in d["bindings"]},
            entries={e["field"]: MappingEntry.from_dict(e) for e in d["entries"]},
        )
