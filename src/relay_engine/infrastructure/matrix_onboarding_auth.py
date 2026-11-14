import re
import ssl
from dataclasses import dataclass, field
from math import isfinite
from typing import Final, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from yarl import URL

from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.domain.network import Socks5Proxy

_SERVER_NAME: Final = re.compile(
    r"(?:[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?|\[[0-9A-Fa-f:.]+\])"
    r"(?::[0-9]{1,5})?",
)


def require_onboarding_origin(value: str) -> str:
    try:
        parsed = urlsplit(value)
        origin = URL(value).origin()
        port = parsed.port
    except ValueError:
        raise MatrixSessionError("permanent") from None
    if (
        parsed.scheme != "https" or parsed.username is not None or parsed.password is not None
        or parsed.path not in {"", "/"} or parsed.query or parsed.fragment
        or not parsed.hostname or (port is not None and not 0 < port <= 65535)
        or any(character.isspace() or ord(character) < 32 or character in "\\%?#"
               for character in value)
        or _SERVER_NAME.fullmatch(parsed.netloc) is None
    ):
        raise MatrixSessionError("permanent")
    return str(origin)


@dataclass(frozen=True, slots=True)
class MatrixOnboardingAuthConfig:
    homeserver: str = field(repr=False)
    user_id: str = field(repr=False)
    timeout_seconds: float = 10
    ssl_context: ssl.SSLContext | None = field(default=None, repr=False)
    proxy: Socks5Proxy | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        require_onboarding_origin(self.homeserver)
        localpart, separator, server = self.user_id.partition(":")
        if not separator or re.fullmatch(r"@[A-Za-z0-9._=/+-]+", localpart) is None:
            raise MatrixSessionError("permanent")
        if "/" in server:
            raise MatrixSessionError("permanent")
        require_onboarding_origin("https://" + server)
        if not isfinite(self.timeout_seconds) or self.timeout_seconds <= 0:
            raise MatrixSessionError("permanent")


class _LoginIdentifier(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid", hide_input_in_errors=True)

    type: Literal["m.id.user"]
    user: str = Field(repr=False)


class _PasswordLogin(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid", hide_input_in_errors=True)

    type: Literal["m.login.password"]
    identifier: _LoginIdentifier = Field(repr=False)
    password: str = Field(min_length=1, repr=False)
    initial_device_display_name: str | None = None


class MatrixOnboardingAuthPolicy:
    def __init__(self, settings: MatrixOnboardingAuthConfig) -> None:
        self.settings = settings
        self.confirmed_origin: str | None = None

    def confirm_homeserver(self, origin: str) -> None:
        confirmed = require_onboarding_origin(origin)
        if self.confirmed_origin is not None and self.confirmed_origin != confirmed:
            raise MatrixSessionError("permanent")
        self.confirmed_origin = confirmed

    def target(self, method: str, path: str, data: str | None) -> str:
        if method == "GET" and data is None:
            if path == "/.well-known/matrix/client":
                return require_onboarding_origin(self.settings.homeserver)
            if path == "/_matrix/client/v3/login":
                return self.confirmed_origin or require_onboarding_origin(self.settings.homeserver)
        if method == "POST" and path == "/_matrix/client/v3/login" and data is not None:
            try:
                content = _PasswordLogin.model_validate_json(data)
            except ValidationError:
                raise MatrixSessionError("permanent") from None
            if (self.confirmed_origin is not None
                    and content.identifier.user == self.settings.user_id):
                return self.confirmed_origin
        raise MatrixSessionError("permanent")
