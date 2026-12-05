#!/bin/sh
set -eu

BUDGET=72
MEMORY_BUDGET_BASE_MIB=1300
MEMORY_BUDGET_PER_CPU_MIB=420

cd "$(git rev-parse --show-toplevel)"

unset $(git rev-parse --local-env-vars)
unset DATABASE_URL CONTRACT_BASE_URL BACKEND_PORT FRONTEND_PORT

has_frontend=0
has_backend=0
if command -v pnpm >/dev/null 2>&1 && [ -d frontend/node_modules ]; then
    has_frontend=1
fi
if command -v uv >/dev/null 2>&1 && [ -d backend/.venv ]; then
    has_backend=1
fi

reuse_pass() {
    passed="$(git rev-parse --git-path gate-commit-passed)"
    before="$(sh devtools/worktree-tree.sh)"
    if [ -f "$passed" ] && [ "$(cat "$passed")" = "$before" ]; then
        echo "pre-commit: tree $before already passed the commit gate in this checkout; not running it again" >&2
        exit 0
    fi
}

if [ "$has_frontend" = 1 ] && [ "$has_backend" = 1 ]; then
    reuse_pass
fi

lock="/tmp/smoke-test-pre-commit-$(id -u).lock"
exec 9>>"$lock"
perl devtools/hold-the-gate.pl "$lock"

if [ "$has_frontend" = 1 ] && [ "$has_backend" = 1 ]; then
    reuse_pass
fi

GATE_CPUS="$(sh devtools/cpus.sh)"
export GATE_CPUS
memory_budget=$(( MEMORY_BUDGET_BASE_MIB + MEMORY_BUDGET_PER_CPU_MIB * GATE_CPUS ))
peak="$(git rev-parse --git-path gate-commit-peak)"

started=$(date +%s)

report_the_time() {
    elapsed=$(( $(date +%s) - started ))
    echo "" >&2
    echo "pre-commit: ${elapsed}s on the clock of a ${BUDGET}s budget" >&2
    if [ "$elapsed" -gt "$BUDGET" ]; then
        echo "  Over budget. Something takes longer. Find it before it becomes normal." >&2
        echo "  To find it, run \`time make <target>\` for each target on the Makefile's \`gate-commit:\` line." >&2
        echo "  BUDGET lives in devtools/gate.sh, sized for the smallest machine that commits." >&2
        echo "  Raise it only in a commit that says what takes longer and why." >&2
        return 1
    fi
    return 0
}

report_the_memory() {
    peak_mib="$(cat "$peak")"
    counted="$(cat "$peak.source")"
    echo "pre-commit: ${peak_mib} MiB at the peak of a ${memory_budget} MiB budget on ${GATE_CPUS} CPUs, counted by ${counted}" >&2
    if [ "$peak_mib" -gt "$memory_budget" ]; then
        echo "  Over the memory budget. Something holds more memory. Find it before a sandbox runs out." >&2
        if [ "$counted" = cgroup ]; then
            echo "  The peak is the anonymous memory that this machine's memory cgroup gained while the gate ran." >&2
        else
            echo "  The peak is the resident memory of every process the gate started, sampled together." >&2
        fi
        echo "  The budget is MEMORY_BUDGET_BASE_MIB plus MEMORY_BUDGET_PER_CPU_MIB for each CPU, in devtools/gate.sh." >&2
        echo "  Raise it only in a commit that says what holds more memory and why." >&2
        return 1
    fi
    return 0
}

if [ "$has_frontend" = 1 ] && [ "$has_backend" = 1 ]; then
    perl devtools/watch-memory.pl "$peak" make -s gate-commit 9>&- || exit 1
    if [ "$(sh devtools/worktree-tree.sh)" = "$before" ]; then
        echo "$before" >"$passed"
    fi
    over=0
    report_the_time || over=1
    report_the_memory || over=1
    exit "$over"
fi

failed=0

sh devtools/secrets.sh 9>&- || failed=1

if [ "$has_frontend" = 1 ]; then
    pnpm -C frontend lint:check 9>&- || failed=1
    make -s test-commit-frontend 9>&- || failed=1
fi

if [ "$has_backend" = 1 ]; then
    (cd backend && uv run --no-sync python devtools/lint.py --check --cpus "$GATE_CPUS") 9>&- || failed=1
    make -s test-commit-backend 9>&- || failed=1
fi

echo "" >&2
echo "pre-commit: PARTIAL RUN -- this commit was not checked by the whole gate." >&2
[ "$has_frontend" = 1 ] || echo "  frontend        SKIPPED (no pnpm, or run 'make install')" >&2
[ "$has_backend" = 1 ] || echo "  backend         SKIPPED (no uv, or run 'make install')" >&2
echo "  openapi-check   SKIPPED (needs both halves)" >&2
echo "  test-contract   SKIPPED (needs both halves)" >&2
echo "  full suite      NOT RUN (CI or the release caller runs make suite)" >&2
echo "  memory          NOT MEASURED (the budget is for the whole gate)" >&2
echo "Run 'make install', then 'make pre-commit', to check it properly." >&2

report_the_time || failed=1

exit "$failed"
