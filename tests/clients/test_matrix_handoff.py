from unittest import IsolatedAsyncioTestCase, main

from relay_engine.clients.matrix_e2ee import MatrixClient
from relay_engine.clients.matrix_factory import MatrixClientFactory
from relay_engine.contracts.client import Client
from relay_engine.contracts.matrix_session import MatrixSessionFactory
from relay_engine.contracts.plugins import PluginFactory
from relay_engine.domain.matrix_options import MatrixOptions
from relay_engine.domain.models import SendResult
from tests.clients.matrix_fixture import MatrixSecrets, RecordingMatrixSessions, request


class MatrixHandoffTests(IsolatedAsyncioTestCase):
    async def test_sends_text_when_sdk_port_is_injected_directly(self) -> None:
        """Given public constructors; When sending; Then compose and drain without runtime DI."""
        sessions = RecordingMatrixSessions()
        session_factory: MatrixSessionFactory = sessions
        client: Client = MatrixClient(MatrixOptions(), MatrixSecrets(), session_factory)

        try:
            result = await client.send(request())
        finally:
            await client.aclose()

        self.assertEqual(result, SendResult(remote_message_id="$synthetic-event"))
        self.assertEqual(sessions.session.events,
                         ["send_entered", "send_drained", "close_entered", "close_drained"])

    async def test_validates_locally_when_factory_is_used_as_plugin_port(self) -> None:
        """Given the typed plugin port; When preflighting; Then open no SDK session."""
        sessions = RecordingMatrixSessions()
        factory: PluginFactory[MatrixOptions, Client] = MatrixClientFactory(
            MatrixSecrets(), sessions,
        )
        client = factory.create(factory.options_schema())

        try:
            await client.validate_destination({"url_env": "MATRIX_ROOM_ID"})
        finally:
            await client.aclose()

        self.assertEqual(sessions.calls, [])


if __name__ == "__main__":
    main(verbosity=2)
