import asyncio
import logging
import traceback
from unittest.mock import patch

import pytest

from relay_engine.domain.polling import SourceError
from tests.sources.proxy_fixture import AUTH, DOMAIN, proxy_https_server, proxy_settings
from tests.sources.proxy_source_fixture import (
    BODY_CANARY,
    HEADER_CANARY,
    PATH_CANARY,
    SOURCE_KINDS,
    SourceKind,
    expected_checkpoint,
    make_source,
    wire_response,
    without_ambient_proxy,
)
from tests.sources.socks_wire_faults import (
    DOMAIN_REPLY,
    IPV4_REPLY,
    IPV6_REPLY,
    WIRE_CANARY,
    Mode,
    Phase,
    SocksWireFaults,
    WireCase,
    drain_connections,
    wire_proxy,
)


@pytest.mark.parametrize("kind", SOURCE_KINDS)
@pytest.mark.parametrize("auth", (None, AUTH), ids=("anonymous", "authenticated"))
@pytest.mark.parametrize("reply", (IPV4_REPLY, DOMAIN_REPLY, IPV6_REPLY),
                         ids=("ipv4", "domain", "ipv6"))
def test_fetches_verified_page_when_socks_replies_are_whole(
    kind: SourceKind, auth: tuple[str, str] | None, reply: bytes,
) -> None:
    async def scenario() -> None:
        # Given a private CA, proxy-only domain alias and the real Source HTTP client.
        controls = SocksWireFaults(WireCase("connect", connect_reply=reply))
        with proxy_https_server() as server, without_ambient_proxy():
            async with asyncio.timeout(5), wire_proxy(controls, auth) as proxy:
                source = make_source(kind, server.url.replace("127.0.0.1", DOMAIN),
                                     proxy_settings(proxy, auth))
                server.enqueue(wire_response(kind))
                try:
                    # When one explicit fetch negotiates SOCKS and verified TLS.
                    with patch("ssl.create_default_context", return_value=server.ssl_context):
                        batch = await source.fetch(None)
                finally:
                    await source.aclose()
                    await drain_connections(proxy)
                # Then exactly one tunnel and GET return a checkpoint-bearing event.
                assert batch.has_checkpoint
                assert batch.checkpoint == expected_checkpoint(kind)
                assert len(batch.events) == 1
                assert BODY_CANARY in batch.events[0].content.model_dump_json()
                assert proxy.connection_count == 1
                assert [(r.host, r.port, r.atyp) for r in proxy.requests] == [
                    (DOMAIN, server.server_port, 3),
                ]
                assert server.records.qsize() == 1

    asyncio.run(scenario(), debug=True)


@pytest.mark.parametrize("kind", SOURCE_KINDS)
@pytest.mark.parametrize("case,auth", (
    pytest.param(WireCase("method", "fragment"), None, id="method-anonymous"),
    pytest.param(WireCase("method", "fragment"), AUTH, id="method-authenticated"),
    pytest.param(WireCase("auth", "fragment"), AUTH, id="auth-success"),
    *(pytest.param(WireCase("connect", "fragment", payload, cut), AUTH,
                   id=f"connect-{label}-{cut}")
      for label, payload, cuts in (
          ("ipv4", IPV4_REPLY, (1, 4, 6, 9)),
          ("domain", DOMAIN_REPLY, (1, 4, 5, 9, 15)),
          ("ipv6", IPV6_REPLY, (1, 4, 12, 21)),
      ) for cut in cuts),
))
def test_fetches_in_one_attempt_when_valid_socks_reply_is_fragmented(
    kind: SourceKind, case: WireCase, auth: tuple[str, str] | None,
) -> None:
    async def scenario() -> None:
        # Given a valid reply split across a deliberate 50 ms scheduled wire release.
        controls = SocksWireFaults(case)
        with proxy_https_server() as server, without_ambient_proxy():
            async with asyncio.timeout(5), wire_proxy(controls, auth) as proxy:
                source = make_source(kind, server.url.replace("127.0.0.1", DOMAIN),
                                     proxy_settings(proxy, auth))
                server.enqueue(wire_response(kind))
                try:
                    # When fetching once, without substituting the SDK or its transport.
                    with patch("ssl.create_default_context", return_value=server.ssl_context):
                        batch = await source.fetch(None)
                finally:
                    await source.aclose()
                    await drain_connections(proxy)
                    assert proxy.connection_count == 1
                # Then fragmentation succeeds; reclassification or retry is not success.
                assert len(controls.fragments) == 2
                assert batch.has_checkpoint
                assert batch.checkpoint == expected_checkpoint(kind)
                assert len(batch.events) == 1
                assert BODY_CANARY in batch.events[0].content.model_dump_json()
                assert server.records.qsize() == 1
                assert [(r.host, r.atyp) for r in proxy.requests] == [(DOMAIN, 3)]

    asyncio.run(scenario(), debug=True)


