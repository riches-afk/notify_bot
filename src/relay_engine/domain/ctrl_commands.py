from dataclasses import dataclass, replace
from typing import Final, Literal, assert_never

type CommandKind = Literal[
    'legacy', 'start', 'preflight', 'config_use', 'credentials_use',
    'credentials_clear', 'settings', 'onboarding', 'help',
    'stop', 'wait', 'recover', 'process_status', 'reload',
    'logs', 'history', 'history_clear', 'exit',
]


@dataclass(frozen=True, slots=True)
class ForegroundCommand:
    argv: tuple[str, ...]
    mode: Literal['legacy', 'onboarding'] = 'legacy'


@dataclass(frozen=True, slots=True)
class CommandOption:
    """Required options remain mandatory after session defaults have been applied."""

    names: tuple[str, ...]
    value: Literal['path', 'integer', 'seconds', 'text', 'choice'] | None = None
    choices: tuple[str, ...] = ()
    required: bool = False
    requires: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Command:
    path: tuple[str, ...]
    kind: CommandKind
    summary: str
    options: tuple[CommandOption, ...] = ()
    operands: tuple[str, ...] = ()
    requires_idle: bool = False
    confirm: bool = False


CONFIG: Final = CommandOption(('-c', '--config'), 'path')
CREDENTIALS: Final = CommandOption(('--matrix-credentials',), 'path')
ENVIRONMENT: Final = CommandOption(('--environment-only',))
WAIT: Final = CommandOption(('--wait-seconds',), 'seconds')
EXIT_OPTIONS: Final = (CommandOption(('--stop',)), replace(WAIT, requires=('--stop',)))
LIMIT: Final = CommandOption(('--limit',), 'integer')
CLIENT: Final = CommandOption(('--client-id',), 'text', required=True)
TARGET: Final = CommandOption(('--target-id',), 'text', required=True)
USER: Final = CommandOption(('--user-id',), 'text', required=True)
DEVICE: Final = CommandOption(('--device-id',), 'text', required=True)
RESUME: Final = CommandOption(('--resume',))
ONBOARDING: Final = (
    CONFIG, CommandOption(('--credentials', '--matrix-credentials'), 'path', required=True),
    replace(TARGET, required=False), RESUME,
    CommandOption(('--trust-mode',), 'choice', ('sas', 'tofu')),
    CommandOption(('--migrate-tofu',)),
)
COMMANDS: Final = (
    Command(('help',), 'help', 'Show command help without side effects.', operands=('command',)),
    Command(('history',), 'history', 'Show admitted whole-line command history.'),
    Command(('history', 'clear'), 'history_clear', 'Clear only owned history and current recall.'),
    Command(('logs',), 'logs', 'Read captured output of the current recorded launch.',
            (CommandOption(('--lines',), 'integer'), CommandOption(('--follow',)))),
    Command(('exit',), 'exit', 'Leave the console; detached Runtime continues.', EXIT_OPTIONS),
    Command(('quit',), 'exit', 'Leave the console; detached Runtime continues.', EXIT_OPTIONS),
    Command(('start',), 'start', 'Start or observe a detached Runtime.',
            (CONFIG, CREDENTIALS, ENVIRONMENT, WAIT)),
    Command(('stop',), 'stop', 'Gracefully stop recorded launch; stopped is a successful no-op.',
            (WAIT,)),
    Command(('wait',), 'wait', 'Observe startup or physical shutdown without signaling or replay.',
            (WAIT,)),
    Command(('recover',), 'recover', 'Reconcile recorded evidence without starting or signaling.'),
    Command(('process', 'status'), 'process_status',
            'Observe recorded process evidence or an external Runtime; never adopt it.'),
    Command(('reload',), 'reload', 'Preflight, physically stop, then start a fresh replacement.',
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
            (CONFIG,), ('dead_letter_id',), confirm=True),
    Command(('db', 'migrate'), 'legacy', 'Explicitly create or migrate storage.',
            (CONFIG,), requires_idle=True, confirm=True),
    Command(('db', 'backup'), 'legacy', 'Back up existing storage online to a new destination.',
            (CONFIG, CommandOption(('--output',), 'path', required=True))),
    Command(('matrix', 'provision'), 'legacy', 'Provision an explicitly selected Matrix identity.',
            (CONFIG, CLIENT, TARGET, RESUME), requires_idle=True),
    Command(('matrix', 'inspect'), 'legacy', 'Inspect the existing local Matrix identity.',
            (CONFIG, CLIENT)),
    Command(('matrix', 'devices'), 'legacy', 'Read signed room-device candidates.',
            (CONFIG, CLIENT, TARGET)),
    Command(('matrix', 'trust'), 'legacy', 'Pin a device after independent key comparison.',
            (CONFIG, CLIENT, TARGET, USER, DEVICE,
             CommandOption(('--ed25519',), 'text', required=True),
             CommandOption(('--curve25519',), 'text', required=True)), requires_idle=True,
            confirm=True),
    Command(('matrix', 'untrust'), 'legacy', 'Revoke one local device pin.',
            (CONFIG, CLIENT, USER, DEVICE), requires_idle=True, confirm=True),
)


