import asyncio

from relay_engine.infrastructure.matrix_logging import matrix_logging_scope
from relay_engine.infrastructure.matrix_state import MatrixState
from relay_engine.infrastructure.matrix_transport import GuardedMatrixClient


async def drain_matrix_task[Result](task: asyncio.Task[Result]) -> asyncio.CancelledError | None:
    collector = asyncio.gather(task, return_exceptions=True)
    cancellation = None
    while not collector.done():
        try:
            await asyncio.shield(collector)
        except asyncio.CancelledError as interrupted:
            if cancellation is None:
                cancellation = interrupted
    return cancellation


class MatrixResources:
    """Retain failed physical cleanup for aclose; never unlock beneath a live HTTP handle."""

    def __init__(self, state: MatrixState) -> None:
        self.state = state
        self.client: GuardedMatrixClient | None = None
        self.closed = False

    async def close(self) -> None:
        with matrix_logging_scope():
            primary = None
            if self.client is not None:
                http = asyncio.create_task(self.client.close())
                await drain_matrix_task(http)
                primary = http.exception()
                session = self.client.client_session
                if primary is not None and session is not None and not session.closed:
                    raise primary
            try:
                self.state.close()
                self.closed = True
            finally:
                if primary is not None:
                    raise primary
