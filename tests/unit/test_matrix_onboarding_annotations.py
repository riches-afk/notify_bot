from unittest import TestCase

from relay_engine.infrastructure.matrix_onboarding_exchange import MatrixSasExchange
from relay_engine.infrastructure.matrix_onboarding_flow import MatrixVerificationFlow


class MatrixOnboardingAnnotationTests(TestCase):
    def test_defers_annotations_when_protocol_dependencies_are_typing_only(self) -> None:
        """Given typing-only dependencies; When reading metadata; Then defer unresolved names."""
        for constructor, parameter in (
            (MatrixVerificationFlow.__init__, "client"),
            (MatrixSasExchange.__init__, "driver"),
        ):
            with self.subTest(parameter=parameter):
                annotations = constructor.__annotations__

                self.assertIsInstance(annotations[parameter], str)
