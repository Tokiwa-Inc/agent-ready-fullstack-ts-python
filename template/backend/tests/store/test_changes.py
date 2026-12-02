"""What an entry changes, as an older build that knows the table sees it."""

import pytest

from app.store import ddl
from app.store.changes import DeclaredChangesRefused, changed_tables, entry_changes
from app.store.migrate import changes

CREATED = frozenset({"tasks", "notes"})
"""The tables the entries of each test create."""


@pytest.mark.parametrize(
    "sql",
    [
        "CREATE TABLE IF NOT EXISTS notes (id uuid PRIMARY KEY, tenant_id text NOT NULL)",
        "CREATE INDEX IF NOT EXISTS tasks_done_idx ON tasks (tenant_id, done)",
        "ALTER TABLE tasks ADD COLUMN IF NOT EXISTS note text",
        "ALTER TABLE tasks ADD COLUMN IF NOT EXISTS price numeric(10, 2)",
        "ALTER TABLE tasks ADD COLUMN IF NOT EXISTS rank integer NOT NULL DEFAULT 0",
        'ALTER TABLE "tasks" ADD COLUMN "seen_at" timestamptz DEFAULT now()',
        "ALTER TABLE tasks ADD COLUMN IF NOT EXISTS state text NOT NULL DEFAULT 'a, b; c'",
        "ALTER TABLE tasks ADD COLUMN IF NOT EXISTS tags text[] NOT NULL DEFAULT '{}'::text[]",
    ],
)
def test_an_entry_that_only_adds_changes_no_table(sql: str) -> None:
    assert changed_tables(sql, CREATED) == frozenset()


@pytest.mark.parametrize(
    "sql",
    [
        "ALTER TABLE tasks ADD COLUMN IF NOT EXISTS rank integer NOT NULL",
        "ALTER TABLE tasks ADD COLUMN IF NOT EXISTS rank integer NOT NULL DEFAULT NULL",
        "ALTER TABLE tasks ADD COLUMN IF NOT EXISTS rank positive_integer",
        "ALTER TABLE tasks ADD COLUMN IF NOT EXISTS rank integer NOT NULL DEFAULT (NULL)",
        "ALTER TABLE tasks ADD COLUMN c int DEFAULT 1 / (current_user <> 'app_app')::int",
        "ALTER TABLE tasks ADD COLUMN c text DEFAULT '(', DROP COLUMN title, "
        "ADD COLUMN z text DEFAULT ')'",
        "ALTER TABLE tasks ADD COLUMN c text DEFAULT 'x;ALTER TABLE notes ADD COLUMN z text "
        "DEFAULT ', DROP COLUMN title",
        "CREATE TABLE notes (id uuid PRIMARY KEY, task uuid REFERENCES tasks (id))",
        "ALTER TABLE notes ADD CONSTRAINT notes_task FOREIGN KEY (task) REFERENCES tasks (id)",
        "CREATE INDEX IF NOT EXISTS tasks_ready_idx ON tasks (tenant_id) WHERE done = false",
        "ALTER TABLE tasks ADD COLUMN IF NOT EXISTS rank integer CHECK (rank > 0)",
        "ALTER TABLE tasks ADD COLUMN IF NOT EXISTS owner uuid REFERENCES notes (id)",
        "ALTER TABLE tasks ADD COLUMN IF NOT EXISTS note text, DROP COLUMN title",
        "ALTER TABLE tasks ALTER COLUMN title DROP NOT NULL",
        "ALTER TABLE tasks ALTER COLUMN done DROP DEFAULT",
        "ALTER TABLE tasks ADD CONSTRAINT tasks_title CHECK (title <> '') NOT VALID",
        "ALTER TABLE tasks ENABLE ROW LEVEL SECURITY, FORCE ROW LEVEL SECURITY",
        "CREATE UNIQUE INDEX IF NOT EXISTS tasks_title_idx ON tasks (tenant_id, title)",
        "CREATE INDEX IF NOT EXISTS tasks_lower_idx ON tasks (lower(title))",
        "CREATE POLICY tasks_tenant_isolation ON tasks FOR ALL USING (true)",
        "CREATE TRIGGER tasks_audit_insert AFTER INSERT ON tasks "
        "REFERENCING NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION audit_row_change()",
        "REVOKE UPDATE, DELETE ON tasks FROM app_app",
    ],
)
def test_an_entry_that_changes_a_table_an_older_build_writes_names_it(sql: str) -> None:
    """An older build that knows `tasks` writes to it, and each of these can refuse one of those
    writes, or change a row that the older build reads. A foreign key refuses the delete of a
    row that a row of the newer table references."""
    changed = changed_tables(sql, CREATED)

    assert changed is not None
    assert "tasks" in changed


