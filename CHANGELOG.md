# Changelog

从 2026-11-12 起跟踪后续变更。`Unreleased` 下使用 `YYYY-MM-DD` 日期标题，按日期从新到旧排列，
按需使用 `Added`、`Changed`、`Fixed`、`Removed`、`Security` 分类。
条目简明记录已完成的变更及相关兼容性或迁移影响，不记录计划或未经验证的结果，不补造发布版本。

## Unreleased

### 2026-12-03

#### Added

- Added strict positive integer Polymarket `options.event_budget_bytes`, defaulting
  to `500`. Each source derives its shared UTF-8 plaintext budget at startup from
  this value times configured `top_n`; individual parents can borrow unused space.
  This replaces the fixed 6000-byte cap, while serialized-event limits remain
  independent. Default Top 10 digests now have 5000 bytes. No stored-data migration
  is required; remove the new field before rollback to an older binary.
- Added typed, bounded controller and process diagnostics with concrete error codes,
  safe operation/resource context and observed effects. Attached diagnostics extend
  failure JSON without changing legacy exception construction, output streams or
  exit statuses; persisted controller formats remain unchanged.
- CLI and managed-child failures retain audited configuration, storage, delivery
  and Matrix details while preserving existing output channels and exit statuses.
  Configuration reports exclude arbitrary input keys and credential values while
  identifying audited fields and missing environment references.
- Added descriptor-bound local repair plans for eligible missing directories,
  first-use controller initialization and in-place private-mode correction.
  Plans recheck identities and admission locks, retain partial-work receipts and
  refuse unsafe links, lost established locks and existing Matrix identity state.
- Mutable controller entry and console setup offer eligible storage repairs only
  after displaying the failure and exact plan. Terminal input must be an exact
  lowercase `y` line; refusal, EOF, interruption and nonterminal input do not
  authorize changes. Successful repair finishes cleanup before one acquisition
  retry and one original command dispatch.
- Selected database-parent and Matrix-root prerequisites can be repaired before
  controller startup or forwarding, subject to first-use and historical-binding
  checks. Configuration remains pinned across consent and command admission;
  reload validates its candidate before requesting the previous process to stop.
  Settings permissions are checked before constructing the controller session.

#### Changed

- Unknown Polymarket families now prioritize actual Yes prices when every original
  child has confirmed Yes/No structure. Equal prices retain descending 24-hour
  volume, missing-volume-last and original-order ties; mixed or unconfirmed
  originals retain volume ordering. Full questions and classifications are preserved.
  No stored-data migration is required.
- Acquisition can defer event construction until completion, with observed counts
  reported independently of a rendered batch. Deferred source-limit failures leave
  durable events and checkpoints unchanged; completion remains outside the fetch
  deadline and retains cancellation drain and unexpected-fault propagation.
- Updated the Polymarket example and guides for shared budgets, post-shortening
  allocation, provider visibility and configuration rollback requirements.
- Cold controller forwarding resolves explicit or existing saved configuration
  without initializing controller directories, taking operation admission or
  hiding the selected command behind unrelated controller-state damage.
- Readiness, start, stop and recovery reports retain concrete observation blockers,
  freshness measured at the original sample, safe launch-log references and
  observed effects. Storage and unexpected probe failures propagate rather than
  appearing as pending; successful-report defaults and persisted formats remain
  compatible.
- Reload diagnostics distinguish pre-stop validation, stop, post-stop validation
  and replacement stages. Reports preserve safe configuration reasons and the
  first failure while recording only confirmed stop, signal and spawn effects;
  the original shared deadline and explicit recovery requirements are unchanged.
- Updated controller, logging and operating guidance for diagnostic interpretation,
  exact terminal consent, bounded repair scope and first-use Matrix-root creation.

#### Fixed

- Polymarket now shortens every parent title and selected market label before
  allocating shared display space. Original text exceeding the display budget can
  be rescued by valid replacements, and cached titles are allocated against the
  current observation. All successful sibling replacements contribute before
  final limits and parent-local fallback are evaluated. Persisted messages,
  checkpoint format, identities and unchanged-ID suppression remain unchanged.
- Deferred completion recovers only renderer-owned size-limit errors. Unexpected
  service and observer `SourceError` faults propagate with their original identity
  instead of being converted to ordinary polling failures.
- Controller filesystem failures identify missing entries, unsafe metadata, record
  decoding/version problems and the failed publication or cleanup operation.
  Publication reports distinguish completed replacement from unconfirmed durability;
  caller and primary exceptions survive descriptor and history cleanup.
- Descriptor cleanup reports its own failure even when the caller is handling an
  unrelated exception, while retaining exceptions raised inside the owned scope.
- Permission and ownership mismatch summaries show observed and expected octal
  modes or UIDs directly, without changing the underlying typed numeric facts.
- External process-status reports retain safe configuration failures and distinguish
  missing databases or observations, stale/future samples and nonrunning snapshots
  without creating state or changing the existing process fields.
- Ordinary console command recall no longer counts as durable database history for
  first-use directory repair; recorded state, launches, bindings and missing stable
  controller entries retain their recovery restrictions.
- Nested command, console and entrypoint reaping preserve the first owned failure,
  including falsy exceptions, while cleanup-only polling failures remain visible.
- Audited lease, worker-reference, proxy and plugin configuration failures retain
  their safe field selectors. Missing environment references identify the variable
  name, never its value; unrecognized paths and reasons remain unavailable.
- Repaired prerequisite identities transfer from the executor's retained
  descriptors through cleanup and command admission. Replaced directories or
  ancestors stop continuation without a new repair plan or command dispatch.
- Process control distinguishes capability, identity, reservation, spawn, wait,
  signal and terminal failures without inferring process exit from unavailable
  evidence. Foreground and pidfd cleanup preserve the first failure and report
  cleanup-only faults without changing signaling or reservation lifetimes.

### 2026-12-02

#### Added

- Added strict positive integer `sources[].options.llm_summary.max_concurrency`,
  defaulting to `1`; larger values allow bounded parent calls under the existing
  node limit. Rank-ordered rendering, independent fallback and physical drain are
  preserved. No storage migration is needed; remove the field before running an
  older binary that does not support it.
- Added main-CLI Matrix `login`, `resume`, `lsid` and positional-ID `deleteid`,
  with controller forwarding, generated identity registration after Ready,
  retained-session recovery and confirmed cleanup of identity files and YAML references.
- Matrix onboarding target bindings derive their private crypto location from
  the managed root and canonical client ID, including in-memory registration
  drafts that do not yet have credentials.
- Added structured Matrix deletion previews with explicit configuration and root
  scope, strict interactive lowercase `y` confirmation, escaped file/config keys
  and cancellation that retains ownership through physical cleanup.
- Added typed Matrix identity registration interactions that announce the retained
  client ID while reusing canonical terminal input and hidden password handling.
- Added exact Matrix identity file manifests and exclusive terminal cleanup,
  rejecting unsafe aliases and changed files while preserving root coordination
  state and pending-deletion recovery.
- Added private Matrix root ownership leases and a durable identity lifecycle
  ledger. Startup initializes only child storage and coordination files under an
  existing root; generated IDs are reserved before use and never reused after retirement.
- Added source-preserving Matrix registration and removal edits with explicit
  reference cleanup, safe alias rejection and conflict-checked atomic YAML
  publication. Unrelated configuration text and routing history remain intact.
- Added the managed Matrix root configuration and canonical uint64 client ID
  contract, with credential and per-ID crypto paths derived from the root.
  Matrix clients require the root node and reject manual crypto path overrides;
  existing named-ID configurations require conversion before use.
- Added strict integer `polymarket_top10.options.top_n` from 10 through 100, defaulting
  to 10, for the existing events query and complete ranked digest. Tag exclusions
  compose with the configured count. Original text and serialized-event limits,
  v1 checkpoints and ordered-ID identities remain unchanged; changing only the count
  with identical ordered IDs remains suppressed. No stored-data migration is required.
- Native Polymarket polling and streaming automatically share a service-bound,
  128-entry LRU for validated title replacements across sources within each session.
  Exact node and prompt matches render current observation data within its budgets;
  failed or cancelled attempts are not cached. Each session starts cold and discards
  cached titles after completion drain. Direct callers retain optional caching;
  configuration, durable digests and stored formats require no migration.
- Added optional, versioned text presentation with validated HTTPS links and an
  identical plain-text fallback. Presentation survives durable routing and retry;
  unchanged text keeps its previous serialized shape without a database migration.
  Text transformations discard presentation when they change the body.
- Matrix text delivery renders saved presentation as escaped native HTML inside
  the existing encrypted message, retaining its plain-text body and guarded send
  path. Text-only historical messages omit the HTML fields.

#### Changed

- Updated Matrix configuration, bootstrap examples, controller operations and
  recovery guidance for managed identity paths, stopped-instance deletion and
  explicit post-login route configuration.
- Matrix configuration checks and execution resolve private per-client identity
  files, reject retired identities and isolate Matrix secrets from other services.
  Runtime retains Matrix-root and inbox ownership from preflight through physical
  drain; identity deletion requires a proven stopped instance and never stops it.
- Controller records and history use strict version 2, with configuration-only
  selection. Former Matrix configurations and controller records are rejected
  without compatibility readers, automatic migration or durable-history rewrites.
