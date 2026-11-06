import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final

from relay_engine.contracts.secrets import SecretProvider
from relay_engine.domain.errors import ConfigurationError

ENV_REFERENCE: Final = re.compile(r"^\$\{ENV:([A-Za-z_][A-Za-z0-9_]*)\}$")


@dataclass(frozen=True, slots=True)
class SecretReference:
    name: str


class SecretResolver(SecretProvider):
    def __init__(self, environment: Mapping[str, str] | None = None) -> None:
        self._environment = os.environ if environment is None else environment

    def reference(self, value: str, path: str) -> SecretReference:
        match = ENV_REFERENCE.fullmatch(value)
        if match is None:
            raise ConfigurationError(path, "expected ${ENV:NAME} secret reference")
        return SecretReference(match.group(1))

    def require(self, reference: SecretReference, path: str) -> None:
        if reference.name not in self._environment:
            raise ConfigurationError(path, f"environment variable {reference.name} is unset")

    def get(self, name: str) -> str:
        try:
            return self._environment[name]
        except KeyError:
            raise ConfigurationError("secret", f"environment variable {name} is unset") from None
