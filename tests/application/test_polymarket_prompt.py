from importlib.resources import files
from pathlib import Path
from typing import assert_never
from unittest.mock import patch

from relay_engine.domain.errors import ConfigurationError
from relay_engine.infrastructure.plugin_schemas import PolymarketTop10Options
from relay_engine.infrastructure.registry import Registry
from relay_engine.sources.polymarket_top10 import PolymarketTop10Source
from tests.application.polymarket_llm_runtime_fixture import (
    PolymarketLlmRuntimeFixture,
    UnusedLlmService,
)
from tests.application.polymarket_per_event_fixture import prepared_candidates
from tests.application.polymarket_summary_llm_fixture import (
    Service,
    observation,
    reply,
    reply_text,
)


class PolymarketPromptTests(PolymarketLlmRuntimeFixture):
    async def test_transports_resource_bytes_when_native_shortening_completes(self) -> None:
        # Given the shipped prompt and an eligible native observation.
        self.configure_summary()
        expected = files("relay_engine.infrastructure").joinpath(
            "prompts/polymarket_shortening.txt",
        ).read_bytes()
        for streaming in (False, True):
            service = Service()
            service.result = reply(reply_text())
            with (self.subTest(streaming=streaming),
                  patch.object(PolymarketTop10Source, "fetch_candidates",
                               return_value=prepared_candidates(observation()))):
                # When the native binder completes its acquired work.
                async with self.summary_scope(streaming, service=service) as session:
                    runner = session._sources[0]
                    assert runner._acquire is not None
                    work = await runner._acquire(None)
                    assert work.complete is not None
                    await work.complete()
                # Then the service receives the entire file without a prose-dependent assertion.
                (_, system, node), = service.calls
                assert system is not None
                self.assertEqual(system.encode("utf-8"), expected)
                self.assertEqual(node, "summary")

    async def test_caches_prompt_until_next_session_when_file_changes_between_polls(self) -> None:
        # Given two native sources and an editable UTF-8 resource, including boundary whitespace.
        self.configure_summary(count=2)
        resource = self.path.with_suffix(".txt")
        first = "  First editorial policy: \u754c\n\n"
        second = "Replacement editorial policy\n"
        read_text = Path.read_text
        reads: list[Path] = []

        def read(path: Path, encoding: str | None = None, errors: str | None = None) -> str:
            if path.name == "polymarket_shortening.txt":
                reads.append(path)
                return read_text(resource, encoding=encoding, errors=errors)
            return read_text(path, encoding=encoding, errors=errors)

        prepared = observation()
        for streaming in (False, True):
            service = Service()
            service.result = reply(reply_text())
            resource.write_text(first, encoding="utf-8")
            reads.clear()
            with (self.subTest(streaming=streaming), patch.object(Path, "read_text", read),
                  patch.object(PolymarketTop10Source, "fetch_candidates",
                               return_value=prepared_candidates(prepared))):
                # When startup and repeated polls span an edit, then a new session starts.
                async with self.summary_scope(streaming, service=service) as session:
                    self.assertEqual(len(reads), 1)
                    self.assertEqual(service.calls, [])
                    self.assertFalse(self.scheduler.started.is_set())
                    resource.write_text(second, encoding="utf-8")
                    for _ in range(2):
                        for runner in session._sources:
                            assert runner._acquire is not None
                            work = await runner._acquire(None)
                            assert work.complete is not None
                            await work.complete()
                    self.assertEqual(len(reads), 1)
                    self.assertEqual(len(service.calls), 1)
                async with self.summary_scope(streaming, service=service) as session:
                    runner = session._sources[0]
                    assert runner._acquire is not None
                    work = await runner._acquire(None)
                    assert work.complete is not None
                    await work.complete()
                # Then complete receives startup bytes, and only the next session reloads.
                self.assertEqual(len(reads), 2)
                self.assertEqual([
                    system.encode("utf-8") if system is not None else None
                    for _, system, _ in service.calls
                ], [first.encode("utf-8"), second.encode("utf-8")])

    async def test_rejects_resource_before_admission_when_loading_fails(self) -> None:
        # Given missing, unreadable, malformed UTF-8 and whitespace-only resource variants.
        self.configure_summary()
        read_text = Path.read_text
        failures = (
            FileNotFoundError("private-os-path"), PermissionError("private-os-path"),
            UnicodeDecodeError("utf-8", b"private-\xff", 8, 9, "private-decoder-error"),
            " \t\r\n",
        )
        def read(path: Path, encoding: str | None = None, errors: str | None = None) -> str:
            if path.name == "polymarket_shortening.txt":
                match failure:
                    case str():
                        return failure
                    case OSError() | UnicodeDecodeError():
                        raise failure
                    case unreachable:
                        assert_never(unreachable)
            return read_text(path, encoding=encoding, errors=errors)

        for failure in failures:
            for streaming in (False, True):
                for borrowed in (False, True):
                    with (self.subTest(failure=type(failure), streaming=streaming,
                                      borrowed=borrowed),
                          patch.object(Path, "read_text", read),
                          patch("relay_engine.application.llm.open_llm") as service_opener,
                          patch("relay_engine.application.polymarket_factory."
                                "PolymarketTop10Factory.create") as source_opener,
                          self.assertRaises(ConfigurationError) as raised):
                        # When either native session enters, even with a borrowed service.
                        async with self.summary_scope(
                            streaming, service=UnusedLlmService() if borrowed else None,
                            config_path=self.path.with_suffix(".yaml"),
                        ):
                            self.fail("invalid prompt reached caller")
                    # Then no service, source or SQLite is admitted, and errors expose no raw data.
                    self.assertEqual(raised.exception.path, "polymarket_prompt")
                    self.assertNotIn("private-", str(raised.exception))
                    self.assertIsNone(raised.exception.__cause__)
                    self.assertIsNone(raised.exception.__context__)
                    service_opener.assert_not_called()
                    source_opener.assert_not_called()
                    self.assertFalse(self.path.exists())

    async def test_checks_node_and_owner_path_when_prompt_is_unavailable(self) -> None:
        # Given a resource that cannot be read and a prior preflight error.
        for missing_node in (False, True):
            self.configure_summary()
            if missing_node:
                self.parsed.config.sources[0].options["llm_summary"] = {
                    "enabled": True, "node": "unknown",
                }
            for streaming in (False, True):
                with (self.subTest(missing_node=missing_node, streaming=streaming),
                      patch("relay_engine.application.polymarket_llm_runtime.load_polymarket_prompt",
                            side_effect=AssertionError("prompt read before prerequisites")),
                      self.assertRaises(ConfigurationError) as raised):
                    # When startup validates a missing node or required owner path.
                    async with self.summary_scope(streaming):
                        self.fail("invalid prerequisites reached caller")
                # Then the earlier error wins without prompt access or SQLite admission.
                self.assertEqual(raised.exception.path, "sources.0.options.llm_summary.node"
                                 if missing_node else "llm_config_path")
                self.assertFalse(self.path.exists())

    async def test_skips_resource_when_feature_source_or_native_composition_is_disabled(
        self,
    ) -> None:
        # Given every route that does not own native shortening.
        read_text = Path.read_text

        def read(path: Path, encoding: str | None = None, errors: str | None = None) -> str:
            if path.name == "polymarket_shortening.txt":
                raise AssertionError("disabled composition loaded a prompt")
            return read_text(path, encoding=encoding, errors=errors)

        baseline = self.parsed
        for mode in ("feature", "source", "registry"):
            self.parsed = baseline
            self.configure_summary(enabled=mode != "feature")
            registry = None
            if mode == "source":
                source = self.parsed.config.sources[0]
                self.parsed = type(self.parsed)(self.parsed.config.model_copy(update={
                    "sources": (source.model_copy(update={"enabled": False}),),
                }), self.parsed.snapshot)
            elif mode == "registry":
                registry = Registry()
                self.sources.options_schema = PolymarketTop10Options
                registry.register("sources", "polymarket_top10", self.sources)
            for streaming in (False, True):
                # When a public session enters with a resource that would fail if touched.
                with (self.subTest(mode=mode, streaming=streaming),
                      patch.object(Path, "read_text", read)):
                    async with self.summary_scope(streaming, registry=registry) as session:
                        # Then startup succeeds without reading the resource or inferring.
                        self.assertEqual(len(session._sources), int(mode != "source"))
