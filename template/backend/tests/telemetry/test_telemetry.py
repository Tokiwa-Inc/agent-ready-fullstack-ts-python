"""Traces and metrics: what leaves the process, and what never does.

Driven through a real `TestClient` against an app instrumented with in-memory exporters, so
what is asserted is what an OTLP exporter would have been handed.
"""

import json
import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from opentelemetry import trace
from opentelemetry.instrumentation.asyncpg import AsyncPGInstrumentor
from opentelemetry.propagate import get_global_textmap
from opentelemetry.sdk.metrics.export import HistogramDataPoint, InMemoryMetricReader
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import SpanKind, Status, StatusCode

from app import first_draw_meters, serve, telemetry
from app.deployment import RESOURCE_ATTRIBUTES_ENV
from app.jobs import kinds
from app.main import ROUTERS
from app.store import Connections, Database
from app.store.memory import MemoryDatabase
from app.waits import REQUEST_BUDGET_SECONDS
from tests.bounds import watched_bounds
from tests.conftest import Logged
from tests.doubles import CANARY, telemetry_settings
from tests.responses.doubles import finite_router, unfinished_router
from tests.routed import assembled
from tests.widgets import with_widgets

STATE_CANARY = "canary6f1e2d"
CALLER_TRACE = "4bf92f3577b34da6a3ce929d0e0e4736"
CALLER_SPAN = "00f067aa0ba902b7"
TRACEPARENT = f"00-{CALLER_TRACE}-{CALLER_SPAN}-01"
TRACESTATE = f"vendor={STATE_CANARY}"


@dataclass
class Instrumented:
    client: TestClient
    app: FastAPI
    spans: InMemorySpanExporter
    metrics: InMemoryMetricReader
    instruments: telemetry.Instruments

    def finished(self) -> tuple[ReadableSpan, ...]:
        self.instruments.tracer_provider.force_flush()
        return self.spans.get_finished_spans()

    def servers(self) -> list[ReadableSpan]:
        return [one for one in self.finished() if one.kind is SpanKind.SERVER]

    def points(self) -> list[tuple[str, Any]]:
        collected = self.metrics.get_metrics_data()
        assert collected is not None
        return [
            (metric.name, point)
            for resource in collected.resource_metrics
            for scope in resource.scope_metrics
            for metric in scope.metrics
            for point in metric.data.data_points
        ]

    def data_points(self) -> list[tuple[str, dict[str, Any]]]:
        return [(name, dict(point.attributes or {})) for name, point in self.points()]

    def durations(self) -> list[dict[str, Any]]:
        return [
            attrs for name, attrs in self.data_points() if name == "http.server.request.duration"
        ]


def instrumented(database: Database, *, trust: bool, ratio: float = 1.0) -> Iterator[Instrumented]:
    app = with_widgets(assembled(*ROUTERS, database=database))

    @app.get("/raises")
    async def raises() -> None:
        raise RuntimeError(CANARY)

    @app.get("/describes")
    async def describes() -> None:
        trace.get_current_span().set_status(Status(StatusCode.ERROR, CANARY))

    spans = InMemorySpanExporter()
    metrics = InMemoryMetricReader()
    settings = telemetry_settings(sampling_ratio=ratio, trust_inbound_context=trust)
    instruments = telemetry.instrument(app, settings, spans, metrics)
    with TestClient(app, raise_server_exceptions=False) as client:
        yield Instrumented(client, app, spans, metrics, instruments)
    instruments.shutdown()


@pytest.fixture
def untrusting(database: Database) -> Iterator[Instrumented]:
    yield from instrumented(database, trust=False)


@pytest.fixture
def trusting(database: Database) -> Iterator[Instrumented]:
    yield from instrumented(database, trust=True)


@pytest.fixture
def unsampled(database: Database) -> Iterator[Instrumented]:
    yield from instrumented(database, trust=False, ratio=0.0)


@pytest.fixture
def trusting_unsampled(database: Database) -> Iterator[Instrumented]:
    yield from instrumented(database, trust=True, ratio=0.0)


def trace_of(span: ReadableSpan) -> str:
    assert span.context is not None
    return format(span.context.trace_id, "032x")


def everything_in(span: ReadableSpan) -> str:
    return json.dumps(
        {
            "name": span.name,
            "attributes": dict(span.attributes or {}),
            "events": [(one.name, dict(one.attributes or {})) for one in span.events],
            "status": span.status.description,
            "links": [dict(one.attributes or {}) for one in span.links],
            "states": [
                str(one.trace_state)
                for one in (span.context, span.parent, *(link.context for link in span.links))
                if one is not None
            ],
        }
    )


