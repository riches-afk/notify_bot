import asyncio
import json
from dataclasses import asdict, dataclass

from tests.manual.cli_process import PythonChild
from tests.manual.matrix_managed_fixture import MATRIX_CLIENT_ID
from tests.manual.matrix_nio import RoomMessageText
from tests.manual.matrix_peer import matrix_peer
from tests.manual.matrix_state import MatrixFault
from tests.manual.phase7_control_io import JSON_RECORD, rows, succeeded
from tests.manual.proxy_cli_fixture import (
    BODY,
    DOMAIN,
    PASSWORD_ENV,
    USER_ENV,
    ProxyCliFixture,
    proxy_cli_fixture,
)


@dataclass(frozen=True, slots=True)
class ProxyCliReport:
    source_connects: int
    matrix_connects: int
    phase_connections: tuple[int, ...]
    decrypted: int
    succeeded: int
    attempts: int
    signals_sent: int
    offline_commands: int


def matrix_phase(fixture: ProxyCliFixture, before: int) -> int:
    records = fixture.proxy.requests[before:]
    assert records, "matrix_phase_bypassed_proxy"
    assert all(record.host == "127.0.0.1" and record.port == fixture.matrix_port
               for record in records), "matrix_phase_destination"
    assert fixture.proxy.auth_failures == 0, "matrix_phase_authentication"
    return len(records)


async def wait_delivery(fixture: ProxyCliFixture, child: PythonChild) -> None:
    gate = fixture.server.faults["room_send"]
    async with asyncio.timeout(15):
        while not (gate.finished.is_set() and succeeded(fixture.database, 1)):
            assert child.returncode is None, "runtime_exited_before_delivery"
            try:
                async with asyncio.timeout(0.05):
                    await child.wait()
            except TimeoutError:
                continue
            assert child.returncode is None, "runtime_exited_before_delivery"


def durable_delivery(fixture: ProxyCliFixture) -> None:
    assert rows(fixture.database, "SELECT config_hash, rules_json FROM routing_snapshots") == (
        (fixture.snapshot.config_hash, fixture.snapshot.rules_json),
    ), "original_routing_snapshot"
    assert rows(fixture.database, "SELECT source_id, external_id, route_config_hash, status "
                "FROM incoming_events") == (
        ("stream", "proxy-event-1", fixture.snapshot.config_hash, "routed"),
    ), "original_source_event"
    assert rows(fixture.database, "SELECT d.route_id, d.target_id, d.client_id, d.status, "
                "d.attempts, a.attempt_no, a.outcome, a.error_code, "
                "a.finished_at_ms IS NOT NULL FROM deliveries d "
                "JOIN delivery_attempts a ON a.delivery_id=d.id") == (
        ("forward", "room", MATRIX_CLIENT_ID, "succeeded", 1, 1, "success", None, 1),
    ), "one_settled_delivery_attempt"
    assert rows(fixture.database, "SELECT COUNT(*) FROM dead_letters") == ((0,),), "unexpected_dlq"


async def offline_commands(fixture: ProxyCliFixture) -> int:
    environment = {key: value for key, value in fixture.environment.items()
                   if key not in (USER_ENV, PASSWORD_ENV)}
    before = fixture.proxy.connection_count, fixture.server.request_count
    inspected = await fixture.matrix("inspect", environment=environment)
    assert inspected.returncode == 0, "offline_inspect_requires_proxy_secrets"
    untrusted = await fixture.matrix(
        "untrust", "--user-id", "@receiver:fixture.invalid", "--device-id", "RECEIVER",
        environment=environment,
    )
    assert untrusted.returncode == 0, "offline_untrust_requires_proxy_secrets"
    assert JSON_RECORD.validate_json(untrusted.stdout)["result"] == "revoked", "untrust_result"
    credentials = fixture.layout.credential_path(MATRIX_CLIENT_ID)
    retained = credentials.read_bytes()
    credentials.write_text("{}", encoding="ascii")
    try:
        absent = await fixture.matrix("inspect", environment=environment)
        assert absent.returncode == 1, "offline_inspect_skips_ready_requirements"
    finally:
        credentials.write_bytes(retained)
    assert (fixture.proxy.connection_count, fixture.server.request_count) == before, (
        "offline_network"
    )
    return 3


