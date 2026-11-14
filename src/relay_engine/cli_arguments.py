import argparse
from pathlib import Path
from typing import Literal


class Arguments(argparse.Namespace):
    command: Literal["run", "config", "dlq", "status", "health", "queue", "db", "matrix"]
    config: Path
    config_command: Literal["check"]
    dlq_command: Literal["list", "show", "requeue"]
    queue_command: Literal["list"]
    db_command: Literal["migrate", "backup"]
    dead_letter_id: str
    limit: int
    status: Literal["pending", "sending", "retry"] | None
    output: Path
    matrix_command: Literal["provision", "inspect", "devices", "trust", "untrust"]
    client_id: str
    target_id: str
    user_id: str
    device_id: str
    ed25519: str
    curve25519: str
    resume: bool
    matrix_credentials: Path | None


def _limit(value: str) -> int:
    try:
        limit = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("limit must be an integer between 1 and 1000") from None
    if not 1 <= limit <= 1000:
        raise argparse.ArgumentTypeError("limit must be an integer between 1 and 1000")
    return limit


def build_parser() -> argparse.ArgumentParser:
    from relay_engine.cli_matrix import add_matrix_commands

    parser = argparse.ArgumentParser(prog="relayctl")
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="Start the relay runtime.")
    run.add_argument("-c", "--config", type=Path, required=True, metavar="PATH")
    run.add_argument("--matrix-credentials", type=Path, default=None, metavar="FILE",
                     help="Use ready Matrix onboarding credentials for this run only.")
    config = commands.add_parser("config", help="Configuration commands.")
    config_commands = config.add_subparsers(dest="config_command", required=True)
    check = config_commands.add_parser("check", help="Validate configuration without starting.")
    check.add_argument("-c", "--config", type=Path, required=True, metavar="PATH")
    dlq = commands.add_parser("dlq", help="Dead-letter inspection and administration.")
    dlq_commands = dlq.add_subparsers(dest="dlq_command", required=True)
    listing = dlq_commands.add_parser("list", help="List both dead-letter origins.")
    listing.add_argument("-c", "--config", type=Path, required=True, metavar="PATH")
    listing.add_argument("--limit", type=_limit, default=50)
    showing = dlq_commands.add_parser("show", help="Show safe metadata and attempt history.")
    showing.add_argument("-c", "--config", type=Path, required=True, metavar="PATH")
    showing.add_argument("dead_letter_id", metavar="DEAD_LETTER_ID")
    requeue = dlq_commands.add_parser("requeue", help="Validate and requeue one dead origin.")
    requeue.add_argument("-c", "--config", type=Path, required=True, metavar="PATH")
    requeue.add_argument("dead_letter_id", metavar="DEAD_LETTER_ID")
    status = commands.add_parser("status", help="Read durable gauges and runtime observations.")
    status.add_argument("-c", "--config", type=Path, required=True, metavar="PATH")
    health = commands.add_parser("health", help="Check runtime freshness and database access.")
    health.add_argument("-c", "--config", type=Path, required=True, metavar="PATH")
    queue = commands.add_parser("queue", help="Inspect pending routing and delivery work.")
    queue_commands = queue.add_subparsers(dest="queue_command", required=True)
    queue_list = queue_commands.add_parser("list", help="List safe metadata for active work.")
    queue_list.add_argument("-c", "--config", type=Path, required=True, metavar="PATH")
    queue_list.add_argument("--limit", type=_limit, default=50)
    queue_list.add_argument("--status", choices=("pending", "sending", "retry"))
    database = commands.add_parser("db", help="Explicit database maintenance.")
    database_commands = database.add_subparsers(dest="db_command", required=True)
    migrate = database_commands.add_parser("migrate", help="Initialize or migrate storage.")
    migrate.add_argument("-c", "--config", type=Path, required=True, metavar="PATH")
    backup = database_commands.add_parser("backup", help="Back up existing storage online.")
    backup.add_argument("-c", "--config", type=Path, required=True, metavar="PATH")
    backup.add_argument("--output", type=Path, required=True, metavar="PATH")
    add_matrix_commands(commands.add_parser(
        "matrix", help="Explicit Matrix identity and trust operations.",
    ))
    return parser
