import asyncio
import sys
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass
from typing import Final, Literal, assert_never
from uuid import uuid4

import httpx2
from anyio import CancelScope
from openai.types.chat.completion_create_params import CompletionCreateParamsNonStreaming
from pydantic import JsonValue, TypeAdapter, ValidationError

from relay_engine.contracts.llm_debug import LlmDebugSink
from relay_engine.domain.llm import LlmError, LlmReply
from relay_engine.domain.llm_debug import LlmDebugRecord
from relay_engine.infrastructure.json_logging import _drain
from relay_engine.infrastructure.llm_redaction import LlmRedactor, sensitive_name

_JSON: Final = TypeAdapter(JsonValue)


@dataclass(frozen=True, slots=True)
class LlmDiagnostics:
    sink: LlmDebugSink
    api_keys: tuple[str, ...]


class _Call:
    """Own the mutable attempt sequence, redaction observations and reply for one logical call."""

    def __init__(self, diagnostics: LlmDiagnostics, node: str) -> None:
        self.sink = diagnostics.sink
        self.redactor = LlmRedactor(diagnostics.api_keys)
        self.node = node
        self.call_id = uuid4().hex
        self.started = time.monotonic()
        self.attempt_started = self.started
        self.attempt_no = 0
        self.reply: LlmReply | None = None
        self.records: list[LlmDebugRecord] = []
        self.sdk_errors: list[JsonValue] = []

    def record(self, stage: Literal["call", "request", "response", "result"]) -> LlmDebugRecord:
        return LlmDebugRecord(
            call_id=self.call_id, node=self.node, stage=stage,
            timestamp_ms=time.time_ns() // 1_000_000,
            duration_ms=int((time.monotonic() - self.started) * 1000),
            attempt_no=self.attempt_no or None,
        )

    def add(self, record: LlmDebugRecord) -> None:
        self.redactor.observe_headers(record.headers)
        self.redactor.observe(record.payload)
        for value in (record.body, record.error_message, record.url):
            self.redactor.observe(value)
        for _, value in record.headers:
            self.redactor.observe(value)
        self.records.append(record)

    def redacted(self, record: LlmDebugRecord) -> LlmDebugRecord:
        return record.model_copy(update={
            "node": self.redactor.text(record.node),
            "url": None if record.url is None else self.redactor.text(record.url),
            "headers": tuple((self.redactor.text(name), "[REDACTED]" if sensitive_name(name)
                              else self.redactor.text(value)) for name, value in record.headers),
            "body": None if record.body is None else self.redactor.text(record.body),
            "payload": self.redactor.value(record.payload),
            "error_type": (None if record.error_type is None
                           else self.redactor.text(record.error_type)),
            "error_message": (None if record.error_message is None
                              else self.redactor.text(record.error_message)),
        })

    def capture(self, record: LlmDebugRecord, body: bytes | None) -> None:
        if body is not None:
            encoding = "utf-8"
            try:
                text = body.decode(encoding)
            except UnicodeDecodeError:
                encoding, text = "latin-1", body.decode("latin-1")
            payload = None
            try:
                payload = _JSON.validate_json(text)
            except ValidationError:
                payload = text
            record = record.model_copy(update={
                "body": text, "body_encoding": encoding, "payload": payload,
            })
        self.add(record)

    def record_error(self, error: BaseException) -> None:
        current: BaseException | None = error
        while current is not None:
            self.sdk_errors.append({
                "error_type": type(current).__name__, "error_message": str(current),
            })
            cause = current.__cause__
            current = current.__context__ if cause is None else cause

    async def result(self, failure: BaseException | None) -> None:
        record = self.record("result")
        match failure:
            case None:
                record = record.model_copy(update={
                    "outcome": "succeeded", "payload": _JSON.validate_python(asdict(self.reply))
                    if self.reply is not None else None,
                })
            case asyncio.CancelledError():
                record = record.model_copy(update={"outcome": "cancelled"})
            case LlmError():
                record = record.model_copy(update={
                    "outcome": "timeout" if failure.code in {"total_timeout", "request_timeout"}
                    else "failed", "error_code": failure.code, "status_code": failure.status_code,
                    "error_type": type(failure).__name__, "error_message": str(failure),
                })
            case BaseException():
                record = record.model_copy(update={
                    "outcome": "failed", "error_type": type(failure).__name__,
                    "error_message": str(failure),
                })
            case unreachable:
                assert_never(unreachable)
        if self.sdk_errors:
            record = record.model_copy(update={"payload": {"sdk_errors": self.sdk_errors}})
        self.add(record)
        primary = sys.exception()

        async def publish() -> None:
            for observed in self.records:
                await self.sink.publish_llm_debug(self.redacted(observed))

        interrupted = None
        try:
            with CancelScope(shield=True):
                await _drain(publish())
        except asyncio.CancelledError as cancellation:
            interrupted = cancellation
        if primary is None and interrupted is not None:
            raise interrupted


_CURRENT: Final[ContextVar[_Call]] = ContextVar("relay_llm_debug_call")


async def record_request(request: httpx2.Request) -> None:
    call = _CURRENT.get()
    call.attempt_no += 1
    call.attempt_started = time.monotonic()
    record = call.record("request").model_copy(update={
        "method": request.method, "url": str(request.url),
        "headers": tuple(request.headers.multi_items()), "body_complete": True,
    })
    call.capture(record, await request.aread())


async def record_response(response: httpx2.Response) -> None:
    call = _CURRENT.get()
    body = None
    try:
        body = await response.aread()
    finally:
        failure = sys.exception()
        record = call.record("response").model_copy(update={
            "method": response.request.method, "url": str(response.request.url),
            "headers": tuple(response.headers.multi_items()), "status_code": response.status_code,
            "duration_ms": int((time.monotonic() - call.attempt_started) * 1000),
            "body_complete": body is not None,
            "error_type": None if failure is None else type(failure).__name__,
            "error_message": None if failure is None else str(failure),
        })
        call.capture(record, body)


@asynccontextmanager
async def trace_call(
    diagnostics: LlmDiagnostics | None, node: str, parameters: CompletionCreateParamsNonStreaming,
) -> AsyncIterator[_Call | None]:
    if diagnostics is None:
        yield None
        return
    call = _Call(diagnostics, node)
    token = _CURRENT.set(call)
    try:
        call.add(call.record("call").model_copy(update={
            "payload": _JSON.validate_python(parameters),
        }))
        yield call
    finally:
        primary = sys.exception()
        try:
            await call.result(primary)
        finally:
            _CURRENT.reset(token)
