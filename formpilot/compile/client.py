"""The one place that talks to the Anthropic API.

Every call returns a CallRecord (tokens, cost, latency, stop reason) whether
it succeeds or not, so the caller can log it to ``api_calls``.
"""

from __future__ import annotations

import time
from dataclasses import dataclass

import anthropic

from formpilot.costs import CallRecord, Usage, estimate_cost


@dataclass
class CallResult:
    record: CallRecord
    text: str | None = None  # the JSON answer when the call succeeded


def make_client() -> anthropic.Anthropic:
    """Credentials come from the environment (ANTHROPIC_API_KEY or an ``ant auth login`` profile)."""
    return anthropic.Anthropic(max_retries=3, timeout=900)


def call_streaming(client, request: dict, *, purpose: str, label: str) -> CallResult:
    """Run one request with streaming (long answers) and collect the final message."""
    record = CallRecord(purpose=purpose, label=label, model_requested=request["model"])
    started = time.monotonic()
    try:
        with client.beta.messages.stream(**request) as stream:
            message = stream.get_final_message()
    except anthropic.APIError as e:
        record.latency_ms = int((time.monotonic() - started) * 1000)
        record.error = f"{type(e).__name__}: {e}"
        record.request_id = getattr(e, "request_id", None)
        return CallResult(record)
    record.latency_ms = int((time.monotonic() - started) * 1000)
    record.model = message.model
    record.stop_reason = message.stop_reason
    record.request_id = getattr(message, "_request_id", None)
    record.usage = usage_of(message)
    record.est_cost_usd = estimate_cost(message.model, record.usage)

    if message.stop_reason == "refusal":
        record.error = "the model declined this request"
        return CallResult(record)
    if message.stop_reason == "max_tokens":
        record.error = "the answer was cut off at max_tokens"
        return CallResult(record)
    text = next((b.text for b in message.content if b.type == "text"), None)
    if text is None:
        record.error = "no text block in the answer"
    return CallResult(record, text)


def usage_of(message) -> Usage:
    u = message.usage
    created = getattr(u, "cache_creation", None)
    write_5m = getattr(created, "ephemeral_5m_input_tokens", None) if created else None
    write_1h = getattr(created, "ephemeral_1h_input_tokens", None) if created else None
    if write_5m is None and write_1h is None:
        write_5m, write_1h = (u.cache_creation_input_tokens or 0), 0
    return Usage(
        input_tokens=u.input_tokens or 0,
        output_tokens=u.output_tokens or 0,
        cache_read_tokens=u.cache_read_input_tokens or 0,
        cache_write_5m_tokens=write_5m or 0,
        cache_write_1h_tokens=write_1h or 0,
    )
