from unittest import IsolatedAsyncioTestCase

from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.infrastructure.matrix_api import Api
from relay_engine.infrastructure.matrix_onboarding_policy import MatrixOnboardingPolicy
from tests.infrastructure.matrix_transport_fixture import encrypted_content, encrypted_keyshare
from tests.manual.matrix_state import ROOM_ID


class MatrixOnboardingIsolationTests(IsolatedAsyncioTestCase):
    async def test_allows_engine_reads_when_onboarding_requires_device_coverage(self) -> None:
        """Given a room binding; When reading engine APIs; Then admit without send authority."""
        policy = MatrixOnboardingPolicy(ROOM_ID)
        requests = (
            Api.whoami(""), Api.joined_members("", ROOM_ID),
            Api.room_get_state_event("", ROOM_ID, "m.room.encryption"),
            ("GET", "/_matrix/client/v3/sync?timeout=0&full_state=true"),
        )

        for request in requests:
            with self.subTest(request=request):
                self.assertFalse(policy.check(*request, None))

    async def test_denies_room_send_when_inherited_engine_permit_is_armed(self) -> None:
        """Given an engine send permit; When onboarding sends ciphertext; Then deny locally."""
        policy = MatrixOnboardingPolicy(ROOM_ID)
        permit, content = encrypted_content(ROOM_ID)
        request = Api.room_send("", ROOM_ID, "m.room.encrypted", content, permit.transaction_id)

        with policy.attempt():
            policy.arm_room(permit)
            with self.assertRaises(MatrixSessionError):
                policy.check(*request)

    async def test_denies_group_sharing_when_inherited_engine_permit_is_armed(self) -> None:
        """Given an engine share permit; When onboarding shares group keys; Then deny locally."""
        policy = MatrixOnboardingPolicy(ROOM_ID)
        permit, content = encrypted_keyshare()
        request = Api.to_device("", "m.room.encrypted", content, "share")

        with policy.attempt():
            policy.arm_sharing(permit)
            with self.assertRaises(MatrixSessionError):
                policy.check(*request)

    async def test_allows_upload_when_account_durability_is_bound(self) -> None:
        """Given durable account saving; When onboarding uploads; Then require saving first."""
        async def save() -> None:
            raise AssertionError("Policy admission must not perform I/O")

        policy = MatrixOnboardingPolicy(ROOM_ID, save_account=save)

        self.assertTrue(policy.check("POST", "/_matrix/client/v3/keys/upload", "{}"))
