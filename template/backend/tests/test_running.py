"""A test starts a loop of the app with `tests.running.running`, or in a task group. A task that
nothing watches keeps its error while the test waits for the work of that task, and the wait
never ends."""

import ast
import asyncio
from collections.abc import Iterator
from pathlib import Path
from typing import Final

import pytest

from tests.running import running

BACKEND: Final = Path(__file__).resolve().parents[1]

LOOPS: Final = frozenset({"listen", "rounds", "serve", "work"})
"""The calls that answer a coroutine that runs until something stops it."""

STARTS: Final = frozenset({"create_task", "ensure_future"})


def _called(call: ast.Call) -> str:
    return ast.unparse(call.func).rpartition(".")[2]


def _task_groups(tree: ast.AST) -> set[str]:
    return {
        ast.unparse(item.optional_vars)
        for node in ast.walk(tree)
        if isinstance(node, ast.AsyncWith)
        for item in node.items
        if item.optional_vars is not None
        and isinstance(item.context_expr, ast.Call)
        and _called(item.context_expr) == "TaskGroup"
    }


def unwatched_loops(tree: ast.AST) -> Iterator[int]:
    """The line of each call in `tree` that starts a task for a loop outside a task group."""
    groups = _task_groups(tree)
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in STARTS
            and ast.unparse(node.func.value) not in groups
            and node.args
            and isinstance(node.args[0], ast.Call)
            and _called(node.args[0]) in LOOPS
        ):
            yield node.lineno


def test_each_loop_that_a_test_starts_is_watched() -> None:
    found = [
        f"{path.relative_to(BACKEND).as_posix()}:{line}"
        for path in sorted((BACKEND / "tests").rglob("*.py"))
        for line in unwatched_loops(ast.parse(path.read_text(encoding="utf-8")))
    ]

    assert found == [], (
        "a loop that fails here fails nothing, and the test waits for its work until the hang "
        "guard. Start it with `async with tests.running.running(...)`."
    )


def test_a_loop_started_outside_a_task_group_is_found() -> None:
    source = (
        "async def test_one(loop, server):\n"
        "    asyncio.create_task(work(claims))\n"
        "    loop.create_task(claims.listen(woken))\n"
        "    asyncio.ensure_future(server.serve())\n"
        "    async with asyncio.TaskGroup() as group:\n"
        "        group.create_task(rounds('slot', once))\n"
        "    asyncio.create_task(answers())\n"
    )

    assert sorted(unwatched_loops(ast.parse(source))) == [2, 3, 4]


async def test_an_error_of_the_loop_ends_the_wait_of_the_block() -> None:
    async def fails() -> None:
        raise LookupError("the loop failed")

    with pytest.raises(ExceptionGroup) as raised:
        async with running(fails()):
            _ = await asyncio.Event().wait()

    assert raised.group_contains(LookupError, match="the loop failed")


async def test_the_loop_is_cancelled_when_the_block_ends() -> None:
    async with running(asyncio.Event().wait()) as loop:
        assert not loop.done()

    assert loop.cancelled()
