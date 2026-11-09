import json
from dataclasses import asdict

from relay_engine.domain.operations import QueueItem, StatusReport


def format_status(report: StatusReport) -> str:
    return json.dumps(asdict(report))


def format_queue(items: tuple[QueueItem, ...]) -> str:
    return json.dumps([asdict(item) for item in items])
