import asyncio
import json
from collections.abc import Callable
from typing import assert_never

from relay_engine.clients.apprise_api import NotifyFormat
from relay_engine.clients.apprise_preparation import destination_reference, prepare_notifier
from relay_engine.contracts.client_execution import BlockingSendRunner
from relay_engine.contracts.secrets import SecretProvider
from relay_engine.domain.client_options import AppriseOptions, ClientExecutionPolicy
from relay_engine.domain.errors import ConfigurationError, SendError, ValueConstraintError
from relay_engine.domain.models import (
    ClientCapabilities,
    DeliveryRequest,
    JsonContent,
    JsonValue,
    SendResult,
    TextContent,
)


class AppriseClient:
    def __init__(
        self, options: AppriseOptions, secrets: SecretProvider, runner: BlockingSendRunner,
    ) -> None:
        self._options = options
        self._secrets = secrets
        self._runner = runner
        self._closed = False
        self._inflight = 0
        self._idle = asyncio.Event()
        self._idle.set()

    @property
    def capabilities(self) -> ClientCapabilities:
        return ClientCapabilities(content_kinds=frozenset({"text", "json"}), supports_reply=False)

    @property
    def execution_policy(self) -> ClientExecutionPolicy:
        return ClientExecutionPolicy(self._options.timeout_seconds, self._options.max_concurrency)

    async def validate_destination(self, destination: dict[str, JsonValue]) -> None:
        def validate() -> SendResult:
            prepare_notifier(self._url(destination), self._options)
            return SendResult()

        await self._run(validate)

    async def send(self, request: DeliveryRequest) -> SendResult:
        def send() -> SendResult:
            notifier = prepare_notifier(self._url(request.destination), self._options)
            match request.content:
                case TextContent(text=text):
                    body = text
                case JsonContent(value=value):
                    body = json.dumps(
                        value, sort_keys=True, separators=(",", ":"),
                        ensure_ascii=False, allow_nan=False,
                    )
                case unreachable:
                    assert_never(unreachable)
            if not body:
                raise SendError("permanent", code="send_permanent")
            if notifier.notify(body=body, title="", body_format=NotifyFormat.TEXT):
                return SendResult()
            raise SendError("unknown", code="send_unknown")

        return await self._run(send)

    async def aclose(self) -> None:
        self._closed = True
        cancellation = None
        while not self._idle.is_set():
            try:
                await self._idle.wait()
            except asyncio.CancelledError as interrupted:
                if cancellation is None:
                    cancellation = interrupted
        if cancellation is not None:
            raise cancellation

    def _url(self, destination: dict[str, JsonValue]) -> str:
        name = destination_reference(destination)
        try:
            return self._secrets.get(name)
        except ConfigurationError:
            raise SendError("permanent", code="secret_missing") from None

    async def _run(self, operation: Callable[[], SendResult]) -> SendResult:
        if self._closed:
            raise ValueConstraintError("Apprise client is closed")
        self._inflight += 1
        self._idle.clear()
        try:
            return await self._runner.run(operation)
        finally:
            self._inflight -= 1
            if self._inflight == 0:
                self._idle.set()
