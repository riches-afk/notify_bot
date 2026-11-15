import argparse
import asyncio
import json
import os
from dataclasses import asdict, dataclass
from pathlib import Path
from uuid import uuid4

from tests.manual.matrix_onboard_fixture import onboard_scenario
from tests.manual.matrix_onboard_flows import complete_tofu, interrupted_resume, legacy_conversion
from tests.manual.matrix_onboard_handoff import engine_handoff


@dataclass(frozen=True, slots=True)
class OnboardAcceptanceReport:
    result: str
    tofu_devices: int
    retained_login_count: int
    interrupted_resume: bool
    repeated_ready_resume: bool
    onboarding_room_sends: int
    inbox_created: bool
    same_store_identity: bool
    encrypted_handoff_receivers: int
    decrypted_body_sha256: str
    explicit_legacy_conversion: bool = True
    live_element_verified: bool = False


async def acceptance() -> OnboardAcceptanceReport:
    async with asyncio.timeout(90):
        async with onboard_scenario() as fresh:
            await complete_tofu(fresh)
        async with onboard_scenario() as before_commit:
            await interrupted_resume(before_commit, after_commit=False)
        async with onboard_scenario() as legacy:
            await legacy_conversion(legacy)
        async with onboard_scenario(peers=2) as resumed:
            await interrupted_resume(resumed)
            resumed.assert_passive()
            digest = await engine_handoff(resumed)
            assert not (resumed.root / "inbox.db").exists()
            return OnboardAcceptanceReport(
                "passed", 2, resumed.server.login_count, True, True, 0, False, True, 2, digest,
            )


def main() -> int:
    parser = argparse.ArgumentParser(description="Test-only Matrix onboarding PTY acceptance.")
    parser.parse_args()
    report = asyncio.run(acceptance())
    path = Path("runtime") / f"matrix-onboard-acceptance-{uuid4().hex}.json"
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="ascii") as output:
        json.dump(asdict(report), output, sort_keys=True)
        output.write("\n")
    print(f"Acceptance passed; safe report: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
