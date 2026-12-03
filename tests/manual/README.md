# Phase 7 Loopback Fixtures And CLI Acceptance

These are trusted TEST-ONLY fixtures and a staged acceptance driver of the real
CLI daemon, not an installed plugin distribution or production TLS configuration. They use the
existing asyncio/unittest stack, HTTPX 0.28.1, websockets 17.4 and Apprise 2.1.0.
Only loopback listeners, ephemeral ports and owned temporary directories are used.
No dependencies are installed, resolved or cloned by these fixtures.

## Producers

- `tests.manual.loopback_payloads.EventPlan(total=5000, padding_bytes=0)` stores
  only two integers. `total` accepts `0..5000`; ASCII padding accepts `0..768`.
  `record("http", index)` and `frame(index)` generate one item on demand. IDs are
  `http-00000..http-04999` and `ws-00000..ws-04999`. Wire items and serialized
  `SourceEvent` inputs fit within 1024 bytes at maximum padding.
- `tests.manual.loopback_http.https_feed(plan, page_size=100, record_limit=16, stage_gate=None)`
  is a synchronous context manager. It reuses `tests.sources.tls_fixture.tls_certificate`.
  The yielded `HttpsFeed` exposes `url`, `certificate_path`, `options() -> HttpOptions`,
  `request_count`, `generated_events`, bounded `records: tuple[CursorRequest, ...]`,
  `errors`, `error_count`, `disconnects`, `thread` and `gate`.
  A cursor is a decimal next index. Each request creates at most `page_size` items,
  never more than 100. Replaying a cursor reproduces the same IDs. Exhausted pages
  are empty and retain the cursor. Request records contain only the cursor, not
  headers, URLs or bodies. `record_limit` accepts `1..100`.
- `tests.manual.loopback_ws.websocket_feed(plan, stage_gate=None)` is an async context manager
  reusing `tests.sources.ws_fixture.wss_server`, including its public SDK 17.4
  server and TLS setup. It yields `WssFeed(server, producer)` with `options() ->
  WebSocketOptions`. Each connection generates the sequence one frame at a time,
  yields to the loop between sends and waits after the final frame. No frame queue
  or prebuilt workload is retained. `producer` exposes `sent`, `connections`,
  `disconnects`, and asyncio events `completed`, `release`, `finished`.
  `release.set()` releases the final hold; a closed peer also drains that handler.
  Context exit releases the hold and closes/drains the existing WSS server.
  Reconnection replays the sequence from index zero with the same IDs. This is a
  synthetic fixture behavior, not a resume protocol or a new `ws_json` guarantee.
  `sent` counts wire sends across connections, not unique engine ingestion.

Both feeds map `id` to external ID and `body` to JSON content. Bodies contain
`{"receipt":"http-00000"}` or `{"receipt":"ws-00000"}`, plus optional padding.
A route using `json_to_text` with `template: '{receipt}'` renders the exact receipt
ID for the Apprise JSON plugin's `message` field.

## Trusted Source Entry Point

`tests.manual.entry_point_fixture.source_entry_point()` is a synchronous context
manager yielding `SourceEntryPoint(path)`. It creates only temporary discovery metadata:

```text
relay_phase7_loopback_fixture-0.0.0.dist-info/METADATA
relay_phase7_loopback_fixture-0.0.0.dist-info/entry_points.txt

[relay_engine.sources]
loopback_http = tests.manual.source_plugin:factory
```

`METADATA` identifies `relay-phase7-loopback-fixture`, version `0.0.0`. The exported
object implements the actual `PluginFactory` contract and uses the distinct
`loopback_http` name. Source provenance is this checkout's
`tests/manual/source_plugin.py`; metadata is not package installation, provisioning,
or an installed-wheel byte-parity claim. Fresh children discover it through the
unmodified registry and `importlib.metadata`. Exit removes the metadata directory.

`entry.environment(RELAY_PATH, https_ca=..., wss_ca=...) -> dict[str, str]` returns
a child environment without mutating the parent. `RELAY_PATH` must be a `Path`
containing `relay_engine`, either checkout `src` or an extracted wheel directory.
Its `PYTHONPATH` is exactly temporary metadata root + checkout root (for `tests`)
+ `RELAY_PATH`, without appending an inherited source path. Keep the contexts alive
until children have exited. Launch children outside `src`; do not install this plugin.

- `https_ca` sets child-only `LOOPBACK_HTTP_CA`. Import/discovery/schema checking
  never read the CA or create a network client. `LoopbackHttpFactory.create()`
  reads the explicit CA using `ssl.create_default_context(cafile=...)`, reuses
  `HttpJsonPollFactory.execution_settings` and `SecretResolver`, and constructs an
  actual `HttpJsonPollSource` through its public `client_factory` seam. The HTTPX
  client is created only on fetch, verifies certificates/hostnames, disables
  environment trust and redirects, uses one connection, and retains HTTPX's
  zero-transport-retry default. Only `127.0.0.1` and `localhost` URLs are accepted.
- `wss_ca` sets child-only `SSL_CERT_FILE`, honored by the default built-in WSS
  SSL context. No WebSocket SDK patch or application SSL option is required.
- Omitting either CA clears that corresponding inherited variable in the returned
  environment. The built-in HTTP Source remains `verify=True, trust_env=False`:
  it does not gain `SSL_CERT_FILE` support from this test-only factory.

## Disk-Backed Receipts

`tests.manual.receipt_ledger.receipt_ledger()` yields an owned `ReceiptLedger` in
a temporary directory. SQLite contains only `(receipt, target, attempts)` keyed
by `(receipt, target)`, never payloads. Writes and queries serialize across listener
threads. Its page cache is configured to 512 KiB; that is not a process RSS bound.

