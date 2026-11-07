import re
from string import Formatter
from typing import Final, Literal, assert_never

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    SerializerFunctionWrapHandler,
    field_validator,
    model_serializer,
    model_validator,
)

from relay_engine.domain.errors import ValueConstraintError

PATH_PATTERN: Final = r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*$"


class _ProcessorOptions(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class JsonToTextOptions(_ProcessorOptions):
    template: str
    missing_field: Literal["reject"] = "reject"

    @field_validator("template")
    @classmethod
    def restrict_template_fields(cls, value: str) -> str:
        if "${" in value:
            raise ValueConstraintError("template cannot contain ENV references")
        try:
            fields = tuple(Formatter().parse(value))
        except ValueError:
            raise ValueConstraintError("invalid template braces") from None
        for _, field, format_spec, conversion in fields:
            if field is not None and (
                re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", field) is None or format_spec or conversion
            ):
                raise ValueConstraintError("template accepts only simple named fields")
        return value


class KeywordOptions(_ProcessorOptions):
    keywords: tuple[str, ...] = Field(min_length=1)
    case_sensitive: bool = True
    exclude: bool = False


class JsonFieldOptions(_ProcessorOptions):
    path: str = Field(pattern=PATH_PATTERN)
    operator: Literal["equals", "in", "exists"]
    value: JsonValue = None
    values: tuple[JsonValue, ...] | None = None

    @model_serializer(mode="wrap")
    def serialize_operands(
        self, handler: SerializerFunctionWrapHandler
    ) -> dict[str, JsonValue | tuple[JsonValue, ...]]:
        serialized: dict[str, JsonValue | tuple[JsonValue, ...]] = handler(self)
        if "value" not in self.model_fields_set:
            serialized.pop("value", None)
        if self.values is None:
            serialized.pop("values", None)
        return serialized

    @model_validator(mode="after")
    def require_operator_operand(self) -> "JsonFieldOptions":
        match self.operator:
            case "in":
                if not self.values or "value" in self.model_fields_set:
                    raise ValueConstraintError("in requires nonempty values and no value")
            case "equals":
                if "value" not in self.model_fields_set or self.values is not None:
                    raise ValueConstraintError("equals requires value and no values")
            case "exists":
                if self.values is not None or "value" in self.model_fields_set:
                    raise ValueConstraintError("exists accepts no operand")
            case unreachable:
                assert_never(unreachable)
        return self


class ReplaceOptions(_ProcessorOptions):
    old: str = Field(min_length=1)
    new: str


class PrefixOptions(_ProcessorOptions):
    prefix: str


class CompactOptions(_ProcessorOptions):
    pass
