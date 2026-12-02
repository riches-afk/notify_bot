import os
from hashlib import sha256

from relay_engine.application.config_check import check_configuration_bundle
from relay_engine.clients.matrix_factory import MatrixClientFactory
from relay_engine.domain.matrix import MatrixConnection
from relay_engine.domain.matrix_options import MatrixOptions
from relay_engine.domain.models import DeliveryRequest, TextContent
from relay_engine.infrastructure.config_schema import ProcessorConfig, RouteConfig, SourceConfig
from relay_engine.infrastructure.matrix_onboarding_files import read_matrix_credentials
from relay_engine.infrastructure.matrix_session import NioMatrixSession
from relay_engine.infrastructure.matrix_state import open_matrix_state
from tests.manual.loopback_http import https_feed
from tests.manual.loopback_payloads import EventPlan
from tests.manual.matrix_nio import RoomMessageText
from tests.manual.matrix_onboard_fixture import OnboardScenario


async def engine_handoff(fixture: OnboardScenario) -> str:
    ready = read_matrix_credentials(fixture.credentials)
    connection = ready.connection()
    with open_matrix_state(connection, fixture.crypto) as state:
        identity = state.identity
    inode = (fixture.crypto / "crypto.db").stat().st_ino
    ambient = dict(os.environ)
    body = "matrix-onboard-authorized-synthetic-handoff"
    registered = fixture.config
    assert tuple(client.id for client in registered.clients) == (ready.client_id,)
    assert tuple(target.id for target in registered.targets) == (ready.target_id,)
    assert not registered.routes
    with https_feed(EventPlan(total=1)) as feed:
        route = RouteConfig(
            id="handoff", source_ids=("handoff",), target_ids=(ready.target_id,),
            processors=(ProcessorConfig(plugin="json_to_text", options={"template": "{receipt}"}),),
        )
        configured = registered.model_copy(update={
            "sources": (SourceConfig(id="handoff", plugin="http_json_poll",
                                     options=feed.options().model_dump(mode="json")),),
            "routes": (route,),
        })
        fixture.config_path.write_text(configured.model_dump_json(), encoding="utf-8")
        checked = check_configuration_bundle(fixture.config_path, environment={})
        context = checked.matrix_contexts[fixture.client_id]
        assert context.ready == ready

        def session(options: MatrixOptions, connection: MatrixConnection) -> NioMatrixSession:
            assert connection == ready.connection()
            assert os.path.abspath(options.crypto_store_path) == ready.crypto_store_path
            required = context.required_room
            return NioMatrixSession(
                options, connection, ssl_context=fixture.server.client_ssl_context,
                required_room=None if required is None else required.room_id,
            )

        client = MatrixClientFactory(context.secrets, session).create(context.options)
        request = DeliveryRequest(
            delivery_id="onboarding-handoff", event_id="synthetic", route_id=route.id,
            target_id=ready.target_id,
            destination={**checked.parsed.config.targets[0].destination},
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
