import argparse
import asyncio
from collections.abc import Sequence
from pathlib import Path
from typing import Literal, assert_never

from relay_engine.application.config_check import check_configuration
from relay_engine.application.dlq import list_dead_letters, requeue_dead_letter, show_dead_letter
from relay_engine.application.dlq_formatting import (
    format_dead_letter,
    format_dead_letters,
    format_requeue_result,
)
from relay_engine.bootstrap import run
from relay_engine.domain.delivery_errors import delivery_error_summary
from relay_engine.domain.errors import ConfigurationError, SendError, ValueConstraintError
from relay_engine.domain.inbox import StorageError


class Arguments(argparse.Namespace):
    command: Literal["run", "config", "dlq"]
    config: Path
    config_command: Literal["check"]
    dlq_command: Literal["list", "show", "requeue"]
    dead_letter_id: str
    limit: int


def _limit(value: str) -> int:
    try:
        limit = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("limit must be an integer between 1 and 1000") from None
    if not 1 <= limit <= 1000:
        raise argparse.ArgumentTypeError("limit must be an integer between 1 and 1000")
    return limit


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="relayctl")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("run", help="Start the relay runtime.")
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
    arguments = Arguments()
    parser.parse_args(argv, namespace=arguments)

    match arguments.command:
        case "run":
            run()
            return 0
        case "config":
            try:
                checked = check_configuration(arguments.config)
            except ConfigurationError as error:
                parser.exit(1, f"{error}\n")
            print(f"configuration valid: sha256={checked.snapshot.config_hash}")
            return 0
        case "dlq":
            try:
                return asyncio.run(_invoke_dlq(arguments))
            except ConfigurationError:
                parser.exit(1, "invalid DLQ configuration\n")
            except StorageError as error:
                parser.exit(1, f"storage operation failed: {error.category}\n")
            except SendError as error:
                parser.exit(1, f"{error.code}: {delivery_error_summary(error.code)}\n")
            except ValueConstraintError:
                parser.exit(1, "invalid DLQ operation settings\n")
        case unreachable:
            assert_never(unreachable)


async def _invoke_dlq(arguments: Arguments) -> int:
    match arguments.dlq_command:
        case "list":
            letters = await list_dead_letters(arguments.config, limit=arguments.limit)
            print(format_dead_letters(letters))
            return 0
        case "show":
            detail = await show_dead_letter(arguments.config, arguments.dead_letter_id)
            if detail is None:
                print(format_requeue_result("not_found"))
                return 1
            print(format_dead_letter(detail))
            return 0
        case "requeue":
            result = await requeue_dead_letter(arguments.config, arguments.dead_letter_id)
            print(format_requeue_result(result))
            return 0 if result in ("requeued", "already_requeued") else 1
        case unreachable:
            assert_never(unreachable)
