"""What every suite here is handed, and what a run left out.

**The development loop is set before anything imports the app**, so a module that reads
`APP_ENV` at import reads `development`.

**A step on an event loop that runs more than `HELD_WORK` calls and loop turns is an error at
teardown of its test.** The count does not depend on the machine or its load. So is a step that
uses more than `HELD_SECONDS` of CPU, which only a gross hold does. A garbage collection during
the step does not count. The end of the run names the steps that used the most CPU. asyncio runs
in debug mode on every event loop here: the one `TestClient` serves the app on, and the one
pytest-asyncio runs a test on.
Any other record asyncio logs from WARNING up is an error too, except its line that a step took
long in wall time. A record logged between two tests, by a fixture wider than one test, is an
error at teardown of the next test, or of the last one.

**An asyncio primitive used on a second event loop fails at once.** `bind_every_primitive()` binds
each lock, semaphore, event and queue to the loop of its first use, contended or not.

**A blocking subprocess call on a running event loop fails at once.** `refuse_blocking_subprocess()`
refuses `subprocess.run`, `subprocess.call`, `subprocess.check_call`, `subprocess.check_output`,
`subprocess.Popen.wait`, `subprocess.Popen.communicate`, `os.system` and `os.popen` on any thread
with a running event loop, including through synchronous helpers.

**The app starts only in `tests/started/` and in a tier.** Anywhere else, entering the lifespan
of `create_app` raises `StartedOutsideItsFolder`, which names the test and where it belongs. The
check is made when the lifespan starts, so an app built at import is checked too. A started app
lives for one test: the test that stops it must be the test that started it. A route test mounts its routers with `tests.routed.routed` instead.
`docs/adr/template/0018`.

**A test shortens no bound of the app.** A bound under the shipped one raises `ShortenedBound`,
where it is built or, for a constant, when the test ends. `tests/bounds.py` says which constants
bound a wait, and how a test ends a wait instead.

**A share of an app lasts for one test.** After every fixture of a test is torn down,
`take_back` ends each share that `tests.routed.routed` made with it, and raises
`SharedAppChanged` when the test changed what a shared app serves.

**What a run left out, said out loud.** `norecursedirs` keeps each tier in `tiers.py` out of the default run, which is what lets every
test in this project be a test that runs rather than one that skips itself. The cost of that
is silence: `pytest -q` reports what it collected and has no way to mention what it never
looked at. `pytest_terminal_summary` prints the tiers that were not in the run, so a green result never reads as
"everything passed" when a whole folder was not selected.
"""

import json
import os
from collections.abc import AsyncGenerator, Callable, Generator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Final

import pytest
from fastapi import FastAPI

from app.deployment import (
    ADMISSION_ENV,
    DATABASE_URL_ENV,
    DEVELOPMENT,
    ENVIRONMENT_ENV,
    INSTANCES_ENV,
    POOLING_ENVS,
    READS_ENV,
    RESPONSE_ENV,
    TELEMETRY_ENV,
    TIMEOUTS_ENV,
    UNIT_OF_WORK_MODE_ENV,
)
from app.jobs import kinds

os.environ[ENVIRONMENT_ENV] = DEVELOPMENT
os.environ["PYTHONASYNCIODEBUG"] = "1"

from app import lifespan, main
from app.identity.shared import SENTINEL_TENANT
from app.migrate import OWNER_URL_ENV
from app.store import Database
from app.store.conn import SCHEMA_ENV
from app.store.memory import MemoryDatabase
from tests.bounds import (
    ShortenedBound,
    bound_constants,
    changed_constants,
    hold_part_bounds,
    refuse_shortened_bounds,
)
from tests.event_loop import (
    Reported,
    StepLimit,
    bind_every_primitive,
    longest_steps,
    measure_every_step,
    refuse_blocking_subprocess,
    reported,
)
from tests.routed import take_back
from tests.tiers import python_tiers

TESTS: Final = Path(__file__).parent

STARTED: Final = "started"
"""The folder under `tests/` that holds the tests of the started app, in the default run."""

STEP_LIMIT = StepLimit()
measure_every_step(STEP_LIMIT)
refuse_blocking_subprocess()
bind_every_primitive()
refuse_shortened_bounds()
hold_part_bounds()

SHIPPED_CONSTANTS: Final = bound_constants()

pytest_plugins = ["pytester"]


def paths_asked_for(config: pytest.Config) -> list[Path]:
    """The arguments that name something on disk. A value that only looks like one -- the
    `integration` in `-k integration` -- selects no tier and must not silence its line."""
    named = (arg.split("::")[0] for arg in config.invocation_params.args)
    return [Path(one) for one in named if Path(one).exists()]


def pytest_terminal_summary(
    terminalreporter: pytest.TerminalReporter, config: pytest.Config
) -> None:
    for step in longest_steps():
        terminalreporter.write_line(
            f"event loop step: {step.seconds:.3f} s of CPU, {step.work} calls and loop turns, "
            f"in {step.test}"
        )
    asked_for = paths_asked_for(config)
    for tier in python_tiers():
        under_it = [one for one in asked_for if tier.folder in one.parts]
        if under_it:
            continue
        terminalreporter.write_line(
            f"not in this run: tests/{tier.folder}, which needs {tier.needs} -- "
            f"`{tier.runs}` runs it"
        )


@pytest.fixture(scope="session")
def step_limit() -> StepLimit:
    """The limit every step on an event loop in this process is held to."""
    return STEP_LIMIT


