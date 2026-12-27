# 0047. A test judges the work of a step, and not its time

Date: 2026-12-27

## Status

Accepted.

## Context

A step on an event loop holds every other request, so the tests fail a step that does too much.
They measured its CPU time, scaled it by one timing of a fixed workload, and failed it past
1.0 s on a reference core.

CPU time is not a property of the code. The ratio between the fixed workload and a real step
changes with the type of core, with its placement and with contention. On one laptop the same step
read 1.12 s on a fast core and 2.86 s in background QoS, both after that scaling. A step near the
limit passed or failed by chance. This was the largest class of flaky test in one project that
this template made.

A wider limit moves the edge. It does not remove it.

## Decision

- **The verdict is a count.** A step that runs more than `HELD_WORK` calls and loop turns fails.
  `sys.monitoring` reports each start and resume of a Python function, in any module, and each
  jump back. A jump back counts only in a module that is not of the standard library or of an
  installed package. The speed of the machine and its load add nothing to the count. A garbage
  collection adds nothing, and the loop of `hold_the_event_loop` adds nothing.
- **The count follows what ran.** What the process built before a step, such as a cache or a lazy
  import, changes it. In one project of about 23,000 tests, a test that ran alone counted up to
  twice what it counted in the full run.
- **The bound is 3,000,000.** In that project, the largest step that no test holds on purpose
  counted 1,470,000, alone or in the full run. A new project is below a tenth of the bound.
- **CPU time is data.** The end of each run names the steps that used the most CPU.
- **CPU time fails only a gross hold, past `HELD_SECONDS`, 5 s.** Load does not reach it from a
  step that passes. In full runs of that project at loads up to 56, no step that no test holds on
  purpose used more than 0.62 s. The worst placement measured made one step 2.6 times slower. Both
  together are a third of the bound.
- **A test reads no clock to decide a verdict.** `tests/test_clock_reads.py` and
  `frontend/devtools/seams.mjs` refuse a new read of a clock unless a list names it with its
  reason.

## What the gate no longer catches

- A step that uses between 1 s and 5 s of CPU in code that the count does not see. That is one
  long call into C, such as a parse, a validation, a sort, a hash or a compression. It is also a
  loop of a library or of the standard library that calls no Python function.
- A step under 3,000,000 whose calls are each expensive.
- A step that was slow only because of the machine.

The bounds on answer bytes ([0028](0028-every-finite-response-has-a-byte-bound.md)) and on read
rows ([0026](0026-every-store-read-is-a-page.md)) hold the size of what reaches those calls in a
request. Nothing bounds the input of a C call elsewhere. In a deployment, `app/loop_watch.py`
reports a held loop.

## Considered options

- **A wider CPU limit.** It flakes less often and still flakes.
- **A count of calls alone.** A loop that calls nothing then adds nothing.
- **A count of the loop turns of libraries too.** It costs more in each test, and the loops of a
  library are not the project's to change.
- **A count of bytecode instructions.** It costs far more in each test, for the same verdict.
- **Run the step again, and take the least time.** A test cannot run a step again: it has effects.

## Consequences

- Each call of the whole test run now runs a callback, and so does each loop turn of the project.
  On a heavy part of one project's run, the tests used about a fifth more CPU.
- A test that reads the stack of a running thread runs inside `uncounted`, because a callback that
  counts would head that stack.
- The clock check names the tests that still bound a wait on the wall clock from above. A loaded
  machine can fail them. This decision does not change them.
- A project that used the old limit as a time budget states a count instead.
- `sys.monitoring` tool id 3 belongs to the tests. A second tool that takes it fails at once.
