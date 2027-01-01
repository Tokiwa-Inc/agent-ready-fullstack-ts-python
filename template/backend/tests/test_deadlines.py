"""A test gives no deadline to work that must succeed. A deadline of a test's own also covers that
work, and a loaded machine does not finish the work in time. So a wait of a test ends on what it
waits for: an event, a process that exits, a store that answers. A test that hangs fails at the
`timeout` of `pyproject.toml`, the one hang guard, which dumps the stacks.
`docs/adr/template/0048`.

A `pytest.mark.timeout` is a deadline too. So is one in the source of a child process: the Python or
the shell that a string of a test holds. A command that sleeps a length before its next step is one:
it gives the other work that length to happen.

A deadline that is meant to run out stands inside `pytest.raises(TimeoutError)`. Code that
requires a length and gets no bound from a test takes `tests.hang_guard.PAST_THE_HANG_GUARD`. Every
other deadline is in a function that `TEMPLATE_DEADLINES` or `devtools/deadlines.py` names with
its reason.

A test also bounds no measured time, which is a deadline that it judges after the work. A
verdict that gets worse as time passes is refused, and no list names an exception: an elapsed
time under a length, or a remaining time over one. A test asserts what happened. Where a wait must
end before its bound, it asserts `tests.bounds.Bounds.ran_out_by_itself`.

The template owns this module and `TEMPLATE_DEADLINES`. The project owns `devtools/deadlines.py`.
"""

import ast
import re
import textwrap
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

import pytest

from devtools.deadlines import DEADLINES

BACKEND: Final = Path(__file__).resolve().parents[1]

THIS_CHECK: Final = Path(__file__).resolve()

SHELL_DEADLINE: Final = re.compile(
    r"--(?:max-time|connect-timeout|retry)[ =]\d+"
    r"|\$\(seq [^)]*\)[^\n]*\bsleep\b[^;\n]*"
    r"|(?:^|[;&|(])\s*timeout\s+(?:-\S+\s+)*\d+"
)
"""A bound that a shell line gives: a flag of `curl`, a loop that counts its sleeps, or
`timeout`."""

SLEEPS_THEN_GOES_ON: Final = re.compile(
    r"(?<!exec )\bsleep [\d.]+[ \t]*(?:;|&&|\|\||\n(?=\s*\S))(?!\s*done\b)"
)
"""A command that sleeps a length before its next step, so that something else happens first. A
loop that sleeps between two looks is not one, and neither is a last step that hangs."""

CONTEXTS: Final = frozenset(
    {"asyncio.timeout", "asyncio.timeout_at", "anyio.fail_after", "anyio.move_on_after"}
)
"""The calls that give the block they open a deadline."""

POSITIONAL: Final = frozenset({"join", "result", "wait"})
"""The methods of a thread, a process, a future and an event whose first argument is a timeout."""

PORT_LENGTHS: Final = frozenset({"timeout_s", "timeout_seconds"})
"""The arguments that a port of the product names its bound with. A test gives a length there. A
name that it only passes on is the bound of its caller."""

CLOCKS: Final = frozenset({"monotonic", "monotonic_ns", "perf_counter", "time", "time_ns"})

DATES: Final = ("datetime.now", "datetime.utcnow", "date.today")

NO_BOUND: Final = "PAST_THE_HANG_GUARD"
"""The name in `tests.hang_guard` of the length that no run of a test lasts."""

HOLDS_ON_PURPOSE: Final = "holds a thread until the time passes, on purpose"
STAMPS_A_TIME: Final = "gives a lease the time the code under test compares it with"
ARMS_A_TIMER: Final = "arms a timer that the test ends itself"
RUNS_OUT: Final = "runs out on purpose, and answers that it did"
READ_BY_A_CHECK: Final = "is source that a check reads, which no run executes"