@pytest.mark.parametrize(
    "sql",
    [
        "ALTER TABLE fab_projects ADD CONSTRAINT one CHECK (true)",
        "CREATE OR REPLACE FUNCTION audit_row_change() RETURNS trigger AS $f$ BEGIN END $f$",
        "CREATE TABLE IF NOT EXISTS archive (id uuid) INHERITS (tasks)",
        "CREATE TABLE IF NOT EXISTS archive PARTITION OF tasks FOR VALUES IN ('a')",
        "ALTER TABLE notes INHERIT tasks",
        "CREATE TABLE IF NOT EXISTS notes (id int, task int REFERENCES app.tasks (id))",
        "ALTER TABLE tasks ADD COLUMN c text DEFAULT E'a\\'' , DROP COLUMN title, d E'\\''",
        "ALTER TABLE tasks ADD COLUMN c text DEFAULT $q$x$q$",
        "ALTER TABLE notes ATTACH PARTITION tasks FOR VALUES IN ('a')",
        "CREATE TABLE IF NOT EXISTS notes (\n  -- a reason\n  id uuid\n)",
        "UPDATE tasks SET done = true",
        "DO $app$\nBEGIN\n  UPDATE tasks SET done = true;\nEND\n$app$",
        "DO $app$\nBEGIN\n  IF (SELECT count(*) FROM tasks) > 0 THEN\n"
        "    ALTER TABLE notes ADD COLUMN IF NOT EXISTS seen boolean;\n  END IF;\nEND\n$app$",
        "DO $app$\nBEGIN\n  IF NOT EXISTS (SELECT 1 FROM pg_class WHERE refresh_counts()) THEN\n"
        "    ALTER TABLE notes ADD COLUMN IF NOT EXISTS seen boolean;\n  END IF;\nEND\n$app$",
    ],
)
def test_an_entry_the_reader_cannot_read_may_change_every_table(sql: str) -> None:
    """A table that no entry creates may be one that an older build creates by other means, and a
    qualified name may name one. A table that inherits or attaches another changes the rows that
    the other one reads. A guard that calls a function can change any table. A backslash or a
    dollar quote can end a literal where this module does not see it end."""
    assert changed_tables(sql, CREATED) is None


def test_a_guarded_block_is_read_as_though_each_guard_passes() -> None:
    """The shape of an entry that a kernel generates: a new table, then what makes it a tenant
    table. An older build that knows `notes` refuses it, and one that does not serves."""
    sql = (
        "DO $kernel$ BEGIN IF to_regclass(quote_ident('notes')) IS NULL THEN "
        'CREATE TABLE "notes" ("id" uuid NOT NULL, "tenant_id" text NOT NULL); '
        'ALTER TABLE "notes" ADD CONSTRAINT "notes_pkey" PRIMARY KEY (id); '
        'ALTER TABLE "notes" ENABLE ROW LEVEL SECURITY; '
        'CREATE POLICY "notes_tenant_isolation" ON "notes" FOR ALL USING (true); '
        "END IF; END $kernel$"
    )

    assert changed_tables(sql, CREATED) == frozenset({"notes"})


def test_each_entry_the_template_ships_is_read() -> None:
    """Only the entries that create the schema and the audit function, and the `CREATE` that
    carries comments, may change every table. Each other entry names what it changes, so a
    project's entry in the same shape does too."""
    unread = sorted(key for key, tables in changes().items() if tables is None)

    assert unread == [ddl.SCHEMA_ENTRY_KEY, "0010_tasks", ddl.AUDIT_FUNCTION_ENTRY_KEY]


A_FUNCTION = ("0060_count_notes", "CREATE OR REPLACE FUNCTION count_notes() RETURNS bigint")
A_TABLE = ("0050_notes", "CREATE TABLE IF NOT EXISTS notes (id uuid)")


def test_a_declaration_gives_what_an_unread_entry_changes() -> None:
    assert entry_changes([A_TABLE, A_FUNCTION], {A_FUNCTION[0]: frozenset({"notes"})}) == {
        A_TABLE[0]: frozenset(),
        A_FUNCTION[0]: frozenset({"notes"}),
    }


@pytest.mark.parametrize(
    ("declared", "refusal"),
    [
        ({A_TABLE[0]: frozenset()}, "0050_notes is read as changing"),
        ({"0070_gone": frozenset()}, "0070_gone is not an entry"),
        ({A_FUNCTION[0]: frozenset({"fab_projects"})}, r"declares \['fab_projects'\]"),
    ],
)
def test_a_declaration_the_reader_does_not_need_is_refused(
    declared: dict[str, frozenset[str]], refusal: str
) -> None:
    """The reader decides for every entry it reads. A declaration only fills the gap, and only
    with tables that an older build can know from its own entries."""
    with pytest.raises(DeclaredChangesRefused, match=refusal):
        entry_changes([A_TABLE, A_FUNCTION], declared)
