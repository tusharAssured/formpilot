"""Compile: the only package that calls Claude to build a mapping.

The fill engine must never import this package (see tests/test_runtime_guard.py).
"""

from formpilot.compile.chunks import Chunk, plan_chunks
from formpilot.compile.compiler import CompileResult, compile_form
from formpilot.compile.request import OUTPUT_SCHEMA, CompilePrompts

__all__ = [
    "OUTPUT_SCHEMA",
    "Chunk",
    "CompilePrompts",
    "CompileResult",
    "compile_form",
    "plan_chunks",
]
