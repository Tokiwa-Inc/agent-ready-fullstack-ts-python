"""The tables each schema entry changes, as a build that knows the table sees them.

An older build serves a database that holds entries it does not carry when none of those entries
changes a table the older build creates. `docs/adr/template/0003`.

A statement that only adds changes no table: a table, an index on plain columns that is not
unique, or a column of a built-in type with no constraint. Such a column is nullable, or has a
default that is a literal, `now()`, `clock_timestamp()`, `current_timestamp` or
`gen_random_uuid()`. Any other statement changes the table it names. A statement also changes
each table it references in a foreign key. Each table that a statement changes must be one that
the entries create.

An entry that this module cannot read may change every table, and `changed_tables` returns
`None` for it. So does an entry with a comment, a backslash, a dollar quote outside its `DO`
block, a quoted name that is not a plain word, or a qualified name, and a statement that
inherits, partitions, attaches or detaches. A `DO` block is read only when it holds guarded
statements alone, `IF <guard> THEN <statements> END IF;`, and each guard calls no function but
`EXISTS`, `current_schema`, `to_regclass` and `quote_ident`. Each statement is read as though its
guard passes. Each string literal is read as an empty one.
"""

import re
from collections.abc import Mapping, Sequence

Changes = frozenset[str] | None
"""The tables an entry changes. `None` when the entry may change every table."""

_NAME = r'"?([A-Za-z_]\w*)"?(?![\w."])'
_FLAGS = re.IGNORECASE | re.DOTALL
_IF_NEW = r"(?:IF\s+NOT\s+EXISTS\s+)?"
_ON_TABLE = rf"\s+ON\s+(?:ONLY\s+)?{_NAME}"

_CREATED = re.compile(rf"\bCREATE\s+(?:UNLOGGED\s+)?TABLE\s+{_IF_NEW}{_NAME}", _FLAGS)

_DO_BLOCK = re.compile(r"DO\s+\$(\w*)\$\s*BEGIN\s+(?P<body>.*?)\s*END\s*;?\s*\$\1\$", _FLAGS)
_GUARDED = re.compile(
    r"\s*IF\s+(?P<guard>(?:(?!\bTHEN\b).)*?)\s+THEN\s+"
    r"(?P<body>(?:(?!\bTHEN\b).)*?)\s*END\s+IF\s*;\s*",
    _FLAGS,
)
_CALL = re.compile(r"(\w+)\s*\(")
_GUARD_CALLS = frozenset({"exists", "current_schema", "to_regclass", "quote_ident"})

_UNREADABLE = re.compile(r"\bINHERITS?\b|\bPARTITION\b|\bATTACH\b|\bDETACH\b", _FLAGS)
_LITERAL = re.compile(r"'(?:[^']|'')*'")
_QUOTED_NAME = re.compile(r'"(\w+)"')
_UNREAD_TEXT = re.compile(r"--|/\*|\\|\$|'|\"|[\w)]\s*\.\s*[A-Za-z_]")
_REFERENCED = re.compile(rf"\bREFERENCES\s+{_NAME}", _FLAGS)

_NEW_TABLE = re.compile(rf"CREATE\s+TABLE\s+{_IF_NEW}{_NAME}\s*\(.*\)", _FLAGS)
_NEW_INDEX = re.compile(
    rf"CREATE\s+INDEX\s+(?:CONCURRENTLY\s+)?{_IF_NEW}\w+{_ON_TABLE}"
    r"\s*\(\s*\w+(?:\s*,\s*\w+)*\s*\)",
    _FLAGS,
)
_NEW_COLUMN = re.compile(
    rf"ALTER\s+TABLE\s+(?:IF\s+EXISTS\s+)?(?:ONLY\s+)?{_NAME}\s+ADD\s+COLUMN\s+{_IF_NEW}"
    r"\"?\w+\"?\s+(?P<definition>.+)",
    _FLAGS,
)
_COLUMN = re.compile(
    r"(?:text|character\s+varying|varchar|character|char|smallint|integer|int[248]?|bigint"
    r"|numeric|decimal|real|double\s+precision|float[48]?|boolean|bool|uuid|jsonb|json|bytea"
    r"|date|interval|inet|cidr|timestamptz|timestamp|timetz|time)"
    r"(?:\s*\(\s*\d+(?:\s*,\s*\d+)?\s*\))?(?:\s+with(?:out)?\s+time\s+zone)?(?:\s*\[\])*"
    r"(?P<options>(?:\s+(?:NULL|NOT\s+NULL|DEFAULT\s+"
    r"(?:''|-?\d+(?:\.\d+)?|true|false|now\(\)|clock_timestamp\(\)|current_timestamp"
    r"|gen_random_uuid\(\))(?:\s*::\s*\w+(?:\s*\[\])?)?))*)",
    _FLAGS,
)
_NOT_NULL = re.compile(r"\bNOT\s+NULL\b", _FLAGS)
_DEFAULT = re.compile(r"\bDEFAULT\b", _FLAGS)

