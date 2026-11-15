from relay_engine.domain.matrix_onboarding_verification import (
    MatrixEmojiChallenge,
    MatrixSasDecision,
    MatrixVerificationDevice,
)
from relay_engine.infrastructure.matrix_onboarding_terminal import MatrixOnboardingTerminal


class MatrixOnboardingConsole(MatrixOnboardingTerminal):
    async def show_sender(self, user_id: str, device_id: str) -> None:
        self._write(
            f"Dedicated sender: {ascii(user_id)} device {ascii(device_id)}\n"
            "Freezing the full room's first signed device observation using local TOFU.\n"
            "TOFU is not remote identity proof. This is not ready yet.\n",
        )

    async def prepare_device(self, device: MatrixVerificationDevice) -> None:
        self._write(
            f"Peer: {ascii(device.user_id)} device {ascii(device.device_id)}\n"
            "Accept the dedicated sender's verification request on that exact device.\n"
            "Only to-device seven-emoji SAS is supported; QR is not supported.\n",
        )

    async def compare_emoji(self, challenge: MatrixEmojiChallenge) -> MatrixSasDecision | None:
        self._write(
            f"Compare with {ascii(challenge.device.user_id)} "
            f"device {ascii(challenge.device.device_id)}:\n"
            + "\n".join(f"{emoji}  {label}" for emoji, label in challenge.emoji) + "\n",
        )
        answer = await self.read_line("All seven match? [y/yes, n/no, cancel]: ")
        if answer.strip().casefold() in {"y", "yes"}:
            self._write("Confirmed locally; waiting for peer MAC, Done and fresh coverage.\n")
            return "confirm"
        if answer.strip().casefold() in {"n", "no"}:
            return "reject"
        return "cancel"

    def show_ready(self) -> None:
        self._write(
            "Ready: credentials durably saved after full-room TOFU and fresh exact validation.\n"
            "Onboarding sent no room message and did not start the engine.\n",
        )
