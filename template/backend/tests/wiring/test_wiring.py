"""What the environment turns telemetry, the bounds on Postgres and the connection draws into, and
every configuration it refuses to start on."""

import pytest

from app import admission_limits, connection_budget, read_limits, reads
from app.admission import Limits, Policy
from app.deployment import (
    ACQUIRE_TIMEOUT_ENV,
    ADMISSION_BURST_ENV,
    ADMISSION_IN_FLIGHT_ENV,
    ADMISSION_MODE_ENV,
    ADMISSION_PER_SECOND_ENV,
    ADMISSION_STREAMS_ENV,
    CONNECT_TIMEOUT_ENV,
    DATABASE_URL_ENV,
    DIRECT_POOLING,
    ENVIRONMENT_ENV,
    HEADERS_ENV,
    HELD_REPORTED_AFTER_ENV,
    IDLE_IN_TRANSACTION_TIMEOUT_ENV,
    INSTANCES_ENV,
    LISTEN_URL_ENV,
    NOT_READ,
    OTLP_ENDPOINT_ENV,
    POOL_SIZE_ENV,
    POOLING_ENV,
    PRODUCTION,
    PROTOCOL_ENV,
    READS_MAX_PARTS_ENV,
    READS_PART_BOUND_SECONDS_ENV,
    READS_PART_CONCURRENCY_ENV,
    RESOURCE_ATTRIBUTES_ENV,
    SAMPLING_RATIO_ENV,
    SEMCONV_ENV,
    SERVICE_NAME_ENV,
    STATEMENT_TIMEOUT_ENV,
    TRANSACTION_POOLING,
    TRUST_INBOUND_CONTEXT_ENV,
    UNIT_OF_WORK_MODE_ENV,
)
from app.migrate import OWNER_URL_ENV
from app.store.budget import TEMPLATE_IN_PROCESS, Draws
from app.store.pg import Pooling, PostgresDatabase
from app.store.timeouts import TIMEOUTS, Timeouts
from app.wiring import (
    DEFAULT_TRANSACTION_POOL_SIZE,
    AdmissionMisconfigured,
    InstancesMisconfigured,
    OwnerCredentialVisible,
    PoolingMisconfigured,
    ReadsMisconfigured,
    TelemetryMisconfigured,
    TelemetrySettings,
    TimeoutsMisconfigured,
    UnitOfWorkMisconfigured,
    application_name,
    build,
    build_admission,
    build_draws,
    build_listen_dsn,
    build_pool_size,
    build_pooling,
    build_reads,
    build_service_version,
    build_telemetry,
    build_timeouts,
)

ENDPOINT = "http://collector:4318"


