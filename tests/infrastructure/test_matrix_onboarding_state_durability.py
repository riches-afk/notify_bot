import errno
import os
import subprocess
import sys
from stat import S_ISDIR
from unittest.mock import patch

from relay_engine.domain.matrix_onboarding import MatrixOnboardingError
from relay_engine.infrastructure.matrix_onboarding_files import (
    open_matrix_onboarding,
    read_matrix_onboarding_state,
)
from tests.infrastructure.matrix_onboarding_fixture import MatrixOnboardingFixture


class MatrixOnboardingDurabilityTests(MatrixOnboardingFixture):
    def test_keeps_lock_inode_when_credentials_are_replaced_and_owner_exits(self) -> None:
        """Given atomic state replacements; When owned and reopened; Then retain one lock inode."""
        script = """import fcntl, os, sys
fd = os.open(sys.argv[1], os.O_RDONLY)
try:
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
except BlockingIOError:
    sys.exit(23)
os.close(fd)
"""
        with open_matrix_onboarding(self.path, self.crypto) as store:
            inode = self.lock.stat().st_ino
            store.write(self.state())
            store.write(self.state("authenticated"))
            held = subprocess.run(
                [sys.executable, "-c", script, str(self.lock)], check=False,
            )
            self.assertEqual(held.returncode, 23)
            with (
                self.assertRaises(MatrixOnboardingError),
                open_matrix_onboarding(self.path, self.crypto),
            ):
                self.fail("overlapping owner accepted")
        released = subprocess.run([sys.executable, "-c", script, str(self.lock)], check=False)

        self.assertEqual(released.returncode, 0)
        with open_matrix_onboarding(self.path, self.crypto):
            self.assertEqual(self.lock.stat().st_ino, inode)

    def test_retains_old_version_when_rename_is_interrupted(self) -> None:
        """Given authenticated identity; When next rename fails; Then old credentials survive."""
        self.persist("authenticated")
        previous = self.path.read_bytes()
        with (
            open_matrix_onboarding(self.path, self.crypto) as store,
            patch("os.replace", side_effect=OSError(errno.EIO, "private-access-token")),
            self.assertRaises(MatrixOnboardingError) as raised,
        ):
            store.write(self.state("provisioning"))

        self.assertEqual(self.path.read_bytes(), previous)
        self.assertEqual(read_matrix_onboarding_state(self.path), self.state("authenticated"))
        self.assertNotIn("private-access-token", str(raised.exception) + repr(raised.exception))
        self.assertEqual(set(self.path.parent.iterdir()), {self.path, self.lock})

    def test_retains_identity_when_provisioning_process_is_interrupted(self) -> None:
        """Given durable provisioning; When a later owner resumes; Then never return to login."""
        self.persist("provisioning")

        with open_matrix_onboarding(self.path, self.crypto) as store:
            retained = store.read()
            with self.assertRaises(MatrixOnboardingError):
                store.write(self.state("login_pending"))

        self.assertEqual(retained, self.state("provisioning"))
        self.assertFalse(self.crypto.exists())

    def test_completes_atomic_write_when_system_write_returns_short_counts(self) -> None:
        """Given short OS writes; When saving credentials; Then publish the complete document."""
        original = os.write

        def short_write(descriptor: int, raw: bytes | memoryview) -> int:
            return original(descriptor, raw[:7])

        with (
            open_matrix_onboarding(self.path, self.crypto) as store,
            patch("os.write", short_write),
        ):
            store.write(self.state())

        self.assertEqual(read_matrix_onboarding_state(self.path), self.state())

    def test_preserves_previous_state_when_system_write_makes_no_progress(self) -> None:
        """Given a zero-length write; When updating; Then fail and retain previous JSON."""
        self.persist("authenticated")
        with (
            open_matrix_onboarding(self.path, self.crypto) as store,
            patch("os.write", return_value=0), self.assertRaises(MatrixOnboardingError),
        ):
            store.write(self.state("provisioning"))

        self.assertEqual(read_matrix_onboarding_state(self.path), self.state("authenticated"))

    def test_syncs_file_before_replace_and_directory_after_when_publishing(self) -> None:
        """Given durable authenticated state; When updating; Then sync content before its name."""
        self.persist("authenticated")
        events: list[str] = []
        original_sync, original_replace = os.fsync, os.replace

        def sync(descriptor: int) -> None:
            events.append("directory" if S_ISDIR(os.fstat(descriptor).st_mode) else "file")
            original_sync(descriptor)

        def replace(source: str, target: str, *, src_dir_fd: int, dst_dir_fd: int) -> None:
            self.assertEqual(src_dir_fd, dst_dir_fd)
            self.assertEqual(read_matrix_onboarding_state(self.path), self.state("authenticated"))
            events.append("replace")
            original_replace(source, target, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd)

        with (
            open_matrix_onboarding(self.path, self.crypto) as store,
            patch("os.fsync", sync), patch("os.replace", replace),
        ):
            store.write(self.state("provisioning"))

        self.assertEqual(events, ["file", "replace", "directory"])

    def test_recovers_identity_when_directory_sync_reports_failure_after_rename(self) -> None:
        """Given rename completed; When directory fsync fails; Then resume disk state, not login."""
        self.persist("authenticated")
        original = os.fsync

        def fail_directory(descriptor: int) -> None:
            if S_ISDIR(os.fstat(descriptor).st_mode):
                raise OSError(errno.EIO, "sensitive-path")
            original(descriptor)

        with (
            open_matrix_onboarding(self.path, self.crypto) as store,
            patch("os.fsync", fail_directory), self.assertRaises(MatrixOnboardingError),
        ):
            store.write(self.state("provisioning"))

        self.assertEqual(read_matrix_onboarding_state(self.path), self.state("provisioning"))

    def test_retains_old_state_when_writer_process_exits_before_rename(self) -> None:
        """Given retained login; When a writer dies before rename; Then reopen the old version."""
        self.persist("authenticated")
        lock_inode = self.lock.stat().st_ino
        script = """import os, sys
from pathlib import Path
from relay_engine.infrastructure.matrix_onboarding_files import (
    decode_onboarding_state, open_matrix_onboarding,
)
state = decode_onboarding_state(sys.stdin.buffer.read())
with open_matrix_onboarding(Path(sys.argv[1]), Path(state.crypto_store_path)) as store:
    os.replace = lambda *args, **kwargs: os._exit(23)
    store.write(state)
"""

        result = subprocess.run(
            [sys.executable, "-c", script, str(self.path)], input=self.payload("provisioning"),
            env={**os.environ, "PYTHONPATH": "src", "PYTHONDONTWRITEBYTECODE": "1"}, check=False,
        )

        self.assertEqual(result.returncode, 23)
        with open_matrix_onboarding(self.path, self.crypto) as store:
            self.assertEqual(store.read(), self.state("authenticated"))
        self.assertEqual(self.lock.stat().st_ino, lock_inode)

    def test_retains_session_when_process_exits_after_identity_is_durable(self) -> None:
        """Given pending login; When process dies after commit; Then resume the retained session."""
        self.persist("login_pending")
        script = """import os, sys
from pathlib import Path
from relay_engine.infrastructure.matrix_onboarding_files import (
    decode_onboarding_state, open_matrix_onboarding,
)
state = decode_onboarding_state(sys.stdin.buffer.read())
with open_matrix_onboarding(Path(sys.argv[1]), Path(state.crypto_store_path)) as store:
    store.write(state)
    os._exit(23)
"""

        result = subprocess.run(
            [sys.executable, "-c", script, str(self.path)], input=self.payload("authenticated"),
            env={**os.environ, "PYTHONPATH": "src", "PYTHONDONTWRITEBYTECODE": "1"}, check=False,
        )

        self.assertEqual(result.returncode, 23)
        with open_matrix_onboarding(self.path, self.crypto) as store:
            self.assertEqual(store.read(), self.state("authenticated"))
