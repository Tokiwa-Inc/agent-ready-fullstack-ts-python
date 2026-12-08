"""A refusal a route raises is declared on it, and a refusal declared is raised somewhere.

Read from the source rather than driven, so a raise on a branch no test reaches still counts.
`docs/adr/template/0006`.
"""

import ast
import re
from collections.abc import Mapping
from pathlib import Path
from typing import ClassVar, NamedTuple

from fastapi import HTTPException

from app import errors, refusal
from app.failing import declared
from app.failures import STILL_SAYS_A_CAUGHT_ERROR
from app.main import create_app
from app.refusal import SAID_OF_EACH_BOUND, SOMETHING_WENT_WRONG, ApiError, responses
from tests.routes.walk import endpoints_of
from tests.source import APP, modules, nodes


def _error_classes() -> dict[str, type[ApiError]]:
    return {
        name: value
        for name, value in vars(errors).items()
        if isinstance(value, type) and issubclass(value, ApiError) and value is not ApiError
    }


ERRORS = _error_classes()


def _module_of(path: Path) -> str:
    parts = path.relative_to(APP.parent).with_suffix("").parts
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def _name_of(node: ast.expr) -> str | None:
    """`X` for both `X` and `something.X`, and `None` for anything else."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _raised_in(body: list[ast.stmt]) -> set[str]:
    """Every `ApiError` a block raises, by class name, called or bare, qualified or not."""
    found: set[str] = set()
    for statement in body:
        for node in ast.walk(statement):
            if isinstance(node, ast.Raise) and node.exc is not None:
                raised = node.exc.func if isinstance(node.exc, ast.Call) else node.exc
                name = _name_of(raised)
                if name in ERRORS:
                    found.add(name)
    return found


def _named_in(value: ast.AST) -> set[str]:
    """The classes every `responses(...)` call inside `value` names."""
    return {
        name
        for node in ast.walk(value)
        if isinstance(node, ast.Call) and _name_of(node.func) == "responses"
        for argument in node.args
        if (name := _name_of(argument)) is not None
    }


def _route_decorator(decorator: ast.expr) -> ast.Call | None:
    """`decorator` when it is `<something>router.<verb>(...)`, and `None` otherwise."""
    if not isinstance(decorator, ast.Call) or not isinstance(decorator.func, ast.Attribute):
        return None
    owner = _name_of(decorator.func.value)
    return decorator if owner is not None and owner.endswith("router") else None


class Route(NamedTuple):
    module: str
    name: str
    raised: frozenset[str]
    declared: frozenset[str]


def _routes() -> list[Route]:
    found: list[Route] = []
    for module, node in nodes():
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            for decorator in node.decorator_list:
                route = _route_decorator(decorator)
                if route is not None:
                    declared = next(
                        (_named_in(one.value) for one in route.keywords if one.arg == "responses"),
                        set(),
                    )
                    found.append(
                        Route(
                            _module_of(module.path),
                            node.name,
                            frozenset(_raised_in(node.body)),
                            frozenset(declared),
                        )
                    )
    return found


ROUTES = _routes()


def test_the_walk_finds_every_route_the_app_serves_and_no_other() -> None:
    """The tests below pass against an empty walk. Compared with the handlers read off the
    running app, by module and name, so a walk that stops matching fails here instead."""
    served = sorted(
        (route.endpoint.__module__, route.endpoint.__name__)
        for _, route in endpoints_of(create_app())
    )

    assert sorted((route.module, route.name) for route in ROUTES) == served


def test_a_route_declares_every_refusal_it_raises() -> None:
    undeclared = [
        f"{route.module}.{route.name} raises {sorted(route.raised - route.declared)}"
        for route in ROUTES
        if route.raised - route.declared
    ]

    assert undeclared == [], (
        f"{undeclared}. Name each in responses(...) on the route's decorator, or openapi.json "
        f"does not describe it and the frontend cannot be typed against it."
    )


def test_no_refusal_is_declared_and_unreachable() -> None:
    declared: set[str] = set()
    for module in modules():
        declared |= _named_in(module.tree)

    unreachable = sorted(set(ERRORS) - declared)

    assert unreachable == [], (
        f"{unreachable} are defined in app/errors.py and named by no route. Declare them where "
        f"they can happen, or delete them."
    )


def test_nothing_in_app_builds_an_http_exception() -> None:
    """A bare `HTTPException` is a refusal neither test above can see. `ApiError` subclasses it
    rather than building one, so nothing in `app/` is exempt."""
    bare = sorted(
        f"{module.path.relative_to(APP.parent)}:{getattr(node, 'lineno', 0)}"
        for module, node in nodes()
        if isinstance(node, ast.Call) and _name_of(node.func) == "HTTPException"
    )

    assert bare == [], (
        f"{bare} build an HTTPException directly. Declare the refusal as a class in "
        f"app/errors.py, raise that, and name it in responses(...) on the route."
    )


class _NoSuchItem(ApiError):
    status: ClassVar[int] = 404
    description: ClassVar[str] = "No such item"


class _NoSuchList(ApiError):
    status: ClassVar[int] = 404
    description: ClassVar[str] = "No such list"


class _ListArchived(ApiError):
    status: ClassVar[int] = 409
    description: ClassVar[str] = "That list is archived"


def test_refusals_sharing_a_status_are_one_declaration_naming_both() -> None:
    """OpenAPI holds one description per status, so a route that answers `404` for two reasons
    says both in it rather than losing one."""
    declared = responses(_NoSuchItem, _NoSuchList, _ListArchived)

    assert declared[404]["description"] == "No such item, or no such list"
    assert declared[409]["description"] == "That list is archived"


def test_every_refusal_in_app_errors_is_built_on_app_refusal() -> None:
    """`app/errors.py` is the project's and an update never touches it, so a project generated
    before `app/refusal.py` existed still defines its own `ApiError` there. Its refusals then
    pass every test above by being invisible to them."""
    own = sorted(
        name
        for name, value in vars(errors).items()
        if isinstance(value, type)
        and issubclass(value, HTTPException)
        and not issubclass(value, refusal.ApiError)
    )

    assert own == [], (
        f"app/errors.py defines {own} on its own HTTPException. Delete its ApiError, _joined and "
        f"responses, and import ApiError and responses from app.refusal instead."
    )


REFUSALS = frozenset(
    name
    for module in (errors, refusal)
    for name, value in vars(module).items()
    if isinstance(value, type) and issubclass(value, ApiError)
)


def _says_a_caught_error(tree: ast.AST) -> list[int]:
    """The line of each refusal built inside `except ... as name` from an argument that reads
    `name`."""
    return sorted(
        call.lineno
        for handler in ast.walk(tree)
        if isinstance(handler, ast.ExceptHandler) and handler.name is not None
        for call in ast.walk(ast.Module(body=handler.body, type_ignores=[]))
        if isinstance(call, ast.Call) and _name_of(call.func) in REFUSALS
        for argument in [*call.args, *(keyword.value for keyword in call.keywords)]
        if any(
            isinstance(read, ast.Name) and read.id == handler.name for read in ast.walk(argument)
        )
    )


def _said_by_module() -> dict[str, list[int]]:
    """The lines of each module under `app/` that builds a refusal from an error it caught."""
    return {
        str(module.path.relative_to(APP.parent)): lines
        for module in modules()
        if (lines := _says_a_caught_error(module.tree))
    }


def against_the_count(
    said: Mapping[str, list[int]], listed: Mapping[str, int]
) -> tuple[dict[str, list[int]], dict[str, int]]:
    """Each module that says more caught errors than `listed` counts for it, with its lines, and
    each module that `listed` counts more for than it says, with what it says."""
    return (
        {module: lines for module, lines in said.items() if len(lines) > listed.get(module, 0)},
        {
            module: len(said.get(module, []))
            for module, count in listed.items()
            if len(said.get(module, [])) < count
        },
    )


def test_no_refusal_says_the_words_of_an_error_it_caught() -> None:
    """A refusal's `detail` reaches a person, and an error's own words reach only the log.
    `STILL_SAYS_A_CAUGHT_ERROR` in `app/failures.py` counts each module that does today.
    `docs/adr/template/0031`."""
    more, fewer = against_the_count(_said_by_module(), STILL_SAYS_A_CAUGHT_ERROR)

    assert more == {}, (
        f"{more} build a refusal from an error they caught, at these lines, more often than "
        f"STILL_SAYS_A_CAUGHT_ERROR in app/failures.py counts. Pass no detail, or a sentence of "
        f"your own, and let the log carry the error."
    )
    assert fewer == {}, (
        f"STILL_SAYS_A_CAUGHT_ERROR in app/failures.py counts more for these modules than they "
        f"say now: {fewer}. Lower each count to what the module says, and remove a module at 0."
    )


def test_a_module_over_its_count_is_named_and_one_under_it_is_named() -> None:
    said = {"app/a.py": [4, 9], "app/b.py": [7]}

    assert against_the_count(said, {"app/a.py": 2, "app/b.py": 1}) == ({}, {})
    assert against_the_count(said, {"app/a.py": 1}) == (said, {})
    assert against_the_count({}, {"app/a.py": 2}) == ({}, {"app/a.py": 0})
    assert against_the_count(said, {"app/a.py": 3, "app/b.py": 1}) == ({}, {"app/a.py": 2})


def test_a_refusal_built_from_a_caught_error_is_found() -> None:
    tree = ast.parse(
        "try:\n"
        "    pass\n"
        "except LookupError as missing:\n"
        "    raise NoSuchTask(str(missing)) from missing\n"
        "except ValueError as wrong:\n"
        "    raise NoSuchJob() from wrong\n"
    )

    assert _says_a_caught_error(tree) == [4]


CODE_SHAPED = re.compile(r"[_`/(){}\[\]<>=]|\w\.\w|[a-z][A-Z]|\b[A-Z][A-Za-z]*-[A-Z]")
"""A word written for a program: a name, a path, a call, an attribute or a header."""


def spelled_as_code(sentence: str) -> list[str]:
    """Each word of `sentence` that `CODE_SHAPED` reads as code."""
    return [word for word in sentence.split() if CODE_SHAPED.search(word)]


def _refusals_of_app(base: type[ApiError]) -> list[type[ApiError]]:
    found: list[type[ApiError]] = []
    for subclass in base.__subclasses__():
        if subclass.__module__.startswith("app."):
            found.append(subclass)
        found.extend(_refusals_of_app(subclass))
    return found


def _sentences_a_person_reads() -> dict[str, str]:
    return {
        **{
            f"{one.__module__}.{one.__name__}": one.description
            for one in _refusals_of_app(ApiError)
        },
        **{f"SAID_OF_EACH_BOUND[{bound!r}]": said for bound, said in SAID_OF_EACH_BOUND.items()},
        "SOMETHING_WENT_WRONG": SOMETHING_WENT_WRONG,
        **{f"the cause {cause!r}": said for cause, said in declared().items()},
    }


def test_every_sentence_a_person_reads_is_written_in_words() -> None:
    """Each refusal, bound and cause of `app/` says its sentence with no word spelled as code.
    `docs/adr/template/0031`."""
    coded = {
        where: words
        for where, sentence in _sentences_a_person_reads().items()
        if (words := spelled_as_code(sentence))
    }

    assert coded == {}, (
        f"These sentences reach a person and name a part of the system as code: {coded}. Say "
        f"what happened in plain words. The screen offers the action, and the log names the part."
    )


def test_a_word_spelled_as_code_is_found_and_a_plain_word_is_not() -> None:
    assert spelled_as_code(
        "No database connection is free. Ask again after the seconds in Retry-After"
    ) == ["Retry-After"]
    assert spelled_as_code("TaskNotFound in app/errors.py from max_connections") == [
        "TaskNotFound",
        "app/errors.py",
        "max_connections",
    ]
    assert spelled_as_code("Call refresh() on job.state with `x`") == [
        "refresh()",
        "job.state",
        "`x`",
    ]
    assert spelled_as_code("The PDF was too large. Pick a smaller one, or a JPEG.") == []
