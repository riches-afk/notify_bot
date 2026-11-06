ENVIRONMENT = {
    "MARKET_API_AUTH": "test-source-secret",
    "STREAM_AUTH": "test-stream-secret",
    "TELEGRAM_APPRISE_URL": "test-telegram-secret",
    "FEISHU_APPRISE_URL": "test-feishu-secret",
}

MINIMAL = """
schema_version: 1
engine: {}
storage: {}
workers: {}
retry: {}
sources:
  - id: feed
    plugin: http_json_poll
    options:
      url: https://api.example.org/events
      external_id_path: id
      content_path: payload
      content_kind: json
clients:
  - id: notices
    plugin: apprise
    options: {}
targets:
  - id: alerts
    client_id: notices
    destination:
      url_env: TELEGRAM_APPRISE_URL
routes:
  - id: route
    source_ids: [feed]
    when: {content_kind: json}
    processors:
      - plugin: json_to_text
        options: {template: "{title}", missing_field: reject}
    target_ids: [alerts]
"""
