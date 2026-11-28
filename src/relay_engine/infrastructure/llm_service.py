import asyncio
import logging
import sys
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import AsyncExitStack, asynccontextmanager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from json import JSONDecodeError
from typing import Final, assert_never

from openai import (
    APIConnectionError,
    APIResponseValidationError,
    APIStatusError,
    APITimeoutError,
    AsyncOpenAI,
    DefaultAsyncHttpx2Client,
)
from openai.types import CompletionUsage
from openai.types.chat import ChatCompletion, ChatCompletionMessage, ChatCompletionMessageParam
from openai.types.chat.chat_completion import Choice
from openai.types.chat.chat_completion_message import FunctionCall
from openai.types.chat.completion_create_params import CompletionCreateParamsNonStreaming

from relay_engine.contracts.llm import LlmService
from relay_engine.domain.llm import LlmError, LlmReply, LlmUsage
from relay_engine.infrastructure.llm_config import ResolvedLlmConfiguration
from relay_engine.infrastructure.llm_schema import LlmNodeConfig

_OWNED: Final = ContextVar("relay_llm_operation", default=False)
_EMITTERS: Final = (
    "openai", "openai._base_client", "openai._response", "httpx2",
    "httpcore2.connection", "httpcore2.http11", "httpcore2.http2",
)


class _OwnedLlmFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        return not _OWNED.get()


@contextmanager
def _logging_scope() -> Iterator[None]:
    installed = _OwnedLlmFilter()
    loggers = tuple(logging.getLogger(name) for name in _EMITTERS)
    for logger in loggers:
        logger.addFilter(installed)
    token = _OWNED.set(True)
    try:
        yield
    finally:
        _OWNED.reset(token)
        for logger in loggers:
            logger.removeFilter(installed)


@dataclass(frozen=True, slots=True)
class _Node:
    config: LlmNodeConfig
    client: AsyncOpenAI
    semaphore: asyncio.Semaphore


def _valid_text(text: str) -> bool:
    if not isinstance(text, str) or not text.strip():
        return False
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


class _NativeLlmService:
    def __init__(self, default_node: str, nodes: dict[str, _Node]) -> None:
        self.default_node = default_node
        self.nodes = nodes
        self.closed = False

    async def complete(
        self, prompt: str, *, system: str | None = None, node: str | None = None,
    ) -> LlmReply:
        if self.closed:
            raise LlmError("service_closed")
        if not _valid_text(prompt) or (system is not None and not _valid_text(system)):
            raise LlmError("invalid_request")
        name = self.default_node if node is None else node
        if name not in self.nodes:
            raise LlmError("unknown_node")
        selected = self.nodes[name]
        config = selected.config
        messages: list[ChatCompletionMessageParam] = []
        if system is not None:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})
        parameters: CompletionCreateParamsNonStreaming = {
            "model": config.model, "messages": messages, "stream": False,
        }
        if config.temperature is not None:
            parameters["temperature"] = config.temperature
        if config.max_output_tokens is not None:
            match config.token_limit_parameter:
                case "max_tokens":
                    parameters["max_tokens"] = config.max_output_tokens
                case "max_completion_tokens":
                    parameters["max_completion_tokens"] = config.max_output_tokens
                case unreachable:
                    assert_never(unreachable)
        failure = None
        budget = asyncio.timeout(config.timeout_seconds)
        try:
            async with budget, selected.semaphore:
                if self.closed:
                    raise LlmError("service_closed")
                with _logging_scope():
                    try:
                        response = await selected.client.chat.completions.create(**parameters)
                    except APITimeoutError:
                        failure = LlmError("request_timeout")
                    except APIConnectionError:
                        failure = LlmError("connection_failed")
                    except (APIResponseValidationError, JSONDecodeError, UnicodeDecodeError):
                        failure = LlmError("invalid_response")
                    except APIStatusError as error:
                        status = error.status_code
                        match status:
                            case 401:
                                failure = LlmError("authentication_failed", status)
                            case 403:
                                failure = LlmError("permission_denied", status)
                            case 429:
                                failure = LlmError("rate_limited", status)
                            case _ if 500 <= status < 600:
                                failure = LlmError("provider_error", status)
                            case _:
                                failure = LlmError("request_rejected", status)
        except TimeoutError:
            if not budget.expired():
                raise
            failure = LlmError("total_timeout")
        if failure is not None:
            raise failure
        return _reply(response, name)


