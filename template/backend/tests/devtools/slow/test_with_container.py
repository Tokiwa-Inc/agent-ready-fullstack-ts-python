"""`devtools/with-container.sh` is the one way a tier starts a container it waits on. Each
way the wait can go wrong ends in a failure that names its cause, and the container goes."""

import os
import signal
import subprocess
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
RUNNER = ROOT / "devtools" / "with-container.sh"
PROBE = 'docker exec "$PROBED_CONTAINER" test -f /tmp/ready'

DOCKER = """#!/bin/sh
printf '%s\\n' "$*" >> "$STATE/calls"
case "$1" in
  info)
    if [ -e "$STATE/no-daemon" ]; then
      echo "Cannot connect to the Docker daemon. Is the docker daemon running?" >&2
      exit 1
    fi ;;
  run) [ -e "$STATE/dies" ] || touch "$STATE/running" ;;
  port) echo "3000/tcp -> 127.0.0.1:49153" ;;
  ps) if [ -e "$STATE/running" ]; then echo id; fi ;;
  logs) echo "the container's last words" ;;
  rm) rm -f "$STATE/running" ;;
  exec) test -e "$STATE/ready" ;;
esac
"""


def a_docker(tmp_path: Path, *states: str) -> Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    docker = bin_dir / "docker"
    docker.write_text(DOCKER)
    docker.chmod(0o755)
    for state in states:
        (tmp_path / state).touch()
    return tmp_path


def runner(seconds: int, command: list[str]) -> list[str]:
    return [str(RUNNER), "observe-test", "PROBED", str(seconds), PROBE, "an-image", "--", *command]


def environment(state: Path) -> dict[str, str]:
    return {**os.environ, "PATH": f"{state / 'bin'}:{os.environ['PATH']}", "STATE": str(state)}


def run(state: Path, seconds: int, command: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        runner(seconds, command),
        env=environment(state),
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )


def calls(state: Path) -> list[str]:
    return (state / "calls").read_text().splitlines()


def test_a_tier_fails_at_once_and_names_its_need_where_docker_does_not_answer(tmp_path: Path):
    state = a_docker(tmp_path, "no-daemon")

    result = run(state, 600, ["true"])

    assert result.returncode == 1
    assert result.stderr == (
        "observe-test needs Docker, and `docker info` fails: Cannot connect to the Docker "
        "daemon. Is the docker daemon running?\n"
    )
    assert calls(state) == ["info"]


def test_a_container_that_never_gets_ready_fails_at_its_bound_with_its_logs(tmp_path: Path):
    state = a_docker(tmp_path)

    result = run(state, 1, ["touch", str(state / "ran")])

    assert result.returncode == 1
    assert "was not ready within 1s. Its last log lines:" in result.stderr
    assert "the container's last words" in result.stderr
    assert not (state / "ran").exists()
    assert calls(state)[-1].startswith("rm -f observe-test-")


def test_a_container_that_exits_fails_without_waiting_for_its_bound(tmp_path: Path):
    state = a_docker(tmp_path, "dies")
    started = time.monotonic()

    result = run(state, 600, ["true"])

    assert result.returncode == 1
    assert "exited before it was ready. Its last log lines:" in result.stderr
    assert time.monotonic() - started < 60
    assert calls(state)[-1].startswith("rm -f observe-test-")


def test_the_command_reads_the_container_s_name_and_addresses_and_its_status_is_the_result(
    tmp_path: Path,
):
    state = a_docker(tmp_path, "ready")
    seen = state / "seen"

    result = run(
        state, 600, ["sh", "-c", f'echo "$PROBED_CONTAINER $PROBED_ADDR_3000" > {seen}; exit 3']
    )

    assert result.returncode == 3, result.stderr
    name, address = seen.read_text().split()
    assert name.startswith("observe-test-")
    assert address == "127.0.0.1:49153"
    assert calls(state)[-1] == f"rm -f {name}"


def test_term_while_waiting_stops_the_runner_and_removes_the_container(tmp_path: Path):
    state = a_docker(tmp_path)
    waiting = subprocess.Popen(
        runner(600, ["true"]),
        env=environment(state),
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    assert waiting.stdout is not None
    said = os.read(waiting.stdout.fileno(), 4096).decode()
    assert said.endswith("ready within 600s"), f"the runner did not start to wait: {said!r}"

    waiting.send_signal(signal.SIGTERM)

    assert waiting.wait(timeout=30) == 143
    assert calls(state)[-1].startswith("rm -f observe-test-")
