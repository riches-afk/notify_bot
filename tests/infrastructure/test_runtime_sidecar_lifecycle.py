import asyncio
import os
import threading
from unittest.mock import patch

from relay_engine.domain.runtime_status import FileIdentity, RuntimeStateError
from relay_engine.infrastructure.runtime_files import OwnerFiles
from relay_engine.infrastructure.runtime_sidecar import open_runtime_owner, read_runtime_snapshot
from tests.infrastructure.runtime_sidecar_fixture import RuntimeSidecarFixture, fd_count, turn


class FalsyFatal(RuntimeError):
    def __bool__(self) -> bool:
        return False


class RuntimeSidecarLifecycleTests(RuntimeSidecarFixture):
    async def test_drains_admission_when_acquisition_is_cancelled_repeatedly(self) -> None:
        """Given a physical acquired tail; When cancelled twice; Then retain lock until drained."""
        entered, release = asyncio.Event(), threading.Event()
        loop = asyncio.get_running_loop()
        original = OwnerFiles.acquire

        def acquire(files: OwnerFiles) -> None:
            original(files)
            loop.call_soon_threadsafe(entered.set)
            if not release.wait(5):
                raise TimeoutError('admission gate')

        async def own() -> None:
            async with open_runtime_owner(self.database):
                self.fail('cancelled admission yielded')

        baseline = fd_count()
        with patch.object(OwnerFiles, 'acquire', acquire):
            task = asyncio.create_task(own())
            try:
                await asyncio.wait_for(entered.wait(), 5)
                for _ in range(2):
                    task.cancel()
                    await turn()
                    self.assertFalse(task.done())
                with self.assertRaises(RuntimeStateError):
                    async with open_runtime_owner(self.database):
                        self.fail('admission cancellation released physical ownership')
                release.set()

                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(task, 5)
            finally:
                release.set()
                await asyncio.gather(task, return_exceptions=True)
        async with open_runtime_owner(self.database):
            pass
        self.assertEqual(fd_count(), baseline)

    async def test_drains_publication_when_cancelled_before_atomic_replace(self) -> None:
        """Given a physical writer tail; When cancelled repeatedly; Then hold ownership to drain."""
        self.database.touch()
        entered, release = asyncio.Event(), threading.Event()
        loop = asyncio.get_running_loop()
        original = os.replace
        finished: list[bool] = []

        def replace(src: str, dst: str, *, src_dir_fd: int, dst_dir_fd: int) -> None:
            loop.call_soon_threadsafe(entered.set)
            if not release.wait(5):
                raise TimeoutError('writer gate')
            original(src, dst, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd)
            finished.append(True)

        async def own() -> None:
            async with open_runtime_owner(self.database) as publisher:
                await publisher.publish(await self.sample(publisher))

        with patch('relay_engine.infrastructure.runtime_files.os.replace', replace):
            task = asyncio.create_task(own())
            try:
                await asyncio.wait_for(entered.wait(), 5)
                for _ in range(2):
                    task.cancel()
                    await turn()
                    self.assertFalse(task.done())
                    self.assertEqual(finished, [])
                with self.assertRaises(RuntimeStateError):
                    async with open_runtime_owner(self.database):
                        self.fail('lock released ahead of physical writer')
                release.set()

                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(task, 5)
            finally:
                release.set()
                await asyncio.gather(task, return_exceptions=True)
        self.assertEqual(finished, [True])
        self.assertIsNotNone(await read_runtime_snapshot(self.database))
        async with open_runtime_owner(self.database):
            pass
        self.assertEqual({entry.name for entry in self.directory.iterdir()},
                         {'owner.lock', 'snapshot.json'})

    async def test_preserves_caller_fatal_when_cleanup_also_fails(self) -> None:
        """Given an escaping falsy caller fatal; When cleanup fails; Then retain fatal identity."""
        original = OwnerFiles.close
        fatal = FalsyFatal('private')

        def close(files: OwnerFiles) -> None:
            original(files)
            raise RuntimeStateError('publication')

        with patch.object(OwnerFiles, 'close', close), self.assertRaises(FalsyFatal) as raised:
            async with open_runtime_owner(self.database):
                raise fatal

        self.assertIs(raised.exception, fatal)

    async def test_propagates_cleanup_failure_when_caller_exception_was_handled(self) -> None:
        """Given inherited handled exception state; When close fails; Then don't own that caller."""
        original = OwnerFiles.close
        failure = RuntimeStateError('publication')

        def close(files: OwnerFiles) -> None:
            original(files)
            raise failure

        try:
            raise FalsyFatal('handled')
        except FalsyFatal:
            with (
                patch.object(OwnerFiles, 'close', close),
                self.assertRaises(RuntimeStateError) as raised,
            ):
                async with open_runtime_owner(self.database):
                    pass

        self.assertIs(raised.exception, failure)

    async def test_reports_safe_failure_when_rename_fails_without_losing_old_snapshot(self) -> None:
        """Given a valid snapshot; When rename fails; Then keep it and remove the scratch file."""
        self.database.touch()
        async with open_runtime_owner(self.database) as publisher:
            old = await self.sample(publisher)
            await publisher.publish(old)
            with (
                patch('relay_engine.infrastructure.runtime_files.os.replace',
                      side_effect=OSError('private-path-token')),
                self.assertRaises(RuntimeStateError) as raised,
            ):
                await publisher.publish(old)

            self.assertEqual(str(raised.exception), 'runtime state operation failed: publication')
            self.assertIsNone(raised.exception.__cause__)
            self.assertEqual(await read_runtime_snapshot(self.database), old)
            self.assertEqual({entry.name for entry in self.directory.iterdir()},
                             {'owner.lock', 'snapshot.json'})

    async def test_leaks_no_descriptors_or_owned_tasks_when_repeated_contexts_finish(self) -> None:
        """Given a warmed executor; When reusing the API; Then no FDs/tasks/threads accumulate."""
        await asyncio.to_thread(lambda: None)
        self.database.touch()
        baseline = fd_count()
        tasks = asyncio.all_tasks()
        threads = set(threading.enumerate())

        for _ in range(12):
            async with open_runtime_owner(self.database) as publisher:
                await publisher.publish(await self.sample(publisher))
                self.assertIsNotNone(await read_runtime_snapshot(self.database))

        self.assertEqual(fd_count(), baseline)
        self.assertEqual(asyncio.all_tasks(), tasks)
        self.assertEqual(set(threading.enumerate()), threads)

    async def test_retrieves_late_io_error_when_publication_is_cancelled_twice(self) -> None:
        """Given a failing physical tail; When cancelled twice; Then retrieve its safe failure."""
        self.database.touch()
        entered, release = asyncio.Event(), threading.Event()
        loop = asyncio.get_running_loop()

        def fail_write(files: OwnerFiles, raw: bytes, database: FileIdentity) -> None:
            loop.call_soon_threadsafe(entered.set)
            if not release.wait(5):
                raise TimeoutError('late failure gate')
            raise OSError('private-late-error')

        baseline = fd_count()
        with self.assertNoLogs('asyncio', level='ERROR'):
            async with open_runtime_owner(self.database) as publisher:
                with patch.object(OwnerFiles, 'write', fail_write):
                    task = asyncio.create_task(publisher.publish(await self.sample(publisher)))
                    try:
                        await asyncio.wait_for(entered.wait(), 5)
                        for _ in range(2):
                            task.cancel()
                            await turn()
                            self.assertFalse(task.done())
                        release.set()

                        with self.assertRaises(RuntimeStateError) as raised:
                            await asyncio.wait_for(task, 5)
                        self.assertEqual(raised.exception.category, 'publication')
                        self.assertNotIn('private', str(raised.exception))
                    finally:
                        release.set()
                        await asyncio.gather(task, return_exceptions=True)
        self.assertEqual(fd_count(), baseline)