- Updated Polymarket title-shortening documentation for session cache reuse,
  current-observation rendering, failure boundaries and cold-session recovery.
- Polymarket digests use linked, emphasized event titles, compact K/M/B volume,
  displayed/total market counts and emphasized probabilities. Binary Yes/No
  markets omit the Yes label; other selected outcomes retain their names.
  Frozen detail admission and title shortening render both saved representations
  together, preserving selection, checkpoints and historical pending content.

#### Fixed

- Password cancellation regression synchronizes on received canonical input rather
  than PTY master-write acceptance, retaining secret non-echo, terminal restoration
  and fresh-following-input assertions without timing sleeps or retries.
- Controller stop observation reconciles a child that exits or releases its
  reservation while the verified process handle is opening. Physical exit and
  reservation release are both required; unverified identity remains unknown.
- Matrix root context annotations remain deferred on CPython 3.12 and 3.13, so
  type-only configuration imports do not fail module loading.
- Matrix identity CLI dependencies obey the shared CLI boundary: application
  services construct terminal adapters, configuration capture stays in
  infrastructure, and expected error values belong to domain policies.
- Test fixtures use isolated temporary parents instead of the operator `runtime/`
  directory; relative log-file coverage retains a separate working directory and
  configuration directory.
- Matrix YAML cleanup can replay known-ID reference removal after the client
  entry is gone, and captures canonical configuration paths for durable retry
  bindings. Source metadata is checked at the parser boundary.
- Presentation URL validation uses the domain's permitted Pydantic dependency,
  retaining HTTPS, authority and port checks without normalizing stored links.
- Native Polymarket optional-detail parse fallback reports accept parent ordinals through
  100, preserving complete Top N digests in polling and streaming. Report fields and
  checkpoint formats remain unchanged; no data migration is required.
- Polymarket LLM title shortening accepts parent positions through 100, so larger
  rankings no longer fail at position 11. Existing per-parent and byte budgets are unchanged.

#### Removed

- Removed the standalone Matrix onboarding script, controller credential-selection
  commands and global Matrix credential/environment overrides. Login and resume
  are available only through the main CLI and controller forwarding.

#### Security

- Managed Matrix identities authorize only their saved room references. Ambient
  room values cannot redirect delivery, required-room sessions refuse other rooms,
  and Ready checks require the existing crypto ownership lock without recreating it.
- Terminal Matrix deletion rejects identity namespaces that overlap the selected
  configuration, inbox, WAL/SHM files or inbox ownership directory, before creating
  ownership files or presenting a deletion plan.

### 2026-12-01

#### Added

- Added an editable UTF-8 Polymarket prompt resource shipped with the package and
  loaded once at eligible native startup. Edits take effect after restart; missing,
  unreadable, invalid UTF-8 or blank resources reject startup.

#### Changed

- Polymarket title shortening now calls the LLM sequentially for each parent event,
  using `title` and `markets[{id,label}]` in requests and replies. Request-local child
  IDs retain their original integer values and order. Each event has its own timeout
  and expected-failure fallback; the result remains one durable digest notification.
- Title and market-label length budgets now apply to each event's combined code-point
  and UTF-8 totals, allowing shared conditions to move into the parent title. Each
  candidate also checks final rendering limits without discarding successful siblings.
  Checkpoints, deduplication IDs, stored formats and historical delivery text remain
  compatible; no data migration is required.

### 2026-11-30

#### Changed

- Updated agent instructions to default development and testing to dedicated task branches/worktrees
  under `.worktree/` and require GitHub pushes through `gh`-authenticated Git, with all Actions runs
  and jobs successful for the final pushed commit before delivery.

### 2026-11-29

#### Fixed

- Loopback TLS fixtures give independent certificate authorities distinct identities,
  preserving complete-chain verification across supported Python versions.
- Backup path checks classify Python 3.12 symlink loops safely and refuse existing
  destination symlinks without weakening alias or exclusive-creation protections.
- Controller help avoids empty credential-selection groups on Python 3.12/3.13,
  while retaining mutual exclusion for commands with credential options.
- DLQ type-only annotations no longer fail module import on Python 3.12/3.13;
  persisted formats are unchanged.

### 2026-11-28

#### Added

- Added GitHub Actions CI for every branch push, with independent serial pytest
  on CPython 3.12/3.13/3.14 and Ubuntu 24.04 (`fail-fast: false`), plus Ruff/mypy
  once on 3.14. CI resolves project/dev dependencies with the pinned public
  `riches-afk/matrix-nio` repair commit and uses runner-temporary source copies
  to isolate state/caches from operator `runtime/`; the manifest and Python
  3.14/Linux lock remain unchanged.
- Added default-off, strict-boolean root `llm.debug` for complete invocation,
  HTTP-attempt, response and error-chain diagnostics with credential/auth/cookie
  redaction. Runtime reuses its configured JSON sink independently of engine level;
  standalone calls use the same format on stderr. Existing safe errors and historical
  routing snapshots remain unchanged; no stored-data migration is required.
- Added verified-TLS native Polymarket/LLM integration coverage for polling and
  streaming, including compact delivery, classified provider failure and invalid
  reply fallback with preserved durable text, identity and checkpoint progress.
- Added controlling-terminal hangup coverage for detached launch recovery and
  graceful stop with preserved process, run and database identities.
- Added `application.llm.open_llm` as an independent async context manager over the
  shared relay file and LLM credential preflight, without initializing pipeline,
  registry or SQLite resources. Callers complete or cancel and drain their calls
  before context exit.
- Added architecture coverage for OpenAI SDK import forms and injected repository
  violations, plus fresh-process schema/full/cold/LLM loader imports that validate
  configured LLM nodes without the SDK or secret preflight, across import orders.

#### Changed

- Extracted Source option validation from the configuration loader, preserving
  validation order and error paths while sharing the owner with streaming preflight.
- Integrated Polymarket title-shortening guidance into the current configuration,
  logging and operating guides, retaining master's concise documentation policy
  and retired-page removals.
- Integrated controller operations into the current documentation structure,
  retaining concise usage and recovery guidance without retired task reports.
- Extended the existing infrastructure-only SDK import policy to `openai`, including
  its public types; application composition continues to depend on the infrastructure
  owner. Configuration serialization and historical snapshot formats are unchanged.
- Consolidated the independent LLM API, native SDK and lifecycle guidance into existing
  topic guides, covering configuration and credential boundaries, direct-only transport,
  partial replies and retry costs.
  Added a fully commented two-node block to the shared relay example and optional
  blank key names to `.env.example`, without enabling LLM or changing pipeline defaults.

#### Fixed

- Aligned Polymarket shortening with the shared `LlmError` contract, retaining
  code/status diagnostics without inventing SDK attempt or retry metadata.
  Delivery fixtures use supported node options and isolated runtime temporary
  directories, and cancellation coverage retains shutdown grace and physical drain.
- Native source rendering uses the same smaller caller/engine event limit as
  storage. Deferred shortening preserves unrelated timeout and fatal exception
  identity and validates native node references before service acquisition.
- Fixed recovery for managed children that exit between commands, preserving
  confirmed exit state across PID reuse or unavailable observations. Stored
  formats and unknown orphan exit codes remain unchanged.
- Separated Matrix functional fixture budgets from explicit deadline cases,
  preserving production timeout, physical drain and retained-identity semantics.
- LLM cleanup now preserves the first native close failure, including falsy errors,
  while closing every owned resource. Repeated cancellation drains physical close;
  an existing body failure or cancellation retains priority. No storage migration.

### 2026-11-27

#### Added

- Added default-off Polymarket LLM title shortening with explicit named-node
  selection, an independent deadline, one logical call per eligible observation
  and whole-original fallback. Native polling, streaming and Runtime composition
  share borrowed or owned services without changing checkpoint or snapshot formats.
- Added frozen visible rendering slots and bounded strict title-patch validation,
  preserving original ordinals, quotes, admitted detail blocks and durable identities.
  Deferred completion retains source single-flight through physical drain and commit.
- Added safe `summary_shortening_fallback` ERROR reports and rendering, validation,
  lifecycle and durable-delivery regression coverage without changing fetch counters.
- Added SDK-independent single-turn LLM reply/usage values, safe typed errors and
  an asynchronous completion protocol.
- Added optional named LLM nodes to the shared relay configuration, with strict
  schema validation, names-only full configuration checks and an independent
  credential preflight that captures only configured keys. Cold reads remain
  secret/SDK-free; absent/null serialization and historical routing snapshot
  bytes/hashes remain compatible without a storage migration.
- Added an infrastructure-owned native OpenAI SDK text service with reusable
  per-node clients, single-turn requests, SDK retries, queue-inclusive deadlines
  and independent concurrency limits. Parsed replies preserve partial output and
  usable optional usage without inventing totals. Direct TLS verifies certificates,
  ignores ambient proxies and refuses redirects; expected errors and owned SDK/HTTP
  logs exclude provider payloads. Native cleanup retains ownership through close;
  callers must drain business calls before context exit. No storage migration.

- Added the `notify_bot_ctrl` interactive and one-shot entrypoint with fixed
  workspace selections, local preflight, existing CLI forwarding and foreground
  Matrix onboarding. The original `relayctl` entrypoint remains compatible.
