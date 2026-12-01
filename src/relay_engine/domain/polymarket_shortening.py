import json
from dataclasses import replace

from relay_engine.domain.polymarket_rendering import (
    ChildTitleReplacement,
    ParentTitleReplacement,
    ParentTitleSlot,
)
from relay_engine.domain.polymarket_shortening_errors import (
    SummaryShorteningDetail,
    SummaryShorteningError,
)
from relay_engine.domain.polymarket_shortening_labels import (
    validate_shortened_children,
    validate_shortened_label,
)
from relay_engine.domain.polymarket_shortening_schema import decode_shortening_reply


def _utf8_size(text: str, invalid: SummaryShorteningDetail) -> int:
    try:
        return len(text.encode("utf-8"))
    except UnicodeEncodeError:
        error = SummaryShorteningError(invalid)
    raise error


def build_shortening_prompt(parent: ParentTitleSlot, *, system_prompt: str) -> str:
    """Serialize one parent's visible title work within the system-plus-user request cap."""
    prompt = json.dumps({
        "title": parent.title,
        "markets": [{"id": child.ordinal, "label": child.label} for child in parent.children],
    }, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    size = len(system_prompt.encode("utf-8")) + _utf8_size(
        prompt, SummaryShorteningDetail(stage="input", failure_code="invalid_label", field="input"),
    )
    if size > 32768:
        raise SummaryShorteningError(SummaryShorteningDetail(
            stage="input", failure_code="input_limit", field="input", input_bytes=size,
            parent_slot=parent.ordinal, parent_count=1, child_count=len(parent.children),
        ))
    return prompt


def parse_shortening_reply(parent: ParentTitleSlot, text: str) -> ParentTitleReplacement:
    """Parse one complete parent reply, preserving exact child IDs and combined text budgets."""
    size = _utf8_size(text, SummaryShorteningDetail(
        stage="reply", failure_code="invalid_label", field="text",
    ))
    if size > 65536:
        raise SummaryShorteningError(SummaryShorteningDetail(
            stage="reply", failure_code="reply_limit", field="text", reply_bytes=size,
        ))
    detail: SummaryShorteningDetail | None = None
    try:
        reply = decode_shortening_reply(text)
    except SummaryShorteningError as error:
        detail = replace(error.detail, parent_slot=parent.ordinal)
    if detail is not None:
        raise SummaryShorteningError(detail)
    if tuple(child.id for child in reply.markets) != tuple(
        child.ordinal for child in parent.children
    ):
        raise SummaryShorteningError(SummaryShorteningDetail(
            stage="correspondence", failure_code="item_mismatch", field="markets",
            parent_slot=parent.ordinal, child_count=len(parent.children),
        ))
    replacement = ParentTitleReplacement(parent.ordinal, reply.title, tuple(
        ChildTitleReplacement(child.id, child.label) for child in reply.markets
    ))
    validate_shortened_label(parent.title, replacement.title, SummaryShorteningDetail(
        stage="label", failure_code="invalid_label", field="title", parent_slot=parent.ordinal,
    ))
    validate_shortened_children(parent, replacement, parent.ordinal)
    originals = (parent.title, *(child.label for child in parent.children))
    candidates = (replacement.title, *(child.label for child in replacement.children))
    invalid = SummaryShorteningDetail(
        stage="label", failure_code="invalid_label", field="text", parent_slot=parent.ordinal,
    )
    if (sum(map(len, candidates)) > sum(map(len, originals))
            or sum(_utf8_size(label, invalid) for label in candidates)
            > sum(_utf8_size(label, invalid) for label in originals)):
        raise SummaryShorteningError(replace(invalid, failure_code="label_expanded"))
    return replacement
