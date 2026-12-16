"""The jobs contract, against a real Postgres, where a worker ends each job.

`finish` claims and runs each job as `app.worker` does, in this process, until no job is left
that has not ended. The memory half is `tests/store/test_jobs_contract.py`.
"""

from collections.abc import AsyncIterator

import pytest

from app import log
from app.failing import AttemptsSpent
from app.identity.shared import SENTINEL_TENANT
from app.models.failures import Failure
from app.store.jobs import Leases
from app.store.pg import PostgresDatabase
from app.store.pg_jobs import JobClaims
from app.worker import run
from tests.clock import elapse
from tests.conftest import Logged
from tests.integration.conftest import ONE_PROCESS, Provisioned
from tests.jobs_contract import Finish, JobsContract, contract_kinds
from tests.pages import every_task

QUICK = Leases(lease=5.0, renewal=1.0, retry=0.01)
"""A retry that waits a hundredth of a second, so a dead job is dead in a test's time."""

_LEFT = "SELECT count(*) FROM job_claims WHERE state <> 'ended'"


class TestThePostgresSubstrate(JobsContract):
    @pytest.fixture
    async def database(self, provisioned: Provisioned) -> AsyncIterator[PostgresDatabase]:
        postgres = PostgresDatabase(
            check_each_return=True,
            dsn=provisioned.app_dsn,
            schema=provisioned.schema,
            draws=ONE_PROCESS,
            kinds=contract_kinds,
        )
        await postgres.check()
        try:
            yield postgres
        finally:
            await postgres.close()

    @pytest.fixture
    def finish(self, database: PostgresDatabase) -> Finish:
        claims = JobClaims(database, QUICK)

        async def finished() -> None:
            while True:
                claim = await claims.claim(database.kinds)
                if claim is not None:
                    await run(claims, claim)
                    continue
                async with database.unscoped(readonly=True) as conn:
                    if await conn.fetchval(_LEFT) == 0:
                        return
                await elapse(QUICK.retry)

        return finished

    async def test_a_record_of_a_dead_job_that_raises_rolls_the_death_back(
        self, database: PostgresDatabase, finish: Finish, logged: Logged
    ) -> None:
        log.configure(None)
        jobs = database.jobs(SENTINEL_TENANT)
        asked = await jobs.ask("records its failure on a second try", {"key": "rolled back"})

        await finish()

        read = await jobs.read(asked.id)
        assert read is not None
        assert (read.state, read.failure) == ("dead", Failure(cause=AttemptsSpent.cause))
        titles = [task.title for task in await every_task(database.store(SENTINEL_TENANT))]
        assert "internal rolled back" not in titles
        assert titles.count("attempts_spent rolled back") == 1
        failed = [line for line in logged() if line["message"] == "job failed"]
        assert any("DeathRolledBack" in str(line["exception"]) for line in failed)