@pytest.fixture(scope="session", autouse=True)
def asyncio_logged() -> Generator[Reported]:
    """Every record asyncio logs in this session. Checked once more after the last test."""
    with reported() as said:
        yield said
        said.check()


@pytest.fixture(autouse=True)
def asyncio_reports(asyncio_logged: Reported) -> Generator[Reported]:
    """What asyncio logged since the test before this one. Checked at teardown."""
    yield asyncio_logged
    asyncio_logged.check()


@pytest.fixture(autouse=True)
def nothing_the_shell_exports(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test starts with no database, telemetry, timeout, instances or reads variable set, whatever the shell
    exports, so the app it builds runs on the in-memory substrate. A test that wants Postgres
    sets `DATABASE_URL` and `DB_SCHEMA` itself."""
    for name in (
        DATABASE_URL_ENV,
        OWNER_URL_ENV,
        SCHEMA_ENV,
        INSTANCES_ENV,
        *POOLING_ENVS,
        *ADMISSION_ENV,
        *READS_ENV,
        *RESPONSE_ENV,
        *TELEMETRY_ENV,
        *TIMEOUTS_ENV,
        UNIT_OF_WORK_MODE_ENV,
    ):
        monkeypatch.delenv(name, raising=False)


Logged = Callable[[], list[dict[str, Any]]]


@pytest.fixture
def logged(capsys: pytest.CaptureFixture[str]) -> Logged:
    """What this process wrote to stdout since the last read, one parsed line per record.

    Parsed rather than searched, so a line that is not one JSON object fails the test that
    produced it. `app.log.configure` binds stdout when `assemble` builds an app, so build the app
    inside the test that reads it.
    """

    def read() -> list[dict[str, Any]]:
        return [json.loads(line) for line in capsys.readouterr().out.splitlines()]

    return read


class StartedOutsideItsFolder(RuntimeError):
    """A test outside `tests/started/` and the tiers entered the lifespan of `create_app`."""


class StartedForMoreThanOneTest(RuntimeError):
    """A test stopped the app that another test started."""


_RUNNING: list[pytest.Item] = []
_UNGUARDED = lifespan.lifespan


def may_start(path: Path) -> bool:
    """Whether a test in `path` may start the app: one in `tests/started/`, or in the folder of a
    tier."""
    parts = path.relative_to(TESTS).parts
    folders = [Path(STARTED).parts, *(Path(tier.folder).parts for tier in python_tiers())]
    return any(parts[: len(folder)] == folder for folder in folders)


@asynccontextmanager
async def _started_where_it_may(app: FastAPI) -> AsyncGenerator[None]:
    running = _RUNNING[-1] if _RUNNING else None
    if running is None or not may_start(running.path):
        who = "Something outside any test" if running is None else running.nodeid
        raise StartedOutsideItsFolder(
            f"{who} started the app. The app starts only in a test in tests/{STARTED}/ or in a "
            f"tier. Mount the routers under test with tests.routed.routed, or move the test to "
            f"tests/{STARTED}/. docs/adr/template/0018 says which test goes where."
        )
    async with _UNGUARDED(app):
        yield
    stopped_by_the_test_that_started_it(running, _RUNNING[-1] if _RUNNING else None)


def stopped_by_the_test_that_started_it(started: pytest.Item, stopping: pytest.Item | None) -> None:
    """Raises `StartedForMoreThanOneTest` unless `stopping` is `started`."""
    if stopping is not started:
        who = "something outside any test" if stopping is None else stopping.nodeid
        raise StartedForMoreThanOneTest(
            f"{started.nodeid} started the app, and {who} stopped it. A started app lives for "
            f"one test. Start it in a fixture that each test gets for itself."
        )


_GUARD = pytest.MonkeyPatch()
_GUARD.setattr(lifespan, "lifespan", _started_where_it_may)
_GUARD.setattr(main, "lifespan", _started_where_it_may)


@pytest.hookimpl(wrapper=True)
def pytest_runtest_protocol(item: pytest.Item) -> Generator[None, object, object]:
    """Names the test that is running, for the lifespan to check where it is."""
    _RUNNING.append(item)
    for constant, value in bound_constants().items():
        _ = SHIPPED_CONSTANTS.setdefault(constant, value)
    try:
        return (yield)
    finally:
        _RUNNING.pop()


@pytest.hookimpl(wrapper=True)
def pytest_runtest_call() -> Generator[None, object, object]:
    """Fails a test that made a constant bound of the app shorter."""
    result = yield
    if shorter := changed_constants(SHIPPED_CONSTANTS):
        raise ShortenedBound(
            f"{'; '.join(shorter)}. End the wait under test with tests.bounds.watched_bounds. A "
            f"period says EVERY in its name, and a delay before the next try says PAUSE."
        )
    return result


@pytest.hookimpl(wrapper=True)
def pytest_runtest_teardown(item: pytest.Item) -> Generator[None, object, object]:
    """Ends each share that `tests.routed.routed` made with `item`, after every fixture of `item`
    is torn down."""
    try:
        return (yield)
    finally:
        take_back(item.nodeid)


@pytest.fixture
def database() -> Database:
    """A fresh in-memory substrate, seeded as the development loop seeds it."""
    return MemoryDatabase(seed_tenant=SENTINEL_TENANT, kinds=kinds)


@pytest.fixture
def app_state() -> dict[str, object]:
    """Each value beside the database that the lifespan puts on `app.state`, for an app that a test
    does not start. Empty here. A project whose lifespan puts more there overrides this fixture in
    `tests/routes/conftest.py`, which the route guarantee reads, and in the `conftest.py` of each
    other folder whose tests need them."""
    return {}
