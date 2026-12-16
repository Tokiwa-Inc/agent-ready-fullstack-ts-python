# 0007. The models are a layering, written down

Date: 2026-10-05

## Status

Accepted. Amended on 2026-12-16: the package no longer re-exports a shape. An importer names the
module that defines it.

## Context

The models are what the contract is generated from. One `models.py` is the second file that a
project grows past, and it becomes the largest file in the backend. A project then splits it.

The first split is often circular. A union of every row body must sit above all the bodies. One
body must name a vocabulary that the module of the union also holds. Python reports a cycle
between two modules only for some import orders. The build that breaks is then not the build
that introduced the cycle.

A layering stays a layering only if an import that crosses it fails.

## Decision

- `app/models/` is a package. `shared` is at the bottom and imports nothing. Each other module
  may import only the modules that `LAYERS` names for it.
- `LAYERS` is in `tests/models/layers.py`. The project owns that module, and the template writes
  it once. `tests/models/test_layering.py` holds the tests, and the template owns it.
  [0015](0015-the-template-owns-the-mechanism-and-the-project-owns-its-list.md) records that
  split.
- `LAYERS` is written by hand and not derived from the imports. A new import that crosses a
  layer fails `test_a_module_imports_only_from_below_it`. To widen `LAYERS` is a line that a
  reviewer reads.
- Each entry in `LAYERS` lists only the imports that its module makes. A permission that nothing
  uses looks like a decision and is an oversight.
- `test_the_layers_named_here_are_the_modules_that_exist` fails on a module with no entry.
  `test_the_layering_is_acyclic` fails on a cycle of any length.
- `app/models/__init__.py` imports nothing. An importer names the module that defines a shape:
  `from app.models.tasks import Task`. Python runs a package `__init__` before any module inside
  it, so a re-export made every import of one shape load all the shapes and what they import.
  `tests/models/test_lean_packages.py` fails on an import in `__init__.py`, and on any
  `from app.models import <name>` where the name is not a module of the package.
- `combine-as-imports` in `backend/pyproject.toml` keeps imports from one module to one statement.

## Considered options

- **One `models.py`.** Every project rewrites it. A template file that every project rewrites is
  a merge conflict on every `copier update`.
- **`__all__` in `__init__.py`.** It is a second list of the same names, in a different place
  from the import that already states them. `X as X` is the explicit re-export that a type
  checker reads.
- **Re-export every shape from the package.** A move of a shape between layers then changes no
  importer. The template first chose this. A real project measured the cost: its package
  re-exported 881 names, and an import of one loaded 165 of its modules. A codemod and the type
  checker make a move of a shape one commit, so this option lost.

## Consequences

- A new module needs an entry in `LAYERS`. The tests fail until it has one.
- A module in `app/models/` never imports `app.models`. It names no shape, so that import is a
  mistake. `test_a_module_imports_only_from_below_it` fails on it and names `__init__`.
- A shape that moves between modules changes each importer.
- As the template ships it, no module imports another, so every entry in `LAYERS` is empty and
  the tests cannot fail. They start to hold at the first import between two modules. That is the
  first time a layering can go wrong.
