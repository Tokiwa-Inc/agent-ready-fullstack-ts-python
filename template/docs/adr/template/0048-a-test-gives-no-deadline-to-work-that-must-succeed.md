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

- **A wait of a test ends on what it waits for:** an event, a process that exits, a store that
  answers. It has no deadline.
- **One hang guard covers each test.** `timeout` in `backend/pyproject.toml` is that guard. A run
  can set another with `--timeout`. It dumps the stacks of the test that hangs.
- **A deadline that is meant to run out stands inside `pytest.raises(TimeoutError)`.** Load cannot
  fail it.
- **Every other deadline is named with its reason,** in `TEMPLATE_DEADLINES` or in the project's
  `backend/devtools/deadlines.py`. `backend/tests/test_deadlines.py` refuses one that is not named,
  and a name that gives no deadline.

## Considered options

- **A longer deadline, or a retry.** The test still races the machine, only less often.
- **One shared constant for each guard.** It is still a second guard below the one of pytest, and
  each new wait can pick another number.

## Consequences

- A test that hangs fails only at `timeout`, later than a guard of a few seconds did. Its message
  names no step, so read the stacks that pytest dumps.
- The check reads source. It does not find a deadline that a test hands to a helper in a variable,
  or an assertion that bounds elapsed time from above.
