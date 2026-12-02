import json
from dataclasses import dataclass, replace
from decimal import Decimal
from hashlib import sha256
from typing import Final

from relay_engine.domain.models import JsonValue, TextContent, TextPresentation, TextSpan

BODY_CANARY: Final = "acceptance-private-parent-32e9c1"
DETAIL_CANARY: Final = "acceptance-private-detail-7b2d60"
PICKLE_KEY: Final = "acceptance-private-pickle-834a72-" * 2


@dataclass(frozen=True, slots=True)
class Parent:
    id: str
    title: str
    slug: str
    volume: float
    detail_failure: bool = False

    def wire(self) -> dict[str, JsonValue]:
        child: dict[str, JsonValue] = {
            "id": "nuisance-child-" + self.id, "question": "Not a parent",
            "volume24hr": 999999999.0,
        }
        if self.detail_failure:
            child["outcomes"] = f'["{DETAIL_CANARY}"'
        return {
            "id": self.id, "title": self.title, "slug": self.slug, "volume24hr": self.volume,
            "markets": [child],
        }


@dataclass(frozen=True, slots=True)
class Digest:
    parents: tuple[Parent, ...]

    @property
    def signature(self) -> str:
        identities = json.dumps([item.id for item in self.parents], separators=(",", ":"))
        return sha256(identities.encode()).hexdigest()

    @property
    def body(self) -> str:
        lines = ["Polymarket · TOP 10"]
        for rank, parent in enumerate(self.parents, 1):
            volume = format((Decimal(str(parent.volume)) / 1000).quantize(Decimal("0.01")), "f")
            lines.append(f"{rank:02d} · {parent.title} "
                         f"(https://polymarket.com/event/{parent.slug})\n"
                         f"Vol：{volume.rstrip('0').rstrip('.')}K · Mkts：0/1")
        return "\n\n".join(lines)

    @property
    def content(self) -> TextContent:
        spans = [TextSpan(text="Polymarket · TOP 10", bold=True)]
        for rank, parent in enumerate(self.parents, 1):
            volume = format((Decimal(str(parent.volume)) / 1000).quantize(Decimal("0.01")), "f")
            spans.extend((
                TextSpan(text=f"\n\n{rank:02d} · "),
                TextSpan(text=parent.title, bold=True,
                         url=f"https://polymarket.com/event/{parent.slug}"),
                TextSpan(text=f"\nVol：{volume.rstrip('0').rstrip('.')}K · Mkts：0/1"),
            ))
        return TextContent(text=self.body, presentation=TextPresentation(spans=tuple(spans)))

    def external_id(self, revision: int) -> str:
        return f"polymarket-top10:v1:{revision}:{self.signature}"


A: Final = Digest(tuple(Parent(
    str(index), f"{BODY_CANARY} {index}", f"parent-{index}", 10000.0 - index * 12.5,
    detail_failure=index == 1,
) for index in range(1, 11)))
METADATA: Final = Digest(tuple(replace(
    parent, title=parent.title + " metadata-only", volume=parent.volume + 500,
) for parent in A.parents))
B: Final = Digest((A.parents[1], A.parents[0], *A.parents[2:9], Parent(
    "11", BODY_CANARY + " 11", "parent-11", 7500.0,
)))
C: Final = Digest((*A.parents[:9], Parent("12", BODY_CANARY + " 12", "parent-12", 7000.0)))
