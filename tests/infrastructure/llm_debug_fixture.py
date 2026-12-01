from typing import assert_never

from pydantic import BaseModel, ConfigDict, JsonValue, TypeAdapter


class DebugRecord(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="allow")

    component: str
    call_id: str
    node: str
    stage: str
    attempt_no: int | None = None
    status_code: int | None = None
    outcome: str | None = None
    error_code: str | None = None
    payload: JsonValue = None
    body: str | None = None


def debug_records(output: str) -> tuple[DebugRecord, ...]:
    values = [TypeAdapter(dict[str, JsonValue]).validate_json(line)
              for line in output.splitlines() if line.strip()]
    return tuple(DebugRecord.model_validate(value)
                 for value in values if value.get("component") == "llm")


def strings(value: JsonValue) -> tuple[str, ...]:
    match value:
        case str():
            return (value,)
        case list():
            return tuple(text for item in value for text in strings(item))
        case dict():
            return tuple(text for item in value.values() for text in strings(item))
        case None | bool() | int() | float():
            return ()
        case unreachable:
            assert_never(unreachable)


def diagnostic_text(records: tuple[DebugRecord, ...]) -> tuple[str, ...]:
    return tuple(text for record in records for text in strings(
        TypeAdapter(JsonValue).validate_json(record.model_dump_json()),
    ))
