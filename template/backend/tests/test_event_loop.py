"""The limit on this machine is `HELD_SECONDS` scaled by how fast it runs a fixed workload, and
blocking subprocess calls on a running event loop are refused."""

import asyncio
import os
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from devtools.reference_core import REFERENCE_WORKLOAD_SECONDS
from tests.event_loop import (
    HELD_SECONDS,
    BlockingSubprocessOnEventLoop,
    StepLimit,
    refuse_blocking_subprocess,
)


def test_the_limit_on_the_reference_core_is_held_seconds() -> None:
    assert StepLimit(REFERENCE_WORKLOAD_SECONDS).seconds == HELD_SECONDS


def test_the_limit_on_a_faster_machine_comes_to_held_seconds_on_the_reference_core() -> None:
    faster = StepLimit(REFERENCE_WORKLOAD_SECONDS / 4)

    assert faster.seconds == pytest.approx(HELD_SECONDS / 4)
    assert faster.on_the_reference_core(faster.seconds) == pytest.approx(HELD_SECONDS)


COLLECTION_DURING_A_FIRST_READ = """
import gc
import sys
import threading

from tests.event_loop import StepLimit, _cpu_seconds_without_collections, measure_every_step

measure_every_step(StepLimit(0.05))
raised = []
sys.unraisablehook = lambda unraisable: raised.append(repr(unraisable.exc_value))


def read_after_a_collection():
    gc.set_threshold(1)
    allocated = [[number] for number in range(3)]
    _cpu_seconds_without_collections()
    gc.set_threshold(700)
    return allocated


threads = [threading.Thread(target=read_after_a_collection) for _ in range(20)]
for thread in threads:
    thread.start()
for thread in threads:
    thread.join()
print(raised)
"""


def test_a_collection_during_a_thread_s_first_read_of_its_timings_raises_nothing() -> None:
    ran = subprocess.run(
        [sys.executable, "-c", COLLECTION_DURING_A_FIRST_READ],
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )

    assert ran.returncode == 0, ran.stderr
    assert ran.stdout.strip() == "[]"


def _touch_marker(marker: Path) -> list[str]:
    script = f"from pathlib import Path; Path({str(marker)!r}).touch()"
    return [sys.executable, "-c", script]


def _run_subprocess_helper(method: str, command: list[str]) -> object:
    return getattr(subprocess, method)(command)


def _run_os_helper(method: str, command: str) -> object:
    return getattr(os, method)(command)


def _spawn_sleep() -> subprocess.Popen[bytes]:
    return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])


def _wait_process(process: subprocess.Popen[bytes]) -> object:
    return process.wait()


def _communicate_process(process: subprocess.Popen[bytes]) -> object:
    return process.communicate()


@pytest.mark.parametrize("method", ["run", "call", "check_call", "check_output"])
async def test_blocking_subprocess_helper_raises_before_spawning_on_running_loop(
    method: str, tmp_path: Path
) -> None:
    marker = tmp_path / "spawned"

    with pytest.raises(BlockingSubprocessOnEventLoop, match=f"subprocess.{method}"):
        _ = _run_subprocess_helper(method, _touch_marker(marker))

    assert not marker.exists()


@pytest.mark.parametrize("method", ["system", "popen"])
async def test_blocking_os_process_helper_raises_before_spawning_on_running_loop(
    method: str, tmp_path: Path
) -> None:
    marker = tmp_path / "spawned"
    script = f"from pathlib import Path; Path({str(marker)!r}).touch()"

    with pytest.raises(BlockingSubprocessOnEventLoop, match=f"os.{method}"):
        _ = _run_os_helper(method, f'"{sys.executable}" -c "{script}"')

    assert not marker.exists()


@pytest.mark.parametrize("method", ["wait", "communicate"])
async def test_popen_wait_and_communicate_raise_on_running_loop(method: str) -> None:
    process = _spawn_sleep()
    try:
        call = _wait_process if method == "wait" else _communicate_process
        with pytest.raises(BlockingSubprocessOnEventLoop, match=f"subprocess.Popen.{method}"):
            _ = call(process)
    finally:
        process.kill()
        _ = await asyncio.to_thread(process.wait)


def test_blocking_subprocess_in_an_async_route_raises() -> None:
    app = FastAPI()

    @app.get("/run")
    async def run_in_route() -> None:
        _ = _run_subprocess_helper("run", [sys.executable, "-c", "pass"])

    with (
        TestClient(app) as client,
        pytest.raises(BlockingSubprocessOnEventLoop, match="asyncio.to_thread"),
    ):
        _ = client.get("/run")


def test_sync_subprocess_runs_normally() -> None:
    done = subprocess.run([sys.executable, "-c", "print('ok')"], capture_output=True, text=True)

    assert done.returncode == 0
    assert done.stdout.strip() == "ok"


async def test_to_thread_passes_on_running_loop() -> None:
    threaded = await asyncio.to_thread(
        subprocess.run, [sys.executable, "-c", "print('thread')"], capture_output=True, text=True
    )

    assert threaded.returncode == 0
    assert threaded.stdout.strip() == "thread"


async def test_create_subprocess_exec_passes_on_running_loop() -> None:
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-c", "print('async')", stdout=asyncio.subprocess.PIPE
    )
    stdout, _ = await process.communicate()

    assert process.returncode == 0
    assert stdout.decode().strip() == "async"


async def test_refuse_blocking_subprocess_is_idempotent() -> None:
    refuse_blocking_subprocess()
    refuse_blocking_subprocess()

    with pytest.raises(BlockingSubprocessOnEventLoop, match="subprocess.run"):
        _ = _run_subprocess_helper("run", [sys.executable, "-c", "pass"])
    ran = await asyncio.to_thread(subprocess.run, [sys.executable, "-c", "pass"])
    assert ran.returncode == 0
