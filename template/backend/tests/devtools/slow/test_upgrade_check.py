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
