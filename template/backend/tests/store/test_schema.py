"""The schema, asserted without a Postgres to apply it to.

`ddl.py` is data, so most of what can go wrong with it is checkable here, in milliseconds,
in the fast tier. `tests/integration/test_postgres.py` covers only what needs a real server.

`migrate()` is drivable by a fake because `Conn` is deliberately two methods. That is the
whole reason it is two methods.
"""

import json
import re
from pathlib import Path
from typing import Any

import asyncpg
import pytest

from app.store import Checked, ddl
from app.store.conn import (
    DEFAULT_SCHEMA,
    InvalidSchemaName,
    migration_lock,
    resolve_schema,
)
from app.store.ddl import statements
from app.store.migrate import (
    MIGRATION_BOUNDS,
    LockNotGrantedError,
    MigrationBounds,
    SchemaBehindError,
    apply,
    check,
    emit_sql,
    entry_hashes,
    known_keys,
    known_version,
)
from app.store.roles import APPEND_ONLY_TABLE, app_role, emit_roles_sql, owner_role
from app.store.timeouts import SMALLEST_BOUND, TIMEOUTS
from devtools.schema import SCHEMA_BASELINE

SCHEMA_SQL = Path(__file__).resolve().parents[3] / "deploy" / "schema.sql"
ROLES_SQL = Path(__file__).resolve().parents[3] / "deploy" / "roles.sql"

ADD_COLUMN = "ADD COLUMN IF NOT EXISTS"
CREATE_TABLE = "CREATE TABLE IF NOT EXISTS"


SHORT_PAUSES = MigrationBounds(attempt=0.001, longest_pause=0.004)
GIVES_UP_AT_ONCE = MigrationBounds(attempt=0.001, lock_wait=SMALLEST_BOUND)
"""Bounds a test outlasts in well under a second."""

A_HOLDER = "pid 4242, role someone, application 'psql', idle in transaction, transaction since then: SELECT 1"

NEVER_MIGRATED: list[str] = []
"""What the ledger holds on a database nothing has applied. The `applied` default is every key
this build carries, so a test that wants a current database says nothing."""


class FakeConn:
    """`Conn` with no database behind it. Records what it was asked to run.

    `applied` is what the ledger holds, and it drives every answer this fake gives.

    `ledger_exists` separates a database with no ledger from one whose ledger holds no rows.
    They answer the same thing and reach `applied_keys` by different branches, so the fake has
    to be able to say which.

    `refusals` says how many times each statement ends its lock wait before it runs, and
    `migration_lock_held` that another session holds the migration lock.
    """

    def __init__(
        self,
        applied: list[str] | None = None,
        *,
        may_set_role: bool = False,
        ledger_exists: bool | None = None,
        refusals: dict[str, int] | None = None,
        migration_lock_held: bool = False,
    ) -> None:
        self.executed: list[str] = []
        self.asked: list[str] = []
        self._refusals: dict[str, int] = {} if refusals is None else dict(refusals)
        self._migration_lock_held: bool = migration_lock_held
        self.recorded: list[str] = []
        self._applied: list[str] = known_keys("app") if applied is None else applied
        self._may_set_role: bool = may_set_role
        self._ledger_exists: bool = bool(self._applied) if ledger_exists is None else ledger_exists

    async def execute(self, query: str, *args: Any) -> str:
        if self._refusals.get(query, 0) > 0:
            self._refusals[query] -= 1
            raise asyncpg.LockNotAvailableError("canceling statement due to lock timeout")
        self.executed.append(query)
        if query.startswith("INSERT INTO applied_once"):
            self.recorded.append(str(args[0]))
        return "OK"

    async def fetchval(self, query: str, *_args: Any) -> Any:
        self.asked.append(query)
        if "pg_try_advisory_lock" in query:
            return not self._migration_lock_held
        if "pg_stat_activity" in query:
            return A_HOLDER
        if "to_regclass" in query:
            return 12345 if self._ledger_exists else None
        if "string_agg" in query:
            return "\n".join(sorted(self._applied)) or None
        if "pg_has_role" in query:
            return self._may_set_role
        raise AssertionError(f"the fake was asked something it does not answer: {query}")


def stray_semicolons(sql: str) -> int:
    """Semicolons outside dollar-quoted bodies, string literals and `--` comments.

    An entry is one statement, so it carries no terminator of its own: `emit_sql` adds one and
    the ledger records one key per statement. Any semicolon this finds is a second statement
    hiding in an entry.

    Written here rather than in `app/` because it asserts a property of the data rather than
    doing any work at run time.
    """
    count = 0
    index = 0
    while index < len(sql):
        if sql.startswith("--", index):
            index = sql.find("\n", index)
            if index == -1:
                break
        elif sql[index] == "'":
            index = sql.find("'", index + 1)
            if index == -1:
                break
        elif sql[index] == "$":
            end = sql.find("$", index + 1)
            tag = sql[index : end + 1] if end != -1 else "$"
            closing = sql.find(tag, end + 1)
            index = closing + len(tag) - 1 if closing != -1 else len(sql)
        elif sql[index] == ";":
            count += 1
        index += 1
    return count


