import logging
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Final

_OWNED: Final = ContextVar("relay_matrix_operation", default=False)
_EMITTERS: Final = (
    "nio", "nio.crypto", "nio.crypto.log", "nio.store", "nio.store.log",
    "nio.client.http_client", "nio.client.base_client", "nio.client.async_client",
    "nio.rooms", "nio.responses", "nio.events.presence", "nio.events.misc", "nio.http",
    "peewee", "aiohttp", "aiohttp.access", "aiohttp.client", "aiohttp.internal",
    "aiohttp.server", "aiohttp.web", "aiohttp.websocket",
)


class _OwnedMatrixFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        return not _OWNED.get()


@contextmanager
def matrix_logging_scope() -> Iterator[None]:
    """Caller must enclose all SDK/store/crypto work, including physical cleanup, not just HTTP."""
    installed = _OwnedMatrixFilter()
    loggers = tuple(logging.getLogger(name) for name in _EMITTERS)
    for logger in loggers:
        logger.addFilter(installed)
    token = _OWNED.set(True)
    try:
        yield
    finally:
        _OWNED.reset(token)
        for logger in loggers:
            logger.removeFilter(installed)