- Added managed start, stop, wait, recovery and same-database stop/replacement
  reload using private version-1 records, verified Linux pidfds, exact readiness
  and reservations retained through physical process exit. Observation deadlines
  remain pending; recovery never signals, starts or replays work.
- Added command help, completion, filtered private history and launch-pinned log
  viewing with terminal-control escaping. Normal console exit leaves detached
  work running; `exit --stop` waits for physical exit and reservation release.
- Declared `prompt_toolkit==3.0.52` and added it with `wcwidth==0.8.1` to the
  Python 3.14/Linux lock, preserving existing package versions and artifacts.
- Added controller architecture, real CLI/PTY and durable reload coverage.
  Inbox, snapshot, checkpoint and Matrix identity/trust formats remain unchanged.

#### Changed

- Consolidated `AGENTS.md` guidance, removing duplicated API and operation details
  and making the current architecture explicitly revisable while retaining workflow
  and safety rules.
- Added documentation policy to keep docs concise and current, store task evidence
  under `runtime/`, and prevent transient decisions from becoming permanent
  development restrictions.
- Added `docs/README.md` as the current documentation entry, separating data,
  security and compatibility guarantees from revisable implementation choices.
  Root project guidance now points to this entry.
- Condensed the logging guide around output configuration, privacy, observation
  limits and troubleshooting; operational file examples now use `runtime/`.
- Simplified SOCKS5 guidance to configuration, current binding support and
  credential, DNS, TLS and no-direct-fallback guarantees.
- Consolidated configuration guidance and Polymarket observation, dedup, debug
  and tag-filter semantics, distinguishing supported choices from safety checks.
- Reorganized Matrix guidance around onboarding, SAS/TOFU and manual device trust,
  retained-identity resume and crypto-state recovery, removing historical QA material.
- Reduced the operating runbook to current startup, inspection, DLQ, backup,
  restore and maintenance procedures without historical acceptance requirements.
- Updated root navigation, Matrix anchors and analysis/design template references
  to current documentation, removing retired page links without changing historical
  changelog claims.
- Updated `AGENTS.md` to require automatic local commits as verified task increments
  complete by default, subject to explicit user overrides, restricted to the current
  development branch or worktree without switching branches/worktrees or modifying
  other branches. Development runs only task-relevant tests; the full test suite and
  overall review are reserved together for final verification after development.

#### Removed

- Removed the seven superseded phase documents and the combined Polymarket/Matrix
  decision record after consolidating their current guarantees and operations into
  the topic guides.
- Removed historical architecture-review and test-suite-slimming reports and their
  task-specific validation and evidence instructions; changelog history is retained.

### 2026-11-26

#### Added

- Added a reusable Polymarket canonical tag-ID type and strict, frozen response-tag
  models. Enabled exclusions validate the complete collection before matching IDs;
  an empty policy preserves the legacy bypass of tag validation.
- Added a reusable events-query serializer that preserves caller base pairs and
  appends deterministic repeated `exclude_tag_id` keys without integer conversion
  or imposing Top 10 endpoint policy.
- Polymarket Top 10 acquisition now supports an immutable server exclusion policy,
  rejects entire pages with excluded or malformed enabled tags before optional
  parsing, and renders explicit filtered header/empty text. One-request acquisition,
  checkpoint v1, ordered-ID signatures, revisions, retry identities and pending
  content remain compatible; SQLite restart and both dedup modes are covered.
- Added strict `options.exclude_tag_ids` configuration with canonical string IDs,
  duplicate normalization and YAML alias support. Polling and streaming factories
  forward independent immutable policies; options remain outside routing snapshots
  and hashes. Real config-check subprocess tests cover safe rejection and cold
  database/log paths without resolving secrets or starting acquisition.
- Added a deterministic ten-parent Polymarket integration fixture covering all five generic
  kinds, recovered malformed children and duplicate-ID exclusions. Real verified loopback
  intake, routing and fake delivery assert exact Source/inbox/delivery text equality, original
  order/full titles/counts, one successful durable attempt and no DLQ. Existing contract-owner
  tests now exercise pending-text preservation across restart with price/kind/date-node changes,
  unchanged-ID suppression, v1 changed-list replay, oversized UTF-8 whole-block omission and
  original recovery ordinals after HTTP cleanup. This is synthetic loopback coverage, with no
  provider recognition or interoperability claim and no production behavior change.
- Added the fifth generic Polymarket kind, `numeric_ladder`, with complete bounded question
  grammar, exact Decimal thresholds and literal units/operators. Full-match quantity parsing
  enforces reserved-suffix precedence, proper comma grouping, multiplier attachment and one
  currency/unit marker; ambiguous attached text and ranges remain unknown. All original children
  establish the family independently of quotes/status, using the shared explicit-deadline parser
  for equal semantic windows. Independent numeric/date/category evidence preserves conflicts,
  including duplicate or mixed numeric nodes and negative-risk contradictions.
  Representative selection takes the specified consecutive usable window around the exact
  closest-to-50% quote, preserving nonmonotonic prices, IDs, ordinals and full questions. Zero,
  one or two usable quotes retain numeric classification; no numeric expiration filter is added.
  Direct grammar, quantity, evidence and selection regressions cover these contracts. Existing
  ordered-ID emission, checkpoint v1, stored messages, transport and dependencies are unchanged.
- Added default-off, source-local Polymarket `options.debug`: every successful valid poll,
  including unchanged/empty lists, emits the same summary format with a fresh durable revision ID.
  Debug uses external-ID dedup for this Source even with `content_window`; normal suppression,
  poll cadence, checkpoint v1 and delivery retry idempotency remain unchanged.
- Added deterministic cumulative Polymarket `date_ladder` recognition using bounded occurrence
  questions and explicit absolute deadlines. ISO offset timestamps normalize to UTC; calendar
  dates require trailing UTC or exact description corroboration, with conflicting timezone
  evidence rejected. Recognition retains all original children before selecting the nearest
  three eligible, fully quoted, unexpired nodes. Duplicate instants, mixed scales, inconsistent
  descriptions and negative-risk contradictions remain unknown, including competing category
  labels. An expired recognized ladder remains empty without reviving quotes through fallback.
- Added immutable generic Polymarket parsing evidence and an independent per-market parser.
  It retains every original child ordinal and raw market count, separates structural evidence
  from strict status and complete Decimal quote eligibility, accepts direct or once-encoded
  arrays, normalizes outcome identities, and distinguishes unavailable data from parse defects.
  Malformed child volume only removes ranking metadata; duplicate supplied market IDs are
  retained as exclusion metadata. Direct behavior tests cover recovery and numeric boundaries.

#### Changed

- Updated the tracked Polymarket/Matrix profile with quoted exclusion IDs and a
  reusable YAML options anchor. README, configuration guidance and the Source
  decision record now describe server-filtered Top 10 semantics, complete-page
  validation, exact filtered text, unchanged durable identities and pending
  content, state-preserving rollback and the limits of prior upstream samples.
- `prepare_page(document, *, now, exclude_tag_ids=frozenset())` and
  `classify_event(parent, *, now, parent_title)` now require
  an aware observation time; naive values raise a caller `ValueConstraintError` before provider
  fallback. The Source captures one UTC time per decoded page, and tracked direct callers use
  fixed aware times. Calendar `by` expires at next midnight and `before` at that day's start;
  timestamp `by` includes equality while `before` excludes it. Domain code reads no clock.
- Polymarket compact summaries now use topic-independent `binary`, `categorical`, `date_ladder`,
  `numeric_ladder` and `unknown` selection through the independent parser. Each selected market
  retains its original ordinal, optional ID and one real Decimal quote; unknown summaries show
  complete questions and explicit outcomes ranked by child volume. Categorical evidence covers every original
  child and requires consistent negative-risk membership, unique option labels, exact question
  substitution and conservative description consistency. Missing quotes do not erase structure.
- Coordinated generic fixture and source/durable-delivery coverage replaces retired specialist
  assertions while preserving core validation, safe reporting, original counts, title reservation,
  whole-block byte admission and v1 ID-only emission. Recovered child defects still report once
  per parent after cleanup; malformed ranking volume preserves usable quotes. No checkpoint,
  storage, transport, configuration, dependency or Matrix migration is required; stored content
  is unchanged.
- Reconciled the operational selection, parsing, fallback and test documentation with the completed
  five-kind contract, including empty summaries, unsupported grammar and mixed durable delivery.
  Consolidated this date's entries to describe final behavior; older historical records remain intact.

#### Fixed

- Corrected the Polymarket runtime fallback test's stale dual-sink assumption to
  cover both existing exclusive logger sink choices, retaining attribution, privacy
  and fetch-counter assertions and adding unselected-sink/lifetime checks.
- Identical common child descriptions now preserve categorical, date and numeric families
  when they mention each verified variable once. Missing rules, repeated own spans and
  unexplained differences still prevent recognition; expired date quotes remain omitted.
- Numeric pivot precision now treats every valid Decimal zero representation identically,
  including signed exponent notation, without rejecting quotes or failing page preparation.
- Categorical quote ordering now compares supplied Decimal values directly, preserving
  differences beyond the default arithmetic precision and original API order for true ties.

#### Removed

