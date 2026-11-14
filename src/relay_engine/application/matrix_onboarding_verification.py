from relay_engine.contracts.matrix_onboarding_verification import MatrixVerificationPrompts
from relay_engine.domain.matrix_onboarding_verification import (
    MatrixVerificationDevice,
    MatrixVerificationError,
    MatrixVerificationReport,
)
from relay_engine.infrastructure.matrix_onboarding_sas_resources import onboarding_sas_session
from relay_engine.infrastructure.matrix_operator_resources import MatrixOperatorSettings


async def verify_matrix_onboarding(
    settings: MatrixOperatorSettings, room_id: str, prompts: MatrixVerificationPrompts,
) -> MatrixVerificationReport:
    observed: dict[tuple[str, str], MatrixVerificationDevice] = {}
    complete = False
    async with onboarding_sas_session(settings, room_id) as session:
        while True:
            reports = await session.coverage()
            pending: list[MatrixVerificationDevice] = []
            for report in reports:
                device = MatrixVerificationDevice(
                    report.user_id, report.device_id, report.ed25519, report.curve25519,
                )
                key = (device.user_id, device.device_id)
                previous = observed.get(key)
                if previous is not None and previous != device:
                    raise MatrixVerificationError("coverage_changed")
                observed[key] = device
                if not report.authorized:
                    pending.append(device)
            if pending:
                complete = False
                await session.driver.verify(pending[0], prompts)
            elif complete:
                return MatrixVerificationReport(room_id, reports)
            else:
                complete = True
