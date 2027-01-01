# 0048. A test gives no deadline to work that must succeed

Date: 2026-12-29

## Status

Accepted.

## Context

[0046](0046-a-test-ends-a-bound-and-never-shortens-it.md) keeps each bound of the app at its
shipped length. It left one bound that a test builds for itself: a guard against a hang around a
whole step, and a deadline that code computes from a clock.

Such a deadline is also a bound on work that must succeed. Its length is a guess about one
machine. One project that this template made gave a whole autonomous build 15 s. The build took
6 s to 11 s on a laptop with other work, and more than 15 s with more. The test then said that
the task was hung, while each run of the task still moved. A longer guess moves the edge and
does not remove it.

## Decision

It holds for the backend tests, the component tests and the browser specs.

- **A wait of a test ends on what it waits for:** an event, a process that exits, a store that
  answers, an element that the page draws. It has no deadline.
- **One hang guard covers each test.** In the backend it is `timeout` in
  `backend/pyproject.toml`. In the frontend it is `HANG_GUARD_MS` in `frontend/hang-guard.ts`,
  which is also the value of each wait that a runner bounds by itself: the patience of Testing
  Library, `expect.poll`, `eventually` and each Playwright assertion. A run can set another with
  `--timeout` or `--testTimeout`.
- **A test bounds no measured time.** A verdict that gets worse as time passes is a deadline that
  the test judges after the work: an elapsed time under a length, or a remaining time over one. A
  test of a wait that something else must end asserts that the wait did not run out by itself,
  with `tests.bounds.Bounds.ran_out_by_itself`.
- **A wait that only a test calls gives no deadline, under `app/` too.** `MemoryDatabase.drained`
  waits until its jobs end, and the hang guard covers it.
  `backend/tests/waits/test_each_wait_for_every_task_has_a_bound.py` names it as the one wait for
  every task with no bound, and refuses a use of it under `app/`.
- **A command sleeps no length before its next step.** The sleep gives other work that long to
  happen, and a loaded machine has not done it when the sleep ends. The step waits for a file that
  the other work writes: `while [ ! -f go ]; do sleep 0.02; done`.
- **A deadline that is meant to run out stands inside `pytest.raises(TimeoutError)`.** Load cannot
  fail it.
- **Every other backend deadline is named with its reason,** in `TEMPLATE_DEADLINES` or in the
  project's `backend/devtools/deadlines.py`.
- **A script is part of its test.** The Python or the shell that a test runs in a child process
  holds no deadline either.
- **Two checks refuse the rest.** `backend/tests/test_deadlines.py` refuses a deadline that is not
  named, a name that gives no deadline, and a bound on a measured time, one that a helper of the
  module measured included. `pnpm run seams` refuses a
  wait or a test with a bound of its own, and a bound on a time that a spec or a test reads. No
  list names an exception to a bound on a measured time, or to a frontend bound.

## Considered options

- **A longer deadline, or a retry.** The test still races the machine, only less often.
- **One shared constant for each guard.** It is still a second guard below the one of the runner,
  and each new wait can pick another number.
- **A short patience for each assertion, so that a test that is wrong fails soon.** The patience
  also covers the work of a test that is right. A run that wants to fail soon sets
  `--testTimeout`.

## Consequences

- A test that hangs, and an assertion that is wrong, fail only at the hang guard. That is later
  than a guard of a few seconds. Set `--timeout` or `--testTimeout` while you write a test.
- A backend test that hangs names no step, so read the stacks that pytest dumps. A browser spec
  names the assertion that still waits.
- The checks read source. They do not find a deadline that a test hands to a helper in a
  variable, a bound on a duration that the product reports, or a bound of the product that a test
  runs under. [0046](0046-a-test-ends-a-bound-and-never-shortens-it.md) holds the last of these at
  the shipped length or longer.