- Removed sports/nomination selectors, settlement templates, specialty result wrappers and
  recursive optional market schemas. Former sport/election/market-type and ordinal metadata
  are ignored extras; direct header validation is owned by `PolymarketHeader` and quote parsing
  by `parse_parent`. Shared tests use synthetic generic fixtures.

### 2026-11-20

#### Changed

- Adapted the phase-one feature-analysis prompt to relay-engine's execution paths and
  conditional subsystem mechanisms. It now requires working-tree provenance, concrete
  factory and lifecycle tracing, invariant ownership and test-evidence boundaries,
  while keeping analysis separate from solution design and implementation.
- Adapted the phase-two feature-design prompt to relay-engine's layer, durable-state,
  lifecycle and current subsystem contracts. It now requires confirmed phase-one evidence,
  realistic option comparisons, risk-specific verification plans and explicit human decisions,
  while keeping design authoring separate from implementation and execution approval.

### 2026-11-19

#### Changed

- Removed redundant test smoke checks and duplicate proxy-validation scenarios, retaining
  historical snapshot, cold-construction and credential-privacy witnesses. Mutation sampling
  rejected one deletion, preserving independent pipeline error-code and identity checks.
  FIN/reset closure checks now share a parametrized body without losing either
  case; CLI interval checks retain defaults and boundaries rather than repeated ordinary inputs.
  Production code, dependencies, stored formats and existing failing tests are unchanged.
  The scope, retained fault witnesses, measured results and verification limits are recorded
  in `docs/test-suite-slimming.md`.

### 2026-11-16

#### Changed

- Development dependencies now include `pytest-xdist==3.8.0`. Testing guidance documents
  opt-in `python3 -m pytest -n 2 --dist=loadfile` execution with file-grouped workers,
  isolated runtime artifacts and bounded concurrency; plain pytest remains serial by default.
  The Python 3.14/Linux lock adds the plugin and `execnet==2.1.2` with verified wheel hashes,
  preserving all existing package records and runtime requirements.
- Polymarket now defaults to a bounded compact summary instead of the full child-market digest.
  Pure typed classification selects only verified full-game NFL/NBA/CBB moneylines or verified
  Republican nomination candidates, capped at three markets/six options per parent. All ranked
  title bases are reserved before optional blocks; complete plaintext stays within 6000 UTF-8
  bytes and the smaller caller/engine event cap, without byte cuts or partial blocks. Unknown,
  ambiguous, unavailable-primary and over-budget parents retain only rank and title, with no
  volume, link, note or child details; healthy siblings keep compact details.
- The one-request fixed HTTPS query, API parent order, ordered-parent-ID signature, checkpoint v1,
  revisions, external IDs and price-only suppression are unchanged. This is a Source default-policy
  change, not a Matrix adapter change; no configuration change or database migration is required,
  and historical snapshots and stored rows aren't rewritten.

#### Fixed

- Malformed optional Polymarket slug, volume, category/status or market details now recover as
  title-only text for the affected parent instead of rejecting the whole page. Invalid core
  IDs/titles/list structure, duplicate IDs, more than ten parents, invalid JSON and network errors
  remain acquisition failures; title bases alone exceeding a limit still fail without truncation.
- Optional parse fallbacks report at most once per parent/fetch after HTTP cleanup and before
  unchanged-ID suppression. Native composition uses the existing polling telemetry and owned JSON
  writer for ERROR `parent_parse_fallback` / `optional_details_invalid`, with configured source ID
  and parent ordinal only; unbound/custom Sources retain a fixed module ERROR or explicit callback.
  Normal unknown/ambiguous classification isn't a parse ERROR. Fallback reports don't count as
  fetch failures/successes or update last success; normal post-commit `poll_ok` is unchanged.

### 2026-11-15

#### Added

- Polymarket digests group explicitly open child markets and their actual outcome labels under
  parent-event rankings, with two-decimal market-implied percentages and unavailable-price markers.
  Malformed present data rejects mapping without checkpoint advancement; existing size caps reject
  rather than truncate. The query and request count, ordered-parent-ID change trigger, checkpoint v1
  and external IDs remain unchanged. Price/child-only changes trigger no delivery or checkpoint
  advancement, and existing snapshots and stored rows aren't rewritten.
- Retained Matrix credential schema v2 records room-TOFU intent without changing connection
  fields. Guarded explicit conversion preserves the v1 identity and private store while
  withdrawing readiness; ordinary checkpoint writes cannot change credential versions or
  rewind committed progress. Legacy v1 ready files remain recognized.
- Immutable per-room TOFU baselines store the complete joined-user roster and both keys for
  every initial recipient, including sender-account sibling devices. Initialization commits
  the baseline, SDK keys, dual pins and verification atomically; revoked or denied devices,
  key conflicts, repeated initialization and malformed stored baselines fail closed.
- Matrix crypto-state validation recognizes an exact additive room-TOFU schema alongside
  legacy manual stores. Explicit migration is atomic, preserves the existing identity and
  device trust, and is never performed by ordinary state openers; partial or unknown schemas
  remain rejected without repair or key regeneration.
- Real-native Matrix onboarding loopback TLS regressions prove serial whole-room coverage
  with the bot as SAS responder, including same-account siblings and colliding device IDs,
  while excluding the exact sender, deleted devices and departed members. They also cover
  signed-key replacement during Ready, interrupted Ready with stale-control rejection and
  fresh-flow repeat, and retained native dual-pin/SDK trust after canceled or missing Done.
  Fresh resume skips unchanged authorized peers but rejects replacement keys without rebinding
  trust. Engine identity/store retention and passive onboarding boundaries are checked;
  production behavior is unchanged and live-client/provider interoperability is not established.
- Matrix onboarding now performs the modern exact-device to-device Request/Ready/native
  seven-emoji SAS/Done handshake, with a fresh flow ID, timestamped Request, separate scoped
  HTTP transaction IDs and bounded Ready/Done waits. Native SAS can take either role;
  simultaneous Starts use case-sensitive user/device ordering and only a pristine captured
  initiator can retire into a freshly proved responder. No legacy or QR fallback is added.
  Trust still requires explicit emoji affirmation, native commitment/MAC success and fresh
  signed device coverage. Missing Done does not revoke legitimately persisted dual pins;
  same-identity resume rechecks them. Room/key-sharing, exact-peer and physical-drain
  boundaries are unchanged. Real-native loopback TLS/PTY regressions cover the flow;
  live Element X/account/provider interoperability remains unverified.
  Protocol helpers defer typing-only annotation references, and malformed Done diagnostics
  retain the completion phase without revoking already proven native trust.
- Canonical strict, frozen to-device Request/Ready/Done content models provide the Matrix
  onboarding wire-permission foundation. These three event types reuse the existing task-owned,
  exact-peer/device and separate verification/HTTP transaction checks; malformed/extra fields,
  wildcard or additional recipients and noncanonical endpoints remain denied. Request/Ready
  preserve nonempty advertised method names, including QR or unknown names, without implementing
  negotiation or QR. Loopback TLS regressions cover admission and denial; the active driver stays
  legacy direct-start, with no modern handshake activation or live-provider compatibility claim.
- Matrix onboarding transport permits native direct-start SAS Start messages only inside the
  existing task-owned, exact-user/device and SAS/HTTP transaction scope. Strict payload parsing
  rejects malformed Starts; wildcard or extra recipients, room sends, group-key traffic and
  unsupported modern request/ready/done remain denied.
- Native SAS initiation captures a proof against the exact fresh signed peer and unchanged
  cached device before returning an unsent Start. Trust still requires the displayed affirmative
  decision and completed native MAC exchange; decimal-only negotiation and replaced native
  device objects cannot authorize an emoji prompt or trust.
- Native SAS foundation optionally binds an explicit flow transaction ID at construction,
  rejecting existing native or proof IDs without replacement. A guarded issuer primitive can
  consume and retire only the sole live, pristine Start-only initiator for its exact peer,
  leaving outgoing messages and stored trust untouched. A same-flow native responder requires
  a distinct captured proof, fresh prompt, human affirmation and native MAC completion.
  Role-transition authorization remains the caller's responsibility; the legacy driver is
  unchanged and modern request/ready/done or live-client interoperability is not enabled.

#### Changed

- Operator logging guides and loopback acceptance instructions now document file-only sink
  selection, idle-recovery DEBUG severity and diagnostic-specific fields and limits, while
  preserving historical verification records.
- Configured `engine.log_file` now selects file-only engine JSONL output for reports,
  phases, metrics and diagnostics, overriding stderr and supplied streams without console
  fallback on file failures. No-file stream behavior, safe opening, append, permissions,
  failure counters and physical drain are preserved. Logging acceptance reads each run's
  appended file slice and requires empty daemon stdout/stderr.
- Zero-effect `recover_expired_claims` reports now use `DEBUG` instead of `INFO`, while
  positive recoveries remain `WARNING`. Repository outcome collection and telemetry counters
  are unchanged. Logging acceptance distinguishes diagnostics from repository DEBUG reports,
  retaining strict diagnostic validation and privacy scans.
- Matrix onboarding documentation now reflects the implemented default-SAS/explicit-TOFU
  selector, version-bound resume, explicit one-way migration, updated application signatures
  and store-wide TOFU assurance guard. Operator and fixture guidance keeps both trust models,
  required-room Runtime behavior and their independent evidence boundaries distinct.
