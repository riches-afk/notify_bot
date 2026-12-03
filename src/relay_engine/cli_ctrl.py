import sys
from collections.abc import Sequence

from relay_engine.application.ctrl_command_reports import command_failure
from relay_engine.application.ctrl_commands import CommandParsers
from relay_engine.application.ctrl_entrypoint import invoke_controller
from relay_engine.application.ctrl_syntax import CommandUsageError, syntax_failure
from relay_engine.cli_arguments import Arguments, build_parser
from relay_engine.domain.ctrl_values import CtrlError
from relay_engine.domain.errors import ConfigurationError, ValueConstraintError
from relay_engine.domain.inbox import StorageError


def _legacy(argv: Sequence[str]) -> None:
    build_parser().parse_args(argv, namespace=Arguments())


def main(argv: Sequence[str] | None = None) -> int:
    try:
        return invoke_controller(argv, CommandParsers(_legacy))
    except CommandUsageError:
        return syntax_failure()
    except SystemExit as error:
        return error.code if isinstance(error.code, int) else 1
    except (CtrlError, ConfigurationError, ValueConstraintError, StorageError) as error:
        return command_failure(error)
    except KeyboardInterrupt:
        print('controller observation interrupted; no command was replayed', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
