import argparse
import asyncio
import json
from dataclasses import asdict, dataclass

from tests.manual.matrix_onboard_fixture import onboard_scenario
from tests.manual.matrix_onboard_flows import (
    complete_tofu,
    interrupted_resume,
    reject_mode_conversion,
)
from tests.manual.matrix_onboard_handoff import engine_handoff
from tests.manual.matrix_onboard_sas_flows import interrupted_sas_resume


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
    mode_conversion_rejected: bool
    sas_interrupted_resume: bool
    live_element_verified: bool = False


async def acceptance() -> OnboardAcceptanceReport:
    async with asyncio.timeout(120):
        async with onboard_scenario() as fresh:
            await complete_tofu(fresh)
        async with onboard_scenario() as before_commit:
            await interrupted_resume(before_commit, after_commit=False)
        async with onboard_scenario() as sas:
            await reject_mode_conversion(sas)
        async with onboard_scenario(peers=2) as interrupted_sas:
            await interrupted_sas_resume(interrupted_sas)
        async with onboard_scenario(peers=2) as resumed:
            await interrupted_resume(resumed)
            resumed.assert_passive()
            digest = await engine_handoff(resumed)
            assert not (resumed.root / "inbox.db").exists()
            return OnboardAcceptanceReport(
                "passed", 2, resumed.server.login_count, True, True, 0, False, True, 2, digest,
                True, True,
            )


def main() -> int:
    parser = argparse.ArgumentParser(description="Test-only Matrix onboarding PTY acceptance.")
    parser.parse_args()
    report = asyncio.run(acceptance())
    print(json.dumps(asdict(report), sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