- `counts(target=None) -> ReceiptCounts(attempts, deliveries, receipts)` returns
  total wire attempts, distinct receipt-target pairs and distinct receipt IDs.
  An optional target is `"first"` or `"second"`.
- `attempts(receipt, target) -> int` looks up one pair, returning zero if absent.
- `rows(limit=100) -> tuple[ReceiptRow, ...]` returns bounded sorted rows;
  `limit` accepts `1..1000`.
- `wait_for_attempts(minimum, timeout_seconds=5) -> bool` uses a condition, not
  polling. Async callers should use `await asyncio.to_thread(...)`. Attempt counts
  include duplicates and failed responses; they are not unique-completion gates.
- `path` allows independent SQLite inspection while the context is alive.
  Exit closes the connection and removes the owned directory.

`tests.manual.receipt_sink.receipt_sink(ledger, "first", error_limit=16)` yields
one `ReceiptSink`. Open another for `"second"`; attribution comes from independent
listeners, not an invented SDK payload field. `url` is the real Apprise
`json://127.0.0.1:<ephemeral>/synthetic-token` protocol. `http_url` is only for direct
fixture tests. SDK JSON must contain an exact receipt ID in `message`; other
fields are discarded. Bodies are bounded to 4096 bytes and error codes to
`error_limit` (`1..100`), with a separate cumulative `error_count`.

The HTTPS feed and each sink use one non-daemon serving thread, one active handler,
an accept backlog of four, five-second socket I/O timeouts, and no payload queue.
`request_count`, `errors`, `error_count`, `disconnects`, and `thread` are observable.
`sink.status` controls the response, e.g. `500`; Apprise False remains engine
`unknown/send_unknown`, with no invented HTTP status or Retry-After.

`server.gate` is the existing thread-based `ResponseGate`: clear `entered` and
`finished`, then clear `release` before starting the request. `entered` signals
response admission; sinks have already committed the receipt at that point.
Set `release` to finish; `finished` signals response completion. Gate wait is
bounded to ten seconds. Context exit opens it before draining/joining the thread.
These are failure/shutdown response gates, not long-running producer-stage gates.

## Producer Staging

`tests.manual.workload_stages.StageGate(available=1000)` is implemented and shared
by both feeds through `stage_gate=gate`. `publish_through(index)` advances a
monotonic high-watermark in `0..5000`; decreasing it or publishing after `close()`
is rejected. HTTP caps each generated page at the current available index and
returns empty pages retaining the cursor while capped. WSS awaits
`wait_before(index)` before generating each frame. This retains only integers and
waiter signals, not a queue of frames. `blocked` and `waiter_count` expose waiting;
`close()` wakes waiters, and WSS teardown closes the shared gate.

The thread-based response gate remains a different failure/shutdown tool. It is
not used to pause a stage across a potentially long engine drain.

## Staged Real-CLI Acceptance Runner

`tests.manual.phase7_acceptance` launches the actual
`python3 -m relay_engine run -c PATH` through `python_child(relay_command(...))`.
It uses `loopback_configuration`: Source IDs `feed` / `stream`, the trusted
`loopback_http` HTTPS factory / built-in `ws_json`, and real Apprise JSON sends
to independent `first` / `second` loopback sinks. The `json_to_text` route renders
`{receipt}`. No fake Session, Client or production SDK patch is substituted.
HTTPS uses the trusted test-only CA factory above; the default HTTP Source still
has `trust_env=False`, and no production CA setting is added.

The declared default is 5000 events per Source, initially publishing 1000 each:
2000 events / 4000 successful deliveries at first drain, then 10000 / 20000 at
final drain. All inputs have 768 bytes of ASCII padding; serialized Source inputs
fit within the helper's fixed 1024-byte engine cap. Pressure thresholds remain
50000 / 60000, not reduced for a small run. This is not a backpressure scenario.

Before recording either drained RSS sample, the runner polls under a monotonic
deadline while checking that the daemon is still running. Each read-only SQLite
transaction uses `mode=ro`, `query_only=ON` and committed live-WAL state. It requires
exact event counts with all routed, exact delivery counts with all succeeded,
zero backlog, settled successful attempt history, and zero DLQ rows. Independent
ledger distinct receipt-target pairs must also match; sink arrival or attempt
count alone never proves commit or completion. Sorted streamed cursors compare
actual Source/external-ID/dedup/payload receipt identities, rendered delivery
content and target IDs against the exact generated ranges. Receipt identities
are separately compared and hashed, including rejection of duplicate wire
attempts. No 5000-frame/payload collection or full child log is retained in memory.

Only then does the runner call `child.rss.record_drained('first')`, release
`gate.publish_through(events_per_source)`, and repeat for `'final'`. The bounded
JSON distinguishes unique events, successful durable deliveries, durable attempts,
distinct receipt deliveries, and SDK wire requests. It includes both drain times,
RSS, kernel VmHWM-backed peak, and final-minus-first RSS. Acceptance enforces the
daemon's 1800-second deadline, 512 MiB peak, and 32 MiB growth limits. Small flags
reduce counts/deadline, not these memory budgets; they do not prove the declared
load. These are measurements of the owned Linux daemon PID, not universal
whole-system memory bounds or SDK remote-byte guarantees.

Real `status -c PATH` subprocesses must observe a live sidecar for the same daemon
PID and successful `SourceStatus` timestamps for both Sources. The report labels
this clock `snapshot_source_clock: live_sidecar`; checkpoints do not fabricate it.
After final drain the runner sends one SIGTERM, requires exit 0 without forced
kill, deadline expiry or unexpected exit, and invokes cold `health -c PATH`,
requiring unhealthy exit 1 and no live Runtime observation after daemon exit.

