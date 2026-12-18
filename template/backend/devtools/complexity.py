from __future__ import annotations

import argparse
import json
import re
import statistics
import subprocess
import sys
import tomllib
from pathlib import Path

DEFAULT_CEILING = 3.0
DEFAULT_MIN_CALLABLES = 50

_DESCRIPTION = "Complexity ceiling check, measured by ruff. See docs/development.md."

_COMPLEXITY_IN_RUFF_C901_MESSAGE = re.compile(r"\((\d+) > 0\)")


def measure(ruff: str, paths: list[str]) -> list[int]:
    result = subprocess.run(
        [
            ruff,
            "check",
            "--select",
            "C90",
            "--config",
            "lint.mccabe.max-complexity = 0",
            "--output-format",
            "json",
            *paths,
        ],
        capture_output=True,
        text=True,
    )
    try:
        diagnostics = json.loads(result.stdout or "[]")
    except json.JSONDecodeError:
        sys.exit(f"error: could not parse ruff output. stderr: {result.stderr.strip()[:200]}")

    found = [
        int(match.group(1))
        for diagnostic in diagnostics
        if (match := _COMPLEXITY_IN_RUFF_C901_MESSAGE.search(str(diagnostic.get("message", ""))))
    ]
    if not found:
        sys.exit(
            "error: ruff reported no callables. Either the paths hold no functions, "
            "or ruff's C901 message format changed and this parser needs updating."
        )
    return sorted(found)


def summarise(complexities: list[int]) -> dict[str, float]:
    index = min(int(len(complexities) * 0.9), len(complexities) - 1)
    return {
        "callables": float(len(complexities)),
        "sum": float(sum(complexities)),
        "mean": round(statistics.mean(complexities), 4),
        "p90": float(complexities[index]),
    }


def load_config(start: Path) -> dict[str, float]:
    pyproject = start / "pyproject.toml"
    if not pyproject.exists():
        return {}
    with pyproject.open("rb") as handle:
        parsed = tomllib.load(handle)
    section = parsed.get("tool", {}).get("complexity", {})
    if "tolerance" in section:
        sys.exit(
            "error: tolerance in [tool.complexity] is not a setting any more. "
            "The check compares the mean to the ceiling alone. Remove the key."
        )
    return {key: float(section[key]) for key in ("ceiling", "min-callables") if key in section}


def room(now: dict[str, float], ceiling: float) -> float:
    return ceiling * now["callables"] - now["sum"]


def check_ceiling(now: dict[str, float], ceiling: float) -> int:
    if now["mean"] <= ceiling:
        return 0
    print(
        f"\nFAIL: mean CC {now['mean']:.3f} is above the ceiling of {ceiling:.3f}.\n"
        "Functions are fattening past the absolute limit. Split the functions\n"
        "that score highest. Raising the ceiling is a decision that lands in a\n"
        "diff for review, so it is not the way to make a build green.",
        file=sys.stderr,
    )
    return 1


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=_DESCRIPTION)
    parser.add_argument("paths", nargs="+", help="files or directories to measure")
    parser.add_argument("--ruff", default="ruff", help="ruff executable")
    parser.add_argument("--ceiling", type=float, default=None, help="mean CC may never exceed this")
    parser.add_argument("--min-callables", type=int, default=None, help="skip below this many")
    return parser.parse_args()


def main() -> int:
    args = _parse_args()
    config = load_config(Path.cwd())

    def setting(flag: float | int | None, key: str, fallback: float) -> float:
        return float(flag) if flag is not None else config.get(key, fallback)

    ceiling = setting(args.ceiling, "ceiling", DEFAULT_CEILING)
    minimum = setting(args.min_callables, "min-callables", DEFAULT_MIN_CALLABLES)

    now = summarise(measure(args.ruff, args.paths))
    print(
        f"callables {now['callables']:.0f}   complexity sum {now['sum']:.0f}   "
        f"mean CC {now['mean']:.3f}   p90 {now['p90']:.0f}"
    )

    if now["callables"] < minimum:
        print(
            f"under {minimum:.0f} callables: mean is too twitchy to gate on, "
            "so the per-function gate (ruff C901) carries this alone."
        )
        return 0

    print(f"ceiling {ceiling:.3f}   room {room(now, ceiling):.0f} complexity points")
    return check_ceiling(now, ceiling)


if __name__ == "__main__":
    raise SystemExit(main())
