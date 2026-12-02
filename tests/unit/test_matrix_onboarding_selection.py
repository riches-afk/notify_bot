import subprocess
import sys
from dataclasses import FrozenInstanceError
from pathlib import Path
from unittest.mock import patch

from pydantic import ValidationError

from relay_engine.application.matrix_onboarding_selection import select_matrix_onboarding_target
from relay_engine.domain.errors import ConfigurationError
from relay_engine.domain.models import JsonValue
from relay_engine.infrastructure.config_schema import (
    MatrixConfig,
    NetworkConfig,
    ProxyConfig,
    TargetConfig,
)
from relay_engine.infrastructure.matrix_onboarding_config import (
    bind_matrix_onboarding_target,
    matrix_onboarding_target_ids,
    read_matrix_onboarding_config,
)
from tests.unit.matrix_onboarding_selection_fixture import (
    COLD_SELECTION,
    MatrixOnboardingSelectionFixture,
)


class MatrixOnboardingSelectionTests(MatrixOnboardingSelectionFixture):
    def test_selects_unique_target_when_no_target_id_is_supplied(self) -> None:
        """Given one Matrix target; When selecting automatically; Then derive its client."""
        self.write_config()

        selected = select_matrix_onboarding_target(self.path)

        self.assertEqual((selected.client_id, selected.target_id, selected.room_env),
                          ("18446744073709551615", "room", "ROOM_ENV"))
        self.assertEqual(selected.options.access_token_env, "SELECTED_MATRIX_TOKEN")

    def test_derives_client_when_explicit_target_belongs_to_second_matrix_client(self) -> None:
        """Given two Matrix clients; When selecting the second target; Then bind its own client."""
        self.add_second_target()
        self.write_config()

        selected = select_matrix_onboarding_target(self.path, "second_room")

        self.assertEqual((selected.client_id, selected.target_id, selected.room_env),
                          ("0", "second_room", "SECOND_ROOM"))
        self.assertEqual(selected.options.access_token_env, "SECOND_TOKEN")
        self.assertEqual(selected.options.crypto_store_path, str(self.root / "managed/crypto/0"))

    def test_prompts_for_target_when_multiple_matrix_targets_are_available(self) -> None:
        """Given two candidates; When the callback chooses one; Then bind that exact target."""
        self.add_second_target()
        self.config = self.config.model_copy(update={"targets": (
            *self.config.targets[:2],
            self.config.targets[2].model_copy(update={"client_id": "18446744073709551615"}),
        )})
        self.write_config()
        choices: list[tuple[str, ...]] = []

        def choose(target_ids: tuple[str, ...]) -> str:
            choices.append(target_ids)
            return "second_room"

        selected = select_matrix_onboarding_target(self.path, choose_target=choose)

        self.assertEqual(choices, [("room", "second_room")])
        self.assertEqual((selected.client_id, selected.target_id),
                         ("18446744073709551615", "second_room"))

    def test_skips_callback_when_target_is_explicit_or_unique(self) -> None:
        """Given an unambiguous selection; When a callback is supplied; Then never prompt."""
        self.write_config()

        def choose(target_ids: tuple[str, ...]) -> str:
            self.fail("unexpected target callback")

        for target_id in (None, "room"):
            with self.subTest(target_id=target_id):
                selected = select_matrix_onboarding_target(
                    self.path, target_id, choose_target=choose,
                )
                self.assertEqual(selected.target_id, "room")

    def test_requires_callback_when_multiple_targets_are_ambiguous(self) -> None:
        """Given multiple candidates without input; When selecting; Then fail without guessing."""
        self.add_second_target()
        self.write_config()

        with self.assertRaises(ConfigurationError) as raised:
            select_matrix_onboarding_target(self.path)

        self.assertEqual(raised.exception.path, "target_id")

    def test_rejects_choice_when_callback_returns_a_noncandidate(self) -> None:
        """Given multiple candidates; When callback input is invalid; Then refuse the binding."""
        self.add_second_target()
        self.write_config()
        for target_id in ("unknown-private-value", "other_room", "", "matrix"):
            def choose(choices: tuple[str, ...], selected: str = target_id) -> str:
                return selected

            with self.subTest(target_id=target_id):
                with self.assertRaises(ConfigurationError) as raised:
                    select_matrix_onboarding_target(self.path, choose_target=choose)
                self.assertEqual(raised.exception.path, "target_id")
                self.assertNotIn("unknown-private-value", str(raised.exception))

    def test_rejects_selection_when_no_matrix_target_exists(self) -> None:
        """Given no targets; When selecting automatically; Then report a safe target failure."""
        self.config = self.config.model_copy(update={"targets": ()})
        self.write_config()

        with self.assertRaises(ConfigurationError) as raised:
            select_matrix_onboarding_target(self.path)

        self.assertEqual(raised.exception.path, "target_id")

    def test_rejects_explicit_target_when_unknown_nonmatrix_disabled_or_dangling(self) -> None:
        """Given an ineligible target binding; When explicitly selected; Then never substitute."""
        original = self.config
        for target_id, client_id in (("unknown", "18446744073709551615"), ("other_room", "other"),
                                     ("room", "1"), ("room", "missing")):
            clients = (*original.clients, original.clients[1].model_copy(update={
                "id": "1", "enabled": False,
            }))
            target = original.targets[1].model_copy(update={"client_id": client_id})
            self.config = original.model_copy(update={"clients": clients,
                                                       "targets": (original.targets[0], target)})
            self.write_config()
            with self.subTest(target_id=target_id, client_id=client_id):
                with self.assertRaises(ConfigurationError) as raised:
                    select_matrix_onboarding_target(self.path, target_id)
                self.assertEqual(raised.exception.path, "target_id")

    def test_enumerates_candidates_when_other_bindings_are_ineligible(self) -> None:
        """Given ineligible bindings; When enumerating; Then return no candidate IDs."""
        self.config = self.config.model_copy(update={
            "clients": tuple(client.model_copy(update={"enabled": False})
                             for client in self.config.clients),
            "targets": (*self.config.targets, TargetConfig(
                id="dangling", client_id="missing", destination={"url_env": "MISSING_ROOM"},
            )),
        })
        self.write_config()

        candidates = matrix_onboarding_target_ids(read_matrix_onboarding_config(self.path))

        self.assertEqual(candidates, ())

    def test_rejects_duplicate_clients_when_selected_or_unrelated_ids_repeat(self) -> None:
        """Given ambiguous client IDs; When loading candidates; Then reject the ambiguity."""
        original = self.config
        for client in original.clients:
            self.config = original.model_copy(update={"clients": (*original.clients, client)})
            self.write_config()
            with self.subTest(client=client.id):
                with self.assertRaises(ConfigurationError) as raised:
                    select_matrix_onboarding_target(self.path, "room")
                self.assertEqual(raised.exception.path, "clients")

    def test_rejects_duplicate_targets_when_selected_or_unrelated_ids_repeat(self) -> None:
        """Given ambiguous target IDs; When loading candidates; Then reject before choosing."""
        original = self.config
        for target in original.targets:
            self.config = original.model_copy(update={"targets": (*original.targets, target)})
            self.write_config()
            with self.subTest(target=target.id):
                with self.assertRaises(ConfigurationError) as raised:
                    select_matrix_onboarding_target(self.path, "room")
                self.assertEqual(raised.exception.path, "targets")

    def test_rejects_options_when_selected_matrix_client_has_invalid_values(self) -> None:
        """Given invalid Matrix options; When binding a target; Then sanitize errors."""
        original = self.config
        cases: tuple[dict[str, JsonValue], ...] = (
            {"access_token": "private-value"}, {"access_token_env": "private-value"},
            {"crypto_store_path": str(self.root / "manual")},
            {"crypto_store_path": "https://private-value.invalid"}, {"timeout_seconds": "30"},
            {"timeout_seconds": 0}, {"max_concurrency": True}, {"max_concurrency": 2},
        )
        for options in cases:
            client = original.clients[1].model_copy(update={"options": options})
            self.config = original.model_copy(update={"clients": (original.clients[0], client)})
            with self.subTest(options=options):
                with self.assertRaises(ConfigurationError) as raised:
                    bind_matrix_onboarding_target(self.config, "room")
                self.assertEqual(raised.exception.path, "matrix")
                self.assertNotIn("private-value", str(raised.exception))

    def test_preserves_unselected_options_when_another_matrix_client_is_invalid(self) -> None:
        """Given invalid unselected options; When choosing a valid target; Then bind it."""
        self.add_second_target()
        clients = (*self.config.clients[:2], self.config.clients[2].model_copy(update={
            "options": {"access_token": "private-value"},
        }))
        self.config = self.config.model_copy(update={"clients": clients})
        self.write_config()

        selected = select_matrix_onboarding_target(self.path, "room")

        self.assertEqual(selected.client_id, "18446744073709551615")
        self.assertEqual(selected.config.clients[2].options, {"access_token": "private-value"})

    def test_preserves_config_and_proxy_when_binding_selected_target(self) -> None:
        """Given custom plugins and a proxy; When selecting; Then retain the typed config."""
        proxy = ProxyConfig(enabled=True, url="socks5://proxy.invalid:1080",
                            username_env="PROXY_USER", password_env="PROXY_PASSWORD")
        self.config = self.config.model_copy(update={"network": NetworkConfig(proxy=proxy)})
        self.write_config()

        selected = select_matrix_onboarding_target(self.path)

        self.assertEqual(selected.config, self.config)
        self.assertEqual(selected.proxy, proxy)
        self.assertEqual(selected.options.crypto_store_path,
                         str(self.root / "managed/crypto/18446744073709551615"))

    def test_derives_path_when_fresh_draft_exists_only_in_memory(self) -> None:
        # Given
        self.config = self.config.model_copy(update={
            "matrix": MatrixConfig(base_path="./managed/../managed"),
        })

        # When
        with (patch("os.getcwd", return_value=str(self.root)),
              patch.object(Path, "stat", side_effect=AssertionError("filesystem inspection")),
              patch.object(Path, "open", side_effect=AssertionError("credential read"))):
            selected = bind_matrix_onboarding_target(self.config, "room")

        # Then
        self.assertEqual(selected.options.crypto_store_path,
                         str(self.root / "managed/crypto/18446744073709551615"))
        self.assertIs(selected.config, self.config)

    def test_rejects_client_id_when_draft_contains_noncanonical_matrix_identity(self) -> None:
        # Given
        for client_id in ("01", "matrix", "18446744073709551616"):
            config = self.config.model_copy(update={
                "clients": (self.config.clients[1].model_copy(update={"id": client_id}),),
                "targets": (self.config.targets[1].model_copy(update={"client_id": client_id}),),
            })

            # When / Then
            with self.subTest(client_id=client_id), self.assertRaises(ConfigurationError):
                bind_matrix_onboarding_target(config, "room")

    def test_refuses_mismatched_binding_when_target_points_to_another_client(self) -> None:
        """Given a target pointing to a non-Matrix client; When binding; Then reject it."""
        self.config = self.config.model_copy(update={"targets": (
            self.config.targets[1].model_copy(update={"client_id": "other"}),
        )})
        self.write_config()
        config = read_matrix_onboarding_config(self.path)

        with self.assertRaises(ConfigurationError) as raised:
            bind_matrix_onboarding_target(config, "room")

        self.assertEqual(raised.exception.path, "target_id")

    def test_freezes_binding_when_selection_succeeds(self) -> None:
        """Given a selected binding; When mutation is attempted; Then reject the mutation."""
        self.write_config()
        selected = select_matrix_onboarding_target(self.path)
        client_field = "client_id"
        token_field = "access_token_env"

        with self.assertRaises(FrozenInstanceError):
            setattr(selected, client_field, "other")
        with self.assertRaises(ValidationError):
            setattr(selected.options, token_field, "OTHER_TOKEN")

    def test_keeps_reader_cold_when_secrets_sdks_plugins_storage_and_network_are_unavailable(
        self,
    ) -> None:
        """Given blocked external effects; When importing/selecting in a cold process; Then bind."""
        self.write_config()

        result = subprocess.run(
            [sys.executable, "-c", COLD_SELECTION, str(self.path)],
            env={"PYTHONPATH": str(Path(__file__).resolve().parents[2] / "src"),
                 "PYTHONDONTWRITEBYTECODE": "1",
                 "PYDANTIC_DISABLE_PLUGINS": "__all__"},
            capture_output=True, text=True, check=False, timeout=15,
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "18446744073709551615 room ROOM_ENV")
        self.assertEqual(tuple(self.root.iterdir()), (self.path,))