`PHASE7_ORIGIN_RECEIPT` is an opt-in, test-only Source factory hook. After actual
Source creation it calls `audit_relay_origins(PHASE7_RELAY_PATH)` inside the daemon,
writes a creation receipt and registers an `atexit` audit of all then-imported
relay modules after pipeline cleanup. The runner requires explicit valid `PASS`
receipts for the owned PID, nonzero/nondecreasing module counts, relative-origin
and module-byte SHA-256 digests, and a binding to the caller-selected resolved root
(hashed, not printed as an absolute path). Missing/failed final receipts fail
acceptance even if Python exits 0: atexit exceptions cannot establish exit status.
This audits the daemon only, not separate config/status/health processes, which
do not create the Source. Normal final-wheel CLI/entrypoint QA remains separate.

The child environment is metadata + checkout tests root + selected relay root,
without inherited checkout `src` in wheel mode. Tests and this trusted Source
fixture are not in the wheel; wheel-first children import real relay modules from
the extracted wheel while importing fixtures from the checkout. No installation
is performed. Keep the selected wheel's external artifact identity bound to its
report; imported-module digests are not an installed-wheel byte-parity claim.
Child stdout/stderr spool to temporary disk through the existing helper. Failures
emit fixed codes and at most 2048 characters per redacted tail; success emits one
bounded JSON object. All temporary listeners, metadata, databases and logs are
owned and removed after use. `acceptance_evidence(options)` keeps completed
databases alive only within its context for the negative corruption regressions.

Small source command (4 unique events / 8 successful deliveries):

```bash
PYTHONPATH=src:. timeout --signal=TERM --kill-after=5s 60s python3 -m tests.manual.phase7_acceptance --relay-path src --events-per-source 2 --first-per-source 1 --deadline-seconds 30
```

Declared load command, for the parent/operator's separate run, **PENDING**:

```bash
PYTHONPATH=src:. timeout --signal=TERM --kill-after=10s 1830s python3 -m tests.manual.phase7_acceptance --relay-path src
```

Final wheel small/full runs are **PENDING**. With an already extracted, audited
wheel at caller-selected relative `wheel-imports` (do not install it):

```bash
PYTHONPATH=.:wheel-imports timeout --signal=TERM --kill-after=5s 60s python3 -m tests.manual.phase7_acceptance --relay-path wheel-imports --events-per-source 2 --first-per-source 1 --deadline-seconds 30
PYTHONPATH=.:wheel-imports timeout --signal=TERM --kill-after=10s 1830s python3 -m tests.manual.phase7_acceptance --relay-path wheel-imports
```

Only the small source regression scope is locally verified here. No declared
10000-input run, final-wheel acceptance, Phase 7 overall PASS, new independent
review, 24-hour soak, cross-platform result or production acceptance is claimed.
Historical Phase 6 wheel approval does not cover these new bytes.

## Bounded Verification Commands

From the checkout root, with dependencies already available:

```bash
timeout --signal=TERM --kill-after=5s 90s python3 -m pytest -q tests/unit/test_phase7_loopback_fixture.py tests/unit/test_phase7_loopback_entry_point.py tests/unit/test_phase7_loopback_receipts.py
timeout --signal=TERM --kill-after=5s 90s python3 -m pytest -q -W error tests/application/test_phase7_cli_loopback.py tests/unit/test_phase7_workload_stages.py tests/unit/test_phase7_cli_helpers.py
timeout --signal=TERM --kill-after=5s 90s python3 -m ruff check tests/manual tests/unit/test_phase7_loopback_fixture.py tests/unit/test_phase7_loopback_entry_point.py tests/unit/test_phase7_loopback_receipts.py
timeout --signal=TERM --kill-after=5s 90s python3 -m mypy tests/manual tests/unit/test_phase7_loopback_fixture.py tests/unit/test_phase7_loopback_entry_point.py tests/unit/test_phase7_loopback_receipts.py
PYTHONPATH=src timeout --signal=TERM --kill-after=5s 90s python3 -m unittest tests.unit.test_phase7_loopback_fixture tests.unit.test_phase7_loopback_entry_point tests.unit.test_phase7_loopback_receipts -v
```

For wheel-first checks, set both `PHASE7_RELAY_PATH` and `PYTHONPATH` explicitly;
use an already extracted, audited wheel rather than installing anything. For
example, with a caller-selected relative `wheel-imports` directory:

```bash
PHASE7_RELAY_PATH=wheel-imports PYTHONPATH=.:wheel-imports timeout --signal=TERM --kill-after=5s 90s python3 -m unittest tests.unit.test_phase7_loopback_fixture tests.unit.test_phase7_loopback_entry_point tests.unit.test_phase7_loopback_receipts -v
```

These checks cover small real HTTPS/WSS fetches, strict TLS rejection, fresh
Entry Point/config-check subprocesses without CA access, real Apprise JSON sends,
duplicate counting, failure gates, reconnect cleanup and teardown. The new small
acceptance tests also drive the real CLI, reject same-count receipt corruption,
missing durable deliveries, wrong module roots and failed atexit receipts. They
do not run the final 10000-input workload. For wheel-first acceptance regressions,
avoid Pytest's source-path injection and select the wheel explicitly:

```bash
PHASE7_RELAY_PATH=wheel-imports PYTHONPATH=.:wheel-imports timeout --signal=TERM --kill-after=5s 90s python3 -m unittest tests.application.test_phase7_cli_loopback -v
```

## Polymarket To Mandatory Matrix E2EE

