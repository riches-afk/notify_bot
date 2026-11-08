import logging
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Final

_OWNED_HTTP: Final = ContextVar("relay_owned_http", default=False)
_EMITTERS: Final = (
    "httpx", "httpcore.connection", "httpcore.http11", "httpcore.http2",
    "httpcore.proxy", "httpcore.socks",
)


class _OwnedHttpFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        return not _OWNED_HTTP.get()


@contextmanager
def owned_http_scope() -> Iterator[None]:
    reject = _OwnedHttpFilter()
    loggers = tuple(logging.getLogger(name) for name in _EMITTERS)
    for logger in loggers:
        logger.addFilter(reject)
    token = _OWNED_HTTP.set(True)
    try:
        yield
    finally:
        _OWNED_HTTP.reset(token)
        for logger in loggers:
            logger.removeFilter(reject)
