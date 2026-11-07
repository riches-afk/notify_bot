from inspect import signature
from unittest import TestCase

from relay_engine.clients.apprise_api import Apprise, AppriseAsset, NotifyBase
from relay_engine.clients.apprise_preparation import prepare_notifier
from relay_engine.domain.client_options import AppriseOptions
from relay_engine.infrastructure.sdk_logging import SdkLoggingGuard


class ApprisePublicApiTests(TestCase):
    def test_matches_narrow_boundary_when_sdk_public_signatures_are_inspected(self) -> None:
        """Given public APIs; When inspected; Then keep required named parameters."""
        expected = (
            (Apprise.instantiate, {"url", "asset", "suppress_exceptions"}),
            (Apprise.add, {"services"}),
            (AppriseAsset.__init__, {"storage_mode", "service_timeout",
                                    "result_log_memory_size", "result_log_disk_size"}),
        )

        for method, required in expected:
            with self.subTest(method=method.__name__):
                self.assertTrue(required.issubset(signature(method).parameters))

    def test_constructs_one_target_when_url_contains_nested_uri_path(self) -> None:
        """Given nested URI path data; When constructing; Then keep one notifier and policy."""
        with SdkLoggingGuard():
            notifier = prepare_notifier(
                "json://127.0.0.1/path/https://example.invalid/data?retry=4", AppriseOptions(),
            )

        self.assertIsInstance(notifier, NotifyBase)
        self.assertEqual(len(notifier), 1)
        self.assertEqual((notifier.retry, notifier.request_timeout), (0, (15.0, 15.0)))
