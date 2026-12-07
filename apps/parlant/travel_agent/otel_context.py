"""Joins Parlant's traces to the API's, both ways.

Parlant 4.x starts every request in a trace of its own: its tracer's root span
makes up a trace id and a parent span id, ignoring the caller's `traceparent`.
So the API's request and Parlant's turn land in separate traces.

- `TraceContextMiddleware` reads the incoming `traceparent` into the OTel
  context for the request.
- `install()` makes the tracer's root span continue that trace, as a child of
  the caller's span, when there is one.
- `inject_trace_context` is an httpx request hook that sends `traceparent` on
  Parlant's own calls to the API (knowledge base, web search, intake), so
  those requests join the turn's trace too.

Re-check on Parlant upgrades, like `anthropic_thinking` and `otel_quiet`.
"""

from collections.abc import Generator, Mapping
from contextlib import contextmanager

import httpx
import parlant.adapters.tracing.opentelemetry as parlant_otel
from opentelemetry import context, propagate, trace
from opentelemetry.util.types import AttributeValue

_original_span = parlant_otel.OpenTelemetryTracer.span
_PATCHED = "_travel_agent_trace_context"


class TraceContextMiddleware:
    """ASGI middleware: the request's `traceparent`, if any, becomes the current context."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = {k.decode("latin-1"): v.decode("latin-1") for k, v in scope.get("headers", [])}
        token = context.attach(propagate.extract(headers))
        try:
            await self.app(scope, receive, send)
        finally:
            context.detach(token)


def _remote_parent() -> trace.SpanContext | None:
    span_context = trace.get_current_span().get_span_context()
    return span_context if span_context.is_valid and span_context.is_remote else None


@contextmanager
def _span(
    self: parlant_otel.OpenTelemetryTracer,
    span_id: str,
    attributes: Mapping[str, AttributeValue] = {},
) -> Generator[None, None, None]:
    """Parlant's span, continuing the caller's trace when it is a root span.

    Parlant seeds a root span from its trace-id contextvar and from
    `generate_id()` for the parent span id. Both are read before the first
    yield, with no await in between, so swapping them here is contained.
    """
    parent = None if self._spans.get() else _remote_parent()
    if parent is None:
        with _original_span(self, span_id, attributes):
            yield
        return
    original_generate_id = parlant_otel.generate_id
    trace_token = self._trace_id.set(f"{parent.trace_id:032x}")
    parlant_otel.generate_id = lambda *args, **kwargs: f"{parent.span_id:016x}"
    cm = _original_span(self, span_id, attributes)
    try:
        cm.__enter__()
    finally:
        parlant_otel.generate_id = original_generate_id
    try:
        yield
    except BaseException as exc:
        if not cm.__exit__(type(exc), exc, exc.__traceback__):
            raise
    else:
        cm.__exit__(None, None, None)
    finally:
        self._trace_id.reset(trace_token)


def install() -> None:
    """Makes Parlant's root spans continue an incoming trace. Idempotent."""
    if getattr(parlant_otel.OpenTelemetryTracer, _PATCHED, False):
        return
    parlant_otel.OpenTelemetryTracer.span = _span  # type: ignore[method-assign]
    setattr(parlant_otel.OpenTelemetryTracer, _PATCHED, True)


async def configure_api(app) -> None:
    """`p.Server(configure_api=...)`: adds the middleware outside Parlant's own."""
    app.add_middleware(TraceContextMiddleware)


async def inject_trace_context(request: httpx.Request) -> None:
    """httpx request hook: sends the current span as `traceparent`."""
    propagate.inject(request.headers)
