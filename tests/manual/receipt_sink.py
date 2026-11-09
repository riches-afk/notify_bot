from collections.abc import Iterator
from contextlib import contextmanager

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from tests.manual.loopback_server import BoundedHandler, BoundedHttpServer, serve_loopback
from tests.manual.receipt_ledger import ReceiptLedger, TargetName


class _Notification(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="ignore")
    message: str = Field(pattern=r"^(?:http|ws)-[0-9]{5}$", max_length=10)


class ReceiptSink(BoundedHttpServer):
    def __init__(self, ledger: ReceiptLedger, target: TargetName, error_limit: int) -> None:
        super().__init__(_ReceiptHandler, error_limit=error_limit)
        self.ledger = ledger
        self.target = target
        self.status = 200

    @property
    def http_url(self) -> str:
        return f"http://127.0.0.1:{self.server_port}/synthetic-token"

    @property
    def url(self) -> str:
        return f"json://127.0.0.1:{self.server_port}/synthetic-token"


class _ReceiptHandler(BoundedHandler):
    server: ReceiptSink

    def do_POST(self) -> None:
        self.server.request_count += 1
        try:
            size = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self.server.record_error("content_length")
            self.respond(400)
            return
        if not 0 < size <= 4096:
            self.server.record_error("body_limit")
            self.respond(413)
            return
        try:
            notification = _Notification.model_validate_json(self.rfile.read(size))
        except ValidationError:
            self.server.record_error("notification")
            self.respond(400)
            return
        self.server.ledger.record(notification.message, self.server.target)
        self.gated_response(self.server.status)


@contextmanager
def receipt_sink(
    ledger: ReceiptLedger, target: TargetName, *, error_limit: int = 16,
) -> Iterator[ReceiptSink]:
    with serve_loopback(ReceiptSink(ledger, target, error_limit)) as server:
        yield server