def test_every_key_is_unique() -> None:
    keys = [key for key, _ in ddl.SCHEMA]
    assert len(keys) == len(set(keys))


def test_the_literal_list_is_already_in_applied_order() -> None:
    assert [key for key, _ in ddl.SCHEMA] == sorted(key for key, _ in ddl.SCHEMA)


def test_the_schema_entry_sorts_first() -> None:
    assert known_keys()[0] == ddl.SCHEMA_ENTRY_KEY


def test_every_entry_is_exactly_one_statement() -> None:
    for key, sql in ddl.statements():
        assert stray_semicolons(sql) == 0, (
            f"{key} contains a `;` outside a quoted body, so it is more than one statement. "
            f"`emit_sql` joins entries with `;` and the ledger records one key per statement."
        )


def repairs_out_of_step(entries: list[tuple[str, str]]) -> list[str]:
    """Every way a repair entry and the `CREATE` it repairs can disagree.

    A column lands twice: in its table's `CREATE`, which stays the whole truth about the table,
    and as an `ALTER TABLE ... ADD COLUMN IF NOT EXISTS` keyed above it. The `CREATE` alone
    reaches no database that already has the table, the `ALTER` alone leaves the `CREATE` lying
    about it, and an `ALTER` keyed below its `CREATE` runs before the table exists.

    Taken as an argument rather than read from `ddl.SCHEMA`, so each way of disagreeing is driven
    whatever repairs the live schema happens to ship.
    """
    creates = {
        body.split(CREATE_TABLE, 1)[1].split()[0]: (key, body)
        for key, body in entries
        if CREATE_TABLE in body
    }
    found: list[str] = []
    for key, sql in entries:
        if ADD_COLUMN not in sql:
            continue
        table = sql.split("ALTER TABLE", 1)[1].split()[0]
        column = sql.split(ADD_COLUMN, 1)[1].split()[0]
        if table not in creates:
            found.append(f"{key} alters {table}, which has no CREATE entry")
            continue
        created_by, create = creates[table]
        if column not in create:
            found.append(f"{key} adds {table}.{column} and the CREATE for {table} does not name it")
        if key < created_by:
            found.append(f"{key} repairs {table} and sorts below {created_by}, which creates it")
    return found


A_TASKS_CREATE = (
    "0010_tasks",
    f"{CREATE_TABLE} tasks (\n  id uuid PRIMARY KEY,\n  note text\n)",
)
A_TASKS_REPAIR = ("0200_tasks_note", f"ALTER TABLE tasks {ADD_COLUMN} note text")


def test_every_repair_is_in_step_with_its_create() -> None:
    assert ddl.statements(), "there are no entries at all"
    assert repairs_out_of_step(ddl.statements()) == []


def test_a_repair_keyed_below_its_create_is_reported() -> None:
    """Entries run in key order, so this one runs against a table that does not exist yet."""
    early = ("0005_tasks_note", A_TASKS_REPAIR[1])

    assert repairs_out_of_step([early, A_TASKS_CREATE]) == [
        "0005_tasks_note repairs tasks and sorts below 0010_tasks, which creates it"
    ]


def test_a_repair_whose_column_is_missing_from_its_create_is_reported() -> None:
    """The `CREATE` stays the whole truth about the table, or a fresh database and an existing
    one end up with different columns."""
    bare = ("0010_tasks", f"{CREATE_TABLE} tasks (\n  id uuid PRIMARY KEY\n)")

    assert repairs_out_of_step([bare, A_TASKS_REPAIR]) == [
        "0200_tasks_note adds tasks.note and the CREATE for tasks does not name it"
    ]


def test_a_repair_for_a_table_nothing_creates_is_reported() -> None:
    assert repairs_out_of_step([A_TASKS_REPAIR]) == [
        "0200_tasks_note alters tasks, which has no CREATE entry"
    ]


def test_a_repair_in_step_with_its_create_is_not_reported() -> None:
    assert repairs_out_of_step([A_TASKS_CREATE, A_TASKS_REPAIR]) == []


def tables_out_of_order(entries: list[tuple[str, str]], tables: tuple[str, ...]) -> list[str]:
    """Every table in `tables` that is not created, then given its policy, then forced, in key
    order."""
    steps = {
        "created": f"{CREATE_TABLE} <t> (",
        "given its policy": "CREATE POLICY <t>_tenant_isolation ON <t> ",
        "forced": "ALTER TABLE <t> ENABLE ROW LEVEL SECURITY",
    }
    found: list[str] = []
    for table in tables:
        keys = {
            step: [key for key, sql in entries if spelled.replace("<t>", table) in sql]
            for step, spelled in steps.items()
        }
        missing = [step for step, matched in keys.items() if not matched]
        if missing:
            found.append(f"{table} is never {' or '.join(missing)}")
        elif [one[0] for one in keys.values()] != sorted(one[0] for one in keys.values()):
            found.append(
                f"{table} is " + ", then ".join(f"{step} at {keys[step][0]}" for step in keys)
            )
    return found


def test_every_tenant_table_is_created_then_given_its_policy_then_forced() -> None:
    assert tables_out_of_order(ddl.statements(), ddl.TENANT_TABLES) == []


