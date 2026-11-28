from collections.abc import Callable
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

import httpx

from relay_engine.application.polling import open_polling
from relay_engine.application.streaming import open_streaming
from relay_engine.domain.models import MAX_EVENT_BYTES
from relay_engine.domain.polling import SourceError
from relay_engine.domain.polymarket import PolymarketSettings, prepare_observation
from relay_engine.domain.polymarket_rendering import ParentTitleReplacement, render_replacements
from relay_engine.domain.polymarket_summary import prepare_page
from relay_engine.infrastructure.sqlite_connection import SqliteSettings
from relay_engine.sources.polymarket_top10 import PolymarketTop10Source
from tests.application.polling_fixture import GatedScheduler, Reports
from tests.application.polymarket_fixture import polymarket_config
from tests.application.source_runtime_fixture import RecordingSecrets, source_configuration
from tests.application.ws_supervisor_fixture import StreamReports
from tests.sources.http_fixture import https_server
from tests.sources.polymarket_fixture import event, response
from tests.sources.polymarket_mixed_fixture import MIXED_NOW


class PolymarketCallerLimitTests(IsolatedAsyncioTestCase):
    async def test_rejects_expanding_candidate_when_caller_cap_is_smaller_than_engine(self) -> None:
        # Given an original that fits the caller cap exactly and an equal-length escaped title.
        wire = event("bounded", "x" * 80)
        original = prepare_observation(prepare_page([wire], now=MIXED_NOW), None, MAX_EVENT_BYTES)
        cap = len(original.original_batch.events[0].model_dump_json().encode("utf-8"))
        parsed = source_configuration([polymarket_config()])
        with TemporaryDirectory() as directory, https_server() as server:
            created: list[PolymarketTop10Source] = []

            def trusted_source(
                settings: PolymarketSettings, *,
                on_parse_fallback: Callable[[int], None] | None = None,
                exclude_tag_ids: frozenset[str] = frozenset(),
            ) -> PolymarketTop10Source:
                source = PolymarketTop10Source(
                    settings, endpoint=server.url + "/events",
                    on_parse_fallback=on_parse_fallback, exclude_tag_ids=exclude_tag_ids,
                    client_factory=lambda: httpx.AsyncClient(
                        verify=server.ssl_context, trust_env=False,
                    ),
                )
                created.append(source)
                return source

            with patch("relay_engine.application.polymarket_factory.PolymarketTop10Source",
                       trusted_source):
                for streaming in (False, True):
                    scheduler = GatedScheduler()
                    settings = SqliteSettings(
                        Path(directory) / f"{streaming}.db", max_event_bytes=cap,
                    )
                    # When each real public opener constructs its native acquisition source.
                    context = (open_streaming(
                        settings, parsed=parsed, secrets=RecordingSecrets(), reporter=Reports(),
                        stream_reporter=StreamReports(), scheduler_factory=scheduler.factory,
                    ) if streaming else open_polling(
                        settings, parsed=parsed, secrets=RecordingSecrets(), reporter=Reports(),
                        scheduler_factory=scheduler.factory,
                    ))
                    with self.subTest(streaming=streaming):
                        async with context:
                            server.enqueue(response([wire]))
                            observation = await created[-1].fetch_observation(None)
                            self.assertEqual(observation.original_batch, original.original_batch)
                            # Then the frozen plan rejects serialization growth before storage.
                            with self.assertRaises(SourceError) as raised:
                                render_replacements(observation, (
                                    ParentTitleReplacement(1, '"' * 80, ()),
                                ))
                            self.assertEqual(raised.exception.code, "limit")
