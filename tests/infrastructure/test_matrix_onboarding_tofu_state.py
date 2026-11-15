from relay_engine.domain.matrix_onboarding import MatrixOnboardingError
from relay_engine.infrastructure.matrix_onboarding_files import (
    open_matrix_onboarding,
    read_matrix_onboarding_state,
)
from tests.infrastructure.matrix_onboarding_fixture import PHASES, MatrixOnboardingFixture


class MatrixOnboardingTofuStateTests(MatrixOnboardingFixture):
    def test_roundtrips_v2_when_every_checkpoint_is_retained(self) -> None:
        """Given v2 intent; When advancing phases; Then preserve the version and identity."""
        with open_matrix_onboarding(self.path, self.crypto) as files:
            for phase in PHASES:
                state = self.state(phase, schema_version=2)
                files.write(state)
                self.assertEqual(read_matrix_onboarding_state(self.path), state)

    def test_converts_only_explicitly_when_legacy_identity_is_retained(self) -> None:
        """Given a legacy ready identity; When explicitly converting; Then withdraw readiness."""
        self.persist("ready")
        before = read_matrix_onboarding_state(self.path)

        with open_matrix_onboarding(self.path, self.crypto) as files:
            converted = files.migrate_to_tofu()

        self.assertEqual((converted.schema_version, converted.phase), (2, "provisioning"))
        self.assertEqual(converted.model_dump(exclude={"schema_version", "phase"}),
                         before.model_dump(exclude={"schema_version", "phase"}))

    def test_refuses_implicit_conversion_when_ordinary_phase_advances(self) -> None:
        """Given legacy authentication; When a normal write changes version; Then reject it."""
        self.persist("authenticated")
        with (open_matrix_onboarding(self.path, self.crypto) as files,
              self.assertRaises(MatrixOnboardingError)):
            files.write(self.state("provisioning", schema_version=2))

    def test_refuses_conversion_when_login_outcome_is_uncertain(self) -> None:
        """Given legacy pending login; When converting; Then never authorize a second login."""
        self.persist("login_pending")
        with (open_matrix_onboarding(self.path, self.crypto) as files,
              self.assertRaises(MatrixOnboardingError)):
            files.migrate_to_tofu()

    def test_refuses_reset_when_v2_is_already_verifying(self) -> None:
        """Given committed v2 intent; When conversion is repeated; Then never rewind it."""
        with open_matrix_onboarding(self.path, self.crypto) as files:
            for phase in PHASES[:-1]:
                files.write(self.state(phase, schema_version=2))
            with self.assertRaises(MatrixOnboardingError):
                files.migrate_to_tofu()

    def test_binds_room_once_when_resumed_provisioning_has_no_retained_room(self) -> None:
        """Given unbound v2 provisioning; When filling its room; Then forbid any further rewind."""
        with open_matrix_onboarding(self.path, self.crypto) as files:
            for phase in PHASES[:3]:
                files.write(self.state(phase, schema_version=2))
            selected = self.state("provisioning", schema_version=2, room_id="!room:example.org")

            files.write(selected)

            self.assertEqual(files.read(), selected)
            for room in ("!room:example.org", "!other:example.org", None):
                with self.subTest(room=room), self.assertRaises(MatrixOnboardingError):
                    files.write(self.state("provisioning", schema_version=2, room_id=room))
