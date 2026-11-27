import sys
from collections.abc import Sequence

from relay_engine.application.ctrl_commands import CommandParsers, invoke_controller
from relay_engine.application.ctrl_syntax import CommandUsageError, syntax_failure
from relay_engine.application.matrix_onboarding_cli import parse_arguments
from relay_engine.cli_arguments import Arguments, build_parser
from relay_engine.domain.ctrl_values import CtrlError
from relay_engine.domain.errors import ConfigurationError, ValueConstraintError


def _legacy(argv: Sequence[str]) -> None:
    build_parser().parse_args(argv, namespace=Arguments())


def _onboarding(argv: Sequence[str]) -> None:
    parse_arguments(list(argv))


def main(argv: Sequence[str] | None = None) -> int:
    try:
        return invoke_controller(argv, CommandParsers(_legacy, _onboarding))
    except CommandUsageError:
        return syntax_failure()
    except SystemExit as error:
        return error.code if isinstance(error.code, int) else 1
    except (CtrlError, ConfigurationError, ValueConstraintError):
        print('controller operation failed; check local bindings, private files and reservations',
              file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print('controller observation interrupted; no command was replayed', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
