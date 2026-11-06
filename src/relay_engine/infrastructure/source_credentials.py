from collections.abc import Mapping
from typing import Final

from relay_engine.domain.errors import ValueConstraintError
from relay_engine.infrastructure.config_schema import ENV_REFERENCE

PUBLIC_HEADERS: Final = frozenset(
    {"accept", "accept-encoding", "accept-language", "cache-control", "content-type", "user-agent"}
)
CREDENTIAL_QUERY_KEYS: Final = frozenset(
    {
        "accesskey", "accesstoken", "apikey", "apitoken", "auth", "authorization",
        "authtoken", "bearer", "clientsecret", "credential", "credentials", "idtoken",
        "key", "password", "passwd", "pwd", "refreshtoken", "secret", "secretkey",
        "sessionid", "sessiontoken", "sig", "signature", "token",
    }
)


def is_secret_header(name: str) -> bool:
    return name.casefold() not in PUBLIC_HEADERS


def validate_source_headers(headers: Mapping[str, str]) -> None:
    for name, value in headers.items():
        if is_secret_header(name):
            if ENV_REFERENCE.fullmatch(value) is None:
                raise ValueConstraintError("non-public headers require an exact ENV reference")
        elif "${" in value:
            raise ValueConstraintError("ENV references are allowed only in secret headers")


def validate_source_query(query_params: Mapping[str, str]) -> None:
    for name, value in query_params.items():
        normalized = name.casefold().replace("-", "").replace("_", "")
        if (
            normalized in CREDENTIAL_QUERY_KEYS
            or normalized.removeprefix("x") in CREDENTIAL_QUERY_KEYS
        ):
            raise ValueConstraintError("credentials are not allowed in query parameters")
        if "${" in name or "${" in value:
            raise ValueConstraintError("interpolation is not allowed in query parameters")
