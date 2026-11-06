import argparse
from collections.abc import Sequence
from pathlib import Path
from typing import Literal, assert_never

from relay_engine.application.config_check import check_configuration
from relay_engine.bootstrap import run
from relay_engine.domain.errors import ConfigurationError


class Arguments(argparse.Namespace):
    command: Literal["run", "config"]
    config: Path
    config_command: Literal["check"]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="relayctl")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("run", help="Start the relay runtime.")
    config = commands.add_parser("config", help="Configuration commands.")
    config_commands = config.add_subparsers(dest="config_command", required=True)
    check = config_commands.add_parser("check", help="Validate configuration without starting.")
    check.add_argument("-c", "--config", type=Path, required=True, metavar="PATH")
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
        case unreachable:
            assert_never(unreachable)
