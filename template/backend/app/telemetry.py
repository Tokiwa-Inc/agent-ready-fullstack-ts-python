"""Traces and metrics, sent over OTLP to the Collector a deployment names.

`app.main` imports this module only when `wiring.build_telemetry` returns settings. Then every
request is a server span named by its route template, every query it makes a database span, and
every request adds to `http.server.request.duration`; `/health` and `/ready` are left out. Only a
request starts a trace. A query exports a span only inside a traced request. A pooled substrate
reports its connections as `db.client.connection.count`, by state, and as
`db.client.connection.max`, each wait for one to `CONNECTION_WAIT`, and how long each one was
lent to `CONNECTION_USE`. Each tick of
`app.loop_watch` adds how late it ran to `LOOP_DELAY`. A process that serves no request, such as
`app.worker`, gets `meters`: the same metrics of its pool and its loop, and no trace. This module
instruments and `app.log` reads the current span; ruff refuses `opentelemetry` anywhere else.

**What leaves the process is declared here.** A span keeps only the attributes in
`SPAN_ATTRIBUTES`, its status code, none of its events and no caller's `tracestate`; a
metric keeps only `METRIC_ATTRIBUTES` and carries no exemplars. A span attribute left out is reported once, by
name. A caller's trace context
is continued only when the deployment trusts its callers, and is otherwise a link on a new
trace. `docs/adr/template/0012` holds the reasoning.
"""

import os
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import Final, final, override

from fastapi import FastAPI
from opentelemetry import trace
from opentelemetry.context import Context, create_key, get_value, set_value
from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.instrumentation.asyncpg import AsyncPGInstrumentor
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.metrics import CallbackOptions, Observation
from opentelemetry.propagate import set_global_textmap
from opentelemetry.propagators.textmap import (
    CarrierT,
    Getter,
    Setter,
    TextMapPropagator,
    default_getter,
    default_setter,
)
from opentelemetry.sdk.metrics import AlwaysOffExemplarFilter, MeterProvider
from opentelemetry.sdk.metrics.export import MetricReader, PeriodicExportingMetricReader
from opentelemetry.sdk.metrics.view import View
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, Span, SpanProcessor, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExporter, SpanExportResult
from opentelemetry.sdk.trace.sampling import (
    Decision,
    ParentBased,
    Sampler,
    SamplingResult,
    TraceIdRatioBased,
)
from opentelemetry.trace import Link, SpanContext, SpanKind, Status, TraceState
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator
from opentelemetry.util.types import Attributes

from app import log
from app.deployment import SEMCONV_ENV, STABLE_SEMCONV
from app.models import FirstDraw
from app.store import Database, Pooled
from app.wiring import TelemetrySettings

SPAN_ATTRIBUTES: Final = frozenset(
    {
        "http.request.method",
        "http.route",
        "http.response.status_code",
        "error.type",
        "url.scheme",
        "network.protocol.version",
        "db.system.name",
        "db.namespace",
        "db.operation.name",
        "db.collection.name",
    }
)
"""The span attributes that may leave the process. Never a path, a query string, a header, an
address, a user agent or query text."""

HOLDER: Final = "app.connection.holder"
"""The attribute of `CONNECTION_WAIT` and `CONNECTION_USE` that names the holder, as
`app.units.Holder.name` gives it."""

SCREEN: Final = "app.screen"
"""The attribute of each first-draw histogram that names the screen: the router's route id, as the
browser reported it."""

METRIC_ATTRIBUTES: Final = frozenset(
    {
        SCREEN,
        "http.request.method",
        "http.route",
        "http.response.status_code",
        "error.type",
        "db.client.connection.state",
        "db.client.connection.pool.name",
        HOLDER,
    }
)
"""The metric attributes that may leave the process. Never a tenant or a user."""

LOOP_DELAY: Final = "asyncio.event_loop.delay"
"""The histogram of how late each tick of `app.loop_watch` ran, in seconds."""