@pytest.fixture
def configured(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    """An endpoint and a service name: the least that is telemetry."""
    monkeypatch.setenv(OTLP_ENDPOINT_ENV, ENDPOINT)
    monkeypatch.setenv(SERVICE_NAME_ENV, "tasks")
    return monkeypatch


def test_no_endpoint_is_no_telemetry() -> None:
    assert build_telemetry() is None


@pytest.mark.parametrize("variable", NOT_READ)
def test_a_variable_this_process_does_not_read_is_harmless_while_telemetry_is_off(
    monkeypatch: pytest.MonkeyPatch, variable: str
) -> None:
    monkeypatch.setenv(variable, "true")

    assert build_telemetry() is None


def test_an_endpoint_and_a_name_are_telemetry_that_samples_everything_and_trusts_nobody(
    configured: pytest.MonkeyPatch,
) -> None:
    configured.setenv(OTLP_ENDPOINT_ENV, f"{ENDPOINT}/")

    assert build_telemetry() == TelemetrySettings(
        endpoint=ENDPOINT,
        service="tasks",
        sampling_ratio=1.0,
        trust_inbound_context=False,
    )


def test_a_sampling_ratio_and_trust_are_read_when_given(
    configured: pytest.MonkeyPatch,
) -> None:
    configured.setenv(SAMPLING_RATIO_ENV, "0.1")
    configured.setenv(TRUST_INBOUND_CONTEXT_ENV, "1")

    settings = build_telemetry()

    assert settings is not None
    assert settings.sampling_ratio == 0.1
    assert settings.trust_inbound_context is True


@pytest.mark.parametrize(
    "variable",
    [SERVICE_NAME_ENV, SAMPLING_RATIO_ENV, TRUST_INBOUND_CONTEXT_ENV, HEADERS_ENV],
)
def test_a_variable_that_needs_the_endpoint_refuses_to_start_without_it(
    monkeypatch: pytest.MonkeyPatch, variable: str
) -> None:
    monkeypatch.setenv(variable, "1")

    with pytest.raises(TelemetryMisconfigured, match=OTLP_ENDPOINT_ENV):
        build_telemetry()


@pytest.mark.parametrize("variable", NOT_READ)
def test_a_variable_this_process_does_not_read_refuses_to_start_beside_the_endpoint(
    configured: pytest.MonkeyPatch, variable: str
) -> None:
    configured.setenv(variable, "true")

    with pytest.raises(TelemetryMisconfigured, match=variable):
        build_telemetry()


@pytest.mark.parametrize(
    ("variable", "value"),
    [
        pytest.param(OTLP_ENDPOINT_ENV, "localhost:4318", id="an endpoint with no scheme"),
        pytest.param(PROTOCOL_ENV, "grpc", id="grpc"),
        pytest.param(SAMPLING_RATIO_ENV, "half", id="a ratio that is not a number"),
        pytest.param(SAMPLING_RATIO_ENV, "1.5", id="a ratio above one"),
        pytest.param(SAMPLING_RATIO_ENV, "nan", id="a ratio that is not one"),
        pytest.param(TRUST_INBOUND_CONTEXT_ENV, "maybe", id="trust that is neither yes nor no"),
        pytest.param(SEMCONV_ENV, "http/dup", id="other semantic conventions"),
    ],
)
def test_a_value_that_is_not_one_refuses_to_start(
    configured: pytest.MonkeyPatch, variable: str, value: str
) -> None:
    configured.setenv(variable, value)

    with pytest.raises(TelemetryMisconfigured, match=variable):
        build_telemetry()


def test_an_endpoint_without_a_name_refuses_to_start(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(OTLP_ENDPOINT_ENV, ENDPOINT)

    with pytest.raises(TelemetryMisconfigured, match=SERVICE_NAME_ENV):
        build_telemetry()


def test_no_resource_attributes_is_no_version() -> None:
    assert build_service_version() is None


@pytest.mark.parametrize(
    ("said", "version"),
    [
        ("service.version=1.4.2", "1.4.2"),
        (" deployment.environment.name = prod , service.version = 1.4.2 ", "1.4.2"),
        ("service.version=1.4.2%2Bbuild.7", "1.4.2+build.7"),
        ("deployment.environment.name=prod", None),
    ],
)
def test_the_version_is_read_from_the_resource_attributes_with_or_without_telemetry(
    monkeypatch: pytest.MonkeyPatch, said: str, version: str | None
) -> None:
    monkeypatch.setenv(RESOURCE_ATTRIBUTES_ENV, said)

    assert build_service_version() == version


@pytest.mark.parametrize("said", ["service.version", "=1.4.2", "service.version=1.4.2,"])
def test_resource_attributes_that_are_not_key_value_pairs_refuse_to_start(
    monkeypatch: pytest.MonkeyPatch, said: str
) -> None:
    monkeypatch.setenv(RESOURCE_ATTRIBUTES_ENV, said)

    with pytest.raises(TelemetryMisconfigured, match=RESOURCE_ATTRIBUTES_ENV):
        build_service_version()


def test_no_timeout_variable_is_the_shipped_bounds() -> None:
    assert build_timeouts() == TIMEOUTS


def test_each_timeout_a_deployment_sets_is_read_in_seconds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(STATEMENT_TIMEOUT_ENV, "8")
    monkeypatch.setenv(IDLE_IN_TRANSACTION_TIMEOUT_ENV, " 600.5 ")
    monkeypatch.setenv(ACQUIRE_TIMEOUT_ENV, "0.25")
    monkeypatch.setenv(CONNECT_TIMEOUT_ENV, "3")
    monkeypatch.setenv(HELD_REPORTED_AFTER_ENV, "30")

    assert build_timeouts() == Timeouts(
        statement=8.0, idle_in_transaction=600.5, acquire=0.25, connect=3.0, held=30.0
    )


@pytest.mark.parametrize(
    ("variable", "said"),
    [(STATEMENT_TIMEOUT_ENV, "9"), (ACQUIRE_TIMEOUT_ENV, "10")],
    ids=["an-answer", "a-connection"],
)
def test_a_timeout_that_makes_a_request_wait_the_request_budget_refuses_to_start(
    monkeypatch: pytest.MonkeyPatch, variable: str, said: str
) -> None:
    monkeypatch.setenv(variable, said)

    with pytest.raises(TimeoutsMisconfigured, match=variable):
        build_timeouts()


@pytest.mark.parametrize("said", ["soon", "0", "0.0005", "-1", "nan", "inf", "5s"])
def test_a_timeout_that_is_not_a_bound_refuses_to_start(
    monkeypatch: pytest.MonkeyPatch, said: str
) -> None:
    monkeypatch.setenv(STATEMENT_TIMEOUT_ENV, said)

    with pytest.raises(TimeoutsMisconfigured, match=STATEMENT_TIMEOUT_ENV):
        build_timeouts()


def test_a_timeout_without_a_database_refuses_to_start(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(DATABASE_URL_ENV, raising=False)
    monkeypatch.setenv(ACQUIRE_TIMEOUT_ENV, "1")

    with pytest.raises(TimeoutsMisconfigured, match=ACQUIRE_TIMEOUT_ENV):
        build()


@pytest.mark.parametrize(
    "database",
    [{}, {DATABASE_URL_ENV: "postgres://app_app@db.internal:5432/app"}],
    ids=["in-memory", "on-postgres"],
)
def test_a_process_that_can_see_the_owner_credential_refuses_to_start(
    monkeypatch: pytest.MonkeyPatch, database: dict[str, str]
) -> None:
    for name, value in database.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv(OWNER_URL_ENV, "postgres://app_owner@db.internal:5432/app")

    with pytest.raises(OwnerCredentialVisible, match=OWNER_URL_ENV):
        build()


def test_the_development_loop_is_two_processes_holding_what_the_project_declares() -> None:
    assert build_draws() == Draws(
        instances=2,
        in_process=dict(connection_budget.IN_PROCESS),
        outside=connection_budget.OUTSIDE,
    )


def test_a_listening_process_reserves_its_listen_connection() -> None:
    assert build_draws(listens=True) == Draws(
        instances=2,
        in_process={**TEMPLATE_IN_PROCESS, **connection_budget.IN_PROCESS},
        outside=connection_budget.OUTSIDE,
    )


def test_custom_in_process_and_fixed_pool_replace_the_defaults() -> None:
    assert build_draws(in_process={"a runner": 0}, pool=2) == Draws(
        instances=2,
        in_process={"a runner": 0},
        outside=connection_budget.OUTSIDE,
        pool=2,
    )


def test_listening_with_custom_in_process_merges_and_isolates_outside() -> None:
    draws = build_draws(listens=True, in_process={"a worker helper": 2}, pool=2)

    assert draws.in_process == {**TEMPLATE_IN_PROCESS, "a worker helper": 2}
    assert draws.outside == connection_budget.OUTSIDE
    assert draws.outside is not connection_budget.OUTSIDE


def test_listening_refuses_duplicate_template_draw_keys() -> None:
    with pytest.raises(InstancesMisconfigured, match="in_process repeats template draws"):
        build_draws(listens=True, in_process=dict(TEMPLATE_IN_PROCESS))


def test_the_instances_a_deployment_sets_are_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(INSTANCES_ENV, " 12 ")

    assert build_draws().instances == 12


def test_production_without_the_instances_refuses_to_start(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(ENVIRONMENT_ENV, PRODUCTION)

    with pytest.raises(InstancesMisconfigured, match=f"{INSTANCES_ENV} is unset"):
        build_draws()


@pytest.mark.parametrize("said", ["0", "-2", "1.5", "six", "2x"])
def test_instances_that_are_not_a_number_of_processes_refuse_to_start(
    monkeypatch: pytest.MonkeyPatch, said: str
) -> None:
    monkeypatch.setenv(INSTANCES_ENV, said)

    with pytest.raises(InstancesMisconfigured, match=INSTANCES_ENV):
        build_draws()


def test_instances_without_a_database_refuse_to_start(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(INSTANCES_ENV, "2")

    with pytest.raises(InstancesMisconfigured, match=DATABASE_URL_ENV):
        build()


def test_draws_without_a_database_refuse_to_start() -> None:
    with pytest.raises(InstancesMisconfigured, match=DATABASE_URL_ENV):
        build(draws=Draws(instances=1, in_process={}, outside={}, pool=2))


def test_build_reserves_listen_only_when_listens_is_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(DATABASE_URL_ENV, "postgres://app_app@db.internal:5432/app")

    web = build()
    worker = build(serves_requests=False, listens=True)
    runner = build(draws=Draws(instances=4, in_process={}, outside={}, pool=2))

    assert isinstance(web, PostgresDatabase)
    assert isinstance(worker, PostgresDatabase)
    assert isinstance(runner, PostgresDatabase)
    assert web.draws == build_draws(listens=False)
    assert worker.draws == build_draws(listens=True)
    assert runner.draws == Draws(instances=4, in_process={}, outside={}, pool=2)


def test_build_refuses_listens_together_with_draws(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(DATABASE_URL_ENV, "postgres://app_app@db.internal:5432/app")

    with pytest.raises(InstancesMisconfigured, match="listens=True and draws"):
        build(listens=True, draws=Draws(instances=2, in_process={}, outside={}, pool=2))


def test_no_read_variable_is_the_project_s_limits() -> None:
    assert build_reads(admission_limits.LIMITS) == read_limits.LIMITS


def test_each_read_number_a_deployment_sets_replaces_its_field(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(READS_PART_BOUND_SECONDS_ENV, " 0.25 ")
    monkeypatch.setenv(READS_MAX_PARTS_ENV, "8")
    monkeypatch.setenv(READS_PART_CONCURRENCY_ENV, "2")

    assert build_reads(admission_limits.LIMITS) == reads.Limits(
        part_bound_seconds=0.25, max_parts=8, part_concurrency=2
    )


@pytest.mark.parametrize(
    ("variable", "said"),
    [
        (READS_PART_BOUND_SECONDS_ENV, "0"),
        (READS_PART_BOUND_SECONDS_ENV, "nan"),
        (READS_PART_BOUND_SECONDS_ENV, "soon"),
        (READS_PART_BOUND_SECONDS_ENV, "5"),
        (READS_MAX_PARTS_ENV, "0"),
        (READS_MAX_PARTS_ENV, "many"),
        (READS_PART_CONCURRENCY_ENV, "1.5"),
    ],
)
def test_a_read_value_that_is_not_one_refuses_to_start(
    monkeypatch: pytest.MonkeyPatch, variable: str, said: str
) -> None:
    monkeypatch.setenv(variable, said)

    with pytest.raises(ReadsMisconfigured, match=variable):
        build_reads(admission_limits.LIMITS)


def test_a_group_larger_than_the_burst_of_admission_refuses_to_start(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(READS_MAX_PARTS_ENV, "41")
    monkeypatch.setenv(READS_PART_BOUND_SECONDS_ENV, "0.01")

    with pytest.raises(ReadsMisconfigured, match="burst of 40"):
        build_reads(Limits(in_flight=8, per_second=5.0, burst=40, streams=4))


def test_more_parts_at_once_than_admission_admits_refuses_to_start(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(READS_PART_CONCURRENCY_ENV, "9")

    with pytest.raises(ReadsMisconfigured, match="8 requests at once"):
        build_reads(Limits(in_flight=8, per_second=5.0, burst=40, streams=4))


def test_no_admission_variable_is_the_project_s_limits_enforced() -> None:
    assert build_admission() == Policy(limits=admission_limits.LIMITS, enforced=True)


def test_each_admission_number_a_deployment_sets_replaces_its_field(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(ADMISSION_IN_FLIGHT_ENV, "12")
    monkeypatch.setenv(ADMISSION_PER_SECOND_ENV, " 0.5 ")
    monkeypatch.setenv(ADMISSION_BURST_ENV, "90")
    monkeypatch.setenv(ADMISSION_STREAMS_ENV, "2")
    monkeypatch.setenv(ADMISSION_MODE_ENV, "evaluate")

    assert build_admission() == Policy(
        limits=Limits(in_flight=12, per_second=0.5, burst=90, streams=2), enforced=False
    )


@pytest.mark.parametrize(
    ("variable", "said"),
    [
        (ADMISSION_IN_FLIGHT_ENV, "0"),
        (ADMISSION_IN_FLIGHT_ENV, "2.5"),
        (ADMISSION_BURST_ENV, "-1"),
        (ADMISSION_STREAMS_ENV, "many"),
        (ADMISSION_PER_SECOND_ENV, "0"),
        (ADMISSION_PER_SECOND_ENV, "inf"),
        (ADMISSION_PER_SECOND_ENV, "fast"),
        (ADMISSION_MODE_ENV, "off"),
    ],
)
def test_an_admission_value_that_is_not_one_refuses_to_start(
    monkeypatch: pytest.MonkeyPatch, variable: str, said: str
) -> None:
    monkeypatch.setenv(variable, said)

    with pytest.raises(AdmissionMisconfigured, match=variable):
        build_admission()


@pytest.mark.parametrize(
    ("said", "enforced"), [(None, True), ("enforce", True), ("evaluate", False)]
)
def test_a_database_enforces_the_unit_of_work_unless_the_deployment_evaluates_it(
    monkeypatch: pytest.MonkeyPatch, said: str | None, enforced: bool
) -> None:
    monkeypatch.setenv(DATABASE_URL_ENV, "postgres://app_app@db.internal:5432/app")
    if said is not None:
        monkeypatch.setenv(UNIT_OF_WORK_MODE_ENV, said)

    database = build()

    assert isinstance(database, PostgresDatabase)
    assert database.enforced is enforced


def test_a_unit_of_work_mode_that_is_neither_refuses_to_start(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(DATABASE_URL_ENV, "postgres://app_app@db.internal:5432/app")
    monkeypatch.setenv(UNIT_OF_WORK_MODE_ENV, "report")

    with pytest.raises(UnitOfWorkMisconfigured, match="'report'"):
        build()


def test_a_unit_of_work_mode_without_a_database_refuses_to_start(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(UNIT_OF_WORK_MODE_ENV, "evaluate")

    with pytest.raises(UnitOfWorkMisconfigured, match=DATABASE_URL_ENV):
        build()


@pytest.mark.parametrize(
    ("said", "expected"),
    [(None, DIRECT_POOLING), ("direct", DIRECT_POOLING), ("transaction", TRANSACTION_POOLING)],
)
def test_build_pooling_reads_configured_mode(
    monkeypatch: pytest.MonkeyPatch, said: str | None, expected: str
) -> None:
    if said is not None:
        monkeypatch.setenv(POOLING_ENV, said)

    assert build_pooling() == expected


def test_build_pooling_refuses_unknown_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(POOLING_ENV, "session")

    with pytest.raises(PoolingMisconfigured, match="'session'"):
        build_pooling()


@pytest.mark.parametrize(
    ("pooling", "said", "expected"),
    [
        (DIRECT_POOLING, None, None),
        (TRANSACTION_POOLING, None, DEFAULT_TRANSACTION_POOL_SIZE),
        (DIRECT_POOLING, "4", 4),
        (TRANSACTION_POOLING, " 16 ", 16),
    ],
)
def test_build_pool_size_defaults_and_overrides(
    monkeypatch: pytest.MonkeyPatch, pooling: Pooling, said: str | None, expected: int | None
) -> None:
    if said is not None:
        monkeypatch.setenv(POOL_SIZE_ENV, said)

    assert build_pool_size(pooling) == expected


@pytest.mark.parametrize("said", ["0", "-2", "1.5", "ten"])
def test_build_pool_size_refuses_invalid_numbers(
    monkeypatch: pytest.MonkeyPatch, said: str
) -> None:
    monkeypatch.setenv(POOL_SIZE_ENV, said)

    with pytest.raises(PoolingMisconfigured, match=POOL_SIZE_ENV):
        build_pool_size("transaction")


def test_build_listen_dsn_enforces_direct_url_in_transaction_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dsn = "postgres://app_app@pooler.internal:6432/app"
    assert build_listen_dsn("transaction", dsn, listens=False) is None

    with pytest.raises(PoolingMisconfigured, match=LISTEN_URL_ENV):
        build_listen_dsn("transaction", dsn, listens=True)

    monkeypatch.setenv(LISTEN_URL_ENV, dsn)
    with pytest.raises(PoolingMisconfigured, match="matches"):
        build_listen_dsn("transaction", dsn, listens=False)

    monkeypatch.setenv(
        LISTEN_URL_ENV,
        "postgresql://other:secret@POOLER.INTERNAL:6432/app?sslmode=disable",
    )
    with pytest.raises(PoolingMisconfigured, match="matches"):
        build_listen_dsn("transaction", dsn, listens=False)

    monkeypatch.setenv(LISTEN_URL_ENV, "postgres://app_app@direct.internal:5432/app")
    assert build_listen_dsn("transaction", dsn, listens=True) == (
        "postgres://app_app@direct.internal:5432/app"
    )


def test_production_transaction_pooling_allows_unset_instances_without_dropping_validation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(ENVIRONMENT_ENV, PRODUCTION)
    monkeypatch.setenv(DATABASE_URL_ENV, "postgres://app_app@pooler.internal:6432/app")
    monkeypatch.setenv(POOLING_ENV, TRANSACTION_POOLING)

    database = build()

    assert isinstance(database, PostgresDatabase)
    assert database.pooling == TRANSACTION_POOLING
    assert database.draws.pool == DEFAULT_TRANSACTION_POOL_SIZE
    assert database.draws.instances == 1

    monkeypatch.setenv(INSTANCES_ENV, "0")
    with pytest.raises(InstancesMisconfigured, match=INSTANCES_ENV):
        build()


@pytest.mark.parametrize(
    ("variable", "said"),
    [
        (POOLING_ENV, TRANSACTION_POOLING),
        (POOL_SIZE_ENV, "8"),
        (LISTEN_URL_ENV, "postgres://app_app@direct.internal:5432/app"),
    ],
)
def test_pooling_env_without_database_url_refuses_to_start(
    monkeypatch: pytest.MonkeyPatch, variable: str, said: str
) -> None:
    monkeypatch.setenv(variable, said)

    with pytest.raises(PoolingMisconfigured, match=DATABASE_URL_ENV):
        build()


def test_build_refuses_both_draws_and_pool_size_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(DATABASE_URL_ENV, "postgres://app_app@db.internal:5432/app")
    monkeypatch.setenv(POOL_SIZE_ENV, "8")

    with pytest.raises(PoolingMisconfigured, match=POOL_SIZE_ENV):
        build(draws=Draws(instances=1, in_process={}, outside={}, pool=4))


def test_each_process_names_itself_to_postgres_by_its_schema_and_kind() -> None:
    assert application_name(None, serves_requests=True) == "app web"
    assert application_name("billing", serves_requests=False) == "billing worker"
