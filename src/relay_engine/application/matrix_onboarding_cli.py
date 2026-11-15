from __future__ import annotations

import argparse
import asyncio
import signal
import sys
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from relay_engine.domain.matrix_onboarding import MatrixOnboardingTrustMode
    from relay_engine.infrastructure.matrix_onboarding_config import MatrixOnboardingTarget
    from relay_engine.infrastructure.matrix_onboarding_console import MatrixOnboardingConsole


class OnboardingArguments(argparse.Namespace):
    config: Path
    credentials: Path
    target_id: str | None
    resume: bool
    migrate_tofu: bool
    trust_mode: MatrixOnboardingTrustMode | None


def _formatter(prog: str) -> argparse.HelpFormatter:
    if sys.version_info >= (3, 14):
        return argparse.HelpFormatter(prog, width=80, color=False)
    return argparse.HelpFormatter(prog, width=80)


def parse_arguments(argv: list[str] | None = None) -> OnboardingArguments:
    parser = argparse.ArgumentParser(
        prog="matrix_onboard.py", description="Retain and verify a dedicated Matrix sender device.",
        add_help=False, formatter_class=_formatter, allow_abbrev=False,
    )
    if sys.version_info >= (3, 14):
        parser.color = False
    parser.add_argument("-h", "--help", action="help", help="Show this help message and exit.")
    parser.add_argument("-c", "--config", type=Path, required=True, metavar="PATH")
    parser.add_argument("--credentials", type=Path, metavar="FILE",
                        default=Path("runtime/matrix-onboard/credentials.json"))
    parser.add_argument("--target-id", metavar="ID")
    parser.add_argument("--resume", action="store_true",
                        help="Resume the retained identity; never log in again.")
    parser.add_argument("--trust-mode", choices=("sas", "tofu"),
                        help="Fresh state defaults to SAS; resume follows the stored version. "
                             "TOFU is explicit local first-use trust, not SAS proof.")
    parser.add_argument("--migrate-tofu", action="store_true",
                        help="Convert legacy credentials to full-room TOFU with --resume.")
    arguments = parser.parse_args(argv, namespace=OnboardingArguments())
    if arguments.migrate_tofu and not arguments.resume:
        parser.error("--migrate-tofu requires --resume")
    if arguments.migrate_tofu and arguments.trust_mode == "sas":
        parser.error("--migrate-tofu conflicts with --trust-mode sas")
    return arguments


async def _run(
    binding: MatrixOnboardingTarget, arguments: OnboardingArguments,
    console: MatrixOnboardingConsole,
) -> None:
    from relay_engine.application.matrix_onboarding import complete_matrix_onboarding

    loop = asyncio.get_running_loop()
    task = asyncio.current_task()
    assert task is not None
    interrupted = False

    def interrupt() -> None:
        nonlocal interrupted
        if not interrupted:
            interrupted = True
            task.cancel()

    previous = {signum: signal.getsignal(signum) for signum in (signal.SIGINT, signal.SIGTERM)}
    try:
        for signum in previous:
            loop.add_signal_handler(signum, interrupt)
        await complete_matrix_onboarding(
            binding, arguments.credentials, console, resume=arguments.resume,
            migrate_tofu=arguments.migrate_tofu, trust_mode=arguments.trust_mode,
        )
    finally:
        for signum, handler in previous.items():
            loop.remove_signal_handler(signum)
            signal.signal(signum, handler)


def main(argv: list[str] | None = None) -> int:
    arguments = parse_arguments(argv)

    from relay_engine.application.matrix_onboarding_selection import select_matrix_onboarding_target
    from relay_engine.domain.errors import ConfigurationError, ValueConstraintError
    from relay_engine.domain.matrix_errors import MatrixSessionError
    from relay_engine.domain.matrix_onboarding import MatrixOnboardingError
    from relay_engine.domain.matrix_onboarding_verification import MatrixVerificationError
    from relay_engine.infrastructure.matrix_onboarding_console import MatrixOnboardingConsole
    from relay_engine.infrastructure.matrix_onboarding_terminal import MatrixOnboardingTerminalError

    console = MatrixOnboardingConsole()
    try:
        binding = select_matrix_onboarding_target(
            arguments.config, arguments.target_id, choose_target=console.choose_target,
        )
        asyncio.run(_run(binding, arguments, console))
        console.show_ready()
    except (KeyboardInterrupt, asyncio.CancelledError, EOFError):
        print("Interrupted: not completed. Use --resume for retained credentials.", file=sys.stderr)
        return 1
    except MatrixOnboardingTerminalError as error:
        print(f"Terminal [{error.reason}]: use a canonical terminal and exact target ID.",
              file=sys.stderr)
        return 1
    except MatrixOnboardingError as error:
        print(f"Onboarding [{error.reason}]: check private paths and selected binding. "
               "Existing credentials require --resume. Uncertain login cannot be retried silently; "
               "legacy v1 conversion requires --resume --migrate-tofu. "
              "preserve the retained session and crypto store.", file=sys.stderr)
        return 1
    except MatrixVerificationError as error:
        print(f"{error}\nNo ready result. Preserve credentials/store and use --resume.",
              file=sys.stderr)
        return 1
    except MatrixSessionError as error:
        print(f"Matrix [{error.category}]: check connectivity, authorization and unchanged device "
              "keys. Preserve credentials/store and use --resume for a retained identity.",
              file=sys.stderr)
        return 1
    except ConfigurationError:
        print("Configuration: check the config, enabled Matrix target and explicit proxy settings.",
              file=sys.stderr)
        return 1
    except ValueConstraintError:
        print("Input: enter a canonical Matrix user ID (@user:server) and existing room ID.",
              file=sys.stderr)
        return 1
    return 0
