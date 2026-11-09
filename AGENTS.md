# Project Guidance

## Incremental Commit Workflow

本节适用于今后经使用者批准的实施工作，避免把提交集中到阶段末。旧阶段的闭合指令与提交数量
仅作历史背景，不是未来提交门槛。本项目流程优先于通用 Git skill 的批量提交与文件数量配额默认，
但仍以使用者当前明确指令为准；本节不为无关请求或范围提供授权。

- User approval of an implementation plan authorizes its covered changes and local
  staging/commits throughout implementation. Stay within that approved scope. Don't
  push or rewrite history; this policy doesn't authorize either operation.
- Divide work into dependency-ordered behavior slices. Each commit must depend only
  on already committed work, never uncommitted changes. Choose coherent behavior
  boundaries, not file-count formulas, minimum commit quotas or target counts.
- For behavior changes, write and run a failing behavior test first. Then follow:
  implement -> focused verification -> immediate atomic commit -> next slice.
  Review the diff and run appropriate focused tests, diagnostics and checks, then
  actually commit the implementation and its direct tests together before starting
  the next slice. Stage only this task's changes and preserve unrelated work.
- If verification or a commit is blocked, report the blocker instead of accumulating
  unrelated work.
- Don't wait until all code, final phase QA, independent review or wheel auditing is
  complete to begin implementation commits.
- If parallel workers are used, the coordinator alone owns Git and commits
  dependency-ready, verified slices during implementation, not only after every
  worker finishes.
- Run all required full-phase QA at phase end. Record resulting fixes as new commits,
  with their focused verification; don't amend, squash or otherwise rewrite history.
- Required final artifact validation, including final README-bearing wheel/metadata
  audits and external-ledger bindings, remains a final-delivery requirement, not a
  prerequisite for earlier behavior-slice commits. An AGENTS.md-only workflow edit
  needs no wheel rebuild when README, package and runtime bytes are unchanged.
- Report each actual commit SHA and its verification commands/results. Authorization
  and planned commits aren't evidence that a commit was executed.

## Scope

