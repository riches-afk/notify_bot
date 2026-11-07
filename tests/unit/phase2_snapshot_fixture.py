from typing import Final

# Captured from the Phase 2 implementation before introducing executable routing.
PHASE2_CONFIG_HASH: Final = "f012c703cb89d0dd89d9d20c8d1ee6578accbf265d6771bfb502ed9e43fc5bcf"
PHASE2_RULES_JSON: Final = (
    '{"clients":[{"id":"notices","plugin":"apprise"}],'
    '"routes":[{"enabled":true,"id":"route","processors":[{"options":'
    '{"missing_field":"reject","template":"{title}"},"plugin":"json_to_text"}],'
    '"source_ids":["feed"],"target_ids":["alerts"],"when":'
    '{"content_kind":"json","json_field":null}}],'
    '"sources":[{"id":"feed"}],"targets":[{"client_id":"notices",'
    '"destination":{"url_env":"TELEGRAM_APPRISE_URL"},"id":"alerts"}]}'
)
