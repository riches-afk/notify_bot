import os
import subprocess
import sys
from pathlib import Path

from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.infrastructure.matrix_state import open_matrix_state
from tests.infrastructure.matrix_fixture import MatrixFixture

_CRASH_SCRIPT = """import os, sys
from pathlib import Path
from unittest.mock import patch
from relay_engine.domain.matrix import MatrixConnection
from relay_engine.infrastructure.matrix_state import create_matrix_state
connection = MatrixConnection('https://matrix.example.org', '@bot:example.org', 'BOT',
    'private-access-token', 'private-pickle-key-' * 3)
if sys.argv[2] == 'partial':
    with patch('relay_engine.infrastructure.matrix_store.GuardedMatrixStore.save_account',
               side_effect=lambda account: os._exit(0)):
        create_matrix_state(connection, Path(sys.argv[1]))
state = create_matrix_state(connection, Path(sys.argv[1]))
store = state.attach_store()
if sys.argv[2] == 'unsupported':
    store.database.connection().execute('UPDATE storeversion SET version=99')
print(state.identity.ed25519, state.identity.curve25519, flush=True)
os._exit(0)
"""


class MatrixStateWalTests(MatrixFixture):
    def crash_creator(self, mode: str) -> tuple[str, ...]:
        process = subprocess.run(
            [sys.executable, "-c", _CRASH_SCRIPT, str(self.path), mode],
            env=os.environ | {"PYTHONPATH": str(Path("src").absolute())},
            check=True, capture_output=True, text=True, timeout=10,
        )
        return tuple(process.stdout.split())

    def test_resumes_same_identity_when_creator_exits_with_committed_wal(self) -> None:
        """Given process-exit WAL; When reopening; Then observe keys without resetting them."""
        expected = self.crash_creator("complete")
        self.assertTrue(Path(f"{self.database}-wal").exists())
        with open_matrix_state(self.connection, self.path) as state:
            self.assertEqual((state.identity.ed25519, state.identity.curve25519), expected)
            store = state.attach_store()
            self.assertFalse(store.load_account().shared)

    def test_refuses_without_checkpoint_when_unsupported_version_is_in_wal(self) -> None:
        """Given invalid WAL; When preflight runs; Then never checkpoint or change DB/WAL."""
        self.crash_creator("unsupported")
        wal = Path(f"{self.database}-wal")
        before = (self.database.read_bytes(), wal.read_bytes())
        with self.assertRaises(MatrixSessionError):
            open_matrix_state(self.connection, self.path)
        self.assertEqual((self.database.read_bytes(), wal.read_bytes()), before)

    def test_refuses_when_real_process_exits_before_identity_commit(self) -> None:
        """Given process death during local creation; When runtime opens; Then never create keys."""
        self.crash_creator("partial")
        with self.assertRaises(MatrixSessionError):
            open_matrix_state(self.connection, self.path)

    def test_refuses_when_wal_has_no_existing_shared_memory_file(self) -> None:
        """Given incomplete WAL companions; When opening; Then never create missing sidecars."""
        self.crash_creator("complete")
        Path(f"{self.database}-shm").unlink()
        before = tuple(self.path.iterdir())
        with self.assertRaises(MatrixSessionError):
            open_matrix_state(self.connection, self.path)
        self.assertEqual(tuple(self.path.iterdir()), before)
