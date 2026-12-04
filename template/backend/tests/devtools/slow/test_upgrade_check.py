import json
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[4]
BEFORE = "registry/backend@sha256:" + "a" * 64
AFTER = "registry/backend@sha256:" + "b" * 64


DOCKER = """#!/bin/bash
printf '%s\\n' "$*" >> "$CALLS"
case "$*" in
  *'exec '*check) if [ "$REFUSE" = 1 ]; then exit 9; fi ;;
  *'exec '*proof*) printf '%s\\n' '{"passed":true}' ;;
esac
"""


@pytest.mark.parametrize("refuse", [False, True])
def test_a_refused_old_reader_keeps_no_proof_and_cleans_its_database(
    tmp_path: Path, refuse: bool
) -> None:
    docker = tmp_path / "docker"
    docker.write_text(DOCKER)
    docker.chmod(0o755)
    calls = tmp_path / "calls"
    output = tmp_path / "proof.json"
    result = subprocess.run(
        [
            "bash",
            str(ROOT / "devtools/upgrade-check.sh"),
            BEFORE,
            AFTER,
            str(tmp_path),
            str(output),
        ],
        env={
            **os.environ,
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "CALLS": str(calls),
            "REFUSE": "1" if refuse else "0",
            "UPGRADE_POSTGRES": "postgres:pinned",
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == (9 if refuse else 0), result.stderr
    assert output.exists() is not refuse
    commands = calls.read_text().splitlines()
    assert commands[-2].startswith("rm -f upgrade-")
    assert commands[-1].startswith("network rm upgrade-")
    if refuse:
        assert not any(" interrupt" in call or " migrate" in call for call in commands)
    else:
        assert json.loads(output.read_text()) == {"passed": True}


PROBING_DOCKER = """#!/bin/bash
printf '%s\\n' "$*" >> "$CALLS"
if [ "$1 $2 $3" = "run --rm --entrypoint" ]; then
  case " $CARRIES " in *" $5 "*) exit 0 ;; esac
  case " $UNANSWERED " in *" $5 "*) exit 125 ;; esac
  exit 1
fi
"""


def probed(tmp_path: Path, carries: str, unanswered: str = "") -> subprocess.CompletedProcess[str]:
    docker = tmp_path / "docker"
    docker.write_text(PROBING_DOCKER)
    docker.chmod(0o755)
    return subprocess.run(
        [
            "bash",
            str(ROOT / "devtools/upgrade-check.sh"),
            BEFORE,
            AFTER,
            str(tmp_path),
            str(tmp_path / "proof.json"),
        ],
        env={
            **os.environ,
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "UPGRADE_POSTGRES": "postgres:pinned",
            "CALLS": str(tmp_path / "calls"),
            "CARRIES": carries,
            "UNANSWERED": unanswered,
        },
        capture_output=True,
        text=True,
        check=False,
    )


def probes_run(tmp_path: Path) -> dict[str, set[str]]:
    run: dict[str, set[str]] = {"before": set(), "after": set()}
    for line in (tmp_path / "calls").read_text().splitlines():
        words = line.split()
        if words[0] == "exec" and "python" in words:
            code_ends = next(at for at, word in enumerate(words) if word.endswith('"__main__")'))
            run[words[1].rsplit("-", 1)[1]].add(words[code_ends + 1])
    return run


def test_each_image_runs_the_probe_it_carries_and_an_older_one_runs_the_fixture(
    tmp_path: Path,
) -> None:
    result = probed(tmp_path, carries=AFTER)

    assert result.returncode == 0, result.stderr
    assert probes_run(tmp_path) == {
        "before": {"/upgrade/probe.py"},
        "after": {"/app/upgrade/probe.py"},
    }
    assert "the before image carries no probe" in result.stderr


def test_an_image_docker_cannot_ask_stops_the_check_before_any_phase(tmp_path: Path) -> None:
    result = probed(tmp_path, carries=AFTER, unanswered=BEFORE)

    assert result.returncode != 0
    assert "the before image could not be asked for its probe" in result.stderr
    assert probes_run(tmp_path) == {"before": set(), "after": set()}
    assert not (tmp_path / "proof.json").exists()
