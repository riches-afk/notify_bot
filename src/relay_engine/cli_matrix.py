import argparse
import json
from dataclasses import asdict
from pathlib import Path
from typing import assert_never

from relay_engine.cli_arguments import Arguments
from relay_engine.domain.errors import ConfigurationError, SendError, ValueConstraintError
from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.domain.matrix_operations import MatrixOperationSelection, MatrixTrustProof


def add_matrix_commands(parser: argparse.ArgumentParser) -> None:
    selection = argparse.ArgumentParser(add_help=False)
    selection.add_argument("-c", "--config", type=Path, required=True, metavar="PATH")
    selection.add_argument("--client-id", required=True, metavar="ID")
    network = argparse.ArgumentParser(add_help=False, parents=[selection])
    network.add_argument("--target-id", required=True, metavar="ID")
    peer = argparse.ArgumentParser(add_help=False)
    peer.add_argument("--user-id", required=True, metavar="USER")
    peer.add_argument("--device-id", required=True, metavar="DEV")
    commands = parser.add_subparsers(dest="matrix_command", required=True)
    provision = commands.add_parser("provision", parents=[network],
                                    help="Explicitly provision or resume a token-only identity.")
    provision.add_argument("--resume", action="store_true")
    commands.add_parser("inspect", parents=[selection], help="Inspect local identity offline.")
    commands.add_parser("devices", parents=[network], help="List signed room device candidates.")
    trust = commands.add_parser("trust", parents=[network, peer],
                                help="Pin one room device after comparing both fingerprints.")
    trust.add_argument("--ed25519", required=True, metavar="ED")
    trust.add_argument("--curve25519", required=True, metavar="CURVE")
    commands.add_parser("untrust", parents=[selection, peer], help="Revoke one local pin offline.")


async def invoke_matrix(arguments: Arguments) -> int:
    from relay_engine.application.matrix_operations import (
        inspect_matrix,
        matrix_devices,
        provision_matrix,
        trust_matrix,
        untrust_matrix,
    )

    try:
        match arguments.matrix_command:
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
            case unreachable:
                assert_never(unreachable)
    except MatrixSessionError as error:
        print(json.dumps({"result": "failed", "category": error.category}))
        return 1
    except (ConfigurationError, ValueConstraintError, SendError):
        print(json.dumps({"result": "failed", "category": "configuration"}))
        return 1
    return 0
