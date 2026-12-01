import json
from pathlib import Path

import anyio
import pytest
from pydantic import JsonValue

from relay_engine.application.llm import open_llm
from tests.infrastructure.llm_debug_fixture import debug_records, diagnostic_text
from tests.infrastructure.llm_fixture import Response, completion, llm_server, trust_loopback
from tests.unit.llm_config_fixture import KEY_NAME, NODE


@pytest.mark.parametrize("debug", [None, False, True], ids=["omitted", "false", "true"])
def test_uses_stderr_when_independent_opener_has_root_debug_and_engine_file_setting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str], debug: bool | None,
) -> None:
    # Given an independent LLM opener sharing a root with unrelated engine logging settings.
    with llm_server() as server:
        clients = trust_loopback(monkeypatch, server)
        path, log_file = tmp_path / "relay.yaml", tmp_path / "engine.jsonl"
        section: dict[str, JsonValue] = {"default_node": "primary", "nodes": {"primary": {
            **NODE, "base_url": server.url + "/v1", "max_retries": 0,
        }}}
        if debug is not None:
            section["debug"] = debug
        path.write_text(json.dumps({"schema_version": 1, "llm": section,
                                    "engine": {"log_level": "ERROR", "log_file": str(log_file)}}),
                        encoding="utf-8")
        server.enqueue(Response(completion()))

        async def exercise() -> None:
            async with open_llm(path, environment={KEY_NAME: "standalone-key"}) as svc:
                assert (await svc.complete("standalone-prompt")).text == "reply-canary"

        # When no Runtime owns the independent service's invocation and shutdown.
        anyio.run(exercise)
        captured = capsys.readouterr()

        # Then opt-in full diagnostics use stderr and never create the engine's unrelated file.
        assert captured.out == "" and not log_file.exists()
        records = debug_records(captured.err)
        if debug is True:
            assert records, "independent open_llm did not emit debug diagnostics on stderr"
            assert "standalone-prompt" in diagnostic_text(records)
            assert "reply-canary" in diagnostic_text(records)
            assert "standalone-key" not in captured.err
        else:
            assert captured.err == ""
        assert len(server.records) == 1 and all(client.is_closed for client in clients)
