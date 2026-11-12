import sqlite3
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from relay_engine.domain.matrix import MatrixConnection
from relay_engine.infrastructure.matrix_state import create_matrix_state
from relay_engine.infrastructure.matrix_store_api import OlmAccount, OlmDevice


class MatrixFixture(TestCase):
    def setUp(self) -> None:
        self.temporary = TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.path = self.root / "private"
        self.database = self.path / "crypto.db"
        self.connection = MatrixConnection(
            "https://matrix.example.org", "@bot:example.org", "BOT",
            "private-access-token", "private-pickle-key-" * 3,
        )

    def provision(self) -> None:
        with create_matrix_state(self.connection, self.path):
            pass

    def sql(self, statement: str) -> None:
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute(statement)

    def changed(self, **values: str) -> MatrixConnection:
        return replace(self.connection, **values)

    def peer(self) -> OlmDevice:
        account = OlmAccount()
        return OlmDevice("@peer:example.org", "PEER", account.identity_keys)
