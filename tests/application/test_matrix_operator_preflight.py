import json
import sqlite3
from contextlib import closing
from dataclasses import replace
from unittest.mock import patch

import anyio
from aiohttp import web
from pydantic import JsonValue

from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.infrastructure.config_schema import RelayConfig
from relay_engine.infrastructure.matrix_store_api import OlmAccount
from tests.application.matrix_operator_fixture import MatrixOperatorFixture
from tests.infrastructure.matrix_provision_fixture import MatrixProvisionBackendFixture
from tests.manual.matrix_peer import matrix_peer
from tests.manual.matrix_state import MatrixFault, MatrixIdentity
from tests.manual.matrix_wire import KeyUpload

DEBUG_LAUNCH = """
import logging
import runpy
logging.basicConfig(level=logging.DEBUG)
runpy.run_module('relay_engine', run_name='__main__')
"""
class MatrixOperatorPreflightTests(MatrixProvisionBackendFixture):
    async def test_authenticates_other_devices_when_proving_current_device_absence(self) -> None:
        """Given invalid sibling signature; When probing absence; Then never create native keys."""
        sibling = self.server.provision("sender", "OTHER")
        async with matrix_peer(self.server, sibling, self.root / "sibling"):
            pair = (sibling.user_id, sibling.device_id)
            self.server.device_keys[pair] = self.server.device_keys[pair].model_copy(update={
                "signatures": {sibling.user_id: {"ed25519:OTHER": "private-signature-canary"}},
            })
            with (patch("relay_engine.infrastructure.matrix_state.OlmAccount",
                        side_effect=AssertionError("native account creation forbidden")),
                  self.assertRaises(MatrixSessionError) as raised):
                await self.backend()
        self.assertEqual(raised.exception.category, "permanent")
        self.assertNotIn("private-signature-canary", str(raised.exception))
        self.assertFalse(self.path.exists())

    async def test_creates_identity_when_only_valid_sibling_devices_exist(self) -> None:
        """Given signed sibling keys; When selected device is absent; Then provision normally."""
        sibling = self.server.provision("sender", "OTHER")
        async with matrix_peer(self.server, sibling, self.root / "sibling"):
            report = await self.backend()
        self.assertEqual(report.state, "shared")
        self.assert_no_sends()

    async def test_rejects_absence_when_explicit_remote_map_or_failures_is_invalid(self) -> None:
        """Given ambiguous absence responses; When provisioning; Then refuse before native keys."""
        responses: tuple[dict[str, JsonValue], ...] = (
            {"device_keys": {}, "failures": {}},
            {"device_keys": {self.identity.user_id: {}}, "failures": {"server": {}}},
            {"device_keys": {self.identity.user_id: {}}},
        )
        for response in responses:
            async def query(
                request: web.Request, response: dict[str, JsonValue] = response,
            ) -> web.Response:
                return web.json_response(response)

            with (patch.object(self.server.keys, "query", query),
                  patch("relay_engine.infrastructure.matrix_state.OlmAccount",
                        side_effect=AssertionError("native account creation forbidden")),
                  self.assertRaises(MatrixSessionError) as raised):
                await self.backend()
            self.assertEqual(raised.exception.category, "permanent")
            self.assertFalse(self.path.exists())

    async def test_preserves_local_identity_when_foreign_keys_appear_after_absence(self) -> None:
        """Given a publication race; When post-create query sees foreign keys; Then never upload."""
        async with matrix_peer(self.server, self.identity, self.root / "foreign"):
            pair = (self.identity.user_id, self.identity.device_id)
            foreign = self.server.device_keys.pop(pair)
            original = self.server.keys.query
            count = 0

            async def query(request: web.Request) -> web.Response:
                nonlocal count
                count += 1
                response = await original(request)
                if count == 1:
                    self.server.device_keys[pair] = foreign
                return response

            self.server.records.clear()
            with (patch.object(self.server.keys, "query", query),
                  self.assertRaises(MatrixSessionError) as raised):
                await self.backend()
        self.assertEqual(raised.exception.category, "permanent")
        self.assertTrue((self.path / "crypto.db").exists())
        self.assertNotIn("upload", [record.kind for record in self.server.records])
        self.assertNotEqual(self.local_keys()[0], foreign.keys["ed25519:SENDER"])

    async def test_persists_native_keys_when_upload_is_entered(self) -> None:
        """Given guarded upload; When HTTP receives keys; Then account and OTK already persist."""
        original = self.server.keys.upload
        observed: list[bool] = []

        async def upload(request: web.Request, identity: MatrixIdentity) -> web.Response:
            payload = KeyUpload.model_validate_json(await request.read())
            with closing(sqlite3.connect(self.path / "crypto.db")) as database:
                raw = database.execute("SELECT account FROM accounts").fetchone()[0]
            account = OlmAccount.from_pickle(raw, self.connection.pickle_key)
            assert payload.device_keys is not None
            observed.append(account.identity_keys["ed25519"] ==
                            payload.device_keys.keys["ed25519:SENDER"] and
                            len(account.one_time_keys["curve25519"]) == len(payload.one_time_keys))
            return await original(request, identity)

        with patch.object(self.server.keys, "upload", upload):
            await self.backend()
        self.assertEqual(observed, [True])

    async def test_bounds_network_when_bootstrap_whoami_stalls(self) -> None:
        """Given stalled HTTP; When overall deadline expires; Then fail once with no local state."""
        self.settings = replace(self.settings, options=self.settings.options.model_copy(update={
            "timeout_seconds": 2,
        }))
        fault = MatrixFault(hold=True)
        self.server.faults["whoami"] = fault
        with self.assertRaises(MatrixSessionError) as raised:
            try:
                await self.backend()
            finally:
                fault.release.set()
        with anyio.fail_after(3):
            await fault.finished.wait()
        self.assertEqual(raised.exception.category, "transient")
        self.assertFalse(self.path.exists())
        self.assertEqual([record.kind for record in self.server.records], ["whoami"])