TEMPLATE_DEADLINES: Final = {
    "tests/loop_watch/slow/test_loop_watch.py::test_steps_that_each_use_little_cpu_are_named_nowhere": HOLDS_ON_PURPOSE,
    "tests/test_bounds.py::test_a_wait_that_ended_by_itself_is_not_ended_again": ARMS_A_TIMER,
    "tests/test_bounds.py::test_a_test_does_not_wait_for_a_bound_that_already_ran_out": ARMS_A_TIMER,
    "tests/test_bounds.py::_timed_out": RUNS_OUT,
    "tests/test_gate.py::test_each_way_to_expect_a_timeout_of_a_child_process_is_found": READ_BY_A_CHECK,
    "tests/waits/test_each_wait_for_every_task_has_a_bound.py::test_a_wait_for_every_task_with_no_timeout_is_found": READ_BY_A_CHECK,
    "tests/waits/test_the_only_door.py::test_a_wait_on_a_client_outside_waiting_is_found": READ_BY_A_CHECK,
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
    held = {where for where in TEMPLATE_DEADLINES if (BACKEND / where.partition("::")[0]).is_file()}

    assert sorted((held | DEADLINES.keys()) - given) == []


def test_no_test_bounds_a_measured_time() -> None:
    bounded = [
        f"{where} (line {line}): {source}" for where, line, source in elapsed_bounds_of(BACKEND)
    ]

    assert bounded == [], (
        "\n".join(bounded)
        + "\nA loaded machine fails each of these. Assert what happened and not how long it took. "
        "Where a wait must end before its bound, watch the bound with `tests.bounds.watched_bounds`. "
        "Where a time must fall in a window, compare it with a reading before the call and one "
        "after it."
    )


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
        "async def test_one():\n    await asyncio.to_thread(done.wait, 60)",
        "@pytest.mark.timeout(5)\ndef test_one():\n    pass",
        "async def test_one():\n    await host.run_command(command, timeout_s=60)",
        "def test_one():\n    subprocess.run(command, timeout=60)",
        "def test_one():\n    ends = time.monotonic() + PATIENCE",
        "from asyncio import timeout as within\nasync def test_one():\n    within(5)",
        'def test_one():\n    script = "import socket\\ns.wait(timeout=5)\\n"',
        'def test_one():\n    script = f"connect({port}, timeout=5)"',
        'def test_one():\n    run("curl --max-time 20 " + url)',
        'def test_one():\n    run("for i in $(seq 30); do curl -f x && break; sleep 1; done")',
        'def test_one():\n    run("true && timeout 30 make")',
        'def test_one():\n    run("sleep 0.4; echo done")',
        'def test_one():\n    run("echo held; sleep 1 && touch ran")',
        'def test_one():\n    run("sleep 1\\ntouch ran")',
        'def test_one():\n    run(f"echo {name}; sleep 2; touch {ran}")',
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
        'def test_one():\n    run("until curl -f x; do sleep 1; done; sleep 30")',
        'def test_one():\n    run("until [ -f go ]\\ndo\\n    sleep 1\\ndone")',
        'def test_one():\n    run("touch entered; exec sleep 60; fi")',
        'def test_one():\n    run("SET lock_timeout = 1")',
        "async def run_command(self, cmd, timeout_s):\n"
        "    return await self.held.run_command(cmd, timeout_s=timeout_s)",
        "def test_one():\n    process.wait(timeout=None)",
        "def test_one():\n    assert before < at <= time.time() + 60",
        "def test_one():\n    ', '.join(names)",
        "def test_one():\n    ', '.join(NAMES)",
        "def test_one():\n    process.wait(timeout=PAST_THE_HANG_GUARD)",
        "def test_one():\n    httpx.Client(timeout=httpx.Timeout(None))",
        "def test_one():\n    ends = time.monotonic() + PAST_THE_HANG_GUARD",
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
        if path.resolve() == THIS_CHECK:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        names = _imported(tree)
        asserted = _added_in_an_assert(tree)
        parts = _parts_of_f_strings(tree)
        held_by = _names_of_module_values(tree)
        for scope, node in _scoped(tree, ""):
            where = f"{path.relative_to(root).as_posix()}::{scope or held_by.get(node, '')}"
            if node not in asserted and _is_deadline(node, names):
                yield where, node.lineno, ast.unparse(node)
            elif node not in parts and (text := _text_of(node)) is not None:
                for bound in _deadlines_in_a_script(text):
                    yield where, node.lineno, bound


def _names_of_module_values(tree: ast.Module) -> dict[ast.AST, str]:
    """By each node of a value that the module assigns, the name that holds it."""
    return {
        node: ast.unparse(statement.target)
        if isinstance(statement, ast.AnnAssign)
        else ast.unparse(statement.targets[0])
        for statement in tree.body
        if isinstance(statement, ast.Assign | ast.AnnAssign) and statement.value is not None
        for node in ast.walk(statement.value)
    }


def _parts_of_f_strings(tree: ast.Module) -> set[ast.AST]:
    return {part for one in ast.walk(tree) if isinstance(one, ast.JoinedStr) for part in one.values}


def _text_of(node: ast.expr) -> str | None:
    """The text of a string, with a name in place of each value that an f-string fills in."""
    if isinstance(node, ast.Constant):
        return node.value if isinstance(node.value, str) else None
    if isinstance(node, ast.JoinedStr):
        return "".join(
            part.value if isinstance(part, ast.Constant) and isinstance(part.value, str) else "x"
            for part in node.values
        )
    return None


def _deadlines_in_a_script(text: str) -> Iterator[str]:
    """Each deadline in `text`, read as the source of a child process: Python, or else shell."""
    try:
        script = ast.parse(textwrap.dedent(text))
    except (SyntaxError, ValueError):
        for refused in (SHELL_DEADLINE, SLEEPS_THEN_GOES_ON):
            yield from (found.group().strip() for found in refused.finditer(text))
        return
    names = _imported(script)
    for _, node in _scoped(script, ""):
        if _is_deadline(node, names):
            yield ast.unparse(node)


def _added_in_an_assert(tree: ast.Module) -> set[ast.AST]:
    """Each sum that an `assert` compares. It is the end of a window that a time must fall in, and
    `test_no_test_bounds_a_measured_time` judges it."""
    return {
        node
        for one in ast.walk(tree)
        if isinstance(one, ast.Assert)
        for node in ast.walk(one.test)
        if isinstance(node, ast.BinOp)
    }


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
        sides = (node.left, node.right)
        return any(_reads_a_clock(side, names) for side in sides) and not any(
            _is_no_deadline(side) for side in sides
        )
    if not isinstance(node, ast.Call):
        return False
    called = ast.unparse(node.func)
    called = names.get(called, called)
    if called in CONTEXTS:
        return bool(node.args) and not _is_no_deadline(node.args[0])
    if called == "asyncio.wait_for" and len(node.args) > 1:
        return not _is_no_deadline(node.args[1])
    if called == "pytest.mark.timeout":
        return bool(node.args) and not _is_no_deadline(node.args[0])
    if any(_gives_a_deadline(one) for one in node.keywords):
        return True
    if called == "asyncio.to_thread" and node.args:
        return _waits_for_a_length(node.args[0], node.args[1:])
    return _waits_for_a_length(node.func, node.args)


def _gives_a_deadline(argument: ast.keyword) -> bool:
    if argument.arg == "timeout":
        return not _is_no_deadline(argument.value)
    return (
        argument.arg in PORT_LENGTHS
        and _is_a_length(argument.value)
        and not _is_no_deadline(argument.value)
    )


def _waits_for_a_length(method: ast.expr, arguments: list[ast.expr]) -> bool:
    return (
        isinstance(method, ast.Attribute)
        and method.attr in POSITIONAL
        and not isinstance(method.value, ast.Constant)
        and len(arguments) == 1
        and _is_a_length(arguments[0])
    )


def _reads_a_clock(node: ast.expr, names: dict[str, str]) -> bool:
    if not isinstance(node, ast.Call):
        return False
    called = ast.unparse(node.func)
    module, _, name = names.get(called, called).rpartition(".")
    return name in CLOCKS and (module == "time" or module.endswith("loop()") or module == "loop")


def _is_no_deadline(node: ast.expr) -> bool:
    if isinstance(node, ast.Name):
        return node.id == NO_BOUND
    if isinstance(node, ast.Call) and ast.unparse(node.func).endswith("Timeout"):
        return [_is_no_deadline(one) for one in node.args] == [True]
    return isinstance(node, ast.Constant) and node.value is None


def _is_a_length(node: ast.expr) -> bool:
    if isinstance(node, ast.Constant):
        return isinstance(node.value, int | float)
    return isinstance(node, ast.Name) and node.id.isupper()


@pytest.mark.parametrize(
    "body",
    [
        "began = time.monotonic()\n    work()\n    assert time.monotonic() - began < 1.0",
        "began = time.perf_counter()\n    took = time.perf_counter() - began\n    assert took <= QUICK",
        "began = time.monotonic()\n    took = time.monotonic() - began\n    assert 30 < took <= 42",
        "began = datetime.now(UTC)\n    assert (datetime.now(UTC) - began).total_seconds() < 5",
        "times = []\n    times.append(time.monotonic())\n    assert times[1] - times[0] < 1",
        "assert ticket.until - time.time() > 60",
        "assert 0 < ticket.until - time.time()",
        "began = loop.time()\n    if loop.time() - began > 5:\n        pytest.fail('late')",
        "began = time.monotonic()\n    while time.monotonic() - began < 5:\n        time.sleep(0.1)",
    ],
)
def test_a_bound_on_a_measured_time_is_found(tmp_path: Path, body: str) -> None:
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_one.py").write_text(
        f"def test_one():\n    {body}\n", encoding="utf-8"
    )

    assert [where for where, _, _ in elapsed_bounds_of(tmp_path)] == ["tests/test_one.py::test_one"]