This separate, bounded synthetic runner uses the real CLI, the default `matrix_e2ee`
Client and Nio SDK, durable inbox/crypto stores, and an independent native receiver.
It's a manual fingerprint-trust scenario outside frozen TOFU rooms. Its explicit
trust/requeue flow doesn't authorize adding members/devices to a TOFU baseline or
retrusting changed baseline keys.
The trusted test Source entry point selects loopback Gamma and a one-second interval.
Production `polymarket_top10` also accepts a configured positive integer interval;
the example explicitly uses `3600`, while an omitted Source interval still defaults to `60`.
The first poll waits the full configured interval, without an immediate fetch/test-send
or history backfill. This runner's A-B-A assertions use the default `external_id` dedup;
they don't establish delivery of identical digests under opt-in weak `content_window` dedup.

```bash
PYTHONPATH=src:. python3 -m tests.manual.polymarket_matrix_acceptance --relay-path src --deadline-seconds 90
PYTHONPATH=.:wheel-imports python3 -m tests.manual.polymarket_matrix_acceptance --relay-path wheel-imports --deadline-seconds 90
```

`wheel-imports` is a caller-selected, already extracted and audited wheel root,
not an installation request. Both daemon Source creation and `atexit` audit every
relay module against that selected root. The fixtures do not inherit a source
`PYTHONPATH` into wheel-mode children.

The 19 checks cover ten parent events rather than nuisance child markets, title-only
recovery from malformed optional details, delayed first poll, metadata/stable-ID
suppression, a failed Source without checkpoint
advance, restart suppression, membership/order change, A-B-A revisions, accepted
but lost ACK and stable delivery transaction retry, fresh keyshare transactions,
untrusted-device DLQ, explicit CLI fingerprint trust/requeue and old-DLQ no-op.
Actual Olm sharing and independent Megolm decryption are required; receiver keys
are never injected. Read-only SQL reconciles original snapshots, IDs and attempts.

A successful small run reconciles four events/deliveries/decrypted digests, six
durable attempts, five room requests deduplicated to four room events and one
requeued DLQ record. Both daemons must exit 0 after one SIGTERM each, with no forced
kill, deadline expiry or unexpected exit. Complete child output is scanned for
credential, URL and body canaries. Success JSON contains safe counts and hashes;
failure JSON contains a fixed code, never raw credentials or payload tails.

These are loopback-small checks, not 10k Matrix load, real Gamma/homeserver/Element
interoperability, cross-platform or production acceptance. The focused tests
also reject invalid artifact roots, expired deadlines, an untrusted certificate,
an incomplete Gamma query and public-provider fixture endpoints:

```bash
python3 -m pytest -q -W error tests/unit/test_polymarket_matrix_acceptance.py tests/unit/test_polymarket_matrix_runner_fixtures.py
```

## Structured Logging Acceptance

Run from the repository root with the provisioned dependencies; all endpoints are loopback TLS:

```bash
PYTHONPATH=src:. python3 -m tests.manual.logging_acceptance --relay-path src
PYTHONPATH=src:. python3 -m tests.manual.logging_acceptance --relay-path src --output-dir logging-artifacts
```

Use a new output directory in an existing parent. The optional artifacts contain only scanned
JSONL logs and a safe summary, not fixture payloads or credentials. The runner checks DEBUG/INFO,
file-only engine JSON with empty daemon stderr, per-run append verification, permissions,
phase correlation/timings, uncertain-send ACKs, cold reads, DLQ requeue and restart against
durable state and independent receipts. Each run's newly appended JSONL segment is checked
separately, and restart must preserve the exact previous bytes. It requires normal
SIGTERM exits without forced cleanup. These small checks are not provider or load acceptance.

## Matrix Onboarding PTY Acceptance

Use the main `PYTHONPATH=src python3 -m relay_engine matrix login` and
`PYTHONPATH=src python3 -m relay_engine matrix resume` entries through real PTYs.
`matrix login -c CONFIG [--trust-mode sas|tofu] [--target-id ID]` defaults
to SAS, generates a quoted uint64 decimal-string client ID and derives its paths
from `matrix.base_path` (default `runtime/matrix`, with `matrix: {}` valid).
Verification work uses an isolated private root under `/tmp/`, prepared before the command;
never use repository `runtime/` or operator credentials for agent QA.
`config check` reads local Ready files and binder metadata without SDK/network/database
access or directory creation; missing roots fail. Cold status/queue/DLQ and structural
`matrix lsid` don't read credentials, and lsid includes disabled registered clients.

`matrix resume --client-id ID` follows the saved trust schema: 1 for SAS, 2 for TOFU.
Both encode current trust modes. Explicit conflicts fail before credential changes or
network; SAS failure doesn't fall back to TOFU. Preserve the same identity, token,
pickle key, store and legitimate pins. Resume after only YAML publication failed must
finish publication without another login. Uncertain `login_pending` still forbids blind
re-login. Old Matrix configs and controller version-1 records have no compatibility
reader or migration tool. Pins are store-global. Any persisted
TOFU row for any room blocks public SAS session entry before client authentication and
blocks each coverage check before peer I/O, not just verification of that TOFU room.
Stores without a TOFU baseline still allow legitimate manual local dual-key pins and SDK trust under
the existing policy; v1 doesn't attest that every reused pin came from native SAS.
TOFU authorization can't be reinterpreted as native proof, and choosing a flag isn't proof.
Login allocates the client ID; resume requires it. After Ready, only the client and
minimal target are appended to the selected YAML; routes and Runtime start/reload
remain explicit operator actions. Relative paths use the working directory, not the YAML directory.

### TOFU PTY Runner

