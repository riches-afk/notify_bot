import json

from pydantic import ValidationError

from relay_engine.domain.matrix import MatrixConnection
from relay_engine.domain.matrix_onboarding import MatrixOnboardingError, MatrixReady
from relay_engine.infrastructure.matrix_onboarding_files import (
    open_matrix_onboarding,
    read_matrix_credentials,
    read_matrix_onboarding_state,
)
from tests.infrastructure.matrix_onboarding_fixture import PHASES, STATE, MatrixOnboardingFixture


class MatrixOnboardingStateTests(MatrixOnboardingFixture):
    def test_restores_each_phase_when_onboarding_is_interrupted(self) -> None:
        """Given durable progress; When reopening each phase; Then retain the exact identity."""
        for phase in PHASES:
            with open_matrix_onboarding(self.path, self.crypto) as store:
                store.write(self.state(phase))
            with self.subTest(phase=phase), open_matrix_onboarding(self.path, self.crypto) as store:
                self.assertEqual(store.read(), self.state(phase))

    def test_returns_connection_when_ready_credentials_are_read(self) -> None:
        """Given completed onboarding; When run reads it; Then expose the validated connection."""
        self.persist("ready")

        ready = read_matrix_credentials(self.path)

        self.assertIsInstance(ready, MatrixReady)
        self.assertEqual(ready.connection(), MatrixConnection(
            "https://matrix.example.org", "@bot:example.org", "ENGINE",
            "private-access-token", "private-pickle-key-" * 3,
        ))
        self.assertEqual(ready.room_id, "!room:example.org")

    def test_refuses_credentials_when_state_is_not_ready(self) -> None:
        """Given login/provision/verification progress; When run reads; Then fail closed."""
        for phase in PHASES[:-1]:
            with open_matrix_onboarding(self.path, self.crypto) as store:
                store.write(self.state(phase))
            with self.subTest(phase=phase), self.assertRaises(MatrixOnboardingError):
                read_matrix_credentials(self.path)

    def test_creates_nothing_when_existing_only_read_is_missing(self) -> None:
        """Given no credential directory; When reading for run; Then do not create it."""
        before = tuple(self.root.iterdir())

        with self.assertRaises(MatrixOnboardingError):
            read_matrix_onboarding_state(self.path)

        self.assertEqual(tuple(self.root.iterdir()), before)

    def test_rejects_partial_or_unsupported_state_when_reading_or_writing(self) -> None:
        """Given invalid persisted JSON; When opening/writing; Then never replace its bytes."""
        invalid = (
            b'{"schema_version":1', b'{}', b'[]', b'null', b'\xff',
            self.payload("ready", schema_version=99), self.payload("ready", schema_version=True),
            self.payload("ready", phase="unknown"), self.payload("ready", access_token=None),
            self.payload("ready", room_id=None),
            self.payload("ready", room_id="#alias:example.org"),
            self.payload("ready", pickle_key="short"),
            self.payload("ready", homeserver="http://matrix.example.org"),
            self.payload("ready", user_id="bot"), self.payload("ready", device_id=" "),
            self.payload("login_pending", device_id="ENGINE"),
            self.payload("login_pending", access_token="private-access-token"),
            self.payload("authenticated", access_token=""),
            self.payload("provisioning", device_id=None), self.payload("verifying", room_id=None),
            self.payload("ready", password="never-persist"),
            self.payload("ready", ed25519="never-persist"),
            self.payload("ready", pins=[]),
        )
        for raw in invalid:
            self.raw_file(raw)
            with self.subTest(raw_length=len(raw)):
                with self.assertRaises(MatrixOnboardingError):
                    read_matrix_onboarding_state(self.path)
                with (
                    self.assertRaises(MatrixOnboardingError),
                    open_matrix_onboarding(self.path, self.crypto) as store,
                ):
                    store.write(self.state())
                self.assertEqual(self.path.read_bytes(), raw)

    def test_rejects_missing_field_when_json_was_incompletely_persisted(self) -> None:
        """Given a syntactically complete but partial document; When reading; Then reject it."""
        for field in ("schema_version", "phase", "pickle_key", "device_id", "access_token",
                      "room_id", "client_id", "target_id", "homeserver", "user_id",
                      "crypto_store_path"):
            values = json.loads(self.payload())
            del values[field]
            self.raw_file(json.dumps(values).encode())

            with self.subTest(field=field), self.assertRaises(MatrixOnboardingError):
                read_matrix_onboarding_state(self.path)

    def test_rejects_binding_changes_when_identity_was_retained(self) -> None:
        """Given retained credentials; When any immutable binding changes; Then keep old state."""
        self.persist("authenticated")
        changes = {
            "client_id": "other-client", "target_id": "other-target",
            "homeserver": "https://other.example.org", "user_id": "@other:example.org",
            "device_id": "OTHER", "access_token": "other-token",
            "pickle_key": "other-pickle-key-" * 3, "crypto_store_path": str(self.root / "other"),
        }
        with open_matrix_onboarding(self.path, self.crypto) as store:
            for field, value in changes.items():
                with self.subTest(field=field), self.assertRaises(MatrixOnboardingError):
                    store.write(self.state("provisioning", **{field: value}))
        self.assertEqual(read_matrix_onboarding_state(self.path), self.state("authenticated"))

    def test_rejects_phase_skips_and_relogin_when_recovery_is_uncertain(self) -> None:
        """Given pending login; When repeating login or skipping phases; Then require recovery."""
        self.persist("login_pending")
        with open_matrix_onboarding(self.path, self.crypto) as store:
            for phase in ("login_pending", "provisioning", "verifying", "ready"):
                with self.subTest(phase=phase), self.assertRaises(MatrixOnboardingError):
                    store.write(self.state(phase))

    def test_rejects_ready_import_when_initial_login_was_never_recorded(self) -> None:
        """Given an empty store; When publishing ready directly; Then refuse a phase bypass."""
        with (
            open_matrix_onboarding(self.path, self.crypto) as store,
            self.assertRaises(MatrixOnboardingError),
        ):
            store.write(self.state("ready"))

        self.assertFalse(self.path.exists())

    def test_allows_revalidation_when_ready_identity_is_unchanged(self) -> None:
        """Given ready state; When explicitly revalidating; Then ready is withdrawn durably."""
        self.persist("ready")
        with open_matrix_onboarding(self.path, self.crypto) as store:
            store.write(self.state("verifying"))

        with self.assertRaises(MatrixOnboardingError):
            read_matrix_credentials(self.path)

    def test_rejects_room_change_when_revalidating_ready(self) -> None:
        """Given a bound ready room; When changing rooms; Then never silently rebind."""
        self.persist("ready")
        with (
            open_matrix_onboarding(self.path, self.crypto) as store,
            self.assertRaises(MatrixOnboardingError),
        ):
            store.write(self.state("verifying", room_id="!other:example.org"))

    def test_redacts_secrets_when_state_or_errors_are_rendered(self) -> None:
        """Given private fields and invalid input; When rendered; Then reveal no credentials."""
        self.raw_file(self.payload("ready", access_token=["sensitive-invalid-token"]))
        with self.assertRaises(MatrixOnboardingError) as raised:
            read_matrix_onboarding_state(self.path)
        with self.assertRaises(ValidationError) as validation:
            MatrixReady.model_validate_json(
                self.payload("ready", access_token=["sensitive-invalid-token"]),
            )

        report = repr(self.state("ready")) + str(raised.exception) + repr(raised.exception)
        report += str(validation.exception) + repr(validation.exception)

        for secret in ("private-access-token", "private-pickle-key-", "sensitive-invalid-token",
                       "https://matrix.example.org", "@bot:example.org", str(self.root)):
            self.assertNotIn(secret, report)

    def test_rejects_duplicate_fields_when_corrupt_json_contains_conflicting_identity(self) -> None:
        """Given conflicting duplicate identity fields; When reading; Then never select one."""
        raw = self.payload("ready")[:-1] + b', "device_id": "OTHER"}'
        self.raw_file(raw)

        with self.assertRaises(MatrixOnboardingError):
            read_matrix_onboarding_state(self.path)

    def test_preserves_caller_error_when_owned_body_raises_value_error(self) -> None:
        """Given owned files; When application logic fails; Then preserve its exception identity."""
        expected = ValueError("application failure")

        with (
            self.assertRaises(ValueError) as raised,
            open_matrix_onboarding(self.path, self.crypto),
        ):
            raise expected

        self.assertIs(raised.exception, expected)

    def test_rejects_pending_key_when_pickle_secret_is_blank(self) -> None:
        """Given login has not started; When its key is blank; Then reject before persistence."""
        with self.assertRaises(ValidationError):
            STATE.validate_json(self.payload(pickle_key=" " * 32))

    def test_rejects_rewinds_when_each_phase_is_already_retained(self) -> None:
        """Given each retained phase; When a forbidden phase follows; Then preserve progress."""
        allowed = {
            "login_pending": "authenticated", "authenticated": "provisioning",
            "provisioning": "verifying", "verifying": "ready", "ready": "verifying",
        }
        with open_matrix_onboarding(self.path, self.crypto) as store:
            for phase in PHASES:
                store.write(self.state(phase))
                for proposed in PHASES:
                    if proposed != allowed[phase]:
                        with (
                            self.subTest(phase=phase, proposed=proposed),
                            self.assertRaises(MatrixOnboardingError),
                        ):
                            store.write(self.state(proposed))

    def test_rejects_operations_when_context_has_released_ownership(self) -> None:
        """Given a closed ownership context; When a retained handle writes; Then refuse it."""
        with open_matrix_onboarding(self.path, self.crypto) as store:
            store.write(self.state())

        with self.assertRaises(MatrixOnboardingError):
            store.write(self.state("authenticated"))
