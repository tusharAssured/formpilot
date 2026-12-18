"""A stand-in for ``anthropic.Anthropic`` that records requests and returns canned answers.

Tests never touch the network. ``responder(request) -> Reply`` decides each answer.
"""

from __future__ import annotations

import json
import re
import threading
from dataclasses import dataclass, field
from types import SimpleNamespace


@dataclass
class Reply:
    entries: list[dict] = field(default_factory=list)
    bindings: list[dict] = field(default_factory=list)
    stop_reason: str = "end_turn"
    model: str = "claude-opus-5-5"
    text: str | None = None  # overrides the JSON built from entries/bindings
    usage: dict = field(default_factory=dict)


class _Stream:
    def __init__(self, message):
        self.message = message

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def get_final_message(self):
        return self.message


class FakeClient:
    def __init__(self, responder):
        self.responder = responder
        self.requests: list[dict] = []
        self._lock = threading.Lock()
        self.beta = SimpleNamespace(messages=SimpleNamespace(stream=self._stream))

    def _stream(self, **request):
        with self._lock:
            first = not self.requests
            self.requests.append(request)
        reply = self.responder(request)
        text = reply.text
        if text is None:
            text = json.dumps({"entries": reply.entries, "bindings": reply.bindings})
        usage = {
            "input_tokens": 900,
            "output_tokens": 4000,
            "cache_read_input_tokens": 0 if first else 70000,
            "cache_creation_input_tokens": 70000 if first else 0,
        } | reply.usage
        message = SimpleNamespace(
            model=reply.model,
            stop_reason=reply.stop_reason,
            content=[
                SimpleNamespace(type="thinking", thinking=""),
                SimpleNamespace(type="text", text=text),
            ],
            usage=SimpleNamespace(
                **usage,
                cache_creation=SimpleNamespace(
                    ephemeral_5m_input_tokens=usage["cache_creation_input_tokens"],
                    ephemeral_1h_input_tokens=0,
                ),
            ),
            _request_id="req_fake",
        )
        return _Stream(message)


def requested_fields(request: dict) -> list[dict]:
    """The field records in the section prompt of a request."""
    section = request["messages"][0]["content"][-1]["text"]
    return [json.loads(line) for line in section.splitlines() if line.startswith('{"field"')]


def requested_scopes(request: dict) -> list[str]:
    section = request["messages"][0]["content"][-1]["text"]
    return re.findall(r"^- (\S+): ", section, re.M)


def entry(field: str, source: str = "blank", **kw) -> dict:
    """A raw model entry with every key the output schema requires."""
    return {
        "field": field,
        "source": source,
        "path": kw.get("path", ""),
        "paths": kw.get("paths", []),
        "same_as": kw.get("same_as", ""),
        "constant": kw.get("constant", ""),
        "transform": kw.get("transform", ""),
        "params_json": kw.get("params_json", "{}"),
        "condition_json": kw.get("condition_json", ""),
        "confidence": kw.get("confidence", 0.9),
        "rationale": kw.get("rationale", "test"),
    }


def blank_everything(request: dict) -> Reply:
    return Reply(
        entries=[entry(f["field"]) for f in requested_fields(request)],
        bindings=[
            {"scope": s, "array_path": "", "rationale": ""} for s in requested_scopes(request)
        ],
    )