@pytest.mark.parametrize("kind", SOURCE_KINDS)
@pytest.mark.parametrize("phase", ("method", "auth", "connect"))
@pytest.mark.parametrize("mode", ("eof", "malformed", "refusal"))
def test_fails_safely_when_proxy_negotiation_is_closed_or_invalid(
    kind: SourceKind, phase: Phase, mode: Mode, caplog: pytest.LogCaptureFixture,
) -> None:
    async def scenario() -> None:
        # Given a directly reachable origin, queued valid page and a faulty SOCKS reply.
        auth = {"method": None, "auth": AUTH, "connect": AUTH}[phase]
        controls = SocksWireFaults(WireCase(phase, mode))
        with proxy_https_server() as server, without_ambient_proxy():
            async with asyncio.timeout(5), wire_proxy(controls, auth) as proxy:
                source = make_source(kind, server.url, proxy_settings(proxy, auth))
                server.enqueue(wire_response(kind))
                try:
                    # When one fetch encounters EOF, malformed bytes or a refusal.
                    with (patch("ssl.create_default_context", return_value=server.ssl_context),
                          caplog.at_level(logging.DEBUG), pytest.raises(SourceError) as failure):
                        await source.fetch(None)
                finally:
                    await source.aclose()
                    await drain_connections(proxy)
                    assert controls.peer_closed.is_set()
                    assert proxy.connection_count == 1
                    assert server.records.empty()
                # Then only a safe SourceError escapes, with no direct fallback or secrets.
                assert failure.value.code == "request"
                output = "".join(traceback.format_exception(failure.value)) + caplog.text
                for canary in (*AUTH, HEADER_CANARY, BODY_CANARY, PATH_CANARY,
                               WIRE_CANARY.decode(), server.url, proxy.url):
                    assert canary not in output

    asyncio.run(scenario(), debug=True)


@pytest.mark.parametrize("kind", SOURCE_KINDS)
@pytest.mark.parametrize("phase", ("method", "auth", "connect"))
def test_closes_physical_socket_when_negotiation_is_cancelled(
    kind: SourceKind, phase: Phase,
) -> None:
    async def scenario() -> None:
        # Given a real negotiation blocked before the selected reply, not a fake fetch.
        controls = SocksWireFaults(WireCase(phase, "hold"))
        with proxy_https_server() as server, without_ambient_proxy():
            async with asyncio.timeout(5), wire_proxy(controls, AUTH) as proxy:
                source = make_source(kind, server.url, proxy_settings(proxy, AUTH))
                before = asyncio.all_tasks()
                with patch("ssl.create_default_context", return_value=server.ssl_context):
                    pending = asyncio.create_task(source.fetch(None))
                    try:
                        await controls.entered.wait()
                        # When the owning caller cancels the admitted fetch.
                        pending.cancel()
                        with pytest.raises(asyncio.CancelledError):
                            await pending
                        # Then cancellation survives and the peer sees EOF before teardown.
                        await controls.peer_closed.wait()
                    finally:
                        pending.cancel()
                        await asyncio.gather(pending, return_exceptions=True)
                        await source.aclose()
                        await drain_connections(proxy)
                assert proxy.connection_count == 1
                assert server.records.empty()
                assert asyncio.all_tasks() == before

    asyncio.run(scenario(), debug=True)
