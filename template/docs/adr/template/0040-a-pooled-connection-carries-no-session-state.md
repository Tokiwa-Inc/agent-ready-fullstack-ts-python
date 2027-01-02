# 0040. A pooled connection carries no session state

Date: 2026-12-09

## Status

Accepted.

## Context

A database with few requests spends its CPU on the count of statements, not on the work they
do. Each block on a direct connection sends `BEGIN`, a `SET LOCAL` for the tenant and for each
acting setting, its query and `COMMIT`. Then asyncpg's reset sends four more statements as the
connection goes back: `pg_advisory_unlock_all()`, `CLOSE ALL`, `UNLISTEN *` and `RESET ALL`. The
loops of a worker run blocks when nobody uses the app, so most of what an idle database runs is
setup and reset.

The reset clears state that no unit of work of the template leaves. The schema and the timeouts
are startup parameters, and the tenant and who acts last one transaction. `LISTEN` and the
release step each have a connection of their own. A unit that leaves state anyway changes each
unit that takes the connection next, and the reset hides it.

The pool's metrics name the pool and not the code that holds the connection, so an operator
cannot tell which loop or route runs the blocks.

## Decision

- **A unit of work leaves no session state on its connection.** It leaves no session setting at a
  value other than the one `RESET` gives, and holds no `LISTEN`, no session advisory lock, no cursor
  `WITH HOLD`, no SQL prepared statement and no temporary table past its transaction. A unit that
  needs one of them opens a connection of its own, as `JobClaims.listen` and `app/migrate.py` do.
  asyncpg sets `jit` for the session when it reads the types of a database, and sets it back, which
  this rule allows.
- **The pool sends nothing as a connection goes back.** `Pool` gives asyncpg a `reset` that
  sends no statement, in both modes. asyncpg still rolls back a transaction left open, first, and
  reports it to the event loop's exception handler.
- **The tests of the store check each return.** `PostgresDatabase(check_each_return=True)` asks
  Postgres, as each connection goes back, for the state the first rule forbids, and raises
  `SessionStateKept`, which names it. Postgres shows a custom setting in `pg_settings` only once the
  server knows it, and never shows the role, so the check also reads the tenant, each acting setting
  and `current_user`. Each `PostgresDatabase` that a test in `tests/integration/` builds sets it,
  except the one that counts what a return sends.
  `test_a_unit_that_leaves_session_state_on_its_connection_fails` and
  `test_a_unit_that_leaves_another_role_on_its_connection_fails` hold the check to each state. A
  deployment never sets it.
- **A connection the pool cannot reset is ended, and the work done on it stands.** The check,
  and a statement of asyncpg, can fail on a session that Postgres ended or run past the bound of
  an answer. That failure is not state kept. The line `connection not reset` names it.
- **On a direct connection, one statement sets the tenant and who acts.** `local_settings_sql`
  in `app/store/conn.py` builds one `SELECT set_config(name, value, true), ...` with literal
  quoting. A block on a direct connection then sends `BEGIN`, that statement, its query and
  `COMMIT`. Behind a transaction pooler, `local_tenant_and_acting_sql` still sends a `SET LOCAL`
  for each setting, as [0039](0039-transaction-pooling-keeps-sessions-unpinned.md) says.
- **Each block names its holder.** `app.units.Holder.name` gives the route or the job of the
  unit of work. Outside a unit, it gives `loop <name>` for the loop that `app.loops.rounds`
  runs. Outside both, it gives `unnamed`. `db.client.connection.wait_time` and
  `db.client.connection.use_time` carry it as `app.connection.holder`.
- **Each query of a block carries a query comment.** The connection that a block yields is
  `app.store.query_comments.Commented`. It appends `/*application='<name>',route='<holder>'*/` in
  SQLCommenter's form to each query that code sends through it, with each value URL-encoded. A
  database's own tools, such as Cloud SQL Query Insights, then group their load by holder. A
  statement that the pool or the unit of work sends on the connection itself carries no comment:
  `BEGIN`, `COMMIT`, `ROLLBACK`, the statement that sets the scope, and the hold on a job's claim. A
  query that already ends in a comment is sent as it is.
- **A holder names a method outside `app.request_units.METHODS` as `_OTHER`**, as OpenTelemetry
  does, so a client cannot add a value to `app.connection.holder`. `app.units.holder_name` gives the
  holder of a block that runs where it is called.
- **Each process names itself to Postgres.** `app.store.conn.application_name` gives the schema and
  `web` or `worker`. Each direct connection sends it as the startup parameter
  `application_name`.

## Considered options

- **Keep asyncpg's reset.** It sends four statements on each return to clear state that no unit
  leaves, and it hides a unit that does leave state.
- **Check each return in a deployment.** It sends one statement on each return. The tests of the
  store run every unit against the check, for no statement in a deployment.
- **Raise when a connection goes back inside a transaction.** A unit that is cancelled during its
  rollback gives its connection back inside one, and a raise there replaces the cancellation.
- **One `set_config` statement behind a transaction pooler too.** AWS RDS Proxy pins a session
  that calls `set_config`. It does not pin a session that runs `SET LOCAL` in an explicit
  transaction.
- **Comment each query through asyncpg's private `Connection._execute`.** It reaches every query
  of every caller, and changes with each release of asyncpg. The OpenTelemetry instrumentation of
  asyncpg adds no comment of its own.
- **`SET LOCAL application_name` in each block, to name the loop to Postgres.** It is one more
  statement in each block. The metric names the holder for no statement.

## Consequences

- A project's unit that sets session state on a pooled connection fails its tests on Postgres
  with `SessionStateKept`. Move that work to a connection of its own, or make it last one
  transaction: `SET LOCAL`, `pg_advisory_xact_lock`.
- In a deployment, a connection that a unit leaves with session state keeps it, and the next unit
  that takes the connection inherits it. Only the tests stop this.
- The check does not see a project's own custom setting that a unit sets for the session.
  Review such a setting as session state.
- A process that `app.wiring.build` builds does not check its returns, so a test that runs the
  whole app on Postgres does not meet the check.
- A loop whose name grows, such as one with a slot number, adds one value of
  `app.connection.holder` for each name.
- asyncpg prepares each commented text once on each connection, so a statement that several
  holders run is prepared once for each of them. `pg_stat_statements` ignores the comment.
