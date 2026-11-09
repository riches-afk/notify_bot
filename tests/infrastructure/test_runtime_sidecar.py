import asyncio
import json
import os
from dataclasses import replace
from unittest.mock import patch

from pydantic import TypeAdapter

from relay_engine.domain.models import JsonValue
from relay_engine.domain.runtime_status import (
    FileIdentity,
    ProcessIdentity,
    RuntimeSnapshot,
    RuntimeStateError,
    SourceStatus,
)
from relay_engine.infrastructure.runtime_sidecar import open_runtime_owner, read_runtime_snapshot
from tests.infrastructure.runtime_sidecar_fixture import RuntimeSidecarFixture


class RuntimeSidecarTests(RuntimeSidecarFixture):
    async def test_creates_only_private_sidecar_when_database_is_initially_absent(self) -> None:
        """Given an absent DB; When owning; Then create private state but never the DB."""
        async with open_runtime_owner(self.database) as publisher:
            self.assertFalse(self.database.exists())
            self.assertFalse(self.snapshot_file.exists())
            self.database.touch()

            snapshot = await self.sample(publisher)
            await publisher.publish(snapshot)

            self.assertEqual(await read_runtime_snapshot(self.database), snapshot)
        self.assertEqual(self.directory.stat().st_mode & 0o7777, 0o700)
        for path in (self.lock_file, self.snapshot_file):
            self.assertEqual(path.stat().st_mode & 0o7777, 0o600)
            self.assertEqual(path.stat().st_nlink, 1)
            self.assertEqual(path.stat().st_uid, os.geteuid())

    async def test_returns_none_without_creating_paths_when_state_is_missing(self) -> None:
        """Given missing parent/DB/state; When inspecting; Then leave the filesystem untouched."""
        database = self.root / 'missing' / 'data' / 'relay.db'

        actual = await read_runtime_snapshot(database)

        self.assertIsNone(actual)
        self.assertEqual(tuple(self.root.iterdir()), ())

    async def test_retains_old_observation_when_live_provenance_matches(self) -> None:
        """Given a stale or future timestamp; When reading; Then leave age health to callers."""
        self.database.touch()
        async with open_runtime_owner(self.database) as publisher:
            sample = await self.sample(publisher)
            for boottime in (0, 10**30):
                expected = replace(sample, sampled_boottime_ns=boottime)
                await publisher.publish(expected)

                actual = await read_runtime_snapshot(self.database)

                self.assertEqual(actual, expected)

    async def test_returns_none_when_json_is_oversized_corrupt_unknown_or_coerced(self) -> None:
        """Given invalid wire bytes; When inspecting; Then fail closed without raw errors."""
        self.database.touch()
        async with open_runtime_owner(self.database) as publisher:
            sample = await self.sample(publisher)
            wire = TypeAdapter(RuntimeSnapshot).dump_json(sample)
            data = TypeAdapter(dict[str, JsonValue]).validate_json(wire)
            invalid = (b'', b'{', b'null', b'\xff', wire + b' ' * 262_144,
                       json.dumps(data | {'unexpected': 'private'}).encode(),
                       json.dumps(data | {'sampled_at_ms': '100'}).encode(),
                       json.dumps(data | {'version': True}).encode())
            for raw in invalid:
                self.snapshot_file.write_bytes(raw)
                self.snapshot_file.chmod(0o600)

                actual = await read_runtime_snapshot(self.database)

                self.assertIsNone(actual)

    async def test_returns_none_when_process_or_database_provenance_differs(self) -> None:
        """Given boot/PID/start/namespace/DB mismatches; When inspecting; Then reject each."""
        self.database.touch()
        async with open_runtime_owner(self.database) as publisher:
            sample = await self.sample(publisher)
            identity = sample.identity
            wrong = FileIdentity(identity.pid_namespace.device, identity.pid_namespace.inode + 1)
            identities = (replace(identity, boot_id='other-boot'),
                          replace(identity, start_ticks=identity.start_ticks + 1),
                          replace(identity, pid=2**30), replace(identity, pid_namespace=wrong),
                          replace(identity, time_namespace=wrong))
            cases = tuple(replace(sample, identity=item) for item in identities) + (
                replace(sample, database=FileIdentity(sample.database.device,
                                                     sample.database.inode + 1)),)
            for invalid in cases:
                self.snapshot_file.write_bytes(TypeAdapter(RuntimeSnapshot).dump_json(invalid))
                self.snapshot_file.chmod(0o600)

                actual = await read_runtime_snapshot(self.database)

                self.assertIsNone(actual)

    async def test_rejects_publication_when_run_process_database_or_size_is_wrong(self) -> None:
        """Given an existing valid snapshot; When publishing invalid binding; Then retain it."""
        self.database.touch()
        async with open_runtime_owner(self.database) as publisher:
            sample = await self.sample(publisher)
            await publisher.publish(sample)
            cases = (replace(sample, run_id='different'), replace(sample, run_id='x' * 262_144),
                     replace(sample, database=FileIdentity(0, 0)),
                     replace(sample, identity=replace(sample.identity, start_ticks=0)),
                     replace(sample, telemetry=replace(sample.telemetry, sources=(
                         SourceStatus('s' * 262_144, None),
                     ))))

            for invalid in cases:
                with self.assertRaises(RuntimeStateError) as raised:
                    await publisher.publish(invalid)

                self.assertEqual(raised.exception.category, 'publication')
                self.assertEqual(await read_runtime_snapshot(self.database), sample)

    async def test_rejects_publish_when_owner_context_has_exited(self) -> None:
        """Given a retained publisher; When publishing after close; Then reject the stale port."""
        self.database.touch()
        async with open_runtime_owner(self.database) as publisher:
            sample = await self.sample(publisher)

        with self.assertRaises(RuntimeStateError) as raised:
            await publisher.publish(sample)

        self.assertEqual(raised.exception.category, 'publication')

    async def test_reads_only_complete_versions_when_atomic_replace_is_paused(self) -> None:
        """Given a writer paused before rename; When reading; Then see old then complete new."""
        import threading

        self.database.touch()
        entered, release = asyncio.Event(), threading.Event()
        loop = asyncio.get_running_loop()
        original = os.replace

        def gated(src: str, dst: str, *, src_dir_fd: int, dst_dir_fd: int) -> None:
            loop.call_soon_threadsafe(entered.set)
            if not release.wait(5):
                raise TimeoutError('replace gate')
            original(src, dst, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd)

        async with open_runtime_owner(self.database) as publisher:
            old = await self.sample(publisher)
            new = replace(old, sampled_at_ms=101)
            await publisher.publish(old)
            with patch('relay_engine.infrastructure.runtime_files.os.replace', gated):
                task = asyncio.create_task(publisher.publish(new))
                try:
                    await asyncio.wait_for(entered.wait(), 5)

                    self.assertEqual(await read_runtime_snapshot(self.database), old)
                    release.set()
                    await task

                    self.assertEqual(await read_runtime_snapshot(self.database), new)
                finally:
                    release.set()
                    await asyncio.gather(task, return_exceptions=True)

    async def test_rejects_observation_when_database_is_swapped_during_probe(self) -> None:
        """Given a path replaced during probing; When inspecting; Then reject the observation."""
        from relay_engine.infrastructure import runtime_identity

        self.database.touch()
        async with open_runtime_owner(self.database) as publisher:
            sample = await self.sample(publisher)
            await publisher.publish(sample)
            original = runtime_identity.same_live_process

            def swapped(identity: ProcessIdentity) -> bool:
                self.database.rename(self.root / 'old.db')
                self.database.touch()
                return original(identity)

            with patch('relay_engine.infrastructure.runtime_sidecar.same_live_process', swapped):
                actual = await read_runtime_snapshot(self.database)

            self.assertIsNone(actual)

    async def test_reads_complete_version_when_replace_races_with_snapshot_open(self) -> None:
        """Given rename between open/fstat; When reading; Then retain a complete old/new version."""
        self.database.touch()
        async with open_runtime_owner(self.database) as publisher:
            old = await self.sample(publisher)
            new = replace(old, sampled_at_ms=101)
            await publisher.publish(old)
            replacement = self.directory / 'replacement.json'
            replacement.write_bytes(TypeAdapter(RuntimeSnapshot).dump_json(new))
            replacement.chmod(0o600)
            original = os.open

            def raced(path: str, flags: int, mode: int = 0o777,
                      *, dir_fd: int | None = None) -> int:
                descriptor = original(path, flags, mode, dir_fd=dir_fd)
                if path == 'snapshot.json':
                    os.replace('replacement.json', 'snapshot.json',
                               src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
                return descriptor

            with patch('relay_engine.infrastructure.runtime_files.os.open', raced):
                actual = await read_runtime_snapshot(self.database)

            self.assertIn(actual, (old, new))