The onboarding PTY surface is the main `matrix login` / `matrix resume` CLI
against verified loopback TLS and synthetic accounts, with fixtures explicitly selecting
`--trust-mode tofu`. The TOFU flow retains
TLS verification, exact `whoami`, raw signed device-key validation and encrypted-room
checks. Its first complete observation trusts all current joined-member devices, including
sender-account siblings, and excludes only the exact sender `(user_id, device_id)`.
There is no SAS Request/Start traffic, emoji comparison or peer confirmation. Onboarding
doesn't register accounts, join/create rooms, change encryption, test-send, create/open
an inbox or start Runtime.

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src:. python3 -m tests.manual.matrix_onboard_acceptance
```

The runner checks hidden-password output, passive no-SAS onboarding and persisted baseline
coverage. It interrupts before and after baseline commit, observes `provisioning` and
`verifying` checkpoints respectively, then resumes the retained identity without another
login or replacement crypto database. Repeated ready resume preserves the baseline.
SAS-schema resume with explicit `--trust-mode tofu` must be rejected without network
or credential changes. Plain schema-1 resume follows SAS; it isn't an implicit TOFU conversion.

After onboarding, runtime verification reads each managed Ready file through the real
engine Client factory. Two native peers, including an own-account
sibling, decrypt its encrypted send while sender identity, credentials and crypto database
inode remain unchanged. This explicit handoff isn't an onboarding test-send. It doesn't
replace checks of the default Runtime required-room binding, DLQ settlement or every denial and
malformed-state case; those surfaces are separate below.

### Modern SAS Components And PTY Helpers

The existing [matrix_onboard_sas_flows.py](matrix_onboard_sas_flows.py) provides
`complete_native()` and `interrupted_sas_resume()`, using explicit `--trust-mode sas`.
They're shared PTY helpers. `python3 -m tests.manual.matrix_onboard_acceptance`
uses them for native SAS completion and mode-change refusal alongside its TOFU journeys.
The helpers check completion, interrupted/repeated resume and retained identity/store.
The password cancellation owner test acknowledges received canonical input with an
EOF marker before canceling the pending read. Master-write completion alone does
not mean PTY data has reached that input queue; unread-input flushing cannot cancel
future transport arrivals after terminal ownership is restored.
The [real CLI mode tests](../unit/test_matrix_onboard_cli_modes.py) drive these helpers and
the main CLI through PTYs for default omitted-mode SAS, explicit modes, inferred
v1/v2 resume and conflicts before credential changes or network. Their cold checks cover
invalid flags with usage exit `2`.
[Application mode tests](../application/test_matrix_onboarding_modes.py) and
[store assurance](../application/test_matrix_onboarding_mode_assurance.py) separately define
selection and store-global TOFU guard checks. These are test definitions,
not a new passing result or overall branch acceptance.

In SAS mode, the bot serially sends a timestamped to-device Request to each
pending exact `(user_id, device_id)` and waits for matching Ready with `m.sas.v1` before
native emoji SAS. Native SAS can use either role; simultaneous Starts retain the
lexicographically smaller `(user_id, device_id)` party's Start without replacing a frozen
exchange. Both sides compare all seven emoji and explicitly affirm a match. Trust requires
native commitment/MAC completion, the exact fresh peer/key binding and that comparison,
not signed device keys, a successful send or Done. Native completion and the subsequent
Done exchange are separate stages. Fresh valid existing dual-pin/SDK authorization may
be reused under the no-baseline policy above; it isn't newly attested native proof.
Final fresh signed room-device coverage and physical drain are required before `ready`,
not just login or a confirmation click.
Both onboarding modes include own-account siblings and exclude only the exact sender.
Neither sends room data/group keys, joins/creates rooms, changes encryption, test-sends,
opens an inbox or starts Runtime.

The local [exchange adapter](../../src/relay_engine/infrastructure/matrix_onboarding_exchange.py)
and [flow binding](../../src/relay_engine/infrastructure/matrix_onboarding_flow.py) wrap
Request/Ready/Done around the unchanged provisioned native SDK crypto. This doesn't mean
upstream nio natively supports the modern verification framework. The
[PTY peer fixture](matrix_onboard_peer.py) and
[component peer fixture](../application/matrix_onboarding_peer_fixture.py) manually implement
the control frames around real native cryptographic exchanges. They aren't Element X
clients or evidence of real Element X UI interoperability.

Existing [handshake](../application/test_matrix_onboarding_modern_handshake.py),
[both-role/simultaneous Start](../application/test_matrix_onboarding_modern_roles.py),
[binding](../application/test_matrix_onboarding_modern_binding.py),
[control](../application/test_matrix_onboarding_modern_controls.py),
[resume](../application/test_matrix_onboarding_modern_resume.py) and
[coverage](../application/test_matrix_onboarding_modern_coverage.py) tests define the
component boundaries. Their component results don't replace real-CLI mode tests or final acceptance.

For SAS only, Ready and peer Done waits are currently 30 seconds each; native SAS timers
remain SDK-controlled. Limits request cancellation and physical drain, not hard wall-clock
bounds. Done alone cannot grant trust. Missing, malformed or late Done, or interruption
after legitimate native trust, doesn't revoke persisted pins. Fresh `matrix resume` may reuse
valid existing authorization; changed keys fail closed. Resume retains the same identity but
doesn't persist or replay old handshake transaction IDs; peers still missing authorization
get fresh flow nonces. When network revalidation is required, both modes withdraw
`ready` to `verifying` and publish it again only after successful coverage and physical drain.

Safe SAS `Verification` diagnostics report phase, local/peer origin and an allowlisted
`cancel_code` or `none`. Local timeout isn't peer cancellation; `peer_canceled` requires an
actual bound peer Cancel, while other Matrix/network failures may use safe `Matrix [category]`.
See the [diagnostic tests](../application/test_matrix_onboarding_verification_diagnostics.py).
TOFU doesn't execute SAS phases. Sender/ready console text describes trust and fresh
validation for the retained/selected mode, without claiming every flow used SAS.
`prepare_device()` and `compare_emoji()` prompts run only for pending SAS devices.
A missing client prompt isn't proof of cancellation or fallback. Don't share raw SDK logs,
credentials, full URLs or payloads.

SAS has no legacy direct-start fallback or QR; neither mode implements in-room verification,
cross-signing or key backup, and manual fingerprint trust isn't an onboarding fallback.
SAS requires the user-provisioned `matrix-nio 0.26.0` fixed build at
`f8de51fcc8432616d325a32e00fc0155d4d3c432`; the version alone doesn't prove those fixes
are present. TOFU doesn't execute SAS or depend on those SAS fixes. Pinned dependency
versions stay unchanged, with no install, clone or protocol workaround.

## Matrix TOFU Default Runtime Acceptance

The runtime surface is the real default `run -c CONFIG` CLI with a managed schema-2
Ready file, a trusted loopback Gamma Source and the default Matrix Client, without
an injected session factory or a global credential overlay.

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src:. python3 -m tests.manual.matrix_tofu_runtime_acceptance --relay-path src
```

