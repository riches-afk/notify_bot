import os
from stat import S_IMODE
from unittest.mock import patch

from relay_engine.domain.matrix_onboarding import MatrixOnboardingError
from relay_engine.infrastructure.matrix_onboarding_files import (
    open_matrix_onboarding,
    read_matrix_onboarding_state,
)
from tests.infrastructure.matrix_onboarding_fixture import MatrixOnboardingFixture


class MatrixOnboardingPathTests(MatrixOnboardingFixture):
    def test_creates_private_files_when_selected_parent_is_missing(self) -> None:
        """Given safe ancestors; When initializing; Then create private state outside crypto."""
        self.persist("login_pending")

        for path, mode in ((self.path.parent, 0o700), (self.path, 0o600), (self.lock, 0o600)):
            self.assertEqual(S_IMODE(path.stat().st_mode), mode)
            self.assertEqual(path.stat().st_uid, os.geteuid())
        self.assertFalse(self.crypto.exists())

    def test_rejects_modes_when_existing_parent_or_files_are_not_private(self) -> None:
        """Given unsafe existing modes; When opening or reading; Then reject without chmod."""
        self.persist("login_pending")
        for path, unsafe, safe in (
            (self.path.parent, 0o750, 0o700), (self.path.parent, 0o1700, 0o700),
            (self.path, 0o640, 0o600), (self.lock, 0o644, 0o600),
        ):
            path.chmod(unsafe)
            try:
                with self.subTest(path=path.name):
                    with (
                        self.assertRaises(MatrixOnboardingError),
                        open_matrix_onboarding(self.path, self.crypto),
                    ):
                        self.fail("unsafe ownership accepted")
                    with self.assertRaises(MatrixOnboardingError):
                        read_matrix_onboarding_state(self.path)
                    self.assertEqual(S_IMODE(path.stat().st_mode), unsafe)
            finally:
                path.chmod(safe)

    def test_rejects_aliases_when_credential_or_lock_has_extra_links(self) -> None:
        """Given symlinked/hardlinked files; When opening or reading; Then reject aliases."""
        self.persist("login_pending")
        for path in (self.path, self.lock):
            saved = self.root / "saved"
            path.rename(saved)
            for symlink in (False, True):
                if symlink:
                    path.symlink_to(saved)
                else:
                    os.link(saved, path)
                try:
                    with self.subTest(path=path.name, symlink=symlink):
                        with (
                            self.assertRaises(MatrixOnboardingError),
                            open_matrix_onboarding(self.path, self.crypto),
                        ):
                            self.fail("file alias accepted")
                        with self.assertRaises(MatrixOnboardingError):
                            read_matrix_onboarding_state(self.path)
                finally:
                    path.unlink()
            saved.rename(path)

    def test_rejects_nonregular_files_when_state_path_is_fifo_or_directory(self) -> None:
        """Given nonregular entries; When opening; Then fail rather than block or replace."""
        self.path.parent.mkdir(mode=0o700)
        for path in (self.path, self.lock):
            if path == self.lock and self.lock.exists():
                self.lock.unlink()
            os.mkfifo(path, 0o600)
            with (
                self.assertRaises(MatrixOnboardingError),
                open_matrix_onboarding(self.path, self.crypto),
            ):
                self.fail("FIFO accepted")
            path.unlink()
            path.mkdir(mode=0o700)
            with (
                self.assertRaises(MatrixOnboardingError),
                open_matrix_onboarding(self.path, self.crypto),
            ):
                self.fail("directory accepted as file")
            path.rmdir()

    def test_rejects_ancestor_symlink_when_credential_path_is_redirected(self) -> None:
        """Given an ancestor symlink; When initializing below it; Then refuse traversal."""
        alias = self.root / "alias"
        alias.symlink_to(self.root, target_is_directory=True)

        with (
            self.assertRaises(MatrixOnboardingError),
            open_matrix_onboarding(alias / "onboarding" / "credentials.json", self.crypto),
        ):
            self.fail("symlink ancestor accepted")

        self.assertFalse(self.path.parent.exists())

    def test_rejects_recovery_when_retained_state_has_lost_its_stable_lock(self) -> None:
        """Given retained state without its lock; When reopening; Then never recreate ownership."""
        self.persist("authenticated")
        self.lock.unlink()
        previous = self.path.read_bytes()

        with (
            self.assertRaises(MatrixOnboardingError),
            open_matrix_onboarding(self.path, self.crypto),
        ):
            self.fail("missing stable lock was recreated")

        self.assertEqual(self.path.read_bytes(), previous)
        self.assertFalse(self.lock.exists())

    def test_rejects_foreign_ownership_when_effective_uid_changes(self) -> None:
        """Given files owned by another effective UID; When opening/reading; Then reject."""
        self.persist("login_pending")

        with patch("os.geteuid", return_value=os.geteuid() + 1):
            with (
                self.assertRaises(MatrixOnboardingError),
                open_matrix_onboarding(self.path, self.crypto),
            ):
                self.fail("foreign state accepted")
            with self.assertRaises(MatrixOnboardingError):
                read_matrix_onboarding_state(self.path)

    def test_rejects_credentials_when_selected_path_is_inside_crypto_directory(self) -> None:
        """Given reserved crypto storage; When placing credentials there; Then create nothing."""
        for path in (self.crypto / "credentials.json", self.crypto / "nested" / "credentials.json",
                     self.root / "matrix" / "nested" / ".." / "credentials.json"):
            with (
                self.subTest(path=path.name), self.assertRaises(MatrixOnboardingError),
                open_matrix_onboarding(path, self.crypto),
            ):
                self.fail("credentials placed inside crypto storage")

        self.assertFalse(self.crypto.exists())

    def test_rejects_read_when_credentials_are_inside_declared_crypto_directory(self) -> None:
        """Given an externally prepared unsafe layout; When run reads; Then refuse it."""
        self.raw_file(self.payload("ready", crypto_store_path=str(self.path.parent)))
        self.lock.touch(mode=0o600)

        with self.assertRaises(MatrixOnboardingError):
            read_matrix_onboarding_state(self.path)

    def test_rejects_use_when_lock_inode_was_replaced(self) -> None:
        """Given an unsupported live lock swap; When publishing; Then detect lost ownership."""
        with open_matrix_onboarding(self.path, self.crypto) as store:
            store.write(self.state())
            self.lock.rename(self.root / "old.lock")
            self.lock.touch(mode=0o600)

            with self.assertRaises(MatrixOnboardingError):
                store.write(self.state("authenticated"))

    def test_rejects_corruption_when_file_changes_while_store_is_owned(self) -> None:
        """Given external corruption after entry; When publishing; Then never overwrite it."""
        with open_matrix_onboarding(self.path, self.crypto) as store:
            store.write(self.state())
            self.path.write_bytes(b"broken-private-token")

            with self.assertRaises(MatrixOnboardingError):
                store.write(self.state("authenticated"))

        self.assertEqual(self.path.read_bytes(), b"broken-private-token")

    def test_rejects_lock_when_sibling_lock_path_is_selected_as_crypto_directory(self) -> None:
        """Given lock and crypto paths overlap; When acquiring; Then create no lock or state."""
        with (
            self.assertRaises(MatrixOnboardingError),
            open_matrix_onboarding(self.path, self.lock),
        ):
            self.fail("lock overlaps crypto directory")

        self.assertFalse(self.path.parent.exists())

    def test_rejects_crypto_path_when_directory_is_a_symlink(self) -> None:
        """Given redirected crypto storage; When acquiring; Then reject before creating state."""
        target = self.root / "actual-crypto"
        target.mkdir(mode=0o700)
        self.crypto.symlink_to(target, target_is_directory=True)

        with (
            self.assertRaises(MatrixOnboardingError),
            open_matrix_onboarding(self.path, self.crypto),
        ):
            self.fail("crypto symlink accepted")

        self.assertFalse(self.path.parent.exists())