本项目遵循 `python_message_relay_engine_design.md`，并按其 Phase 0-8 顺序实施。
当前 Phase 8 主执行者 source/wheel/manual/full-load QA **PASS**；reviewed candidate 的
一次串行独立 gate 为 **APPROVE / HIGH，无 blockers**，不是正式 v1 发布或生产批准。
使用者已授权 scoped review/test/docs、source/wheel/manual/full-load QA、一次串行独立 gate 与最终工件审计；
具体生产修复须另行批准。当前不改核心契约、migration `0001`、配置/snapshot wire、canonical hashes、
依赖、`pylock.toml` 或版本 `0.1.0`；不作 release/tag/version freeze、完整安全审计、Docker、
真实 provider 流量或生产部署。三份已提交文档见 [架构审查矩阵](docs/architecture-review.md)、
[运行手册](docs/operating-runbook.md) 与 [Unreleased changelog](CHANGELOG.md#unreleased)。
阶段起点旧外部证据不可用；历史仓库记录保留，但不补造原件、不继承旧批准。
新 runs 的命令、结果、执行者与工件身份由当前 ledger `../../tmp/opencode/phase8-execution-20261109.md` 归属。
实际 gate `bg_55393d44` / `ses_e3f0e64bdffeMHZnpakDvLFWXL` 是 ONE serial leaf review，无 panel。
原样 verdict 为 `../../tmp/opencode/phase8-independent-gate-verdict.md`，SHA-256：
`b1f2685d599fa35be6d0c0cc6e59fc73972de962533001b577e55eadf9494f6b`。
批准仅绑定 reviewed HEAD `c9205c4661005da102c030d2daea7cbf855de815`；精确 tree、449-file manifest、
candidate wheel 与执行归属见 [独立审查记录](docs/architecture-review.md#independent-gate-status)。
保持 reviewed code/test/config Git-object inventory SHA-256：
`c92930a8d8a051659e9ea855ecdb59acf1fadbbe5809d128db30428f99f7a1de`。
本次仅刷新五份 verdict 文档，不改 gate 后的 Python、tests、configs、依赖、migration 或版本。
Reviewer 实跑 Pytest 1378 in 354.03s、architecture 30/598 in 0.68s、Ruff/Mypy426/pip、
wheel API 142 OK in 22.428s（133 main-runner origins）及限定 manual/CLI/PTY controls；
主执行者完整 unittest、两次 10000/20000 loads、build、tool self-tests、LSP 和隔离 mutation
controls 仅被审计，不是独立重跑。F04/F10/F12/F16/F19、隐私、opaque SDK 与 WS replay 限定保持。
最终交付仅在当前外部 ledger 绑定实际 committed docs/tree/wheel、exact UTF-8 README/METADATA
parity、API/CLI/PTY/runtime checks、fresh full 10000/20000 load 结果、执行者与实际 commit identities
后成立。协调者须在本 verdict-doc commit 后重建并审计最终 README-bearing wheel/metadata，
candidate approval 不覆盖本次新文档或新 wheel，candidate load 不能替代最终工件 fresh load。
不写自引用 final hash，不预填未执行结果；最终协调者审计不是新独立 verdict，本次刷新不重开 gate。
该交付要求不作为早期切片提交前提；验证仍限 Python 3.14.7/Linux，不扩展为跨平台或 24-hour 结论。
提交授权与时机遵循原样保留的 `Incremental Commit Workflow`；协调者独占 Git，不 push 或改写历史。

### Historical Phase 7 Delivery Binding

以下 Phase 7 段落及旧 ledger 仅为历史交付 binding，不指挥 Phase 8 当前交付。
历史 Phase 7 非 Docker Runtime/CLI 已实现；最终源码、architecture、source/wheel/manual
与负载 QA 均 PASS，一次串行独立 gate 为 APPROVE / HIGH，无 blockers。
契约、执行归属与 reviewed-byte binding 见 `docs/decisions/phase-7-runtime.md`；
批准仅属于已审查 candidate，不自动覆盖后续文档或新工件。
使用者明确延期 ALL Docker 工作，不是缺工具或安装 blocker；不增加 Docker artifacts/commands、
Phase 8 release/tag、完整安全审计、真实 provider 流量或部署承诺。提交授权与时机遵循上文
`Incremental Commit Workflow`，不 push；授权及提交计划不表示提交已执行。主执行者在阶段最终
工件交付时须重建并审计含最终 README 的 wheel/metadata，将 final doc/tree/wheel、exact README parity 与
实际 commit identities 绑定外部 `../../tmp/opencode/phase7-execution-20261109.md`，
不写自引用 final hash，也不从旧批准推定新工件通过。

以下 Phase 4/5/6 PASS、verdict 与 fingerprints 保留历史 binding，不批准 Phase 7。
Phase 6 已实现：`application.streaming.open_streaming` 及 HTTP/WS 混合采集的源码
gates、端到端/手工 QA 与 reviewed wheel audit 均 PASS；一次串行独立 gate 为
APPROVE / HIGH，无 blockers。精确 reviewed bytes 与执行归属见
`docs/decisions/phase-6-websocket.md`；批准不覆盖后续 Markdown 或最终 doc-only 工件。
最终 README-bearing wheel 须由主执行者重建审计，其身份与实际结果绑定外部 execution ledger。
Phase 4/5 的历史 PASS / APPROVE 保持各自范围，不替代 Phase 6 自身的验证。
Phase 5 已实现：显式连续 HTTP pipeline 连接 polling、持久化入站、
既有路由与投递，增加 APScheduler、背压及停机收尾。candidate1 的主执行者源码与
wheel metadata/API QA 已局部 PASS；首轮独立 Phase 5 gate 为 REJECT / HIGH，唯一
blocker 为 B1（MEDIUM），保留为历史。四文件根修复、主执行者 corrected-source QA、
`corrected-b1` frozen gates 与完整 wheel/manual QA 已 PASS；一次新的串行独立 delta gate
`bg_fdd09c27` 已返回 APPROVE / HIGH，B1 CLOSED，无 blockers，不是并行 panel。
独立批准绑定 Phase 5 ADR 列明的 reviewed `corrected-b1` bytes，不覆盖后续文档字节，
也不等于使用者验收或生产批准。
Phase 4 的历史主执行者最终本地验证为 PASS，最终独立 Phase 4 gate 为 APPROVE，
confidence HIGH，无 blockers；该结论仅属于其历史 tree/artifact，不批准 Phase 5。
旧空 CLI `run` 是 Phase 0-6 历史，Phase 7 改为必需 `run -c PATH` 的前台 Runtime。
配置用 Source schema-only 描述与 `pending` deliveries 仍不代表自动运行能力。
旧 `open_polling` / `open_streaming` 保留显式 session `run()` 和调用者所有的 tasks/signals。
Keep `requires-python = ">=3.12"` and the distribution name `relay-engine`.
Use a `src/relay_engine` layout, single-process `asyncio`, and SQLite as the durable
inbox source of truth. Follow the design over generic stack defaults.

## Architecture

解耦约束优先于实现便利；`domain` 与 `contracts` 不得反向依赖实现。
`application` 是唯一的运行时编排与依赖注入层。

- `domain`: own layer, standard library, Pydantic; no implementation or I/O imports.
- `contracts`: own layer, domain, standard library; no implementation imports.
- `sources`: own layer, domain, contracts, upstream SDKs; no processing/client,
  application/infrastructure, DB, or scheduling imports.
- `processing`: own layer, domain, contracts, pure computation; no source/client,
  application/infrastructure, network, DB, scheduling, or Apprise imports.
- `clients`: own layer, domain, contracts, destination SDKs; no source/processing,
  application/infrastructure, DB, or scheduling imports.
- `infrastructure`: own layer, domain, contracts, external drivers; expose no SQLite
  connection through public repository APIs.
- `bootstrap.py` and `cli.py`: composition/startup only, never business algorithms.

Keep package initializers free of implementation re-exports. Do not bypass the
rules with dynamic imports, global Runtime access, service locators, or direct
SQLite paths. AST checks cannot prove the absence of indirect I/O; review it.

## Phase 2 Storage Boundary

本节保留 Phase 2 的存储边界，旧 API 不执行 Source、路由或发送；新增能力由独立入口装配。
Phase 5 通过 additive `open_polling` 提供 HTTP polling 与 scheduler，不改变旧 openers。
Phase 6 的 `open_streaming` 复用该 storage，不扩大旧 openers。
历史 Phase 2-6 的 CLI `run` 为空，未提供 retention、Runtime、`status` / `db` / `queue`；
这不是当前 Phase 7 CLI 行为。`config check` 仍只读，仍无 metrics server 或部署批准。
See `docs/decisions/phase-2-durable-inbox.md` for semantics and a public API example.

- Compose storage with `async with open_inbox(SqliteSettings(Path(...))) as repo`.
  Persist `parsed.snapshot` before event ingestion; pass `BatchCommit[DedupPolicy]`
  with an explicit `ExternalIdDedup()` or `ContentWindowDedup(window_seconds=...)`.
- `open_inbox` still yields only `DurableInboxRepository[DedupPolicy]`.
  Phase 3's additive `open_routing_inbox` yields `InboxRepository[DedupPolicy]` with
  implemented routing ports; don't change the storage-only adapter's behavior.
  `RoutingSnapshot` belongs to `domain/inbox.py`, not the configuration layer.
- Keep all same-connection reads and writes serialized. Use `BEGIN IMMEDIATE`,
  `foreign_keys=ON`, `busy_timeout` (default 5000 ms), and `WAL + FULL`.
  Migration `0001` is versioned; never reset data or silently accept unknown versions.
- Keep event inserts and checkpoint updates in one transaction. Normalize external
  IDs with NFC and trim whitespace, preserving case and `source_id` namespaces.
  Content-only SHA-256 receipt-time buckets provide weak dedup, not strong idempotency.
  `has_checkpoint=False` leaves state unchanged; `True` with `None` stores JSON null.
- Drain rollback through repeated cancellation before unlocking. Cancellation after
  queued `COMMIT` may mean success; recover from persisted checkpoint and replay
  idempotently. Don't claim cross-bucket content-window replay is idempotent.
- Keep snapshots secret-free, canonical-hash-validated and protected by the immutable
  `UPDATE` trigger. Expose only safe `StorageError.category` values, not SQL or paths.
  `ValueConstraintError` and `ConfigurationError` intentionally aren't frozen:
  `contextlib` assigns `__traceback__` while preserving the original exception.
- Use a reliable local persistent volume supporting WAL locks and the Online Backup
  API via `backup(destination: Path)`. Never copy a live `.db` alone. Bound due scans
  to `1 <= limit <= 1000`; scanning doesn't claim or complete routing work.

## Phase 3 Routing Boundary

Phase 3 当时路由只通过显式 Python API 使用，不接入生产 Runtime；独立入口仍保持此边界。
完整语义和临时数据库示例见 `docs/decisions/phase-3-routing.md`。

- Compose with `application.routing.open_routing(settings, *, retry_policy=...,
  registry=None, clock=..., jitter=...)`. It yields `RoutingSession(repository,
  worker)` and starts no tasks. The caller explicitly awaits `run_once` or owns
  the `run` task. Context exit stops and drains active routing before SQLite closes.
- `RoutingWorker.run_once(limit=50) -> int` counts visited events, not successes
  or deliveries; limits remain `1..1000`. `run(wait=...)` defaults to one-second
  periodic scans; `notify()` accelerates a scan. An injected wait must wake on
  stop. `stop()` finishes the current event without beginning later work.
- Compile each event's bound historical snapshot, validating stored bytes before
  cache lookup. Use `processor_registry()` for executable Processor factories,
  not the schema-only registry. Never construct Source or Client adapters.
- Keep `open_inbox` and strict `load_snapshot` unchanged. The additive
  `read_snapshot_for_routing` returns a raw `RoutingSnapshot` envelope or `None`.
  Recognized snapshot JSON/hash/schema errors and missing/incompatible plugins
  become `RoutingError`; real `StorageError`, cancellation, and unexpected plugin
  bugs propagate without charging a routing attempt.
- `CompiledRoutingConfig` belongs to `contracts/routing.py`; predicates, routing
  errors, retry policy, and six Processor option models belong to `domain`.
  Only those options moved from `infrastructure.plugin_schemas`, which retains
  same-name aliases. Existing config/snapshot wire models remain in infrastructure;
  preserve wire defaults, field presence, serialization, and canonical hashes.
- Keep the six processors pure: `keyword_filter`, `json_field_filter`,
  `text_replace`, `json_to_text`, `text_prefix`, `json_compact`. Keywords use ANY
  matching with combined-result exclusion inversion. Templates accept simple
  top-level fields only, insert strings verbatim and other JSON canonically;
  missing fields raise `RoutingError`. Own nested data per route and Processor.
- Compute all intents before one atomic fan-out and `routed` update. No match
  or fully filtered content still completes; `routed`/`dead` events can't add or
  overwrite deliveries. Enforce `UNIQUE(event_id, route_id, target_id)`.
- `fail_routing(event_id, RoutingFailure)` is separate from send errors. Persist
  only the seven fixed reason codes and safe summaries. `route_attempts` counts
  failures. Default `RoutingRetryPolicy`: three failures, base 2 seconds, cap
  3600 seconds before jitter in `[0.8, 1.2]`, floored to milliseconds. Exhaustion
  atomically marks `dead` and inserts an open routing DLQ record.

快照没有固定插件发行包版本，历史执行依赖兼容且可信的本地插件；hash 不提供代码隔离。

## Phase 4 Delivery And DLQ Boundary

Phase 4 当时发送与管理操作已实现，但不接入空 `run`。完整契约、loopback 示例与证据归属见
`docs/decisions/phase-4-delivery.md`；主执行者最终根目录检查、源码与完整 wheel 手工重跑、
真实 PTY 和原样 ADR 示例均已通过，最终独立 gate review 为 APPROVE / HIGH，无 blockers。
首次 gate 结果无法恢复，仅为历史 INCONCLUSIVE；一次串行重试取得实际结论，不是 panel。
本节 gate 与验证结论均为 Phase 4 历史，不是 Phase 5 候选版的批准。

- Compose with `application.delivery.open_delivery(settings, *, config: RelayConfig,
  secrets: SecretProvider, retry_policy=None, dispatch_settings=None, registry=None,
  clock=..., monotonic=..., jitter=...)`. It yields `DeliverySession(repository,
  dispatcher)` and starts no tasks. Default retry/limits derive from config.
  Validate enabled Clients' current targets without network I/O before opening
  SQLite; don't require Source credentials. Require every actual Client's generic
  `ClientExecutionPolicy` to satisfy `lease_seconds > timeout_seconds + 5`.
- The caller owns `run_once` or the `run` task. `run_once(limit=50)` returns claims,
  examines at most `limit` candidates (`1..1000`), and drains jobs. `run` continues
  periodic recovery/scans while sends are active; `notify()` only accelerates scans.
  Overlapping invocations raise `ValueConstraintError`; an injected wait must wake
  on stop. `stop()` prevents fresh claims; `aclose()` applies grace then cancellation.
- Reserve global/client/target admission before preflight and claim. Filter busy
  and rate-blocked IDs before SQL `LIMIT`; claim only the admitted candidate.
  Burst-one rate budgets debit at `Client.send` entry, never on failed claims.
  Defaults: global 4, Client policy 2, target 1, lease 120 seconds, scan 1 second,
  shutdown grace 30 seconds. Keep active IDs and permits through physical drain
  and durable settlement; don't recover in-process active claims at lease expiry.
- Use one public `NotifyBase.notify -> bool` call per target attempt in the owned
  bounded executor, not top-level `Apprise.notify` / async APIs or private futures.
  Force SDK retry 0, connect/read timeout to configured timeout, memory-only SDK
  storage and disabled SDK result logs. Resolve only the relevant secret freshly
  per attempt. Text is verbatim at the SDK boundary; JSON is canonical UTF-8 TEXT.
  Upstream `rstrip`, splitting and provider limits aren't remote byte guarantees.
  Exactly empty rendered body is permanent without HTTP; other SDK False is unknown.
  Never invent remote IDs or infer HTTP status/Retry-After from a Boolean.
- Dispatcher owns the only logical deadline. Runner and cleanup collectors drain
  through repeated cancellation without late shielded-future diagnostics. Timeout
  becomes `unknown` / `send_timeout` after physical drain; external/shutdown cancel
  propagates and leaves `sending` for lease recovery, not ordinary `send_cancelled`.
  Coordinator refunds a known unstarted claim once with `send_not_started` history,
  including task cancellation before coroutine entry. Grace isn't a hard stop.
  Drain dispatcher before SQLite, Clients, runner and SDK log guard close.
- Additive `open_delivery_inbox` yields `DeliveryRepository`, without widening old
  openers or exposing SQLite. Claim/history and finish/recovery/DLQ transitions are
  atomic. Token CAS returns `False` for stale completion. Default six attempts
  include the first; unknown history stays unknown even if the delivery becomes
  dead. Backoff: base 2 seconds, cap 3600 before `[0.8, 1.2]` jitter, floor to ms;
  trusted rate-limit Retry-After is capped without jitter. Lifetime `MAX+1` history
  is separate from the resettable cycle budget. Migration `0001` is unchanged.
- Keep SQLite connection cleanup owned: preserve the first public
  `aiosqlite.Connection.stop()` acknowledgement across idempotent stop calls; await
  it after failed entry and whole close. No driver-private join or queue access.
  Shared SQLite drain retrieves late errors through a non-raising collector.
- `Client` exposes `execution_policy` and no-network `validate_destination`.
  `AppriseOptions` lives in `domain/client_options.py`, with an explicit same-name
  infrastructure alias preserving defaults and historical bytes/hashes. New worker
  rate/target-limit fields are operational, outside historical routing wire models.
  Keep the audited public SDK subset in `clients/apprise_api.py` / `.pyi`; the
  typed bridge addresses editable-SDK static resolution, not runtime fallback.
- `dlq list -c PATH --limit 50` and `dlq show -c PATH DEAD_LETTER_ID` use existing
  `mode=ro`, `query_only` SQLite, including live WAL, without create/migrate,
  plugin/SDK imports or secret-availability checks. Expose only whitelisted safe
  metadata, computed fixed summaries and the latest 100 attempts with total,
  omitted count and truncation flag. No payload, destination, URL, token, remote ID
  or raw persisted summary may reach output.
- `dlq requeue -c PATH DEAD_LETTER_ID` first reads state cold; an already requeued
  ID stays a no-op forever, before SDK requirements. Close inspection sessions
  before selected-Client preflight and close that runtime before atomic existing-DB
  mutation. Validate historical raw hash/graph with no current-rule fallback.
  Finalized delivery needs its Client, not old Processors; routing requeue compiles
  old Processors without executing message data. Require only relevant current
  secrets. Reject changed stable Client/target/plugin/destination-reference meaning;
  drain or explicitly migrate instead. Requeue sends nothing and never resends a
  succeeded sibling. Retain ID/history, reset cycle to 0; later death gets a new DLQ ID.
- SDK guard suppresses the actual shared Apprise logger while owned; audited
  transport emitters are filtered in runner `ContextVar` scope through physical
  drain. Preserve outside-context HTTP and application markers. Don't claim
  arbitrary SDK/plugin log sandboxing; plugins remain trusted code, and overlapping
  guard-owning compositions are rejected.

## Phase 5 Polling Boundary

为显式接入连续采集并保留历史 API，本阶段新增 `application.polling.open_polling`。
完整行为、主执行者证据及可执行重跑命令见 `docs/decisions/phase-5-polling.md`。
candidate1 源码 QA 与 wheel metadata/API QA 已局部通过，两项旧 manual QA blockers 已关闭；
首轮独立 gate `bg_c7129024` 返回 REJECT / HIGH，唯一 blocker 为 B1（MEDIUM）。
In candidate1, `scheduler.start()` synchronously raises A; later `scheduler.aclose()`
raises B, and teardown replaces A with B. No resource leak or undrained task was observed.
2026-11-08 的四文件根修复及主执行者源码 QA 已 PASS：Pytest 854/913、unittest 854、
Ruff/Mypy clean。主执行者已实际通过 `corrected-b1` capture、frozen gates、wheel metadata
与完整 wheel-first manual QA；新串行 delta gate `bg_fdd09c27` / `ses_e48a43ac4ffe662LzAuezQruTW`
已返回 APPROVE / HIGH，B1 CLOSED，无 blockers。首轮 REJECT 不改写；独立批准仅属于
ADR 中列明的 corrected-b1 review binding，不能从源码 PASS 推定其他工件通过。

- Compose with `open_polling(settings, *, parsed, secrets, reporter, registry=None,
  scheduler_factory=None, max_decoded_response_bytes=33_554_432, clock=..., jitter=...)`.
  It yields `PollingSession` with `repository`, `deliveries`, `run`, `stop`, `aclose`.
  Preflight before SQLite; persist `parsed.snapshot` on entry, but start no jobs,
  workers or HTTP until explicit `run()`. `settings.database` is the selected path.
  One invocation runs continuously; overlapping/repeated runs and restart are rejected.
  The caller owns the run task and signals. In Phase 5 there was no CLI `run -c PATH` command.
- Enabled `ws_json` fails preflight before DB/network work. The full
  `configs/relay.example.yaml` enables it: explicitly disable/remove that Source in
  the caller's Phase 5 configuration, retaining valid route references. Don't change
  the example just to make it a polling configuration; `config check` remains read-only.
- Default SourceRuntime binds an actual `HttpJsonPollFactory` per enabled built-in
  HTTP Source. Preserve canonical `HttpOptions`, credential validators, `PollingSource.fetch`,
  `PluginFactory.create` and historical hashes. A supplied shared `Registry` must have
  executable Source/Client/Processor factories as required; `builtin_registry()` Source
  schemas aren't executable. Sources still don't import storage, routing or scheduling.
- Fetch one HTTPS GET page per tick with TLS verification, redirects off, no hidden
  retries/pagination. Preserve record order; use object-key paths, strict string IDs,
  nullable JSON content and string-only text. Pair cursor mapping; missing next cursor
  fails the page, null retains durable state. Empty/duplicate pages may advance a cursor.
  Commit the whole batch/checkpoint atomically; fetch failure doesn't advance progress.
- Enforce event/batch caps at storage ingestion for every Source with
  `min(settings.max_event_bytes, parsed.config.engine.max_event_bytes)` and
  `min(settings.max_batch_events, parsed.config.engine.max_batch_events)`, preserving
  the caller's path and busy timeout. Defaults: 100 events, 256 KiB per serialized event,
  reducible 32 MiB decoded response. The decoded cap isn't a whole-process memory bound.
- Backlog is pending incoming events plus pending/retry/sending deliveries, including
  future retries. `B >= soft` skips fetch, `B >= hard` reports hard pressure, `B < soft`
  resumes; routing/delivery keep draining. This isn't a strict capacity reservation.
- Use one interval job per Source with APScheduler v3, UTC, `MemoryJobStore`,
  `AsyncIOExecutor`, `max_instances=1`, `coalesce=True`, `misfire_grace_time=1`.
  Recover expired delivery claims before workers/scheduler start. Stop fresh admission,
  pause scheduling, share the first grace budget, then request cancellation on expiry.
  Drain through repeated cancellation before closing live resources; grace isn't a hard stop.
- Reporting accepts only safe `PollingReport` fields. Known HTTP response-cleanup
  `httpx.RequestError` failures normalize to `SourceError("request")`. HTTPX/httpcore
  filters use a `ContextVar` for owned Source I/O/cleanup, preserving outside HTTP and
  application markers. Polling storage holds its `aiosqlite` filter from connection entry
  through physical close and the first public stop acknowledgement, without level changes.
  While any owned storage context is active, the shared logger is globally suppressed,
  including unrelated users; filters restore after exit. Old openers outside the guard
  keep their behavior. This isn't an arbitrary SDK/plugin log sandbox; unexpected trusted
  plugin exceptions propagate, so not every traceback is guaranteed secret-free.

## Phase 6 WebSocket And Mixed Acquisition Boundary

本节所有“本阶段”、code/test/config freeze 与 verdict-doc/commit 指令均指历史 Phase 6，
不禁止已授权的 Phase 7 additive implementation，也不描述当前 CLI。
Phase 6 的 `review-code-v3` 已通过主执行者源码与完整 source/wheel QA；新的串行 leaf gate
`bg_cf28da10` / `ses_e44bb962fffeInSLeqO4M6fnY1` 已返回 APPROVE / HIGH，无 blockers。
这是已完成的独立 review，不因恢复文档任务再启动一次 review，也不是并行 panel。
保持已审查 code/test/config fingerprint：
`fab44082e487be8e0255085f9e4132c6ad251f7543bd1f54982ebcb80282d725`。
完整 binding、verdict SHA 与主执行者/独立证据见 Phase 6 ADR；不把旧 baseline/component
checks、文档刷新或使用者代码授权写成生产批准。

主执行者 V3 Pytest 1055 tests / 1045 subtests in 167.16s、unittest 1055 OK in 159.636s、
architecture 18/178 in 0.26s；独立 reviewer 分别为 1055/1045 in 162.13s、1055 OK in
153.255s、18/178 in 0.23s。两者 Ruff、Mypy 326 files 与 `pip check` 均 clean；两者
亲自执行 source/wheel selfcheck、pipeline、pressure、controls、falsy 与真实 PTY CLI，
201 项 wheel-first regressions 分别为 22.224s / 21.729s，均确认 123 relay module origins。
Reviewer 独立做了 before/after byte/lock/wheel audits，但未重建 wheel、重跑 resolver、
tool self-tests 或 LSP；这些主执行者工件仅被检查。全部 57 个 changed Python files 已读，
maximum 217 pure lines。TLS/scheduler/slow-task diagnostics 在负例与完整 suite 中可见；
zero-diagnostic 断言只属于受控正向 API/control scenarios。

- Compose with `application.streaming.open_streaming(settings, *, parsed, secrets,
  reporter: PollingReporter, stream_reporter: StreamReporter, registry=None,
  scheduler_factory=None, max_decoded_response_bytes=33_554_432,
  max_message_bytes=1_048_576, clock=..., jitter=...)`, yielding existing `PollingSession`.
  Keep one SQLite/storage set, Router and Dispatcher. Preflight before DB; persist the
  original `parsed.snapshot` on entry without starting jobs, workers or network until `run()`.
  Keep `repository`, `deliveries`, `run`, `stop`, `aclose`, one-shot/overlap/restart rejection
  and caller-owned signals. Never slice configuration or substitute a different snapshot.
- Keep `open_polling` / `open_source_runtime` HTTP-only and rejecting enabled `ws_json`.
  `builtin_registry()` Source entries remain schema-only. Default streaming composition
  binds executable HTTP/WS factories; a supplied Registry must supply every actual
  executable Source/Client/Processor factory. Preserve `WebSocketOptions`, credential
  validators, public Source/Factory contracts, historical hashes and migration `0001`.
- `WsJsonSource` owns one logical establishment with at most one established WSS session;
  only `WebSocketSupervisor` reconnects indefinitely. Use per-establishment `open_timeout`,
  not a stream-lifetime deadline; protocol Ping/Pong, bounded subscription and close.
  Generic `ws_json` retains `resume_supported: Literal[False]` and supplies no checkpoint.
  Custom replay requires `StreamingPolicyProvider` with explicit `StreamPolicy("checkpoint")`
  and a real resume protocol. Never fabricate external IDs or time cursors.
- Commit each admitted `SourceBatch` before the next iterator advance. Valid UTF-8 JSON
  text/binary messages map one event with strict object-key paths, string IDs/text,
  nullable JSON, finite values, depth and size bounds. Skip/report invalid application
  messages on the same connection; SDK oversized messages may close the transport.
  `max_message_bytes` is a positive integer at most 1 MiB, reducible by the caller;
  SDK `max_queue=1`, `compression=None`. Apply the smaller caller/engine storage caps
  to all custom Sources too, default 256 KiB/event and 100 events/batch. These aren't
  whole-process memory bounds or transaction capacity reservations.
- Public SDK 17.4 `connect` pins original URI host/effective port and sets `proxy=None`.
  Bounded same-origin redirects remain allowed within one overall `open_timeout`;
  cross-origin/downgrade handoff is rejected before the target request, including
  arbitrary secret-header names. Trust all paths in that origin for credentials.
  Don't claim redirects are all disabled or exactly one TCP attempt. No SDK private
  access, global environment mutation or logger-level changes.
- Backlog includes pending events and pending/retry/sending deliveries, including future
  retries. On `B >= soft`, close/drain the stream and wait; escalate at hard, resume below
  soft while workers drain. Non-replay `gap_risk` reasons `backpressure`, `disconnect`,
  `shutdown` mean possible loss, not measured loss or guaranteed recovery.
  Saturate reconnect base from 1 second; cap the final jittered delay at the configured
  maximum, never above 60 seconds. Reset after any durable progress, including duplicates.
- Retry expected `SourceError`; propagate `StorageError` and unexpected trusted-plugin/
  reporter bugs as fatal. A frame-rejection reporter's own `SourceError` becomes a safe
  `ValueConstraintError` raised `from None`, without retry; other unexpected identities remain.
  Stop cancels idle iterator advance once and drains before close;
  admitted commits finish unless the first shared grace expires. Drain through repeated
  cancellation before closing resources; grace isn't a hard stop. Cancellation after queued
  COMMIT may mean success; recover via durable checkpoint and the explicit replay contract.
  Preserve the first fatal exception-object identity; `open_streaming` selects with explicit
  `None` checks so falsy owned errors survive later body/cleanup failures. Never own a handled
  caller exception. Factory TLS test injection stays in the Source/test layer, not `application`;
  the rejected SSL draft was removed without relaxing architecture policy.
- Use safe typed `StreamReport` / `StreamReporter` fields only. An unregistered SDK logger
  with `NullHandler` and `propagate=False` spans owned protocol/cleanup without suppressing
  outside WebSocket/application markers. Keep the documented shared `aiosqlite` global
  suppression while owned storage is active. This isn't an arbitrary plugin log sandbox;
  don't promise universally secret-free tracebacks or log raw SDK close/error text.

旧 `application/polling.py` 的 truthiness selection 仅为 inspection-only 历史范围外备注，
不是新的 Phase 6 blocker，也未在本阶段修复该 opener。本阶段不增加 Phase 7 Runtime/CLI、
retention、status、metrics server 或部署能力。批准仅绑定 ADR 的 reviewed bytes，不覆盖
新 Markdown、使用者运行验收、生产部署或跨平台结论。
Verdict 文档只串行刷新 README、AGENTS 与 Phase 6 ADR；保持 code/test/config fingerprint。
主执行者每次交付须重建并审计含最终 README 的 wheel/metadata，把 final doc-only 身份与实际
README parity 结果绑定外部 `../../tmp/opencode/phase6-execution-20261108.md`，不在 ADR 内写
自引用 final hash，也不由旧批准推定新工件 PASS。主执行者自检不是新的独立 verdict。
使用者已批准 Phase 6 代码；历史提交计划列有 31 个 atomic commits 与 prefix checks。
实际执行情况、commit/tree identities 与 prefix results 以外部 Phase 6 execution ledger 为准，不 push。

## Phase 7 Runtime And Operations Boundary

本节契约继续适用；以下 QA、verdict 与交付 binding 均为 Phase 7 历史，不批准 Phase 8。
本节是已实现并验证的当前契约；主执行者源码、source/wheel/manual 与完整负载 QA PASS，
独立 gate `bg_4b145e92` / `ses_e41062beeffekAeA6fWvOKW0h5` 为 APPROVE / HIGH，无 blockers。
完整 verdict 为 `../../tmp/opencode/phase7-independent-gate-verdict.md`；SHA-256：
`b1bb8315f3972e37f7c27d0e39b9b8253d2284eb6713dddfc3a1d3369fc8c4db`。
保持已审查 code/test/config fingerprint：
`671b3f704119f3eba26261d4c6d806929d66b2afc8060f26586587a02c40dea6`。
其余 reviewed candidate/archive/wheel hashes 见 Phase 7 ADR，不能充当当前 doc-only delivery identity。
验证仅限 Python 3.14.7/Linux 已有开发环境；Python >=3.12 仍是要求，不证明其他版本或平台。
保持 migration `0001`、配置/snapshot
wire、canonical hashes、依赖与 lock 不变；不修改 provider example 来伪造本地可运行配置。

- Use `application.runtime.Runtime(config_path: Path, *, session_factory=None)`;
  explicitly await `run()`, request `stop()`, and await `aclose()` to drain. Reject
  overlap/restart. `SessionFactory` receives `settings`, `parsed`, `secrets`,
  `reporter`, `stream_reporter`, `outcomes` and yields the existing `PollingSession`.
  `bootstrap.run(config_path: Path)` owns foreground signals. Its synchronous stop
  latch queues shutdown work rather than reentering admission from a signal handler.
- Runtime reuses `open_streaming` with one acquisition storage set, Router and Dispatcher,
  original `parsed.snapshot` and preflight before SQLite. Its additive keyword
  `outcomes: OutcomeObserver | None = None` observes acknowledged repository calls.
  Earlier openers stay inert on entry with explicit work/task/signal ownership;
  `builtin_registry()` Source entries stay schema-only. Never use global Runtime access.
- `run -c PATH` is mandatory: clean stop/drain exits 0, fatal failure 1, usage 2.
  `status -c PATH` and `health -c PATH` emit JSON `StatusReport`. Status exits 0 for
  a valid DB read; health exits 0 only for verified `running`, inclusive `0..15s`
  `CLOCK_BOOTTIME` age and a successful read-only DB probe. Reject negative ages.
  `queue list` defaults to `--limit 50` in `1..1000`; optional `--status` is
  `pending`, `sending` or `retry`. Cold reads use existing-only `mode=ro` / `query_only`,
  without SDK/plugins, secrets, create or migration. SQL inventory isn't all-time totals.
- `db migrate -c PATH` is explicit create/migrate, needs cooperative ownership and
  no secrets/plugins/SDKs. `db backup -c PATH --output DEST` uses existing-only Online
  Backup without source migration and may run under an active owner. Require a new
  destination in an existing parent; reject aliases and all existing destinations.
  A failed reservation normally remains a private empty file for operator cleanup;
  filesystem failure can prevent invalidation, so only normal success validates it.
  Never copy a live DB alone. Existing DLQ read/requeue semantics stay unchanged.
- Linux cooperative `flock` protects only the new Runtime/`db migrate`, not old openers
  or arbitrary writers. Selected DB parent must be effective-UID-owned and not
  group/world writable; reject symlink paths and hardlinked DBs. Use sibling
  `.<dbname>.runtime` mode `0700`, `owner.lock` / `snapshot.json` mode `0600`.
  Keep the stable lock inode through ALL physical drain; never unlink/replace it.
  Live path swaps and owner fork are unsupported. Inspection creates no DB/sidecar.
- Bound atomic sidecar publication/read to 256 KiB; verify boot/PID/start ticks,
  PID/time namespaces and DB device/inode before accepting a public observation.
  Publish event-loop heartbeats and drain bounded records every 5s through shutdown.
  Freshness is recent observation, not instant liveness; a quiet WS isn't a fault.
  Source `last_success_at_ms` starts unknown after restart, advances on acknowledged
  `poll_ok` / `stream_ok` including valid empty/duplicate batches, never from checkpoint
  timestamps. Invalid sidecars don't hide SQL gauges; keep DB and filesystem sample times separate.
- Emit scoped stderr JSON at `engine.log_level`, excluding Source payloads, tokens,
  URLs and raw expected SDK errors. Correlation IDs are log fields, not metric labels.
  Emit 27 fixed process-observed aggregate counts every 60s, separately from SQL
  gauges and logging-failure counts. Don't fabricate unavailable latency/dead/retry
  totals or claim durable all-time metrics. Bound/drop diagnostic records, never work.
  SDK protections aren't an arbitrary trusted-plugin log/traceback sandbox.
- Run retention hourly using `storage.retention_days` (default 30), at most 10 chunks
  of 100 parent families. Atomically protect open family DLQ, active children,
  recent/missing completion times and unfinished histories. Retain ALL DLQ markers,
  snapshots and checkpoints indefinitely; requeued IDs remain no-ops. Pruning ends
  removed IDs' dedup protection. No manual retention command, `VACUUM`, hard SQL-row,
  wall-time or disk bound. Back up privately and verify actual pending-work restore.
- Keep the 120s default claim lease and first shared 30s default shutdown grace.
  Grace requests cancellation, not hard termination; drain native SDK/DB/log physical
  tails before releasing ownership/resources. Uncertain sends remain `unknown` /
  possibly duplicate. Preserve first owned fatal identity, including falsy errors.

主执行者实际结果：Pytest 1377 passed in 337.62s、unittest 1377 OK in 314.995s、
architecture 30 passed in 0.63s；Ruff、Mypy 425 files 与 `pip check` clean。
全部 107 changed Python files 的主执行者 LSP clean；maximum changed module 229 pure lines，
changed production maximum 189。Reviewed wheel 的 154 package files、stubs/migration/RECORD/
entrypoint、七项依赖、Python requirement 与 captured README/METADATA body parity 均已审计 PASS。
主执行者 corrected wheel API 266 tests OK in 128.269s，141 main-runner relay origins；
另有 12 项 cold regressions，2.118s。首次 external-CWD import setup failure 保留在 ADR，
未改代码或断言；不把 source-hardcoded tests 当作 wheel coverage。

主执行者亲自完成 source 与 wheel 各 10,000 unique inputs / 20,000 successful deliveries，
均为 20,000 success attempts / SDK sends、backlog/DLQ 0，event/delivery/receipt digests 一致。
Source 为 612.4387545s、peak 103170048 B（98.39 MiB）、tail 6451200 B（6.15 MiB）；
wheel 为 595.8191758s、peak 103690240 B（98.89 MiB）、tail 6070272 B（5.79 MiB）。
首次 2000/4000 与最终 10000/20000 均 durable-drained，满足 1800s / 512 MiB / 32 MiB
与每个 input 至多 1 KiB 的预声明门槛。两者 final daemon 均有 147 个 relay modules，
module-byte digest 为 `8285f2246e9683a8f52f46d50861ebb567a20bad7f83b32bce03cd728dc095b9`。
50000/45000 WSS wire frames 是 fixture stable-ID replays，不是 unique inputs、generic resume
或 no-loss 保证；这是加速模拟，不是 24-hour/provider/universal-memory 结论。

Source/wheel 三类真实 CLI controls 均 PASS：DLQ privacy/failed-target-only requeue/no sibling
resend；intentional SIGKILL、仅 persisted lease 的 clock injection、live backup 与 original-ID
pending-work restore；repeated signals 共享首个 grace，physical tail 完成前保留 owner。
实际 source/wheel PTY witnesses 分别为 `QA_SOURCE_EXIT=0` / `QA_EXIT=0`。
两种来源的 blocked-loop control 均从 fresh health0，在 loop 阻塞 16s 且 snapshot 未变、
live provenance 仍有效时变为 health1，DB gauges 仍可读；release + TERM0。

独立 reviewer 亲自重跑 Pytest 1377 in 331.84s、architecture 30 in 0.64s、Ruff/Mypy425/
pip clean；wheel-first 176 tests in 126.643s（136 origins）及额外 backup 19 in 2.328s
（73 origins），source/wheel blocked-loop、真实 PTY 与 before/after 445-file byte/lock/wheel
audits。完整 unittest、两次完整负载、构建、resolver、tool self-tests 和 LSP 只审计主执行者
证据，未独立重跑；没有完整安全审计。不能将主执行者 runs 归为独立 runs。

Manual API/flags 见 `tests/manual/README.md`，已验证 acceptance/control 重跑命令见 Phase 7 ADR
的 verification instructions；manual README 保留编写时 component-only / PENDING 说明，
不代表本阶段最终状态。此前文档整理的范围约定为串行刷新 README、AGENTS 与 Phase 7 ADR，
不修改 manual README，不执行测试、服务、构建或 Git；该约定仅描述历史文档任务。
独立批准仅绑定 reviewed bytes；阶段最终工件交付须由主执行者重建并审计最终 README-bearing
wheel/metadata，将实际 final doc/tree/wheel/README parity 与 commit identities 绑定外部 Phase 7
execution ledger，不在文档内写自引用 final hash；此项不阻塞先前的 behavior-slice commits。

## Commands

Run from the repository root without resolving or installing anything:

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -t . -v
PYTHONPATH=src python3 -m relay_engine --help
PYTHONPATH=src python3 -m relay_engine run --help
PYTHONPATH=src python3 -m relay_engine dlq --help
MARKET_API_AUTH=placeholder STREAM_AUTH=placeholder \
TELEGRAM_APPRISE_URL=placeholder FEISHU_APPRISE_URL=placeholder \
PYTHONPATH=src python3 -m relay_engine config check -c configs/relay.example.yaml
```

Use an operator configuration, not placeholder provider credentials, for actual operation:

```bash
PYTHONPATH=src python3 -m relay_engine run -c PATH
PYTHONPATH=src python3 -m relay_engine status -c PATH
PYTHONPATH=src python3 -m relay_engine health -c PATH
PYTHONPATH=src python3 -m relay_engine queue list -c PATH --limit 50 --status retry
PYTHONPATH=src python3 -m relay_engine db migrate -c PATH
PYTHONPATH=src python3 -m relay_engine db backup -c PATH --output DEST
```

`PATH` / `DEST` are operator-selected; relative storage paths use the working directory.
Naked `run` now exits 2. `config check` validates YAML, schemas,
references and required environment variable names. It may import trusted local
plugin Entry Points to inspect schemas, but never calls factories, resolves secret
values, writes SQLite, or accesses the network. Missing `-c`
exits 2. Entry Point imports are trusted code, not a sandbox; see
`docs/decisions/phase-1-configuration.md`.
The four placeholders above are only for read-only configuration checking, never `run`.
The console script after installation is `relayctl`, targeting `relay_engine.cli:main`.
DLQ `--limit` accepts `1..1000`. Exit 0 means successful reads, `requeued` or
`already_requeued`; exit 1 means not-found, conflict or a known operation error;
exit 2 means usage error, including missing `-c` or invalid limit.

After verified dependency installation, run the configured gates:

```bash
python3 -m pytest
python3 -m pytest tests/architecture
python3 -m ruff check .
python3 -m mypy
python3 -m pip check
python3 -m pytest -v tests/application/test_polling_session_https.py
python3 -m pytest -v tests/application/test_polling_limits.py tests/sources/test_http_poll_cleanup.py tests/infrastructure/test_polling_storage_logging.py
```

HTTPS harness 仅用 loopback、临时 SQLite、fake Client 与现有 OpenSSL 生成的临时证书/密钥。
这些命令用于源码 checkout，`tests/` 不包含在 wheel；不能替代最终 wheel API/metadata QA。
Phase 6 的 WSS/混合采集与 lifecycle 重跑命令见
`docs/decisions/phase-6-websocket.md#verification-instructions`；已完成的主执行者/独立结果
及精确工件范围见该 ADR 的 verification status。最终文档交付仍须重建审计 README-bearing
wheel/metadata，不能用源码 checks 替代。Markdown LSP 未配置时人工审阅，不安装工具。

Write a failing behavior test first. Use normal `test_*_when_*` names and explicit
Given/When/Then structure. Cover the real command surface as well as pure helpers.
Architecture changes must test both `import` and `from ... import ...`, including
relative/root-package forms. Deliberately injecting a forbidden source-to-client
import must fail the repository-wide architecture test.

## Dependencies And Safety

All third-party repositories belong under `extra/`: the user clones them
from GitHub and manually installs dependencies from those local clones.
Agents must not clone repositories or install libraries, including via `pip install`.
`extra/` holds local upstream checkouts and is excluded from phase commits.
Report newly required phase dependencies; verify availability, versions, APIs
and compatibility after the user provisions them.

`pylock.toml` is resolved for the current Python 3.14/Linux environment only.
Do not treat it as proof of Python 3.12 or cross-platform compatibility, and do
not introduce competing lockfiles. Refresh it when phase-owned dependencies are
added, after verifying their versions and APIs.
The exact requirements are in `pyproject.toml`: Python >=3.12,
`pydantic>=2,<3`, `PyYAML>=6,<7`, `aiosqlite>=0.22.1,<0.23`, `apprise>=2.1.0,<2.1.1`,
`httpx>=0.28.1,<0.29`, `APScheduler>=3.11,<4`, `websockets>=17.4,<18`,
build backend `setuptools`, dev group
`pytest`, `ruff`, `mypy`, `types-PyYAML`. Add adapter
dependencies only with the phase that uses them; Typer is optional and unused.
Phase 2's aiosqlite 0.22.1 is already user-provisioned and recorded in the lockfile.
Phase 3 added no dependencies. Phase 4 adds only the Apprise direct requirement;
the user supplied `extra/apprise` and manually installed 2.1.0. Source/tag identity
and wheel hash metadata were verified, not byte parity. Metadata-only lock refresh
used `--no-build-isolation`, temporary constraints and public PyPI, without installs.
The Phase 4 parent comparison preserved all 20 original package records including hashes and
added 10 SDK-related records matching installed versions; only root `.` is editable.
Pre-existing packaging/Pygments lock/runtime differences remain unchanged.
Phase 5 adds the HTTPX/APScheduler direct requirements. The user provisioned HTTPX 0.28.1
and APScheduler 3.11.3 through pip. The Phase 5 resolver lock had 36 records: 30 earlier
records/hashes preserved, six new records for HTTPX, APScheduler, AnyIO 4.16.0,
httpcore 1.0.9, h11 0.16.0 and tzlocal 5.4.5; only root `.` is editable. Preserve the old
packaging/Pygments runtime-lock differences. Neither new SDK has `direct_url` metadata;
don't claim a local-checkout origin or wheel byte parity. No install/clone occurred in
that historical Phase 5 documentation pass.
Phase 6 adds the seventh direct requirement `websockets>=17.4,<18`; the user provisioned
17.4 through pip. Installed metadata has no `Requires-Dist` or `direct_url`; don't claim
local-checkout origin or installed-wheel byte parity. Metadata-only resolution, without
installs/clones, produced 37 records, preserving all 36 previous complete records/hashes
and only root `.` editable. Keep packaging/Pygments runtime-lock differences unchanged.
Receipt: `../../tmp/opencode/phase6-dependencies.6L3zD4hj/RECEIPT.md`; parent evidence:
`../../tmp/opencode/phase6-execution-20261108.md`. Verification remains Python 3.14.7/Linux
only; Python >=3.12 is a requirement, not a proven cross-version/platform result.
Don't add later-phase dependencies early.

Keep modules under 250 nonblank, non-comment lines. Do not use `Any`, `cast`,
`type: ignore`, broad catches, or empty catches. Never log credentials, complete
webhook URLs, authorization values, or message payloads. Preserve the design input
and `docs/commit_msg.md`; stage or commit only with user authorization, including
implementation-plan approval for its covered scope under `Incremental Commit Workflow`.
That authorization doesn't permit unrelated scope, pushes or history rewrites.
如实报告实际运行命令与缺失工具。以下保留 Phase 4 历史记录，不是 Phase 5 的最终证据。
Phase 3 证据及已批准 gate 保持历史归属；Phase 4 的
早期 component/装配检查与 cleanup 执行者 654-test 报告也不是主执行者最终重跑。
最终证据见 `docs/decisions/phase-4-delivery.md`：主执行者已亲自完成 pytest
656 tests / 788 subtests、unittest 656 OK、architecture 18 tests / 178 subtests、
Ruff clean、Mypy 214 files 和 `pip check` clean。最终源码与完整 wheel API/CLI loopback、
physical-tail/repeated-cancel/fairness、SDK privacy、真实 PTY 与原样 ADR 示例均通过。
检查覆盖 `SendError` / `ConfigurationError` traceback 回归及 ClientRuntime/SQLite cleanup
collector、SQLite first-stop acknowledgement 修复；本次 closure pass 未改生产模块。
主执行者外部临时 evidence 不是仓库交付测试，工件归属与 reviewed-snapshot wheel 证据见 ADR。
最终独立 Phase 4 gate 为 APPROVE / HIGH，无 blockers，绑定 116-path frozen review tree
`e472c0308fb201e55c3d7c5c5f69f45e7df1e81a`。39-prefix CP + Focus 已全部通过并由主执行者审计；
三份 verdict 文档刷新、C37-C39 CP + Focus 与最终 README-bearing wheel/metadata 验证属于
Phase 4 历史闭合要求，不是后续 behavior-slice commits 的前置条件。今后的阶段最终工件交付
仍须重建并验证包含最终 README 的 wheel 及其 metadata，将实际结果在外部 checkpoint ledger
中绑定对应 tree/artifact，不得从旧 QA 或 APPROVE 推定新字节已 PASS。
未执行或授权真实 Telegram/Feishu 发送。
验证仅限 Python 3.14.7/Linux，不证明 Python 3.12 或其他平台；本地检查不等于使用者验收、
后续阶段或生产批准。

Phase 5 主执行者截至 2026-11-08 的 candidate1 历史源码证据为 pytest 844 passed /
910 subtests in 136.57s、unittest 844 OK in 131.110s、Ruff clean、Mypy 274 files clean。
另亲自通过连续 HTTPS/native interval/SQLite/Router/Dispatcher/fake sink 的 2 events /
4 sends、500/cursor/run-alive/restart、DEBUG privacy/outside markers/no surviving tasks，
以及 single flight/Source independence、真实 soft/hard/resume、受控 grace expiry/
repeated cancellation/one budget/resources live until drain。Custom Source 两类 lower caps
均拒绝且无 checkpoint，HTTP late cleanup 返回 safe `SourceError`。unittest 的两条既有
DLQ slow-task notices 与刻意 scheduler warnings 不影响 OK。主执行者随后实际重跑
architecture 18 tests / 178 subtests、`pip check` clean，以及既有 SDK/API/CLI loopback
和真实 PTY 的 source/wheel QA；candidate1 wheel metadata/API QA 为局部 PASS。
Artifacts 位于相对根目录的 `../../tmp/opencode/`，具体路径及首轮完整 fingerprints
见 Phase 5 ADR；它们不是仓库交付测试或 Phase 5 批准。部分早期 component reports
无法恢复，不归到主执行者名下。首轮独立 gate 实际为 REJECT / HIGH，仅 B1（MEDIUM）；
独立 Pytest 844 passed in 134.20s、architecture 18/178、Ruff/Mypy 274/pip check clean，
其余目标、分层、lock 与 wheel/manual rows 已独立核验；reviewer 未重跑完整 unittest。
首轮封存 archive/wheel/logs 保留且不改写；review 完成后旧 worktree 已移除。
B1 根修复已完成于四个既有文件：`src/relay_engine/application/polling_session.py`、
`src/relay_engine/application/polling.py`、`tests/application/test_polling_lifecycle_failures.py`
与 `tests/application/test_polling_preflight.py`。两处 `completed` flags 限定注册只发生于
actual exceptional exit；composition 在 teardown 前保留 owned primary error。
首个四行补丁的 direct-await handled-caller 回归，以及主执行者在旧 candidate1 复现的
whole-context inherited-state 问题均已有回归覆盖；不改变 public API、wire、limits 或依赖。
2026-11-08 主执行者 corrected-source QA：Pytest 854 passed / 913 subtests in 137.09s、
unittest 854 OK in 130.496s、Ruff clean、Mypy 274 files clean；主执行者已读四文件且 LSP clean。
`phase5-parent-corrected-first-fatal.log` 中 startup-only/startup+cleanup/cleanup-only
identities 均为 True，direct-await/whole-context handled-caller controls 均 PASS。
上述 logs 位于 `../../tmp/opencode/`，完整路径见 ADR；137.09s / 130.496s 仅属于根目录
源码 QA，不与下述 corrected frozen 结果混用。主执行者实际重跑 corrected-b1 frozen gates：
Pytest 854/913 in 132.35s、unittest 854 OK in 125.728s、Ruff clean、Mypy 274 files clean。
Offline wheel audit 已 PASS：116 package files、stubs/migration/RECORD/entrypoint、六项依赖
与 exact UTF-8 README parity。完整 wheel-first manual set 已 PASS，包含三类 B1 identities、
direct-await/whole-context handled-caller controls、HTTPS/native intervals/2 events/4 sends、
500/cursor/run-alive/restart/privacy/no surviving tasks、pressure/single flight/shared grace/
repeated cancellation/resources live、caps/cleanup，以及 legacy SDK/API/CLI、physical-tail/
fairness/SDK privacy/真实 PTY（HTTP_POSTS=0）。日志为
`phase5-parent-corrected-frozen-*.log` 与 `phase5-parent-wheel-corrected-*.log`。
新串行 leaf gate `bg_fdd09c27` / `ses_e48a43ac4ffe662LzAuezQruTW` 的实际结论为
APPROVE / HIGH，B1 CLOSED，无 blockers；完整持久 verdict 为
`../../tmp/opencode/phase5-delta-gate-verdict.md`，完整 reviewed fingerprints 见 ADR。
Reviewer 实际重跑 Pytest 854 passed in 147.47s、21 项 wheel-first unittest regressions、
architecture 18/178、Ruff/Mypy 274/pip check，以及 wheel-first B1/continuous/pressure/caps/
cleanup 与 before/after byte audits，日志为 `phase5-delta-gate-independent-*.log`。
Reviewer 检查了主执行者 full unittest 854 与 legacy SDK/API/CLI、physical/privacy/PTY logs，
但未独立重跑完整 unittest 或全部 legacy drivers；不得把这些 parent runs 归为独立重跑。
这是首轮 REJECT 后一次新的串行 delta review，审查四文件 code/test repair，不是 verdict-only
delta 或并行 panel。独立批准绑定已审查的 corrected-b1 字节，不覆盖后续 doc-only 字节。
每次 verdict-doc 刷新须重建并验证最终 README/metadata，最终交付工件身份与实际结果绑定
外部 ledger，不得据本 review 推定新字节 PASS；保持已批准的 code/test/config fingerprint。
后续 doc-only 工件的主执行者字节审计不构成一次新的独立 review。
Phase 5 历史文档整理记录：当次未执行测试或构建；Markdown LSP 未配置时人工审阅，未安装工具。

后续实现须保留已确认约束：WebSocket supervisor 无限重连、每次连接有超时、
backoff cap 为 60s；保留期清理排除 open DLQ origins；Apprise 尽力取消受 transport
timeout 与 lease 限制，不确定发送记录为 unknown / possibly duplicate。
