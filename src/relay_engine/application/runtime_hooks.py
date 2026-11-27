from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import assert_never

from relay_engine.contracts.observability import RuntimePublisher
from relay_engine.domain.database_binding import DatabaseBinding
from relay_engine.domain.runtime_status import ProcessIdentity, RuntimeSnapshot


@dataclass(frozen=True, slots=True)
class ManagedRuntimeHooks:
    """Managed-only registration, pinned startup input and running observation."""

    expected_database: DatabaseBinding
    register: Callable[[], bool]
    verify_configuration: Callable[[], None]
    on_running: Callable[[RuntimeSnapshot], Awaitable[None]]


@dataclass(frozen=True, slots=True)
class ManagedPublisher:
    publisher: RuntimePublisher
    hooks: ManagedRuntimeHooks

    @property
    def identity(self) -> ProcessIdentity:
        return self.publisher.identity

    @property
    def run_id(self) -> str:
        return self.publisher.run_id

    async def publish(self, snapshot: RuntimeSnapshot) -> None:
        await self.publisher.publish(snapshot)
        match snapshot.phase:
            case 'running':
                await self.hooks.on_running(snapshot)
            case 'starting' | 'stopping' | 'failed' | 'stopped':
                return
            case unreachable:
                assert_never(unreachable)
