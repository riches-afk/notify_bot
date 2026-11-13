import json
from collections.abc import Iterator
from contextlib import contextmanager
from hashlib import sha256
from typing import Final, Literal, assert_never
from unittest.mock import patch

from relay_engine.contracts.source import PollingSource
from relay_engine.domain.http_execution import HttpExecutionSettings
from relay_engine.domain.models import JsonValue
from relay_engine.domain.network import Socks5Proxy
from relay_engine.domain.polymarket import PolymarketSettings
from relay_engine.sources.http_json_poll import HttpJsonPollSource
from relay_engine.sources.polymarket_top10 import PolymarketTop10Source
from tests.application.source_runtime_fixture import RecordingSecrets
from tests.sources.http_fixture import HttpResponse
from tests.sources.polymarket_fixture import event, response

type SourceKind = Literal["http_json_poll", "polymarket_top10"]
SOURCE_KINDS: Final[tuple[SourceKind, ...]] = ("http_json_poll", "polymarket_top10")
BODY_CANARY: Final = "wire-body-private-canary"
HEADER_CANARY: Final = "wire-authorization-private-canary"
PATH_CANARY: Final = "/wire-path-private-canary"


def make_source(kind: SourceKind, endpoint: str, proxy: Socks5Proxy) -> PollingSource:
    match kind:
        case "http_json_poll":
            return HttpJsonPollSource(HttpExecutionSettings(
                endpoint + PATH_CANARY, "payload", "json", proxy=proxy,
                items_path="items", external_id_path="id", cursor_query_param="cursor",
                next_checkpoint_path="next", timeout_seconds=1,
                secret_headers=(("Authorization", "POLL_AUTH"),),
            ), RecordingSecrets({"POLL_AUTH": HEADER_CANARY}))
        case "polymarket_top10":
            return PolymarketTop10Source(
                PolymarketSettings(proxy=proxy, timeout_seconds=1),
                endpoint=endpoint + PATH_CANARY,
            )
        case unreachable:
            assert_never(unreachable)


def wire_response(kind: SourceKind) -> HttpResponse:
    match kind:
        case "http_json_poll":
            return HttpResponse(body=json.dumps({
                "items": [{"id": "wire-event", "payload": BODY_CANARY}], "next": "after-wire",
            }).encode())
        case "polymarket_top10":
            return response([event("wire-event", BODY_CANARY)])
        case unreachable:
            assert_never(unreachable)


def expected_checkpoint(kind: SourceKind) -> JsonValue:
    match kind:
        case "http_json_poll":
            return "after-wire"
        case "polymarket_top10":
            return {"version": 1, "revision": 1,
                    "last_signature": sha256(b'["wire-event"]').hexdigest()}
        case unreachable:
            assert_never(unreachable)


@contextmanager
def without_ambient_proxy() -> Iterator[None]:
    names = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY")
    with patch.dict("os.environ", {name: "" for key in names for name in (key, key.lower())}):
        yield
