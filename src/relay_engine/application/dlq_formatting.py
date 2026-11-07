import json

from relay_engine.domain.dlq import (
    DeadLetterDetail,
    DeadLetterSummary,
    RequeueResult,
)
from relay_engine.domain.models import JsonValue


def _summary(letter: DeadLetterSummary) -> dict[str, JsonValue]:
    return {
        "id": letter.id, "origin_kind": letter.origin_kind, "origin_id": letter.origin_id,
        "reason_code": letter.reason_code, "error_summary": letter.error_summary,
        "state": letter.state, "created_at_ms": letter.created_at_ms,
        "requeued_at_ms": letter.requeued_at_ms, "requeue_count": letter.requeue_count,
    }


def format_dead_letters(letters: tuple[DeadLetterSummary, ...]) -> str:
    return json.dumps([_summary(letter) for letter in letters], sort_keys=True)


def format_dead_letter(detail: DeadLetterDetail) -> str:
    output = _summary(detail.summary)
    output.update({
        "origin_status": detail.origin_status, "route_attempts": detail.route_attempts,
        "total_attempts": detail.total_attempts, "latest_attempt_count": len(detail.attempts),
        "omitted_attempts": detail.omitted_attempts,
        "attempts_truncated": detail.attempts_truncated,
        "attempts": [{
            "attempt_no": attempt.attempt_no, "outcome": attempt.outcome,
            "error_code": attempt.error_code, "error_summary": attempt.error_summary,
            "started_at_ms": attempt.started_at_ms, "finished_at_ms": attempt.finished_at_ms,
        } for attempt in detail.attempts],
    })
    return json.dumps(output, sort_keys=True)


def format_requeue_result(result: RequeueResult) -> str:
    return json.dumps({"result": result})
