import asyncio
import os
import sys
from pathlib import Path

from relay_engine.domain.runtime_status import RuntimeStateError
from relay_engine.infrastructure.runtime_sidecar import open_runtime_owner
from tests.infrastructure.runtime_sidecar_fixture import OWNER_SCRIPT, RuntimeSidecarFixture


class RuntimeSidecarProcessTests(RuntimeSidecarFixture):
    async def child(self, mode: str) -> asyncio.subprocess.Process:
        source = await asyncio.to_thread(lambda: str(Path('src').absolute()))
        return await asyncio.create_subprocess_exec(
            sys.executable, '-c', OWNER_SCRIPT, str(self.database), mode,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=os.environ | {'PYTHONPATH': source},
        )

    async def test_rejects_other_process_when_stable_lock_is_owned(self) -> None:
        """Given a held lock; When a fresh interpreter attempts ownership; Then deny admission."""
        async with open_runtime_owner(self.database):
            inode = self.lock_file.stat().st_ino
            child = await self.child('try')
            try:
                out, err = await asyncio.wait_for(child.communicate(), 5)

                self.assertEqual((child.returncode, out, err), (0, b'ownership\n', b''))
            finally:
                if child.returncode is None:
                    child.kill()
                await child.wait()
        async with open_runtime_owner(self.database):
            self.assertEqual(self.lock_file.stat().st_ino, inode)

    async def test_reacquires_same_inode_when_child_closes_normally_or_crashes(self) -> None:
        """Given a real child owner; When it exits/crashes; Then reacquire the same lock inode."""
        for crash in (False, True):
            child = await self.child('hold')
            try:
                assert child.stdout is not None
                self.assertEqual(await asyncio.wait_for(child.stdout.readline(), 5), b'owned\n')
                inode = self.lock_file.stat().st_ino
                with self.assertRaises(RuntimeStateError):
                    async with open_runtime_owner(self.database):
                        self.fail('cross-process lock not enforced')

                if crash:
                    child.kill()
                    await asyncio.wait_for(child.communicate(), 5)
                else:
                    out, err = await asyncio.wait_for(child.communicate(b'x'), 5)
                    self.assertEqual((child.returncode, out, err), (0, b'', b''))

                async with open_runtime_owner(self.database):
                    self.assertEqual(self.lock_file.stat().st_ino, inode)
            finally:
                if child.returncode is None:
                    child.kill()
                await child.wait()

    async def test_lock_descriptors_are_noninheritable_when_context_is_owned(self) -> None:
        """Given an owned lock; When inspecting matching FDs; Then all are CLOEXEC."""
        async with open_runtime_owner(self.database):
            lock_stat = self.lock_file.stat()
            descriptors = []
            entries = await asyncio.to_thread(lambda: tuple(Path('/proc/self/fd').iterdir()))
            for item in entries:
                try:
                    stat = item.stat()
                except FileNotFoundError:
                    continue
                if (stat.st_dev, stat.st_ino) == (lock_stat.st_dev, lock_stat.st_ino):
                    descriptors.append(int(item.name))

            self.assertTrue(descriptors)
            self.assertTrue(all(not os.get_inheritable(fd) for fd in descriptors))