Its missing-baseline case uses a provisioned sender and pinned receiver but no required
room baseline. The delivery settles as `send_permanent` into an open DLQ record with zero
group-key shares and zero room writes. The valid-baseline case includes a device-less
joined member with an explicit empty device map and requires independent native decryption.
A previously pinned outsider then joins; the next delivery enters the permanent DLQ without
any additional group-key share or room write. Both daemons remain alive and continue
acquisition after the DLQ, then exit `0` after one `SIGTERM`, without forced kill.
Identity, crypto database inode, credentials, durable intake and child module origins are
also checked. The separate manual fingerprint-trust runner above doesn't use a TOFU baseline.

Use isolated `/tmp/` run directories for safe JSON reports, temporary state, TLS files,
caches and evidence; never use repository `runtime/`. Reports contain only counts,
booleans and digests, without secrets or terminal recordings. These descriptions identify
implemented assertions, not a new execution result. Any acceptance claim is tied to the
actual report and selected source/artifact, not historical SAS or manual-trust results.

## Matrix TOFU Focused Tests And Limits

The focused suites cover additional contracts rather than attributing every case to one
acceptance runner:

- `tests/application/test_matrix_onboarding_tofu_resume.py` covers the commit/checkpoint
  gap and refuses baseline relearning from v2 `verifying`/`ready` when the row is missing.
- `tests/application/test_matrix_onboarding_tofu_roster.py` and
  `tests/application/test_matrix_onboarding_tofu_keys.py` cover member/device additions,
  removals, either key changing, committed resume and manual-retrust rejection.
- `tests/application/test_matrix_onboarding_tofu_denials.py` and
  `tests/infrastructure/test_matrix_onboarding_tofu_state.py` cover
  retained identity, uncertain login and existing revoked/ignored/blacklisted/deleted state.
- `tests/infrastructure/test_matrix_room_schema.py`, `test_matrix_room_tofu.py`,
  `test_matrix_room_reads.py` and `test_matrix_room_denials.py` in the same directory cover
  explicit additive migration, immutable/canonical baselines, malformed rows and atomic
  rollback of baseline, pins and SDK trust.
- `tests/application/test_matrix_tofu_runtime_binding.py` and
  `tests/application/test_matrix_tofu_runtime_roster.py` cover scoped default binding,
  unchanged injected-factory kwargs, missing/malformed required baselines, explicit empty
  device maps, partial queries, query failures, signature rejection and unchanged manual policy.
- `tests/infrastructure/test_matrix_room_sends.py` covers frozen-room send refusal after
  roster/device changes or explicit repinning of replacement keys, plus unchanged-room
  decryption and independent manual-room retrust.

Run these separately from the acceptance entry points:

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src:. python3 -m pytest -q \
  tests/application/test_matrix_onboarding_tofu_*.py \
  tests/infrastructure/test_matrix_onboarding_tofu_state.py
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src:. python3 -m pytest -q \
  tests/infrastructure/test_matrix_room_schema.py tests/infrastructure/test_matrix_room_tofu.py \
  tests/infrastructure/test_matrix_room_reads.py tests/infrastructure/test_matrix_room_denials.py \
  tests/infrastructure/test_matrix_room_sends.py
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src:. python3 -m pytest -q \
  tests/application/test_matrix_tofu_runtime_binding.py tests/application/test_matrix_tofu_runtime_roster.py
