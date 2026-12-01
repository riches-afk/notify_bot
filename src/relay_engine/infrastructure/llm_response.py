from openai.types import CompletionUsage
from openai.types.chat import ChatCompletion, ChatCompletionMessage
from openai.types.chat.chat_completion import Choice
from openai.types.chat.chat_completion_message import FunctionCall
from pydantic import JsonValue

from relay_engine.domain.llm import LlmError, LlmReply, LlmUsage


def _text(value: JsonValue) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


def _tokens(value: JsonValue) -> int | None:
    return value if type(value) is int and value >= 0 else None


def reply_from_completion(response: ChatCompletion, node: str) -> LlmReply:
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