LOOP_DELAY_BUCKETS: Final = (0.001, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60)
"""The bucket boundaries of `LOOP_DELAY`, in seconds."""

CONNECTION_WAIT: Final = "db.client.connection.wait_time"
"""The histogram of how long each wait for a pooled connection took, in seconds: a wait that
ended in a connection, or in `AcquireTimedOut`."""

CONNECTION_WAIT_BUCKETS: Final = (0.001, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10)
"""The bucket boundaries of `CONNECTION_WAIT` and `CONNECTION_USE`, in seconds."""

CONNECTION_USE: Final = "db.client.connection.use_time"
"""The histogram of how long each pooled connection was lent, in seconds: from the end of the
wait that took it to its return to the pool."""

FIRST_DRAW_DURATION: Final = "app.first_draw.duration"
"""The histogram of how long each first draw took in the browser, in seconds: from the start of
the navigation to the last answer the draw read."""

FIRST_DRAW_DURATION_BUCKETS: Final = (0.1, 0.25, 0.5, 1, 1.5, 2, 3, 5, 8, 13, 20, 30, 60)
"""The bucket boundaries of `FIRST_DRAW_DURATION`, in seconds."""

FIRST_DRAW_REQUESTS: Final = "app.first_draw.requests"
"""The histogram of how many requests each first draw sent."""

FIRST_DRAW_ROUNDS: Final = "app.first_draw.rounds"
"""The histogram of how many rounds each first draw read in."""

FIRST_DRAW_COUNT_BUCKETS: Final = (0, 1, 2, 3, 4, 5, 6, 8, 10, 15, 20)
"""The bucket boundaries of `FIRST_DRAW_REQUESTS` and `FIRST_DRAW_ROUNDS`."""

FIRST_DRAW_SIZE: Final = "app.first_draw.size"
"""The histogram of how many bytes the answers of each first draw held, as the browser received
them."""

FIRST_DRAW_SIZE_BUCKETS: Final = (
    1_000,
    10_000,
    50_000,
    100_000,
    250_000,
    500_000,
    1_000_000,
    2_500_000,
    5_000_000,
    10_000_000,
)
"""The bucket boundaries of `FIRST_DRAW_SIZE`, in bytes."""

SCREENS_AT_MOST: Final = 100
"""The most screens one process names in `SCREEN`. It names each later one `OTHER_SCREEN`."""

OTHER_SCREEN: Final = "other"
"""What `SCREEN` says for a screen past `SCREENS_AT_MOST`."""

PROBES: Final = r"^https?://[^/]+(/api)?/(health|ready)$"
"""The URLs never traced or measured: the two probes, bare or under `app.serve`'s prefix."""

_CALLER: Final = create_key("untrusted-caller")


class _Screens:
    """The screens one process names in `SCREEN`: the first `SCREENS_AT_MOST` it hears of."""

    def __init__(self) -> None:
        self._named: set[str] = set()
        self._over: bool = False

    def name(self, screen: str) -> str:
        if screen in self._named:
            return screen
        if len(self._named) < SCREENS_AT_MOST:
            self._named.add(screen)
            return screen
        if not self._over:
            self._over = True
            log.screens_over_the_cap(SCREENS_AT_MOST)
        return OTHER_SCREEN


