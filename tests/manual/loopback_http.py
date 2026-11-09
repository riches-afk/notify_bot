import json
import threading
from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from relay_engine.domain.errors import ValueConstraintError
from relay_engine.infrastructure.plugin_schemas import HttpOptions
from tests.manual.loopback_payloads import EventPlan
from tests.manual.loopback_server import BoundedHandler, BoundedHttpServer, serve_loopback
from tests.manual.workload_stages import StageGate
from tests.sources.tls_fixture import tls_certificate


@dataclass(frozen=True, slots=True)
class CursorRequest:
    cursor: int


class HttpsFeed(BoundedHttpServer):
    def __init__(self, plan: EventPlan, page_size: int, record_limit: int) -> None:
        if not 1 <= page_size <= 100 or not 1 <= record_limit <= 100:
            raise ValueConstraintError("fixture page size and record limit must be in 1..100")
        super().__init__(_FeedHandler)
        self.plan = plan
        self.page_size = page_size
        self.generated_events = 0
        self.certificate_path = Path()
        self.stage_gate: StageGate | None = None
        self._records: deque[CursorRequest] = deque(maxlen=record_limit)
        self._record_lock = threading.Lock()

    @property
    def url(self) -> str:
        return f"https://127.0.0.1:{self.server_port}/events"

    @property
    def records(self) -> tuple[CursorRequest, ...]:
        with self._record_lock:
            return tuple(self._records)

    def options(self) -> HttpOptions:
        return HttpOptions(
            url=self.url, items_path="items", external_id_path="id", content_path="body",
            content_kind="json", cursor_query_param="cursor", next_checkpoint_path="next",
        )

    def page(self, cursor: int) -> bytes:
        end = min(cursor + self.page_size, self.plan.total)
        if self.stage_gate is not None:
            end = max(cursor, min(end, self.stage_gate.available))
        items = [self.plan.record("http", index) for index in range(cursor, end)]
        with self._record_lock:
            self.request_count += 1
            self.generated_events += len(items)
            self._records.append(CursorRequest(cursor))
        return json.dumps({"items": items, "next": str(end)}, separators=(",", ":")).encode()


class _FeedHandler(BoundedHandler):
    server: HttpsFeed

    def do_GET(self) -> None:
        target = urlsplit(self.path)
        try:
            query = parse_qs(target.query, max_num_fields=1)
            values = query.get("cursor", ["0"])
            cursor = int(values[0])
            if target.path != "/events" or not 0 <= cursor <= self.server.plan.total:
                raise ValueConstraintError("invalid fixture cursor or path")
        except ValueError:
            self.server.record_error("cursor")
            self.respond(400)
            return
        self.gated_response(200, self.server.page(cursor))


@contextmanager
def https_feed(
    plan: EventPlan, *, page_size: int = 100, record_limit: int = 16,
    stage_gate: StageGate | None = None,
) -> Iterator[HttpsFeed]:
    with tls_certificate(prefix="phase7-https-") as tls:
        server = HttpsFeed(plan, page_size, record_limit)
        server.stage_gate = stage_gate
        server.certificate_path = tls.certificate_path
        server.socket = tls.server_context.wrap_socket(
            server.socket, server_side=True, do_handshake_on_connect=False,
        )
        with serve_loopback(server):
            yield server
