"""The calls through which this project reads a stored value.

The project owns this module: the template writes it once and an update never touches it, so add
each call through which your code reads rows or other stored values.
`tests/shapes/test_stored.py` holds each module that makes one of these calls to build each model
that a `Location` reads only through that location. `docs/adr/template/0035`.
"""

READS: frozenset[str] = frozenset({"fetch", "fetchrow", "fetchval", "fetch_page"})