@pytest.fixture
def versioned(monkeypatch: pytest.MonkeyPatch, database: Database) -> Iterator[Instrumented]:
    """A version that needs decoding: the one two readers of the variable could read apart."""
    monkeypatch.setenv(RESOURCE_ATTRIBUTES_ENV, "service.version=1.4.2%2Bbuild.7")
    yield from instrumented(database, trust=False)


def test_a_span_names_the_version_every_log_line_names(
    versioned: Instrumented, logged: Logged
) -> None:
    """Two readers of one variable: the SDK for the spans, `app.wiring` for the log."""
    versioned.client.get("/widgets")

    [server] = versioned.servers()

    assert server.resource.attributes["service.version"] == "1.4.2+build.7"
    assert {line["service.version"] for line in logged()} == {"1.4.2+build.7"}


@pytest.mark.parametrize(
    "path", ["/widgets/does-not-exist", "/shelves/top/widgets/does-not-exist", "/no-route"]
)
def test_the_log_and_the_span_name_one_request_by_the_same_route(
    untrusting: Instrumented, logged: Logged, path: str
) -> None:
    """Two readers of one route: the instrumentation for the span, `app.log` for the line. A
    route that reads one way in the trace and another in the log cannot be joined across them."""
    untrusting.client.get(path)

    [server] = untrusting.servers()
    [line] = [one for one in logged() if one["message"] == "request completed"]

    assert server.attributes is not None
    assert line["http.route"] == server.attributes.get("http.route")


def test_a_request_is_one_server_span_named_by_its_route_with_only_declared_attributes(
    untrusting: Instrumented,
) -> None:
    untrusting.client.get("/widgets/does-not-exist")

    [span] = untrusting.servers()

    assert span.name == "GET /widgets/{id}"
    assert span.attributes is not None
    assert span.attributes["http.route"] == "/widgets/{id}"
    assert span.attributes["http.response.status_code"] == 404
    assert set(span.attributes) <= telemetry.SPAN_ATTRIBUTES
    assert span.events == ()


def test_the_request_duration_is_recorded_by_route_template_with_no_exemplar(
    untrusting: Instrumented,
) -> None:
    untrusting.client.get("/widgets")

    points = untrusting.points()
    durations = [dict(p.attributes or {}) for n, p in points if n == "http.server.request.duration"]

    assert durations == [
        {"http.request.method": "GET", "http.route": "/widgets", "http.response.status_code": 200}
    ]
    for _, point in points:
        assert set(point.attributes or {}) <= telemetry.METRIC_ATTRIBUTES
        assert list(getattr(point, "exemplars", [])) == []


def test_nothing_the_request_carried_leaves_in_a_span_or_a_metric(
    untrusting: Instrumented,
) -> None:
    untrusting.client.post(
        f"/widgets?note={CANARY}",
        json={"name": CANARY},
        headers={
            "x-note": CANARY,
            "baggage": f"user={CANARY}",
            "user-agent": CANARY,
            "traceparent": TRACEPARENT,
            "tracestate": TRACESTATE,
        },
    )
    untrusting.client.get(f"/widgets/{CANARY}")
    untrusting.client.post("/widgets", json={"name": {"nested": CANARY}})
    untrusting.client.get(f"/no-route/{CANARY}")
    untrusting.client.get("/raises")
    untrusting.client.get("/describes")

    exported = "".join(everything_in(one) for one in untrusting.finished())

    assert len(untrusting.servers()) == 6
    assert len(untrusting.durations()) >= 4
    assert CANARY not in exported
    assert STATE_CANARY not in exported
    assert CANARY not in json.dumps(untrusting.data_points())


def test_an_exception_is_named_by_its_status_and_never_by_its_message(
    untrusting: Instrumented,
) -> None:
    untrusting.client.get("/raises")

    [span] = untrusting.servers()

    assert span.status.status_code is StatusCode.ERROR
    assert span.status.description is None
    assert span.events == ()
    assert span.attributes is not None
    assert span.attributes["error.type"] == "500"


def test_a_caller_from_outside_starts_a_new_trace_and_is_kept_as_a_link(
    untrusting: Instrumented,
) -> None:
    untrusting.client.get("/widgets", headers={"traceparent": TRACEPARENT})

    [span] = untrusting.servers()

    assert trace_of(span) != CALLER_TRACE
    assert span.parent is None
    [link] = span.links
    assert format(link.context.trace_id, "032x") == CALLER_TRACE
    assert format(link.context.span_id, "016x") == CALLER_SPAN


def test_a_trusted_caller_is_continued_in_the_same_trace(trusting: Instrumented) -> None:
    trusting.client.get("/widgets", headers={"traceparent": TRACEPARENT, "tracestate": TRACESTATE})

    [span] = trusting.servers()

    assert trace_of(span) == CALLER_TRACE
    assert STATE_CANARY not in everything_in(span)
    assert span.parent is not None
    assert format(span.parent.span_id, "016x") == CALLER_SPAN
    assert span.links == ()


