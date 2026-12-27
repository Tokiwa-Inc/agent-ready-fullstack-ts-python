"""`devtools/with-container.sh` starts a container that a tier waits on. Each way the wait can
go wrong ends in a failure that names its cause, and the runner removes the container."""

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
  run)
    [ ! -e "$STATE/no-image" ] || exit 125
    [ -e "$STATE/dies" ] || touch "$STATE/running" ;;
  port) printf '%s\n' "3000/tcp -> 127.0.0.1:49153" "3000/tcp -> [::1]:49153" \
    "4318/tcp -> 127.0.0.1:49154" ;;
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
    return {
        **os.environ,
        "PATH": f"{state / 'bin'}:{os.environ['PATH']}",
        "STATE": str(state),
        "PROBED_ADDR_3000": "127.0.0.1:1",
    }


def run(
    state: Path, seconds: int, command: list[str], probe: str = PROBE
) -> subprocess.CompletedProcess[str]:
    arguments = runner(seconds, command)
    arguments[4] = probe
    return subprocess.run(
        arguments,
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


def test_a_tier_pulls_no_image_and_names_the_target_that_does(tmp_path: Path):
    state = a_docker(tmp_path, "no-image")

    result = run(state, 600, ["true"])

    assert result.returncode == 1
    assert "make db-images" in result.stderr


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


def test_a_probe_that_hangs_fails_at_the_bound(tmp_path: Path):
    state = a_docker(tmp_path)

    result = run(state, 1, ["true"], probe="sleep 600")

    assert result.returncode == 1
    assert "was not ready within 1s. Its last log lines:" in result.stderr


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
    assert "ready within 600s" in said, f"the runner did not start to wait: {said!r}"

    waiting.send_signal(signal.SIGTERM)

    assert waiting.wait(timeout=30) == 143
    assert calls(state)[-1].startswith("rm -f observe-test-")


def test_two_runners_nest_and_each_passes_its_docker_run_arguments_through(tmp_path: Path):
    state = a_docker(tmp_path, "ready")
    seen = state / "seen"
    inner = [str(RUNNER), "observe-test", "INNER", "600", PROBE.replace("PROBED", "INNER")]
    inner += ["--platform", "linux/amd64", "another-image", "--"]
    inner += ["sh", "-c", f'echo "$PROBED_ADDR_4318 $INNER_ADDR_3000 $INNER_CONTAINER" > {seen}']

    result = run(state, 600, inner)

    assert result.returncode == 0, result.stderr
    outer_address, inner_address, inner_name = seen.read_text().split()
    assert (outer_address, inner_address) == ("127.0.0.1:49154", "127.0.0.1:49153")
    runs = [call for call in calls(state) if call.startswith("run ")]
    outer_name = runs[0].split()[5]
    assert runs == [
        f"run --pull never -d --name {outer_name} an-image",
        f"run --pull never -d --name {inner_name} --platform linux/amd64 another-image",
    ]
    removed = [call for call in calls(state) if call.startswith("rm ")]
    assert removed == [f"rm -f {inner_name}", f"rm -f {outer_name}"]