@dataclass(frozen=True)
class Meters:
    """The metrics of one process: its pool, its waits for a connection and how late its event
    loop ran. `meters` builds them for a process that serves no request. `Instruments` adds the
    traces and metrics of a request."""

    meter_provider: MeterProvider

    def observe(self, database: Database) -> None:
        """Report the connections of `database` at every collection, each wait for one to
        `CONNECTION_WAIT`, and how long each one was lent to `CONNECTION_USE`. A substrate with
        no pool has no connections to count, and is not observed. Raises `TypeError` for a
        substrate that counts its connections and does not time its waits and its uses."""
        if not isinstance(database, Pooled):
            if hasattr(database, "connections"):
                raise TypeError(
                    f"{type(database).__name__} counts its connections and has no `time_waits` "
                    "or `time_uses`: give it both, or telemetry reports none of its pool"
                )
            return

        def count(_options: CallbackOptions) -> Iterable[Observation]:
            now = database.connections()
            pool = {"db.client.connection.pool.name": now.pool}
            return [
                Observation(now.used, {**pool, "db.client.connection.state": "used"}),
                Observation(now.idle, {**pool, "db.client.connection.state": "idle"}),
            ]

        def most(_options: CallbackOptions) -> Iterable[Observation]:
            now = database.connections()
            return [Observation(now.max_size, {"db.client.connection.pool.name": now.pool})]

        meter = self.meter_provider.get_meter(__name__)
        meter.create_observable_up_down_counter(
            "db.client.connection.count", callbacks=[count], unit="{connection}"
        )
        meter.create_observable_up_down_counter(
            "db.client.connection.max", callbacks=[most], unit="{connection}"
        )
        waits = meter.create_histogram(
            CONNECTION_WAIT, unit="s", explicit_bucket_boundaries_advisory=CONNECTION_WAIT_BUCKETS
        )
        named = {"db.client.connection.pool.name": database.connections().pool}
        database.time_waits(
            lambda seconds, holder: waits.record(seconds, {**named, HOLDER: holder})
        )
        uses = meter.create_histogram(
            CONNECTION_USE, unit="s", explicit_bucket_boundaries_advisory=CONNECTION_WAIT_BUCKETS
        )
        database.time_uses(lambda seconds, holder: uses.record(seconds, {**named, HOLDER: holder}))

    def loop_delay(self) -> Callable[[float], None]:
        """What adds one delay, in seconds, to `LOOP_DELAY`."""
        return (
            self.meter_provider.get_meter(__name__)
            .create_histogram(
                LOOP_DELAY, unit="s", explicit_bucket_boundaries_advisory=LOOP_DELAY_BUCKETS
            )
            .record
        )

    def first_draws(self) -> Callable[[FirstDraw], None]:
        """What adds one first draw to `FIRST_DRAW_DURATION`, `FIRST_DRAW_REQUESTS`,
        `FIRST_DRAW_ROUNDS` and `FIRST_DRAW_SIZE`, named by its screen. The first
        `SCREENS_AT_MOST` screens are named; `log.screens_over_the_cap` reports the first screen
        past them, once."""
        meter = self.meter_provider.get_meter(__name__)
        duration = meter.create_histogram(
            FIRST_DRAW_DURATION,
            unit="s",
            explicit_bucket_boundaries_advisory=FIRST_DRAW_DURATION_BUCKETS,
        )
        requests = meter.create_histogram(
            FIRST_DRAW_REQUESTS,
            unit="{request}",
            explicit_bucket_boundaries_advisory=FIRST_DRAW_COUNT_BUCKETS,
        )
        rounds = meter.create_histogram(
            FIRST_DRAW_ROUNDS,
            unit="{round}",
            explicit_bucket_boundaries_advisory=FIRST_DRAW_COUNT_BUCKETS,
        )
        size = meter.create_histogram(
            FIRST_DRAW_SIZE, unit="By", explicit_bucket_boundaries_advisory=FIRST_DRAW_SIZE_BUCKETS
        )
        screens = _Screens()

        def record(draw: FirstDraw) -> None:
            named = {SCREEN: screens.name(draw.route)}
            duration.record(draw.milliseconds / 1000, named)
            requests.record(draw.requests, named)
            rounds.record(draw.rounds, named)
            size.record(draw.bytes, named)

        return record

    def shutdown(self) -> None:
        """Flush and stop the meter provider. Waits up to the export timeout when the Collector
        does not answer. Call it before the database that `observe` reports closes."""
        self.meter_provider.shutdown()


