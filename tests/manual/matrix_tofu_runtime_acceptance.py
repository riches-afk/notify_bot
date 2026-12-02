import argparse
import asyncio
import json
import sqlite3
from pathlib import Path
from tempfile import NamedTemporaryFile

from pydantic import BaseModel, ConfigDict, ValidationError

from tests.manual.matrix_tofu_runtime_scenario import TofuRuntimeReport, run_case
from tests.manual.phase7_acceptance_models import AcceptanceFailure
from tests.manual.polymarket_matrix_process import AcceptanceError


class TofuAcceptanceReport(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    cases: tuple[TofuRuntimeReport, ...]


async def run_acceptance(relay_path: Path) -> TofuAcceptanceReport:
    missing = await run_case(relay_path, baseline_present=False)
    normal = await run_case(relay_path, baseline_present=True)
    return TofuAcceptanceReport(cases=(missing, normal))


class _Arguments(argparse.Namespace):
    relay_path: Path


def main() -> int:
    parser = argparse.ArgumentParser(description="Synthetic v2 Matrix Runtime trust acceptance.")
    parser.add_argument("--relay-path", type=Path, default=Path("src"))
    arguments = parser.parse_args(namespace=_Arguments())
    try:
        report = asyncio.run(run_acceptance(arguments.relay_path))
    except (AssertionError, AcceptanceFailure):
        code = "scenario_assertion"
    except AcceptanceError as error:
        code = error.code
    except TimeoutError:
        code = "deadline"
    except ValidationError:
        code = "validation"
    except (OSError, sqlite3.Error):
        code = "io"
    else:
        with NamedTemporaryFile(
            mode="w", encoding="ascii", prefix="matrix-tofu-runtime-", suffix=".json", delete=False,
        ) as stream:
            stream.write(report.model_dump_json())
        print(report.model_dump_json())
        return 0
    print(json.dumps({"code": code}))
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