def _text(value: object) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


def _tokens(value: object) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _reply(response: ChatCompletion, node: str) -> LlmReply:
    """Check consumed fields because native non-strict parsing can leave unusable model values."""
    choices = getattr(response, "choices", None)
    if (
        not isinstance(response, ChatCompletion)
        or not isinstance(choices, list) or len(choices) != 1
    ):
        raise LlmError("invalid_response")
    choice = choices[0]
    message = getattr(choice, "message", None)
    finish = getattr(choice, "finish_reason", None)
    if (
        not isinstance(choice, Choice) or not isinstance(message, ChatCompletionMessage)
        or getattr(message, "role", None) != "assistant" or not isinstance(finish, str)
    ):
        raise LlmError("invalid_response")
    refusal = message.refusal
    if refusal is not None and not isinstance(refusal, str):
        raise LlmError("invalid_response")
    if refusal or finish == "content_filter":
        raise LlmError("refused")
    tools = message.tool_calls
    function = message.function_call
    if (
        (tools is not None and not isinstance(tools, list))
        or (function is not None and not isinstance(function, FunctionCall))
    ):
        raise LlmError("invalid_response")
    if tools or function is not None:
        raise LlmError("unsupported_response")
    content = message.content
    match finish:
        case "stop":
            if not isinstance(content, str):
                raise LlmError("invalid_response")
            text, complete = content, True
        case "length":
            if content is not None and not isinstance(content, str):
                raise LlmError("invalid_response")
            text, complete = content if content is not None else "", False
        case _:
            raise LlmError("unsupported_response")
    usage = getattr(response, "usage", None)
    consumed_usage = None
    if isinstance(usage, CompletionUsage):
        counts = (
            _tokens(getattr(usage, "prompt_tokens", None)),
            _tokens(getattr(usage, "completion_tokens", None)),
            _tokens(getattr(usage, "total_tokens", None)),
        )
        if any(value is not None for value in counts):
            consumed_usage = LlmUsage(*counts)
    return LlmReply(
        text=text, node=node, finish_reason=finish, complete=complete,
        model=_text(getattr(response, "model", None)),
        response_id=_text(getattr(response, "id", None)), usage=consumed_usage,
    )


@asynccontextmanager
async def open_llm_service(resolved: ResolvedLlmConfiguration) -> AsyncIterator[LlmService]:
    """Own native clients; callers must drain business calls before leaving this context."""
    stack = AsyncExitStack()
    nodes: dict[str, _Node] = {}
    service = _NativeLlmService(resolved.config.default_node, nodes)
    first_close_failure: BaseException | None = None

    async def close_resource(close: Callable[[], Awaitable[None]]) -> None:
        nonlocal first_close_failure
        outcome, = await asyncio.gather(close(), return_exceptions=True)
        if outcome is not None and first_close_failure is None:
            first_close_failure = outcome

    try:
        with _logging_scope():
            for name, config in resolved.config.nodes.items():
                owner = AsyncExitStack()
                stack.push_async_callback(close_resource, owner.aclose)
                http = DefaultAsyncHttpx2Client(
                    trust_env=False, follow_redirects=False, verify=True,
                )
                owner.push_async_callback(http.aclose)
                client = AsyncOpenAI(
                    api_key=resolved.api_keys[config.api_key_env], base_url=config.base_url,
                    max_retries=config.max_retries, timeout=config.request_timeout_seconds,
                    http_client=http,
                )
                owner.pop_all()
                owner.push_async_callback(client.close)
                nodes[name] = _Node(config, client, asyncio.Semaphore(config.max_concurrency))
        yield service
    finally:
        service.closed = True
        primary = sys.exception()
        cancellation = None
        with _logging_scope():
            close = asyncio.create_task(stack.aclose())
            collector = asyncio.gather(close, return_exceptions=True)
            while not collector.done():
                try:
                    await asyncio.shield(collector)
                except asyncio.CancelledError as interrupted:
                    if cancellation is None and first_close_failure is None:
                        cancellation = interrupted
            if primary is not None:
                raise primary
            if cancellation is not None:
                raise cancellation
            close.result()
            if first_close_failure is not None:
                raise first_close_failure
