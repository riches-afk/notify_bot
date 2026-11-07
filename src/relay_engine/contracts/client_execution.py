from collections.abc import Callable
from typing import Protocol

from relay_engine.domain.models import SendResult


class BlockingSendRunner(Protocol):
    """Run one blocking operation without exposing SDK objects across this port.

    Application owns the bounded executor, physical future and cancellation drain.
    Capacity remains held until the physical future ends even after cancellation.
    Dispatcher alone owns the logical deadline; this port accepts no timeout.
    """

    async def run(self, operation: Callable[[], SendResult]) -> SendResult: ...
