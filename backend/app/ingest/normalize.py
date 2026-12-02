"""Turn validated spans into storage-ready rows.

Normalization covers semantic checks that a schema cannot express (time
ordering, plausible timestamps), payload redaction and truncation, the
per-project payload capture toggle, and cost calculation.
"""

import json
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from app.core.redact import redact_json, redact_text
from app.db.models import SpanKind, SpanStatus
from app.ingest.error_class import ErrorClass, classify_error
from app.ingest.finish_reason import canonical_finish_reason, raw_finish_reason
from app.ingest.provider_attributes import clean_provider_attributes
from app.ingest.provider_fields import provider_columns
from app.ingest.rate_limit_kind import RateLimitKind
from app.ingest.request_hash import request_hash
from app.ingest.reserved_attributes import CASE_ATTRIBUTE
from app.ingest.schemas import SpanIn
from app.ingest.trace_fields import TraceFields, trace_fields
from app.pricing.cost import PriceBook
from app.pricing.modifiers import flag_unpriced_modifiers, reported_modifiers
from app.pricing.provider_alias import canonical_provider
from app.pricing.tiers import multipliers_for

MAX_PAYLOAD_BYTES = 1024 * 1024
# The most two payloads held under the old 32 KB cap: the size read for a span stored before
# `spans.payload_bytes` existed (migration 1008), so byte budgets stay safe on old rows.
LEGACY_PAYLOAD_BYTES = 2 * 32 * 1024
MAX_ATTRIBUTES_BYTES = 64 * 1024
MAX_SPAN_AGE = timedelta(days=90)  # the longest retention a project can configure
MAX_CLOCK_SKEW = timedelta(minutes=10)
# `spans.cost_usd` is numeric(14, 8): a cost must stay below a million dollars to be stored.
MAX_STORED_COST = Decimal(1_000_000)


class SpanRejectedError(Exception):
    """A span failed a semantic check; the message is reported to the client."""


@dataclass(frozen=True)
class NormalizedSpan:
    trace_id: str
    span_id: str
    parent_span_id: str | None
    kind: SpanKind
    name: str
    status: SpanStatus
    status_message: str | None
    error_class: ErrorClass | None
    provider_error_type: str | None
    provider_error_code: str | None
    rate_limit_kind: RateLimitKind | None
    started_at: datetime
    ended_at: datetime
    provider: str | None
    model: str | None
    input_tokens: int | None
    output_tokens: int | None
    cached_tokens: int | None
    cache_write_tokens: int | None
    cache_write_1h_tokens: int | None
    service_tier: str | None
    web_search_requests: int | None
    cost_usd: Decimal | None
    fee_usd: Decimal | None
    pricing_version: str | None
    time_to_first_token_ms: float | None
    input: Any
    output: Any
    attributes: dict[str, Any]
    truncated: bool
    # The JSON bytes of `input` and `output` as stored, 0 when neither is (`spans.payload_bytes`).
    payload_bytes: int
    request_hash: str | None
    finish_reason: str | None
    prompt_version_id: uuid.UUID | None
    trace: TraceFields


def normalize_span(
    span: SpanIn,
    *,
    capture_payloads: bool,
    prices: PriceBook,
    now: datetime,
    redact_contacts: bool = False,
) -> NormalizedSpan:
    """The span ready to store. `redact_contacts` also redacts emails and phone numbers in its
    name, status message, attributes and payloads (`projects.redact_contact_info`)."""
    _check_span(span, now)
    try:
        trace = trace_fields(span)
    except ValueError as exc:  # invalid trace metadata, with its field path
        raise SpanRejectedError(str(exc)) from None
    usage = _usage(span)
    attributes = _attributes(span, redact_contacts)
    stored_input, stored_output, truncated, payload_bytes = _payloads(
        span, capture_payloads, redact_contacts
    )
    modifiers = reported_modifiers(attributes)
    cost_usd, fee_usd, pricing_version = _cost(span, prices, usage, modifiers)
    multipliers = multipliers_for(pricing_version, span.start_time)
    flag_unpriced_modifiers(attributes, span.provider, modifiers, multipliers)
    status_message = (
        redact_text(span.status_message, contacts=redact_contacts) if span.status_message else None
    )
    error_class = classify_error(span.status, status_message, attributes, provider=span.provider)
    return NormalizedSpan(
        trace_id=span.trace_id,
        span_id=span.span_id,
        parent_span_id=span.parent_span_id,
        kind=span.kind,
        name=redact_text(span.name, contacts=redact_contacts),
        status=span.status,
        status_message=status_message,
        error_class=error_class,
        **provider_columns(span, error_class, status_message, attributes),
        started_at=span.start_time,
        ended_at=span.end_time,
        provider=span.provider,
        model=span.model,
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
        cached_tokens=usage.cached_tokens,
        cache_write_tokens=usage.cache_write_tokens,
        cache_write_1h_tokens=usage.cache_write_1h_tokens,
        service_tier=usage.service_tier,
        web_search_requests=usage.web_search_requests,
        cost_usd=cost_usd,
        fee_usd=fee_usd,
        pricing_version=pricing_version,
        time_to_first_token_ms=(
            float(span.time_to_first_token_ms) if span.time_to_first_token_ms is not None else None
        ),
        input=stored_input,
        output=stored_output,
        attributes=attributes,
        truncated=truncated,
        payload_bytes=payload_bytes,
        # From the input as received, before the payload capture setting drops it.
        request_hash=span.request_hash or request_hash(span.model, span.input),
        finish_reason=canonical_finish_reason(raw_finish_reason(span.finish_reason, attributes)),
        prompt_version_id=span.prompt_version_id,
        trace=trace,
    )


