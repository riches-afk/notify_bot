import json
from dataclasses import dataclass, field, replace
from types import MappingProxyType

import anyio
import pytest
from pydantic import JsonValue, TypeAdapter

from relay_engine.domain.llm_debug import LlmDebugRecord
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


@dataclass(frozen=True, slots=True)
class Records:
    items: list[LlmDebugRecord] = field(default_factory=list)

    async def publish_llm_debug(self, record: LlmDebugRecord) -> None:
        self.items.append(record)


def test_redacts_before_sink_when_credentials_are_echoed_outside_sensitive_fields(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given actual credential headers and a response that identifies secrets echoed in other fields.
    with llm_server() as server:
        clients = trust_loopback(monkeypatch, server)
        sink = Records()
        output = "ordinary-output response-cookie-secret nested-secret"
        server.enqueue(Response(completion(
            choices=choice(message={"role": "assistant", "content": output}),
            provider_extra={"nested": {"api_key": "nested-secret"}, "numeric_echo": 99182473},
        ), headers=(("Set-Cookie", "sid=response-cookie-secret; HttpOnly"),
                    ("X-Echo", "response-cookie-secret nested-secret"))))

        async def exercise() -> None:
            async with open_llm_service(resolved({"primary": node(server)}, debug=True),
                                        debug_sink=sink) as svc:
                clients[0].headers.update({"Cookie": "sid=request-cookie-secret",
                                           "X-Api-Key": "99182473"})
                reply = await svc.complete("ordinary-prompt request-cookie-secret nested-secret")
                assert reply.text == output

        # When diagnostics reach an injected typed sink before any JSON logging formatter.
        anyio.run(exercise)

        # Then all copies are masked while ordinary content and unmodified public replies survive.
        assert [record.stage for record in sink.items] == ["call", "request", "response", "result"]
        for record in sink.items:
            serialized = record.model_dump_json()
            for secret in ("key-canary", "request-cookie-secret", "response-cookie-secret",
                           "nested-secret", "99182473"):
                assert secret not in serialized
        serialized = "\n".join(record.model_dump_json() for record in sink.items)
        assert "ordinary-prompt" in serialized and "ordinary-output" in serialized
        assert "[REDACTED]" in serialized


@pytest.mark.parametrize("json_body", [False, True], ids=["free-text", "nested-json"])
def test_masks_credentials_when_non_json_or_json_error_body_contains_inline_auth(
    monkeypatch: pytest.MonkeyPatch, json_body: bool,
) -> None:
    # Given a wire error body with authorization, cookies, quoted secrets and ordinary detail.
    detail = ('ordinary-error Authorization: Bearer bearer-secret\n'
              'Cookie: sid=cookie-secret; other=second-cookie-secret\n'
              'api_key="quoted secret" password=inline-secret ordinary-tail')
    body = (json.dumps({"error": {"message": detail}, "api_key": "nested-secret"})
            if json_body else detail)
    sink = Records()
    with llm_server() as server:
        trust_loopback(monkeypatch, server)
        server.enqueue(Response(body.encode(), 401,
                                content_type="application/json" if json_body else "text/plain"))

        async def exercise() -> None:
            from relay_engine.domain.llm import LlmError

            async with open_llm_service(resolved({"primary": node(server)}, debug=True),
                                        debug_sink=sink) as svc:
                with pytest.raises(LlmError) as raised:
                    await svc.complete("ordinary-prompt")
                assert (raised.value.code, raised.value.status_code) == (
                    "authentication_failed", 401,
                )

        # When a real provider failure is translated without exposing raw errors publicly.
        anyio.run(exercise)

        # Then redaction covers both the parsed copy and raw body before publication.
        serialized = "\n".join(record.model_dump_json() for record in sink.items)
        for secret in ("bearer-secret", "cookie-secret", "second-cookie-secret", "quoted secret",
                       "inline-secret", "nested-secret"):
            assert secret not in serialized
        assert "ordinary-error" in serialized and "ordinary-tail" in serialized


@pytest.mark.parametrize(("secret", "escaped"), [
    ("key-canary", r"\u006bey-canary"),
    ("key-canary", r"k\u0065y-canary"),
    ("key/canary", r"key\/canary"),
])
def test_masks_encoded_echo_when_response_json_escapes_a_known_credential(
    monkeypatch: pytest.MonkeyPatch, secret: str, escaped: str,
) -> None:
    # Given a known API key echoed using an alternative valid JSON string encoding.
    sink = Records()
    body = completion(provider_extra={"echo": secret, "ordinary": "ordinary-extra"}).replace(
        json.dumps(secret).encode(), ('"' + escaped + '"').encode(),
    )
    with llm_server() as server:
        trust_loopback(monkeypatch, server)
        server.enqueue(Response(body))
        configuration = replace(resolved({"primary": node(server)}, debug=True),
                                api_keys=MappingProxyType({"LLM_KEY": secret}))

        async def exercise() -> None:
            async with open_llm_service(configuration, debug_sink=sink) as service:
                await service.complete("ordinary-prompt")

        # When the real SDK completes and redacted observations reach the typed sink.
        anyio.run(exercise)

        # Then neither the parsed payload nor decoding the full body can recover the key.
        response_record, = (record for record in sink.items if record.stage == "response")
        assert response_record.body is not None
        decoded = TypeAdapter(JsonValue).validate_json(response_record.body)
        assert secret not in json.dumps(decoded, ensure_ascii=False)
        assert "ordinary-extra" in json.dumps(decoded)
        assert secret not in json.dumps(response_record.payload, ensure_ascii=False)