@pytest.mark.parametrize(
    "body",
    [
        "began = time.monotonic()\n    work()\n    assert time.monotonic() - began >= 1.0",
        "before = time.time()\n    at = issue()\n    assert before + 60 <= at <= time.time() + 60",
        "before = datetime.now(UTC)\n    assert written() > before - timedelta(seconds=1)",
        "assert ticket.until - time.time() <= 60",
        "began = time.monotonic()\n    while time.monotonic() - began < HOLD:\n        pass",
        "began = time.monotonic()\n    if time.monotonic() - began < 1:\n        pytest.fail('soon')",
        "assert len(rows) - len(before) < 3",
    ],
)
def test_a_verdict_that_no_load_changes_passes(tmp_path: Path, body: str) -> None:
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_one.py").write_text(
        f"def test_one():\n    {body}\n", encoding="utf-8"
    )

    assert list(elapsed_bounds_of(tmp_path)) == []


@pytest.mark.parametrize(
    "source",
    [
        "async def checked():\n    began = time.monotonic()\n    rows = await work()\n"
        "    return time.monotonic() - began, rows\n\n"
        "async def test_one():\n    took, rows = await checked()\n    assert took < 1.0\n",
        "def age(path):\n    return time.time() - path.stat().st_mtime\n\n"
        "def test_one():\n    assert age(written) < 60\n",
    ],
)
def test_a_bound_on_a_time_that_a_helper_measured_is_found(tmp_path: Path, source: str) -> None:
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_one.py").write_text(source, encoding="utf-8")

    assert [where for where, _, _ in elapsed_bounds_of(tmp_path)] == ["tests/test_one.py::test_one"]


