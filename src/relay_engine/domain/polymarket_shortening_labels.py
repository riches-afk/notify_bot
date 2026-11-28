from dataclasses import replace
from typing import Final
from unicodedata import category, normalize

from relay_engine.domain.polymarket_rendering import ParentTitleSlot
from relay_engine.domain.polymarket_shortening_errors import (
    SummaryShorteningDetail,
    SummaryShorteningError,
)
from relay_engine.domain.polymarket_shortening_schema import ShorteningParent

_UNSAFE_CATEGORIES: Final = frozenset({"Cc", "Cf", "Cs", "Zl", "Zp"})


def validate_shortened_label(
    original: str, candidate: str, location: SummaryShorteningDetail,
) -> None:
    if candidate == original:
        return
    if (not candidate.strip() or candidate != " ".join(candidate.split())
            or any(category(character) in _UNSAFE_CATEGORIES for character in candidate)):
        raise SummaryShorteningError(location)
    if (len(candidate) > len(original)
            or len(candidate.encode("utf-8")) > len(original.encode("utf-8"))):
        raise SummaryShorteningError(replace(location, failure_code="label_expanded"))


def _identity(label: str) -> str:
    return " ".join(normalize("NFC", label).casefold().split())


def validate_shortened_children(
    original: ParentTitleSlot, candidate: ShorteningParent, parent_slot: int,
) -> None:
    for child_slot, (child, replacement) in enumerate(zip(
        original.children, candidate.children, strict=True,
    ), 1):
        validate_shortened_label(child.label, replacement.label, SummaryShorteningDetail(
            stage="label", failure_code="invalid_label", field="label",
            parent_slot=parent_slot, child_slot=child_slot,
        ))
    originals = tuple(_identity(child.label) for child in original.children)
    candidates = tuple(_identity(child.label) for child in candidate.children)
    for index, identity in enumerate(candidates):
        if any(identity == candidates[earlier] and originals[index] != originals[earlier]
               for earlier in range(index)):
            raise SummaryShorteningError(SummaryShorteningDetail(
                stage="label", failure_code="label_collision", field="label",
                parent_slot=parent_slot, child_slot=index + 1,
            ))
