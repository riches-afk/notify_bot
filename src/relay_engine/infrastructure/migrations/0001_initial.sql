CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    applied_at_ms INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS routing_snapshots (
    config_hash TEXT PRIMARY KEY,
    rules_json TEXT NOT NULL,
    created_at_ms INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS source_state (
    source_id TEXT PRIMARY KEY,
    checkpoint_json TEXT NOT NULL,
    updated_at_ms INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS incoming_events (
    id TEXT PRIMARY KEY,
    source_id TEXT NOT NULL,
    dedup_key TEXT NOT NULL,
    external_id TEXT,
    occurred_at_ms INTEGER,
    received_at_ms INTEGER NOT NULL,
    payload_json TEXT NOT NULL,
    route_config_hash TEXT NOT NULL REFERENCES routing_snapshots(config_hash),
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','routed','dead')),
    route_attempts INTEGER NOT NULL DEFAULT 0,
    route_next_attempt_at_ms INTEGER NOT NULL,
    last_error_code TEXT,
    last_error_summary TEXT,
    routed_at_ms INTEGER,
    UNIQUE(source_id, dedup_key)
);

CREATE TABLE IF NOT EXISTS deliveries (
    id TEXT PRIMARY KEY,
    event_id TEXT NOT NULL REFERENCES incoming_events(id),
    route_id TEXT NOT NULL,
    target_id TEXT NOT NULL,
    client_id TEXT NOT NULL,
    destination_json TEXT NOT NULL,
    content_json TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending'
      CHECK (status IN ('pending','sending','retry','succeeded','dead')),
    attempts INTEGER NOT NULL DEFAULT 0,
    next_attempt_at_ms INTEGER NOT NULL,
    lease_until_ms INTEGER,
    claim_token TEXT,
    remote_message_id TEXT,
    last_error_code TEXT,
    last_error_summary TEXT,
    created_at_ms INTEGER NOT NULL,
    updated_at_ms INTEGER NOT NULL,
    completed_at_ms INTEGER,
    UNIQUE(event_id, route_id, target_id)
);

CREATE TABLE IF NOT EXISTS delivery_attempts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    delivery_id TEXT NOT NULL REFERENCES deliveries(id),
    attempt_no INTEGER NOT NULL,
    claim_token TEXT NOT NULL,
    started_at_ms INTEGER NOT NULL,
    finished_at_ms INTEGER,
    outcome TEXT NOT NULL CHECK (outcome IN ('started','success','retry','dead','unknown')),
    error_code TEXT,
    error_summary TEXT,
    UNIQUE(delivery_id, attempt_no)
);

CREATE TABLE IF NOT EXISTS dead_letters (
    id TEXT PRIMARY KEY,
    origin_kind TEXT NOT NULL CHECK (origin_kind IN ('routing','delivery')),
    origin_id TEXT NOT NULL,
    reason_code TEXT NOT NULL,
    error_summary TEXT NOT NULL,
    created_at_ms INTEGER NOT NULL,
    requeued_at_ms INTEGER,
    requeue_count INTEGER NOT NULL DEFAULT 0,
    state TEXT NOT NULL CHECK (state IN ('open','requeued'))
);

CREATE INDEX IF NOT EXISTS ix_incoming_due
    ON incoming_events(status, route_next_attempt_at_ms, received_at_ms);
CREATE INDEX IF NOT EXISTS ix_deliveries_due
    ON deliveries(status, next_attempt_at_ms, created_at_ms);
CREATE INDEX IF NOT EXISTS ix_deliveries_expired ON deliveries(status, lease_until_ms);
CREATE INDEX IF NOT EXISTS ix_deliveries_event ON deliveries(event_id);
CREATE INDEX IF NOT EXISTS ix_dead_letters_state ON dead_letters(state, created_at_ms);

CREATE TRIGGER IF NOT EXISTS routing_snapshots_immutable
BEFORE UPDATE ON routing_snapshots BEGIN
    SELECT RAISE(ABORT, 'routing snapshot is immutable');
END;
