import asyncio
from typing import Literal

import httpx2
import pytest

from relay_engine.domain.llm import LlmError
from relay_engine.infrastructure.llm_service import open_llm_service
from tests.infrastructure.llm_fixture import (
    Response,
    completion,
    llm_server,
    node,
    resolved,
    trust_loopback,
)


@pytest.mark.parametrize("token_parameter", ["max_tokens", "max_completion_tokens"])
def test_sends_single_turn_when_default_and_named_nodes_are_called(
    monkeypatch: pytest.MonkeyPatch,
    token_parameter: Literal["max_tokens", "max_completion_tokens"],
) -> None:
    # Given two nodes and a verified native TLS client for each.
    with llm_server() as server:
        clients = trust_loopback(monkeypatch, server)
        config = resolved({
            "primary": node(server),
            "alternate": node(server, model=" alternate-model ", api_key_env="OTHER_KEY",
                              temperature=0, max_output_tokens=7,
                              token_limit_parameter=token_parameter),
        })
        server.enqueue(Response(completion()))
        server.enqueue(Response(completion()))

        async def exercise() -> None:
            async with open_llm_service(config) as service:
                assert server.records == []
                first = await service.complete(" prompt-one ", system=" system-one ")
                second = await service.complete(" prompt-two ", node="alternate")
                assert (first.node, second.node) == ("primary", "alternate")

        # When separate single-turn calls reuse their configured owners.
        asyncio.run(exercise())

        # Then native wire requests preserve values without null/default/history additions.
        assert len(clients) == 2 and all(client.is_closed for client in clients)
        assert [record.path for record in server.records] == [
            "/private-prefix/v1/chat/completions", "/private-prefix/v1/chat/completions",
        ]
        assert [record.headers["authorization"] for record in server.records] == [
            "Bearer key-canary", "Bearer other-key-canary",
        ]
        assert server.records[0].body == {
            "model": " model-canary ", "stream": False,
            "messages": [{"role": "system", "content": " system-one "},
                         {"role": "user", "content": " prompt-one "}],
        }
        assert server.records[1].body == {
            "model": " alternate-model ", "stream": False, "temperature": 0,
            token_parameter: 7, "messages": [{"role": "user", "content": " prompt-two "}],
        }
        assert all("idempotency-key" not in record.headers for record in server.records)


def test_reuses_pool_when_same_node_completes_twice(monkeypatch: pytest.MonkeyPatch) -> None:
    # Given one node with two available responses.
    with llm_server() as server:
        clients = trust_loopback(monkeypatch, server)
        closed_clients: list[httpx2.AsyncClient] = []
        native_close = httpx2.AsyncClient.aclose

        async def close(client: httpx2.AsyncClient) -> None:
            closed_clients.append(client)
            await native_close(client)

        monkeypatch.setattr(httpx2.AsyncClient, "aclose", close)
        server.enqueue(Response(completion()))
        server.enqueue(Response(completion()))

        async def exercise() -> None:
            async with open_llm_service(resolved({"primary": node(server)})) as service:
                await service.complete("first")
                await service.complete("second")

        # When completing twice in the same owner context.
        asyncio.run(exercise())

        # Then there is one native HTTP owner and the second request has no earlier messages.
        assert len(clients) == 1 and clients[0].is_closed
        assert closed_clients == clients
        assert server.records[1].body == {
            "model": " model-canary ", "stream": False,
            "messages": [{"role": "user", "content": "second"}],
        }


def test_rejects_tls_when_certificate_is_untrusted() -> None:
    # Given the production verify=True path and a self-signed loopback certificate.
    with llm_server() as server:
        async def exercise() -> LlmError:
            async with open_llm_service(resolved({"primary": node(server)})) as service:
                with pytest.raises(LlmError) as raised:
                    await service.complete("prompt")
                return raised.value

        # When the real native client attempts its TLS handshake.
        error = asyncio.run(exercise())

        # Then no inference reaches the origin and no certificate exception escapes.
        assert error.code == "connection_failed"
        assert error.__context__ is None and error.__cause__ is None
        assert server.records == []


def test_ignores_ambient_proxy_when_direct_connection_is_configured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given an unusable ambient proxy and a trusted loopback origin.
    with llm_server() as server:
        trust_loopback(monkeypatch, server)
        for name in ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY", "https_proxy", "all_proxy"):
            monkeypatch.setenv(name, "http://127.0.0.1:1")
        monkeypatch.setenv("NO_PROXY", "")
        monkeypatch.setenv("no_proxy", "")
        server.enqueue(Response(completion()))

        async def exercise() -> str:
            async with open_llm_service(resolved({"primary": node(server)})) as service:
                return (await service.complete("prompt")).text

        # When the SDK makes a real request.
        text = asyncio.run(exercise())

        # Then direct TLS succeeds independently of environment proxy settings.
        assert text == "reply-canary" and len(server.records) == 1


def test_rejects_redirect_when_another_origin_is_advertised(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given a separate destination whose request counter would detect a redirect follow.
    with llm_server() as destination, llm_server() as origin:
        trust_loopback(monkeypatch, origin)
        destination.enqueue(Response(completion()))
        origin.enqueue(Response(b"{}", 307, (("Location", destination.url + "/redirect"),)))

        async def exercise() -> LlmError:
            async with open_llm_service(resolved({"primary": node(origin)})) as service:
                with pytest.raises(LlmError) as raised:
                    await service.complete("prompt")
                return raised.value

        # When native HTTP receives a redirect from the configured origin.
        error = asyncio.run(exercise())

        # Then credentials and body are never sent to the destination.
        assert (error.code, error.status_code) == ("request_rejected", 307)
        assert len(origin.records) == 1 and destination.records == []
