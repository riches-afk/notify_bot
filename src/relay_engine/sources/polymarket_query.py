from collections.abc import Sequence


def polymarket_events_query(
    base_query: Sequence[tuple[str, str]],
    *,
    exclude_tag_ids: frozenset[str] = frozenset(),
) -> tuple[tuple[str, str], ...]:
    """Accept caller-owned base pairs and an already validated exclusion policy.

    Policy IDs must match ``^[1-9][0-9]*$``, including for direct callers.
    Callers own the endpoint and all base parameters, and must omit
    ``exclude_tag_id`` from base_query: this helper exclusively owns that key.
    Policy validation belongs to the options boundary.
    """
    return (*base_query, *(
        ("exclude_tag_id", identifier)
        for identifier in sorted(exclude_tag_ids, key=lambda value: (len(value), value))
    ))
