import json
from typing import Final
from unittest import TestCase

from pydantic import ValidationError

from relay_engine.infrastructure import matrix_onboarding_control as control
from tests.infrastructure.matrix_onboarding_control_fixture import CONTROL_CONTENTS

CONTROL_MODELS: Final[dict[str, type[control.MatrixVerificationContent]]] = {
    "m.key.verification.request": control.MatrixVerificationRequest,
    "m.key.verification.ready": control.MatrixVerificationReady,
    "m.key.verification.done": control.MatrixVerificationDone,
}


class MatrixVerificationContentTests(TestCase):
    def test_preserves_wire_content_when_parsed_from_python_or_json(self) -> None:
        """Given control bodies; When parsed through either boundary; Then preserve wire fields."""
        for event, schema in CONTROL_MODELS.items():
            content = CONTROL_CONTENTS[event]
            for model in (schema.model_validate(content),
                          schema.model_validate_json(json.dumps(content))):
                with self.subTest(event=event, model=type(model).__name__):
                    self.assertEqual(json.loads(model.model_dump_json()), content)

    def test_hides_fields_when_content_is_rendered(self) -> None:
        """Given complete control bodies; When rendering models; Then no wire values appear."""
        for event, schema in CONTROL_MODELS.items():
            model = schema.model_validate(CONTROL_CONTENTS[event])
            with self.subTest(event=event):
                self.assertEqual(repr(model), schema.__name__ + "()")
                self.assertEqual(str(model), "")

    def test_rejects_assignment_when_content_is_frozen(self) -> None:
        """Given parsed content; When assigning another transaction; Then reject mutation."""
        for event, schema in CONTROL_MODELS.items():
            model = schema.model_validate(CONTROL_CONTENTS[event])
            with self.subTest(event=event), self.assertRaises(ValidationError):
                model.transaction_id = "another-transaction"

    def test_hides_input_when_validation_fails(self) -> None:
        """Given private malformed input; When parsing controls; Then error text omits the input."""
        for event, schema in CONTROL_MODELS.items():
            content = CONTROL_CONTENTS[event] | {"transaction_id": ["private-invalid-identifier"]}
            with self.subTest(event=event):
                with self.assertRaises(ValidationError) as caught:
                    schema.model_validate(content)
                self.assertNotIn("private-invalid-identifier", str(caught.exception))
                self.assertNotIn("private-invalid-identifier", repr(caught.exception))

    def test_preserves_unknown_methods_when_negotiation_is_deferred(self) -> None:
        """Given future-only methods; When parsing Request/Ready; Then defer method intersection."""
        for schema in (control.MatrixVerificationRequest, control.MatrixVerificationReady):
            content = {"from_device": "NEW", "transaction_id": "flow",
                       "methods": ["org.example.future"], "timestamp": 1}
            body = {key: value for key, value in content.items() if key in schema.model_fields}
            with self.subTest(model=schema.__name__):
                self.assertEqual(schema.model_validate(body).methods, ["org.example.future"])

    def test_rejects_coerced_methods_when_python_container_is_not_a_list(self) -> None:
        """Given tuple methods; When parsing strict Request/Ready; Then reject list coercion."""
        for event in ("m.key.verification.request", "m.key.verification.ready"):
            content = CONTROL_CONTENTS[event] | {"methods": ("m.sas.v1",)}
            with self.subTest(event=event), self.assertRaises(ValidationError):
                CONTROL_MODELS[event].model_validate(content)
