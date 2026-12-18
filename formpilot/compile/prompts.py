"""Versioned prompt files in ./prompts.

A prompt file is named ``<name>.v<N>.md`` and uses ``$placeholders``
(``string.Template``), so JSON braces in the text need no escaping. Changing a
prompt means adding a new version file; the version actually used is recorded
on every mapping, along with a hash of the text so edits in place are visible.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from string import Template

from formpilot.config import ROOT

PROMPTS_DIR = ROOT / "prompts"
COMPILE_PROMPTS = ("compile_system", "compile_form", "compile_section")


@dataclass(frozen=True)
class Prompt:
    name: str
    version: int
    text: str

    @property
    def sha(self) -> str:
        return hashlib.sha256(self.text.encode()).hexdigest()[:8]

    @property
    def label(self) -> str:
        return f"{self.name}.v{self.version}"

    def render(self, **values: object) -> str:
        """Fill every placeholder; a missing value is an error, not a silent gap."""
        return Template(self.text).substitute({k: str(v) for k, v in values.items()})


def load_prompt(name: str, version: int | None = None, directory: Path = PROMPTS_DIR) -> Prompt:
    """Load ``name.v<version>.md``, or the highest version when ``version`` is None."""
    versions = {
        int(m.group(1)): p
        for p in directory.glob(f"{name}.v*.md")
        if (m := re.fullmatch(rf"{re.escape(name)}\.v(\d+)\.md", p.name))
    }
    if not versions:
        raise FileNotFoundError(f"no prompt files named {name}.v*.md in {directory}")
    v = max(versions) if version is None else version
    if v not in versions:
        raise FileNotFoundError(f"{name}.v{v}.md not found in {directory}")
    return Prompt(name, v, versions[v].read_text())


def prompt_set_version(prompts: list[Prompt]) -> str:
    """e.g. ``compile_system.v1@1a2b3c4d+compile_form.v1@...``"""
    return "+".join(f"{p.label}@{p.sha}" for p in prompts)