- Matrix onboarding exposes `--trust-mode {sas,tofu}`: fresh state defaults to native SAS
  with existing credential schema v1; explicit TOFU uses v2. Mode-free resume follows the
  retained version. Explicit mode conflicts fail before credential changes or network;
  only `--resume --migrate-tofu` converts v1 to v2 while retaining the exact connection,
  identity and crypto store. Redundant v2 migration revalidates its unchanged baseline.
  SAS completion uses its existing native verification service, without TOFU's whole-session
  HTTP deadline or automatic fallback. No persisted field or schema version is added.
- Matrix operator guides, API references and test instructions now document first-use TOFU,
  explicit legacy conversion, required-room runtime binding and immutable recovery. PTY/handoff,
  default Runtime/DLQ and legacy/manual acceptance scopes are separated, with first-contact,
  TOCTOU and unverified live-provider limits retained.
- Default Matrix onboarding now uses one-time full-room TOFU instead of emoji SAS. New v2
  credentials remain provisioning until the immutable roster and all device trust commit;
  fresh exact revalidation and physical drain precede ready. Explicit legacy conversion uses
  `--resume --migrate-tofu`, never relogs in or resets keys, and cannot replace committed
  trust. Expected checkpoint failures cannot hide unexpected cleanup faults, including falsy
  fatal exceptions; standalone SAS components remain independent of the default flow.
- Onboarding guides describe the modern to-device flow, native role arbitration, safe phase
  diagnostics, separate 30-second Ready/Done waits and retained-trust resume semantics.
  They distinguish test-only control adapters and native cryptographic evidence from
  unverified live Element X/provider interoperability, and preserve operational path,
  manual-trust and crypto-state recovery boundaries.
- Matrix onboarding now initiates direct-start emoji SAS serially for every pending room-member
  device, including the sender account's sibling devices and excluding only the exact sender.
  Locally captured transactions are bound before sending or syncing; unsolicited peer Starts
  cannot replace them. Freshly authorized devices are skipped, explicit resume retains the same
  identity and completed trust, and ready still requires final fresh device coverage.
- Operator guides and loopback PTY instructions now describe accepting the bot's direct-start
  SAS and comparing all seven emoji. They retain the deprecated legacy protocol boundary,
  unsupported modern request/ready/done and unverified live Element/provider interoperability.

#### Fixed

- Polymarket accepts positive integer polling intervals and either supported inbox dedup
  policy instead of forcing hourly polling and external-ID-only dedup. Existing defaults,
  revision IDs, checkpoints and snapshots remain unchanged. Opt-in content-window dedup
  retains its weak receipt-time-bucket semantics, including possible same-bucket A-B-A
  suppression with checkpoint advancement; existing stored dedup keys are not rewritten.
- WebSocket reconnect caps accept positive integers above 60 seconds across configuration,
  execution settings and stream policy. The default remains 60 seconds and the existing
  supervisor still bounds final jittered delay by the selected cap. Configuration guides
  distinguish tunable choices from validity, unsupported-capability and safety checks.
- Schema-v2 Matrix credentials retain a private, connection/store/room-scoped required
  baseline binding through the default Runtime and session factory. Missing or malformed
  trust cannot fall back to manual pins: attempts fail permanently into DLQ before sharing,
  while Runtime continues. Configurations, environment names, snapshots and injected-factory
  keywords are unchanged; legacy/manual rooms retain their policy. Complete empty device maps
  are accepted only for frozen TOFU rosters, without relaxing failed or incomplete queries.
- Matrix sends compare fresh signed room membership, recipient identities and both keys
  against any frozen TOFU baseline before applying the device-query response or sharing
  group keys. Already-pinned additions, observed removals and manually re-pinned replacement
  keys fail permanently; rooms without a TOFU baseline retain independent manual trust.
- Matrix onboarding verification diagnostics distinguish native local timeout, actual peer
  cancellation, local protocol cancellation and missing native state, including same-account
  devices. Safe CLI diagnostics report the verification phase, origin and only allowlisted
  cancellation codes, never peer reason text or arbitrary codes. Native cancellation messages
  drain before failure is reported; existing trust/proof and retained-session behavior remain
  unchanged. Unsupported request/ready/done guidance now appears only for unsupported events.

#### Security

- Public SAS sessions and coverage reject any persisted room-TOFU baseline in the crypto
  store before peer observation or authorization, including another room's baseline and a
  counterfeit v1 credential file. The read-only guard preserves pins and baselines, does not
  migrate or create stores, and leaves legitimate v1/manual trust without TOFU rows usable.

### 2026-11-14

#### Added

- Versioned private Matrix onboarding state retains one login identity through explicit
  login-pending, authenticated, provisioning, verifying and ready phases. Credentials use
  effective-owner-only directories/files, a stable exclusive sibling lock and durable atomic
  replacement outside the crypto directory; corrupt state and identity rebinding fail closed.
  Existing-only runtime readers reject unfinished onboarding without creating files.
- Matrix onboarding target selection derives the enabled `matrix_e2ee` client from an explicit
  target or the unique available target, with an injected choice for multiple candidates.
  Selection rejects ambiguous IDs and invalid bindings without resolving secrets, discovering
  plugins, loading the SDK or opening storage; existing Matrix operator selection is unchanged.
- Separate onboarding transports allow unauthenticated nio discovery and explicitly confirmed
  password login without crypto initialization, plus task-scoped passive SAS messages bound to
  one peer/device and both transaction IDs. TLS verification, explicit SOCKS5 remote DNS,
  no retries/redirects and physical close remain enforced; room mutations and group-key sharing
  are denied without widening the production send policy.
- A bounded test-only Matrix onboarding TLS fixture supports delegated discovery, synthetic
  dedicated-device password login, lost acknowledgements and targeted native SAS relay.
  Real SDK tests cover both confirmation orders and characterize request/ready/done as unknown
  events in the supplied SDK; loopback evidence does not establish live-client interoperability.
- Onboarding-only SAS proof correlation covers both native SDK verification callback orders.
  A live transaction, exact displayed affirmative decision, authenticated fresh signed peer keys
  and completed SAS jointly authorize one atomic device-key/pin/trust write. Replay, stale keys,
  missing expected-device MAC evidence and persistence failure cannot grant trust; ordinary
  production verification and manual dual-fingerprint pinning keep their existing guards.
- `run --matrix-credentials FILE` consumes ready onboarding credentials through the selected
  configuration's environment-reference names and a process-local read-only overlay. Binding,
  crypto-path and conflicting environment/alias checks precede full configuration validation.
  No environment, YAML, routing snapshot or crypto state is rewritten; environment-only run,
  injected session factories, names-only checks and cold inspection remain independent.
- Retained Matrix login orchestration confirms discovered HTTPS origins before requesting a
  password, then durably records the dedicated device/token and one high-entropy pickle key
  before engine provisioning. Explicit resume reuses the same complete store after uncertain
  upload and withdraws ready during revalidation; uncertain login or damaged local crypto fails
  closed without relogin or key regeneration. Login/provision alone never publishes ready.
- Passive emoji verification keeps native sync/MAC processing active during asynchronous human
  input, scopes each intended peer transaction and uses native confirmation/cancellation APIs.
  Fresh signed coverage includes own-account sibling devices, detects additions and key changes,
  and excludes only the exact sender or absent devices. Completed trust survives interruption;
  first unexpected faults and physical-drain ownership survive repeated cancellation.
- Matrix onboarding terminal input uses cancellable canonical POSIX reads without blocked
  worker threads. Password reads suppress echo, reject non-TTY fallback, restore descriptor and
  terminal flags, and discard partial secrets; origin consent and target choice stay explicit.
- `scripts/matrix_onboard.py` composes the retained login and native per-device verification
  under one private credential lock, publishing ready only after fresh coverage and physical
  drain. Cold help, target choice, safe failures and signal-driven interruption are covered by
  real PTY tests; queued native SAS events outside an intended session are discarded before
  SDK verification, preserving trust guards during interrupted-session resume.
  A separate loopback acceptance verifies same-store encrypted engine handoff without onboarding
  sending room data, creating inbox storage or starting the pipeline.
- Optional runtime `engine.log_file` adds UTF-8 append-only JSONL output alongside existing
  stderr, sharing `engine.log_level` and identical safe records. Default/null preserves the
  previous engine serialization; routing snapshot bytes/hashes and SQLite formats are unchanged.
  New files use `0600`; unsafe endpoints and active DB/owner artifacts are rejected before
  pipeline admission. File I/O stays offloop and physically drains through repeated cancellation;
  injected streams remain caller-owned, and cold/configuration commands do not open log files.
  Added focused schema, CLI, tee/level, path-safety, ownership and cancellation regression coverage.
- Pure routing and processor evaluation can return ordered, metadata-only decision traces,
  capped at 256 entries per evaluation with omitted-decision counts. Disabled tracing allocates
  no trace buffer; full processing and fan-out continue after the trace budget is exhausted.
  Legacy return types, expected-error identity, cancellation and route isolation are preserved;
  traces contain no payloads, destinations, callbacks, clocks or I/O.
