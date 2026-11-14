import os
from hashlib import sha256

from relay_engine.application.matrix_credentials import matrix_credentials_environment
from relay_engine.clients.matrix_factory import MatrixClientFactory
from relay_engine.domain.matrix import MatrixConnection
from relay_engine.domain.matrix_options import MatrixOptions
from relay_engine.domain.models import DeliveryRequest, TextContent
from relay_engine.infrastructure.matrix_onboarding_files import read_matrix_credentials
from relay_engine.infrastructure.matrix_session import NioMatrixSession
from relay_engine.infrastructure.matrix_state import open_matrix_state
from relay_engine.infrastructure.secrets import SecretResolver
from tests.manual.matrix_nio import RoomMessageText
from tests.manual.matrix_onboard_fixture import OnboardScenario


async def engine_handoff(fixture: OnboardScenario) -> str:
    ready = read_matrix_credentials(fixture.credentials)
    connection = ready.connection()
    with open_matrix_state(connection, fixture.crypto) as state:
        identity = state.identity
    inode = (fixture.crypto / "crypto.db").stat().st_ino
    ambient = dict(os.environ)
    environment = matrix_credentials_environment(fixture.config_path, fixture.credentials)
    assert dict(os.environ) == ambient

    def session(options: MatrixOptions, connection: MatrixConnection) -> NioMatrixSession:
        assert connection == ready.connection()
        assert os.path.abspath(options.crypto_store_path) == ready.crypto_store_path
        return NioMatrixSession(options, connection, ssl_context=fixture.server.client_ssl_context)

    options = MatrixOptions.model_validate(fixture.config.clients[0].options)
    client = MatrixClientFactory(SecretResolver(environment), session).create(options)
    body = "matrix-onboard-authorized-synthetic-handoff"
    request = DeliveryRequest(
        delivery_id="onboarding-handoff", event_id="synthetic", route_id="synthetic",
        target_id=ready.target_id, destination={**fixture.config.targets[0].destination},
        content=TextContent(text=body),
    )
    try:
        result = await client.send(request)
        assert result.remote_message_id is not None
    finally:
        await client.aclose()
    for peer in fixture.peers:
        response = await peer.peer.full_sync()
        event = response.rooms.join[ready.room_id].timeline.events[-1]
        assert isinstance(event, RoomMessageText) and event.decrypted and event.body == body
    assert not any(record.kind == "plaintext_room" for record in fixture.server.records)
    assert fixture.server.timeline_count == 1
    with open_matrix_state(connection, fixture.crypto) as reopened:
        assert reopened.identity == identity
    assert (fixture.crypto / "crypto.db").stat().st_ino == inode
    assert read_matrix_credentials(fixture.credentials) == ready
    assert dict(os.environ) == ambient
    return sha256(body.encode()).hexdigest()
