from dataclasses import dataclass
from pathlib import Path
from typing import assert_never

from relay_engine.application.ctrl_syntax import CommandUsageError, insert_options, option_value
from relay_engine.domain.ctrl_commands import Command
from relay_engine.domain.ctrl_state import CtrlSettings, CtrlState
from relay_engine.domain.ctrl_values import CtrlBusy, CtrlError
from relay_engine.infrastructure.ctrl_files import CtrlFiles, CtrlLock


@dataclass(frozen=True, slots=True)
class SessionSelection:
    config: Path | None = None
    credentials: Path | None = None


def selected_defaults(settings: CtrlSettings, session: SessionSelection) -> SessionSelection:
    return SessionSelection(
        session.config if session.config is not None else
        None if settings.selected_config is None else Path(settings.selected_config),
        session.credentials if session.credentials is not None else
        None if settings.selected_credentials is None else Path(settings.selected_credentials),
    )


def forward_arguments(
    command: Command, argv: tuple[str, ...], defaults: SessionSelection,
) -> tuple[str, ...]:
    forwarded = argv
    if option_value(argv, ('-c', '--config')) is None and defaults.config is not None:
        forwarded = insert_options(forwarded, ('--config', str(defaults.config)))
    if command.path == ('run',):
        boundary = forwarded.index('--') if '--' in forwarded else len(forwarded)
        environment_only = '--environment-only' in forwarded[:boundary]
        explicit = option_value(forwarded, ('--matrix-credentials',))
        if environment_only and explicit is not None:
            raise CommandUsageError()
        forwarded = (*tuple(word for word in forwarded[:boundary] if word != '--environment-only'),
                     *forwarded[boundary:])
        if not environment_only and explicit is None and defaults.credentials is not None:
            forwarded = insert_options(
                forwarded, ('--matrix-credentials', str(defaults.credentials)),
            )
    return forwarded


def onboarding_arguments(argv: tuple[str, ...]) -> tuple[str, ...]:
    tail = argv[2:]
    boundary = tail.index('--') if '--' in tail else len(tail)
    translated = tuple('--credentials' + word[len('--matrix-credentials'):]
                       if word.partition('=')[0] == '--matrix-credentials' else word
                       for word in tail[:boundary]) + tail[boundary:]
    if option_value(translated, ('--credentials',)) is None:
        raise CommandUsageError()
    if argv[:2] == ('matrix', 'resume') and '--resume' not in translated[:boundary]:
        translated = insert_options(translated, ('--resume',))
    return translated


def require_idle(files: CtrlFiles) -> None:
    with files.lock() as lock:
        match lock:
            case CtrlBusy():
                raise CtrlError('lock')
            case CtrlLock():
                state = files.read(CtrlState)
                if state is not None:
                    if state.phase != 'exited':
                        raise CtrlError('binding')
                    with files.lock('reservation', launch_id=state.launch_id) as reservation:
                        if isinstance(reservation, CtrlBusy):
                            raise CtrlError('binding')
            case unreachable:
                assert_never(unreachable)
