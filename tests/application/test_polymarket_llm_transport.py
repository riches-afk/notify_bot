import json
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import AbstractAsyncContextManager, closing
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from unittest.mock import Mock

import anyio
import pytest
from httpx import AsyncClient, Limits

from relay_engine.application.polling import open_polling
from relay_engine.application.polling_session import PollingSession
from relay_engine.application.streaming import open_streaming
from relay_engine.domain.models import InboundMessage, TextContent
from relay_engine.domain.polymarket import PolymarketSettings
from relay_engine.infrastructure.config import ParsedConfiguration, parse_configuration
from relay_engine.infrastructure.registry import Registry, builtin_registry
from relay_engine.infrastructure.sqlite_connection import SqliteSettings
from relay_engine.sources.polymarket_top10 import PolymarketTop10Source
from tests.application.dispatcher_fixture import DispatchFactory, UnusedSecrets
from tests.application.polling_fixture import GatedScheduler, Reports
from tests.application.polymarket_llm_delivery_data import (
    ALEX_QUESTION,
    CAMILLE_QUESTION,
    CHECKPOINT,
    COMPACT_REPLY,
    COMPACT_TEXT,
    IDENTITY,
    ORIGINAL_TEXT,
    PARENT_TITLE,
    election_page,
)
from tests.application.ws_supervisor_fixture import StreamReports
from tests.infrastructure.llm_fixture import (
    LlmServer,
    Response,
    choice,
    completion,
    llm_server,
    node,
    trust_loopback,
)
from tests.sources.http_fixture import HttpsServer, https_server
from tests.sources.polymarket_fixture import response


@dataclass(frozen=True, slots=True)
class Transport:
    path: Path
    config_path: Path
    parsed: ParsedConfiguration
    source: HttpsServer
    llm: LlmServer
    destination: DispatchFactory
    scheduler: GatedScheduler
    reports: Reports

    def scope(self, streaming: bool) -> AbstractAsyncContextManager[PollingSession]:
        opener = (partial(open_streaming, stream_reporter=StreamReports())
                  if streaming else open_polling)
        return opener(
            SqliteSettings(self.path), parsed=self.parsed, secrets=UnusedSecrets(),
            reporter=self.reports, registry=None, scheduler_factory=self.scheduler.factory,
            llm_config_path=self.config_path, llm_environment={"LLM_KEY": "key-canary"},
            clock=lambda: 600_000, jitter=lambda: 1.0,
        )


@pytest.fixture
def transport(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Transport]:
    with llm_server() as llm, https_server() as source:
        owned_clients = trust_loopback(monkeypatch, llm)
        destination = DispatchFactory()
        registry = Registry()
        registry.register("clients", "apprise", destination)
        monkeypatch.setattr(
            "relay_engine.application.client_registry.client_registry", Mock(return_value=registry),
        )

        def native(
            settings: PolymarketSettings, *,
            on_parse_fallback: Callable[[int], None] | None = None,
            exclude_tag_ids: frozenset[str] = frozenset(),
        ) -> PolymarketTop10Source:
            return PolymarketTop10Source(
                settings, endpoint=source.url + "/events", on_parse_fallback=on_parse_fallback,
                exclude_tag_ids=exclude_tag_ids,
                client_factory=lambda: AsyncClient(
                    verify=source.ssl_context, trust_env=False, follow_redirects=False,
                    timeout=4, limits=Limits(max_connections=1, max_keepalive_connections=1),
                ),
            )

        monkeypatch.setattr("relay_engine.application.polymarket_factory.PolymarketTop10Source",
                            native)
        path = tmp_path / "inbox.db"
        config_path = tmp_path / "relay.json"
        text = json.dumps({
            "schema_version": 1, "storage": {"sqlite_path": str(path)},
            "llm": {"default_node": "summary", "nodes": {"summary": node(
                llm, timeout_seconds=4, request_timeout_seconds=2,
            ).model_dump(mode="json")}},
            "sources": [{"id": "feed", "plugin": "polymarket_top10", "interval_seconds": 3600,
                         "timeout_seconds": 4, "options": {"llm_summary": {
                             "enabled": True, "node": "summary", "timeout_seconds": 3,
                         }}}],
            "clients": [{"id": "output", "plugin": "apprise"}],
            "targets": [{"id": "destination", "client_id": "output",
                         "destination": {"url_env": "OUTPUT_URL"}}],
            "routes": [{"id": "forward", "source_ids": ["feed"],
                        "target_ids": ["destination"]}],
        })
        config_path.write_text(text, encoding="utf-8")
        parsed = parse_configuration(text, builtin_registry(), {
            "LLM_KEY": "key-canary", "OUTPUT_URL": "fake://loopback",
        })
        yield Transport(path, config_path, parsed, source, llm, destination,
                        GatedScheduler(), Reports())
        assert len(owned_clients) == 1 and owned_clients[0].is_closed
        assert len(destination.clients) == 1 and destination.clients[0].closed