def find_command(argv: tuple[str, ...]) -> Command | None:
    return max((command for command in COMMANDS if argv[:len(command.path)] == command.path),
               key=lambda command: len(command.path), default=None)


def command_guidance(command: Command) -> str:
    effects = command.summary
    suffix = ''
    match command.kind:
        case 'start':
            effects = ('Starts a detached process and may create/migrate inbox storage. '
                       'Readiness is required for exit 0; pending returns 1. '
                       'Startup observation defaults to 30 seconds.')
            suffix = ' -c runtime/relay.yaml --wait-seconds 30'
        case 'reload':
            effects = ('Uses recorded config/credentials unless explicitly overridden here. '
                       'Preflights before stopping; replacement requires physical old exit. '
                       'No active launch returns 1 with action start. '
                       'Default whole budget: 60 seconds.')
            suffix = ' --wait-seconds 60'
        case 'stop':
            effects = ('Stops the recorded process independently of current YAML/credentials. '
                       'Exit 0 requires physical exit and reservation release, '
                       'or no active launch. '
                       'Default observation: 60 seconds; pending shutdown returns 1 and continues.')
            suffix = ' --wait-seconds 60'
        case 'wait':
            effects = ('Observes only; never signals or resumes an interrupted reload. '
                       'Default observation: 60 seconds. '
                       'Ready/stopped returns 0; pending returns 1.')
            suffix = ' --wait-seconds 60'
        case 'recover':
            effects = ('Writes evidence-based reconciliation only; '
                       'never starts, signals or replays. '
                       'Ready/stopped returns 0; unresolved evidence returns 1.')
        case 'process_status':
            effects = ('Reads recorded DB/process evidence without reconciliation writes. '
                       'Without a launch, optionally observes the selected DB through cold status. '
                       'External processes are never adopted/signaled. '
                       'Unresolved evidence returns 1.')
        case 'preflight':
            suffix = ' -c runtime/relay.yaml --environment-only'
        case 'config_use':
            suffix = ' runtime/relay.yaml'
        case 'credentials_use':
            suffix = ' runtime/matrix/credentials.json'
        case 'onboarding':
            suffix = ' -c runtime/relay.yaml --credentials runtime/matrix/credentials.json'
        case 'logs':
            effects = ('Reads only the recorded launch; default last 100 lines, range 1..1000. '
                       'Follow stays pinned to that launch; Ctrl-C returns to the prompt.')
            suffix = ' --lines 100 --follow'
        case 'exit':
            effects = ('Default exit leaves detached Runtime untouched. --stop exits only after '
                       'physical stop and reservation release; pending stays at the prompt. '
                       '--wait-seconds requires --stop; default stop budget: 60 seconds.')
            suffix = ' --stop --wait-seconds 60'
        case 'legacy':
            if CONFIG in command.options:
                suffix = ' -c runtime/relay.yaml'
            for option in command.options:
                match option.value:
                    case 'text':
                        operand = option.names[0].lstrip('-').replace('-', '_').upper()
                        suffix += ' ' + option.names[0] + ' ' + operand
                    case 'path' | 'integer' | 'seconds' | 'choice' | None:
                        continue
                    case unreachable_option:
                        assert_never(unreachable_option)
            if any('--output' in option.names for option in command.options):
                suffix += ' --output runtime/backup.db'
            suffix += ''.join(' ' + operand.upper() for operand in command.operands)
        case 'credentials_clear' | 'settings' | 'help' | 'history' | 'history_clear':
            suffix = ''
        case unreachable:
            assert_never(unreachable)
    return 'Effects: ' + effects + '\nExample: ' + ' '.join(command.path) + suffix
