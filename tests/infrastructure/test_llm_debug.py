import traceback

import anyio
import pytest

from relay_engine.domain.llm import LlmError
from relay_engine.infrastructure.llm_service import open_llm_service
from tests.infrastructure.llm_debug_fixture import debug_records, diagnostic_text
from tests.infrastructure.llm_fixture import (
    Response,
    choice,
    completion,
    llm_server,
    node,
    resolved,
    trust_loopback,
)


@pytest.mark.parametrize("debug", [None, False, True], ids=["omitted", "false", "true"])
def test_selects_full_stderr_diagnostics_when_root_switch_is_enabled(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], debug: bool | None,
) -> None:
    # Given ordinary content larger than the bounded engine diagnostic channel.
    prompt, system, reply = "prompt-" + "p" * 9000, "ordinary-system", "output-" + "o" * 9000
    with llm_server() as server:
        clients = trust_loopback(monkeypatch, server)
        server.enqueue(Response(completion(choices=choice(message={
            "role": "assistant", "content": reply,
        }), provider_extra={"reasoning": "ordinary-reasoning"})))

        async def exercise() -> None:
            async with open_llm_service(resolved({"primary": node(server)}, debug=debug)) as svc:
                result = await svc.complete(prompt, system=system)
                assert result.text == reply

        # When the real SDK completes one invocation and its owner drains.
        anyio.run(exercise)
        captured = capsys.readouterr()

        # Then only the root opt-in exposes full ordinary content on stderr.
        assert captured.out == ""
        records = debug_records(captured.err)
        if debug is True:
            assert records, "llm.debug=true emitted no invocation diagnostics"
            texts = diagnostic_text(records)
            for expected in (prompt, system, reply, "ordinary-reasoning", " model-canary "):
                assert expected in texts
            assert {record.node for record in records} == {"primary"}
            assert len({record.call_id for record in records}) == 1
        else:
            assert records == () and captured.err == ""
            assert all(client.event_hooks == {"request": [], "response": []} for client in clients)
        assert len(server.records) == 1 and all(client.is_closed for client in clients)


def test_records_every_attempt_when_native_500_retry_succeeds(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    # Given a real retry response followed by success with nonstandard full response fields.
    with llm_server() as server:
        trust_loopback(monkeypatch, server)
        server.enqueue(Response(
            b'{"error":{"message":"retry-body","detail":{"origin":"ordinary-origin"}}}',
            500, (("retry-after-ms", "1"), ("x-request-id", "attempt-one")),
        ))
        server.enqueue(Response(completion(
            choices=choice(message={"role": "assistant", "content": "ordinary-output",
                                    "reasoning_content": "provider-reasoning"}),
            provider_extra={"trace": ["ordinary-extra"]},
        ), headers=(("x-request-id", "attempt-two"),)))

        async def exercise() -> None:
            async with open_llm_service(resolved({
                "primary": node(server, max_retries=1, temperature=0.25, max_output_tokens=123),
            }, debug=True)) as svc:
                assert (await svc.complete("ordinary-prompt")).text == "ordinary-output"

        # When one public invocation delegates retry policy to the native SDK.
        anyio.run(exercise)

        # Then chronological attempts share correlation and retain both raw response payloads.
        assert len(server.records) == 2
        assert server.records[0].body == server.records[1].body
        records = debug_records(capsys.readouterr().err)
        attempts = [(record.stage, record.attempt_no, record.status_code)
                    for record in records if record.stage in {"request", "response"}]
        assert attempts == [("request", 1, None), ("response", 1, 500),
                            ("request", 2, None), ("response", 2, 200)]
        assert len({record.call_id for record in records}) == 1
        assert [record.payload for record in records if record.stage == "request"] == [
            server.records[0].body, server.records[1].body,
        ]
        assert [record.payload for record in records if record.stage == "call"] == [
            server.records[0].body,
        ]
        texts = diagnostic_text(records)
        for expected in ("retry-body", "ordinary-origin", "provider-reasoning", "ordinary-extra",
                         "attempt-one", "attempt-two", "ordinary-prompt", "ordinary-output"):
            assert any(expected in text for text in texts)
        assert [(record.outcome, record.error_code) for record in records
                if record.stage == "result"] == [("succeeded", None)]


def test_preserves_large_non_json_body_when_provider_error_is_mapped_safely(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    # Given a non-JSON HTTP failure with a tail beyond the normal 4096-byte diagnostic cap.
    body = "<html>ordinary-error-" + "e" * 12000 + "-final-tail</html>"
    with llm_server() as server:
        trust_loopback(monkeypatch, server)
        server.enqueue(Response(body.encode(), 502, content_type="text/html"))

        async def exercise() -> LlmError:
            async with open_llm_service(resolved({"primary": node(server)}, debug=True)) as svc:
                with pytest.raises(LlmError) as raised:
                    await svc.complete("ordinary-prompt")
                return raised.value

        # When the native non-JSON error crosses the public safe-error boundary.
        error = anyio.run(exercise)

        # Then debug keeps the entire body while the public exception retains only its safe code.
        assert (error.code, error.status_code) == ("provider_error", 502)
        rendered = str(error) + "".join(traceback.format_exception(error))
        assert "ordinary-error" not in rendered and error.__context__ is None
        records = debug_records(capsys.readouterr().err)
        assert body in diagnostic_text(records)
        assert [(record.outcome, record.error_code) for record in records
                if record.stage == "result"] == [("failed", "provider_error")]


def test_masks_credentials_when_full_diagnostics_preserve_ordinary_payloads(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    # Given credentials in headers, nested response metadata and echoed message content.
    with llm_server() as server:
        clients = trust_loopback(monkeypatch, server)
        server.enqueue(Response(completion(
            choices=choice(message={"role": "assistant", "content": "ordinary-output key-canary"}),
            provider_extra={"api_key": "nested-key-secret", "authorization": "Bearer body-secret",
                            "cookie": "body-cookie-secret", "text": "ordinary-extra"},
        ), headers=(("Set-Cookie", "session=cookie-response-secret; HttpOnly"),
                    ("Authorization", "Bearer response-auth-secret"))))

        async def exercise() -> None:
            async with open_llm_service(resolved({"primary": node(server)}, debug=True)) as svc:
                clients[0].headers.update({"Cookie": "session=cookie-request-secret",
                                           "X-Api-Key": "header-key-secret"})
                await svc.complete("ordinary-prompt key-canary", system="ordinary-system")

        # When full logging observes the actual authenticated request and provider response.
        anyio.run(exercise)
        output = capsys.readouterr().err

        # Then sensitive values are masked without discarding their ordinary neighboring text.
        assert server.records[0].headers["authorization"] == "Bearer key-canary"
        assert server.records[0].headers["cookie"] == "session=cookie-request-secret"
        records = debug_records(output)
        assert records, "debug redaction was not exercised because no diagnostic was emitted"
        for secret in ("key-canary", "nested-key-secret", "body-secret", "body-cookie-secret",
                       "cookie-response-secret", "response-auth-secret", "cookie-request-secret",
                       "header-key-secret"):
            assert secret not in output
        texts = diagnostic_text(records)
        for ordinary in ("ordinary-prompt", "ordinary-output", "ordinary-system", "ordinary-extra"):
            assert any(ordinary in text for text in texts)
