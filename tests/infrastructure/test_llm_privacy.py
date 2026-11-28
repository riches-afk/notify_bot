import asyncio
import logging
import traceback

import pytest
from openai import APIStatusError, AsyncOpenAI, DefaultAsyncHttpx2Client

from relay_engine.domain.llm import LlmError
from relay_engine.infrastructure.llm_service import open_llm_service
from tests.infrastructure.llm_fixture import (
    Gate,
    Response,
    completion,
    entered,
    llm_server,
    node,
    resolved,
    trust_loopback,
)


def test_hides_owned_debug_when_real_sdk_requests_and_errors_emit_sensitive_headers(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    # Given DEBUG enabled and real response headers the native emitters normally expose.
    with llm_server() as server:
        trust_loopback(monkeypatch, server)
        caplog.set_level(logging.DEBUG)
        emitters = ("openai", "openai._base_client", "openai._response", "httpx2",
                    "httpcore2.connection", "httpcore2.http11", "httpcore2.http2")
        before = {name: tuple(logging.getLogger(name).filters) for name in emitters}
        for _ in range(2):
            server.enqueue(Response(completion(), headers=(("x-request-id", "success-canary"),)))
            server.enqueue(Response(b'{"error":{"message":"error-body-canary"}}', 401,
                                    (("x-request-id", "error-header-canary"),)))
        prompt, system = "prompt-canary", "system-canary"

        async def exercise() -> LlmError:
            async with open_llm_service(resolved({"primary": node(server)})) as service:
                reply = await service.complete(prompt, system=system)
                assert reply.text == "reply-canary"
                with pytest.raises(LlmError) as raised:
                    await service.complete(prompt)
                return raised.value

        # When the owned native client constructs, calls, translates errors and physically closes.
        error = asyncio.run(exercise())
        owned = caplog.text + repr(error) + "".join(traceback.format_exception(error))

        # Then sensitive material is absent and only owned filters have been removed.
        for canary in ("success-canary", "error-body-canary", "error-header-canary",
                       "prompt-canary", "system-canary", "reply-canary", "key-canary",
                       "response-canary", "model-canary", server.url):
            assert canary not in owned
        assert {name: tuple(logging.getLogger(name).filters) for name in emitters} == before

        async def control() -> None:
            async with AsyncOpenAI(
                api_key="control-key", base_url=server.url + "/control", max_retries=0,
                http_client=DefaultAsyncHttpx2Client(
                    verify=server.tls.client_context, trust_env=False, follow_redirects=False,
                ),
            ) as client:
                await client.chat.completions.create(
                    model="control-model", messages=[{"role": "user", "content": "control"}],
                )
                with pytest.raises(APIStatusError):
                    await client.chat.completions.create(
                        model="control-model", messages=[{"role": "user", "content": "control"}],
                    )

        asyncio.run(control())
        assert "success-canary" in caplog.text and "error-header-canary" in caplog.text
        assert {record.name for record in caplog.records} >= {
            "openai._base_client", "httpx2", "httpcore2.connection", "httpcore2.http11",
        }


def test_preserves_unrelated_debug_when_owned_native_call_overlaps_other_task(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    # Given an owned request blocked at the origin and another native SDK consumer.
    with llm_server() as server:
        trust_loopback(monkeypatch, server)
        caplog.set_level(logging.DEBUG)
        gate = Gate()
        server.enqueue(Response(completion(), headers=(("x-request-id", "owned-canary"),),
                                gate=gate))
        server.enqueue(Response(completion(), headers=(("x-request-id", "unrelated-visible"),)))

        async def exercise() -> None:
            async with open_llm_service(resolved({"primary": node(server)})) as service:
                owned = asyncio.create_task(service.complete("owned-prompt"))
                try:
                    await entered(gate)
                    async with AsyncOpenAI(
                        api_key="control", base_url=server.url, max_retries=0,
                        http_client=DefaultAsyncHttpx2Client(
                            verify=server.tls.client_context, trust_env=False,
                            follow_redirects=False,
                        ),
                    ) as client:
                        await client.chat.completions.create(
                            model="control", messages=[{"role": "user", "content": "control"}],
                        )
                finally:
                    gate.release.set()
                    await owned

        # When actual native calls run in different ContextVar scopes.
        asyncio.run(exercise())

        # Then unrelated SDK logs remain visible while owned headers remain private.
        assert "unrelated-visible" in caplog.text and "owned-canary" not in caplog.text


def test_preserves_outer_scope_when_nested_owner_exits(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    # Given nested resource owners and a preexisting logger filter.
    with llm_server() as server:
        trust_loopback(monkeypatch, server)
        caplog.set_level(logging.DEBUG)
        logger = logging.getLogger("openai._base_client")
        user_filter = logging.Filter()
        logger.addFilter(user_filter)
        server.enqueue(Response(completion(), headers=(("x-request-id", "outer-canary"),)))
        config = resolved({"primary": node(server)})

        async def exercise() -> None:
            async with open_llm_service(config) as outer:
                async with open_llm_service(config):
                    pass
                await outer.complete("outer-prompt")

        # When an inner owner exits before the outer owner's native operation.
        try:
            asyncio.run(exercise())
            # Then the user's filter survives and outer calls still suppress native emitters.
            assert user_filter in logger.filters
            assert "outer-canary" not in caplog.text
        finally:
            logger.removeFilter(user_filter)