- Typed diagnostic phase records and a synchronous no-I/O observer support occurrence timestamps,
  run IDs and an independent 1024-record DEBUG buffer with separate drop accounting. A no-op
  observer supports the disabled path; bounded ID normalization omits unsupported identifiers
  without narrowing existing configuration acceptance or retaining payloads and private state.
- Runtime emits real DEBUG lifecycle observations through the existing isolated JSON writer,
  with explicit safe fields and a 4096-byte encoded-record ceiling. Disabled DEBUG skips
  collection and formatting; final records physically drain before file and owner release.
  A separate diagnostic-drop metric complements existing outcome and logging-failure counts;
  supplied session factories retain their existing keyword contract.

- Optional acquisition observers trace HTTP fetches, stream advances, backpressure, reconnect
  attempts and admission/commit counts without exposing upstream IDs, payloads or checkpoints.
  Normal commit returns alone produce inserted/duplicate observations; cancellation retains
  uncertainty. Existing source reports now include available backlog and reconnect-delay values.

- Routing workers and the explicit routing opener accept an optional diagnostic observer.
  DEBUG records explain historical snapshot validation, bounded processor/route decisions,
  whole-evaluation timing, requested fan-out and normal storage-call acknowledgements.
  Omitted trace counts never mean skipped execution; cancelled persistence emits no ACK,
  and disabled diagnostics retain legacy dispatch without trace metadata or diagnostic clocks.

- Delivery dispatchers and the explicit delivery opener accept optional DEBUG observations for
  admission, exact claims, physical send completion, settlement requests/ACKs, release and lease
  recovery. False CAS results remain not-applied; timeout and cancellation do not imply remote
  success or settlement. Diagnostics preserve permits/drain and existing INFO counts, and do
  not infer retry schedules, DLQ creation, provider status or remote IDs from boolean ACKs.

- Runtime lifecycle observations include accepted configuration/preflight, measured session
  entry, cleanup and drain, with fixed fatal reasons and unchanged first-error identity.
  Optional polling lifecycle observations cover admission close, shared-grace expiry and
  cancellation requests. Retention and metric probes report measured normal-return facts;
  early configuration/preflight failures remain outside the configured logger lifecycle.

- Shared HTTP/WSS composition forwards one optional diagnostic observer to acquisition,
  routing, delivery and polling lifecycle owners. Default Runtime now uses this complete
  DEBUG path; explicit openers retain caller-owned execution/output, unchanged historical
  snapshots and inert context entry without acquiring configured log files.

- A test-only loopback TLS logging acceptance runner exercises the real CLI with DEBUG/INFO,
  controlled uncertain sends, cold inspection, requeue and restart. It reconciles durable
  attempts with independent sink receipts and checks exact file/stderr tee, append, permissions,
  run/delivery correlation, measured stages and private-value exclusion. Dedicated negative
  tests reject missing/duplicate ACKs, invented success/status detail and unsafe output.

- Added an operator logging guide and documentation links covering file/level configuration,
  phase-specific DEBUG and ACK meanings, timing, privacy, bounded-buffer drops and disk usage.
  The manual-test entry documents the small real-CLI loopback logging acceptance runner.

#### Changed

- Matrix user guidance documents retained onboarding phases, ready-only run credentials,
  direct-start SAS compatibility and independent manual operator recovery. The profile now
  explicitly places inbox and crypto state under `runtime/`; existing configurations, default
  wire values and historical snapshots are not migrated. The manual guide distinguishes real
  onboarding PTY/same-store handoff acceptance from the existing fingerprint-trust runner.

#### Fixed

- Interrupted Matrix onboarding can resume after a formerly relevant peer leaves the room or
  deletes its device while a late native SAS MAC remains queued. Preselection events are
  discarded before key prefetch without granting trust; active-session freshness failures and
  unsupported modern verification still propagate, and the retained identity/store is reused.

### 2026-11-13

#### Added

- 新增顶层 `network.proxy` 全局 SOCKS5 配置，覆盖 HTTP JSON、Polymarket、WSS、Matrix 加密投递和联网运维；
  支持无认证或成对环境变量认证，目标 DNS 由代理解析，保持 TLS、E2EE、限额、单次请求和物理 drain，失败不回退直连。
  代理配置与秘密不进入历史 routing snapshot，未配置时保留原有行为，不需要 SQLite 迁移。
  HTTP 采集通过公开 HTTPX/HTTPcore/PythonSocks API 桥接标准库 streams，处理合法 TCP 分片，
  将协商 EOF、拒绝和认证失败映射为安全 `SourceError`；连接、协商、socket 接管与 TLS 共用 connect 预算，
  不改变 `SourceRunner` / `PollingTasks`，未配置代理时仍使用默认 HTTPX transport。
- 启用全局代理时，在网络、运行任务和 SQLite 之前拒绝 enabled Apprise、不支持的网络插件、supplied execution registry
  与显式 `Runtime.session_factory`，避免未受控传输绕过策略；Matrix 离线 inspect/untrust 不增加代理凭证要求。
  声明 `httpx>=0.28.1,<0.29`、公开桥接兼容边界 `httpcore==1.0.9`、`python-socks[asyncio]==3.2.1` 与 `aiohttp-socks==0.12.0`；
  不依赖 HTTPX SOCKS extra 或 `socksio`，工具生成的锁文件原样保留全部既有记录；既有 Matrix 依赖不变，
  未安装、卸载或升级运行环境包。
- 新增有界 loopback SOCKS5/TLS 测试设施与全局代理回归用例：覆盖合法 TCP 分片、协商 EOF/拒绝/认证失败、单次尝试、
  远端 DNS、禁止直连回退、TLS、握手超时、重复取消、清理错误传播和秘密脱敏；包含下一次显式轮询 tick 的恢复，
  以及真实 CLI WSS 到 Matrix 的独立解密与 durable settlement 场景，不代表实网或跨平台验收。
- 声明 `matrix-nio[e2e]==0.26.0` 与 `vodozemac==0.10.0` 加密依赖，并用 pip 更新 Python 3.14/Linux 锁文件；
  保留全部既有锁记录，不安装或升级运行环境依赖。依赖可用性不代表实网验收通过。
- 新增 Matrix 环境引用配置、不可变连接/消息值和 encrypted-only session port，保持 `destination.url_env` wire format；
  本地校验拒绝非 HTTPS homeserver、非法 room ID、空 token 和过短 pickle key，秘密与 payload 不进入值对象 repr。
- 新增 text-only `MatrixClient` 与 factory：构造、目标预检和未使用关闭不打开 SDK/store/network，首次发送才创建 session；
  固定已解析连接、串行发送，并以 durable delivery ID 派生稳定 transaction ID，取消和关闭保持物理 drain。
- 新增 `polymarket_top10` 来源：每次只读取 Gamma 的一页 parent events，按返回的 `volume24hr` 降序榜单生成完整摘要；
  仅有序 event IDs 变化时产生新 occurrence，与版本化 checkpoint 一同提交，支持 A-B-A、空榜和 metadata-only 抑制。
  保留 HTTPS 校验、响应/event 限额和无隐藏重试/重定向策略，不以发送成功代替 durable intake baseline。
- 将 `polymarket_top10` 接入 polling 与 streaming 默认组合入口及 schema-only registry，要求 3600 秒 interval 和 external-ID dedup；
  复用既有延迟首轮调度及 SQLite checkpoint 原子事务，重启后保留未投递摘要并抑制相同榜单，不修改 inbox schema 或历史 snapshot 格式。
- 新增有界 Matrix loopback TLS 测试服务及独立 nio receiver，使用真实 signed keys、Olm sharing 和 Megolm 解密验证协议与重启；
  包含部分 sharing、设备变化、TLS、响应错误和 teardown 控制，不作为真实 homeserver 或生产投递验收。
- 为 `matrix_e2ee` 注册 text-only 配置 schema，配置检查仅验证五个连接/秘密环境变量名称，并执行严格 lease margin；
  `url_env` 目标格式、既有 snapshot bytes/hash 和冷 DLQ 读取契约保持不变，配置检查不加载 Matrix SDK 或打开存储。
- 新增独立 fresh Matrix device-key 认证：要求精确用户集合、完整双密钥、支持算法和原始完整 signed JSON 的 self-signature；
  不以 SDK 缓存或字段投影替代认证，拒绝 missing/extra users、空设备图和损坏编码，认证本身不授予设备信任。
- 新增 task-scoped Matrix SDK/HTTP/SQL logging scope，隐藏 owned operation 的敏感 SDK 输出，保留应用日志、
  其他 task 的 SDK 日志和原有 logger 配置；完整 SDK 操作及物理 cleanup 必须由调用者包在 scope 内。
- 新增独立 0700/0600 Matrix crypto state，使用稳定 inode 的排他锁、existing-only schema/account/pickle 验证和 WAL/FULL；
  运行时拒绝缺失、损坏、未知或身份不匹配的状态，不重建密钥，SQL 物理关闭后才释放锁。
  双指纹 pins 与 SDK trust 原子提交；变更 peer keys 仅能在显式撤销后经人工重新确认再授权，后台 key-query 不得替换 pins。