def elapsed_bounds_of(root: Path) -> Iterator[tuple[str, int, str]]:
    """Each comparison under `root/tests` that bounds a measured time: the function that holds it,
    its line and its source."""
    for path in sorted((root / "tests").rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        names = _imported(tree)
        returned = _returned_spans(tree, names)
        for scope, function in _functions(tree):
            times = _Times.of(function, names, returned)
            for compare, fails_where in _verdicts(function):
                if times.bounds(compare, fails_where):
                    yield (
                        f"{path.relative_to(root).as_posix()}::{scope}",
                        compare.lineno,
                        ast.unparse(compare),
                    )


def _returned_spans(tree: ast.Module, names: dict[str, str]) -> dict[str, list[int]]:
    """By each function of `tree` that returns a span, the span that each part of its answer
    holds. A test can judge a time that its helper measured."""
    returned: dict[str, list[int]] = {}
    for scope, function in _functions(tree):
        times = _Times.of(function, names, {})
        for node in ast.walk(function):
            if not isinstance(node, ast.Return) or node.value is None:
                continue
            parts = node.value.elts if isinstance(node.value, ast.Tuple) else [node.value]
            if any(spans := [times.span(part) for part in parts]):
                returned[scope] = spans
    return returned


def _calls_of_a_helper(
    function: ast.AST, returned: dict[str, list[int]]
) -> Iterator[tuple[str, int]]:
    """Each name that `function` gives a span through the answer of a helper in `returned`."""
    for node in ast.walk(function):
        match node:
            case ast.Assign(
                targets=[target],
                value=ast.Await(value=ast.Call(func=ast.Name(id=helper)))
                | ast.Call(func=ast.Name(id=helper)),
            ) if helper in returned:
                parts = target.elts if isinstance(target, ast.Tuple) else [target]
                for part, span in zip(parts, returned[helper], strict=False):
                    if span:
                        yield ast.unparse(part), span
            case _:
                pass


def _functions(tree: ast.Module) -> Iterator[tuple[str, ast.FunctionDef | ast.AsyncFunctionDef]]:
    """Each function and method of `tree` that no other function holds."""
    for node in tree.body:
        held = node.body if isinstance(node, ast.ClassDef) else [node]
        for one in held:
            if isinstance(one, ast.FunctionDef | ast.AsyncFunctionDef):
                prefix = f"{node.name}." if isinstance(node, ast.ClassDef) else ""
                yield f"{prefix}{one.name}", one


def _verdicts(function: ast.AST) -> Iterator[tuple[ast.Compare, bool]]:
    """Each comparison that decides whether `function` fails, and the answer that fails it. An
    `assert` and a loop that sleeps until it gives up fail on `False`. An `if` that raises fails
    on `True`."""
    for node in ast.walk(function):
        if isinstance(node, ast.Assert) or (isinstance(node, ast.While) and _sleeps(node)):
            decides, fails_where = node.test, False
        elif isinstance(node, ast.If) and _raises(node):
            decides, fails_where = node.test, True
        else:
            continue
        yield from ((one, fails_where) for one in ast.walk(decides) if isinstance(one, ast.Compare))


def _raises(node: ast.If) -> bool:
    return any(
        isinstance(one, ast.Raise)
        or (isinstance(one, ast.Call) and ast.unparse(one.func) == "pytest.fail")
        for statement in node.body
        for one in ast.walk(statement)
    )


def _sleeps(node: ast.While) -> bool:
    return any(
        isinstance(one, ast.Await)
        or (isinstance(one, ast.Call) and "sleep" in ast.unparse(one.func))
        for statement in node.body
        for one in ast.walk(statement)
    )


@dataclass
class _Times:
    """What one function reads from a clock. A span grows with the load of the machine where it
    is `1`, as an elapsed time does, and shrinks where it is `-1`, as a remaining time does."""

    names: dict[str, str]
    returned: dict[str, list[int]] = field(default_factory=dict)
    readings: set[str] = field(default_factory=set)
    spans: dict[str, int] = field(default_factory=dict)

    @classmethod
    def of(
        cls, function: ast.AST, names: dict[str, str], returned: dict[str, list[int]]
    ) -> "_Times":
        times = cls(names, returned, spans=dict(_calls_of_a_helper(function, returned)))
        assigned = list(_assignments(function))
        known = -1
        while known < len(times.readings) + len(times.spans):
            known = len(times.readings) + len(times.spans)
            for target, value in assigned:
                if times.reads(value):
                    times.readings.add(target)
                elif span := times.span(value):
                    times.spans[target] = span
        return times

    def reads(self, node: ast.expr) -> bool:
        """Whether `node` is a time that a clock gave, moved by a length or not."""
        match node:
            case ast.Call() if _reads_a_clock(node, self.names):
                return True
            case ast.Call() if ast.unparse(node.func).endswith(DATES):
                return True
            case ast.Name() | ast.Attribute():
                return ast.unparse(node) in self.readings
            case ast.Subscript():
                return ast.unparse(node.value) in self.readings
            case ast.BinOp(op=ast.Add()):
                return self.reads(node.left) or self.reads(node.right)
            case ast.BinOp(op=ast.Sub()):
                return self.reads(node.left) and _is_a_fixed_length(node.right)
            case _:
                return False

    def span(self, node: ast.expr) -> int:
        match node:
            case ast.BinOp(op=ast.Sub()) if not self.reads(node):
                if self.reads(node.left):
                    return 1
                return -1 if self.reads(node.right) else self.span(node.left)
            case ast.BinOp():
                return self.span(node.left) or self.span(node.right)
            case ast.Call():
                return self.span_of_answer(node)
            case ast.Await(value=awaited):
                return self.span(awaited)
            case ast.Name() | ast.Attribute():
                return self.spans.get(ast.unparse(node), 0)
            case _:
                return 0

    def span_of_answer(self, node: ast.Call) -> int:
        """The span that the answer of a call holds: of a length it converts, or of a helper."""
        match node:
            case ast.Call(func=ast.Name(id="abs" | "round" | "int" | "float"), args=[first, *_]):
                return self.span(first)
            case ast.Call(func=ast.Attribute(attr="total_seconds", value=of)):
                return self.span(of)
            case ast.Call(func=ast.Name(id=helper)) if len(self.returned.get(helper, [])) == 1:
                return self.returned[helper][0]
            case _:
                return 0

    def bounds(self, compare: ast.Compare, fails_where: bool) -> bool:
        """Whether more load can turn `compare` to `fails_where`, because it bounds a span of this
        function."""
        sides = [compare.left, *compare.comparators]
        for left, operator, right in zip(sides, compare.ops, sides[1:], strict=False):
            before, after = self.span(left), self.span(right)
            if fails_where:
                before, after = -before, -after
            match operator:
                case ast.Lt() | ast.LtE() if before > 0 or after < 0:
                    return True
                case ast.Gt() | ast.GtE() if before < 0 or after > 0:
                    return True
                case ast.Eq() if before or after:
                    return True
                case _:
                    pass
        return False


def _assignments(function: ast.AST) -> Iterator[tuple[str, ast.expr]]:
    """Each name that `function` gives a value, and each list that it adds one to."""
    for node in ast.walk(function):
        match node:
            case ast.Assign(targets=targets, value=value):
                yield from ((ast.unparse(target), value) for target in targets)
            case ast.AnnAssign(target=target, value=ast.expr() as value):
                yield ast.unparse(target), value
            case ast.NamedExpr(target=target, value=value):
                yield ast.unparse(target), value
            case ast.Call(func=ast.Attribute(attr="append", value=into), args=[value]):
                yield ast.unparse(into), value
            case _:
                pass


def _is_a_fixed_length(node: ast.expr) -> bool:
    return _is_a_length(node) or (
        isinstance(node, ast.Call) and ast.unparse(node.func).endswith("timedelta")
    )
