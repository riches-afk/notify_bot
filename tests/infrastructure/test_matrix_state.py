import os
import sqlite3
import subprocess
import sys
import unittest
from contextlib import closing
from stat import S_IMODE
from unittest.mock import patch

from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.infrastructure.matrix_state import create_matrix_state, open_matrix_state
from tests.infrastructure.matrix_fixture import MatrixFixture


class MatrixStateTests(MatrixFixture):
    def test_creates_nothing_when_runtime_state_is_missing(self) -> None:
        """Given no state; When runtime opens; Then fail without creating anything."""
        before = tuple(self.root.iterdir())
        with self.assertRaises(MatrixSessionError) as error:
            open_matrix_state(self.connection, self.path)
        self.assertEqual(error.exception.category, "permanent")
        self.assertEqual(tuple(self.root.iterdir()), before)

    def test_fails_closed_when_required_file_is_missing(self) -> None:
        """Given provisioned state; When DB/lock is missing; Then never regenerate it."""
        self.provision()
        for name in ("crypto.db", "owner.lock"):
            with self.subTest(name=name):
                source = self.path / name
                saved = self.root / name
                source.rename(saved)
                before = tuple(self.path.iterdir())
                with self.assertRaises(MatrixSessionError):
                    open_matrix_state(self.connection, self.path)
                self.assertEqual(tuple(self.path.iterdir()), before)
                saved.rename(source)

    def test_rejects_when_permissions_are_not_private(self) -> None:
        """Given unsafe modes; When opening; Then refuse rather than chmod existing state."""
        self.provision()
        for path, unsafe, safe in (
            (self.path, 0o750, 0o700), (self.database, 0o640, 0o600),
            (self.path / "owner.lock", 0o644, 0o600),
        ):
            with self.subTest(name=path.name):
                path.chmod(unsafe)
                with self.assertRaises(MatrixSessionError):
                    open_matrix_state(self.connection, self.path)
                self.assertEqual(S_IMODE(path.stat().st_mode), unsafe)
                path.chmod(safe)

    def test_rejects_when_files_have_extra_links_or_symlinks(self) -> None:
        """Given redirected state files; When opening; Then reject aliases."""
        self.provision()
        for name in ("crypto.db", "owner.lock"):
            path = self.path / name
            saved = self.root / name
            path.rename(saved)
            for symlink in (False, True):
                with self.subTest(name=name, symlink=symlink):
                    if symlink:
                        path.symlink_to(saved)
                    else:
                        os.link(saved, path)
                    with self.assertRaises(MatrixSessionError):
                        open_matrix_state(self.connection, self.path)
                    path.unlink()
            saved.rename(path)

    def test_rejects_when_directory_is_a_symlink(self) -> None:
        """Given an aliased private directory; When opening; Then refuse traversal."""
        self.provision()
        alias = self.root / "alias"
        alias.symlink_to(self.path, target_is_directory=True)
        with self.assertRaises(MatrixSessionError):
            open_matrix_state(self.connection, alias)

    @unittest.skipUnless(os.geteuid() == 0, "needs chown")
    def test_rejects_when_directory_or_file_has_wrong_uid(self) -> None:
        """Given foreign owned state; When opening; Then fail safely."""
        self.provision()
        for path in (self.path, self.database, self.path / "owner.lock"):
            os.chown(path, 65534, -1)
            try:
                with self.assertRaises(MatrixSessionError):
                    open_matrix_state(self.connection, self.path)
            finally:
                os.chown(path, os.geteuid(), -1)

    def test_rejects_when_effective_user_does_not_own_state(self) -> None:
        """Given a different effective UID; When opening; Then enforce owner-only access."""
        self.provision()
        uid = os.geteuid()
        with patch("os.geteuid", return_value=uid + 1), self.assertRaises(MatrixSessionError):
            open_matrix_state(self.connection, self.path)

    def test_retains_exclusive_inode_when_sdk_store_is_closed(self) -> None:
        """Given a live owner; When SQL closes; Then lock remains until resource close."""
        self.provision()
        inode = (self.path / "owner.lock").stat().st_ino
        state = open_matrix_state(self.connection, self.path)
        self.addCleanup(state.close)
        store = state.store_factory(
            self.connection.user_id, self.connection.device_id, str(self.path),
            self.connection.pickle_key, "crypto.db",
        )
        store.close()
        script = """import fcntl, os, sys
fd = os.open(sys.argv[1], os.O_RDONLY)
try:
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
except BlockingIOError:
    sys.exit(23)
os.close(fd)
"""
        held = subprocess.run(
            [sys.executable, "-c", script, str(self.path / "owner.lock")], check=False,
        )
        self.assertEqual(held.returncode, 23)
        state.close()
        released = subprocess.run(
            [sys.executable, "-c", script, str(self.path / "owner.lock")], check=False,
        )
        self.assertEqual(released.returncode, 0)
        self.assertTrue(store.database.is_closed())
        self.assertEqual((self.path / "owner.lock").stat().st_ino, inode)

    def test_refuses_regeneration_when_creation_was_interrupted(self) -> None:
        """Given an interrupted empty DB; When open/create retries; Then preserve it."""
        self.path.mkdir(mode=0o700)
        (self.path / "owner.lock").touch(mode=0o600)
        self.database.touch(mode=0o600)
        for opener in (open_matrix_state, create_matrix_state):
            with self.assertRaises(MatrixSessionError):
                opener(self.connection, self.path)
        with closing(sqlite3.connect(self.database)) as database:
            self.assertEqual(database.execute("SELECT * FROM sqlite_schema").fetchall(), [])

    def test_redacts_when_creation_filesystem_fails(self) -> None:
        """Given a non-directory parent; When creating; Then expose no raw paths/secrets."""
        self.path.touch()
        with self.assertRaises(MatrixSessionError) as raised:
            create_matrix_state(self.connection, self.path / "token-secret")
        report = repr(raised.exception) + str(raised.exception)
        for secret in ("token-secret", str(self.root), self.connection.pickle_key):
            self.assertNotIn(secret, report)