- 新增 nio public-send 受控出口：只接受当前 task 的一次性 room/transaction/session 授权及严格 Megolm envelope，
  禁止明文 room mutation、未授权 key-sharing recipients、重定向、proxy 和 SDK/aiohttp 隐藏重试；
  key upload 在 HTTP 前执行 durable-save callback，正数网络预算不被 full-sync 的零 timeout 覆盖，关闭保留首个取消并物理 drain。
- 实现 `NioMatrixSession`：每次从 existing-only state 开始，上传前比对远端自身身份，重新获取一致的完整成员/签名设备证据，
  验证 durable 双指纹与 SDK trust 后顺序分享新 Megolm key，精确覆盖所有接收设备才允许一次密文投递。
  保留稳定 delivery transaction，发送后不确定结果为 `unknown`；重启不更换设备身份，失败 cleanup 保留资源并在关闭时继续 drain。
- 将可执行 `matrix_e2ee` 与 Apprise 一同接入默认 runtime registry，首次 send 才导入并创建 Nio session；
  runtime 预检和历史 DLQ requeue 仍不打开 crypto state 或网络，供应 registry 缺失 factory 时不回退或重定向。
- 新增 Matrix 短流程运维资源 owner，统一 bootstrap/绑定 SDK 的超时、敏感日志作用域及 HTTP→SQL→lock cleanup；
  重复取消时保持物理 drain，并在 cleanup 也失败时保留首个 falsy fatal 的原始身份。
- 新增 `matrix provision / inspect / devices / trust / untrust`：使用专用 device token，远端证明当前 device 尚未发布后才创建本地身份，
  不确定上传仅能显式 `--resume` 重用既有身份；查询 candidate 不授信，trust 必须逐设备核对 Ed25519 与 Curve25519。
  inspect/untrust 离线工作且无需 target，忽略无关配置凭证；输出仅含安全公共身份/状态，所有运维动作都不发送 room data 或 group keys。
- 新增有界 Polymarket→Matrix real-CLI 验收 runner：使用默认 Matrix client、真实 Olm/Megolm receiver 和受控 Gamma TLS，
  覆盖 metadata/重启抑制、A-B-A、未知 ACK 重试、未信任设备 DLQ、显式授权/requeue、历史与来源审计；支持源码与解包 wheel。
  仅测试 Source 使用一秒 interval，不修改生产小时策略，也不代表实网或 Matrix 负载验收。
- 新增独立 Polymarket/Matrix 配置、六项空白环境引用、专用运行手册与设计决策，保留旧示例及其 canonical hash；
  说明人工双指纹授权、持久 pickle key、首轮小时延迟、unknown/DLQ、实网验证边界和 crypto state 禁止回滚的恢复约束。
  运行手册提供已实现的源码/解包 wheel real-CLI 验收入口，并将执行证据与历史批准、生产互通明确区分。

#### Changed

- `network.proxy.enabled` 默认 `false`，仅显式 `true` 才启用引擎全局 SOCKS5；旧的仅配置 `url` 的操作配置
  须补上 `enabled: true` 才能继续使用代理。关闭时仍要求 `url` 并保留端点格式与认证引用配对校验，
  但不检查代理环境名称存在性、不读取代理凭证值，也不施加代理专用的 Apprise、execution registry 与 `Runtime.session_factory` 限制。
  关闭或未配置时保持原有网络行为，不新增对第三方 SDK 环境代理行为的保证；启用后的远端 DNS、TLS、E2EE、禁止直连回退，
  以及离线 Matrix 运维、历史 snapshot 与 `route_config_hash` 契约不变，无需 SQLite 迁移。
- 将 Matrix infrastructure 直接使用的 `aiohttp==3.14.5`、`peewee==3.19.0`、`yarl==1.25.1` 声明为固定依赖，
  使安装约束匹配受控 transport/store 的已验证 API 与版本边界；重新解析后的锁图不变，不安装或升级环境包。
- Matrix room ID 校验同时接受安全的 `!opaque:server` 与 room version 12 的无域名 hash 格式，保持原值和单 path segment 编码；
  拒绝超长 UTF-8、别名、URL、控制字符和路径注入，不为此查询或推测 room version。

#### Fixed

- Matrix loopback fixture 按 user/device/HTTP endpoint/transaction 作用域去重，避免不同 device 的请求被误合并；
  token refresh 不改变同一 device 的去重范围，已 drain 的队列不解除全局 transaction 上限。
- Matrix 429 同时保留有效 numeric `Retry-After` 与标准 JSON `retry_after_ms`，以前者优先并统一成秒交给 engine；
  非法、缺失和溢出 hint 不泄露原始响应，也不触发 SDK 内部重试。
- Matrix facade 不再以随后到达的取消覆盖已经完成的 unexpected fatal，保留首个失败的原始身份，即使该异常为 falsy；
  取消先发生时的迟到错误、已知发送失败和关闭 drain 语义保持不变。

#### Security

- 将 `nio` / `vodozemac` 限定为 infrastructure-only 依赖，并将 Peewee 纳入存储 API 边界；
  新增 root/relative/nested import 与全树注入检查，保留既有 Apprise/HTTPX/WebSocket 允许路径和 source-to-client 拒绝规则。

### 2026-11-12

#### Added

- 建立按日期记录的前向变更日志，将既有历史记录原样保留在 `Pre-Tracking Baseline`，与后续更新分开。
- 在 `AGENTS.md` 中加入变更日志入口和实质性任务须同步更新 `CHANGELOG.md` 的规则，明确记录范围、微小编辑豁免及记录要求。

#### Changed

- 将 `README.md` 重组为面向使用者的项目介绍，集中说明适用场景、当前能力、使用要求、安全快速开始、命令与文档入口；
  移除重复的架构/API 细节、阶段审查与临时交付记录，不改变运行行为。

## Pre-Tracking Baseline

以下原有历史记录原样保留，不是 2026-11-12 新增的能力或变更，也不代表本次进行了新的 QA。

本节汇总已实现的消息转发能力与兼容性边界，不代表已发布版本、tag 或发布批准。
Phase 8 已建立架构追踪矩阵和运行手册，主执行者 source/wheel/manual/full-load QA **PASS**，
reviewed candidate 的唯一串行独立 gate 已 **APPROVE / HIGH，无 blockers**。批准只绑定
`c9205c4661005da102c030d2daea7cbf855de815` 的 reviewed bytes，不覆盖本次新文档或新 wheel。
最终交付遵守下方外部 ledger 绑定契约，不从 candidate PASS 预填新最终工件结果。
本阶段新增两项已批准的 test-only coverage，不引入生产行为变更；生产源码、运行配置、
依赖、lock、版本、migration 与 wire/canonical hashes 保持不变。
当前结果由本阶段 execution ledger 归属，不继承历史 ADR 的 PASS 或独立批准。

### Added

- SQLite Durable Inbox with atomic event-batch/checkpoint commits, source-scoped
  external-ID deduplication and recovery from persisted work rather than memory signals.
  Canonical-hash-validated historical routing snapshots are immutable and remain
  bound to ingested events. See the storage contract.
- Pure routing with six processors: `keyword_filter`, `json_field_filter`,
  `text_replace`, `json_to_text`, `text_prefix` and `json_compact`.
  Whole-event fan-out and the `routed` transition commit atomically; historical
  rules never fall back to current rules. See the routing contract.
- Independent per-target claims, lease/token CAS, retry budgets and lifetime attempt
  history, plus separate routing/delivery DLQ records. `dlq list`, `dlq show` and
  `dlq requeue` support safe inspection and historical-binding checks; requeue itself
  sends nothing and doesn't resend succeeded siblings.
  See the delivery contract.
- TLS-verified HTTPS polling through `application.polling.open_polling`, with
  interval scheduling, one-page fetches, atomic cursor persistence and backlog gating.
  See the polling contract.
- TLS-verified WSS and mixed HTTP/WS acquisition through
  `application.streaming.open_streaming`, sharing one storage set, Router and Dispatcher.
  Streaming commits each admitted batch before advancing; its supervisor owns reconnects.
  See the streaming contract.
- Foreground `application.runtime.Runtime` and `relayctl run -c PATH`, with
  preflight, acquisition, routing, dispatch and physical shutdown drain. CLI bootstrap
  owns foreground signals; direct API callers retain task/signal ownership.
  `PYTHONPATH=src python3 -m relay_engine` exposes the same command surface from source.
- Cold `status -c PATH`, `health -c PATH`, `queue list -c PATH --limit 50` and
  DLQ reads use existing-only, read-only SQLite without plugins, SDKs or secrets.
  `status` succeeds on a valid DB read; `health` additionally requires verified
  `running`, inclusive heartbeat age `0..15s` and a successful read-only DB probe.
- Explicit `db migrate -c PATH` and SQLite Online Backup via
  `db backup -c PATH --output DEST`, including backup under an active Runtime owner.
- Cooperative Linux ownership, provenance-checked event-loop heartbeats, scoped
  stderr JSON logs and fixed process-observed aggregate counts, separate from SQL gauges.
- Hourly retention protects active children, open family DLQ and unfinished history;
  all DLQ markers, historical snapshots and checkpoints remain retained.
  See the Runtime and operations contract.
- Test-only [loopback fixtures](tests/manual/README.md) and real-CLI controls cover
  recovery, failed-target-only requeue and shared-grace drain. The acceptance harness
  supports `10,000` unique inputs and `20,000` successful deliveries with durable-state,
  receipt-identity and memory checks. 本阶段主执行者已分别完成 source 与 candidate-wheel 完整负载，
  结果和工件限定见下方 Primary Verification，不把 fixture 能力或历史结果当作本阶段执行。
