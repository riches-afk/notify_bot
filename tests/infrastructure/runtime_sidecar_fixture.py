import asyncio
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase

from relay_engine.contracts.observability import RuntimePublisher
from relay_engine.domain.runtime_status import RuntimeSnapshot, TelemetrySample
from relay_engine.infrastructure.runtime_identity import database_identity

OWNER_SCRIPT = '''
import asyncio, sys
from pathlib import Path
from relay_engine.domain.runtime_status import RuntimeStateError
from relay_engine.infrastructure.runtime_sidecar import open_runtime_owner
async def main() -> None:
    try:
        async with open_runtime_owner(Path(sys.argv[1])):
            print('owned', flush=True)
            if sys.argv[2] == 'hold':
                await asyncio.to_thread(sys.stdin.buffer.read, 1)
    except RuntimeStateError as error:
        print(error.category, flush=True)
asyncio.run(main())
'''


async def turn() -> None:
    loop = asyncio.get_running_loop()
    settled = loop.create_future()
    loop.call_soon(settled.set_result, None)
    await settled


def fd_count() -> int:
    return len(tuple(Path('/proc/self/fd').iterdir()))


class RuntimeSidecarFixture(IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.temporary = TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.database = self.root / 'relay.db'
        self.directory = self.root / '.relay.db.runtime'
        self.snapshot_file = self.directory / 'snapshot.json'
        self.lock_file = self.directory / 'owner.lock'

    async def sample(self, publisher: RuntimePublisher) -> RuntimeSnapshot:
        return RuntimeSnapshot(
            1, publisher.run_id, publisher.identity, await database_identity(self.database),
            'a' * 64, 'running', 100, time.clock_gettime_ns(time.CLOCK_BOOTTIME),
            TelemetrySample(100, (), ()),
        )
