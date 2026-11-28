import asyncio
import json
import os
import subprocess
import sys
import traceback
from pathlib import Path
from typing import Never

import pytest

from relay_engine.application.llm import open_llm
from relay_engine.domain.errors import ConfigurationError
from tests.infrastructure.llm_fixture import Response, completion, llm_server, trust_loopback
from tests.unit.config_fixture import ENVIRONMENT, MINIMAL
from tests.unit.llm_config_fixture import KEY_NAME, MIXED_ROOT, NODE, llm_text


@pytest.mark.parametrize("ambient", [False, True])
def test_completes_default_and_named_calls_when_cli_accepts_the_same_shared_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ambient: bool,
) -> None:
    # Given one CLI-compatible relay document with pipeline sections and two LLM nodes.
    with llm_server() as server:
        clients = trust_loopback(monkeypatch, server)
        path = tmp_path / "relay.yaml"
        primary = {**NODE, "base_url": server.url + "/primary/v1", "max_retries": 0}
        named = {**primary, "model": " named-model ", "api_key_env": "NAMED_LLM_KEY",
                 "base_url": server.url + "/named/v1"}
        path.write_text(MINIMAL + "\nllm: " + json.dumps({
            "default_node": "primary", "nodes": {"primary": primary, "named": named},
        }), encoding="utf-8")
        keys = {KEY_NAME: "primary-key", "NAMED_LLM_KEY": "named-key"}
        checked = subprocess.run(
            [sys.executable, "-B", "-m", "relay_engine", "config", "check", "-c", str(path)],
            env={**ENVIRONMENT, **keys, "PYTHONPATH": "src", "PYTHONDONTWRITEBYTECODE": "1",
                 "TMPDIR": os.environ["TMPDIR"]},
            capture_output=True, text=True, check=False, timeout=10,
        )
        assert checked.returncode == 0, checked.stderr
        assert checked.stdout.startswith("configuration valid:") and checked.stderr == ""
        for name, value in keys.items():
            monkeypatch.setenv(name, value)
        server.enqueue(Response(completion()))
        server.enqueue(Response(completion()))

        async def exercise() -> None:
            async with open_llm(path, environment=None if ambient else keys) as service:
                assert server.records == []
                first = await service.complete(" prompt-one ", system=" system-one ")
                second = await service.complete(" prompt-two ", node="named")
                assert (first.node, second.node) == ("primary", "named")
                assert first.text == second.text == "reply-canary"

        # When the public opener consumes the exact file already accepted by config check.
        asyncio.run(exercise())

        # Then default/named native TLS calls preserve text and each owner closes normally.
        assert [record.path for record in server.records] == [
            "/primary/v1/chat/completions", "/named/v1/chat/completions",
        ]
        assert [record.headers["authorization"] for record in server.records] == [
            "Bearer primary-key", "Bearer named-key",
        ]
        assert server.records[0].body == {
            "model": NODE["model"], "stream": False,
            "messages": [{"role": "system", "content": " system-one "},
                         {"role": "user", "content": " prompt-one "}],
        }
        assert server.records[1].body == {
            "model": " named-model ", "stream": False,
            "messages": [{"role": "user", "content": " prompt-two "}],
        }
        assert len(clients) == 2 and all(client.is_closed for client in clients)
        assert tuple(tmp_path.iterdir()) == (path,)


def test_opens_llm_only_when_mixed_root_has_unusable_pipeline_bindings_and_secrets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given structurally valid pipeline settings with unavailable plugins, references and keys.
    with llm_server() as server:
        clients = trust_loopback(monkeypatch, server)
        path = tmp_path / "relay.yaml"
        path.write_text(MIXED_ROOT + llm_text({
            **NODE, "base_url": server.url + "/llm/v1", "max_retries": 0,
        }), encoding="utf-8")

        def forbidden() -> Never:
            pytest.fail("LLM opener initialized unrelated pipeline resources")

        monkeypatch.setattr("relay_engine.application.runtime.Runtime.__init__", forbidden)
        monkeypatch.setattr("relay_engine.infrastructure.registry.Registry.__init__", forbidden)
        monkeypatch.setattr("relay_engine.infrastructure.registry.entry_points", forbidden)
        monkeypatch.setattr("sqlite3.connect", forbidden)
        server.enqueue(Response(completion()))

        async def exercise() -> None:
            async with open_llm(path, environment={KEY_NAME: "only-llm-key"}) as service:
                assert server.records == []
                assert (await service.complete("prompt")).text == "reply-canary"

        # When opening LLM with only its configured key, despite unrelated operational defects.
        asyncio.run(exercise())

        # Then only the native LLM resource exists and no SQLite/runtime state was created.
        assert len(clients) == 1 and clients[0].is_closed
        assert len(server.records) == 1 and tuple(tmp_path.iterdir()) == (path,)


@pytest.mark.parametrize(("root", "section", "environment"), [
    (MINIMAL, "", {}), (MINIMAL, "\nllm: null", {}),
    (MINIMAL, llm_text(), {}),
    (MINIMAL + "\nprivate-root-canary: true", llm_text(), {KEY_NAME: "key"}),
])
def test_fails_before_native_factory_when_llm_is_missing_keys_empty_or_root_invalid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    root: str, section: str, environment: dict[str, str],
) -> None:
    # Given absent/null LLM, explicit empty environment despite an ambient key, or bad root schema.
    path = tmp_path / "relay.yaml"
    path.write_text(root + section, encoding="utf-8")
    monkeypatch.setenv(KEY_NAME, "ambient-key-canary")

    def forbidden() -> Never:
        pytest.fail("invalid opener preflight constructed a native client")

    monkeypatch.setattr(
        "relay_engine.infrastructure.llm_service.DefaultAsyncHttpx2Client", forbidden,
    )
    monkeypatch.setattr("relay_engine.infrastructure.llm_service.AsyncOpenAI", forbidden)

    async def exercise() -> None:
        async with open_llm(path, environment=environment):
            pytest.fail("invalid preflight must not enter the context")

    # When the public opener validates and resolves the complete shared document.
    with pytest.raises(ConfigurationError) as raised:
        asyncio.run(exercise())

    # Then safe preflight errors contain no dynamic input and leave no runtime artifacts.
    error = raised.value
    assert error.__context__ is None and error.__cause__ is None
    rendered = repr(error) + "".join(traceback.format_exception(error))
    assert "private-root-canary" not in rendered and "ambient-key-canary" not in rendered
    assert tuple(tmp_path.iterdir()) == (path,)