def test_a_trusted_caller_decides_whether_its_trace_is_sampled(
    trusting_unsampled: Instrumented,
) -> None:
    trusting_unsampled.client.get("/widgets", headers={"traceparent": TRACEPARENT})
    trusting_unsampled.client.get("/widgets")

    [span] = trusting_unsampled.servers()

    assert trace_of(span) == CALLER_TRACE


def test_every_log_line_written_in_a_sampled_request_names_its_trace_and_span(
    untrusting: Instrumented, logged: Logged
) -> None:
    logged()
    untrusting.client.get("/widgets")

    [span] = untrusting.servers()
    [line] = [one for one in logged() if one["message"] == "request completed"]

    assert line["trace_id"] == trace_of(span)
    assert len(line["span_id"]) == 16


def test_a_span_outside_any_request_starts_no_trace(untrusting: Instrumented) -> None:
    tracer = untrusting.instruments.tracer_provider.get_tracer(__name__)
    for kind in set(SpanKind) - {SpanKind.SERVER}:
        tracer.start_span("SELECT", kind=kind).end()
    untrusting.client.get("/widgets")

    assert [one.name for one in untrusting.finished()] == ["GET /widgets"]


def test_a_request_sampled_out_exports_no_span_and_logs_no_trace_but_is_still_measured(
    unsampled: Instrumented, logged: Logged
) -> None:
    logged()
    unsampled.client.get("/widgets")

    lines = logged()

    assert unsampled.finished() == ()
    assert [one for one in lines if "trace_id" in one] == []
    assert len(unsampled.durations()) == 1


def test_an_attribute_left_out_is_reported_once_by_name_and_never_by_value(
    untrusting: Instrumented, logged: Logged
) -> None:
    untrusting.client.get(f"/widgets?note={CANARY}")
    untrusting.client.get(f"/widgets?note={CANARY}")
    untrusting.finished()

    dropped = [one["attribute"] for one in logged() if one["message"] == "span attribute dropped"]

    assert "url.query" in dropped
    assert len(dropped) == len(set(dropped))
    assert CANARY not in json.dumps(dropped)


def test_a_probe_is_neither_traced_nor_measured_and_a_route_named_like_one_is(
    untrusting: Instrumented,
) -> None:
    untrusting.client.get("/health")
    untrusting.client.get("/ready")
    untrusting.client.get("/widgets/health")
    untrusting.client.get("/widgets")

    routes = {attrs["http.route"] for attrs in untrusting.durations()}

    assert sorted(one.name for one in untrusting.servers()) == ["GET /widgets", "GET /widgets/{id}"]
    assert routes == {"/widgets", "/widgets/{id}"}


@pytest.mark.parametrize("path", ["/health", "/ready"])
def test_a_probe_under_the_one_origin_prefix_is_a_probe_too(path: str) -> None:
    assert re.search(telemetry.PROBES, f"http://testserver{serve.PREFIX}{path}")
    assert not re.search(telemetry.PROBES, f"http://testserver{serve.PREFIX}/widgets{path}")


def test_a_loop_delay_is_recorded_in_seconds_in_its_own_buckets(untrusting: Instrumented) -> None:
    untrusting.instruments.loop_delay()(0.3)

    [point] = [point for name, point in untrusting.points() if name == telemetry.LOOP_DELAY]
    assert point.sum == 0.3
    assert tuple(point.explicit_bounds) == telemetry.LOOP_DELAY_BUCKETS
    assert dict(point.attributes or {}) == {}


def a_first_draw(route: str) -> dict[str, Any]:
    return {
        "kind": "first_draw",
        "route": route,
        "requests": 2,
        "rounds": 1,
        "bytes": 4200,
        "milliseconds": 640,
    }


def test_a_first_draw_is_recorded_in_each_of_its_histograms_named_by_its_screen(
    untrusting: Instrumented,
) -> None:
    answered = untrusting.client.post(
        "/client-events", json={"events": [a_first_draw("/widgets/$id")]}
    )

    assert answered.status_code == 204
    recorded = {
        name: (point.sum, dict(point.attributes or {}))
        for name, point in untrusting.points()
        if name.startswith("app.first_draw.")
    }
    screen = {first_draw_meters.SCREEN: "/widgets/$id"}
    assert recorded == {
        first_draw_meters.FIRST_DRAW_DURATION: (0.64, screen),
        first_draw_meters.FIRST_DRAW_REQUESTS: (2, screen),
        first_draw_meters.FIRST_DRAW_ROUNDS: (1, screen),
        first_draw_meters.FIRST_DRAW_SIZE: (4200, screen),
    }


