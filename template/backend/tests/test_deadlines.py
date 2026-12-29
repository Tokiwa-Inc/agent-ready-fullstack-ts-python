"""A test gives no deadline to work that must succeed. A deadline of a test's own also covers that
work, and a loaded machine does not finish the work in time. So a wait of a test ends on what it
waits for: an event, a process that exits, a store that answers. A test that hangs fails at the
`timeout` of `pyproject.toml`, the one hang guard, which dumps the stacks.
`docs/adr/template/0048`.

A deadline that is meant to run out stands inside `pytest.raises(TimeoutError)`. Every other one
is in a function that `TEMPLATE_DEADLINES` or `devtools/deadlines.py` names with its reason.

The template owns this module and `TEMPLATE_DEADLINES`. The project owns `devtools/deadlines.py`.
"""

import ast
from collections.abc import Iterator
from pathlib import Path
from typing import Final

import pytest

from devtools.deadlines import DEADLINES

BACKEND: Final = Path(__file__).resolve().parents[1]

CONTEXTS: Final = frozenset(
    {"asyncio.timeout", "asyncio.timeout_at", "anyio.fail_after", "anyio.move_on_after"}
)
"""The calls that give the block they open a deadline."""

POSITIONAL: Final = frozenset({"join", "result", "wait"})
"""The methods of a thread, a process, a future and an event whose first argument is a timeout."""

CLOCKS: Final = frozenset({"monotonic", "monotonic_ns", "perf_counter", "time", "time_ns"})

HOLDS_ON_PURPOSE: Final = "holds a thread until the time passes, on purpose"
STAMPS_A_TIME: Final = "gives a lease the time the code under test compares it with"
ARMS_A_TIMER: Final = "arms a timer that the test ends itself"
RUNS_OUT: Final = "runs out on purpose, and answers that it did"

TEMPLATE_DEADLINES: Final = {
    "tests/loop_watch/slow/test_loop_watch.py::test_steps_that_each_use_little_cpu_are_named_nowhere": HOLDS_ON_PURPOSE,
    "tests/test_bounds.py::test_a_wait_that_ended_by_itself_is_not_ended_again": ARMS_A_TIMER,
    "tests/test_bounds.py::test_a_test_does_not_wait_for_a_bound_that_already_ran_out": ARMS_A_TIMER,
    "tests/test_bounds.py::_timed_out": RUNS_OUT,
    "tests/worker/test_worker.py::FakeClaims.renew": STAMPS_A_TIME,
    "tests/worker/test_worker.py::_claim": STAMPS_A_TIME,
    "tests/worker/test_worker.py::test_lease_renewal_continues_during_drain_and_cancel": STAMPS_A_TIME,
}


def test_no_test_gives_work_a_deadline_of_its_own() -> None:
    named = {**TEMPLATE_DEADLINES, **DEADLINES}

    unnamed = [
        f"{where} (line {line}): {source}"
        for where, line, source in deadlines_of(BACKEND)
        if where not in named
    ]

    assert unnamed == [], (
        "\n".join(unnamed)
        + "\nDelete the deadline, and wait for what the test needs. The `timeout` of pytest fails a "
        "test that hangs. A deadline that is meant to run out stands inside "
        "`pytest.raises(TimeoutError)`. Name any other in backend/devtools/deadlines.py."
    )


def test_each_named_deadline_is_one_a_test_still_gives() -> None:
    given = {where for where, _, _ in deadlines_of(BACKEND)}

    assert sorted({**TEMPLATE_DEADLINES, **DEADLINES}.keys() - given) == []


def test_the_run_fails_a_test_that_hangs(pytestconfig: pytest.Config) -> None:
    assert float(pytestconfig.getini("timeout")) > 0


@pytest.mark.parametrize(
    "source",
    [
        "async def test_one():\n    async with asyncio.timeout(5):\n        await done.wait()",
        "async def test_one():\n    await asyncio.wait_for(done.wait(), 5)",
        "async def test_one():\n    await asyncio.wait({task}, timeout=WITHIN)",
        "def test_one():\n    process.wait(timeout=30)",
        "def test_one():\n    thread.join(10)",
        "def test_one():\n    subprocess.run(command, timeout=60)",
        "def test_one():\n    ends = time.monotonic() + PATIENCE",
        "from asyncio import timeout as within\nasync def test_one():\n    within(5)",
        "def test_one():\n    with pytest.raises(KeyError):\n        thread.join(10)",
    ],
)
def test_a_deadline_is_found(tmp_path: Path, source: str) -> None:
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_one.py").write_text(source, encoding="utf-8")

    assert [where for where, _, _ in deadlines_of(tmp_path)] == ["tests/test_one.py::test_one"]