class MatrixManagedPreflightTests(MatrixOperatorFixture):
    async def test_emits_no_private_debug_logs_when_using_real_sdk_and_sqlite(self) -> None:
        """Given DEBUG logging; When real CLI provisions; Then SDK and SQL stay scoped/redacted."""
        result = await self.invoke(
            "provision", "--target-id", "room", "--resume", launch=DEBUG_LAUNCH,
        )
        self.assertEqual(result.code, 0, result.stdout + result.stderr)
        for forbidden in ("INSERT", "SELECT", "device_keys", "one_time_keys", "Authorization"):
            self.assertNotIn(forbidden, result.stderr)
        self.assert_no_sends()

    async def test_refuses_preflight_when_target_belongs_to_another_client(self) -> None:
        """Given another client's target; When provisioning; Then no HTTP or state is created."""
        before = {path.name: path.read_bytes() for path in self.path.iterdir()}
        result = await self.invoke("provision", "--target-id", "other", "--resume")
        self.assertEqual(result.code, 1)
        self.assertEqual(self.server.request_count, 0)
        self.assertEqual({path.name: path.read_bytes() for path in self.path.iterdir()}, before)

    async def test_refuses_selected_options_when_schema_has_unknown_keys(self) -> None:
        """Given unknown Matrix wire option; When inspecting; Then fail without network/state."""
        config = RelayConfig.model_validate_json(self.config.read_bytes())
        client = config.clients[0].model_copy(update={"options": {
            **config.clients[0].options, "allow_unverified": True,
        }})
        config = config.model_copy(update={"clients": (client, *config.clients[1:])})
        self.config.write_text(config.model_dump_json(), encoding="utf-8")
        before = {path.name: path.read_bytes() for path in self.path.iterdir()}
        result = await self.invoke("inspect")
        self.assertEqual(result.code, 1)
        self.assertEqual(self.server.request_count, 0)
        self.assertEqual({path.name: path.read_bytes() for path in self.path.iterdir()}, before)

    async def test_inspection_leaves_files_unchanged_when_existing_state_is_valid(self) -> None:
        """Given quiescent state; When inspecting; Then no SQLite/identity files are changed."""
        await self.provision()
        before = {path.name: path.read_bytes() for path in self.path.iterdir()}
        result = await self.invoke("inspect")
        self.assertEqual(result.code, 0)
        self.assertEqual({path.name: path.read_bytes() for path in self.path.iterdir()}, before)
        self.assertEqual(json.loads(result.stdout)["state"], "shared")