@dataclass(frozen=True)
class Instruments(Meters):
    """What `instrument` installed, so the lifespan can stop it."""

    tracer_provider: TracerProvider
    semconv_before: str | None

    @override
    def shutdown(self) -> None:
        """Flush and stop both providers, take the instrumentation off asyncpg, and put back
        `SEMCONV_ENV`. Waits up to the export timeout for each provider, one after the other,
        when the Collector does not answer."""
        self.tracer_provider.shutdown()
        super().shutdown()
        AsyncPGInstrumentor().uninstrument()
        if self.semconv_before is None:
            os.environ.pop(SEMCONV_ENV, None)
        else:
            os.environ[SEMCONV_ENV] = self.semconv_before


def otlp(settings: TelemetrySettings) -> tuple[SpanExporter, MetricReader]:
    """Exporters that post to the Collector over OTLP/HTTP. Headers, timeouts and certificates
    are the SDK's own `OTEL_EXPORTER_OTLP_*` variables, which it reads itself."""
    return OTLPSpanExporter(endpoint=f"{settings.endpoint}/v1/traces"), otlp_metrics(settings)


def otlp_metrics(settings: TelemetrySettings) -> MetricReader:
    """The metric exporter of `otlp`, alone, for a process that exports no trace."""
    return PeriodicExportingMetricReader(
        OTLPMetricExporter(endpoint=f"{settings.endpoint}/v1/metrics")
    )


def instrument(
    app: FastAPI, settings: TelemetrySettings, spans: SpanExporter, metrics: MetricReader
) -> Instruments:
    """Instrument `app` and asyncpg, exporting through `spans` and `metrics`. Keeps
    `Meters.first_draws` on `app.state.first_draws`, for `POST /client-events`.

    One instrumented app per process: the propagator and the asyncpg instrumentation are
    process-wide, so a second call before `Instruments.shutdown` raises. Sets `SEMCONV_ENV` to
    `STABLE_SEMCONV` until then.
    """
    if AsyncPGInstrumentor().is_instrumented_by_opentelemetry:
        raise RuntimeError(
            "asyncpg is already instrumented by another app in this process. Shut that app's "
            "Instruments down first."
        )
    semconv_before = os.environ.get(SEMCONV_ENV)
    os.environ[SEMCONV_ENV] = STABLE_SEMCONV
    set_global_textmap(
        TraceContextTextMapPropagator() if settings.trust_inbound_context else _CallerAsLink()
    )
    resource = Resource.create({"service.name": settings.service})
    tracer_provider = TracerProvider(
        sampler=ParentBased(_RequestsOnly(TraceIdRatioBased(settings.sampling_ratio))),
        resource=resource,
    )
    tracer_provider.add_span_processor(_LinkTheCaller())
    tracer_provider.add_span_processor(BatchSpanProcessor(_Declared(spans)))
    meter_provider = _meter_provider(resource, metrics)
    FastAPIInstrumentor.instrument_app(
        app,
        tracer_provider=tracer_provider,
        meter_provider=meter_provider,
        exclude_spans=["receive", "send"],
        excluded_urls=PROBES,
    )
    AsyncPGInstrumentor().instrument(tracer_provider=tracer_provider)
    instruments = Instruments(
        meter_provider=meter_provider,
        tracer_provider=tracer_provider,
        semconv_before=semconv_before,
    )
    app.state.first_draws = instruments.first_draws()
    return instruments


def meters(settings: TelemetrySettings, metrics: MetricReader) -> Meters:
    """The metrics of a process that serves no request, exported through `metrics`. It starts no
    trace. It leaves the asyncpg instrumentation and the propagator as they are."""
    return Meters(_meter_provider(Resource.create({"service.name": settings.service}), metrics))


def _meter_provider(resource: Resource, metrics: MetricReader) -> MeterProvider:
    return MeterProvider(
        metric_readers=[metrics],
        resource=resource,
        exemplar_filter=AlwaysOffExemplarFilter(),
        views=[View(instrument_name="*", attribute_keys=set(METRIC_ATTRIBUTES))],
    )


