import os
from typing import Literal, assert_never
from unittest.mock import patch

from relay_engine.domain.runtime_status import RuntimeStateError
from relay_engine.infrastructure.runtime_identity import database_identity
from relay_engine.infrastructure.runtime_sidecar import open_runtime_owner, read_runtime_snapshot
from tests.infrastructure.runtime_sidecar_fixture import RuntimeSidecarFixture


class RuntimeSidecarPathTests(RuntimeSidecarFixture):
    async def test_creates_owned_parent_when_default_data_directory_is_missing(self) -> None:
        """Given owned safe ancestry; When owning a new data path; Then create only 0700 dirs."""
        database = self.root / 'data' / 'nested' / 'relay.db'

        async with open_runtime_owner(database):
            self.assertFalse(database.exists())

        for directory in (database.parent, database.parent.parent):
            self.assertEqual(directory.stat().st_mode & 0o7777, 0o700)

    async def test_rejects_owner_when_directory_is_symlink_or_has_unsafe_mode(self) -> None:
        """Given an existing unsafe state directory; When owning; Then do not repair or trust it."""
        for mode in (0o755, 0o770, 0o1700):
            self.directory.mkdir(mode=mode)
            self.directory.chmod(mode)

            with self.assertRaises(RuntimeStateError) as raised:
                async with open_runtime_owner(self.database):
                    self.fail('unsafe directory accepted')

            self.assertEqual(raised.exception.category, 'ownership')
            self.assertEqual(tuple(self.directory.iterdir()), ())
            self.directory.rmdir()
        target = self.root / 'target'
        target.mkdir(mode=0o700)
        self.directory.symlink_to(target)
        with self.assertRaises(RuntimeStateError):
            async with open_runtime_owner(self.database):
                self.fail('symlink accepted')
        self.assertEqual(tuple(target.iterdir()), ())

    async def test_rejects_owner_when_any_parent_component_is_a_symlink(self) -> None:
        """Given a symlink ancestor; When owning; Then no final-component-only bypass exists."""
        target = self.root / 'target'
        target.mkdir(mode=0o700)
        alias = self.root / 'alias'
        alias.symlink_to(target)

        with self.assertRaises(RuntimeStateError):
            async with open_runtime_owner(alias / 'nested' / 'relay.db'):
                self.fail('symlink ancestor accepted')

        self.assertEqual(tuple(target.iterdir()), ())

    async def test_rejects_creation_when_selected_parent_is_shared_writable(self) -> None:
        """Given an unsafe selected parent; When owning; Then never create a sidecar within it."""
        shared = self.root / 'shared'
        shared.mkdir(mode=0o777)
        shared.chmod(0o777)

        with self.assertRaises(RuntimeStateError):
            async with open_runtime_owner(shared / 'relay.db'):
                self.fail('shared parent accepted')

        self.assertEqual(tuple(shared.iterdir()), ())

    async def test_rejects_files_when_modes_links_or_types_are_unsafe(self) -> None:
        """Given unsafe lock/snapshot entries; When owning/reading; Then reject without edits."""
        self.database.touch()
        kinds: tuple[Literal['mode', 'symlink', 'hardlink', 'fifo', 'directory'], ...] = (
            'mode', 'symlink', 'hardlink', 'fifo', 'directory',
        )
        for filename in ('owner.lock', 'snapshot.json'):
            for kind in kinds:
                with self.subTest(filename=filename, kind=kind):
                    self.directory.mkdir(mode=0o700)
                    path = self.directory / filename
                    target = self.root / 'target'
                    target.write_bytes(b'private')
                    target.chmod(0o600)
                    match kind:
                        case 'mode':
                            path.touch(mode=0o644)
                            path.chmod(0o644)
                        case 'symlink':
                            path.symlink_to(target)
                        case 'hardlink':
                            os.link(target, path)
                        case 'fifo':
                            os.mkfifo(path, 0o600)
                        case 'directory':
                            path.mkdir(mode=0o600)
                        case unreachable:
                            assert_never(unreachable)

                    with self.assertRaises(RuntimeStateError):
                        async with open_runtime_owner(self.database):
                            self.fail('unsafe file accepted')
                    self.assertIsNone(await read_runtime_snapshot(self.database))
                    self.assertEqual(target.read_bytes(), b'private')
                    if path.is_dir():
                        path.rmdir()
                    else:
                        path.unlink()
                    for entry in self.directory.iterdir():
                        entry.unlink()
                    self.directory.rmdir()
                    target.unlink()

    async def test_rejects_database_when_hardlinked_symlinked_or_nonregular(self) -> None:
        """Given an aliased/nonregular DB; When probing or owning; Then reject the arrangement."""
        target = self.root / 'target'
        target.touch()
        kinds: tuple[Literal['hardlink', 'symlink', 'fifo'], ...] = ('hardlink', 'symlink', 'fifo')
        for kind in kinds:
            match kind:
                case 'hardlink':
                    os.link(target, self.database)
                case 'symlink':
                    self.database.symlink_to(target)
                case 'fifo':
                    os.mkfifo(self.database, 0o600)
                case unreachable:
                    assert_never(unreachable)

            with self.assertRaises(RuntimeStateError):
                await database_identity(self.database)
            with self.assertRaises(RuntimeStateError):
                async with open_runtime_owner(self.database):
                    self.fail('unsafe DB accepted')

            self.database.unlink()

    async def test_rejects_existing_owner_when_uid_is_not_the_current_user(self) -> None:
        """Given a different effective UID; When owning/reading; Then reject foreign state."""
        async with open_runtime_owner(self.database):
            pass

        with patch('relay_engine.infrastructure.runtime_files.os.geteuid',
                   return_value=os.geteuid() + 1):
            with self.assertRaises(RuntimeStateError):
                async with open_runtime_owner(self.database):
                    self.fail('foreign ownership accepted')

            self.assertIsNone(await read_runtime_snapshot(self.database))

    async def test_refuses_write_when_lock_inode_is_replaced_while_owned(self) -> None:
        """Given an unsupported live lock swap; When publishing; Then detect the lost binding."""
        self.database.touch()
        async with open_runtime_owner(self.database) as publisher:
            sample = await self.sample(publisher)
            self.lock_file.rename(self.directory / 'original.lock')
            self.lock_file.touch(mode=0o600)

            with self.assertRaises(RuntimeStateError) as raised:
                await publisher.publish(sample)

            self.assertEqual(raised.exception.category, 'publication')

    async def test_rejects_invalid_path_when_filename_contains_a_null_byte(self) -> None:
        """Given an invalid OS filename; When owning/probing; Then expose only safe categories."""
        invalid = self.root / 'invalid\0.db'

        with self.assertRaises(RuntimeStateError) as identity:
            await database_identity(invalid)
        with self.assertRaises(RuntimeStateError) as ownership:
            async with open_runtime_owner(invalid):
                self.fail('invalid filename accepted')

        self.assertEqual(identity.exception.category, 'identity')
        self.assertEqual(ownership.exception.category, 'ownership')
        self.assertIsNone(await read_runtime_snapshot(invalid))
        self.assertEqual(tuple(self.root.iterdir()), ())

    async def test_rejects_publication_when_selected_database_is_replaced(self) -> None:
        """Given an established DB binding; When publishing a swapped DB; Then reject rebinding."""
        self.database.touch()
        async with open_runtime_owner(self.database) as publisher:
            original = await self.sample(publisher)
            self.database.rename(self.root / 'original.db')
            self.database.touch()
            replacement = await self.sample(publisher)
            self.assertNotEqual(original.database, replacement.database)

            with self.assertRaises(RuntimeStateError) as raised:
                await publisher.publish(replacement)

            self.assertEqual(raised.exception.category, 'publication')
            self.assertFalse(self.snapshot_file.exists())

    async def test_rejects_publication_when_selected_database_has_disappeared(self) -> None:
        """Given a prepared sample; When its DB is absent; Then create no DB or snapshot."""
        self.database.touch()
        async with open_runtime_owner(self.database) as publisher:
            sample = await self.sample(publisher)
            self.database.unlink()

            with self.assertRaises(RuntimeStateError) as raised:
                await publisher.publish(sample)

            self.assertEqual(raised.exception.category, 'publication')
            self.assertFalse(self.database.exists())
            self.assertFalse(self.snapshot_file.exists())
