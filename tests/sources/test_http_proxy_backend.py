import asyncio
import socket
from unittest.mock import patch

import httpcore
import pytest
from python_socks import ProxyConnectionError, ProxyError, ProxyTimeoutError
from python_socks.async_.asyncio import Proxy

from relay_engine.domain.network import Socks5Proxy
from relay_engine.sources.http_proxy_backend import SocksProxyBackend
from tests.sources.http_proxy_test_support import ControlledWriter, checkpoint


@pytest.mark.parametrize("failure,expected", (
    (ProxyTimeoutError("private"), httpcore.ConnectTimeout),
    (ProxyConnectionError("private"), httpcore.ConnectError),
    (ProxyError("private"), httpcore.ProxyError),
    (UnicodeError("private"), httpcore.ProxyError),
    (OSError("private"), httpcore.ConnectError),
))
def test_classifies_establishment_when_public_proxy_connect_fails(
    failure: Exception, expected: type[Exception],
) -> None:
    async def scenario() -> None:
        # Given exactly one public SDK attempt, with no target resolver or fallback.
        backend = SocksProxyBackend(Socks5Proxy("127.0.0.1", 1))
        # When the verified SDK reports an expected establishment failure.
        with (
            patch.object(Proxy, "connect", autospec=True, side_effect=failure) as connect,
            pytest.raises(expected) as raised,
        ):
            await backend.connect_tcp("only-at-proxy.invalid", 443, timeout=1)
        # Then classify it without including raw SDK messages.
        assert "private" not in str(raised.value)
        arguments = connect.await_args
        assert arguments is not None
        proxy, = arguments.args
        assert isinstance(proxy, Proxy)
        seconds = arguments.kwargs["timeout"]
        assert isinstance(seconds, float)
        assert 0 < seconds <= 1
        connect.assert_awaited_once_with(
            proxy, dest_host="only-at-proxy.invalid", dest_port=443, timeout=seconds,
        )

    asyncio.run(scenario(), debug=True)


def test_retains_adopted_writer_when_repeated_cancellation_wins_handoff() -> None:
    async def scenario() -> None:
        # Given a raw socket returned by the SDK and adoption held before returning its writer.
        sock, peer = socket.socketpair()
        entered, release = asyncio.Event(), asyncio.Event()
        reader = asyncio.StreamReader()
        writer = ControlledWriter(reader)
        writer.close_release.clear()

        async def adopt(*, sock: socket.socket, limit: int) -> tuple[
            asyncio.StreamReader, asyncio.StreamWriter,
        ]:
            entered.set()
            await release.wait()
            return reader, writer

        backend = SocksProxyBackend(Socks5Proxy("127.0.0.1", 1))
        try:
            with (patch.object(Proxy, "connect", autospec=True, return_value=sock),
                  patch("relay_engine.sources.http_proxy_backend.open_connection", adopt)):
                pending = asyncio.create_task(backend.connect_tcp("target", 443, timeout=1))
                await entered.wait()
                # When cancellation wins the result handoff, including repeated cancellation.
                for _ in range(3):
                    pending.cancel("first" if not pending.cancelling() else "later")
                    await checkpoint()
                    assert not pending.done()
                release.set()
                await writer.closed.wait()
                pending.cancel("after-adoption")
                await checkpoint()
                assert not pending.done()
                writer.close_release.set()
                with pytest.raises(asyncio.CancelledError) as raised:
                    await pending
                # Then retain the first cancellation and close only through the writer owner.
                assert raised.value.args == ("first",)
                assert writer.waits == 1
                assert sock.fileno() >= 0
        finally:
            sock.close()
            peer.close()

    asyncio.run(scenario(), debug=True)


@pytest.mark.parametrize("local,options", (("127.0.0.1", None), (None, [(1, 2, 3)])))
def test_rejects_unsupported_binding_when_backend_would_require_bypass(
    local: str | None, options: list[tuple[int, int, int]] | None,
) -> None:
    async def scenario() -> None:
        # Given unsupported source-only backend controls.
        backend = SocksProxyBackend(Socks5Proxy("127.0.0.1", 1))
        with patch("relay_engine.sources.http_proxy_backend.Proxy") as proxy:
            # When HTTPcore requests a local binding or socket options.
            with pytest.raises(httpcore.UnsupportedProtocol):
                await backend.connect_tcp("target", 443, 1, local, options)
            # Then reject before even constructing a network driver.
            proxy.assert_not_called()

    asyncio.run(scenario(), debug=True)
