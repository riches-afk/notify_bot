import asyncio

import pytest
from pydantic import JsonValue

from relay_engine.domain.llm import LlmError, LlmErrorCode, LlmReply, LlmUsage
from relay_engine.infrastructure.llm_service import open_llm_service
from tests.infrastructure.llm_fixture import (
    Response,
    choice,
    completion,
    llm_server,
    node,
    resolved,
    trust_loopback,
)


@pytest.mark.parametrize(("finish", "content", "text", "complete"), [
    ("stop", " original text ", " original text ", True), ("stop", "", "", True),
    ("length", "partial", "partial", False), ("length", None, "", False),
])
def test_returns_text_when_native_choice_is_supported(
    monkeypatch: pytest.MonkeyPatch, finish: str, content: str | None, text: str, complete: bool,
) -> None:
    # Given a real JSON response parsed by the SDK, including partial and empty text.
    with llm_server() as server:
        trust_loopback(monkeypatch, server)
        server.enqueue(Response(completion(choices=choice(
            finish_reason=finish, message={"role": "assistant", "content": content},
        ))))

        async def exercise() -> LlmReply:
            async with open_llm_service(resolved({"primary": node(server)})) as service:
                return await service.complete("prompt")

        # When consuming the native parsed completion.
        reply = asyncio.run(exercise())

        # Then content and completion status retain their precise semantics.
        assert (reply.text, reply.finish_reason, reply.complete) == (text, finish, complete)
        assert (reply.model, reply.response_id) == ("provider-model", "response-canary")


@pytest.mark.parametrize(("changes", "code"), [
    ({"choices": choice(message={"role": "assistant", "refusal": "private-refusal"})}, "refused"),
    ({"choices": choice(finish_reason="content_filter")}, "refused"),
    ({"choices": choice(finish_reason="tool_calls")}, "unsupported_response"),
    ({"choices": choice(finish_reason="function_call")}, "unsupported_response"),
    ({"choices": choice(finish_reason="new-finish")}, "unsupported_response"),
    ({"choices": choice(message={"role": "assistant", "content": "text", "tool_calls": [
        {"id": "call", "type": "function", "function": {"name": "tool", "arguments": "{}"}},
    ]})}, "unsupported_response"),
    ({"choices": choice(message={"role": "assistant", "function_call": {
        "name": "tool", "arguments": "{}",
    }})}, "unsupported_response"),
    ({"choices": []}, "invalid_response"), ({"choices": None}, "invalid_response"),
    ({"choices": "wrong"}, "invalid_response"), ({"choices": [None]}, "invalid_response"),
    ({"choices": [{"index": 0}]}, "invalid_response"),
    ({"choices": choice() + choice()}, "invalid_response"),
    ({"choices": choice(message=None)}, "invalid_response"),
    ({"choices": choice(message="wrong")}, "invalid_response"),
    ({"choices": choice(message={"content": "text"})}, "invalid_response"),
    ({"choices": choice(message={"role": "user", "content": "text"})}, "invalid_response"),
    ({"choices": choice(message={"role": "assistant", "content": []})}, "invalid_response"),
    ({"choices": choice(message={"role": "assistant", "content": None})}, "invalid_response"),
    ({"choices": choice(message={"role": "assistant", "refusal": 7})}, "invalid_response"),
    ({"choices": choice(finish_reason=None)}, "invalid_response"),
    ({"choices": choice(finish_reason=7)}, "invalid_response"),
])
def test_rejects_reply_when_consumed_native_fields_are_unusable(
    monkeypatch: pytest.MonkeyPatch, changes: dict[str, JsonValue], code: LlmErrorCode,
) -> None:
    # Given malformed or unsupported provider fields; SDK parsing is intentionally non-strict.
    with llm_server() as server:
        trust_loopback(monkeypatch, server)
        server.enqueue(Response(completion(**changes)))

        async def exercise() -> LlmError:
            async with open_llm_service(resolved({"primary": node(server)})) as service:
                with pytest.raises(LlmError) as raised:
                    await service.complete("prompt")
                return raised.value

        # When consuming only fields needed by the public reply.
        error = asyncio.run(exercise())

        # Then safe classification does not expose provider text or SDK objects.
        assert error.code == code
        assert error.__cause__ is None and error.__context__ is None


@pytest.mark.parametrize("body", [b"{}", b"null", b"[]", b'{"private-canary":', b"\xff"])
def test_rejects_response_when_native_parser_returns_no_completion_or_invalid_json(
    monkeypatch: pytest.MonkeyPatch, body: bytes,
) -> None:
    # Given missing consumed fields, a wrong root, or a native JSON decoder failure.
    with llm_server() as server:
        trust_loopback(monkeypatch, server)
        server.enqueue(Response(body))

        async def exercise() -> LlmError:
            async with open_llm_service(resolved({"primary": node(server)})) as service:
                with pytest.raises(LlmError) as raised:
                    await service.complete("prompt")
                return raised.value

        # When the actual SDK parses the received bytes.
        error = asyncio.run(exercise())

        # Then no raw parsing exception survives the expected-error boundary.
        assert error.code == "invalid_response"
        assert error.__context__ is None


@pytest.mark.parametrize(("metadata", "expected"), [
    ({"usage": {"prompt_tokens": 2, "completion_tokens": 3}}, LlmUsage(2, 3)),
    ({"usage": {"total_tokens": 0}}, LlmUsage(total_tokens=0)),
    ({"usage": {"prompt_tokens": -1, "total_tokens": []}}, None),
    ({"usage": "wrong", "model": [], "id": {}}, None),
    ({}, None),
])
def test_preserves_usable_metadata_when_usage_is_partial_or_absent(
    monkeypatch: pytest.MonkeyPatch, metadata: dict[str, JsonValue], expected: LlmUsage | None,
) -> None:
    # Given optional native metadata that may be partial or unusable.
    with llm_server() as server:
        trust_loopback(monkeypatch, server)
        server.enqueue(Response(completion(**metadata)))

        async def exercise() -> LlmReply:
            async with open_llm_service(resolved({"primary": node(server)})) as service:
                return await service.complete("prompt")

        # When making a supported completion.
        reply = asyncio.run(exercise())

        # Then missing totals are not invented and optional metadata cannot invalidate text.
        assert reply.usage == expected
        if metadata.get("model") == []:
            assert reply.model is None and reply.response_id is None
