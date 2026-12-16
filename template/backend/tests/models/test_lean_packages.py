"""A lean package imports nothing from the application, and nothing imports a name from it: each
importer names the module that defines what it uses. So an importer loads that module and the
ones below it, never the whole package."""

import ast
import re
from collections.abc import Iterator
from functools import cache
from pathlib import Path
from typing import Final

BACKEND: Final = Path(__file__).resolve().parents[2]
SOURCES: Final = ("app", "tests", "devtools")
LEAN: Final = ("app.models",)
"""The packages that import nothing. Add a package here when its `__init__` has no import left."""


def _files() -> Iterator[Path]:
    for top in SOURCES:
        yield from (BACKEND / top).rglob("*.py")


def _folder(package: str) -> Path:
    return BACKEND.joinpath(*package.split("."))


@cache
def _submodules(package: str) -> frozenset[str]:
    return frozenset(path.stem for path in _folder(package).glob("*.py")) - {"__init__"}


def _names_taken_from(text: str, package: str) -> Iterator[str]:
    parent, _, leaf = package.rpartition(".")
    if f"from {package} import" not in text and f"from {parent} import" not in text:
        return
    submodules = _submodules(package)
    for statement in re.finditer(
        rf"^[ \t]*[\"']?from {re.escape(package)} import (\([^)]*\)|[^\n]+)", text, re.MULTILINE
    ):
        listed = re.split(r"\\n|[\"']", statement[1])[0]
        for one in re.findall(r"[A-Za-z_][A-Za-z_0-9]*(?: as [A-Za-z_][A-Za-z_0-9]*)?", listed):
            name = one.split(" as ")[0]
            if name not in submodules:
                yield name
    for statement in re.finditer(
        rf"^[ \t]*[\"']?from {re.escape(parent)} import (\([^)]*\)|[^\n]+)", text, re.MULTILINE
    ):
        if re.search(rf"\b{leaf}\b", statement[1]):
            yield leaf


def test_a_lean_package_imports_nothing() -> None:
    held = [
        package
        for package in LEAN
        if any(
            isinstance(node, ast.Import | ast.ImportFrom)
            for node in ast.walk(ast.parse((_folder(package) / "__init__.py").read_text()))
        )
    ]

    assert held == [], f"{held} import in their __init__; a lean package imports nothing"


def test_nothing_imports_a_name_from_a_lean_package() -> None:
    found = [
        f"{path.relative_to(BACKEND)} {package}.{name}"
        for path in _files()
        for text in [path.read_text(encoding="utf-8")]
        for package in LEAN
        for name in _names_taken_from(text, package)
    ]

    assert found == [], f"import each name from the module that defines it: {found}"
