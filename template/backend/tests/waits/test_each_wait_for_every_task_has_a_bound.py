"""Each wait under `app/` for every one of several tasks to end has a bound, and a task that a
cancel ends is awaited only through `app.waits.cancelled_within`. A task that catches its cancel
and waits on, with no bound around the wait, holds its caller for ever."""

import ast
from collections.abc import Iterator

from tests.source import APP, modules


def _is_call_of(node: ast.AST, module: str, name: str) -> bool:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == name
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == module
    )


def _waits_for_every_task(call: ast.Call) -> bool:
    keywords = {keyword.arg: keyword.value for keyword in call.keywords}
    when = keywords.get("return_when")
    return when is None or (isinstance(when, ast.Attribute) and when.attr == "ALL_COMPLETED")


def waits_with_no_bound(tree: ast.AST) -> Iterator[int]:
    """The line of each `asyncio.wait` in `tree` that waits for every task, with no `timeout`."""
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and _is_call_of(node, "asyncio", "wait")
            and _waits_for_every_task(node)
            and not any(keyword.arg == "timeout" for keyword in node.keywords)
        ):
            yield node.lineno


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
    found = [
        f"app/{module.path.relative_to(APP)}:{line}"
        for module in modules()
        for line in [*waits_with_no_bound(module.tree), *awaits_after_a_cancel(module.tree)]
    ]

    assert found == [], (
        "a task that catches its cancel and waits on holds this wait for ever. Wait for a task "
        "you cancelled with app.waits.cancelled_within, and give asyncio.wait a timeout."
    )


def test_a_wait_for_every_task_with_no_timeout_is_found() -> None:
    source = (
        "async def stop(tasks):\n"
        "    await asyncio.wait(tasks)\n"
        "    await asyncio.wait(tasks, return_when=asyncio.ALL_COMPLETED)\n"
        "    await asyncio.wait(tasks, timeout=1.0)\n"
        "    await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)\n"
    )

    assert list(waits_with_no_bound(ast.parse(source))) == [2, 3]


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
