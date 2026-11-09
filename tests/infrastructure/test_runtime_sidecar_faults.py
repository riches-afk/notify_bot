import asyncio
import os
import subprocess
import sys
import threading
from dataclasses import replace
from unittest.mock import patch

from pydantic import TypeAdapter

from relay_engine.domain.runtime_status import RuntimeSnapshot, RuntimeStateError
from relay_engine.infrastructure import runtime_files
from relay_engine.infrastructure.runtime_files import OwnerFiles
from relay_engine.infrastructure.runtime_identity import process_identity
from relay_engine.infrastructure.runtime_sidecar import open_runtime_owner, read_runtime_snapshot
from tests.infrastructure.runtime_sidecar_fixture import RuntimeSidecarFixture, fd_count, turn


class RuntimeSidecarFaultTests(RuntimeSidecarFixture):
    async def test_replace_uses_dirfds_when_sdk_capability_set_omits_replace(self) -> None:
        """Given directory FDs; When replacing by names; Then rename within that directory."""
        self.directory.mkdir(mode=0o700)
        source = self.directory / 'source'
        source.write_bytes(b'new')
        target = self.directory / 'target'
        target.write_bytes(b'old')
        descriptor = os.open(self.directory, os.O_DIRECTORY | os.O_CLOEXEC)
        try:

            await asyncio.to_thread(lambda: os.replace('source', 'target',
                                  src_dir_fd=descriptor, dst_dir_fd=descriptor))

            self.assertEqual(target.read_bytes(), b'new')
        finally:
            os.close(descriptor)

    async def test_accepts_maximum_wire_when_json_is_padded_to_the_reader_bound(self) -> None:
        """Given exactly 256 KiB of valid JSON; When inspecting; Then accept the bounded sample."""
        self.database.touch()
        async with open_runtime_owner(self.database) as publisher:
            expected = await self.sample(publisher)
            raw = TypeAdapter(RuntimeSnapshot).dump_json(expected)
            self.snapshot_file.write_bytes(raw + b' ' * (262_144 - len(raw)))
            self.snapshot_file.chmod(0o600)

            actual = await read_runtime_snapshot(self.database)

            self.assertEqual(actual, expected)

    async def test_rejects_observation_when_snapshot_grows_during_read(self) -> None:
        """Given bytes appended during the probe; When inspecting; Then reject changed size."""
        self.database.touch()
        async with open_runtime_owner(self.database) as publisher:
            await publisher.publish(await self.sample(publisher))
            original = os.read

            def grow(descriptor: int, count: int) -> bytes:
                with self.snapshot_file.open('ab') as stream:
                    stream.write(b' ' * 262_144)
                return original(descriptor, count)

            with patch('relay_engine.infrastructure.runtime_files.os.read', grow):
                actual = await read_runtime_snapshot(self.database)

            self.assertIsNone(actual)

    async def test_rejects_observation_when_its_real_process_becomes_a_zombie(self) -> None:
        """Given a live then unreaped exited PID; When reading; Then accept live, reject zombie."""
        self.database.touch()
        child = await asyncio.to_thread(lambda: subprocess.Popen(
            [sys.executable, '-c', 'import sys; print("ready", flush=True); sys.stdin.read(1)'],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        ))
        try:
            assert child.stdout is not None and child.stdin is not None
            self.assertEqual(await asyncio.to_thread(child.stdout.readline), b'ready\n')
            identity = process_identity(child.pid)
            async with open_runtime_owner(self.database) as publisher:
                sample = replace(await self.sample(publisher), identity=identity)
                self.snapshot_file.write_bytes(TypeAdapter(RuntimeSnapshot).dump_json(sample))
                self.snapshot_file.chmod(0o600)
                self.assertEqual(await read_runtime_snapshot(self.database), sample)
                child.stdin.write(b'x')
                child.stdin.flush()
                await asyncio.to_thread(os.waitid, os.P_PID, child.pid, os.WEXITED | os.WNOWAIT)

                actual = await read_runtime_snapshot(self.database)

                self.assertIsNone(actual)
        finally:
            if child.poll() is None:
                child.kill()
            child.wait(timeout=5)
            if child.stdin is not None:
                child.stdin.close()
            if child.stdout is not None:
                child.stdout.close()

    async def test_drains_separate_publication_when_exit_is_cancelled_twice(self) -> None:
        """Given an independently admitted writer; When closing under cancel; Then drain first."""
        self.database.touch()
        entered, closing, release = asyncio.Event(), asyncio.Event(), threading.Event()
        loop = asyncio.get_running_loop()
        original = os.replace
        publications: list[asyncio.Task[None]] = []

        def gated(src: str, dst: str, *, src_dir_fd: int, dst_dir_fd: int) -> None:
            loop.call_soon_threadsafe(entered.set)
            if not release.wait(5):
                raise TimeoutError('separate writer gate')
            original(src, dst, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd)

        async def own() -> None:
            async with open_runtime_owner(self.database) as publisher:
                sample = await self.sample(publisher)
                publications.append(asyncio.create_task(publisher.publish(sample)))
                await entered.wait()
                closing.set()

        baseline = fd_count()
        with patch('relay_engine.infrastructure.runtime_files.os.replace', gated):
            task = asyncio.create_task(own())
            try:
                await asyncio.wait_for(closing.wait(), 5)
                for _ in range(2):
                    task.cancel()
                    await turn()
                    self.assertFalse(task.done())
                with self.assertRaises(RuntimeStateError):
                    async with open_runtime_owner(self.database):
                        self.fail('owner released before admitted publication drained')
                release.set()

                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(task, 5)
                await asyncio.gather(*publications)
            finally:
                release.set()
                await asyncio.gather(task, *publications, return_exceptions=True)
        self.assertEqual(fd_count(), baseline)

    async def test_drains_reader_when_inspection_is_cancelled_repeatedly(self) -> None:
        """Given a descriptor-owning read thread; When cancelled; Then await physical completion."""
        self.database.touch()
        async with open_runtime_owner(self.database) as publisher:
            await publisher.publish(await self.sample(publisher))
        entered, release = asyncio.Event(), threading.Event()
        loop = asyncio.get_running_loop()
        original = runtime_files.read_bytes

        def gated(directory: int) -> bytes:
            loop.call_soon_threadsafe(entered.set)
            if not release.wait(5):
                raise TimeoutError('reader gate')
            return original(directory)

        baseline = fd_count()
        with patch('relay_engine.infrastructure.runtime_sidecar.read_bytes', gated):
            task = asyncio.create_task(read_runtime_snapshot(self.database))
            try:
                await asyncio.wait_for(entered.wait(), 5)
                for _ in range(2):
                    task.cancel()
                    await turn()
                    self.assertFalse(task.done())
                release.set()

                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(task, 5)
            finally:
                release.set()
                await asyncio.gather(task, return_exceptions=True)
        self.assertEqual(fd_count(), baseline)

    async def test_keeps_identity_properties_readonly_when_publishers_are_shared(self) -> None:
        """Given a shared port; When assigning identity/run_id; Then reject reassignment."""
        async with open_runtime_owner(self.database) as publisher:
            for name in ('identity', 'run_id'):

                with self.assertRaises(AttributeError):
                    setattr(publisher, name, None)

    async def test_retains_lock_when_directory_descriptor_close_has_a_physical_tail(self) -> None:
        """Given a paused directory close; When another owner enters; Then retain lock exclusion."""
        entered, release = asyncio.Event(), threading.Event()
        loop = asyncio.get_running_loop()
        original_close, original_owner_close = os.close, OwnerFiles.close
        target: list[int] = []

        def close_descriptor(descriptor: int) -> None:
            if target and descriptor == target[0]:
                loop.call_soon_threadsafe(entered.set)
                if not release.wait(5):
                    raise TimeoutError('directory close gate')
            original_close(descriptor)

        def close_owner(files: OwnerFiles) -> None:
            if not target:
                target.append(files.directory)
            original_owner_close(files)

        async def own() -> None:
            async with open_runtime_owner(self.database):
                pass

        with (
            patch('relay_engine.infrastructure.runtime_files.os.close', close_descriptor),
            patch.object(OwnerFiles, 'close', close_owner),
        ):
            task = asyncio.create_task(own())
            try:
                await asyncio.wait_for(entered.wait(), 5)

                with self.assertRaises(RuntimeStateError):
                    async with open_runtime_owner(self.database):
                        self.fail('lock released before directory descriptor physical drain')
            finally:
                release.set()
                await asyncio.wait_for(task, 5)