@pytest.mark.parametrize(
    "source",
    [
        "async def test_one():\n    await done.wait()",
        "def test_one():\n    process.wait(timeout=None)",
        "def test_one():\n    ', '.join(names)",
        "async def test_one():\n    with pytest.raises(TimeoutError):\n"
        "        async with asyncio.timeout(0.05):\n            await never.wait()",
        "def test_one():\n    with pytest.raises(subprocess.TimeoutExpired):\n"
        "        process.wait(timeout=1)",
    ],
)
def test_a_wait_with_no_deadline_to_refuse_passes(tmp_path: Path, source: str) -> None:
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_one.py").write_text(source, encoding="utf-8")

    assert list(deadlines_of(tmp_path)) == []


def deadlines_of(root: Path) -> Iterator[tuple[str, int, str]]:
    """Each deadline under `root/tests`: the function that gives it, its line and its source."""
    for path in sorted((root / "tests").rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        names = _imported(tree)
        for scope, node in _scoped(tree, ""):
            if _is_deadline(node, names):
                yield (
                    f"{path.relative_to(root).as_posix()}::{scope}",
                    node.lineno,
                    ast.unparse(node),
                )


def _imported(tree: ast.Module) -> dict[str, str]:
    """By each name that `tree` imports from a module, what it names."""
    return {
        alias.asname or alias.name: f"{node.module}.{alias.name}"
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
        for alias in node.names
    }


def _scoped(node: ast.AST, scope: str) -> Iterator[tuple[str, ast.expr]]:
    """Each expression under `node` that no `pytest.raises` of a timeout holds, with the function
    that holds it."""
    if isinstance(node, ast.With) and any(_expects_a_timeout(one) for one in node.items):
        return
    if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
        outer = scope.split(".")
        inside = not scope or (len(outer) == 1 and outer[0][:1].isupper())
        scope = f"{scope}.{node.name}".lstrip(".") if inside else scope
    if isinstance(node, ast.expr):
        yield scope, node
    for child in ast.iter_child_nodes(node):
        yield from _scoped(child, scope)


def _expects_a_timeout(item: ast.withitem) -> bool:
    call = item.context_expr
    return (
        isinstance(call, ast.Call)
        and ast.unparse(call.func) == "pytest.raises"
        and bool(call.args)
        and ast.unparse(call.args[0]) in {"TimeoutError", "subprocess.TimeoutExpired"}
    )


def _is_deadline(node: ast.expr, names: dict[str, str]) -> bool:
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return any(_reads_a_clock(side, names) for side in (node.left, node.right))
    if not isinstance(node, ast.Call):
        return False
    called = ast.unparse(node.func)
    called = names.get(called, called)
    if called in CONTEXTS:
        return bool(node.args) and not _is_none(node.args[0])
    if called == "asyncio.wait_for" and len(node.args) > 1:
        return not _is_none(node.args[1])
    if any(one.arg == "timeout" and not _is_none(one.value) for one in node.keywords):
        return True
    return (
        isinstance(node.func, ast.Attribute)
        and node.func.attr in POSITIONAL
        and len(node.args) == 1
        and _is_a_length(node.args[0])
    )


def _reads_a_clock(node: ast.expr, names: dict[str, str]) -> bool:
    if not isinstance(node, ast.Call):
        return False
    called = ast.unparse(node.func)
    module, _, name = names.get(called, called).rpartition(".")
    return name in CLOCKS and (module == "time" or module.endswith("loop()") or module == "loop")


def _is_none(node: ast.expr) -> bool:
    return isinstance(node, ast.Constant) and node.value is None


def _is_a_length(node: ast.expr) -> bool:
    if isinstance(node, ast.Constant):
        return isinstance(node.value, int | float)
    return isinstance(node, ast.Name) and node.id.isupper()
