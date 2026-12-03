import pytest

from relay_engine.domain.models import MAX_EVENT_BYTES, JsonValue
from relay_engine.domain.polymarket import observation_batch, prepare_observation
from relay_engine.domain.polymarket_summary import prepare_page
from tests.sources.polymarket_mixed_fixture import MIXED_NOW
from tests.sources.polymarket_summary_fixture import digest_text


@pytest.mark.parametrize("batch_only", (False, True))
@pytest.mark.parametrize(("top_n", "count"), ((20, 1), (100, 1), (100, 100)))
def test_uses_configured_product_when_helper_text_limit_is_omitted(
    batch_only: bool, top_n: int, count: int,
) -> None:
    # Given complete titles fitting the configured product but exceeding the Top 10 pool.
    title = "\u754c" * (2200 if count == 1 else 20)
    document: list[JsonValue] = [{"id": str(index), "title": title} for index in range(count)]
    page = prepare_page(document, now=MIXED_NOW, top_n=top_n)
    # When either public helper uses its default plaintext budget.
    if batch_only:
        batch = observation_batch(page, None, MAX_EVENT_BYTES, top_n=top_n)
    else:
        observation = prepare_observation(page, None, MAX_EVENT_BYTES, top_n=top_n)
        assert observation.render_plan is not None
        assert observation.render_plan.max_text_bytes == 500 * top_n
        batch = observation.original_batch
    # Then every complete row and its optional count fit under the configured shared pool.
    assert digest_text(batch) == "\n\n".join((
        f"Polymarket \u00b7 TOP {top_n}",
        *(f"{rank:02d} \u00b7 {title}\nMkts\uff1a0/0" for rank in range(1, count + 1)),
    ))
