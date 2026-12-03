from relay_engine.domain.models import JsonValue


def expected_diagnostic(
    detail: dict[str, JsonValue], summary: str, resource: str = 'config_file',
) -> dict[str, JsonValue]:
    return {
        'code': detail['code'], 'summary': summary, 'stage': 'foreground', 'operation': 'observe',
        'resource': {'kind': resource}, 'detail': detail, 'effects': {},
    }
