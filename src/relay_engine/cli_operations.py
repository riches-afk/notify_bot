import json
from typing import Literal, assert_never

from relay_engine.application.operations import (
    initialize_database,
    make_backup,
    read_queue,
    read_status,
)
from relay_engine.application.operations_formatting import format_queue, format_status
from relay_engine.cli_arguments import Arguments


async def invoke_operations(
    command: Literal["status", "health", "queue", "db"], arguments: Arguments,
) -> int:
    match command:
        case "status" | "health":
            report = await read_status(arguments.config)
            print(format_status(report))
            return int(command == "health" and not report.healthy)
        case "queue":
            items = await read_queue(
                arguments.config, limit=arguments.limit, status=arguments.status,
            )
            print(format_queue(items))
            return 0
        case "db":
            match arguments.db_command:
                case "migrate":
                    await initialize_database(arguments.config)
                case "backup":
                    await make_backup(arguments.config, destination=arguments.output)
                case unreachable_database:
                    assert_never(unreachable_database)
            print(json.dumps({"result": "completed"}))
            return 0
        case unreachable:
            assert_never(unreachable)
