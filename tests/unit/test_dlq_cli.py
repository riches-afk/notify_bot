import asyncio
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from uuid import uuid4

from pydantic import TypeAdapter

from relay_engine.domain.models import JsonValue
from relay_engine.infrastructure.config_schema import ProcessorConfig
from tests.application.dlq_application_fixture import DlqApplicationFixture
from tests.unit.config_fixture import MINIMAL

ROOT = Path(__file__).resolve().parents[2]


def invoke(
    arguments: tuple[str, ...], *, sdk_blocked: bool = False,
) -> subprocess.CompletedProcess[str]:
    launch = ("-c", "import sys; sys.modules['apprise']=None; "
              "from relay_engine.cli import main; raise SystemExit(main(sys.argv[1:]))")
    return subprocess.run(
        [sys.executable, *(launch if sdk_blocked else ("-m", "relay_engine")), *arguments],
        cwd=ROOT, env={**os.environ, "PYTHONPATH": str(ROOT / "src"),
                       "TELEGRAM_APPRISE_URL": "synthetic"},
        capture_output=True, text=True, check=False, timeout=10,
    )


class DlqCliTests(TestCase):
    def test_fails_safely_when_database_is_missing_without_creating_it(self) -> None:
        """Given base config and no DB; When listing; Then fail safely without creating storage."""
        with TemporaryDirectory() as directory:
            database = Path(directory) / "synthetic-secret.db"
            config = Path(directory) / "relay.yaml"
            config.write_text(
                f"schema_version: 1\nstorage: {{sqlite_path: '{database}'}}\n", encoding="utf-8",
            )

            for arguments in (("list",), ("show", "unknown"), ("requeue", "unknown")):

                result = invoke(("dlq", *arguments, "-c", str(config)))

                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertFalse(database.exists())
                self.assertNotIn("synthetic-secret", result.stdout + result.stderr)
                self.assertNotIn("Traceback", result.stderr)

    def test_reports_usage_when_arguments_or_limit_are_invalid(self) -> None:
        """Given incomplete commands; When parsing; Then report usage exit 2."""
        cases = (
            ("dlq",), ("dlq", "list"), ("dlq", "show", "-c", "unused.yaml"),
            ("dlq", "requeue", "letter"),
            *(("dlq", "list", "-c", "unused.yaml", "--limit", value)
              for value in ("0", "1001", "not-an-integer")),
        )
        for arguments in cases:
            with self.subTest(arguments=arguments):

                result = invoke(arguments)

                self.assertEqual(result.returncode, 2)
                self.assertIn("usage:", result.stderr)

    def test_fails_safely_when_base_configuration_is_invalid(self) -> None:
        """Given malformed configuration; When inspecting; Then omit values and traceback."""
        with TemporaryDirectory() as directory:
            config = Path(directory) / "relay.yaml"
            for content in ("[synthetic-secret", "schema_version: synthetic-secret\n"):
                config.write_text(content, encoding="utf-8")

                result = invoke(("dlq", "list", "-c", str(config)))

                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertNotIn("synthetic-secret", result.stdout + result.stderr)
                self.assertNotIn("Traceback", result.stderr)

    def test_checks_config_when_sdk_import_is_blocked(self) -> None:
        """Given blocked SDK and valid config; When checking; Then preserve cold behavior."""
        with TemporaryDirectory() as directory:
            config = Path(directory) / "relay.yaml"
            config.write_text(MINIMAL, encoding="utf-8")

            result = invoke(("config", "check", "-c", str(config)), sdk_blocked=True)

            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("configuration valid", result.stdout)

    def test_shows_help_when_sdk_import_is_blocked(self) -> None:
        """Given blocked SDK; When help is requested; Then preserve command discovery."""
        for arguments in (("--help",), ("config", "check", "--help"),
                          ("dlq", "list", "--help"), ("dlq", "show", "--help"),
                          ("dlq", "requeue", "--help")):

            result = invoke(arguments, sdk_blocked=True)

            self.assertEqual(result.returncode, 0, result.stderr)


