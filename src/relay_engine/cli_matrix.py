import argparse
import json
from dataclasses import asdict
from pathlib import Path
from typing import assert_never

from relay_engine.cli_arguments import Arguments, parser_options
from relay_engine.domain.errors import ConfigurationError, SendError, ValueConstraintError
from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.domain.matrix_operations import MatrixOperationSelection, MatrixTrustProof


def add_matrix_commands(parser: argparse.ArgumentParser) -> None:
    selection = argparse.ArgumentParser(add_help=False, **parser_options())
    selection.add_argument("-c", "--config", type=Path, required=True, metavar="PATH")
    selection.add_argument("--client-id", required=True, metavar="ID")
    network = argparse.ArgumentParser(add_help=False, parents=[selection],
                                      **parser_options())
    network.add_argument("--target-id", required=True, metavar="ID")
    peer = argparse.ArgumentParser(add_help=False, **parser_options())
    peer.add_argument("--user-id", required=True, metavar="USER")
    peer.add_argument("--device-id", required=True, metavar="DEV")
    commands = parser.add_subparsers(dest="matrix_command", required=True)
    configuration = argparse.ArgumentParser(add_help=False, **parser_options())
    configuration.add_argument("-c", "--config", type=Path, required=True, metavar="PATH")
    login = commands.add_parser("login", parents=[configuration], allow_abbrev=False,
                                help="Create a managed identity and register it after Ready.",
                                **parser_options())
    login.add_argument("--target-id", metavar="ID")
    login.add_argument("--trust-mode", choices=("sas", "tofu"),
                       help="Defaults to SAS; TOFU explicitly selects local first-use trust.")
    resume = commands.add_parser("resume", parents=[selection], allow_abbrev=False,
                                 help="Resume a retained identity and finish YAML registration.",
                                 **parser_options())
    resume.add_argument("--trust-mode", choices=("sas", "tofu"),
                        help="Follow the saved trust mode when omitted; conflicts are rejected.")
    listing = commands.add_parser("lsid", help="List registered Matrix identities from YAML.",
                                  **parser_options())
    listing.add_argument("-c", "--config", type=Path, required=True, metavar="PATH")
    deletion = commands.add_parser("deleteid", parents=[configuration], allow_abbrev=False,
                                   help="Preview terminal deletion of a fully stopped identity.",
                                   **parser_options())
    deletion.add_argument("client_id", metavar="ID")
    provision = commands.add_parser("provision", parents=[network],
                                    help="Resume provisioning of a managed identity.",
                                    **parser_options())
    provision.add_argument("--resume", action="store_true")
    commands.add_parser("inspect", parents=[selection], help="Inspect local identity offline.",
                        **parser_options())
    commands.add_parser("devices", parents=[network], help="List signed room device candidates.",
                        **parser_options())
    trust = commands.add_parser("trust", parents=[network, peer],
                                help="Pin one room device after comparing both fingerprints.",
                                **parser_options())
    trust.add_argument("--ed25519", required=True, metavar="ED")
    trust.add_argument("--curve25519", required=True, metavar="CURVE")
    commands.add_parser("untrust", parents=[selection, peer], help="Revoke one local pin offline.",
                        **parser_options())


async def invoke_matrix(arguments: Arguments) -> int:
    from relay_engine.application.cli_diagnostics import cli_error_report
    from relay_engine.domain.matrix_lifecycle import MatrixStorageError

    try:
        match arguments.matrix_command:
            case ("login" | "resume" | "deleteid") as command:
                from relay_engine.cli_matrix_identity import invoke_identity

                return await invoke_identity(command, arguments)
            case "lsid":
                from relay_engine.application.matrix_identity_listing import list_matrix_identities

                print(json.dumps(asdict(list_matrix_identities(arguments.config))))
            case ("provision" | "inspect" | "devices" | "trust" | "untrust") as command:
                from relay_engine.application.matrix_operations import (
                    inspect_matrix,
                    matrix_devices,
                    provision_matrix,
                    trust_matrix,
                    untrust_matrix,
                )

                match command:
                    case "provision":
                        report = await provision_matrix(MatrixOperationSelection(
                            arguments.config, arguments.client_id, arguments.target_id,
                        ), resume=arguments.resume)
                        print(json.dumps(asdict(report)))
                    case "inspect":
                        print(json.dumps(asdict(inspect_matrix(MatrixOperationSelection(
                            arguments.config, arguments.client_id,
                        )))))
                    case "devices":
                        print(json.dumps(asdict(await matrix_devices(MatrixOperationSelection(
                            arguments.config, arguments.client_id, arguments.target_id,
                        )))))
                    case "trust":
                        print(json.dumps(asdict(await trust_matrix(MatrixOperationSelection(
                            arguments.config, arguments.client_id, arguments.target_id,
                        ), MatrixTrustProof(arguments.user_id, arguments.device_id,
                                            arguments.ed25519, arguments.curve25519)))))
                    case "untrust":
                        print(json.dumps(asdict(untrust_matrix(MatrixOperationSelection(
                            arguments.config, arguments.client_id,
                        ), arguments.user_id, arguments.device_id))))
                    case unreachable_operation:
                        assert_never(unreachable_operation)
            case unreachable:
                assert_never(unreachable)
    except MatrixStorageError as storage_error:
        print(json.dumps({
            "result": "failed", "category": "storage", "reason": storage_error.reason,
        }))
        return 1
    except MatrixSessionError as error:
        print(json.dumps({"result": "failed", "category": error.category,
                          "diagnostic": cli_error_report(error)}))
        return 1
    except (ConfigurationError, ValueConstraintError, SendError) as configuration_error:
        print(json.dumps({"result": "failed", "category": "configuration",
                          "diagnostic": cli_error_report(configuration_error)}))
        return 1
    return 0
