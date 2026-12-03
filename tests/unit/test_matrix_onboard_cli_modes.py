import asyncio
import json
import os
import subprocess
import sys
from typing import Literal, assert_never
from unittest import IsolatedAsyncioTestCase, TestCase

from relay_engine.infrastructure.matrix_onboarding_files import read_matrix_credentials
from relay_engine.infrastructure.matrix_room_tofu import read_room_tofu
from relay_engine.infrastructure.matrix_state import open_matrix_state
from tests.manual.matrix_onboard_fixture import onboard_scenario
from tests.manual.matrix_onboard_flows import complete_tofu
from tests.manual.matrix_onboard_process import onboard_process
from tests.manual.matrix_onboard_sas_flows import complete_native, interrupted_sas_resume


class MatrixOnboardColdModeTests(TestCase):
    def test_parses_selector_when_sdk_and_config_are_unavailable(self) -> None:
        """Given no site packages; When parsing each mode; Then retain explicit versus omitted."""
        for flags, expected in (((), None), (("--trust-mode", "sas"), "sas"),
                                (("--trust-mode", "tofu"), "tofu")):
            with self.subTest(flags=flags):
                code = (
                    "import json,sys; "
                    "from relay_engine.cli_arguments import Arguments, build_parser; "
                    "args=build_parser().parse_args(sys.argv[1:], namespace=Arguments()); "
                    "assert 'nio' not in sys.modules; print(json.dumps(args.trust_mode))"
                )

                result = subprocess.run(
                    (sys.executable, "-S", "-c", code, "matrix", "login", "-c", "unused", *flags),
                    env={**os.environ, "PYTHONPATH": "src", "PYTHONDONTWRITEBYTECODE": "1"},
                    text=True, capture_output=True, timeout=10,
                )

                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(result.stdout), expected)

    def test_rejects_flags_when_migration_requests_sas_or_has_no_resume(self) -> None:
        """Given invalid combinations; When running cold CLI; Then usage fails before imports."""
        for flags in (("--migrate-tofu",), ("--resume", "--migrate-tofu", "--trust-mode", "sas"),
                      ("--trust-mode", "unknown")):
            with self.subTest(flags=flags):
                result = subprocess.run(
                    (sys.executable, "-S", "-m", "relay_engine", "matrix", "login",
                     "-c", "unused", *flags),
                    env={**os.environ, "PYTHONPATH": "src", "PYTHONDONTWRITEBYTECODE": "1"},
                    text=True, capture_output=True, timeout=10,
                )

                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertNotIn("Traceback", result.stderr)


class MatrixOnboardModePtyTests(IsolatedAsyncioTestCase):
    async def test_preserves_files_when_explicit_resume_mode_conflicts(self) -> None:
        """Given either mode ready; When CLI mode conflicts; Then no file/network change."""
        modes: tuple[Literal["sas", "tofu"], ...] = ("sas", "tofu")
        for mode in modes:
            with self.subTest(mode=mode):
                async with onboard_scenario() as fixture:
                    match mode:
                        case "sas":
                            ready = await complete_native(fixture, fixture.peers)
                            opposite: Literal["sas", "tofu"] = "tofu"
                        case "tofu":
                            ready = await complete_tofu(fixture)
                            opposite = "sas"
                        case unreachable:
                            assert_never(unreachable)
                    before = fixture.credentials.read_bytes(), fixture.credentials.stat().st_ino
                    inode = (fixture.crypto / "crypto.db").stat().st_ino
                    count = fixture.server.request_count

                    async with onboard_process(
                        fixture.arguments(resume=True, trust_mode=opposite), fixture.environment(),
                    ) as child:
                        self.assertEqual(await child.finish(), 1)
                        fixture.assert_private_output(child)

                    self.assertEqual((fixture.credentials.read_bytes(),
                                      fixture.credentials.stat().st_ino), before)
                    self.assertEqual(read_matrix_credentials(fixture.credentials), ready)
                    self.assertEqual((fixture.crypto / "crypto.db").stat().st_ino, inode)
                    self.assertEqual(fixture.server.request_count, count)

    async def test_completes_sas_when_fresh_cli_omits_mode_and_resume_infers_v1(self) -> None:
        """Given real TLS/native peers; When no flag is supplied; Then v1 needs full native SAS."""
        async with onboard_scenario(peers=2) as fixture:
            tasks: list[asyncio.Task[None]] = []
            async with onboard_process(
                fixture.arguments(trust_mode=None), fixture.environment(),
            ) as child:
                try:
                    await fixture.login(child)
                    for peer in fixture.peers:
                        tasks.append(await fixture.comparison(child, peer))
                        child.send("yes\n")
                    self.assertEqual(await child.finish(), 0)
                    await asyncio.gather(*tasks)
                    fixture.assert_private_output(child)
                finally:
                    for task in tasks:
                        task.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)
            ready = read_matrix_credentials(fixture.credentials)
            self.assertEqual(ready.schema_version, 1)
            inode = (fixture.crypto / "crypto.db").stat().st_ino
            with open_matrix_state(ready.connection(), fixture.crypto) as state:
                identity = state.identity
                self.assertIsNone(read_room_tofu(state.attach_store(), ready.room_id))
            records = tuple(fixture.server.verification_records)

            async with onboard_process(
                fixture.arguments(resume=True, trust_mode=None), fixture.environment(),
            ) as resumed:
                self.assertEqual(await resumed.finish(), 0)
                fixture.assert_private_output(resumed)

            self.assertEqual(read_matrix_credentials(fixture.credentials), ready)
            self.assertEqual(tuple(fixture.server.verification_records), records)
            self.assertEqual((fixture.crypto / "crypto.db").stat().st_ino, inode)
            with open_matrix_state(ready.connection(), fixture.crypto) as state:
                self.assertEqual(state.identity, identity)
            self.assertEqual(fixture.server.login_count, 1)
            fixture.assert_passive()

    async def test_completes_tofu_when_explicit_and_resume_infers_v2(self) -> None:
        """Given idle peers; When explicit TOFU then omitted-mode resume run; Then no SAS occurs."""
        async with onboard_scenario(peers=2) as fixture:
            ready = await complete_tofu(fixture)
            inode = (fixture.crypto / "crypto.db").stat().st_ino
            with open_matrix_state(ready.connection(), fixture.crypto) as state:
                baseline = read_room_tofu(state.attach_store(), ready.room_id)
                self.assertIsNotNone(baseline)

            async with onboard_process(
                fixture.arguments(resume=True, trust_mode=None), fixture.environment(),
            ) as resumed:
                self.assertEqual(await resumed.finish(), 0)
                fixture.assert_private_output(resumed)

            self.assertEqual(read_matrix_credentials(fixture.credentials), ready)
            self.assertEqual(ready.schema_version, 2)
            self.assertEqual((fixture.crypto / "crypto.db").stat().st_ino, inode)
            with open_matrix_state(ready.connection(), fixture.crypto) as state:
                self.assertEqual(read_room_tofu(state.attach_store(), ready.room_id), baseline)
            self.assertFalse(fixture.server.verification_records)
            fixture.assert_passive()

    async def test_completes_sas_when_explicit_and_interrupted_resume_keeps_identity(self) -> None:
        """Given explicit SAS and interrupted native trust; When resuming; Then keep v1/store."""
        async with onboard_scenario(peers=2) as fixture:
            ready = await interrupted_sas_resume(fixture)

            self.assertEqual(ready.schema_version, 1)
            self.assertEqual(await complete_native(fixture, (), resume=True), ready)