@dataclass(frozen=True)
class _Usage:
    """The checked usage of a span; every field None when it sent no usage."""

    input_tokens: int | None = None
    output_tokens: int | None = None
    cached_tokens: int | None = None
    cache_write_tokens: int | None = None
    cache_write_1h_tokens: int | None = None
    service_tier: str | None = None
    web_search_requests: int | None = None


def _usage(span: SpanIn) -> _Usage:
    """The usage as sent, once the parts of the prompt are known to fit inside it.

    `input_tokens` is the whole prompt, cache reads and writes included, so reads plus writes
    cannot exceed it, and the 1-hour writes are a subset of all writes. A 1-hour count without a
    total is refused here: the database check compares with NULL and would let it through.
    """
    usage = span.usage
    if usage is None:
        return _Usage()
    total, reads, writes, writes_1h = (
        usage.input_tokens,
        usage.cached_tokens,
        usage.cache_write_tokens,
        usage.cache_write_1h_tokens,
    )
    if reads is not None and total is not None and reads > total:
        raise SpanRejectedError("usage.cached_tokens: cannot exceed usage.input_tokens")
    if writes is not None and total is not None and (reads or 0) + writes > total:
        raise SpanRejectedError(
            "usage.cache_write_tokens: cached_tokens + cache_write_tokens cannot exceed "
            "usage.input_tokens"
        )
    if writes_1h is not None:
        if writes is None:
            raise SpanRejectedError(
                "usage.cache_write_1h_tokens: requires usage.cache_write_tokens"
            )
        if writes_1h > writes:
            raise SpanRejectedError(
                "usage.cache_write_1h_tokens: cannot exceed usage.cache_write_tokens"
            )
    searches = usage.server_tool_use.web_search_requests if usage.server_tool_use else None
    return _Usage(
        total, usage.output_tokens, reads, writes, writes_1h, usage.service_tier, searches
    )


def _cost(
    span: SpanIn, prices: PriceBook, usage: _Usage, modifiers: tuple[str, ...]
) -> tuple[Decimal | None, Decimal | None, str | None]:
    """The span's cost, its fee part and the price version used; each None when unknown.

    A fee is known without the token cost (a cut stream that still counted searches): the fee is
    then stored while the cost and version stay None, never a partial total.
    """
    if (
        span.provider == "google"
        and span.attributes.get("spanlight.gateway.surface") == "generate_content"
        and span.attributes.get("usage.unpriced_reason") == "gemini_billing_dimensions"
    ):
        return None, None, None
    if span.attributes.get("spanlight.gateway.surface") in ("chat_completions", "responses"):
        reason = span.attributes.get("usage.unpriced_reason")
        if reason == "provider_billing_dimensions" or (
            reason == "deepseek_billing_schedule"
            and canonical_provider(span.provider) == "deepseek"
        ):
            return None, None, None
    cost = prices.cost(
        provider=span.provider,
        model=span.model,
        at=span.start_time,
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
        cached_tokens=usage.cached_tokens,
        cache_write_tokens=usage.cache_write_tokens,
        cache_write_1h_tokens=usage.cache_write_1h_tokens,
        service_tier=usage.service_tier,
        web_search_requests=usage.web_search_requests,
        modifiers=modifiers,
    )
    if cost is None:
        return None, None, None
    if cost.cost_usd is not None and cost.cost_usd >= MAX_STORED_COST:
        # Only an organization's own price override can price a call this high.
        raise SpanRejectedError("usage: the cost at this model's price is too large to store")
    return cost.cost_usd, cost.fee_usd, cost.pricing_version