async def run_proxy_cli_scenario() -> ProxyCliReport:
    async with asyncio.timeout(50), proxy_cli_fixture() as fixture:
        provisioned = await fixture.matrix("provision", "--target-id", "room", "--resume")
        assert provisioned.returncode == 0, "provision_cli"
        phases = [matrix_phase(fixture, 0)]
        assert not fixture.database.exists(), "operator_created_inbox"
        identity = fixture.server.provision("receiver", "RECEIVER")
        async with matrix_peer(fixture.server, identity, fixture.root / "receiver") as peer:
            before = fixture.proxy.connection_count
            trusted = await fixture.matrix(
                "trust", "--target-id", "room", "--user-id", identity.user_id,
                "--device-id", identity.device_id, "--ed25519", peer.identity_keys["ed25519"],
                "--curve25519", peer.identity_keys["curve25519"],
            )
            assert trusted.returncode == 0, "trust_cli"
            trust_report = JSON_RECORD.validate_json(trusted.stdout)
            assert trust_report["pin"] == "active" and trust_report["sdk_trust"] == "verified"
            phases.append(matrix_phase(fixture, before))
            before = fixture.proxy.connection_count
            listed = await fixture.matrix("devices", "--target-id", "room")
            assert listed.returncode == 0, "devices_cli"
            phases.append(matrix_phase(fixture, before))
            fixture.server.faults["room_send"] = MatrixFault()
            before = fixture.proxy.connection_count
            async with fixture.daemon() as child:
                await wait_delivery(fixture, child)
                durable_delivery(fixture)
                synced = await peer.full_sync()
                events = synced.rooms.join[fixture.server.room_id].timeline.events
                assert len(events) == 1, "independent_receiver_event_count"
                event = events[0]
                assert isinstance(event, RoomMessageText), "independent_receiver_type"
                assert event.decrypted and event.body == BODY, "independent_receiver_decryption"
                assert peer.room_key_count == 1, "independent_receiver_room_key"
                records = fixture.proxy.requests[before:]
                source = tuple(record for record in records if record.port == fixture.source_port)
                matrix = tuple(record for record in records if record.port == fixture.matrix_port)
                assert len(source) == 1 and source[0].host == DOMAIN and source[0].atyp == 3
                assert matrix and all(record.host == "127.0.0.1" for record in matrix)
                assert len(source) + len(matrix) == len(records), "unexpected_proxy_destination"
                assert fixture.feed.sent.is_set() and fixture.feed.connections == 1
                assert fixture.proxy.auth_failures == 0, "runtime_authentication"
                assert not any(record.kind == "plaintext_room" for record in fixture.server.records)
            phases.append(len(records))
            durable_delivery(fixture)
            offline = await offline_commands(fixture)
        report = ProxyCliReport(len(source), len(matrix), tuple(phases), 1, 1, 1,
                                child.signals_sent, offline)
    assert fixture.proxy.closed and fixture.proxy.active_connections == 0, "proxy_shutdown"
    assert fixture.server.closed and fixture.server.active_handlers == 0, "matrix_shutdown"
    assert not fixture.root.exists(), "owned_temporary_resources"
    return report


def main() -> None:
    try:
        report = asyncio.run(run_proxy_cli_scenario())
    except (AssertionError, TimeoutError):
        print(json.dumps({"result": "failed", "code": "proxy_cli_scenario"}))
        raise SystemExit(1) from None
    print(json.dumps(asdict(report), sort_keys=True))


if __name__ == "__main__":
    main()