def test_a_table_forced_before_its_policy_is_reported() -> None:
    entries = [
        ("0010_tasks", f"{CREATE_TABLE} tasks (\n  id uuid PRIMARY KEY\n)"),
        (
            "0100_tasks_force",
            "ALTER TABLE tasks ENABLE ROW LEVEL SECURITY, FORCE ROW LEVEL SECURITY",
        ),
        ("0120_tasks_policy", "CREATE POLICY tasks_tenant_isolation ON tasks FOR ALL"),
    ]

    assert tables_out_of_order(entries, ("tasks",)) == [
        "tasks is created at 0010_tasks, then given its policy at 0120_tasks_policy, then forced "
        "at 0100_tasks_force"
    ]


def audits_out_of_order(entries: list[tuple[str, str]], tables: tuple[str, ...]) -> list[str]:
    """Every table in `tables` but `audit_events` that is not audited after it is forced and after
    `audit_row_change` exists, and `audit_events` when it is audited at all."""
    found: list[str] = []
    function = [key for key, sql in entries if "FUNCTION audit_row_change()" in sql]
    for table in tables:
        forced = [key for key, sql in entries if f"ALTER TABLE {table} ENABLE ROW" in sql]
        audited = [
            key
            for key, sql in entries
            if all(
                f"CREATE TRIGGER {table}_audit_{write} " in sql for write, _ in ddl.AUDITED_WRITES
            )
        ]
        if table in ddl.UNAUDITED_TABLES:
            found += [f"{table} is audited at {key}" for key in audited]
        elif not audited:
            found.append(f"{table} is never audited")
        elif not function or not forced or audited[0] < max(function[0], forced[0]):
            found.append(
                f"{table} is audited at {audited[0]}, before it is forced or the function exists"
            )
    return found


def test_every_tenant_table_but_the_unaudited_is_audited_once_it_is_forced() -> None:
    assert audits_out_of_order(ddl.statements(), ddl.TENANT_TABLES) == []


def test_each_versioned_table_bumps_its_version_after_the_table_and_the_function_exist() -> None:
    keys = [key for key, _ in ddl.statements()]
    entries = dict(ddl.statements())
    for table in ddl.VERSIONED_TABLES:
        [created] = [key for key in keys if f"CREATE TABLE IF NOT EXISTS {table} " in entries[key]]
        [bumped] = [
            key
            for key in keys
            if all(
                f"CREATE TRIGGER {table}_version_{write} " in entries[key]
                for write, _ in ddl.AUDITED_WRITES
            )
        ]
        assert max(created, ddl.VERSIONED_ENTRY_KEY) < bumped


def test_a_table_audited_before_it_is_forced_is_reported() -> None:
    entries = [
        (ddl.AUDIT_FUNCTION_ENTRY_KEY, "CREATE OR REPLACE FUNCTION audit_row_change()"),
        ("0100_tasks_audit", dict(ddl.statements())["0140_tasks_audit"]),
        ("0120_tasks_force", "ALTER TABLE tasks ENABLE ROW LEVEL SECURITY"),
    ]

    assert audits_out_of_order(entries, ("tasks",)) == [
        "tasks is audited at 0100_tasks_audit, before it is forced or the function exists"
    ]


def test_audited_audit_events_are_reported() -> None:
    audit = dict(ddl.statements())["0140_tasks_audit"].replace("tasks", APPEND_ONLY_TABLE)

    assert audits_out_of_order([("0141_audit_events_audit", audit)], (APPEND_ONLY_TABLE,)) == [
        "audit_events is audited at 0141_audit_events_audit"
    ]


def test_the_audit_function_reads_every_acting_setting() -> None:
    body = dict(ddl.statements())[ddl.AUDIT_FUNCTION_ENTRY_KEY]

    assert [
        name for name in ddl.ACTING_GUCS if f"current_setting('{name}', true)" not in body
    ] == []


def test_a_table_never_forced_is_reported() -> None:
    entries = [
        ("0010_tasks", f"{CREATE_TABLE} tasks (\n  id uuid PRIMARY KEY\n)"),
        ("0100_tasks_policy", "CREATE POLICY tasks_tenant_isolation ON tasks FOR ALL"),
    ]

    assert tables_out_of_order(entries, ("tasks",)) == ["tasks is never forced"]


def test_known_version_is_the_last_key() -> None:
    assert known_version() == known_keys()[-1]


def test_a_schema_name_that_is_not_an_identifier_is_refused() -> None:
    for hostile in (
        'app"; DROP SCHEMA public',
        "App",
        "1app",
        "",
        "a" * 64,
        "public schema",
    ):
        with pytest.raises(InvalidSchemaName):
            resolve_schema(hostile)


def test_a_plain_identifier_is_accepted() -> None:
    assert resolve_schema("tasks_app") == "tasks_app"
    assert resolve_schema(None) == DEFAULT_SCHEMA


def test_the_migration_lock_is_stable_and_differs_per_schema() -> None:
    assert migration_lock("app") == migration_lock("app")
    assert migration_lock("app") != migration_lock("other")
    assert -(2**63) <= migration_lock("app") < 2**63


