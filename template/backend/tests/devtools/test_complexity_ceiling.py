"""The complexity check holds the mean to an absolute ceiling and never to a snapshot of the tree."""

import json
import stat
import sys
from pathlib import Path

import pytest

from devtools.complexity import main


def fake_ruff(directory: Path, scores: list[int]) -> Path:
    diagnostics = [{"message": f"f is too complex ({score} > 0)"} for score in scores]
    script = directory / "fake-ruff"
    script.write_text(f"#!/bin/sh\necho '{json.dumps(diagnostics)}'\n")
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return script


def run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    scores: list[int],
    *flags: str,
    settings: str = "",
) -> int:
    (tmp_path / "pyproject.toml").write_text(f"[tool.complexity]\n{settings}\n")
    monkeypatch.chdir(tmp_path)
    ruff = fake_ruff(tmp_path, scores)
    monkeypatch.setattr(sys, "argv", ["complexity.py", ".", "--ruff", str(ruff), *flags])
    return main()


def test_a_mean_under_the_ceiling_passes_and_shows_the_room_left(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    status = run(tmp_path, monkeypatch, [2, 2], "--min-callables", "1", "--ceiling", "3.0")

    assert status == 0
    assert "ceiling 3.000   room 2 complexity points" in capsys.readouterr().out


def test_a_mean_above_the_ceiling_fails_and_says_to_split(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    status = run(tmp_path, monkeypatch, [4, 4], "--min-callables", "1", "--ceiling", "3.0")

    assert status == 1
    assert "mean CC 4.000 is above the ceiling of 3.000" in capsys.readouterr().err


def test_the_ceiling_comes_from_the_project_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = "ceiling = 1.5\nmin-callables = 1"

    assert run(tmp_path, monkeypatch, [2, 2], settings=settings) == 1


def test_a_codebase_under_the_minimum_is_not_gated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    status = run(tmp_path, monkeypatch, [9, 9], "--min-callables", "3")

    assert status == 0
    assert "under 3 callables" in capsys.readouterr().out


def test_a_tolerance_setting_is_refused_because_the_check_no_longer_reads_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(SystemExit, match="tolerance in \\[tool.complexity\\]"):
        run(tmp_path, monkeypatch, [2, 2], settings="tolerance = 0.05")
