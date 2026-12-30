"""The hang guard of a test is the `timeout` of `pyproject.toml`. `tests/test_deadlines.py` refuses
a deadline that a test gives below it."""

from typing import Final

PAST_THE_HANG_GUARD: Final = 86_400
"""Seconds that no run of a test lasts. Give it where the code under test requires a length and
the test means no bound."""