async def test_apply_runs_every_entry_against_an_empty_database() -> None:
    conn = FakeConn(NEVER_MIGRATED)

    assert await apply(conn, "app") == known_version()

    assert conn.recorded == known_keys()
    assert any("pg_try_advisory_lock" in query for query in conn.asked)
    assert any("pg_advisory_unlock" in query for query in conn.executed)
    assert conn.executed.index('SET search_path TO "app"') < conn.executed.index(
        ddl.APPLIED_ONCE_DDL
    )


async def test_apply_becomes_the_owner_where_it_may_and_carries_on_where_it_may_not() -> None:
    """Objects created without `SET ROLE` fall outside the owner's default privileges, and the
    application is refused at query time rather than here. Where the role does not exist at
    all -- a developer's own Postgres -- carrying on is the bootstrap, and `FORCE` keeps those
    objects policy-bound whoever owns them."""
    permitted = FakeConn(NEVER_MIGRATED, may_set_role=True)
    await apply(permitted, "app")
    assert 'SET ROLE "app_owner"' in permitted.executed

    bootstrap = FakeConn(NEVER_MIGRATED, may_set_role=False)
    await apply(bootstrap, "app")
    assert not any(query.startswith("SET ROLE") for query in bootstrap.executed)
    assert bootstrap.recorded == known_keys()


async def test_apply_runs_only_the_schema_entry_on_a_database_that_is_already_current() -> None:
    conn = FakeConn()

    assert await apply(conn, "app") == known_version()

    assert conn.recorded == [ddl.SCHEMA_ENTRY_KEY]
    assert not any(sql in conn.executed for _, sql in statements("app")[1:])
    locked = next(i for i, query in enumerate(conn.asked) if "pg_try_advisory_lock" in query)
    read = next(i for i, query in enumerate(conn.asked) if "string_agg" in query)
    assert locked < read


async def test_apply_runs_only_an_entry_keyed_below_the_ones_already_applied() -> None:
    """The failure a `max(key)` comparison could not see. A repair banded under an existing
    entry leaves the highest applied key where it was, and runs because the ledger lacks it."""
    entries = statements("app")
    keys = [key for key, _ in entries]
    conn = FakeConn([*keys[:1], *keys[2:]])

    await apply(conn, "app")

    assert conn.recorded == keys[:2]
    assert [sql for _, sql in entries[1:] if sql in conn.executed] == [entries[1][1]]


async def test_apply_runs_an_entry_again_after_its_lock_wait_ends() -> None:
    _, sql = statements("app")[3]
    conn = FakeConn(NEVER_MIGRATED, refusals={sql: 2})

    assert await apply(conn, "app", SHORT_PAUSES) == known_version()

    assert conn.recorded == known_keys()
    assert conn.executed.count(sql) == 1


async def test_apply_stops_and_names_the_holders_when_a_lock_stays_held() -> None:
    key, sql = statements("app")[3]
    conn = FakeConn(NEVER_MIGRATED, refusals={sql: 10**6})

    with pytest.raises(LockNotGrantedError, match=key) as stopped:
        await apply(conn, "app", GIVES_UP_AT_ONCE)

    assert A_HOLDER in str(stopped.value)
    assert conn.recorded == known_keys()[:3]
    assert any("pg_advisory_unlock" in query for query in conn.executed)


async def test_apply_stops_when_another_migration_holds_the_lock_and_runs_nothing() -> None:
    conn = FakeConn(NEVER_MIGRATED, migration_lock_held=True)

    with pytest.raises(LockNotGrantedError, match="the migration lock") as stopped:
        await apply(conn, "app", GIVES_UP_AT_ONCE)

    assert A_HOLDER in str(stopped.value)
    assert conn.recorded == []
    assert not any("pg_advisory_unlock" in query for query in conn.executed)


def test_a_bound_under_a_millisecond_is_refused() -> None:
    with pytest.raises(ValueError, match="under a millisecond"):
        MigrationBounds(attempt=0.0)


def test_an_attempt_at_a_lock_lasts_well_under_the_applications_statement_bound() -> None:
    """Each query of the application on a table waits behind an attempt on that table."""
    assert MIGRATION_BOUNDS.attempt * 2 <= TIMEOUTS.statement


async def test_apply_revokes_the_ledger_on_every_run() -> None:
    """The bootstrap order is migrate first, provision roles second, so the run that creates
    the tables is usually the one with no role to revoke from yet. Every run revokes, so the
    next one catches up. Otherwise that database keeps an application role able to write its
    own ledger, and `check` could be handed an answer it forged."""
    conn = FakeConn()

    await apply(conn, "app")

    assert any("REVOKE" in query and "applied_once" in query for query in conn.executed)


async def test_check_never_writes_anything() -> None:
    """The property that lets a role holding no `CREATE` run it: it only ever reads."""
    conn = FakeConn()

    assert await check(conn, "app") == Checked(known_version(), ())

    assert conn.executed == []


async def test_check_refuses_a_database_whose_ledger_exists_and_holds_nothing() -> None:
    """A truncated ledger and a database that was never migrated answer the same thing, and
    reach it by different branches: `to_regclass` finds the table, then `string_agg` over no
    rows answers NULL. Both mean nothing has been applied."""
    conn = FakeConn(NEVER_MIGRATED, ledger_exists=True)

    with pytest.raises(SchemaBehindError):
        await check(conn, "app")