def _payloads(span: SpanIn, capture_payloads: bool, contacts: bool) -> tuple[Any, Any, bool, int]:
    """The input and output to store, whether either was truncated, and their stored bytes."""
    if not capture_payloads:
        return None, None, False, 0
    stored_input, input_truncated, input_bytes = _prepare_payload(span.input, contacts)
    stored_output, output_truncated, output_bytes = _prepare_payload(span.output, contacts)
    truncated = input_truncated or output_truncated or span.truncated
    return stored_input, stored_output, truncated, input_bytes + output_bytes


def prepare_span_payloads(
    span: dict[str, Any], *, capture_payloads: bool, redact_contacts: bool = False
) -> tuple[dict[str, Any], bool, int]:
    """A raw span with `input` and `output` already as they will be stored, the flag, and the
    payloads' stored bytes.

    For a caller that holds spans before writing them (the gateway recorder's queue): what it
    holds is then bounded by `MAX_PAYLOAD_BYTES` per payload and already redacted. Without
    payload capture both are dropped. Pass the flag as `IngestTarget.prepared_truncated`, so
    ingestion stores the payloads as they are instead of preparing them a second time.
    """
    if not capture_payloads:
        return {**span, "input": None, "output": None}, False, 0
    stored_input, input_truncated, input_bytes = _prepare_payload(
        span.get("input"), redact_contacts
    )
    stored_output, output_truncated, output_bytes = _prepare_payload(
        span.get("output"), redact_contacts
    )
    prepared = {**span, "input": stored_input, "output": stored_output}
    return prepared, input_truncated or output_truncated, input_bytes + output_bytes


def stored_payload_bytes(*payloads: Any) -> int:
    """The JSON bytes of payloads already prepared for storage; a missing one counts 0."""
    return sum(_json_size(payload) for payload in payloads if payload is not None)


def _attributes(span: SpanIn, contacts: bool) -> dict[str, Any]:
    """The redacted attributes, holding the span's raw `finish_reason` when it sent one.

    The `finish_reason` column holds the canonical value; the provider's own stays here. Malformed
    `provider.*` values are dropped whoever sent them.
    """
    attributes = clean_provider_attributes(redact_json(span.attributes, contacts=contacts))
    # Evidence is attached only after the gateway's send and span commit are confirmed.
    attributes.pop(CASE_ATTRIBUTE, None)
    if span.finish_reason and attributes.get("finish_reason") is None:
        attributes["finish_reason"] = redact_text(span.finish_reason, contacts=contacts)
    if _json_size(attributes) > MAX_ATTRIBUTES_BYTES:
        raise SpanRejectedError(f"attributes: exceed {MAX_ATTRIBUTES_BYTES} bytes")
    return attributes


def _check_span(span: SpanIn, now: datetime) -> None:
    """The semantic checks a schema cannot express: time ordering, plausible times, parentage."""
    if span.end_time < span.start_time:
        raise SpanRejectedError("end_time: must not be before start_time")
    if span.start_time < now - MAX_SPAN_AGE:
        raise SpanRejectedError("start_time: older than the maximum retention of 90 days")
    if span.end_time > now + MAX_CLOCK_SKEW:
        raise SpanRejectedError("end_time: is in the future")
    if span.parent_span_id == span.span_id:
        raise SpanRejectedError("parent_span_id: a span cannot be its own parent")


def _json_size(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode())


def _prepare_payload(value: Any, contacts: bool) -> tuple[Any, bool, int]:
    """Redact, then truncate to MAX_PAYLOAD_BYTES; also the stored size in bytes.

    Redaction runs first so a secret straddling the cut can never survive in
    partial form. An oversized payload is replaced by a string holding the
    start of its JSON text, and the span is flagged `truncated`.
    """
    if value is None:
        return None, False, 0
    redacted = redact_json(value, contacts=contacts)
    serialized = json.dumps(redacted, ensure_ascii=False, separators=(",", ":"))
    encoded = serialized.encode()
    if len(encoded) <= MAX_PAYLOAD_BYTES:
        return redacted, False, len(encoded)
    preview = encoded[:MAX_PAYLOAD_BYTES].decode(errors="ignore")
    # Counted as its text, not its JSON-escaped form: the budgets bound memory held as strings.
    return preview, True, len(preview.encode())
