# 0031. A stored failure reaches a person as a declared cause, never as a message

Date: 2026-11-11

## Status

Accepted.

## Context

The template guards each failure that a request raises.
[0006](0006-a-refusal-is-a-class-declared-once.md) makes each refusal a class with a declared
sentence. An unhandled failure answers `SOMETHING_WENT_WRONG` from `app/refusal.py`. Each guard
sits on a raise.

A failure that work stores is data. A route reads it from a row and answers `200`, so nothing
raises and no guard sees it. The template's own `Job.failure` was a free `str`. A project followed
that example. Its screen showed a person an engine's own words: the class of the error, the name of
a step, the id of a run, and a count.

An error's message is written for the person who reads the code. It names the parts of the system.
It can name another tenant's data. It changes whenever the engine changes.

A declared sentence can fail a person too. A project's screen showed "No database connection is
free. Ask again after the seconds in Retry-After" and nothing else. That was the description of
`NoConnectionFree`, written for an HTTP client. The template's own `TaskList` drew
`error.message`, and the project copied it to each screen.

## Decision

- **A failure that a response carries is a `Failure`.** It holds `cause`, a name from an enum, and
  `said`, the sentence that the cause declares. `said` is computed from `cause`, so no caller can
  put other text in it. The backend owns the words, as for a refusal. The frontend draws `said`
  and picks a mark by `cause`.
- **Each cause is a class.** It subclasses `Failing` from `app/failing.py`, and declares `cause`
  and `said`. Work raises it where it fails. A port to another system raises one for each failure
  of that system that a person must read. The project's causes are in `app/failures.py`, as
  [0015](0015-the-template-owns-the-mechanism-and-the-project-owns-its-list.md) says. The
  template declares its own: `internal`, for any error that declares no cause, and the causes of
  the job mechanism, such as `attempts_spent`.
- **`Failing` refuses a declaration it cannot read.** A subclass outside `app/failing.py` and
  `app/failures.py`, a cause that is not snake_case, a cause declared twice, and an empty sentence
  each raise `UndeclarableFailure` at import.
- **A row stores the cause, and the log stores the error.** The job boundary stores
  `cause_of(error)`. The line `job failed` carries the error and its traceback. The line
  `job dead` names the cause and the class of the error.
- **A cause that no class declares fails validation, except in a read from storage.** A read
  from storage keeps a cause that `CAUSE` spells as `Unknown`, which says `Internal`'s sentence,
  as [0036](0036-a-build-keeps-a-stored-value-it-does-not-know-and-leaves-it-alone.md) says.
- **A declared cause stays declared.** `make shapes-check` refuses a merge that removes a cause
  that main declares. To retire a cause, stop raising it, and rewrite its rows in an entry of
  `ddl.py`. Each tenant table is under `FORCE ROW LEVEL SECURITY`, and the release step runs as
  the table's owner, so the entry sets each tenant in turn, or it changes no row. Keep its class.
- **A sentence says what happened in plain words.** It names no part of the system, no count and no
  instruction. The screen offers the action.
- **A refusal's sentence is written for a person too.** The `description` of each `ApiError`,
  and the `detail` that a raise passes, follow the rule above, with one exception: a refusal may
  name a count that a person acts on, such as the longest title.
  `test_every_sentence_a_person_reads_is_written_in_words` in
  `tests/errors/test_errors.py` reads each refusal of `app/`, each sentence of a bound of
  admission, the sentence of an unhandled failure and each cause. It fails on a word spelled as
  code: a name, a path, a call, an attribute or a header. It cannot read a `detail` that a raise
  builds, the message of `Unauthenticated`, or an instruction, so review each of them.
- **A request that the contract refuses before a route runs gets no sentence.** FastAPI answers
  such a `422` with a list of findings, so `Failed` draws its own words. The client sent a request
  that the contract does not allow, so the fix is in the client, and not in a sentence. A refusal
  that a person acts on is declared in `app/errors.py` and raised by the route.
- **A screen draws a request's error with `Failed`.** `src/components/primitives/failed.tsx` draws the
  sentence that the server declared. `request` keeps it as `said` on the `ApiError`, and a `Held`
  carries the `said` of the refusal that started the hold. An error with no sentence from the
  server gets the words of `Failed`: one sentence for `Unreached`, and one for any other error.
  `Failed` offers "Try again" when the screen gives it an action. A screen gives one for a read.
  A write gives none: the control that sent it is its action, and a person decides to send it
  again.
  `pnpm conformance` refuses the `message` of an error, a failure or a reason in a `.tsx` file,
  as `error-message-on-a-screen`.
- **A response field named for a failure is a `Failure`.** `error`, `failure`, their plurals, and a
  name that ends in `_` and one of them are reserved. `tests/failures/test_failure_fields.py`
  reads the contract that the app serves. In each schema that a `2xx` response reaches, it fails
  on such a field unless the field holds a `Failure`: alone, nullable, or in an array. Request
  bodies are out of scope: a client names its own failures, as `ClientEvent` does.
- **A project moves to this rule one field at a time.** `STILL_FREE_TEXT` in `app/failures.py`
  names each `Schema.property` that is free text today. The test passes each one listed. It fails
  on one not listed, and on one listed that no longer holds free text. `backend/.list-debt.json`
  holds what the list named when the project recorded it, so the list only shrinks.
- **A refusal never says an error it caught.** `tests/errors/test_errors.py` fails on a refusal
  built inside `except ... as name` from an argument that reads `name`.
  `STILL_SAYS_A_CAUGHT_ERROR` in `app/failures.py` counts such refusals in each module today. The
  test fails on a module over its count, and on a count above what the module builds. The list
  debt holds each count to what it was when the project recorded it, so the count only falls.
- **A job row that an earlier release wrote reads as a cause.** A release before 0.76.0 stored the
  class of the error in `jobs.failure`. `stored_failure` in `app/store/jobs.py` reads a class name as
  `attempts_spent` for `AttemptsSpent`, and as `internal` for any other. A rolling deploy runs a
  worker of the earlier release beside the new one, and a rollback returns to it. Either can end a
  job after the new release starts, so the translation stays. A class name is spelled in
  CapWords, and a cause in snake_case, so the two never meet.

## Considered options

- **The frontend maps a cause to its words.** Two halves then own the words of one failure, and
  the mocks and the backend can disagree. A refusal already puts its words in the backend.
- **A closed type alone, with no check on names.** A field that never uses `Failure` passes. The
  incident had nine such fields.
- **A check on names alone.** A `Failure` built from an error's message passes it. The closed type
  is what keeps the message out.
- **A frontend component that draws only a `Failure`.** The generated type has no field but
  `cause` and `said`, so a component adds nothing to it. `Failed` draws an error that a request
  raises, which is where an error's message reached the screen.
- **`Failed` picks words by the kind of refusal: busy, refused, not found or internal.** The
  frontend then owns the words of a refusal that the backend declares, as the first option says.
  `Failed` owns words only for an error that no sentence of the server covers.
- **A rule on each `state` enum that holds `failed` or `dead`.** It finds a failure under another
  name, such as `reason`. It also refuses a state that has no cause to show. The check on names
  and the closed type are enough for now.
- **An operator reads the engine's words in a response.** An operator reads them in the log, and
  in the engine's own tools.
- **An entry of `ddl.py` rewrites the old rows once.** A worker of the earlier release writes a
  class name after the rewrite, during a rolling deploy or after a rollback. Each read of that job
  then raises. A rewrite in a second release, after a reader that takes both, needs two releases
  to reach what the reader alone does.