- Test-only [fresh-CLI snapshot restart regression](tests/application/test_runtime_snapshot_restart.py)
  preserves old committed pending IDs, payload/hash, historical rendering and target fan-out
  after current Processor options and route targets change. New HTTPS/WSS input uses the
  new snapshot. Source and candidate-wheel runs pass, including actual child import-origin checks;
  this is not an exact commit-before-wake crash injection. See architecture evidence E43.
- Expanded [DLQ CLI coverage](tests/unit/test_dlq_cli.py) passes SQL-shaped unknown IDs through
  real `show/requeue` commands, requiring safe `not_found`, no echo and no logical DB/schema
  changes for every invocation. E44 is source-only: its fixture hardcodes checkout `src`.
  No production SQL or validation change, wheel-case claim or full security audit is included.
- 架构审查矩阵 追踪设计故障、不变量、限定证据、实际独立 verdict 与交付契约；
  [运行手册](docs/operating-runbook.md) 说明检查、启停、排错、备份恢复与升级边界。

### Changed

- 旧空 `run` 已由前台 Runtime 取代。`run` now requires `-c PATH` / `--config PATH`;
  naked `run` exits `2`. Clean stop/drain exits `0`; fatal failure exits `1`.
- 旧 API 不隐式升级为进程 Runtime。`open_inbox`, `open_routing`, `open_delivery`,
  `open_polling` and `open_streaming` retain explicit work/task ownership;
  context entry starts no workers or acquisition. Callers still own their tasks/signals.
  `open_polling` remains HTTP-only; `builtin_registry()` Source entries remain schema-only.
- 当前 Phase 8 范围保留 migration `0001`、configuration/snapshot wire formats 与 canonical
  hashes；`pyproject.toml` 的版本与依赖要求及 `pylock.toml` 均未改变。
- Python `>=3.12` 仍是要求；已有验证范围仅为 Python `3.14.7/Linux`。
  `pylock.toml` 的 Python 3.14/Linux resolution 不证明 Python 3.12 或其他平台兼容。

### Primary Verification

本节只汇总主执行者已完成的当前 runs，准确命令、退出码、logs 和七个实际 commit identities
见 repository-root-relative `../../tmp/opencode/phase8-execution-20261109.md` 及
架构审查证据。本次文档更新没有重跑 QA。

- Full source gates after both test-only commits: Pytest `1378 passed in 347.13s`,
  unittest `1378 OK in 339.872s`, architecture `30 passed / 598 subtests in 0.65s`;
  Ruff, strict Mypy `426` files and `pip check` clean. Both changed Python files were reread
  by the primary executor and have clean LSP. Original selected P0 run: `76 passed`.
- Source and candidate-wheel actual CLI controls, real PTY and blocked-loop stale-health
  checks PASS. Each full load reaches `10000/20000`, with identical event/delivery/receipt
  digests, backlog/DLQ `0` and all predeclared input/time/RSS/drained-growth budgets met.
- E43/E44 sensitivity controls fail on actual isolated wrong-routing/unsafe-query behavior,
  not import errors. The restored E43 copy returns GREEN; root production bytes stay unchanged.
  Worker development runs and two delegated read-only audit contributions are not the primary
  manual runs or the separately recorded independent gate. No proven production defect was found.
- Audited candidate wheel SHA-256
  `061f413f6f71d6ecdd5af11fcb1d787365240f13f11987bc79905bfbe2b30d76`
  has package/metadata/RECORD/entrypoint and captured README parity PASS. Its API/manual/load
  results do not approve or identify the future final README-bearing artifact.

### Independent Candidate Verdict

一次串行 read-only leaf gate `bg_55393d44` / `ses_e3f0e64bdffeMHZnpakDvLFWXL` 返回
**APPROVE / HIGH，Blocking Issues: None**，无 panel、无额外 reviewer。
原样 verdict 为 repository-root-relative `../../tmp/opencode/phase8-independent-gate-verdict.md`，
SHA-256 `b1f2685d599fa35be6d0c0cc6e59fc73972de962533001b577e55eadf9494f6b`。
精确 reviewed HEAD/tree、449-file manifest、code/test/config inventory 和 candidate wheel 身份见
独立审查记录，不是最终交付身份。

- Reviewer independently reran Pytest `1378 passed in 354.03s`, architecture
  `30 passed / 598 subtests in 0.68s`, Ruff, strict Mypy `426` files and `pip check`, all clean.
  Current inventory collection: `78` nodes in `1.10s`; focused source-only E44: `1 passed / 10 subtests in 5.52s`.
- Independently ran candidate-wheel API `142 tests OK in 22.428s` across `18` modules,
  with `133` main-runner relay origins; E43 also checks actual child origins. Wheel three-scenario
  CLI controls, source/wheel real PTY and actual blocked-loop controls passed, as did both
  `11`-round-trip/unique-API witnesses, wrong-root rejection and documented read-only CLI checks.
- Independently audited candidate package bytes, metadata, stubs/migration/RECORD/entrypoint,
  exact captured README/METADATA parity and before/after/final `449`-file manifests.
- Full unittest `1378 OK / 339.872s`, both complete `10000/20000` loads, build, tool self-tests,
  LSP and isolated mutation controls were **audited primary evidence only**, not independently rerun.
  The source/candidate-wheel elapsed/RSS/growth results remain primary, not reviewer workloads.

批准保留 F04/F10/F12/F16/F19、V/L、source-only E44、隐私、opaque SDK 与 WS replay 证明边界，
不改写 initial failed-helper 记录。它仅属于 Phase 8 review/candidate，不是正式 v1、release/tag/freeze、
Docker、真实 provider、完整安全审计、生产、跨平台或 24-hour 批准。

### Final Delivery Contract

协调者须在本 verdict-doc slice 手工核验并立即原子提交后，重建并审计最终 README-bearing
wheel/metadata，核对 package/RECORD/entrypoint、依赖/Python metadata 和 exact UTF-8 README parity，
执行最终 API/CLI/PTY/runtime/origin checks 与 fresh full `10000/20000` load。
最终交付仅在当前外部 execution ledger 绑定实际 committed docs/tree/wheel、exact README parity、
成功的运行/完整负载结果、执行者及实际 commit identities 后成立，见
G04/G07。
Candidate approval 不覆盖本次新文档或新 wheel，candidate full-load PASS 不能代替最终工件 fresh load。
不在文档内写自引用 final hash，不预填未来 audit/load PASS；协调者最终审计不是新独立 verdict，
本次 verdict-only refresh 不重开 gate。这些最终交付要求不是早期切片提交的前置条件。

### Known Limitations

- 投递是 at-least-once attempts，不承诺 exactly-once 或严格顺序。超时与租约恢复保留
  `unknown`；远端可能已收到，重试可能重复，即使 delivery 最终 `dead` 也不改写该历史。
  Apprise `NotifyBase.notify` returns Boolean; remote `False` is `unknown`, not proof
  of HTTP status, permission failure, Retry-After or a remote message ID.
- Generic `ws_json` 无 replay/checkpoint；无限重连的最终 jittered delay 至多 `60s`。
  `gap_risk` 表示断连、背压或停机时可能丢数，不是已测丢数或无损恢复保证。
- 内容窗口去重是弱去重，跨桶重放可能重复；retention 删除 ID 后也结束其去重保护。
  取消已排队的 `COMMIT` 可能已经提交，须从 durable state/checkpoint 恢复。
- 默认 claim lease 为 `120s`，首次共享 shutdown grace 为 `30s`。Grace 只请求取消，
  不是硬停；SDK、DB 与日志物理尾部完成前仍须保留资源和所有权。
- Linux ownership 只协调 Runtime 与 `db migrate`，不约束旧 openers 或任意 writer。
  存储须支持本地 WAL 锁；不要删除或替换 `owner.lock`，也不要替换 live DB。
- Health 是最近观察，不是即时存活或 provider 健康证明；进程 counters 会重启归零，
  SQL gauges 只描述 retained inventory。没有 metrics HTTP server。
- Retention 不保证硬 SQL-row、wall-time 或 disk-size 上限，也不执行 `VACUUM`。
  备份含消息内容，须保持私有；不要单独复制 live `.db`，失败备份不可因文件存在而接受。
  恢复须停止全部 writers，核对原 pending IDs、checkpoint、快照及绑定并实际续跑。
- 插件与 Entry Points 是可信代码，不是沙箱。日志白名单不能保证任意插件 traceback 安全；
  guarded storage 存续期间会全局抑制共享 `aiosqlite` logger，包括无关使用者。
- Loopback 加速模拟不是 24-hour soak、真实 provider 吞吐或通用内存上限证明。
  旧外部证据未在本阶段恢复核验；本阶段新 source/candidate-wheel 证据单独归属，
  不补造历史原件，也不从旧批准推定新工件通过。

### Deferred

- 全部 Docker 工作由使用者明确延期，不是缺工具或安装 blocker。
- Release/version/tag/freeze、真实 Telegram/Feishu 流量、生产部署与完整安全审计不在本阶段范围。
