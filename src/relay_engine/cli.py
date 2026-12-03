import asyncio
from collections.abc import Sequence
from typing import assert_never

from relay_engine.cli_arguments import Arguments, build_parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    arguments = Arguments()
    parser.parse_args(argv, namespace=arguments)

    from relay_engine.application.cli_diagnostics import cli_error_text, configuration_message
    from relay_engine.domain.delivery_errors import delivery_error_summary
    from relay_engine.domain.errors import ConfigurationError, SendError, ValueConstraintError
    from relay_engine.domain.inbox import StorageError
    from relay_engine.domain.matrix_lifecycle import MatrixStorageError
    from relay_engine.domain.polling import SchedulerError, SourceError
    from relay_engine.domain.routing_errors import RoutingError
    from relay_engine.domain.runtime_status import RuntimeStateError

    match arguments.command:
        case "run":
            from relay_engine.application.operations import read_operation_settings

            try:
                read_operation_settings(arguments.config)
                from relay_engine.bootstrap import run

                run(arguments.config)
            except ConfigurationError as error:
                parser.exit(1, cli_error_text(error, "invalid runtime configuration"))
            except ValueConstraintError as error:
                parser.exit(1, cli_error_text(error, "invalid runtime settings"))
            except (StorageError, MatrixStorageError, RuntimeStateError, SendError, SourceError,
                    SchedulerError, RoutingError) as error:
                parser.exit(1, cli_error_text(error, "runtime operation failed"))
            return 0
        case "config":
            from relay_engine.application.config_check import check_configuration

            try:
                checked = check_configuration(arguments.config)
            except ConfigurationError as error:
                parser.exit(1, configuration_message(error) + "\n")
            print(f"configuration valid: sha256={checked.snapshot.config_hash}")
            return 0
        case "dlq":
            try:
                return asyncio.run(_invoke_dlq(arguments))
            except ConfigurationError as error:
                parser.exit(1, cli_error_text(error, "invalid DLQ configuration"))
            except StorageError as error:
                parser.exit(1, f"storage operation failed: {error.category}\n")
            except SendError as error:
                parser.exit(1, f"{error.code}: {delivery_error_summary(error.code)}\n")
            except ValueConstraintError as error:
                parser.exit(1, cli_error_text(error, "invalid DLQ operation settings"))
        case ("status" | "health" | "queue" | "db") as command:
            from relay_engine.cli_operations import invoke_operations

            try:
                return asyncio.run(invoke_operations(command, arguments))
            except ConfigurationError as error:
                parser.exit(1, cli_error_text(error, "invalid operations configuration"))
            except StorageError as error:
                parser.exit(1, f"storage operation failed: {error.category}\n")
            except RuntimeStateError as error:
                parser.exit(1, f"runtime state operation failed: {error.category}\n")
            except ValueConstraintError as error:
                parser.exit(1, cli_error_text(error, "invalid operation settings"))
        case "matrix":
            from relay_engine.cli_matrix import invoke_matrix

            return asyncio.run(invoke_matrix(arguments))
        case unreachable:
            assert_never(unreachable)


async def _invoke_dlq(arguments: Arguments) -> int:
    from relay_engine.application.dlq import (
        list_dead_letters,
        requeue_dead_letter,
        show_dead_letter,
    )
    from relay_engine.application.dlq_formatting import (
        format_dead_letter,
        format_dead_letters,
        format_requeue_result,
    )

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