class _CallerAsLink(TextMapPropagator):
    """Reads a caller's `traceparent` and keeps it aside rather than continuing it, so the
    request starts a trace of its own. Baggage is never read."""

    _w3c: Final = TraceContextTextMapPropagator()

    @override
    def extract(
        self,
        carrier: CarrierT,
        context: Context | None = None,
        getter: Getter[CarrierT] = default_getter,
    ) -> Context:
        base = Context() if context is None else context
        caller = trace.get_current_span(self._w3c.extract(carrier, getter=getter))
        if not caller.get_span_context().is_valid:
            return base
        return set_value(_CALLER, caller.get_span_context(), base)

    @override
    def inject(
        self,
        carrier: CarrierT,
        context: Context | None = None,
        setter: Setter[CarrierT] = default_setter,
    ) -> None:
        self._w3c.inject(carrier, context=context, setter=setter)

    @property
    @override
    def fields(self) -> set[str]:
        return self._w3c.fields


@final
class _RequestsOnly(Sampler):
    """Hands a server span to `requests` and drops a span of any other kind. Use it only as the
    root of `ParentBased`, which asks it only about a span with no parent."""

    def __init__(self, requests: Sampler) -> None:
        self._requests = requests

    @override
    def should_sample(
        self,
        parent_context: Context | None,
        trace_id: int,
        name: str,
        kind: SpanKind | None = None,
        attributes: Attributes = None,
        links: Sequence[Link] | None = None,
        trace_state: TraceState | None = None,
    ) -> SamplingResult:
        if kind is not SpanKind.SERVER:
            return SamplingResult(Decision.DROP)
        return self._requests.should_sample(
            parent_context, trace_id, name, kind, attributes, links, trace_state
        )

    @override
    def get_description(self) -> str:
        return f"RequestsOnly{{{self._requests.get_description()}}}"


class _LinkTheCaller(SpanProcessor):
    """Links the root span of a request to the caller `_CallerAsLink` kept aside."""

    @override
    def on_start(self, span: Span, parent_context: Context | None = None) -> None:
        caller = get_value(_CALLER, parent_context)
        if span.parent is None and isinstance(caller, SpanContext):
            span.add_link(caller)


@final
class _Declared(SpanExporter):
    """Hands the exporter each span with only its declared attributes, its status code, no
    events, links without attributes, and no `tracestate`. Reports each attribute it leaves
    out, once."""

    def __init__(self, exporter: SpanExporter) -> None:
        self._exporter = exporter
        self._reported: set[str] = set()

    @override
    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        return self._exporter.export([self._declared(one) for one in spans])

    @override
    def shutdown(self) -> None:
        self._exporter.shutdown()

    @override
    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return self._exporter.force_flush(timeout_millis)

    def _declared(self, span: ReadableSpan) -> ReadableSpan:
        attributes = dict(span.attributes) if span.attributes is not None else {}
        for key in attributes.keys() - SPAN_ATTRIBUTES - self._reported:
            self._reported.add(key)
            log.span_attribute_dropped(key)
        return ReadableSpan(
            name=span.name,
            context=None if span.context is None else _without_state(span.context),
            parent=None if span.parent is None else _without_state(span.parent),
            resource=span.resource,
            attributes={k: v for k, v in attributes.items() if k in SPAN_ATTRIBUTES},
            events=(),
            links=tuple(Link(_without_state(one.context)) for one in span.links),
            kind=span.kind,
            status=Status(span.status.status_code),
            start_time=span.start_time,
            end_time=span.end_time,
            instrumentation_scope=span.instrumentation_scope,
        )


def _without_state(context: SpanContext) -> SpanContext:
    return SpanContext(
        trace_id=context.trace_id,
        span_id=context.span_id,
        is_remote=context.is_remote,
        trace_flags=context.trace_flags,
        trace_state=TraceState(),
    )
