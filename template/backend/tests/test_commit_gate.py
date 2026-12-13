from tests.test_gate import (
    STATIC_CHECKS,
    prerequisites_of,
    reached_from,
    recipe_of,
)


def test_the_commit_gate_keeps_static_checks_and_selects_commit_tests() -> None:
    commit = reached_from("gate-commit")
    assert (
        STATIC_CHECKS | {"test-commit-frontend", "test-commit-backend", "test-contract"} <= commit
    )
    assert commit.isdisjoint({"test-fast", "build"})
    assert recipe_of("test-commit-backend") == [
        "cd backend && uv run --no-sync pytest -q --ignore=tests/started --ignore-glob='*/slow'"
    ]
    assert any("frontend test:commit" in line for line in recipe_of("test-commit-frontend"))


def test_the_full_suite_keeps_all_default_tests_contracts_and_build() -> None:
    assert {"gate", "test-fast", "test-contract", "build"} <= reached_from("suite")
    assert set(prerequisites_of("gate-commit")) - {"test-commit"} <= reached_from("suite")
    assert "cd backend && uv run pytest -q" in recipe_of("test-fast")
    assert "pnpm -C frontend test --maxWorkers=$(GATE_CPUS)" in recipe_of("test-fast")


def test_each_tool_that_spreads_over_cpus_takes_its_share_from_the_gate() -> None:
    for target in ("lint", "lint-check"):
        assert any(
            "devtools/lint.py" in line and "--cpus $(GATE_CPUS)" in line
            for line in recipe_of(target)
        )
    for target in ("test-fast", "test-commit-frontend"):
        assert any("--maxWorkers=$(GATE_CPUS)" in line for line in recipe_of(target))
