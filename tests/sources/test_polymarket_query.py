from collections.abc import Sequence
from unittest import TestCase
from urllib.parse import parse_qsl

import httpx

from relay_engine.sources.polymarket_query import polymarket_events_query


class PolymarketQueryTests(TestCase):
    def test_preserves_base_pairs_when_exclusions_are_omitted(self) -> None:
        # Given
        base_query = [
            ("category", "second"), ("limit", "37"), ("category", "first"),
            ("offset", "14"), ("category", "second"), ("order", "startDate"),
        ]

        # When
        query = polymarket_events_query(base_query)

        # Then
        self.assertEqual(query, (
            ("category", "second"), ("limit", "37"), ("category", "first"),
            ("offset", "14"), ("category", "second"), ("order", "startDate"),
        ))

    def test_returns_base_tuple_when_exclusions_are_explicitly_empty(self) -> None:
        # Given
        base_queries: tuple[Sequence[tuple[str, str]], ...] = (
            (), [], [("custom", ""), ("custom", "a & b"), ("ascending", "true")],
        )
        for base_query in base_queries:
            with self.subTest(base_query=base_query):
                # When
                query = polymarket_events_query(base_query, exclude_tag_ids=frozenset())

                # Then
                self.assertEqual(query, tuple(base_query))

    def test_appends_ordered_unique_pairs_when_exclusions_are_configured(self) -> None:
        # Given
        base_query = (("custom", "retained"),)
        policy = frozenset(("100639", "21", "1", "21", "100639"))

        # When
        query = polymarket_events_query(base_query, exclude_tag_ids=policy)

        # Then
        self.assertEqual(query, (
            ("custom", "retained"),
            ("exclude_tag_id", "1"),
            ("exclude_tag_id", "21"),
            ("exclude_tag_id", "100639"),
        ))

    def test_preserves_caller_parameters_when_exclusions_are_enabled(self) -> None:
        # Given
        base_query = [
            ("order", "startDate"), ("category", "second"), ("limit", "37"),
            ("offset", "14"), ("category", "first"), ("ascending", "true"),
            ("category", "second"),
        ]

        # When
        query = polymarket_events_query(base_query, exclude_tag_ids=frozenset({"12", "3"}))

        # Then
        self.assertEqual(query, (
            ("order", "startDate"), ("category", "second"), ("limit", "37"),
            ("offset", "14"), ("category", "first"), ("ascending", "true"),
            ("category", "second"), ("exclude_tag_id", "3"), ("exclude_tag_id", "12"),
        ))

    def test_orders_unbounded_ids_when_base_query_is_empty(self) -> None:
        # Given
        first_long = "1" + "0" * 4999
        second_long = "2" + "0" * 4999
        longest = "1" + "0" * 5000
        policy = frozenset({longest, "999", second_long, "10", first_long, "2"})

        # When
        query = polymarket_events_query((), exclude_tag_ids=policy)

        # Then
        self.assertEqual(query, (
            ("exclude_tag_id", "2"),
            ("exclude_tag_id", "10"),
            ("exclude_tag_id", "999"),
            ("exclude_tag_id", first_long),
            ("exclude_tag_id", second_long),
            ("exclude_tag_id", longest),
        ))

    def test_serializes_separate_values_when_httpx_constructs_a_request(self) -> None:
        # Given
        base_query = (
            ("limit", "37"), ("offset", "14"), ("order", "startDate"),
            ("category", "a & b"), ("category", "second"), ("custom", ""),
        )
        cases: tuple[
            tuple[frozenset[str], tuple[tuple[str, str], ...]], ...
        ] = (
            (frozenset(), ()),
            (frozenset({"100639", "21", "1"}), (
                ("exclude_tag_id", "1"),
                ("exclude_tag_id", "21"),
                ("exclude_tag_id", "100639"),
            )),
        )
        for policy, expected_exclusions in cases:
            with self.subTest(policy=policy):
                # When
                request = httpx.Request(
                    "GET", "https://example.invalid/catalog",
                    params=polymarket_events_query(base_query, exclude_tag_ids=policy),
                )

                # Then
                self.assertEqual(
                    parse_qsl(request.url.query.decode("ascii"), keep_blank_values=True),
                    [*base_query, *expected_exclusions],
                )
