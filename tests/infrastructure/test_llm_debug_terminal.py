from typing import Unpack

import anyio
import httpx2
import pytest
from openai.resources.chat.completions import AsyncCompletions
from openai.types.chat import ChatCompletion
from openai.types.chat.completion_create_params import CompletionCreateParamsNonStreaming
from pydantic import JsonValue

from relay_engine.domain.llm import LlmError
from relay_engine.infrastructure.llm_service import _NativeLlmService, open_llm_service
from tests.infrastructure.llm_debug_fixture import debug_records
from tests.infrastructure.llm_fixture import (
    Gate,
    Response,
    choice,
    completion,
    llm_server,
    node,
    resolved,
    trust_loopback,
)


@pytest.mark.parametrize(("body", "code"), [
    (completion(choices=[]), "invalid_response"),
    (completion(choices=choice(message={"role": "assistant", "refusal": "ordinary-refusal"})),
     "refused"),
    (completion(choices=choice(finish_reason="tool_calls")), "unsupported_response"),
    (b'{"broken":', "invalid_response"),
])
def test_records_failed_result_when_http_200_does_not_produce_a_valid_reply(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], body: bytes, code: str,
) -> None:
    # Given a successful HTTP response rejected by SDK parsing or public reply validation.
    with llm_server() as server:
        trust_loopback(monkeypatch, server)
        server.enqueue(Response(body))

        async def exercise() -> LlmError:
            async with open_llm_service(resolved({"primary": node(server)}, debug=True)) as svc:
                with pytest.raises(LlmError) as raised:
                    await svc.complete("ordinary-prompt")
                return raised.value

        # When the logical call fails after the response was observed.
        error = anyio.run(exercise)

        # Then HTTP success is retained while the terminal result reports the actual public error.
        assert error.code == code and error.__context__ is None
        records = debug_records(capsys.readouterr().err)
        assert [record.status_code for record in records if record.stage == "response"] == [200]
        assert [(record.outcome, record.error_code) for record in records
                if record.stage == "result"] == [("failed", code)]


@pytest.mark.parametrize("phase", [False, True], ids=["total", "native-phase"])
def test_records_timeout_when_response_headers_never_arrive(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], phase: bool,
) -> None:
    # Given independent logical/native timeouts and a gated wire response.
    with llm_server() as server:
        trust_loopback(monkeypatch, server)
        server.enqueue(Response(completion(), gate=Gate()))
        options: dict[str, JsonValue] = {
            "timeout_seconds": 3 if phase else 0.15,
            "request_timeout_seconds": 0.15 if phase else 3,
        }

        async def exercise() -> LlmError:
            async with open_llm_service(resolved({"primary": node(server, **options)},
                                                debug=True)) as svc:
                with pytest.raises(LlmError) as raised:
                    await svc.complete("timeout-prompt")
                return raised.value

        # When the selected deadline expires during actual native I/O.
        error = anyio.run(exercise)

        # Then timeout has no invented status or response record.
        code = "request_timeout" if phase else "total_timeout"
        assert error.code == code and error.__context__ is None
        records = debug_records(capsys.readouterr().err)
        assert [record for record in records if record.stage == "response"] == []
        assert [(record.outcome, record.error_code, record.status_code) for record in records
                if record.stage == "result"] == [("timeout", code, None)]


@pytest.mark.parametrize("queued", [False, True], ids=["retry-backoff", "permit-queue"])
def test_records_total_timeout_when_retry_or_queue_consumes_the_logical_budget(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], queued: bool,
) -> None:
    # Given a native retry wait or an unavailable node permit.
    with llm_server() as server:
        trust_loopback(monkeypatch, server)
        server.enqueue(Response(b"{}", 500, (("retry-after", "2"),)))

        async def exercise() -> LlmError:
            config = resolved({"primary": node(server, timeout_seconds=0.15,
                                               max_retries=1, max_concurrency=1)}, debug=True)
            async with open_llm_service(config) as svc:
                assert isinstance(svc, _NativeLlmService)
                semaphore = svc.nodes["primary"].semaphore
                if queued:
                    await semaphore.acquire()
                try:
                    with pytest.raises(LlmError) as raised:
                        await svc.complete("budget-prompt")
                    return raised.value
                finally:
                    if queued:
                        semaphore.release()

        # When the outer budget expires before any further attempt can start.
        error = anyio.run(exercise)

        # Then the terminal error is total_timeout and only actual attempts are recorded.
        assert error.code == "total_timeout" and error.__context__ is None
        records = debug_records(capsys.readouterr().err)
        assert [record.attempt_no for record in records if record.stage == "request"] == (
            [] if queued else [1]
        )
        assert [record.status_code for record in records if record.stage == "response"] == (
            [] if queued else [500]
        )
        assert [(record.outcome, record.error_code) for record in records
                if record.stage == "result"] == [("timeout", "total_timeout")]


def test_records_absent_response_when_native_connection_fails(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    # Given a transport-level connection failure, leaving the native SDK retry/error owner intact.
    async def connect_failure(
        transport: httpx2.AsyncHTTPTransport, request: httpx2.Request,
    ) -> httpx2.Response:
        raise httpx2.ConnectError("ordinary-connect key-canary", request=request)

    with llm_server() as server:
        trust_loopback(monkeypatch, server)
        monkeypatch.setattr(httpx2.AsyncHTTPTransport, "handle_async_request", connect_failure)

        async def exercise() -> LlmError:
            async with open_llm_service(resolved({"primary": node(server)}, debug=True)) as svc:
                with pytest.raises(LlmError) as raised:
                    await svc.complete("connection-prompt")
                return raised.value

        # When the real SDK translates a transport error with a request but no response.
        error = anyio.run(exercise)

        # Then no status is fabricated and credential values remain absent from diagnostics.
        assert error.code == "connection_failed" and error.__context__ is None
        output = capsys.readouterr().err
        records = debug_records(output)
        assert [record.attempt_no for record in records if record.stage == "request"] == [1]
        assert [record for record in records if record.stage == "response"] == []
        assert [(record.outcome, record.error_code, record.status_code) for record in records
                if record.stage == "result"] == [("failed", "connection_failed", None)]
        assert "ordinary-connect" in output and "ConnectError" in output
        assert "key-canary" not in output and server.records == []


@pytest.mark.parametrize("failure", [
    RuntimeError("ordinary-fault Authorization: Bearer error-secret key-canary"),
    TimeoutError("ordinary-fault api_key=error-secret key-canary"),
])
def test_preserves_fault_identity_when_unexpected_error_text_requires_redaction(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], failure: Exception,
) -> None:
    # Given an unexpected native fault outside the owned timeout and expected SDK mappings.
    async def fail(
        resource: AsyncCompletions, **parameters: Unpack[CompletionCreateParamsNonStreaming],
    ) -> ChatCompletion:
        raise failure

    with llm_server() as server:
        trust_loopback(monkeypatch, server)
        monkeypatch.setattr(AsyncCompletions, "create", fail)

        async def exercise() -> None:
            async with open_llm_service(resolved({"primary": node(server)}, debug=True)) as svc:
                await svc.complete("ordinary-prompt")

        # When the fault propagates through logical terminal diagnostics.
        with pytest.raises(type(failure)) as raised:
            anyio.run(exercise)

        # Then logging masks the error string while preserving the original public fault object.
        assert raised.value is failure
        output = capsys.readouterr().err
        records = debug_records(output)
        assert [(record.outcome, record.error_code) for record in records
                if record.stage == "result"] == [("failed", None)]
        assert "ordinary-fault" in output
        assert "error-secret" not in output and "key-canary" not in output
