# Project Guidance

## Scope

本项目遵循 `python_message_relay_engine_design.md`，并按其 Phase 0-8 顺序实施。
当前代码已实现至 Phase 4：保留纯路由与原子 fan-out，增加按目标独立发送、租约、
尝试历史、重试恢复、Apprise adapter 与两类 DLQ CLI。主执行者最终本地验证为 PASS，
最终独立 Phase 4 gate 为 APPROVE，confidence HIGH，无 blockers；不是生产或后续阶段批准。
不要把空 `run`、Source schema-only 描述、`pending` deliveries 或后续表结构
当作采集或后台自动发送能力，也不要提前增加后续阶段功能。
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

存储契约保持不变，路由与发送通过独立 API 装配。保持 `run` 为空、`config check` 只读；
尚无 Source 执行、HTTP polling、WebSocket、retention、scheduler、完整生产 Runtime、
`status` / `db` / `queue` 命令、部署或 metrics server。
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

为保持历史规则与事务边界，路由只通过显式 Python API 使用，不接入生产 Runtime。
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

发送与管理操作已实现，但不接入空 `run`。完整契约、loopback 示例与证据归属见
`docs/decisions/phase-4-delivery.md`；主执行者最终根目录检查、源码与完整 wheel 手工重跑、
真实 PTY 和原样 ADR 示例均已通过，最终独立 gate review 为 APPROVE / HIGH，无 blockers。
首次 gate 结果无法恢复，仅为历史 INCONCLUSIVE；一次串行重试取得实际结论，不是 panel。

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

## Commands

Run from the repository root without resolving or installing anything:

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -t . -v
PYTHONPATH=src python3 -m relay_engine --help
PYTHONPATH=src python3 -m relay_engine dlq --help
PYTHONPATH=src python3 -m relay_engine run
MARKET_API_AUTH=placeholder STREAM_AUTH=placeholder \
TELEGRAM_APPRISE_URL=placeholder FEISHU_APPRISE_URL=placeholder \
PYTHONPATH=src python3 -m relay_engine config check -c configs/relay.example.yaml
```

`run` exits successfully without work. `config check` validates YAML, schemas,
references and required environment variable names. It may import trusted local
plugin Entry Points to inspect schemas, but never calls factories, resolves secret
values, writes SQLite, or accesses the network. Missing `-c`
exits 2. Entry Point imports are trusted code, not a sandbox; see
`docs/decisions/phase-1-configuration.md`.
The console script after installation is `relayctl`, targeting `relay_engine.cli:main`.
DLQ `--limit` accepts `1..1000`. Exit 0 means successful reads, `requeued` or
`already_requeued`; exit 1 means not-found, conflict or a known operation error;
exit 2 means usage error, including missing `-c` or invalid limit.

After verified dependency installation, run the configured gates:

```bash
pytest
pytest tests/architecture
ruff check .
mypy
```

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
build backend `setuptools`, dev group
`pytest`, `ruff`, `mypy`, `types-PyYAML`. Add adapter
dependencies only with the phase that uses them; Typer is optional and unused.
Phase 2's aiosqlite 0.22.1 is already user-provisioned and recorded in the lockfile.
Phase 3 added no dependencies. Phase 4 adds only the Apprise direct requirement;
the user supplied `extra/apprise` and manually installed 2.1.0. Source/tag identity
and wheel hash metadata were verified, not byte parity. Metadata-only lock refresh
used `--no-build-isolation`, temporary constraints and public PyPI, without installs.
Parent comparison preserved all 20 original package records including hashes and
added 10 SDK-related records matching installed versions; only root `.` is editable.
Pre-existing packaging/Pygments lock/runtime differences remain unchanged.
Phase 5 owns HTTPX and `APScheduler>=3.11,<4`; Phase 6 owns websockets. Don't add them early.

Keep modules under 250 nonblank, non-comment lines. Do not use `Any`, `cast`,
`type: ignore`, broad catches, or empty catches. Never log credentials, complete
webhook URLs, authorization values, or message payloads. Preserve the design input
and `docs/commit_msg.md`; stage or commit only when explicitly authorized.
如实报告实际运行命令与缺失工具。Phase 3 证据及已批准 gate 保持历史归属；Phase 4 的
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
三份 verdict 文档每次交付均须在 commit 前刷新并通过 C37-C39 CP + Focus，
并重建、验证包含最终 README 的 wheel 及其 metadata；实际结果须在外部 checkpoint ledger
中绑定对应 tree/artifact，不得从旧 QA 或 APPROVE 推定新字节已 PASS。
未执行或授权真实 Telegram/Feishu 发送。
验证仅限 Python 3.14.7/Linux，不证明 Python 3.12 或其他平台；本地检查不等于使用者验收、
后续阶段或生产批准。

后续实现须保留已确认约束：WebSocket supervisor 无限重连、每次连接有超时、
backoff cap 为 60s；保留期清理排除 open DLQ origins；Apprise 尽力取消受 transport
timeout 与 lease 限制，不确定发送记录为 unknown / possibly duplicate。