async def test_check_refuses_a_database_missing_any_entry_and_names_the_fix() -> None:
    conn = FakeConn(NEVER_MIGRATED)

    with pytest.raises(SchemaBehindError, match="make migrate"):
        await check(conn, "app")

    assert conn.executed == []


async def test_check_refuses_a_database_missing_only_an_entry_below_the_highest_key() -> None:
    """The highest applied key is unchanged here, so a marker comparison serves this database.
    It is missing whatever that entry creates, and every query naming it fails."""
    keys = known_keys("app")
    conn = FakeConn([*keys[:1], *keys[2:]])

    with pytest.raises(SchemaBehindError, match=keys[1]):
        await check(conn, "app")


A_NEWER_KEY = "9999_a_newer_entry"
"""A key that a newer build carries and this one does not."""


async def test_check_serves_and_names_a_newer_entry() -> None:
    """A newer release step has run, and the previous release still serves while the rollout
    replaces it. `make shapes-check` decided before the merge that it can."""
    conn = FakeConn([*known_keys("app"), A_NEWER_KEY])

    assert await check(conn, "app") == Checked(known_version(), (A_NEWER_KEY,))

    assert conn.executed == []


async def test_apply_runs_over_a_newer_entry_and_leaves_the_withheld_writes_alone() -> None:
    """A rollback runs the previous release step, and the previous build then serves. The newer
    release step withheld the writes its own build names, so this one leaves them alone."""
    conn = FakeConn([*known_keys("app"), A_NEWER_KEY])

    assert await apply(conn, "app") == known_version()

    assert conn.recorded == [ddl.SCHEMA_ENTRY_KEY]
    assert not any("REVOKE" in query for query in conn.executed if "applied_once" in query)


def test_the_committed_schema_sql_is_what_the_generator_emits() -> None:
    assert SCHEMA_SQL.exists(), f"{SCHEMA_SQL} is missing; run `make schema`"
    assert SCHEMA_SQL.read_text() == emit_sql(DEFAULT_SCHEMA), (
        "deploy/schema.sql does not match app/store/ddl.py. Run `make schema` and commit "
        "the result, the same way openapi.json follows the models."
    )


def test_no_shipped_entry_body_has_changed() -> None:
    """The rule `ddl.py` states, mechanised: never edit an entry that already shipped.

    Fires in the pre-commit hook, before a database exists to be wrong. Why the baseline is
    something a person updates rather than a file `make schema` rewrites is in
    `docs/adr/template/0003-the-application-never-applies-ddl.md`.
    """
    assert SCHEMA_BASELINE.exists(), f"{SCHEMA_BASELINE} is missing; run `make schema`"
    shipped = json.loads(SCHEMA_BASELINE.read_text())
    current = entry_hashes(DEFAULT_SCHEMA)

    added = sorted(set(current) - set(shipped))
    assert not added, (
        f"{added} is in app/store/ddl.py and not in .schema-baseline.json. Run `make schema` "
        f"and commit the result."
    )
    removed = sorted(set(shipped) - set(current))
    assert not removed, (
        f"{removed} is recorded in .schema-baseline.json and gone from app/store/ddl.py. "
        f"`make schema` refuses this too, and says what to do about it."
    )
    edited = sorted(key for key, was in shipped.items() if current[key] != was)
    assert not edited, (
        f"{edited} shipped, and the body has changed since. A database that already ran it "
        f"never gets the change: `make migrate` skips each key its ledger holds, every "
        f"key still matches, and every query naming what you added fails. Restore the entry, "
        f"or keep a new column in "
        f"the CREATE, add it as a repair keyed from {ddl.REPAIR_BAND:04d}, and re-record that "
        f"one hash in .schema-baseline.json by hand."
    )


def test_the_emitted_script_records_every_key() -> None:
    emitted = emit_sql(DEFAULT_SCHEMA)
    for key in known_keys(DEFAULT_SCHEMA):
        assert f"VALUES('{key}', " in emitted, (
            f"{key} is applied by the script and never recorded, so the startup check would "
            f"report a database that ran the whole script as behind."
        )