def test_a_screen_past_the_cap_counts_as_other_and_is_reported_once(
    untrusting: Instrumented, logged: Logged
) -> None:
    routes = [f"/screen{index}" for index in range(first_draw_meters.SCREENS_AT_MOST + 2)]
    for route in routes:
        untrusting.client.post("/client-events", json={"events": [a_first_draw(route)]})

    screens = {
        attrs[first_draw_meters.SCREEN]
        for name, attrs in untrusting.data_points()
        if name == first_draw_meters.FIRST_DRAW_DURATION
    }
    assert screens == {*routes[: first_draw_meters.SCREENS_AT_MOST], first_draw_meters.OTHER_SCREEN}
    over = [line for line in logged() if line["message"] == "screens over the cap"]
    assert [line["at_most"] for line in over] == [first_draw_meters.SCREENS_AT_MOST]


def test_a_process_that_serves_no_request_measures_its_loop_and_instruments_nothing_else() -> None:
    metrics = InMemoryMetricReader()
    propagator = get_global_textmap()
    meters = telemetry.meters(telemetry_settings(), metrics)
    try:
        meters.loop_delay()(0.3)
        collected = metrics.get_metrics_data()
    finally:
        meters.shutdown()

    assert collected is not None
    [resource] = collected.resource_metrics
    [point] = [
        point
        for scope in resource.scope_metrics
        for metric in scope.metrics
        if metric.name == telemetry.LOOP_DELAY
        for point in metric.data.data_points
        if isinstance(point, HistogramDataPoint)
    ]
    assert point.sum == 0.3
    assert resource.resource.attributes["service.name"] == "tasks-test"
    assert not AsyncPGInstrumentor().is_instrumented_by_opentelemetry
    assert get_global_textmap() is propagator


class CountsItsConnections(MemoryDatabase):
    def connections(self) -> Connections:
        return Connections(pool="counted", used=0, idle=0, max_size=1)


def test_a_substrate_that_counts_its_connections_and_times_no_wait_is_refused(
    untrusting: Instrumented,
) -> None:
    with pytest.raises(TypeError, match="time_waits"):
        untrusting.instruments.observe(CountsItsConnections(seed_tenant="t", kinds=kinds))


@pytest.mark.usefixtures("untrusting")
def test_a_second_app_in_the_same_process_refuses_to_be_instrumented(database: Database) -> None:
    with pytest.raises(RuntimeError, match="already instrumented"):
        telemetry.instrument(
            with_widgets(assembled(*ROUTERS, database=database)),
            telemetry_settings(),
            InMemorySpanExporter(),
            InMemoryMetricReader(),
        )


def test_an_app_with_no_endpoint_is_not_instrumented(logged: Logged, database: Database) -> None:
    app = with_widgets(assembled(*ROUTERS, database=database))

    with TestClient(app) as client:
        client.get("/widgets")

    assert app.state.instruments is None
    assert all("trace_id" not in line for line in logged())


@pytest.mark.parametrize("one_origin", [False, True])
@pytest.mark.parametrize("path", ["/body/1025", "/unfinished"])
def test_a_response_refusal_has_the_final_status_in_the_span_and_metric(
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: "Path",
    one_origin: bool,
    path: str,
    logged: Logged,
) -> None:

    monkeypatch.setenv("RESPONSE_MAX_BYTES", "1024")
    monkeypatch.setenv("RESPONSE_CEILING_BYTES", "1024")
    app = assembled(finite_router(), unfinished_router(), database=database)
    spans = InMemorySpanExporter()
    metrics = InMemoryMetricReader()
    instruments = telemetry.instrument(app, telemetry_settings(), spans, metrics)
    (tmp_path / "index.html").write_text("shell")
    server = serve.create_server(tmp_path, app) if one_origin else app
    with TestClient(server) as client:
        with watched_bounds() as bounds:
            if path == "/unfinished":
                bounds.at_once(REQUEST_BUDGET_SECONDS)
            response = client.get(f"/api{path}" if one_origin else path)
        observed = Instrumented(client, app, spans, metrics, instruments)
        assert response.status_code == 500
        lines = logged()
        expected = "response timed out" if path == "/unfinished" else "response too large"
        assert any(line["message"] == expected for line in lines)
        assert any(
            line["message"] == "request completed" and line["http.response.status_code"] == 500
            for line in lines
        )
        attributes = observed.servers()[0].attributes
        assert attributes is not None
        assert attributes["http.response.status_code"] == 500
        assert observed.durations()[0]["http.response.status_code"] == 500
    instruments.shutdown()
