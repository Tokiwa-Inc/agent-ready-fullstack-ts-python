"""The connection class of the pool, and of each connection outside it. `app.store.pg` imports this
where it opens a connection, so that a start which opens none does not load asyncpg."""

from types import TracebackType
from typing import final, override

import asyncpg
from anyio import CancelScope
from asyncpg.transaction import Transaction


@final
class _FinishingTransaction(Transaction):
    __slots__ = ()

    @override
    async def __aexit__(
        self,
        extype: type[BaseException] | None,
        ex: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        with CancelScope(shield=True):
            await super().__aexit__(extype, ex, tb)


@final
class FinishingConnection(asyncpg.Connection):
    """A connection whose transaction or savepoint block commits or rolls back before a cancel
    reaches the code that runs it. An anyio cancel scope cancels each later wait of its task, so
    without this it also cancels the ROLLBACK. The `command_timeout` of the connection bounds
    the wait."""

    __slots__ = ()

    @override
    def transaction(
        self, *, isolation: str | None = None, readonly: bool = False, deferrable: bool = False
    ) -> Transaction:
        self._check_open()
        return _FinishingTransaction(self, isolation, readonly, deferrable)
