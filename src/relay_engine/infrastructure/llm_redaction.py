import json
import re
from collections.abc import Iterable
from typing import Final, assert_never
from urllib.parse import quote

from pydantic import JsonValue, TypeAdapter, ValidationError

_MASK: Final = "[REDACTED]"
_NAMES: Final = (
    "authorization", "apikey", "token", "password", "passwd", "secret", "credential",
    "credentials", "cookie", "cookies", "sessionid",
)
_LABEL: Final = (
    r"(?:authorization|proxy[-_ ]authorization|(?:x[-_])?api[-_ ]?key|"
    r"(?:access[-_ ]|refresh[-_ ])?token|password|passwd|(?:client[-_ ])?secret|"
    r"credentials?|(?:set[-_ ])?cookies?)"
)
_FIELD: Final = re.compile(
    rf"(?i)([\"']?\b{_LABEL}[\"']?\s*[:=]\s*)"
    r"(\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'|"
    r"(?:(?:bearer|basic)\s+)?[^\s,;<>\"'&]+)",
)
_AUTH: Final = re.compile(r"(?i)\b(bearer|basic)\s+([^\s,;<>\"'\\]+)")
_COOKIE: Final = re.compile(r"(?i)(\b(?:set[-_]cookie|cookie)\s*:\s*)([^\r\n\"\\]+)")
_JSON_STRING: Final = re.compile(r'"(?:[^"\\]|\\.)*"')
_STRING: Final = TypeAdapter(str)


def sensitive_name(name: str) -> bool:
    normalized = re.sub(r"[^a-z0-9]", "", name.lower())
    return normalized.endswith(_NAMES)


class LlmRedactor:
    """Accumulate observed credentials within one call before redacting each emitted record."""

    def __init__(self, keys: Iterable[str]) -> None:
        self.secrets = {key for key in keys if key}

    def _remember(self, value: str) -> None:
        if value:
            self.secrets.add(value)
            scheme, separator, credential = value.partition(" ")
            if separator and scheme.lower() in {"bearer", "basic"} and credential:
                self.secrets.add(credential)
            for part in value.split(";"):
                name, separator, credential = part.strip().partition("=")
                if (separator and credential and name.lower() not in {
                    "path", "domain", "expires", "max-age", "samesite",
                }):
                    self.secrets.add(credential)

    def observe_headers(self, headers: tuple[tuple[str, str], ...]) -> None:
        for name, value in headers:
            if sensitive_name(name):
                self._remember(value)

    def observe(self, value: JsonValue, *, secret: bool = False) -> None:
        match value:
            case str():
                if secret:
                    self._remember(value)
                self.text(value)
            case dict():
                for name, item in value.items():
                    self.observe(item, secret=secret or sensitive_name(name))
            case list():
                for item in value:
                    self.observe(item, secret=secret)
            case bool() | int() | float():
                if secret:
                    self._remember(json.dumps(value))
            case None:
                return
            case unreachable:
                assert_never(unreachable)

    def text(self, text: str) -> str:
        def escaped(match: re.Match[str]) -> str:
            literal = match[0]
            if "\\" not in literal:
                return literal
            try:
                decoded = _STRING.validate_json(literal)
            except ValidationError:
                return literal
            redacted = self.text(decoded)
            return literal if redacted == decoded else json.dumps(redacted, ensure_ascii=False)

        def field(match: re.Match[str]) -> str:
            value = match[2]
            quoted = value.startswith(("\"", "'"))
            self._remember(value[1:-1] if quoted else value)
            return match[1] + (value[0] + _MASK + value[-1] if quoted else _MASK)

        def auth(match: re.Match[str]) -> str:
            self._remember(match[2])
            return match[1] + " " + _MASK

        def cookie(match: re.Match[str]) -> str:
            self._remember(match[2])
            return match[1] + _MASK

        normalized = _JSON_STRING.sub(escaped, text)
        redacted = _AUTH.sub(auth, _FIELD.sub(field, _COOKIE.sub(cookie, normalized)))
        variants = {variant for secret in self.secrets for variant in (
            secret, json.dumps(secret, ensure_ascii=True)[1:-1],
            json.dumps(secret, ensure_ascii=False)[1:-1], quote(secret, safe=""),
        )}
        for secret in sorted(variants, key=len, reverse=True):
            redacted = redacted.replace(secret, _MASK)
        return redacted

    def value(self, value: JsonValue) -> JsonValue:
        match value:
            case str():
                return self.text(value)
            case dict():
                return {self.text(name): _MASK if sensitive_name(name) else self.value(item)
                        for name, item in value.items()}
            case list():
                return [self.value(item) for item in value]
            case bool() | int() | float():
                encoded = json.dumps(value)
                return value if self.text(encoded) == encoded else _MASK
            case None:
                return None
            case unreachable:
                assert_never(unreachable)
