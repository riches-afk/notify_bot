from dataclasses import replace
from hashlib import sha256

from relay_engine.application.delivery_binding import DeliveryBindings
from relay_engine.contracts.plugins import ClientPluginCapabilities, ProcessorPluginCapabilities
from relay_engine.domain.errors import ConfigurationError, SendError
from relay_engine.domain.inbox import RoutingSnapshot
from relay_engine.domain.models import ClientCapabilities, ContentKind, JsonContent
from relay_engine.infrastructure.config_schema import ProcessorConfig, RouteCondition
from relay_engine.infrastructure.registry import builtin_registry
from tests.application.delivery_binding_fixture import (
    BindingClient,
    DeliveryBindingFixture,
    DescriptorRegistry,
    RecordingProcessorFactory,
    binding_registry,
)
from tests.application.routing_fixture import historic_payload, snapshot_from


class DeliveryBindingTests(DeliveryBindingFixture):
    async def test_returns_persisted_client_when_current_rules_are_unusable(self) -> None:
        # Given current sources need unavailable auth and current processors are uninstalled.
        source = self.config.sources[0].model_copy(update={
            "plugin": "tripwire", "options": {"headers": {"Authorization": "${ENV:ABSENT}"}},
        })
        route = self.config.routes[0].model_copy(update={
            "processors": (ProcessorConfig(plugin="uninstalled"),),
        })
        config = self.config.model_copy(update={"sources": (source,), "routes": (route,)})
        bindings = DeliveryBindings(config, self.clients, binding_registry(processors=False))
        # When validating final persisted content, without historical processor availability.
        selected = await bindings.validate_candidate(self.candidate, self.snapshot)
        # Then no Source, Client factory, processor or send path ran.
        self.assertIs(selected, self.client)
        self.assertEqual(self.client.destinations, [self.candidate.request.destination])

    async def test_rejects_redirect_when_current_target_identity_changes(self) -> None:
        # Given either a destination change or a remap to another existing Client.
        for target in (
            self.config.targets[0].model_copy(update={"destination": {"url_env": "OTHER"}}),
            self.config.targets[0].model_copy(update={"client_id": "other"}),
        ):
            with self.subTest(target=target.id, client=target.client_id):
                other = self.config.clients[0].model_copy(update={"id": "other"})
                config = self.config.model_copy(update={
                    "targets": (target,), "clients": (*self.config.clients, other),
                })
                bindings = DeliveryBindings(config, {**self.clients, "other": BindingClient()},
                                            self.registry)
                # When historical work is checked against a changed meaning.
                with self.assertRaises(SendError) as failure:
                    await bindings.validate_candidate(self.candidate, self.snapshot)
                # Then reject rather than redirect, before destination hooks.
                self.assertEqual(failure.exception.code, "client_incompatible")
                self.assertEqual(self.client.destinations, [])

    async def test_rejects_history_when_persisted_linkage_is_forged(self) -> None:
        # Given mismatched hash, client, route, target or stored destination.
        candidates = [replace(self.candidate, config_hash="0" * 64),
                      replace(self.candidate, client_id="other")]
        candidates.extend(replace(self.candidate, request=self.candidate.request.model_copy(
            update=update,
        )) for update in (
            {"route_id": "missing"}, {"target_id": "missing"},
            {"destination": {"url_env": "OTHER"}},
        ))
        for candidate in candidates:
            with self.subTest(candidate=candidate.client_id, route=candidate.request.route_id):
                # When validating persisted linkage.
                with self.assertRaises(SendError) as failure:
                    bindings = DeliveryBindings(self.config, self.clients, self.registry)
                    await bindings.validate_candidate(candidate, self.snapshot)
                # Then corrupt history is never substituted with current routing.
                self.assertEqual(failure.exception.code, "snapshot_incompatible")
                self.assertEqual(self.client.destinations, [])

    async def test_rejects_history_when_route_is_disabled_or_target_is_not_selected(self) -> None:
        # Given validly hashed historic graphs that don't authorize this delivery.
        payload = historic_payload()
        other = payload.targets[0].model_copy(update={"id": "other"})
        payload = payload.model_copy(update={"targets": (*payload.targets, other)})
        for route in (
            payload.routes[0].model_copy(update={"enabled": False}),
            payload.routes[0].model_copy(update={"target_ids": ("other",)}),
        ):
            snapshot = snapshot_from(payload.model_copy(update={"routes": (route,)}))
            candidate = replace(self.candidate, config_hash=snapshot.config_hash)
            # When checking the persisted route identity.
            with self.assertRaises(SendError) as failure:
                bindings = DeliveryBindings(self.config, self.clients, self.registry)
                await bindings.validate_candidate(candidate, snapshot)
            # Then disabled or absent historical authorization is rejected.
            self.assertEqual(failure.exception.code, "snapshot_incompatible")

    async def test_rejects_kind_when_metadata_or_runtime_client_cannot_accept_it(self) -> None:
        # Given a final JSON delivery unsupported by either metadata or the actual Client.
        candidate = replace(self.candidate, request=self.candidate.request.model_copy(update={
            "content": JsonContent(value={"final": True}),
        }))
        descriptor = self.registry.get("clients", "apprise")
        kinds: tuple[tuple[frozenset[ContentKind], frozenset[ContentKind]], ...] = (
            (frozenset({"text"}), frozenset({"text", "json"})),
            (frozenset({"text", "json"}), frozenset({"text"})),
        )
        for metadata, actual in kinds:
            registry = DescriptorRegistry(self.registry, replace(
                descriptor, capabilities=ClientPluginCapabilities(metadata),
            ))
            self.client.capabilities = ClientCapabilities(content_kinds=actual)
            # When preflighting actual persisted content rather than a source-kind guess.
            with self.assertRaises(SendError) as failure:
                bindings = DeliveryBindings(self.config, self.clients, registry)
                await bindings.validate_candidate(candidate, self.snapshot)
            # Then neither validation nor send is attempted for unsupported content.
            self.assertEqual(failure.exception.code, "client_incompatible")
            self.assertEqual(self.client.destinations, [])

    async def test_rejects_binding_when_client_or_plugin_is_unavailable(self) -> None:
        # Given missing target/client/runtime Client/plugin, or a disabled Client.
        disabled = self.config.clients[0].model_copy(update={"enabled": False})
        for config, clients, registry in (
            (self.config.model_copy(update={"targets": ()}), self.clients, self.registry),
            (self.config.model_copy(update={"clients": ()}), self.clients, self.registry),
            (self.config.model_copy(update={"clients": (disabled,)}), self.clients, self.registry),
            (self.config, {}, self.registry),
            (self.config, self.clients, builtin_registry(include_client_schemas=False)),
        ):
            # When checking availability.
            with self.assertRaises(SendError) as failure:
                bindings = DeliveryBindings(config, clients, registry)
                await bindings.validate_candidate(self.candidate, self.snapshot)
            # Then fixed safe classification is returned before hooks.
            self.assertEqual(failure.exception.code, "client_unavailable")
            self.assertEqual(failure.exception.category, "permanent")

    async def test_rejects_binding_when_plugin_identity_or_descriptor_is_incompatible(self) -> None:
        # Given an incompatible plugin identity, schema-only factory, API, or capability type.
        descriptor = self.registry.get("clients", "apprise")
        changed = self.config.clients[0].model_copy(update={"plugin": "other"})
        for config, registry in (
            (self.config.model_copy(update={"clients": (changed,)}), self.registry),
            (self.config, builtin_registry()),
            (self.config, DescriptorRegistry(self.registry, replace(descriptor, api_version=2))),
            (self.config, DescriptorRegistry(self.registry, replace(
                descriptor, capabilities=ProcessorPluginCapabilities(
                    frozenset({"text"}), frozenset({"text"}),
                ),
            ))),
        ):
            # When checking executable client binding metadata without creating a Client.
            with self.assertRaises(SendError) as failure:
                bindings = DeliveryBindings(config, self.clients, registry)
                await bindings.validate_candidate(self.candidate, self.snapshot)
            # Then incompatible bindings remain distinct from corrupt historical linkage.
            self.assertEqual(failure.exception.code, "client_incompatible")

    def test_rejects_duplicates_when_current_config_has_ambiguous_ids(self) -> None:
        # Given base RelayConfig permits duplicate current client or target IDs.
        for update in ({"clients": self.config.clients * 2}, {"targets": self.config.targets * 2}):
            # When taking the current identity snapshot.
            with self.assertRaises(SendError) as failure:
                DeliveryBindings(self.config.model_copy(update=update), self.clients, self.registry)
            # Then ambiguity is rejected safely at construction.
            self.assertEqual(failure.exception.code, "client_incompatible")

    async def test_owns_bindings_when_callers_and_hooks_mutate_destination_maps(self) -> None:
        # Given caller-owned config/client maps and a mutating destination hook.
        bindings = DeliveryBindings(self.config, self.clients, self.registry)
        self.config.targets[0].destination["url_env"] = "OTHER"
        self.clients["notices"] = BindingClient()
        self.client.mutate = True
        # When validating twice after external mutation.
        selected = await bindings.validate_candidate(self.candidate, self.snapshot)
        await bindings.validate_candidate(self.candidate, self.snapshot)
        # Then original identity, request and each fresh destination copy stay stable.
        self.assertIs(selected, self.client)
        self.assertEqual(self.client.destinations, [self.candidate.request.destination] * 2)
        self.assertEqual(self.candidate.request.destination, {"url_env": "TELEGRAM_APPRISE_URL"})

    async def test_propagates_hook_failure_when_fresh_secret_validation_changes(self) -> None:
        # Given structural success followed by a rotated/unavailable relevant secret.
        bindings = DeliveryBindings(self.config, self.clients, self.registry)
        await bindings.validate_candidate(self.candidate, self.snapshot)
        for error in (SendError("permanent", code="secret_missing"), RuntimeError("plugin bug"),
                      ConfigurationError("plugin", "unexpected hook failure")):
            self.client.failure = error
            # When repeating preflight, even on an already validated structure.
            with self.assertRaises(type(error)) as failure:
                await bindings.validate_candidate(self.candidate, self.snapshot)
            # Then the exact hook error propagates without blanket classification.
            self.assertIs(failure.exception, error)
        self.assertEqual(len(self.client.destinations), 4)

    async def test_revalidates_raw_history_when_previous_validation_succeeded(self) -> None:
        # Given both APIs previously succeeded with the same hash.
        bindings = DeliveryBindings(self.config, self.clients, self.registry)
        await bindings.validate_candidate(self.candidate, self.snapshot)
        await bindings.validate_routing_snapshot(self.snapshot)
        invalid_graph = snapshot_from(historic_payload().model_copy(update={"clients": ()}))
        for snapshot in (None, invalid_graph, RoutingSnapshot(sha256(b"{}").hexdigest(), "{}"),
                         RoutingSnapshot(self.snapshot.config_hash, "{}"),
                         RoutingSnapshot(
            self.snapshot.config_hash, self.snapshot.rules_json.replace("{title}", "forged"),
        )):
            # When raw history is absent or changed behind the previous successful hash.
            with self.assertRaises(SendError) as delivery:
                await bindings.validate_candidate(self.candidate, snapshot)
            with self.assertRaises(SendError) as routing:
                await bindings.validate_routing_snapshot(snapshot)
            # Then neither path trusts cached success.
            self.assertEqual(delivery.exception.code, "snapshot_incompatible")
            self.assertEqual(routing.exception.code, "snapshot_incompatible")

    async def test_compiles_historical_rules_when_current_processors_have_changed(self) -> None:
        # Given executable historic processors, different current rules and repeated targets.
        registry = binding_registry(processors=False)
        factory = RecordingProcessorFactory()
        registry.register("processors", "json_to_text", factory)
        payload = historic_payload()
        later = payload.routes[0].model_copy(update={"id": "later"})
        snapshot = snapshot_from(payload.model_copy(update={"routes": (*payload.routes, later)}))
        current = self.config.model_copy(deep=True)
        current.routes[0].processors[0].options["template"] = "current {title}"
        bindings = DeliveryBindings(current, self.clients, registry)
        # When preflighting routing requeue twice without executing any processor.
        await bindings.validate_routing_snapshot(snapshot)
        await bindings.validate_routing_snapshot(snapshot)
        # Then historic options were compiled and each unique target is freshly checked per call.
        self.assertTrue(factory.templates)
        self.assertEqual(set(factory.templates), {"{title}"})
        self.assertEqual(self.client.destinations, [self.candidate.request.destination] * 2)
        self.client.failure = SendError("permanent", code="destination_invalid")
        with self.assertRaises(SendError) as failure:
            await bindings.validate_routing_snapshot(snapshot)
        self.assertIs(failure.exception, self.client.failure)

    async def test_rejects_routing_when_processor_is_missing_or_incompatible(self) -> None:
        # Given unavailable historic execution or options rejected by the existing compiler.
        payload = historic_payload()
        route = payload.routes[0].model_copy(update={
            "processors": (ProcessorConfig(plugin="json_to_text", options={"template": "{"}),),
        })
        for registry, snapshot, code in (
            (binding_registry(processors=False), self.snapshot, "snapshot_incompatible"),
            (self.registry, snapshot_from(payload.model_copy(update={"routes": (route,)})),
             "client_incompatible"),
        ):
            # When preflighting historical routing, with no payload processing.
            with self.assertRaises(SendError) as failure:
                bindings = DeliveryBindings(self.config, self.clients, registry)
                await bindings.validate_routing_snapshot(snapshot)
            # Then recognized failures are safe and destination hooks haven't run.
            self.assertEqual(failure.exception.code, code)
            self.assertEqual(self.client.destinations, [])

    async def test_checks_all_targets_when_routing_requeue_has_changed_bindings(self) -> None:
        # Given a second historic target with a changed current destination.
        payload = historic_payload()
        target = payload.targets[0].model_copy(update={"id": "second"})
        route = payload.routes[0].model_copy(update={"target_ids": ("alerts", "second")})
        snapshot = snapshot_from(payload.model_copy(update={
            "targets": (*payload.targets, target), "routes": (route,),
        }))
        changed = target.model_copy(update={"destination": {"url_env": "OTHER"}})
        config = self.config.model_copy(update={"targets": (*self.config.targets, changed)})
        # When preflighting all historic targets rather than only the first.
        with self.assertRaises(SendError) as failure:
            await DeliveryBindings(config, self.clients, self.registry).validate_routing_snapshot(
                snapshot,
            )
        # Then requeue is rejected rather than redirected.
        self.assertEqual(failure.exception.code, "client_incompatible")

    async def test_uses_runtime_capabilities_when_requeue_output_kind_is_known(self) -> None:
        # Given historical processors produce text but the actual Client accepts only JSON.
        self.client.capabilities = ClientCapabilities(content_kinds=frozenset({"json"}))
        # When compiling without executing historical processors.
        with self.assertRaises(SendError) as failure:
            bindings = DeliveryBindings(self.config, self.clients, self.registry)
            await bindings.validate_routing_snapshot(self.snapshot)
        # Then a known incompatible output cannot be requeued.
        self.assertEqual(failure.exception.code, "client_incompatible")

    async def test_accepts_unknown_input_when_passthrough_has_no_kind_restriction(self) -> None:
        # Given no historical source-kind metadata, predicate restriction or processor.
        payload = historic_payload()
        route = payload.routes[0].model_copy(update={"processors": (), "when": RouteCondition()})
        snapshot = snapshot_from(payload.model_copy(update={"routes": (route,)}))
        self.client.capabilities = ClientCapabilities(content_kinds=frozenset({"text"}))
        # When preflighting without inventing a JSON source kind.
        await DeliveryBindings(self.config, self.clients, self.registry).validate_routing_snapshot(
            snapshot,
        )
        # Then the relevant local destination hook still runs.
        self.assertEqual(self.client.destinations, [self.candidate.request.destination])

    async def test_recovers_when_missing_processor_is_registered_after_failure(self) -> None:
        # Given a missing processor produced a safe preflight failure.
        registry = binding_registry(processors=False)
        bindings = DeliveryBindings(self.config, self.clients, registry)
        with self.assertRaises(SendError):
            await bindings.validate_routing_snapshot(self.snapshot)
        registry.register("processors", "json_to_text", RecordingProcessorFactory())
        # When the same immutable history is retried after plugin repair.
        await bindings.validate_routing_snapshot(self.snapshot)
        # Then no negative cache prevents recovery.
        self.assertEqual(self.client.destinations, [self.candidate.request.destination])

    async def test_propagates_plugin_bug_when_processor_factory_fails_unexpectedly(self) -> None:
        # Given an unexpected bug in trusted historical Processor construction.
        registry = binding_registry(processors=False)
        error = RuntimeError("plugin bug")
        registry.register("processors", "json_to_text", RecordingProcessorFactory(failure=error))
        # When compiling historical routing for preflight.
        with self.assertRaises(RuntimeError) as failure:
            await DeliveryBindings(self.config, self.clients, registry).validate_routing_snapshot(
                self.snapshot,
            )
        # Then a plugin bug is not silently classified as a stored-data error.
        self.assertIs(failure.exception, error)
