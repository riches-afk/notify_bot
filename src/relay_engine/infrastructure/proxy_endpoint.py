import re
from typing import Final
from urllib.parse import urlsplit

from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.network import Socks5Proxy

_AUTHORITY: Final = re.compile(r"(?:\[[^\[\]]+\]|[^:\[\]@]+):[0-9]+")


def parse_proxy_endpoint(url: str) -> Socks5Proxy:
    if (
        any(character.isspace() or ord(character) < 32 or 127 <= ord(character) <= 159
            for character in url)
        or "\\" in url
        or "${" in url
    ):
        raise ValueConstraintError("invalid SOCKS5 endpoint")
    try:
        endpoint = urlsplit(url)
        host = endpoint.hostname
        port = endpoint.port
    except ValueError:
        raise ValueConstraintError("invalid SOCKS5 endpoint") from None
    if (
        endpoint.scheme != "socks5"
        or host is None
        or not host
        or port is None
        or not 1 <= port <= 65535
        or _AUTHORITY.fullmatch(endpoint.netloc) is None
        or endpoint.path
        or "?" in url
        or "#" in url
    ):
        raise ValueConstraintError("invalid SOCKS5 endpoint")
    return Socks5Proxy(host, port)
