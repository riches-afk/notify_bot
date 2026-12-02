from collections import OrderedDict
from typing import Final

from relay_engine.contracts.llm import LlmService
from relay_engine.domain.errors import ValueConstraintError
from relay_engine.domain.polymarket_rendering import ParentTitleReplacement

_CAPACITY: Final = 128


class PolymarketShorteningCache:
    """Mutate a bounded LRU of validated titles for one immutable service configuration."""

    def __init__(self, service: LlmService) -> None:
        self._service: Final = service
        self._entries: OrderedDict[tuple[str, str, str], ParentTitleReplacement] = OrderedDict()

    def require_service(self, service: LlmService) -> None:
        if service is not self._service:
            raise ValueConstraintError("Polymarket shortening cache belongs to another service")

    def clear(self) -> None:
        self._entries.clear()

    def get(self, key: tuple[str, str, str]) -> ParentTitleReplacement | None:
        replacement = self._entries.get(key)
        if replacement is not None:
            self._entries.move_to_end(key)
        return replacement

    def put(self, key: tuple[str, str, str], replacement: ParentTitleReplacement) -> None:
        """Publish only after reply validation, aggregate rendering and successful timeout exit."""
        self._entries[key] = replacement
        self._entries.move_to_end(key)
        if len(self._entries) > _CAPACITY:
            self._entries.popitem(last=False)