```

TOFU credentials use `schema_version: 2`; SAS uses schema 1. These versions encode trust
mode, not deprecated compatibility formats. SAS Ready files retain the SAS/manual trust
policy; any baseline already present in the store is still enforced. TOFU intent binds
connection, derived crypto path and exact room through default Runtime; a lower-level
handoff isn't evidence of that binding.
Plain resume follows the saved version without conversion. Existing crypto schema v1
keeps identity version `1` and SDK schema `2`;
onboarding alone explicitly adds the exact room-baseline schema v2 under `owner.lock`.
TOFU baseline, pins and SDK trust commit atomically while the checkpoint is `provisioning`.
V2 `verifying`/`ready` require the committed baseline and refuse relearning if it's missing;
a second fresh exact coverage check plus
physical drain precedes `ready`. Resume, restart, manual trust/retrust and requeue never
expand or rebuild committed room trust. Cleanup preserves fatal-error priority through
physical drain rather than masking a fatal fault with cancellation or an expected error.

TOFU is local first-use trust, not SAS, cross-signing or remote mutual identity proof.
Initial misidentification or a first-observation MITM can pin the wrong keys; signed keys
don't remove that risk. Sharing/send-time observations aren't instant monitoring and don't
promise zero TOCTOU. At-least-once sends can still duplicate after uncertain outcomes.
Credentials aren't a crypto backup, and rolling back old crypto state under the same
device remains unsafe; preserve private paths, stable locks and the current crypto store.

Matrix's same-user
to-device and cross-user preferred in-room recommendations are SHOULD, not MUST. The
SAS component implements exact to-device/device-key SAS only, not in-room or cross-signing.
Adding control frames doesn't prove every cross-account Element X case. Web trust or
cross-signing isn't automatically inherited by the dedicated Python relay device/store.
Live Element X `26.09.1`, real accounts/providers and other platforms haven't been exercised.
Python `>=3.12` is declared; Python `3.12` isn't available in this environment, and actual
interpreter/platform evidence is limited to Python `3.14.7/Linux`.
The original manual fingerprint-trust runner above is a separate scenario and cannot stand
in for onboarding completion. TOFU runners don't prove SAS completion either, and no
load acceptance is claimed by these small scenarios.

## Controller Fixtures And Terminal Evidence

The controller's operator surface is documented in
[notify_bot_ctrl](../../docs/notify-bot-ctrl.md). The following are implemented
test fixtures and assertion definitions, not a report of a new acceptance run.
Keep controller QA separate from the historical Phase 7 and Matrix runner results above.

| Fixture | Isolation and cleanup contract |
| --- | --- |
| [ctrl_command_fixture.py](../application/ctrl_command_fixture.py) | `ControllerCase` uses an owned isolated temporary workspace with a private runtime directory and minimal local config. Select a per-run `/tmp/` parent for agent QA. `invoke()` uses the real source-mode `relay_engine.cli_ctrl` in a subprocess with explicit workspace and a bounded timeout; cleanup removes its owned temporary directory. |
| [ctrl_start_fixture.py](../application/ctrl_start_fixture.py) | `minimal_config()` has no provider bindings. `prepared_launch()` writes controller intent/state for registration/readiness tests. It does not represent a production launch or a provider acceptance configuration; old version-1 records are rejected. |
| [ctrl_gated_fixture.py](../application/ctrl_gated_fixture.py) and [ctrl_gated_child.py](../application/ctrl_gated_child.py) | `gated_start()` replaces only the spawned module with the test child at the OS boundary, retaining the actual controller/Runtime startup path and inherited reservation. An owned AF_UNIX `gate.sock` channel controls registration and interpreter finalization. Cleanup persists a stop request, uses a verified handle when registered, releases gates, closes sockets and requires child exit. |
| [ctrl_stop_fixture.py](../application/ctrl_stop_fixture.py) | `ready_gate()` releases registration with `R`; finalizer entry is `F`, `Q`/`A` proves it remains responsive, and `X` releases it. This distinguishes Runtime stopped/owner release from physical child exit and reservation release. The gated fixture owns final cleanup. |
| [ctrl_foreground_child.py](../application/ctrl_foreground_child.py) and [ctrl_foreground_harness.py](../application/ctrl_foreground_harness.py) | The test-only foreground finalizer waits for `release` on stdin. The attached-run tests use that explicit release before reaping; a controller returning from Runtime cleanup alone cannot release the operation reservation. |
| [ctrl_pty_fixture.py](../application/ctrl_pty_fixture.py) | `controller_pty()` connects all three child descriptors to an owned PTY, optionally selects the foreground harness, requests SIGTERM on cleanup and waits for exit before closing master/slave. Matrix protocol journeys reuse the main-CLI loopback fixtures rather than a controller-specific onboarding entrypoint. |
| [ctrl_terminal_pty.py](../infrastructure/ctrl_terminal_pty.py) and [ctrl_terminal_harness.py](../infrastructure/ctrl_terminal_harness.py) | The real prompt adapter runs at 80/120 columns, accepts resize/key input and emits receipts for canonical mode, echo and event-loop release. Context exit waits/reaps, closes both PTY descriptors and writes raw `.ansi` plus JSON cleanup evidence under `CTRL_T7A_EVIDENCE` or the owned workspace. |
| [ctrl_console_fixture.py](../application/ctrl_console_fixture.py) | `ConsoleProcess` drives the actual source entrypoint, retaining raw PTY streams and canonical/echo/owned-process cleanup receipts. The console tests cover source and packaged entrypoints, session selection, lifecycle, foreground onboarding and private history. |
| [ctrl_console_watch.py](../application/ctrl_console_watch.py) | A test-only bounded inotify subscription observes real file opens before releasing the existing finalizer gate or interrupting wait. It adds no production timing mode or simulated controller behavior and closes its descriptor on exit. |
| [ctrl_hangup_launcher.py](../application/ctrl_hangup_launcher.py) and [ctrl_hangup_fixture.py](../application/ctrl_hangup_fixture.py) | The fixed launcher uses `os.login_tty(0)` before the actual source CLI. Closing the sole PTY master triggers a real kernel hangup; a temporary subreaper owns orphan wait statuses, restores its previous setting, and requires controller/managed-child reaping and descriptor restoration. This is local TTY evidence, not target SSH/logout policy acceptance. |
| [ctrl_acceptance_fixture.py](ctrl_acceptance_fixture.py), [ctrl_acceptance_state.py](ctrl_acceptance_state.py) and [ctrl_acceptance_matrix.py](ctrl_acceptance_matrix.py) | The real reload acceptance commits an explicit historical snapshot and pending event/checkpoint through the public inbox port while the old Runtime is drained in its finalizer. Independent cold SQLite and WAL events prove the fixed production replacement routes the same event; local real Matrix credentials, crypto identity, dual-key pins and SDK trust are compared without a remote login or provider claim. |
| [ctrl_process_fixture.py](../infrastructure/ctrl_process_fixture.py) | `running_child()` uses an owned AF_UNIX socket and actual reserved spawn. It checks detached session/stdin/import/descriptor receipts; cleanup sends the test-only `X` release, closes the channel, waits for the child and checks parent descriptors are restored. |
| [ctrl_log_follow_harness.py](../infrastructure/ctrl_log_follow_harness.py) | The foreground reader uses the production launch-pinned log adapter. [test_ctrl_log_follow.py](../infrastructure/test_ctrl_log_follow.py) sends SIGINT only to the follower, proves the independent writer remains alive, then releases the writer through its owned stdin and reaps it. |

Use a unique per-run directory under `/tmp/` for `TMPDIR`, pytest
basetemp/cache and retained PTY evidence. Give each independent writer its own workspace,
database and output names. Keep temporary metadata and loopback contexts alive until
their children exit; never point these fixtures at operator config, credentials or DBs.
Socket messages and stdin releases above are test cleanup channels, not controller IPC
or operator force-stop commands. Don't remove stable controller/foreground/reservation
or engine owner locks to make cleanup pass.

The real source entrypoint, local lifecycle and foreground onboarding definitions are in
`tests/application/test_ctrl_commands.py`, `test_ctrl_command_lifecycle.py`,
`test_ctrl_attached.py`, `test_ctrl_matrix_forwarding.py`, `test_ctrl_foreground_prompt.py`,
`test_ctrl_start.py`, `test_ctrl_stop.py` and the `test_ctrl_reload*.py` modules there.
Adapter PTY assertions are in `tests/infrastructure/test_ctrl_terminal.py`;
history/privacy and log provenance/follow assertions use `test_ctrl_history.py`,
`test_ctrl_logs.py` and `test_ctrl_log_follow.py` in that directory. These component and
one-shot definitions do not by themselves prove the final integrated REPL journey or
persisted pending-work acceptance. The `test_ctrl_console*.py` modules in `tests/application/`
exercise the actual REPL, including packaged-entrypoint startup, leave/reopen, pending-stop
behavior, foreground prompt privacy, selection changes and concurrent history clear.
[test_ctrl_hangup.py](../application/test_ctrl_hangup.py) separately covers physical
controlling-terminal disconnection, actual controller SIGHUP, recovery of the same live
managed launch and graceful stop through a fresh CLI. It checks terminal/session ownership
before hangup rather than treating ordinary exit/EOF as a terminal-disconnection test.
[test_ctrl_exit_recovery.py](../application/test_ctrl_exit_recovery.py) exercises actual
source commands after an original process exits between observations or after a pending
stop. Its kernel observation tests in `tests/infrastructure/test_ctrl_exit_observation.py`
distinguish reaped absence, unreaped zombies and unavailable evidence without granting a
signal capability. Durable completed exit stays settled across later observation refusal;
unknown orphan wait status is not an unknown lifecycle.
[test_ctrl_acceptance.py](../application/test_ctrl_acceptance.py) separately covers persisted
pending work across physical stop/replacement, immutable historical snapshot/checkpoint
rows and unchanged current local Matrix files. Its empty fanout proves routing progress,
not external delivery. The actual source CLI performs reload; the spawn observer calls
the original fixed-module spawn after requiring old physical exit. It adds no production seam.

Run its focused unittest from the repository root with provisioned dependencies and a
prepared private temporary parent under `/tmp/`:

```bash
PYTHONPATH=src:. python3 -m unittest tests.application.test_ctrl_acceptance -v
```

By default its owned synthetic workspace is removed. To retain evidence, the caller must
provide an existing private parent under `/tmp/` through `CTRL_T8_EVIDENCE`.
Old/replacement children are gracefully stopped and reaped, console contexts restore and
close their PTYs, and the test compares the parent's descriptor baseline. Final controller
QA must bind the actual integrated source and executed evidence; these fixture definitions
do not prefill gate counts or PASS.

Matrix login/resume continues to use the existing hidden canonical-terminal password
input, SAS default, explicit TOFU, retained identity/store and loopback peer fixtures.
The controller forwards to the main CLI using the YAML selected by `config use` or
session `-c`; login allocates an ID, resume requires `--client-id ID`, and identity
mutations require a fully stopped idle instance. There is no separate credential
selection or output-path argument. Don't substitute a manual fingerprint-trust run
for onboarding completion or a TOFU run for SAS evidence.

For terminal deletion verification, use `matrix deleteid "ID"` with a positional ID.
Require proven physical stop and the exclusive root gate shared by all same-root owners,
then exact file/config preview and fresh lowercase `y`. `yes`, `Y`, non-TTY, EOF and
Ctrl-C cancel; there is no `--yes`, force or automatic stop. Verify client/target/route
and worker rate-limit-reference cleanup and per-ID file/lock removal while retaining
the root gate, retired-ID metadata and immutable inbox/history. Interrupted deletion
needs explicit retry and a fresh confirmation; it must never reroute historical work.

Only Python 3.14/Linux has actual executed-environment evidence; the project's minimum
`>=3.12` is unchanged, with Python 3.12 and other platforms unverified. Dependencies,
including `prompt_toolkit==3.0.52` and `wcwidth==0.8.1`, are user-provisioned.
Local detached-session/PTY results cannot establish target SSH logout survival under
systemd-logind `KillUserProcesses` or cgroup cleanup; that target-host acceptance remains
unverified until an authorized host test. For color/layout claims, render the real PTY
through an already provisioned browser terminal and capture it. If tooling is unavailable,
report pixel verification as unverified; raw PTY key/terminal receipts prove behavior,
not images, provider acceptance or an overall repository verdict.
