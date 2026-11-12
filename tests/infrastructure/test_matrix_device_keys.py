import json
from base64 import b64encode
from copy import deepcopy
from dataclasses import FrozenInstanceError
from traceback import format_exception
from unittest import TestCase
from unittest.mock import patch

from pydantic import JsonValue
from vodozemac import Account

from relay_engine.domain.matrix_errors import MatrixSessionError
from relay_engine.infrastructure.matrix_devices import parse_device_keys
from tests.infrastructure.matrix_device_fixture import (
    ALGORITHMS,
    DEVICE,
    USER,
    SignedDevice,
    query_response,
)


class MatrixDeviceKeysTests(TestCase):
    def test_authenticates_when_device_is_genuinely_signed(self) -> None:
        """Given native keys; When authenticating raw JSON; Then return all four identities."""
        fixture = SignedDevice()
        result = parse_device_keys(query_response(fixture), (USER,))
        self.assertEqual([(item.user_id, item.device_id, item.ed25519, item.curve25519)
                          for item in result], [(USER, DEVICE, fixture.keys[f"ed25519:{DEVICE}"],
                                                fixture.keys[f"curve25519:{DEVICE}"])])

    def test_rejects_when_unknown_signed_extension_changes(self) -> None:
        """Given a signed extension; When its nested value changes; Then fail authentication."""
        fixture = SignedDevice()
        fixture.payload["org.example.signed"] = {"z": [True, None, 8], "a": "\u96ea"}
        with self.assertRaises(MatrixSessionError):
            parse_device_keys(query_response(fixture), (USER,))

    def test_rejects_when_signed_extension_is_added_or_removed(self) -> None:
        """Given genuine signed JSON; When signed fields appear/disappear; Then reject."""
        for remove in (True, False):
            fixture = SignedDevice()
            if remove:
                del fixture.payload["org.example.signed"]
            else:
                fixture.payload["org.example.other"] = "added"
            with self.subTest(remove=remove), self.assertRaises(MatrixSessionError):
                parse_device_keys(query_response(fixture), (USER,))

    def test_rejects_when_signature_authenticates_only_projected_fields(self) -> None:
        """Given a signature over known fields only; When an extension is injected; Then reject."""
        fixture = SignedDevice()
        del fixture.payload["org.example.signed"]
        fixture.resign()
        fixture.payload["org.example.signed"] = {"authenticated": False}
        with self.assertRaises(MatrixSessionError):
            parse_device_keys(query_response(fixture), (USER,))

    def test_accepts_when_unsigned_or_other_signatures_change(self) -> None:
        """Given self-signed keys; When unsigned metadata/other signers change; Then accept."""
        fixture = SignedDevice()
        fixture.payload["unsigned"] = {"device_display_name": "original"}
        fixture.resign()
        fixture.payload["unsigned"] = {"device_display_name": "changed"}
        signatures = fixture.payload["signatures"]
        assert isinstance(signatures, dict)
        signatures["@other:fixture.invalid"] = {"ed25519:OTHER": "untrusted"}
        result = parse_device_keys(query_response(fixture), (USER,))
        self.assertEqual([(item.user_id, item.device_id) for item in result], [(USER, DEVICE)])

    def test_preserves_when_same_device_id_belongs_to_different_users(self) -> None:
        """Given colliding IDs; When requested order differs from wire order; Then retain tuples."""
        alice = SignedDevice("@alice:fixture.invalid", "SAME")
        bob = SignedDevice("@bob:fixture.invalid", "SAME")
        bob_first = SignedDevice(bob.user_id, "AAA")
        result = parse_device_keys(query_response(alice, bob, bob_first),
                                   (bob.user_id, alice.user_id))
        self.assertEqual([(item.user_id, item.device_id) for item in result],
                         [(bob.user_id, "AAA"), (bob.user_id, "SAME"), (alice.user_id, "SAME")])

    def test_retains_fresh_keys_when_same_identity_is_queried_again(self) -> None:
        """Given replacement native keys; When authenticating a new body; Then expose new keys."""
        old = SignedDevice()
        fresh = SignedDevice()
        previous = parse_device_keys(query_response(old), (USER,))
        result = parse_device_keys(query_response(fresh), (USER,))
        self.assertNotEqual(result[0].ed25519, previous[0].ed25519)
        self.assertEqual(result[0].curve25519, fresh.keys[f"curve25519:{DEVICE}"])

    def test_preserves_input_when_verification_succeeds_or_fails(self) -> None:
        """Given caller-owned JSON; When verifying it; Then never mutate signed/unsigned data."""
        for valid in (True, False):
            fixture = SignedDevice()
            fixture.payload["unsigned"] = {}
            if not valid:
                fixture.resign(Account())
            response = query_response(fixture)
            before = deepcopy(response)
            with self.subTest(valid=valid):
                if valid:
                    parse_device_keys(response, (USER,))
                else:
                    with self.assertRaises(MatrixSessionError):
                        parse_device_keys(response, (USER,))
                self.assertEqual(response, before)

    def test_hides_identity_when_result_is_represented(self) -> None:
        """Given authenticated identity; When rendering it; Then expose no identifiers or keys."""
        fixture = SignedDevice()
        result = parse_device_keys(query_response(fixture), (USER,))
        for value in (USER, DEVICE, *fixture.keys.values()):
            self.assertNotIn(str(value), repr(result))
        for attribute in ("user_id", "device_id", "ed25519", "curve25519"):
            with self.assertRaises(FrozenInstanceError):
                setattr(result[0], attribute, "replacement")

    def test_rejects_when_signature_is_missing_misbound_or_malformed(self) -> None:
        """Given matching key strings; When self-signature is unusable; Then reject."""
        invalid: list[JsonValue] = [
            None, {}, [], {USER: {}}, {USER: {"ed25519:OTHER": "wrong"}},
            {"@other:fixture.invalid": {f"ed25519:{DEVICE}": "wrong"}},
        ]
        for value in (None, 7, "", "short", "*" * 86, "A" * 84, "A" * 86, "A" * 87):
            invalid.append({USER: {f"ed25519:{DEVICE}": value}})
        for index, signatures in enumerate(invalid):
            fixture = SignedDevice()
            fixture.payload["signatures"] = signatures
            with self.subTest(index=index), self.assertRaises(MatrixSessionError):
                parse_device_keys(query_response(fixture), (USER,))

    def test_rejects_when_signature_comes_from_another_account(self) -> None:
        """Given unchanged advertised keys; When another private key signs; Then reject."""
        fixture = SignedDevice()
        fixture.resign(Account())
        with self.assertRaises(MatrixSessionError):
            parse_device_keys(query_response(fixture), (USER,))

    def test_rejects_when_response_maps_are_missing_empty_or_inexact(self) -> None:
        """Given a raw query; When completeness/failure maps are unsafe; Then reject all results."""
        fixture = SignedDevice()
        raw = query_response(fixture)
        candidates: tuple[JsonValue, ...] = (
            None, [], "bad", {}, {"device_keys": {}}, {"failures": {}},
            raw | {"failures": None}, raw | {"failures": []},
            raw | {"failures": {"fixture.invalid": {"errcode": "M_UNKNOWN"}}},
            raw | {"device_keys": {}}, raw | {"device_keys": {USER: {}}},
            raw | {"device_keys": {USER: None}}, raw | {"device_keys": {USER: []}},
            raw | {"device_keys": {USER: {DEVICE: None}}},
            query_response(fixture, SignedDevice("@outsider:fixture.invalid")),
        )
        for index, response in enumerate(candidates):
            with self.subTest(index=index), self.assertRaises(MatrixSessionError):
                parse_device_keys(response, (USER,))

    def test_rejects_when_requested_user_is_omitted(self) -> None:
        """Given two requested users; When only one is returned; Then no partial success."""
        with self.assertRaises(MatrixSessionError):
            parse_device_keys(query_response(SignedDevice()), (USER, "@missing:fixture.invalid"))

    def test_rejects_when_outer_and_inner_identity_differ(self) -> None:
        """Given correctly signed mismatched IDs; When authenticating; Then reject the binding."""
        for field, value in (("user_id", "@other:fixture.invalid"), ("device_id", "OTHER"),
                             ("user_id", None), ("device_id", 7)):
            fixture = SignedDevice()
            fixture.payload[field] = value
            fixture.resign()
            with self.subTest(field=field, value=value), self.assertRaises(MatrixSessionError):
                parse_device_keys(query_response(fixture), (USER,))

    def test_rejects_when_algorithms_are_missing_or_malformed(self) -> None:
        """Given valid signatures; When either required algorithm is absent; Then reject."""
        invalid: tuple[JsonValue, ...] = (None, [], "bad", [ALGORITHMS[0]], [ALGORITHMS[1]],
                                        [*ALGORITHMS, 7])
        for algorithms in invalid:
            fixture = SignedDevice()
            fixture.payload["algorithms"] = algorithms
            fixture.resign()
            with self.subTest(algorithms=algorithms), self.assertRaises(MatrixSessionError):
                parse_device_keys(query_response(fixture), (USER,))

    def test_rejects_when_required_key_ids_are_missing(self) -> None:
        """Given signed keys for another ID; When authenticating this device; Then reject."""
        for algorithm in ("ed25519", "curve25519"):
            fixture = SignedDevice()
            fixture.keys[f"{algorithm}:OTHER"] = fixture.keys.pop(f"{algorithm}:{DEVICE}")
            fixture.resign()
            with self.subTest(algorithm=algorithm), self.assertRaises(MatrixSessionError):
                parse_device_keys(query_response(fixture), (USER,))

    def test_rejects_when_required_device_fields_are_omitted(self) -> None:
        """Given an incomplete device body; When authenticating; Then require every wire field."""
        for field in ("user_id", "device_id", "algorithms", "keys", "signatures"):
            fixture = SignedDevice()
            del fixture.payload[field]
            if field != "signatures":
                fixture.resign()
            with self.subTest(field=field), self.assertRaises(MatrixSessionError):
                parse_device_keys(query_response(fixture), (USER,))

    def test_rejects_when_key_encoding_or_edwards_point_is_invalid(self) -> None:
        """Given signed malformed keys; When native key parsing runs; Then reject safely."""
        invalid: tuple[JsonValue, ...] = (None, 7, "", "short", "*" * 43, "A" * 44,
                                        "A" * 42 + "Z", b64encode(bytes([2]) * 32).decode())
        for algorithm in ("ed25519", "curve25519"):
            for value in invalid:
                if algorithm == "curve25519" and value == invalid[-1]:
                    continue
                fixture = SignedDevice()
                fixture.keys[f"{algorithm}:{DEVICE}"] = value
                fixture.resign()
                with self.subTest(algorithm=algorithm, value=value), self.assertRaises(
                    MatrixSessionError,
                ):
                    parse_device_keys(query_response(fixture), (USER,))

    def test_rejects_when_signed_json_is_not_matrix_canonical_json(self) -> None:
        """Given signed noncanonical numbers; When authenticating; Then reject unsafe JSON."""
        for value in (1.5, float("nan"), float("inf"), 2**53, -(2**53)):
            fixture = SignedDevice()
            fixture.payload["org.example.number"] = value
            fixture.resign()
            with self.subTest(value=value), self.assertRaises(MatrixSessionError):
                parse_device_keys(query_response(fixture), (USER,))

    def test_redacts_when_expected_validation_or_crypto_errors_occur(self) -> None:
        """Given private wire data; When authentication fails; Then emit only safe typed errors."""
        fixture = SignedDevice()
        fixture.payload["org.example.private"] = "private-device-payload"
        with self.assertRaises(MatrixSessionError) as caught:
            parse_device_keys(query_response(fixture), (USER,))
        rendered = "".join(format_exception(caught.exception))
        self.assertEqual(caught.exception.category, "permanent")
        for value in ("private-device-payload", USER, DEVICE, *fixture.keys.values()):
            self.assertNotIn(str(value), rendered + repr(caught.exception))

    def test_propagates_when_crypto_dependency_has_an_unexpected_fault(self) -> None:
        """Given an unexpected canonicalizer fault; When parsing; Then preserve fault identity."""
        fixture = SignedDevice()
        failure = RuntimeError("synthetic-crypto-fault")
        with patch("relay_engine.infrastructure.matrix_device_crypto.Api.to_canonical_json",
                   side_effect=failure), self.assertRaises(RuntimeError) as caught:
            parse_device_keys(query_response(fixture), (USER,))
        self.assertIs(caught.exception, failure)

    def test_accepts_when_wire_field_order_changes(self) -> None:
        """Given reordered wire fields; When canonicalizing; Then signatures still verify."""
        fixture = SignedDevice()
        response: dict[str, JsonValue] = json.loads(
            json.dumps(query_response(fixture), sort_keys=True),
        )
        result = parse_device_keys(response, (USER,))
        self.assertEqual(result[0].ed25519, fixture.keys[f"ed25519:{DEVICE}"])
