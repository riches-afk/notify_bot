import json
import sqlite3
from contextlib import closing
from hashlib import sha256

import anyio
import pytest

from relay_engine.domain.models import InboundMessage, TextContent
from tests.application.polymarket_llm_delivery_data import (
    COMPACT_TEXT,
    PARENT_TITLE,
    election_page,
)
from tests.application.test_polymarket_llm_transport import (
    Transport,
)
from tests.application.test_polymarket_llm_transport import (
    transport as transport,
)
from tests.infrastructure.llm_fixture import Response, choice, completion
from tests.sources.polymarket_fixture import event, response
from tests.sources.polymarket_summary_fixture import assert_rich_content


@pytest.mark.parametrize("streaming", [False, True], ids=["polling", "streaming"])
def test_persists_one_mixed_digest_when_one_parent_provider_call_fails(
    transport: Transport, streaming: bool,
) -> None:
    # Given three native events and success/failure/success from the real SDK transport.
    second = "Which city will host the 2032 international games?"
    third = "Which team will win the 2028 continental championship?"
    page = [*election_page(), event("games", second), event("championship", third)]
    for _ in range(2):
        transport.source.enqueue(response(page))
    replies = (
        json.dumps({"title": "2027 French presidential election winner", "markets": [
            {"id": 7, "label": "Camille Dupont"}, {"id": 2, "label": "Alex Martin"},
        ]}),
        json.dumps({"title": "2028 championship winner", "markets": []}),
    )
    transport.llm.enqueue(Response(completion(choices=choice(message={
        "role": "assistant", "content": replies[0],
    }))))
    transport.llm.enqueue(Response(b'{"error":{"message":"rate limit"}}', status=429))
    transport.llm.enqueue(Response(completion(choices=choice(message={
        "role": "assistant", "content": replies[1],
    }))))
    expected = (COMPACT_TEXT + f"\n\n02 · {second} "
                "(https://polymarket.com/event/event-games)\nVol：12.5 · Mkts：0/0\n\n"
                "03 · 2028 championship winner (https://polymarket.com/event/event-championship)\n"
                "Vol：12.5 · Mkts：0/0")
    signature = sha256(b'["election","games","championship"]').hexdigest()

    async def exercise() -> None:
        async with transport.scope(streaming) as session:
            assert transport.llm.records == []
            # When one poll completes every parent, then the unchanged page is polled again.
            with anyio.fail_after(10):
                await transport.scheduler.jobs[0].operation()
                assert await session._router.run_once() == 1
                assert await session._dispatcher.run_once() == 1
                request = transport.destination.clients[0].requests.get_nowait()
                await transport.scheduler.jobs[0].operation()
            # Then a single mixed notification and checkpoint are committed without reinference.
            content = assert_rich_content(request.content, expected)
            assert await session.repository.get_checkpoint("feed") == {
                "version": 1, "last_signature": signature, "revision": 1,
            }
            assert await session._router.run_once() == 0
        with closing(sqlite3.connect(transport.path)) as connection:
            row = connection.execute(
                "SELECT e.payload_json, d.content_json, e.external_id, e.route_config_hash, "
                "e.status, d.status FROM incoming_events e "
                "JOIN deliveries d ON d.event_id=e.id",
            ).fetchall()
            assert len(row) == 1
            stored, delivered, identity, config_hash, event_state, delivery_state = row[0]
            assert InboundMessage.model_validate_json(stored).content == content
            assert TextContent.model_validate_json(delivered) == content
            assert identity == f"polymarket-top10:v1:1:{signature}"
            assert config_hash == transport.parsed.snapshot.config_hash
            assert (event_state, delivery_state) == ("routed", "succeeded")

    anyio.run(exercise)
    requests = []
    for record in transport.llm.records:
        assert isinstance(record.body, dict)
        messages = record.body["messages"]
        assert isinstance(messages, list)
        user = messages[1]
        assert isinstance(user, dict)
        prompt = user["content"]
        assert isinstance(prompt, str)
        requests.append(json.loads(prompt))
    assert [document["title"] for document in requests] == [PARENT_TITLE, second, third]
    assert [[market["id"] for market in document["markets"]] for document in requests] == [
        [7, 2], [], [],
    ]
    assert transport.source.records.qsize() == 2
    fallbacks = [report for report in transport.reports.items
                 if report.code == "summary_shortening_fallback"]
    fallback, = fallbacks
    assert fallback.detail is not None
    assert (fallback.detail.parent_slot, fallback.detail.parent_count,
            fallback.detail.child_count, fallback.detail.code) == (2, 1, 0, "rate_limited")