DESTRUCTIVE = re.compile(
    r"\bDROP\s+TABLE\b|\bDROP\s+COLUMN\b|\bALTER\s+COLUMN\s+\w+\s+TYPE\b|\bRENAME\b",
    re.IGNORECASE,
)
_ALTER_TABLE = re.compile(
    r"\bALTER\s+TABLE\s+(?:IF\s+EXISTS\s+)?(?:ONLY\s+)?(?:[\w\"]+\.)?[\w\"]+\s+",
    re.IGNORECASE,
)
_ADD_COLUMN_CLAUSE = re.compile(
    r"^ADD\s+(?:COLUMN\s+)?(?:IF\s+NOT\s+EXISTS\s+)?"
    r"(?!CONSTRAINT\b|PRIMARY\b|UNIQUE\b|FOREIGN\b|CHECK\b|EXCLUDE\b)\S+",
    re.IGNORECASE,
)
_SQL_TOKEN = re.compile(
    r"--[^\n]*"
    r"|/\*.*?\*/"
    r"|[Ee]'(?:\\.|''|[^'\\])*'"
    r"|'(?:''|[^'])*'"
    r'|"(?:""|[^"])*"'
    r"|(\$(?:[A-Za-z_][A-Za-z_0-9]*)?\$).*?\1",
    re.DOTALL,
)
_NON_COLUMN_DEFAULT = re.compile(
    r"\bSET\s+DEFAULT\b|\bDEFAULT\s+(?:\(\s*)*(?:CAST\s*\(\s*)?NULL\b(?!\s*\()",
    re.IGNORECASE,
)
_IS_NOT_NULL = re.compile(r"\bIS\s+NOT\s+NULL\b", re.IGNORECASE)
_NOT_NULL = re.compile(r"\bNOT\s+NULL\b", re.IGNORECASE)
_FILLED_BY_COLUMN = re.compile(r"\b(?:DEFAULT|GENERATED)\b", re.IGNORECASE)


def _scrub_token(match: re.Match[str]) -> str:
    token = match.group(0)
    if token.startswith('"'):
        return '"_"'
    if token.startswith(("--", "/*")):
        return " "
    return "''"


def _next_depth(char: str, depth: int) -> int:
    if char == "(":
        return depth + 1
    if char == ")":
        return max(depth - 1, 0)
    return depth


def _split_alter_body(sql: str, start: int) -> list[str]:
    actions: list[str] = []
    depth = 0
    clause_start = start
    for index in range(start, len(sql)):
        char = sql[index]
        depth = _next_depth(char, depth)
        if depth == 0 and char in (",", ";"):
            actions.append(sql[clause_start:index])
            if char == ";":
                return actions
            clause_start = index + 1
    actions.append(sql[clause_start:])
    return actions


def not_null_add_without_default(sql: str) -> str | None:
    """The first `ALTER TABLE ... ADD COLUMN ... NOT NULL` clause in `sql` that gives no
    `DEFAULT` or `GENERATED` value, or `None` when none is there."""
    scrubbed = _SQL_TOKEN.sub(_scrub_token, sql)
    for match in _ALTER_TABLE.finditer(scrubbed):
        for raw in _split_alter_body(scrubbed, match.end()):
            clause = raw.strip()
            if _ADD_COLUMN_CLAUSE.match(clause) is None:
                continue
            no_is_not_null = _IS_NOT_NULL.sub("", clause)
            column_defaults = _NON_COLUMN_DEFAULT.sub("", clause)
            if _NOT_NULL.search(no_is_not_null) and not _FILLED_BY_COLUMN.search(column_defaults):
                return clause
    return None


def test_every_entry_is_additive() -> None:
    """The rule that lets `check` serve a database ahead of this build.

    An older instance can only keep running against a newer schema because no migration is
    able to take away or reshape something it writes to, or refuse its inserts with a new
    required column that has no default. That is a convention until something refuses the
    spelling, and a convention is what a rolling deploy would discover the hard way.
    """
    for key, sql in statements(DEFAULT_SCHEMA):
        found = DESTRUCTIVE.search(sql)
        assert found is None, (
            f"{key} contains {found.group(0)!r}. Migrations here are additive: an instance of "
            f"the previous release is still serving while this runs, and app/store/migrate.py "
            f"lets it because nothing can remove what it writes to."
        )
        not_null = not_null_add_without_default(sql)
        assert not_null is None, (
            f"{key} adds a NOT NULL column without a DEFAULT or GENERATED value ({not_null!r}). "
            f"An older build inserting rows writes no value for it and fails."
        )


@pytest.mark.parametrize(
    "sql",
    [
        "ALTER TABLE tasks ADD COLUMN note text NOT NULL",
        "ALTER TABLE tasks ADD COLUMN IF NOT EXISTS note text NOT NULL",
        "ALTER TABLE tasks ADD note text NOT NULL",
        "ALTER TABLE tasks ADD COLUMN status text CHECK (status IN ('a', 'b')) NOT NULL",
        "ALTER TABLE tasks ADD COLUMN status text CHECK (status <> 'DEFAULT') NOT NULL",
        "ALTER TABLE tasks ADD COLUMN a text DEFAULT 'x', ADD COLUMN b text NOT NULL",
        'ALTER TABLE "app"."tasks" ADD COLUMN IF NOT EXISTS note text NOT NULL',
        'ALTER TABLE "my-tasks" ADD COLUMN "default" text NOT NULL',
        'ALTER TABLE tasks ADD COLUMN "a,b" text NOT NULL',
        "ALTER TABLE tasks ADD COLUMN note text NOT NULL -- DEFAULT 'fake'",
        "ALTER TABLE tasks ADD COLUMN note text NOT NULL /* DEFAULT 'fake' */",
        "ALTER TABLE tasks ADD COLUMN parent_id uuid NOT NULL REFERENCES tasks(id) ON DELETE SET DEFAULT",
        "ALTER TABLE tasks ADD COLUMN parent_id uuid NOT NULL REFERENCES tasks(id) ON UPDATE SET DEFAULT",
        "ALTER TABLE tasks ADD COLUMN note text NOT NULL DEFAULT NULL",
        "ALTER TABLE tasks ADD COLUMN note text NOT NULL DEFAULT NULL::text",
        "ALTER TABLE tasks ADD COLUMN note text NOT NULL DEFAULT (NULL)",
        "ALTER TABLE tasks ADD COLUMN note text NOT NULL DEFAULT (NULL::text)",
        "ALTER TABLE tasks ADD COLUMN note text NOT NULL DEFAULT CAST(NULL AS text)",
        "ALTER TABLE tasks ADD COLUMN note text NOT NULL CHECK (other IS NOT NULL)",
    ],
)
def test_adding_a_not_null_column_without_a_default_is_refused(sql: str) -> None:
    assert not_null_add_without_default(sql) is not None


