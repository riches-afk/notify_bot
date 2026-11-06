import argparse
from collections.abc import Sequence
from pathlib import Path
from typing import Literal, assert_never

from relay_engine.bootstrap import run


class Arguments(argparse.Namespace):
    command: Literal["run", "config"]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="relayctl")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("run", help="Start and exit the empty Phase 0 runtime.")
    config = commands.add_parser("config", help="Configuration commands.")
    config_commands = config.add_subparsers(dest="config_command", required=True)
    check = config_commands.add_parser("check", help="Reserved for Phase 1 validation.")
    check.add_argument("-c", "--config", type=Path, required=True, metavar="PATH")
    arguments = Arguments()
    parser.parse_args(argv, namespace=arguments)

    match arguments.command:
        case "run":
            run()
            return 0
        case "config":
            parser.exit(1, "config check is not implemented; validation belongs to Phase 1.\n")
        case unreachable:
            assert_never(unreachable)
