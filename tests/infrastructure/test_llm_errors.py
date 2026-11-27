import asyncio
import traceback

import pytest
from openai.resources.chat.completions import AsyncCompletions
from openai.types.chat import ChatCompletion

from relay_engine.domain.llm import LlmError, LlmErrorCode
from relay_engine.infrastructure.llm_service import open_llm_service
from tests.infrastructure.llm_fixture import (
    Response,
    completion,
    llm_server,
    node,
    resolved,
    trust_loopback,
)


@pytest.mark.parametrize("status", [500, 429])
def test_retries_natively_when_retryable_status_precedes_success(
    monkeypatch: pytest.MonkeyPatch, status: int,
) -> None:
    # Given short native Retry-After hints and one retry configured.
    with llm_server() as server:
        trust_loopback(monkeypatch, server)
        server.enqueue(Response(b'{"error":{"message":"private-error"}}', status,
                                (("retry-after-ms", "1"),)))
        server.enqueue(Response(completion()))

        async def exercise() -> str:
            async with open_llm_service(resolved({"primary": node(server, max_retries=1)})) as svc:
                return (await svc.complete("prompt")).text

        # When calling the wrapper once against the real SDK.
        text = asyncio.run(exercise())

        # Then the SDK retries the identical single-turn request and returns success.
        assert text == "reply-canary"
        assert len(server.records) == 2
        assert server.records[0].body == server.records[1].body


@pytest.mark.parametrize(("status", "code"), [
    (401, "authentication_failed"), (403, "permission_denied"), (429, "rate_limited"),
    (500, "provider_error"), (503, "provider_error"), (400, "request_rejected"),
    (418, "request_rejected"),
])
def test_returns_safe_error_when_native_retries_are_disabled_and_status_is_final(
    monkeypatch: pytest.MonkeyPatch, status: int, code: LlmErrorCode,
) -> None:
    # Given max_retries=0 and a provider error containing sensitive response material.
    with llm_server() as server:
        trust_loopback(monkeypatch, server)
        server.enqueue(Response(b'{"error":{"message":"body-canary","code":"quota-canary"}}',
                                status, (("x-request-id", "header-canary"),)))
        prompt = "prompt-canary"

        async def exercise() -> LlmError:
            async with open_llm_service(resolved({"primary": node(server)})) as service:
                with pytest.raises(LlmError) as raised:
                    await service.complete(prompt)
                return raised.value

        # When a real native status exception is translated.
        error = asyncio.run(exercise())

        # Then one request occurred and all public error/traceback material is safe.
        assert (error.code, error.status_code) == (code, status)
        assert len(server.records) == 1
        assert error.__context__ is None and error.__cause__ is None
        rendered = repr(error) + str(error) + error.message + "".join(
            traceback.format_exception(error),
        )
        for canary in ("body-canary", "quota-canary", "header-canary", "prompt-canary",
                       "key-canary", server.url):
            assert canary not in rendered


def test_maps_final_status_when_sdk_exhausts_its_retries(monkeypatch: pytest.MonkeyPatch) -> None:
    # Given two rate-limit responses and exactly one SDK retry.
    with llm_server() as server:
        trust_loopback(monkeypatch, server)
        for _ in range(2):
            server.enqueue(Response(b"{}", 429, (("retry-after-ms", "1"),)))

        async def exercise() -> LlmError:
            async with open_llm_service(resolved({"primary": node(server, max_retries=1)})) as svc:
                with pytest.raises(LlmError) as raised:
                    await svc.complete("prompt")
                return raised.value

        # When the SDK exhausts its configured retry allowance.
        error = asyncio.run(exercise())

        # Then final status classification occurs without a wrapper retry cycle.
        assert (error.code, error.status_code) == ("rate_limited", 429)
        assert len(server.records) == 2


@pytest.mark.parametrize(("prompt", "system", "selected", "code"), [
    ("", None, None, "invalid_request"), (" \n", None, None, "invalid_request"),
    ("\ud800", None, None, "invalid_request"), ("prompt", "", None, "invalid_request"),
    ("prompt", "\ud800", None, "invalid_request"),
    ("prompt", None, "missing", "unknown_node"), ("prompt", None, "", "unknown_node"),
])
def test_rejects_request_when_text_or_node_is_invalid(
    monkeypatch: pytest.MonkeyPatch, prompt: str, system: str | None,
    selected: str | None, code: LlmErrorCode,
) -> None:
    # Given invalid consumer arguments and an otherwise usable service.
    with llm_server() as server:
        trust_loopback(monkeypatch, server)

        async def exercise() -> LlmError:
            async with open_llm_service(resolved({"primary": node(server)})) as service:
                with pytest.raises(LlmError) as raised:
                    await service.complete(prompt, system=system, node=selected)
                return raised.value

        # When validation runs before SDK invocation.
        error = asyncio.run(exercise())

        # Then no request is emitted and dynamic arguments are absent from safe errors.
        assert error.code == code and server.records == []


def test_closes_http_when_sdk_construction_raises_unrecognized_exception(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given a programming fault at the SDK construction boundary.
    with llm_server() as server:
        clients = trust_loopback(monkeypatch, server)
        failure = RuntimeError("unrecognized-fault")

        def client_factory(**kwargs: object) -> None:
            raise failure

        monkeypatch.setattr("relay_engine.infrastructure.llm_service.AsyncOpenAI", client_factory)

        async def exercise() -> None:
            async with open_llm_service(resolved({"primary": node(server)})):
                pytest.fail("constructor fault must propagate")

        # When construction fails before ownership can transfer to the SDK.
        with pytest.raises(RuntimeError) as raised:
            asyncio.run(exercise())

        # Then the original unexpected fault propagates unchanged.
        assert raised.value is failure
        assert len(clients) == 1 and clients[0].is_closed


@pytest.mark.parametrize("failure", [RuntimeError("sdk-fault"), TimeoutError("foreign-timeout")])
def test_propagates_original_fault_when_sdk_call_raises_unrecognized_exception(
    monkeypatch: pytest.MonkeyPatch, failure: Exception,
) -> None:
    # Given an unexpected SDK fault, including a timeout not owned by the outer deadline.
    with llm_server() as server:
        trust_loopback(monkeypatch, server)

        async def fail(self: AsyncCompletions, **kwargs: object) -> ChatCompletion:
            raise failure

        monkeypatch.setattr(AsyncCompletions, "create", fail)

        async def exercise() -> None:
            async with open_llm_service(resolved({"primary": node(server)})) as service:
                await service.complete("prompt")

        # When the public native invocation raises a fault outside expected translations.
        with pytest.raises(type(failure)) as raised:
            asyncio.run(exercise())

        # Then its exact identity survives without inventing a safe provider/timeout result.
        assert raised.value is failure