@pytest.mark.parametrize(
    "sql",
    [
        "ALTER TABLE tasks ADD COLUMN IF NOT EXISTS note text",
        "ALTER TABLE tasks ADD COLUMN IF NOT EXISTS note text NOT NULL DEFAULT 'ok'",
        "ALTER TABLE tasks ADD COLUMN IF NOT EXISTS note text DEFAULT 'a, b' NOT NULL",
        "ALTER TABLE tasks ADD COLUMN IF NOT EXISTS note text NOT NULL DEFAULT $$a, b; NOT NULL$$",
        "ALTER TABLE tasks ADD COLUMN IF NOT EXISTS note text NOT NULL DEFAULT $tag$a, b$tag$",
        "ALTER TABLE tasks ADD COLUMN IF NOT EXISTS note text NOT NULL DEFAULT NULLIF('', '')",
        "ALTER TABLE tasks ADD COLUMN IF NOT EXISTS note text NOT NULL DEFAULT coalesce(NULL, 'a')",
        "ALTER TABLE tasks ADD COLUMN IF NOT EXISTS ratio numeric(10, 2) NOT NULL DEFAULT 0",
        "ALTER TABLE tasks ADD COLUMN IF NOT EXISTS status text CHECK (status IN ('a', 'b')) NOT NULL DEFAULT 'a'",
        "ALTER TABLE tasks ADD COLUMN IF NOT EXISTS full text GENERATED ALWAYS AS (title || '') STORED NOT NULL",
        "ALTER TABLE tasks ADD COLUMN IF NOT EXISTS seq bigint GENERATED BY DEFAULT AS IDENTITY NOT NULL",
        "ALTER TABLE tasks ADD COLUMN IF NOT EXISTS checked text CHECK (checked IS NOT NULL OR alt IS NOT NULL)",
        "ALTER TABLE tasks ADD CONSTRAINT check_title CHECK (title IS NOT NULL)",
        "-- ALTER TABLE tasks ADD COLUMN note text NOT NULL",
        "/* ALTER TABLE tasks ADD COLUMN note text NOT NULL */",
        "CREATE TABLE IF NOT EXISTS items (id uuid PRIMARY KEY, note text NOT NULL)",
    ],
)
def test_adding_a_nullable_or_filled_column_is_allowed(sql: str) -> None:
    assert not_null_add_without_default(sql) is None


def test_every_created_index_leads_with_the_tenant() -> None:
    """The one real performance constraint of row-level security, mechanised.

    Every query the application makes is filtered by `tenant_id`, so an index that does not
    lead with it cannot be used to satisfy that filter and Postgres falls back to scanning far
    more rows than it should. It fails invisibly -- correct answers, quietly slower -- until
    the table is large enough that fixing it means rebuilding indexes on live data.

    Constraint-backed indexes are exempt and named here rather than skipped silently: a
    primary key on a global identifier, a uuid or a sequence, and the `UNIQUE (id, tenant_id)` a
    child table's foreign key must reference are each about uniqueness of a surrogate key, not
    about serving a scan. A table that no policy scopes, such as `job_claims`, is read across
    every tenant, so its indexes serve that read instead.
    """
    for key, sql in statements(DEFAULT_SCHEMA):
        found = re.search(
            r"CREATE\s+(?:UNIQUE\s+)?INDEX[^(]*\bON\s+(\w+)\s*\(([^)]*)\)",
            sql,
            re.IGNORECASE,
        )
        if found is None or found.group(1) not in ddl.TENANT_TABLES:
            continue
        leading = found.group(2).split(",")[0].strip()
        assert leading == "tenant_id", (
            f"{key} indexes ({found.group(2)}) and leads with {leading!r}. Every index on a "
            f"tenant table leads with tenant_id, or the policy cannot use it."
        )


def test_the_committed_roles_sql_is_what_the_generator_emits() -> None:
    assert ROLES_SQL.exists(), f"{ROLES_SQL} is missing; run `make roles`"
    emitted = emit_roles_sql(DEFAULT_SCHEMA)
    assert ROLES_SQL.read_text() == emitted, (
        "deploy/roles.sql does not match app/store/roles.py. Run `make roles` and commit it."
    )
    assert 'ALTER ROLE app_app SET search_path = "app";' in emitted
    assert 'ALTER ROLE billing_app SET search_path = "billing";' in emit_roles_sql("billing")


