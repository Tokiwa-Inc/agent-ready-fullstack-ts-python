"""Each wait under `app/` for every one of several tasks to end has a bound, and a task that a
cancel ends is awaited only through `app.waits.cancelled_within`. A task that catches its cancel
and waits on, with no bound around the wait, holds its caller for ever.

`MemoryDatabase.drained` is the exception. Only a test calls it, and the test's hang guard is its
bound."""

import ast
from collections.abc import Iterator
from typing import Final

from tests.source import APP, modules

A_TEST_WAITS: Final = ("store/memory.py", "drained")


def _is_call_of(node: ast.AST, module: str, name: str) -> bool:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == name
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == module
    )


def _races(call: ast.Call) -> bool:
    when = next((keyword.value for keyword in call.keywords if keyword.arg == "return_when"), None)
    return isinstance(when, ast.Attribute) and when.attr == "FIRST_COMPLETED"


def _bounded(call: ast.Call) -> bool:
    return any(
        keyword.arg == "timeout"
        and not (isinstance(keyword.value, ast.Constant) and keyword.value.value is None)
        for keyword in call.keywords
    )


def waits_with_no_bound(tree: ast.AST) -> Iterator[int]:
    """The line of each `asyncio.wait` in `tree` that may wait for every task, with no
    `timeout`. Only `FIRST_COMPLETED` races the tasks, and ends when one ends."""
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and _is_call_of(node, "asyncio", "wait")
            and not _races(node)
            and not _bounded(node)
        ):
            yield node.lineno


def calls_of(tree: ast.AST, name: str) -> Iterator[int]:
    """The line of each use of an attribute `name` in `tree`."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr == name:
            yield node.lineno


def _lines_of(tree: ast.AST, function: str) -> set[int]:
    return {
        line
        for node in ast.walk(tree)
        if isinstance(node, ast.AsyncFunctionDef) and node.name == function
        for line in range(node.lineno, (node.end_lineno or node.lineno) + 1)
    }


def _cancelled(statement: ast.stmt) -> str | None:
    value = statement.value if isinstance(statement, ast.Expr | ast.Assign) else None
    if (
        isinstance(value, ast.Call)
        and isinstance(value.func, ast.Attribute)
        and value.func.attr == "cancel"
    ):
        return ast.dump(value.func.value)
    return None


def awaits_after_a_cancel(tree: ast.AST) -> Iterator[int]:
    """The line of each `await` in `tree` of a task that a statement before it in its block
    cancelled."""
    for node in ast.walk(tree):
        for field in ("body", "orelse", "finalbody"):
            block = getattr(node, field, None)
            if not isinstance(block, list):
                continue
            cancelled: set[str] = set()
            for statement in block:
                for inner in ast.walk(statement):
                    if isinstance(inner, ast.Await) and ast.dump(inner.value) in cancelled:
                        yield inner.lineno
                task = _cancelled(statement)
                if task is not None:
                    cancelled.add(task)


def test_each_wait_for_every_task_has_a_bound() -> None:
    path, function = A_TEST_WAITS
    found = [
        f"app/{module.path.relative_to(APP)}:{line}"
        for module in modules()
        for line in {*waits_with_no_bound(module.tree), *awaits_after_a_cancel(module.tree)}
        - (_lines_of(module.tree, function) if module.path == APP / path else set())
    ]

    assert found == [], (
        "a task that catches its cancel and waits on holds this wait for ever. Wait for a task "
        "you cancelled with app.waits.cancelled_within, and give asyncio.wait a timeout."
    )


def test_no_app_code_calls_the_wait_that_only_a_test_bounds() -> None:
    _, function = A_TEST_WAITS
    found = [
        f"app/{module.path.relative_to(APP)}:{line}"
        for module in modules()
        for line in calls_of(module.tree, function)
    ]

    assert found == [], (
        f"`{function}` waits with no deadline, because only a test calls it. Under app/, give "
        "the wait its own bound."
    )


def test_a_call_of_the_wait_that_only_a_test_bounds_is_found() -> None:
    source = "async def stop(database):\n    await database.drained()\n"

    assert list(calls_of(ast.parse(source), "drained")) == [2]


def test_a_wait_for_every_task_with_no_timeout_is_found() -> None:
    source = (
        "async def stop(tasks):\n"
        "    await asyncio.wait(tasks)\n"
        "    await asyncio.wait(tasks, return_when=asyncio.ALL_COMPLETED)\n"
        "    await asyncio.wait(tasks, timeout=None)\n"
        "    await asyncio.wait(tasks, return_when=asyncio.FIRST_EXCEPTION)\n"
        "    await asyncio.wait(tasks, timeout=1.0)\n"
        "    await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)\n"
    )

    assert list(waits_with_no_bound(ast.parse(source))) == [2, 3, 4, 5]


def test_an_await_of_a_task_after_its_cancel_is_found() -> None:
    source = (
        "async def stop(self, other):\n"
        "    _ = self.task.cancel()\n"
        "    with suppress(CancelledError):\n"
        "        await self.task\n"
        "    other.cancel()\n"
        "    await self.other\n"
        "    await other\n"
    )

    assert list(awaits_after_a_cancel(ast.parse(source))) == [4, 7]