_TARGETS = tuple(
    re.compile(pattern, _FLAGS)
    for pattern in (
        rf"ALTER\s+TABLE\s+(?:IF\s+EXISTS\s+)?(?:ONLY\s+)?{_NAME}\s",
        rf"CREATE\s+(?:UNIQUE\s+)?INDEX\s+(?:CONCURRENTLY\s+)?{_IF_NEW}\w+{_ON_TABLE}",
        rf"CREATE\s+(?:OR\s+REPLACE\s+)?(?:CONSTRAINT\s+)?TRIGGER\s+\w+\s+(?:(?!\bON\b).)*{_ON_TABLE}",
        rf"CREATE\s+POLICY\s+\"?\w+\"?{_ON_TABLE}",
        rf"(?:GRANT|REVOKE)\s+(?:(?!\bON\b).)*\bON\s+(?:TABLE\s+)?{_NAME}\s+(?:TO|FROM)\b",
    )
)


class DeclaredChangesRefused(ValueError):
    """A declaration in `ddl.DECLARED_CHANGES` names a key that is not an entry, an entry that
    `changed_tables` reads, or a table that no entry creates."""


def created_tables(entries: Sequence[tuple[str, str]]) -> frozenset[str]:
    """Every table that a `CREATE TABLE` in `entries` names, in lower case."""
    return frozenset(name.lower() for _, sql in entries for name in _CREATED.findall(sql))


def changed_tables(sql: str, created: frozenset[str]) -> Changes:
    """The tables in `created` that the entry `sql` changes, or `None` when it may change
    every table."""
    statements = _statements(sql)
    if statements is None:
        return None
    changed: set[str] = set()
    for statement in statements:
        if _UNREADABLE.search(statement):
            return None
        tables = {name.lower() for name in _REFERENCED.findall(statement)}
        if not _adds_only(statement):
            table = _target(statement)
            if table is None:
                return None
            tables.add(table)
        if not tables <= created:
            return None
        changed |= tables
    return frozenset(changed)


def entry_changes(
    entries: Sequence[tuple[str, str]], declared: Mapping[str, frozenset[str]]
) -> dict[str, Changes]:
    """What each entry changes, by key. A declaration gives the tables for an entry that
    `changed_tables` cannot read. Raises `DeclaredChangesRefused` when a declaration names a key
    that is not an entry, an entry that `changed_tables` reads, or a table that no entry
    creates."""
    created = created_tables(entries)
    read = {key: changed_tables(sql, created) for key, sql in entries}
    readable = {key: tables for key, tables in read.items() if tables is not None}
    refused = [
        *(f"{key} is not an entry" for key in declared if key not in read),
        *(
            f"{key} is read as changing {sorted(readable[key])}, so it takes no declaration"
            for key in declared
            if key in readable
        ),
        *(
            f"{key} declares {sorted(tables - created)}, which no entry creates"
            for key, tables in declared.items()
            if tables - created
        ),
    ]
    if refused:
        raise DeclaredChangesRefused("; ".join(refused))
    return {key: declared.get(key, changes) for key, changes in read.items()}


def _statements(sql: str) -> list[str] | None:
    block = _DO_BLOCK.fullmatch(sql.strip())
    body = _QUOTED_NAME.sub(
        r"\1", _LITERAL.sub("''", sql if block is None else block.group("body"))
    )
    if _UNREAD_TEXT.search(_LITERAL.sub("", body)):
        return None
    if block is None:
        return _split(body)
    guarded = list(_GUARDED.finditer(body))
    if "".join(match.group(0) for match in guarded) != body:
        return None
    calls = {call.lower() for match in guarded for call in _CALL.findall(match.group("guard"))}
    if not calls <= _GUARD_CALLS:
        return None
    return [statement for match in guarded for statement in _split(match.group("body"))]


def _split(sql: str) -> list[str]:
    return [statement.strip() for statement in sql.split(";") if statement.strip()]


def _adds_only(statement: str) -> bool:
    if _NEW_TABLE.fullmatch(statement) or _NEW_INDEX.fullmatch(statement):
        return True
    column = _NEW_COLUMN.fullmatch(statement)
    if column is None:
        return False
    definition = _COLUMN.fullmatch(column.group("definition"))
    if definition is None:
        return False
    options = definition.group("options")
    return _NOT_NULL.search(options) is None or _DEFAULT.search(options) is not None


def _target(statement: str) -> str | None:
    for pattern in _TARGETS:
        found = pattern.match(statement)
        if found is not None:
            return found.group(1).lower()
    return None
