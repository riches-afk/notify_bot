import asyncio
import json
import sys
from dataclasses import asdict
from typing import Literal, assert_never

from relay_engine.cli_arguments import Arguments
from relay_engine.contracts.ctrl_process import ProcessError
from relay_engine.domain.ctrl_values import CtrlError
from relay_engine.domain.errors import ConfigurationError, ValueConstraintError
from relay_engine.domain.matrix_deletion import MatrixDeletionError, MatrixIdentityDeletion
from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.domain.matrix_identity import (
    MatrixIdentityError,
    MatrixIdentityRegistration,
    MatrixIdentityResume,
)
from relay_engine.domain.matrix_lifecycle import MatrixStorageError
from relay_engine.domain.matrix_onboarding import MatrixOnboardingError
from relay_engine.domain.matrix_onboarding_verification import MatrixVerificationError
from relay_engine.domain.matrix_storage import parse_matrix_client_id
from relay_engine.domain.runtime_status import RuntimeStateError


async def invoke_identity(
    command: Literal['login', 'resume', 'deleteid'], arguments: Arguments,
) -> int:
    from relay_engine.infrastructure.matrix_onboarding_terminal import MatrixOnboardingTerminalError
    from relay_engine.infrastructure.matrix_yaml import MatrixYamlError

    try:
        match command:
            case 'login' | 'resume':
                from relay_engine.application.matrix_identity_registration import (
                    register_identity,
                    resume_identity,
                )
                from relay_engine.infrastructure.matrix_identity_console import (
                    MatrixIdentityConsole,
                )

                console = MatrixIdentityConsole()
                match command:
                    case 'login':
                        identity = await register_identity(MatrixIdentityRegistration(
                            arguments.config, arguments.target_id, arguments.trust_mode,
                        ), console)
                    case 'resume':
                        identity = await resume_identity(MatrixIdentityResume(
                            arguments.config, parse_matrix_client_id(arguments.client_id),
                            arguments.trust_mode,
                        ), console)
                    case unreachable_registration:
                        assert_never(unreachable_registration)
                print(json.dumps(asdict(identity)))
            case 'deleteid':
                client_id = parse_matrix_client_id(arguments.client_id)
                from relay_engine.application.matrix_identity_deletion import delete_identity
                from relay_engine.infrastructure.matrix_deletion_console import (
                    MatrixDeletionConsole,
                )

                result = await delete_identity(
                    MatrixIdentityDeletion(arguments.config, client_id), MatrixDeletionConsole(),
                )
                print(json.dumps(asdict(result)))
                match result.status:
                    case 'cancelled':
                        return 1
                    case 'deleted' | 'already_removed':
                        return 0
                    case unreachable_result:
                        assert_never(unreachable_result)
            case unreachable:
                assert_never(unreachable)
    except (EOFError, KeyboardInterrupt, asyncio.CancelledError):
        print(json.dumps({'result': 'failed', 'category': 'interrupted'}))
        return 1
    except MatrixIdentityError as error:
        print(json.dumps({'result': 'failed', 'category': 'identity',
                          'reason': error.reason, 'client_id': error.client_id}))
        return 1
    except MatrixDeletionError as error:
        print(json.dumps({'result': 'failed', 'category': 'deletion',
                          'reason': error.reason, 'client_id': error.client_id}))
        return 1
    except MatrixStorageError as error:
        print(json.dumps({'result': 'failed', 'category': 'storage', 'reason': error.reason}))
        return 1
    except CtrlError as error:
        print(json.dumps({'result': 'failed', 'category': 'controller', 'reason': error.category}))
        return 1
    except RuntimeStateError as error:
        print(json.dumps({'result': 'failed', 'category': 'runtime', 'reason': error.category}))
        return 1
    except ProcessError as error:
        print(json.dumps({'result': 'failed', 'category': 'process', 'reason': error.category}))
        return 1
    except MatrixYamlError as error:
        print(json.dumps({'result': 'failed', 'category': 'yaml',
                          'reason': error.code, 'published': error.published}))
        return 1
    except MatrixOnboardingError as error:
        print(json.dumps({'result': 'failed', 'category': 'onboarding', 'reason': error.reason}))
        return 1
    except MatrixVerificationError as error:
        print(str(error), file=sys.stderr)
        print(json.dumps({'result': 'failed', 'category': 'verification'}))
        return 1
    except MatrixOnboardingTerminalError as error:
        print(json.dumps({'result': 'failed', 'category': 'terminal', 'reason': error.reason}))
        return 1
    except MatrixSessionError as error:
        print(json.dumps({'result': 'failed', 'category': error.category}))
        return 1
    except (ConfigurationError, ValueConstraintError):
        print(json.dumps({'result': 'failed', 'category': 'configuration'}))
        return 1
    return 0
