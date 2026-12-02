import json

from relay_engine.domain.models import JsonValue
from relay_engine.infrastructure.config import ParsedConfiguration, parse_configuration
from relay_engine.infrastructure.registry import builtin_registry
from relay_engine.infrastructure.sqlite_connection import SqliteSettings
from tests.application.polymarket_llm_delivery_fixture import PolymarketLlmDeliveryFixture
from tests.sources.polymarket_summary_fixture import binary_parent, quoted_market


def contest_page(indices: tuple[int, ...], *, fresh: bool = False) -> list[dict[str, JsonValue]]:
    return [{
        **binary_parent(), "id": f"contest-{index}",
        "title": f"Which candidate will win scheduled contest {index}?",
        "slug": f"contest-{index}" + ("-latest" if fresh else ""),
        "volume24hr": 2000 if fresh else 1000,
        "markets": [{
            **quoted_market(f"market-{index}", f"Will candidate {index} win the scheduled contest?",
                            ("0.75", "0.25") if fresh else ("0.25", "0.75")),
            "outcomes": ["Above", "Below"] if fresh else ["Yes", "No"],
        }],
    } for index in indices]


def contest_reply(index: int) -> str:
    return json.dumps({"title": f"Contest {index}",
                       "markets": [{"id": 1, "label": f"Candidate {index}"}]})


def contest_text(indices: tuple[int, ...], *, fresh: bool = False) -> str:
    return "Polymarket \u00b7 TOP 10" + "".join(
        f"\n\n{rank:02d} \u00b7 Contest {index} "
        f"(https://polymarket.com/event/contest-{index}{'-latest' if fresh else ''})\n"
        f"Vol\uff1a{'2K' if fresh else '1K'} \u00b7 Mkts\uff1a1/1\n"
        f"- Candidate {index} \u2014 {'Above 75.00%' if fresh else '25.00%'}"
        for rank, index in enumerate(indices, 1)
    )


class PolymarketLlmCacheFixture(PolymarketLlmDeliveryFixture):
    def reset_case(self, name: str) -> None:
        self.path = self.root / f"{name}.db"
        self.settings = SqliteSettings(self.path)
        self.service.calls.clear()
        self.reports.items.clear()

    def configure_sources(self, nodes: tuple[str, ...]) -> ParsedConfiguration:
        config = self.configure().config
        template = config.sources[0]
        sources = tuple(template.model_copy(update={
            "id": "feed" if index == 0 else f"feed{index}",
            "options": {**template.options, "llm_summary": {
                "enabled": self.summary_enabled, "node": node,
                "timeout_seconds": self.summary_timeout,
            }},
        }) for index, node in enumerate(nodes))
        config = config.model_copy(update={
            "sources": sources,
            "routes": (config.routes[0].model_copy(update={
                "source_ids": tuple(source.id for source in sources),
            }),),
        })
        self.parsed = parse_configuration(config.model_dump_json(), builtin_registry(), {
            "OUTPUT_URL": "fake://loopback", "LLM_LOOPBACK_KEY": "private-key-canary",
        })
        return self.parsed
