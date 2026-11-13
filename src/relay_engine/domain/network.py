from dataclasses import dataclass, field


@dataclass(frozen=True, slots=True)
class Socks5Proxy:
    """Resolved SOCKS5 endpoint requiring proxy-side destination DNS."""

    host: str = field(repr=False)
    port: int = field(repr=False)
    auth: tuple[str, str] | None = field(default=None, repr=False)
