import httpx
import parlant.adapters.tracing.opentelemetry as parlant_otel
import pytest
from opentelemetry import context, propagate, trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from travel_agent import otel_context

TRACE_ID = "4bf92f3577b34da6a3ce929d0e0e4736"
PARENT_ID = "00f067aa0ba902b7"
TRACEPARENT = f"00-{TRACE_ID}-{PARENT_ID}-01"


@pytest.fixture
def tracer():
    otel_context.install()
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    t = parlant_otel.OpenTelemetryTracer()
    t._tracer = provider.get_tracer("test")
    t.exporter = exporter
    return t


def test_root_span_continues_the_callers_trace(tracer):
    token = context.attach(propagate.extract({"traceparent": TRACEPARENT}))
    try:
        with tracer.span("http.request"), tracer.span("session.create_event"):
            pass
    finally:
        context.detach(token)
    spans = {s.name: s for s in tracer.exporter.get_finished_spans()}
    root, child = spans["http.request"], spans["session.create_event"]
    assert f"{root.context.trace_id:032x}" == TRACE_ID
    assert f"{root.parent.span_id:016x}" == PARENT_ID
    assert child.context.trace_id == root.context.trace_id
    assert child.parent.span_id == root.context.span_id
    assert parlant_otel.generate_id is not None
    assert tracer._trace_id.get() == ""


def test_without_a_caller_parlant_starts_its_own_trace(tracer):
    with tracer.span("http.request"):
        pass
    (span,) = tracer.exporter.get_finished_spans()
    assert f"{span.context.trace_id:032x}" != TRACE_ID


async def test_outbound_requests_carry_the_current_span():
    provider = TracerProvider()
    with provider.get_tracer("test").start_as_current_span("turn") as span:
        request = httpx.Request("POST", "http://api/api/kb/search")
        await otel_context.inject_trace_context(request)
    trace_id = f"{span.get_span_context().trace_id:032x}"
    assert request.headers["traceparent"].split("-")[1] == trace_id


async def test_middleware_sets_the_context_for_the_request():
    seen = {}

    async def app(scope, receive, send):
        seen["trace_id"] = trace.get_current_span().get_span_context().trace_id

    middleware = otel_context.TraceContextMiddleware(app)
    scope = {"type": "http", "headers": [(b"traceparent", TRACEPARENT.encode())]}
    await middleware(scope, None, None)
    assert f"{seen['trace_id']:032x}" == TRACE_ID
    assert not trace.get_current_span().get_span_context().is_valid