def test_the_role_names_derive_from_the_schema() -> None:
    """Roles are cluster-wide. Two projects that hard-coded the same pair would collide the
    moment they shared a cluster, and the second to migrate would inherit the first's grants."""
    assert owner_role("billing") == "billing_owner"
    assert app_role("billing") == "billing_app"
    assert owner_role("app") != owner_role("other")


def test_a_schema_name_too_long_to_derive_a_role_from_is_refused() -> None:
    """Postgres truncates an identifier over 63 bytes rather than refusing it, so two long
    schema names could silently share one role."""
    with pytest.raises(InvalidSchemaName):
        resolve_schema("s" * 57)


EXEMPT_FROM_ISOLATION = frozenset({"applied_once", "job_claims"})
"""Tables that no policy scopes, named one at a time.

The ledger holds no tenant data: a schema version belongs to the deployment rather than to
anybody, and a policy on it would hide it from the role whose only job is to read it.
`job_claims` holds what a worker reads to claim the next job of any tenant, so it cannot be
scoped to one tenant before the claim. It holds no input and no outcome, which
`test_the_claims_hold_only_what_a_claim_reads` asserts. `docs/adr/template/0027`. Adding a name
here is how you say "every tenant may read this" -- out loud, in a diff, rather than by omission.
"""

CLAIM_COLUMNS = frozenset(
    {
        "id",
        "tenant_id",
        "kind",
        "state",
        "token",
        "lease_ends",
        "attempts",
        "ready_at",
        "key_digest",
    }
)
"""What a claim, a sweep and an ask `once_per` a key read, and nothing a tenant asked or a job
answered. `key_digest` is a SHA-256 digest, never the key."""


def test_the_claims_hold_only_what_a_claim_reads() -> None:
    create = next(
        sql
        for _, sql in statements(DEFAULT_SCHEMA)
        if "CREATE TABLE IF NOT EXISTS job_claims" in sql
    )
    body = create[create.index("(") + 1 : create.rindex(")")]
    columns = {
        line.split()[0]
        for line in body.splitlines()
        if line.startswith("  ")
        and not line.startswith(("  CONSTRAINT", "  UNIQUE", "  )", "    "))
    }
    added = [
        key
        for key, sql in statements(DEFAULT_SCHEMA)
        for column in re.findall(
            r"ALTER TABLE job_claims ADD\s+(?:COLUMN\s+)?"
            r"(?:IF NOT EXISTS\s+)?(?!CONSTRAINT\b)(\w+)",
            sql,
        )
        if column not in CLAIM_COLUMNS
    ]
    assert columns == CLAIM_COLUMNS, (
        f"job_claims holds {sorted(columns - CLAIM_COLUMNS)} beside what a claim reads. Every "
        f"tenant can read it. Put what a tenant asked or a job answered in jobs."
    )
    assert not added, f"{added} adds a column to job_claims, which every tenant can read"


def created_tables() -> set[str]:
    return {
        name
        for _, sql in statements(DEFAULT_SCHEMA)
        for name in re.findall(r"CREATE TABLE IF NOT EXISTS (\w+)", sql)
    }


def test_every_table_is_isolated_or_explicitly_exempt() -> None:
    """The rule that keeps going multi-tenant later from costing anything.

    `TENANT_TABLES` drives both the policy and the `FORCE`, so a table added to `SCHEMA` and
    not to that tuple gets neither -- no error, no failing test, just a table every tenant can
    read. It is the exact failure this design exists to prevent, arriving through the one door
    the design left open, and it would be found by an audit rather than by a build.
    """
    unaccounted = created_tables() - set(ddl.TENANT_TABLES) - EXEMPT_FROM_ISOLATION
    assert not unaccounted, (
        f"{sorted(unaccounted)} is created by SCHEMA but is in neither TENANT_TABLES nor "
        f"EXEMPT_FROM_ISOLATION, so it carries no policy and is readable across every "
        f"tenant. Add it to one or the other."
    )


def test_every_isolated_table_actually_exists() -> None:
    """The mirror. A name in `TENANT_TABLES` with no table behind it emits a policy for
    something that is not there, and fails on a real server rather than here."""
    missing = set(ddl.TENANT_TABLES) - created_tables()
    assert not missing, f"{sorted(missing)} is in TENANT_TABLES and created by nothing"


def test_every_tenant_table_carries_the_column_and_the_constraint() -> None:
    """A table can be in `TENANT_TABLES` and still be wrong.

    Without the column the policy fails at migration time, which is loud and fine. The `CHECK`
    is the quiet one: without it a row can carry an empty tenant, and an empty tenant is what
    every connection that never set one compares against -- a cross-tenant read produced by a
    data bug, which no policy prevents.
    """
    for table in ddl.TENANT_TABLES:
        create = next(
            (
                s
                for _, s in statements(DEFAULT_SCHEMA)
                if f"CREATE TABLE IF NOT EXISTS {table}" in s
            ),
            None,
        )
        assert create is not None, table
        assert "tenant_id" in create, f"{table} is in TENANT_TABLES and has no tenant_id column"
        assert "tenant_id <> ''" in create, (
            f"{table} may store an empty tenant_id, which every connection that set no tenant "
            f"can read. Add CHECK (tenant_id <> '')."
        )