@dataclass(frozen=True, slots=True)
class Outcome:
    response: Response
    text: str
    fallback: tuple[str, str, str | None, int | None] | None = None


@pytest.mark.parametrize("streaming", [False, True], ids=["polling", "streaming"])
@pytest.mark.parametrize("outcome", [
    pytest.param(Outcome(Response(completion(choices=choice(message={
        "role": "assistant", "content": COMPACT_REPLY,
    }))), COMPACT_TEXT), id="compact"),
    pytest.param(Outcome(Response(b'{"error":{"message":"loopback rate limit"}}', status=429),
                         ORIGINAL_TEXT, ("call", "llm_error", "rate_limited", 429)), id="provider"),
    pytest.param(Outcome(Response(completion(choices=choice(message={
        "role": "assistant", "content": "{",
    }))), ORIGINAL_TEXT, ("json", "invalid_json", None, None)), id="invalid-reply"),
])
def test_delivers_selected_durable_text_when_native_summary_uses_real_llm_transport(
    transport: Transport, streaming: bool, outcome: Outcome,
) -> None:
    # Given native acquisition and the independent SDK each have a trusted TLS loopback origin.
    transport.source.enqueue(response(election_page()))
    transport.llm.enqueue(outcome.response)

    async def exercise() -> None:
        async with transport.scope(streaming) as session:
            assert transport.llm.records == []
            assert not transport.scheduler.started.is_set()
            # When the default native callback acquires, shortens and durably routes one batch.
            with anyio.fail_after(8):
                await transport.scheduler.jobs[0].operation()
                assert await session._router.run_once() == 1
                assert await session._dispatcher.run_once() == 1
            request = transport.destination.clients[0].requests.get_nowait()
            # Then the selected text and original identity reach storage and the fake destination.
            assert request.content == TextContent(text=outcome.text)
            assert (request.route_id, request.target_id) == ("forward", "destination")
            assert await session.repository.get_checkpoint("feed") == CHECKPOINT
        with closing(sqlite3.connect(transport.path)) as connection:
            row = connection.execute(
                "SELECT e.payload_json, d.content_json, e.external_id, e.route_config_hash, "
                "e.status, d.status, d.attempts FROM incoming_events e "
                "JOIN deliveries d ON d.event_id=e.id WHERE d.id=? AND e.id=?",
                (request.delivery_id, request.event_id),
            ).fetchone()
            assert row is not None
            stored = InboundMessage.model_validate_json(row[0])
            assert stored.content == TextContent(text=outcome.text)
            assert TextContent.model_validate_json(row[1]) == TextContent(text=outcome.text)
            assert row[2:] == (IDENTITY, transport.parsed.snapshot.config_hash,
                               "routed", "succeeded", 1)

    anyio.run(exercise)
    assert len(transport.llm.records) == 1
    record, = transport.llm.records
    assert record.path == "/private-prefix/v1/chat/completions"
    assert record.headers["authorization"] == "Bearer key-canary"
    assert isinstance(record.body, dict)
    assert (record.body["model"], record.body["stream"]) == (" model-canary ", False)
    messages = record.body["messages"]
    assert isinstance(messages, list) and len(messages) == 2
    system, user = messages
    assert isinstance(system, dict) and system["role"] == "system"
    assert isinstance(user, dict) and user["role"] == "user"
    prompt = user["content"]
    assert isinstance(prompt, str)
    assert json.loads(prompt)["parents"] == [{
        "ordinal": 1, "title": PARENT_TITLE, "kind": "unknown", "children": [
            {"ordinal": 7, "label": CAMILLE_QUESTION, "outcome_label": "Yes"},
            {"ordinal": 2, "label": ALEX_QUESTION, "outcome_label": "Yes"},
        ],
    }]
    assert transport.source.records.qsize() == 1
    if outcome.fallback is None:
        assert [report.code for report in transport.reports.items] == ["poll_ok"]
    else:
        assert [report.code for report in transport.reports.items] == [
            "summary_shortening_fallback", "poll_ok",
        ]
        detail = transport.reports.items[0].detail
        assert detail is not None
        assert (detail.stage, detail.failure_code, detail.code,
                detail.status_code) == outcome.fallback
