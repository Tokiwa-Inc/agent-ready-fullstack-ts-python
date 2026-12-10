# 0043. The release step runs each entry once

Date: 2026-12-10

## Status

Accepted.

## Context

When `apply` runs every entry on every release step, a database that is already current does not
change, because each entry is idempotent. The cost of a step still grows with the number of
entries and with the work that each entry repeats.

A backfill is work that repeats. Nothing else runs one exactly once on each database, so a
project generated from this template put its backfills in `ddl.py`. Its production database has
one vCPU. Each release step that changed the schema held that CPU at 100 % for one to two
minutes. One backfill took 22 s on a copy of a development database, with nothing new to apply.

Flyway, Liquibase, Alembic, Rails and Django run each migration once, and a table records it.
This template already has that table: `applied_once`. It also already refuses an edit to a
shipped entry: `test_no_shipped_entry_body_has_changed` compares each body with
`.schema-baseline.json`. So a key that the ledger holds names a body that cannot change.

## Decision

- **`apply` skips each key that the ledger holds, and runs the others in key order.** It reads
  the ledger once, after it takes the migration lock. A step that waited for another step skips
  what that step ran.
  `test_apply_runs_only_the_schema_entry_on_a_database_that_is_already_current` and
  `test_a_recorded_entry_never_runs_again` hold this.
- **The set of keys decides, not the highest key.** An entry keyed below a recorded one runs,
  because the ledger lacks it.
  `test_apply_runs_only_an_entry_keyed_below_the_ones_already_applied` holds this.
- **Some work runs on every step.** `0001_schema` creates the schema that holds the ledger, so it
  runs first, every time. `_ready_the_ledger` creates or repairs the ledger and sets `changes` to
  the empty array for each key ([0003](0003-the-application-never-applies-ddl.md)).
  `test_a_release_step_records_no_table_for_any_entry` holds this. `_withhold_writes` runs where
  the ledger holds no newer key.
- **Every entry stays idempotent.** `_apply_all` records a key after its entry runs. When the step
  stops between the two, the next step runs the entry again.
  `test_a_migration_waits_out_a_reader_that_ends_inside_the_bound` runs an entry again that way.
  `emit_sql` writes every entry into `deploy/schema.sql`, and the script runs each one every time.
- **A backfill is an entry.** `apply` runs it once on each database, before the new build serves.

## Considered options

- **Run every entry on every step.** The cost of each step grows with the schema and with each
  backfill, for no change. It also repairs an object that somebody dropped by hand. Nothing else
  in the template relies on that, and a repair that nobody reports also hides the drop.
- **Run again each entry whose hash changed**, as Flyway runs a repeatable migration. The baseline
  already refuses a changed body, so this never fires.
- **Skip only entries marked as data.** A mark is a declaration by hand, and nothing checks it. A
  schema entry that runs again costs the same as a backfill that runs again.
- **Guard each statement of `deploy/schema.sql` on the ledger.** A guard needs a `DO` block.
  `CREATE INDEX CONCURRENTLY` cannot run in one, and each body becomes a string. A tool that owns
  the DDL records the script as one migration of its own.

## Consequences

- A release step on a current database runs one entry, `0001_schema`, which checks the catalog.
- An object dropped by hand stays dropped. `check` reads the ledger only, and does not see it.
- A backfill fills the rows that exist when it runs. The older build serves through the rollout,
  and nothing fills a row that it writes after the backfill. Key the backfill one release after
  the build that writes the value, or fill the value in a trigger.
- A body edited past the baseline reaches no database that recorded its key.
