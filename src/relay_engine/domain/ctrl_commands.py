from dataclasses import dataclass
from typing import Final, Literal

type CommandKind = Literal[
    'legacy', 'start', 'preflight', 'config_use', 'credentials_use',
    'credentials_clear', 'settings', 'onboarding', 'help',
]


@dataclass(frozen=True, slots=True)
class ForegroundCommand:
    argv: tuple[str, ...]
    mode: Literal['legacy', 'onboarding'] = 'legacy'


@dataclass(frozen=True, slots=True)
class CommandOption:
    names: tuple[str, ...]
    value: Literal['path', 'integer', 'seconds', 'text', 'choice'] | None = None
    choices: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Command:
    path: tuple[str, ...]
    kind: CommandKind
    summary: str
    options: tuple[CommandOption, ...] = ()
    operands: tuple[str, ...] = ()
    requires_idle: bool = False


CONFIG: Final = CommandOption(('-c', '--config'), 'path')
CREDENTIALS: Final = CommandOption(('--matrix-credentials',), 'path')
ENVIRONMENT: Final = CommandOption(('--environment-only',))
WAIT: Final = CommandOption(('--wait-seconds',), 'seconds')
LIMIT: Final = CommandOption(('--limit',), 'integer')
CLIENT: Final = CommandOption(('--client-id',), 'text')
TARGET: Final = CommandOption(('--target-id',), 'text')
USER: Final = CommandOption(('--user-id',), 'text')
DEVICE: Final = CommandOption(('--device-id',), 'text')
RESUME: Final = CommandOption(('--resume',))
ONBOARDING: Final = (
    CONFIG, CommandOption(('--credentials', '--matrix-credentials'), 'path'), TARGET, RESUME,
    CommandOption(('--trust-mode',), 'choice', ('sas', 'tofu')),
    CommandOption(('--migrate-tofu',)),
)
COMMANDS: Final = (
    Command(('help',), 'help', 'Show command help without side effects.', operands=('command',)),
    Command(('start',), 'start', 'Start or observe a detached Runtime.',
            (CONFIG, CREDENTIALS, ENVIRONMENT, WAIT)),
    Command(('config', 'use'), 'config_use', 'Select an existing local configuration.',
            operands=('path',)),
    Command(('config', 'preflight'), 'preflight', 'Validate locally without provider or inbox I/O.',
            (CONFIG, CREDENTIALS, ENVIRONMENT)),
    Command(('credentials', 'use'), 'credentials_use', 'Select a private file reference only.',
            operands=('path',)),
    Command(('credentials', 'clear'), 'credentials_clear', 'Clear the selected reference.'),
    Command(('settings', 'show'), 'settings', 'Show paths and observation wait defaults.'),
    Command(('matrix', 'login'), 'onboarding',
            'Onboard in foreground; require --credentials / --matrix-credentials output.',
            ONBOARDING, requires_idle=True),
    Command(('matrix', 'resume'), 'onboarding',
            'Resume retained identity; require --credentials / --matrix-credentials output.',
            ONBOARDING, requires_idle=True),
    Command(('run',), 'legacy',
            'Run attached through drain; --environment-only skips selected credentials.',
            (CONFIG, CREDENTIALS, ENVIRONMENT), requires_idle=True),
    Command(('config', 'check'), 'legacy', 'Validate ambient names without run credentials.',
            (CONFIG,)),
    Command(('status',), 'legacy', 'Read durable gauges and runtime observations.', (CONFIG,)),
    Command(('health',), 'legacy', 'Read runtime freshness and database access.', (CONFIG,)),
    Command(('queue', 'list'), 'legacy', 'Read active work.',
            (CONFIG, LIMIT,
             CommandOption(('--status',), 'choice', ('pending', 'sending', 'retry')))),
    Command(('dlq', 'list'), 'legacy', 'Read both dead-letter origins.', (CONFIG, LIMIT)),
    Command(('dlq', 'show'), 'legacy', 'Read safe metadata and history.',
            (CONFIG,), ('dead_letter_id',)),
    Command(('dlq', 'requeue'), 'legacy', 'Validate and requeue one origin without sending.',
            (CONFIG,), ('dead_letter_id',)),
    Command(('db', 'migrate'), 'legacy', 'Explicitly create or migrate storage.',
            (CONFIG,), requires_idle=True),
    Command(('db', 'backup'), 'legacy', 'Back up existing storage online to a new destination.',
            (CONFIG, CommandOption(('--output',), 'path'))),
    Command(('matrix', 'provision'), 'legacy', 'Provision an explicitly selected Matrix identity.',
            (CONFIG, CLIENT, TARGET, RESUME), requires_idle=True),
    Command(('matrix', 'inspect'), 'legacy', 'Inspect the existing local Matrix identity.',
            (CONFIG, CLIENT)),
    Command(('matrix', 'devices'), 'legacy', 'Read signed room-device candidates.',
            (CONFIG, CLIENT, TARGET)),
    Command(('matrix', 'trust'), 'legacy', 'Pin a device after independent key comparison.',
            (CONFIG, CLIENT, TARGET, USER, DEVICE, CommandOption(('--ed25519',), 'text'),
             CommandOption(('--curve25519',), 'text')), requires_idle=True),
    Command(('matrix', 'untrust'), 'legacy', 'Revoke one local device pin.',
            (CONFIG, CLIENT, USER, DEVICE), requires_idle=True),
)


def find_command(argv: tuple[str, ...]) -> Command | None:
    return next((command for command in COMMANDS
                 if argv[:len(command.path)] == command.path), None)
