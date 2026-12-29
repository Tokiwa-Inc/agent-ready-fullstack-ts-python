"""A test reads a clock only in a function that `TEMPLATE_READS` or `devtools/clock_reads.py`
names with its reason. A verdict on a measured time moves with the machine and its load. A test
counts calls, rows or bytes, or waits for the event it needs.

The template owns this module and `TEMPLATE_READS`. The project owns `devtools/clock_reads.py`."""

import ast
from collections.abc import Iterator
from pathlib import Path
from typing import Final

from devtools.clock_reads import CLOCK_READS

BACKEND: Final = Path(__file__).resolve().parents[1]

TIME_CLOCKS: Final = frozenset(
    f"{clock}{suffix}"
    for clock in ("time", "monotonic", "perf_counter", "thread_time", "process_time")
    for suffix in ("", "_ns")
) | frozenset({"clock_gettime", "clock_gettime_ns"})
"""The names in the `time` module that read a clock."""

READERS: Final = {
    "time": TIME_CLOCKS,
    "os": frozenset({"times"}),
    "resource": frozenset({"getrusage"}),
    "devtools.reference_core": frozenset({"cpu_seconds", "workload_seconds_here"}),
}
"""Each module that reads a clock, and the names in it that do."""

WAITS_FOR_AN_ANSWER: Final = "polls a live process or a store until it answers, within a bound"
STAMPS_A_TIME: Final = "gives a lease or a span the time it is compared with; asserts no time"
NOT_TOO_SOON: Final = "asserts that a wait took at least a time, which load cannot shorten"
WALL_BOUND: Final = "bounds a wait on the wall clock from above; a loaded machine can pass it"
MEASURES_THE_CPU: Final = (
    "measures the CPU of a step, which only `HELD_SECONDS`, a gross hold, fails"
)
HOLDS_ON_PURPOSE: Final = "holds a thread for a time on purpose"

TEMPLATE_READS: Final = {
    "tests/event_loop.py::_leave_out_a_collection": MEASURES_THE_CPU,
    "tests/event_loop.py::_cpu_seconds_without_collections": MEASURES_THE_CPU,
    "tests/event_loop.py::hold_the_event_loop": HOLDS_ON_PURPOSE,
    "tests/devtools/slow/test_with_container.py::test_a_container_that_exits_fails_without_waiting_for_its_bound": WALL_BOUND,
    "tests/integration/test_jobs_on_postgres.py::test_a_job_that_failed_is_tried_again_once_its_delay_has_passed": NOT_TOO_SOON,
    "tests/integration/test_pool.py::test_a_request_that_finds_every_connection_in_use_waits_then_raises": NOT_TOO_SOON,
    "tests/integration/test_tasks_on_postgres.py::_ended": WAITS_FOR_AN_ANSWER,
    "tests/loop_watch/slow/test_loop_watch.py::holds_through_the_standard_library": HOLDS_ON_PURPOSE,
    "tests/loop_watch/slow/test_loop_watch.py::test_steps_that_each_use_little_cpu_are_named_nowhere": HOLDS_ON_PURPOSE,
    "tests/loops/test_loops.py::scripted": STAMPS_A_TIME,
    "tests/loops/test_loops.py::test_a_loop_stops_waiting_for_the_database_when_stop_is_set": WALL_BOUND,
    "tests/observe/test_observe.py::eventually": WAITS_FOR_AN_ANSWER,
    "tests/observe/test_observe.py::traced": STAMPS_A_TIME,
    "tests/started/test_telemetry.py::test_a_collector_that_hangs_slows_no_request_and_holds_shutdown_to_two_timeouts": WALL_BOUND,
    "tests/store/test_pg.py::test_a_dedicated_connection_waits_its_own_bound_and_not_the_wait_for_one_in_use": NOT_TOO_SOON,
    "tests/worker/test_worker.py::FakeClaims.renew": STAMPS_A_TIME,
    "tests/worker/test_worker.py::_claim": STAMPS_A_TIME,
    "tests/worker/test_worker.py::test_asked_unavailable_wakes_immediately_on_stop_and_returns_claim": WALL_BOUND,
    "tests/worker/test_worker.py::test_finish_attempt_is_bounded_when_stopping_and_database_hangs": WALL_BOUND,
    "tests/worker/test_worker.py::test_lease_renewal_continues_during_drain_and_cancel": STAMPS_A_TIME,
    "tests/worker/test_worker.py::test_return_claim_is_bounded_when_database_is_unavailable": WALL_BOUND,
    "tests/worker/test_worker.py::test_return_claim_is_bounded_when_returned_hangs": WALL_BOUND,
}
"""Each function of the template that reads a clock, and why."""


def clock_reads(source: str) -> set[str]:
    """The name of each top-level function and method of `source` that reads a clock. A read
    outside one is `<module>`."""
    tree = ast.parse(source)
    imported = frozenset(
        alias.asname or alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
        for alias in node.names
        if alias.name in READERS.get(node.module or "", frozenset())
    )
    return set(_reads(tree, imported, "<module>"))


def _reads(
    node: ast.AST, imported: frozenset[str], held_by: str, within: str = ""
) -> Iterator[str]:
    if _reads_a_clock(node, imported):
        yield held_by
    for child in ast.iter_child_nodes(node):
        if isinstance(child, ast.ClassDef) and held_by == "<module>":
            yield from _reads(child, imported, held_by, f"{within}{child.name}.")
        elif isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef) and held_by == "<module>":
            yield from _reads(child, imported, f"{within}{child.name}", within)
        else:
            yield from _reads(child, imported, held_by, within)


def _reads_a_clock(node: ast.AST, imported: frozenset[str]) -> bool:
    if isinstance(node, ast.Name):
        return node.id in imported
    if isinstance(node, ast.Import):
        return any(alias.name in READERS and alias.asname for alias in node.names)
    if not isinstance(node, ast.Attribute):
        return False
    if isinstance(node.value, ast.Name) and node.value.id in READERS:
        return node.attr in READERS[node.value.id]
    return node.attr == "time" and "loop" in ast.dump(node.value)


def reads_of_the_tests() -> set[str]:
    return {
        f"{path.relative_to(BACKEND).as_posix()}::{name}"
        for path in (BACKEND / "tests").rglob("*.py")
        for name in clock_reads(path.read_text(encoding="utf-8"))
    }


def test_a_test_reads_a_clock_only_where_it_says_why() -> None:
    unnamed = sorted(reads_of_the_tests() - TEMPLATE_READS.keys() - CLOCK_READS.keys())

    assert not unnamed, (
        f"{unnamed} read a clock. A verdict on a measured time moves with the machine and its "
        "load. Count calls, rows or bytes, or wait for an event. When the read decides no "
        "verdict, add the function to CLOCK_READS in devtools/clock_reads.py with the reason."
    )


def test_each_function_the_project_names_still_reads_a_clock() -> None:
    stale = sorted(CLOCK_READS.keys() - reads_of_the_tests())

    assert not stale, f"{stale} read no clock: remove them from devtools/clock_reads.py."


def test_each_way_to_read_a_clock_is_found() -> None:
    source = """
import asyncio
import os
import resource
import time
import time as clock
from time import monotonic

def wall():
    time.time_ns()

def imported():
    monotonic()

def cpu():
    resource.getrusage(0)
    os.times()

class Timed:
    def looped(self):
        return asyncio.get_running_loop().time()

async def nested():
    def inner():
        time.perf_counter()

def sleeps():
    time.sleep(1)
"""

    assert clock_reads(source) == {"<module>", "wall", "imported", "cpu", "Timed.looped", "nested"}