class DlqReadCliTests(DlqApplicationFixture):
    async def test_reads_both_origins_when_sdk_plugins_and_secrets_are_unavailable(self) -> None:
        """Given unknown plugins and blocked SDK/secrets; When listing; Then read without writes."""
        self.config = self.config.model_copy(update={"routes": (
            self.config.routes[0].model_copy(update={
                "processors": (ProcessorConfig(plugin="unknown_processor"),),
            }),
        )})
        self.write_config()
        self.sql("UPDATE dead_letters SET error_summary='synthetic-secret'")
        before = self.state(), self.rows("SELECT * FROM sqlite_schema")

        code, output, error = await self.invoke(
            ("dlq", "list", "-c", str(self.config_path)), blocked=True,
        )

        self.assertEqual((code, error), (0, ""))
        letters = TypeAdapter(list[dict[str, JsonValue]]).validate_json(output)
        self.assertEqual([letter["origin_kind"] for letter in letters], ["delivery", "routing"])
        self.assertNotIn("synthetic-secret", output)
        self.assertEqual((self.state(), self.rows("SELECT * FROM sqlite_schema")), before)

    async def test_shows_only_safe_history_when_stored_summaries_contain_secrets(self) -> None:
        """Given sensitive raw stored summaries; When showing; Then emit computed safe fields."""
        self.sql("UPDATE dead_letters SET error_summary='synthetic-secret';"
                 "UPDATE delivery_attempts SET error_summary='synthetic-secret';")

        code, output, error = await self.invoke(
            ("dlq", "show", "-c", str(self.config_path), self.delivery_id), blocked=True,
        )

        self.assertEqual((code, error), (0, ""))
        detail = TypeAdapter(dict[str, JsonValue]).validate_json(output)
        self.assertEqual((detail["total_attempts"], detail["latest_attempt_count"]), (6, 6))
        self.assertEqual(detail["origin_status"], "dead")
        self.assertEqual(detail["error_summary"], "delivery timed out; outcome is unknown")
        for forbidden in ("synthetic-secret", "private", "url_env", "claim_token", "content",
                          "destination", "remote_message_id", "B_URL"):
            self.assertNotIn(forbidden, output)

    async def test_bounds_history_when_more_than_one_hundred_attempts_exist(self) -> None:
        """Given 105 lifetime attempts; When showing; Then expose latest 100 and omitted count."""
        with closing(sqlite3.connect(self.path, isolation_level=None)) as connection:
            connection.executemany(
                "INSERT INTO delivery_attempts (delivery_id,attempt_no,claim_token,started_at_ms,"
                "finished_at_ms,outcome,error_code,error_summary) VALUES (?,?,?,1,2,'unknown',"
                "'send_timeout','synthetic-secret')",
                ((self.failed_id, number, "private") for number in range(7, 106)),
            )

        code, output, error = await self.invoke(
            ("dlq", "show", "-c", str(self.config_path), self.delivery_id), blocked=True,
        )

        self.assertEqual((code, error), (0, ""))
        detail = TypeAdapter(dict[str, JsonValue]).validate_json(output)
        self.assertEqual((detail["total_attempts"], detail["latest_attempt_count"],
                          detail["omitted_attempts"], detail["attempts_truncated"]),
                         (105, 100, 5, True))
        attempts = detail["attempts"]
        assert isinstance(attempts, list)
        self.assertEqual(len(attempts), 100)
        newest, oldest = attempts[0], attempts[-1]
        assert isinstance(newest, dict) and isinstance(oldest, dict)
        self.assertEqual((newest["attempt_no"], oldest["attempt_no"]), (105, 6))
        self.assertNotIn("synthetic-secret", output)

    async def test_lists_all_states_when_a_letter_has_already_been_requeued(self) -> None:
        """Given one open/one requeued letter; When listing; Then include both states."""
        await self.requeue(self.delivery_id)

        code, output, error = await self.invoke(
            ("dlq", "list", "-c", str(self.config_path), "--limit", "1000"), blocked=True,
        )

        self.assertEqual((code, error), (0, ""))
        letters = TypeAdapter(list[dict[str, JsonValue]]).validate_json(output)
        self.assertCountEqual([letter["state"] for letter in letters], ["open", "requeued"])

    async def test_observes_later_commits_when_live_wal_writer_remains_open(self) -> None:
        """Given live WAL and later commit; When listing with limit 1; Then see newest row."""
        identity = str(uuid4())
        self.assertTrue(await asyncio.to_thread(Path(f"{self.path}-wal").exists))
        self.sql(f"INSERT INTO dead_letters VALUES ('{identity}', 'delivery', '{uuid4()}',"
                 "'send_unknown','synthetic-secret',1800000000000,NULL,0,'open')")

        code, output, error = await self.invoke(
            ("dlq", "list", "-c", str(self.config_path), "--limit", "1"), blocked=True,
        )

        self.assertEqual((code, error), (0, ""))
        letters = TypeAdapter(list[dict[str, JsonValue]]).validate_json(output)
        self.assertEqual([letter["id"] for letter in letters], [identity])

    async def test_exposes_orphan_when_showing_but_requeue_conflicts(self) -> None:
        """Given orphan origins; When showing and requesting requeue; Then report safe absence."""
        self.sql("DELETE FROM deliveries; DELETE FROM incoming_events")
        before = self.state()
        for identity in (self.routing_id, self.delivery_id):

            code, output, error = await self.invoke(
                ("dlq", "show", "-c", str(self.config_path), identity), blocked=True,
            )

            self.assertEqual((code, error), (0, ""))
            detail = TypeAdapter(dict[str, JsonValue]).validate_json(output)
            self.assertIsNone(detail["origin_status"])
            code, output, error = await self.invoke(
                ("dlq", "requeue", "-c", str(self.config_path), identity), blocked=True,
            )
            self.assertEqual((code, error), (1, ""))
            self.assertEqual(TypeAdapter(dict[str, str]).validate_json(output),
                             {"result": "conflict"})
        self.assertEqual(self.state(), before)

    async def test_reports_not_found_when_untrusted_id_has_no_record(self) -> None:
        """Given unknown IDs beside real letters; When show/requeue; Then no leaks or writes."""
        with closing(sqlite3.connect(self.path)) as connection:
            before = tuple(connection.iterdump())
        identities = (
            "synthetic-secret",
            "synthetic-secret'",
            "synthetic-secret' OR '1'='1",
            "synthetic-secret' OR 1=1 --",
            "synthetic-secret'; DELETE FROM dead_letters; --",
        )
        for command in ("show", "requeue"):
            for identity in identities:
                with self.subTest(command=command, identity=identity):

                    code, output, error = await self.invoke(
                        ("dlq", command, "-c", str(self.config_path), identity), blocked=True,
                    )

                    self.assertEqual((code, error), (1, ""))
                    self.assertEqual(TypeAdapter(dict[str, str]).validate_json(output),
                                     {"result": "not_found"})
                    self.assertNotIn(identity, output + error)
                    with closing(sqlite3.connect(self.path)) as connection:
                        self.assertEqual(tuple(connection.iterdump()), before)

    async def test_preserves_unknown_schema_when_read_or_admin_is_requested(self) -> None:
        """Given unknown migration version; When invoking operators; Then reject without writes."""
        self.sql("UPDATE schema_migrations SET version=2")
        before = self.state(), self.rows("SELECT * FROM sqlite_schema")
        for arguments in (("list",), ("show", self.delivery_id), ("requeue", self.delivery_id)):

            code, output, error = await self.invoke(
                ("dlq", *arguments, "-c", str(self.config_path)), blocked=True,
            )

            self.assertEqual(code, 1)
            self.assertEqual(output, "")
            self.assertIn("schema", error)
            self.assertNotIn("Traceback", error)
        self.assertEqual((self.state(), self.rows("SELECT * FROM sqlite_schema")), before)
