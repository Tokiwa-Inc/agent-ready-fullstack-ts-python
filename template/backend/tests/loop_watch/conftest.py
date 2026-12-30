"""The loop watch names a hold by the stack of the loop's thread. A callback that counts the work
of a step would head that stack, so no test of this folder counts."""

from collections.abc import Generator

import pytest

from tests.event_loop import uncounted


@pytest.fixture(autouse=True)
def stacks_without_the_counter() -> Generator[None]:
    with uncounted():
        yield
