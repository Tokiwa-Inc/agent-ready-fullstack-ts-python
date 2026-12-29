"""Each function under `tests/` of this project that gives a deadline, and why its verdict does
not move with the machine. A key is `tests/path.py::function`, or `tests/path.py::Class.method`.
`tests/test_deadlines.py` reads it."""

from typing import Final

DEADLINES: Final[dict[str, str]] = {}
