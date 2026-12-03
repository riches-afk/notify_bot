from typing import Literal, assert_never

type FilesystemCode = Literal[
    'path_missing', 'path_type_mismatch', 'path_owner_mismatch', 'path_mode_mismatch',
    'path_symlink', 'path_hardlinked', 'path_changed', 'filesystem_failed',
]
type RecordCode = Literal[
    'record_invalid_json', 'record_invalid_schema', 'record_version_unsupported',
    'record_too_large', 'record_inconsistent', 'record_binding_mismatch',
    'record_publication_failed',
]
type ProcessCode = Literal[
    'process_capability_unavailable', 'process_spawn_failed', 'process_identity_mismatch',
    'process_exited', 'process_handle_failed', 'process_wait_failed', 'process_signal_failed',
    'process_registration_missing',
]
type ObservationCode = Literal[
    'observation_unavailable', 'observation_stale', 'observation_inconsistent',
    'readiness_pending', 'observation_deadline',
]
type DiagnosticCode = FilesystemCode | RecordCode | ProcessCode | ObservationCode
type DiagnosticStage = Literal[
    'workspace', 'settings', 'configuration', 'controller', 'history', 'reservation',
    'intent', 'spawn', 'registration', 'readiness', 'stop', 'reload', 'recovery',
    'foreground', 'observation', 'logs',
    'reload_before_stop', 'reload_stop', 'reload_after_stop', 'reload_replacement',
]
type DiagnosticOperation = Literal[
    'inspect', 'stat', 'lstat', 'open', 'close', 'read', 'decode', 'validate', 'mkdir', 'chmod',
    'lock', 'write', 'fsync', 'replace', 'unlink', 'preflight', 'spawn', 'identity',
    'wait', 'signal', 'observe', 'publish', 'start', 'stop', 'reload', 'recover', 'attach',
]
type ResourceKind = Literal[
    'workspace', 'controller_directory', 'history_directory', 'launch_directory',
    'lock_file', 'settings_record', 'state_record', 'intent_record', 'child_record',
    'stop_record', 'exit_record', 'history_record', 'config_file', 'database',
    'database_directory', 'log_file', 'interpreter', 'process', 'procfs', 'reservation',
    'terminal', 'observation',
]
type OsCause = Literal[
    'permission_denied', 'not_found', 'not_directory', 'is_directory', 'already_exists',
    'read_only', 'no_space', 'too_many_open_files', 'symlink_loop', 'busy', 'interrupted',
    'unsupported', 'process_missing', 'io_error', 'unknown',
]
type NextAction = Literal[
    'inspect_permissions', 'prepare_directory', 'preserve_records', 'check_configuration',
    'check_capabilities', 'recover', 'wait', 'inspect_process', 'inspect_observation',
    'start', 'check_configuration_then_start',
]


def diagnostic_summary(code: DiagnosticCode) -> str:
    match code:
        case 'path_missing':
            return 'required local path was not found'
        case 'path_type_mismatch':
            return 'local path has an unexpected file type'
        case 'path_owner_mismatch':
            return 'local path has an unexpected owner'
        case 'path_mode_mismatch':
            return 'local path has an unexpected permission mode'
        case 'path_symlink':
            return 'local path is a symbolic link'
        case 'path_hardlinked':
            return 'local file has multiple hard links'
        case 'path_changed':
            return 'local path identity changed during the operation'
        case 'filesystem_failed':
            return 'local filesystem operation failed'
        case 'record_invalid_json':
            return 'controller record could not be decoded as JSON'
        case 'record_invalid_schema':
            return 'controller record does not satisfy its schema'
        case 'record_version_unsupported':
            return 'controller record version is unsupported'
        case 'record_too_large':
            return 'controller record exceeds its size limit'
        case 'record_inconsistent':
            return 'controller records contain inconsistent evidence'
        case 'record_binding_mismatch':
            return 'controller record does not match the required binding'
        case 'record_publication_failed':
            return 'controller record publication did not complete'
        case 'process_capability_unavailable':
            return 'required process control capability is unavailable'
        case 'process_spawn_failed':
            return 'process spawn operation failed'
        case 'process_identity_mismatch':
            return 'observed process identity does not match the recorded identity'
        case 'process_exited':
            return 'observed process has exited'
        case 'process_handle_failed':
            return 'process handle operation failed'
        case 'process_wait_failed':
            return 'process wait operation failed'
        case 'process_signal_failed':
            return 'process signal operation failed'
        case 'process_registration_missing':
            return 'required process registration was not observed'
        case 'observation_unavailable':
            return 'required runtime observation is unavailable'
        case 'observation_stale':
            return 'runtime observation is stale'
        case 'observation_inconsistent':
            return 'runtime observations contain inconsistent evidence'
        case 'readiness_pending':
            return 'process readiness has not been observed'
        case 'observation_deadline':
            return 'observation deadline expired; process outcome remains unproven'
        case unreachable:
            assert_never(unreachable)


def next_action_text(action: NextAction) -> str:
    match action:
        case 'inspect_permissions':
            return 'inspect private ownership, modes and links; preserve files'
        case 'prepare_directory':
            return 'prepare the required private directory before an explicit retry'
        case 'preserve_records':
            return 'preserve controller records; inspect metadata version and provenance'
        case 'check_configuration':
            return 'check explicit config and credential selections with config preflight'
        case 'check_capabilities':
            return 'inspect required Linux process capabilities before managed operations'
        case 'recover':
            return 'use process status and recover before an explicit retry'
        case 'wait':
            return 'use process status and wait; shutdown may remain in progress'
        case 'inspect_process':
            return 'preserve records; inspect process identity; never signal a guessed PID'
        case 'inspect_observation':
            return 'inspect runtime observations; do not infer process exit or provider health'
        case 'start':
            return 'use an explicit start after checking configuration; no replacement was started'
        case 'check_configuration_then_start':
            return 'check config and bindings, then explicitly start; the previous process stopped'
        case unreachable:
            assert_never(unreachable)
