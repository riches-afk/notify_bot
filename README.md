# relay-engine

Python >=3.12 的消息转发引擎，架构基线为单进程 `asyncio` + SQLite。
**当前 Phase 8 reviewed candidate 已获 APPROVE / HIGH，无 blockers；主执行者 source/wheel/manual/full-load QA PASS。**
已提交文档：[架构审查矩阵](docs/architecture-review.md)、[运行手册](docs/operating-runbook.md)、
[Unreleased changelog](CHANGELOG.md#unreleased)。
本阶段已授权 review/test/docs 及 source/wheel/manual/full-load QA；具体生产修复须另行批准。
核心契约、migration `0001`、wire/canonical hashes、依赖、`pylock.toml` 与版本 `0.1.0` 当前不变。
一次串行 leaf gate `bg_55393d44` 已完成，不是 panel；批准仅绑定已审查 HEAD
`c9205c4661005da102c030d2daea7cbf855de815` 的 reviewed bytes，不覆盖本次新文档或新 wheel。
精确 candidate/tree/wheel binding 与 reviewer 实跑/仅审计的归属见
[独立审查记录](docs/architecture-review.md#independent-gate-status)。
阶段起点旧外部证据不可用；新执行与工件归属记入 `../../tmp/opencode/phase8-execution-20261109.md`。
最终交付须在 verdict-doc commit 后重建并审计含最终 README 的 wheel/metadata，实际 committed
docs/tree/wheel、exact UTF-8 README parity、API/CLI/PTY/runtime 与 fresh full 10000/20000 load
结果、执行者和实际 commit identities 均须绑定当前外部 ledger；candidate PASS 不能代替这些结果，
协调者审计也不是新独立 verdict。
该要求不是早期切片提交的前置条件，不在文档内写自引用 final hash。
批准限于 Python 3.14.7/Linux 的 Phase 8 review/candidate，不是正式 v1 发布或跨平台结论。
Docker、release/tag/version freeze、完整安全审计、真实 provider 流量与生产部署均不在本次授权内。

### Historical Phase 7 Status

**历史 Phase 7 非 Docker Runtime/CLI 已实现；源码、source/wheel/manual 与负载 QA PASS，独立 APPROVE / HIGH，无 blockers。**
`run -c PATH` 现在启动前台 HTTP/WS pipeline，另有只读运维、在线备份、显式迁移和自动 retention。
契约、实际执行归属及 reviewed-byte binding 见 [Phase 7 决策](docs/decisions/phase-7-runtime.md)。
独立批准只绑定已审查 candidate 与 wheel，不自动覆盖后续文档或新工件；每次交付须由主执行者
重建并审计含最终 README 的 wheel/metadata，实际身份与 parity 结果绑定外部 execution ledger。
全部 Docker 工作由使用者明确延期，不是待安装的 blocker；本阶段不包含 Phase 8 release/tag、
完整安全审计、真实 provider 流量或生产部署批准。
验证仅限已有 Python 3.14.7/Linux 环境；Python >=3.12 是要求，不代表跨版本或平台验证。

### Historical Phase 4/5/6 Status

以下证据只属于各阶段原有 reviewed bytes，不批准 Phase 7；旧空 `run` 描述仅为历史行为。
**Phase 6 已实现：显式 WebSocket/混合采集的源码与 wheel 本地 QA PASS；独立 APPROVE / HIGH，无 blockers。**
入口为 `application.streaming.open_streaming`，不是 CLI daemon；接口、执行归属与完整
review binding 见 [Phase 6 决策](docs/decisions/phase-6-websocket.md)。批准仅绑定已审查的
`review-code-v3` 字节，不覆盖后续 Markdown、使用者验收或生产部署。最终 doc-only 身份与
实际 README/wheel parity 结果须在主执行者重建审计后绑定外部 execution ledger，不能从本批准推定通过。
下述 Phase 4/5 历史批准保持各自范围，不覆盖 Phase 6。
Phase 5 已实现：通过显式连续 HTTP API，连接 polling、持久化入站、
纯路由、按目标独立发送、APScheduler、背压与停机收尾。保留 Apprise adapter、租约、
尝试历史、重试恢复，以及 `routing` / `delivery` 两类 DLQ 查看与重投。
Phase 5 当时 CLI `run` 仍为空，不是该 pipeline 的启动命令，也没有 `run -c PATH` 接线。
**Phase 5 历史状态：源码与已审查工件 QA PASS；独立 APPROVE / HIGH，B1 CLOSED，无 blockers。**
首轮候选版（candidate1）的主执行者源码与 wheel metadata/API/loopback QA 已局部 PASS，
但其 B1 复现证明同步 `scheduler.start()` 异常 A 被后续 `scheduler.aclose()` 异常 B 覆盖，
未观察到资源泄漏或未收尾任务；首轮独立 gate 的 REJECT / HIGH（B1，MEDIUM）保留为历史。
2026-11-08 已完成四文件根修复及主执行者 corrected-source QA：
Pytest 854 passed / 913 subtests、unittest 854 OK、Ruff/Mypy clean；包含 session 与
composition 的异常归属修正。主执行者已实际通过 `corrected-b1` frozen gates 与完整 wheel
metadata/API/manual QA；随后一次新的串行独立 delta gate `bg_fdd09c27` 返回上述批准与 B1 closure，
不是并行 panel。独立批准仅绑定已审查的 `corrected-b1` fingerprints，不覆盖后续文档字节。
每次 verdict-doc 刷新须重建并验证最终 README/metadata，最终交付工件身份与实际结果绑定
外部 ledger，不得据本 review 推定新字节 PASS。
candidate1 历史、修正源码与工件证据、两次实际 verdict、review binding 及重跑命令见
[Phase 5 决策](docs/decisions/phase-5-polling.md#verification-status)。
Phase 4 的历史最终本地验证为 PASS；最终独立 gate 为 APPROVE，confidence HIGH，无 blockers，
仅绑定 [Phase 4 决策](docs/decisions/phase-4-delivery.md#verification-status) 中的历史 tree 与工件。
Phase 4 结果不批准 Phase 5；上述验证与独立 gate 均不等于使用者验收、后续阶段或生产批准。
实施依据为 `python_message_relay_engine_design.md`，按 Phase 0-8 顺序推进，不以占位行为冒充已实现能力。

## Current Commands

With the declared dependencies already provisioned, run from the repository root
without installing or resolving anything:

```bash
PYTHONPATH=src python3 -m relay_engine --help
PYTHONPATH=src python3 -m relay_engine run --help
PYTHONPATH=src python3 -m relay_engine config check --help
PYTHONPATH=src python3 -m relay_engine dlq --help
MARKET_API_AUTH=placeholder STREAM_AUTH=placeholder \
TELEGRAM_APPRISE_URL=placeholder FEISHU_APPRISE_URL=placeholder \
PYTHONPATH=src python3 -m relay_engine config check -c configs/relay.example.yaml
```

`config check -c PATH` / `config check --config PATH` securely loads YAML,
rejects duplicate keys and unknown fields, validates built-in plugin schemas,
references, secret environment names and routing snapshots. It may import
trusted local plugin Entry Points to inspect schema metadata; it does not call
factories, resolve secret values, perform network I/O or write a
database. Missing required arguments and unknown commands exit with status 2.
The example requires the four environment variable names listed in `.env.example`
to exist; their contents are never included in the snapshot or command output.
**Migration from naked `run`:** `run` now requires `-c PATH` / `--config PATH`;
omitting it exits 2 instead of silently succeeding. With a real operator configuration,
it validates/preflights, opens or migrates SQLite, persists the original snapshot and
runs acquisition, routing and dispatch until stop or fatal failure. Clean stop/drain
exits 0, fatal failure exits 1, and usage errors exit 2. Startup may perform network
I/O after preflight, so don't use the provider example with placeholder credentials.

`configs/relay.example.yaml` 含启用的 `ws_json`，只读配置检查仍支持其 schema。
旧 `open_polling` 仍不执行 WebSocket，调用者须显式禁用或移除该 Source 并保持 route
references 有效，否则在 SQLite 与网络 I/O 之前拒绝启动。Phase 6 入口是独立的
`open_streaming`，Phase 7 Runtime 复用它；示例中的远端地址不是本地可运行服务，也未授权真实
provider 流量。上面的 placeholder 命令仅用于只读 `config check`，不用于 `run`。

After the project has been installed in the verified development environment,
the console script exposes the same entrypoint:

```bash
relayctl --help
relayctl config check -c configs/relay.example.yaml
```

For actual operation, `PATH` is an operator-supplied configuration with the intended
`storage.sqlite_path`; relative storage paths are relative to the working directory.
`DEST` is a new backup path in an existing parent directory. These are command forms,
not instructions to run the provider example:

```bash
PYTHONPATH=src python3 -m relay_engine run -c PATH
PYTHONPATH=src python3 -m relay_engine status -c PATH
PYTHONPATH=src python3 -m relay_engine health -c PATH
PYTHONPATH=src python3 -m relay_engine queue list -c PATH --limit 50 --status retry
PYTHONPATH=src python3 -m relay_engine db migrate -c PATH
PYTHONPATH=src python3 -m relay_engine db backup -c PATH --output DEST
```

An already installed `relayctl` exposes the same commands. `status` and `health`
emit the JSON `StatusReport`: `database`, nullable `runtime`, and `healthy`.
`status` exits 0 on a valid DB read even without a live Runtime; `health` exits 0
only for a verified `running` observation, heartbeat age in inclusive `0..15s`
using `CLOCK_BOOTTIME`, and a successful read-only DB probe. Otherwise health exits 1.
These reads and `queue list` use existing-only `mode=ro`, `query_only` SQLite,
including committed live-WAL data, without SDK/plugin imports, secrets, DB creation
or migration. Missing/incompatible DBs fail rather than being initialized.
Queue output contains safe routing/delivery metadata only; `--limit` defaults to 50
and accepts `1..1000`, and optional `--status` accepts `pending`, `sending` or `retry`.

`db migrate` explicitly permits create/migrate under exclusive cooperative ownership,
without plugin/SDK discovery or secrets. It refuses an active Runtime owner.
`db backup` needs an existing compatible source, never creates/migrates it, and may
run while a Runtime owns it. It uses Online Backup, rejects source aliases and every
existing destination, and reserves a new private file. Failure/cancellation normally
leaves that reservation empty for operator inspection/removal; only normal success
confirms a usable backup. Filesystem failures can prevent invalidation, so never use
a failed artifact. Keep backups private because they contain messages. There is no
manual retention command. Known operation failures exit 1; usage errors exit 2.

Existing DLQ commands retain their contracts:

```bash
PYTHONPATH=src python3 -m relay_engine dlq list -c PATH --limit 50
PYTHONPATH=src python3 -m relay_engine dlq show -c PATH DEAD_LETTER_ID
PYTHONPATH=src python3 -m relay_engine dlq requeue -c PATH DEAD_LETTER_ID
```

`list` / `show` open the existing database read-only, see committed live-WAL data,
and don't create or migrate it, import plugins, or require secret availability or
the SDK. Output is safe JSON metadata only; `show` includes the latest 100 attempts
with total/omitted counts and a truncation flag, not content, destination, URLs,
tokens, remote IDs or raw error text. `--limit` defaults to 50 and accepts `1..1000`.
`requeue` validates historical bindings and relevant current credentials without
sending. It changes durable state only; callers must run the workers afterward.
Exit codes: 0 for successful reads, `requeued` or `already_requeued`; 1 for
not-found, conflict or known operation errors; 2 for usage errors, including
missing `-c` or an invalid limit.

## Durable Inbox API

Phase 2 的独立持久化 API 保持原有行为，不自行启动 Runtime、采集或 workers；Phase 7 另行装配。
完整可运行示例见 [Phase 2 存储决策](docs/decisions/phase-2-durable-inbox.md#public-api-example)，
使用临时数据库验证重复提交、重开恢复和备份恢复，不访问网络或读取密钥。

Use `async with open_inbox(SqliteSettings(Path(...))) as repo`, persist
`parsed.snapshot`, then pass a `BatchCommit[DedupPolicy]` with `ExternalIdDedup()`
to `commit_batch`. The additive `DurableInboxRepository` port also exposes
`get_checkpoint`, `list_due_events(now_ms, limit)` with `1 <= limit <= 1000`,
`load_snapshot`, and `backup(destination: Path)`. No SQLite connection crosses
the public port. `open_inbox` still exposes only this storage port; Phase 3 adds
a separate routing composition and adapter rather than changing its behavior.

`ExternalIdDedup` uses NFC normalization and whitespace trimming, preserves case,
and scopes uniqueness by `source_id`. `ContentWindowDedup` instead hashes only
canonical content into fixed receipt-time buckets. 它是弱去重：同桶内真实相同事件会
合并，跨桶重传会重复，不能承诺强幂等。取消已排队的 `COMMIT` 也可能已经提交，恢复时
须读取持久化 checkpoint 并按去重契约安全重放，不能把取消等同于回滚。

SQLite uses serialized same-connection reads/writes, `BEGIN IMMEDIATE`,
`foreign_keys=ON`, `busy_timeout` (default 5000 ms), and `WAL + FULL`.
Migration `0001` is versioned and never resets existing data. Use a reliable
local persistent volume with supported WAL locking. Call `backup(Path(...))`
for SQLite Online Backup; never copy a live `.db` file on its own.

## Routing API

Phase 3 的 [公共 API 示例与决策](docs/decisions/phase-3-routing.md#public-api-example)
使用临时 SQLite、合成 JSON 事件和占位环境映射，不采集、不发送，也不读取真实密钥。
该示例仅演示路由，不执行发送。Phase 4 的发送装配是独立入口，不改变原路由 API。

Use `application.routing.open_routing(settings, *, retry_policy=..., registry=None,
clock=..., jitter=...)` as an async context manager. It yields a `RoutingSession`
with `repository` and `worker`, but starts no tasks. Persist `parsed.snapshot`
before `commit_batch`, then explicitly await `worker.run_once(limit=50)` or own
the task running `worker.run(wait=...)`. `run_once` returns events visited, not
deliveries created or successful routes; repository scan limits remain `1..1000`.
The run loop scans every second by default; `notify()` accelerates a scan.
`stop()` finishes the current event without starting another, and context exit
stops and drains active routing before closing SQLite.

The six pure processors are `keyword_filter`, `json_field_filter`, `text_replace`,
`json_to_text`, `text_prefix`, and `json_compact`. Routing compiles each event's
historical snapshot, validates its bytes before cache lookup, and isolates nested
message data per route and Processor. A whole event's fan-out and `routed` state
commit atomically; unmatched or fully filtered events also become `routed`.
Terminal events can't add or overwrite deliveries. Typed routing failures retry
with bounded exponential backoff and jitter; the third failure by default
atomically marks the event `dead` and creates an open routing DLQ record.

## Delivery API

[Phase 4 决策与 loopback 示例](docs/decisions/phase-4-delivery.md#public-api-example)
给出临时 SQLite、合成事件和仅绑定 `127.0.0.1` 的完整装配流程。主执行者已运行该示例，
观察到 `inserted=1 routed=1 claimed=2 http_requests=2`；不读取真实凭证、不采集、不向真实平台发送。

Use `application.delivery.open_delivery(settings, *, config, secrets,
retry_policy=None, dispatch_settings=None, registry=None, clock=..., monotonic=...,
jitter=...)`. It yields `DeliverySession(repository, dispatcher)` and starts no
tasks. Defaults derive from `config.retry`, `config.workers` and `config.engine`.
Enabled Clients validate their current targets without network I/O before SQLite
is opened or created; Source credentials aren't required by this composition.
The generic Client policy requires `lease_seconds > timeout_seconds + 5`.

Explicitly await `dispatcher.run_once(limit=50)` or own its `run(wait=...)` task.
`run_once` returns claims obtained, not successes; it examines at most `limit`
candidates (`1..1000`) and drains its jobs. The run loop keeps periodic scans while
sends are active. `notify()` only accelerates scans; overlapping invocations raise
`ValueConstraintError`. Default admission is global 4, per Client 2 and per target 1,
with a 120-second lease, one-second scans and 30-second shutdown grace. Optional
burst-one rates are debited at `Client.send` entry, not on failed claims.

Each Apprise attempt calls one notifier's public synchronous `NotifyBase.notify`
in an application-owned bounded pool. Text is unchanged at the SDK boundary;
JSON becomes canonical UTF-8 plain text. SDK trimming, splitting and provider
limits still apply. An exactly empty rendered body is rejected permanently
without HTTP; other SDK `False` results are `unknown`. SDK retry is forced to 0
and socket timeouts override URL values; no remote message ID is invented.

The default six-attempt budget includes the first send. Each target retries
independently; a successful sibling isn't resent. Token CAS rejects stale results.
Timeout and lease recovery retain an `unknown` attempt even when the delivery
becomes `dead`. Manual requeue retains delivery ID and lifetime history, resets
only the cycle budget, and leaves an old requeued DLQ ID a permanent no-op.
Historical rules never fall back to current rules. Keep stable Client/target/plugin
bindings and destination references compatible; drain or migrate before changing
their meaning.

Context exit stops and drains dispatch before closing SQLite, Clients, runner and
SDK logging protection. Logical timeout records `unknown` / `send_timeout` only
after physical drain. Shutdown/external cancellation instead leaves `sending`
for lease recovery. Grace can trigger cancellation but can't kill a thread, so
physical drain may take longer. Delivery is at-least-once attempts, not exactly-once;
uncertain sends may duplicate. No hard-stop or strict-order guarantee is made.

## Continuous HTTP Polling API

为显式接入采集而不改变旧 API，Phase 5 新增
[`application.polling.open_polling`](docs/decisions/phase-5-polling.md#public-api)。
调用者提供已验证的 `ParsedConfiguration`、`SecretProvider`、非阻塞 `PollingReporter`
以及指向预期数据库的 `SqliteSettings`；不把完整示例配置冒充可直接运行的 pipeline。

Use `open_polling(settings, *, parsed, secrets, reporter, registry=None,
scheduler_factory=None, max_decoded_response_bytes=33_554_432, clock=..., jitter=...)`.
The async context manager preflights Sources, Clients and routing before opening
SQLite, then persists `parsed.snapshot`. Entry starts no jobs, workers or HTTP.
The session exposes `repository`, `deliveries`, `run()`, `stop()` and `aclose()`.
Explicitly await `session.run()` or own its task; one invocation runs continuously
until stop/failure. A session can't overlap or restart. The caller owns signals.
Context exit stops admission and physically drains work before resources close.
The first shutdown grace budget requests cancellation on expiry, not a hard stop.

The default SourceRuntime binds an executable HTTP factory per enabled built-in HTTP Source;
canonical `builtin_registry()` Source entries stay schema-only. A supplied shared
`Registry` must provide the executable Source, Client and Processor factories
required by the configuration. `HttpOptions`, validators, `PollingSource.fetch`,
`PluginFactory.create` and historical snapshot hashes retain their contracts.

Each tick fetches one HTTPS `GET` page with TLS verification, redirects off and no
hidden retries or pagination. Mapping preserves item order, uses object-key paths,
and requires nonblank string external IDs when configured. JSON content may be
null; text must be a string. Cursor mapping is paired and atomic with ingestion;
a null next cursor retains the checkpoint, while a missing cursor fails the page.
Defaults are 100 events per batch, 256 KiB per serialized event and a reducible
32 MiB decoded-response cap. Storage enforces the smaller caller/engine event and
batch caps for every Source, preserving the caller's database path and busy timeout.
The response cap isn't a whole-process memory bound.

Backlog counts pending incoming events plus pending/retry/sending deliveries,
including future retries. At `B >= soft`, fetch pauses; `B >= hard` reports hard
pressure. Ticks resume acquisition at `B < soft` while workers keep draining.
这是采集门控，不是严格容量预留；在途批次和 fan-out 仍可能越过阈值。

Known HTTP response-cleanup `httpx.RequestError` failures become `SourceError("request")`.
HTTPX/httpcore 日志过滤通过 `ContextVar` 限于 owned Source I/O 与收尾，保留外部 HTTP/
application markers。Polling storage 的 `aiosqlite` filter 则从 connection entry
覆盖到物理关闭与首次 public stop acknowledgement，期间会全局抑制该共享 logger，
包括无关使用者；最后一个 owned context 退出后恢复，不改 logger levels。
旧 openers 在 guard 外保持原行为。这些防护不是任意 SDK/plugin 日志沙箱；
可信插件的意外异常仍传播，不能保证所有 traceback 都不含敏感信息。

## WebSocket And Mixed Acquisition API

Phase 6 沿用同一 SQLite、Router、Dispatcher 和 `PollingSession`，不切分原始快照。
本段验证数字与 verdict 均为 Phase 6 历史，不能当作 Phase 7 QA。
主执行者 `review-code-v3` Pytest 1055 tests / 1045 subtests、unittest 1055 OK，源码与
完整 wheel API/CLI/manual QA 均 PASS。一次串行独立 gate `bg_cf28da10` 返回
APPROVE / HIGH，无 blockers；reviewer 独立重跑完整 suites、两种来源的 manual/PTY 与
201 项 wheel-first regressions。精确时间、工件 hashes 及未独立重跑的项目见 ADR。
该入口仍是显式 Python API；Phase 7 Runtime 在其外层管理进程生命周期。

Use `application.streaming.open_streaming(settings, *, parsed, secrets,
reporter: PollingReporter, stream_reporter: StreamReporter, registry=None,
scheduler_factory=None, max_decoded_response_bytes=33_554_432,
max_message_bytes=1_048_576, clock=..., jitter=..., outcomes=None)` as an async context manager.
Preflight precedes SQLite; entry persists the original `parsed.snapshot`, but
starts no jobs, workers or network I/O until explicit `session.run()`.
The existing `repository`, `deliveries`, `run`, `stop` and `aclose` surface remains;
one-shot execution, caller-owned signals and the first shared shutdown grace apply.
Grace expiry requests cancellation; all owned work must physically drain before resources close.

Default composition binds executable HTTP/WS factories. A supplied `Registry`
must provide all required executable Sources, Clients and Processors; canonical
`builtin_registry()` Source entries remain schema-only. Old `open_polling` and
`open_source_runtime` remain HTTP-only and reject enabled `ws_json`.

`WsJsonSource` owns one logical establishment with at most one established WSS
session. Only `WebSocketSupervisor` reconnects indefinitely, with a one-second
base and a final jittered delay capped by `reconnect_max_seconds <= 60`.
Any durable batch progress, including duplicate commits, resets the backoff.
Generic `ws_json` keeps `resume_supported: Literal[False]` and never updates a
checkpoint; custom replay requires an explicit typed policy and a real upstream protocol.
Valid UTF-8 JSON text/binary messages yield one event per batch. Invalid application
messages are skipped and safely reported on the same connection; SDK message-size
overflow may close the transport instead. No fabricated ID or time cursor is used.

WSS verifies TLS, uses protocol Ping/Pong, per-establishment timeout, bounded
subscription/close, `max_queue=1` and `compression=None`. The caller can reduce
`max_message_bytes` to a positive integer at most 1 MiB. Storage applies the smaller
caller/engine caps to every Source, defaulting to 256 KiB per event and 100 per batch.
这些限制不是整个进程的内存上限。SDK 17.4 的 public `connect` 固定原始 host/effective
port 并设置 `proxy=None`：允许单次 overall `open_timeout` 内有界的 same-origin redirects，
在目标请求前拒绝 cross-origin 与 TLS downgrade，包括任意 secret-header 名称。
该 origin 的所有路径均视为凭证可信域；
不能称为禁用全部 redirects 或严格一次 TCP attempt。

Backlog includes pending events and pending/retry/sending deliveries, including
future retries. At `B >= soft`, close/drain the stream and wait; hard pressure
escalates reporting, and `B < soft` resumes while workers keep draining.
`gap_risk` with `backpressure`, `disconnect` or `shutdown` warns of possible loss
for non-replayable Sources, not measured loss or a no-loss guarantee.
这不是容量预留。每批先提交再取下一批；已接纳的 commit 在共享 grace 到期前继续收尾，
取消已排队的 `COMMIT` 仍可能代表成功，恢复须遵守 durable checkpoint/replay 契约。

Owned SDK protocol/cleanup uses a dedicated unregistered logger with `NullHandler`
and `propagate=False`, preserving outside WebSocket/application markers without
global level changes. Shared `aiosqlite` suppression retains the global side effect
documented above. Typed reporters exclude raw URLs, credentials, payloads and SDK
close text; unexpected trusted-plugin/reporter/storage errors are fatal, not ordinary
reconnect failures. 这不是任意插件日志沙箱，也不保证所有 traceback 都不含敏感信息。
使用范围、源码重跑命令与已完成的主执行者/独立验证证据见
[Phase 6 验证](docs/decisions/phase-6-websocket.md#verification-status)。

## Runtime And Operator Limits

Use `application.runtime.Runtime(config_path: Path, *, session_factory=None)`, then
explicitly await `runtime.run()`. `runtime.stop()` requests shutdown; `await runtime.aclose()` stops
and drains it. Instances can't overlap or restart. The optional `SessionFactory`
accepts `settings`, `parsed`, `secrets`, `reporter`, `stream_reporter` and `outcomes`,
and returns an async context manager yielding `PollingSession`.
`bootstrap.run(config_path: Path)` is the synchronous foreground entrypoint owning
`SIGINT`/`SIGTERM`. Its handler latches stop synchronously and queues shutdown work
to avoid signal-handler admission reentry. Earlier openers remain inert on entry;
their callers still explicitly run work and own tasks/signals. `open_streaming` adds
only optional `outcomes: OutcomeObserver | None = None` for acknowledged repository
observations; `builtin_registry()` Sources remain schema-only.

Linux ownership is cooperative and applies to the new Runtime and `db migrate`,
not to old explicit openers or arbitrary SQLite writers. Use a trusted local WAL
filesystem. The selected DB parent must be owned by the effective UID and not
group/world writable; symlink paths and hardlinked DBs aren't supported. A sibling
`.<dbname>.runtime` directory uses `0700`, with `owner.lock` and `snapshot.json`
at `0600`. Never unlink/replace `owner.lock`: its stable `flock` inode remains owned
through all physical drain. Live DB/directory/lock swaps and forking an owner are
unsupported. Read-only inspection doesn't create SQLite or sidecar files.

The atomic sidecar is bounded to 256 KiB. Public reads verify boot identity, PID,
process start ticks, PID/time namespaces and DB device/inode. A stale or invalid
sidecar can't hide durable DB gauges, whose SQL `as_of_ms` is separate from the
filesystem footprint's `sampled_at_ms`. The event loop samples a heartbeat and
drains bounded log records every 5 seconds, including during physical shutdown.
Freshness means a recent observation, not instantaneous liveness or provider health.
A quiet WebSocket isn't a fault. Source `last_success_at_ms` is process-local,
starts unknown after restart, and advances on acknowledged `poll_ok` / `stream_ok`,
including valid empty/all-duplicate batches, not handshake or checkpoint timestamps.

Owned JSON logs go to stderr at `engine.log_level`; they exclude payloads, tokens,
URLs and raw expected SDK errors. Correlation IDs are log fields, not metric labels.
Every 60 seconds the Runtime emits 27 fixed process-observed aggregate counts as INFO logs,
separate from current SQL gauges and logging-failure counts. They reset on restart
and aren't durable all-time totals; SQL counts describe retained inventory.
Unavailable latency and dead/retry totals aren't fabricated. The bounded record
buffer may drop diagnostics, not durable work. This scoped logger and existing SDK
guards aren't a sandbox for arbitrary trusted-plugin logs or tracebacks.

Hourly retention uses `storage.retention_days` (default 30), at most 10 chunks of
100 parent event families. Each transaction protects open routing/child-delivery
DLQ origins, active children, recent/missing completion times and unfinished attempt
histories before atomically pruning eligible events, deliveries and attempts.
ALL DLQ markers, snapshots and checkpoints are retained indefinitely; an already
requeued DLQ ID remains a no-op. Pruning ends dedup protection for deleted event IDs.
No `VACUUM`, hard SQL-row/time bound or disk-size cap is promised.

The default delivery lease remains 120 seconds. The shared shutdown grace defaults
to 30 seconds and requests cancellation, not forced thread termination. Native SDK
timeouts and physical send/DB/log tails may outlast grace; keep ownership/resources
until drain completes. Uncertain attempts remain `unknown` and possibly duplicate.
Don't copy a live `.db` alone or replace it under an owner; use Online Backup, stop
all cooperating and legacy writers before switching to a restore, and preserve
historical bindings. Source and wheel recovery controls passed live Online Backup
and resumed original pending IDs from both the original DB and its backup, with
historical bindings intact. See [Phase 7 backup evidence](docs/decisions/phase-7-runtime.md#backup-and-restore).

## Tests And Checks

以下 Phase 7 结果及旧 ledger binding 仅为历史记录，不是 Phase 8 新结果或当前交付指令。

Phase 7 的源码、architecture、source/wheel API/CLI、真实 PTY、恢复与停机 controls、
预声明负载 QA 均已 PASS。主执行者实际完成 Pytest **1377 passed in 337.62s**、
unittest **1377 OK in 314.995s**、architecture **30 passed in 0.63s**；Ruff、
Mypy **425 files** 与 `pip check` clean。Wheel-first API 回归为 **266 OK in 128.269s**，
确认 **141** 个 main-runner relay module origins；另有 **12** 项 cold regressions，**2.118s**。

主执行者亲自完成 source 与 wheel 各 **10,000 unique inputs / 20,000 successful deliveries**，
均有 **20,000** 次成功 durable attempts 与 SDK sends，backlog/DLQ 为 **0**，身份 digests 一致。
两次分别用时 **612.4387545s / 595.8191758s**，daemon peak RSS **98.39 / 98.89 MiB**，
同等 durable-drained checkpoints 间 tail growth **6.15 / 5.79 MiB**，均满足预声明预算。
这是加速 loopback 模拟，不是 24-hour soak、真实 provider 吞吐或通用内存上限证明。
WSS wire frames 是稳定 ID 的 fixture 重放，不能当作 unique inputs 或 generic resume/no-loss 保证。

一次串行独立 gate `bg_4b145e92` 返回 **APPROVE / HIGH，无 blockers**。Reviewer 亲自重跑
Pytest **1377 in 331.84s**、architecture **30 in 0.64s**、Ruff/Mypy/pip，以及 wheel-first
**176 tests in 126.643s** 和额外 **19 backup tests in 2.328s**；另实际完成 source/wheel
blocked-loop、真实 PTY 与 before/after **445-file** byte/lock/wheel audits。
完整 unittest、两次完整负载、构建、resolver、tool self-tests 与 LSP 仅审计主执行者证据，
不是 reviewer 重跑；本阶段没有完整安全审计。

[Phase 7 验证表](docs/decisions/phase-7-runtime.md#verification-status) 记录准确归属与工件，
[重跑指令](docs/decisions/phase-7-runtime.md#verification-instructions) 列出已验证的 acceptance/control
driver 命令。[Manual fixtures](tests/manual/README.md) 只提供 test-only API/flags；其编写时的
component-only / PENDING 说明不是本阶段最新结论。
独立批准绑定 reviewed bytes，不覆盖后续 doc-only 工件。主执行者每次交付须重建并审计
含最终 README 的 wheel/metadata；final doc/tree/wheel、exact README parity 与实际 commit
identities 均绑定外部 `../../tmp/opencode/phase7-execution-20261109.md`，不在本文写自引用 final hash。
使用者已授权 QA 后自动 atomic commits，不 push；授权和提交计划不是已执行提交的声明。

The tests use standard-library `unittest` classes and are also collected by Pytest.
Run the complete suite locally without installing tools:

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -t . -v
```

Once the declared development dependencies are available:

```bash
python3 -m pytest
python3 -m pytest tests/architecture
python3 -m ruff check .
python3 -m mypy
python3 -m pip check
```

重跑使用真实 TLS、native intervals、临时 SQLite 和 fake Client 的源码 API 示例：

```bash
python3 -m pytest -v tests/application/test_polling_session_https.py
```

该 harness 使用已有 OpenSSL 临时生成证书/密钥，只连接 loopback；`tests/` 不随 wheel
交付。这不是 installed-wheel 示例或真实 provider QA。完整修复回归及 CLI 重跑命令见
[Phase 5 验证指令](docs/decisions/phase-5-polling.md#verification-instructions)。
Phase 6 的 WSS、混合采集与生命周期源码测试命令见
[Phase 6 验证指令](docs/decisions/phase-6-websocket.md#verification-instructions)；实际 PASS 与
独立 APPROVE 的字节范围见该 ADR 的 verification status，不由旧阶段结果推定。

`pyproject.toml` configures Pytest's `src` import path, Ruff's Python 3.12 target,
and strict Mypy checks for both source and tests. CLI tests execute fresh Python
processes; architecture tests cover absolute and relative imports, aliases,
`from relay_engine import clients`, nested imports and type-only imports.

## Architecture

为防止各阶段实现互相耦合，业务层只通过 `domain` 与 `contracts` 交互；
`application` 负责唯一的运行时编排，`bootstrap.py` 与 `cli.py` 只负责装配和启动。

| Path | Responsibility / Allowed Project Dependencies |
| --- | --- |
| `src/relay_engine/domain/` | Pure values; own layer, stdlib, Pydantic; no I/O |
| `src/relay_engine/contracts/` | Public ports; own layer, domain, stdlib |
| `src/relay_engine/sources/` | Acquisition; own layer, domain, contracts, upstream SDKs |
| `src/relay_engine/processing/` | Pure computation; own layer, domain, contracts |
| `src/relay_engine/clients/` | Delivery adapters; own layer, domain, contracts, destination SDKs |
| `src/relay_engine/infrastructure/` | External drivers; own layer, domain, contracts |
| `src/relay_engine/application/` | Orchestration and dependency injection |
| `src/relay_engine/bootstrap.py` | Start the runtime on `asyncio` |
| `src/relay_engine/cli.py` | Parse CLI arguments and dispatch entrypoints |
| `tests/architecture/` | AST import policy and tests of the policy itself |

`sources`, `processing`, and `clients` cannot import each other or orchestration,
storage, or infrastructure implementations. `domain` and `contracts` cannot import
implementations. Processing cannot import network, DB, scheduling, or Apprise APIs.
The AST guard reports the importing module, line, and forbidden dependency.
Dynamic imports, service locators, and indirect I/O require code review; the guard
is not a sandbox. Empty package initializers must not re-export implementations.

SQLite 已作为 Durable Inbox 的持久化事实来源；内存信号不得替代持久化任务。
`RoutingSnapshot` 定义在 `domain/inbox.py`，配置解析与 Repository 共用该值对象。
快照按去敏路由投影生成 canonical SHA-256，持久化时验证内容与哈希，数据库 trigger
禁止 `UPDATE`。实际凭证值不进入快照；管理员仍须保证路由字面量不含密钥。

配置用内置 Source registry 仍是 schema-only；Phase 5 的 SourceRuntime 绑定真实 HTTP
factory，Phase 6 streaming composition 另绑定 HTTP/WS factories；
路由与发送装配使用真实 Processor/Client 工厂，`config check` 不执行 factory。
`CompiledRoutingConfig` 属于 `contracts`，
谓词、路由错误与重试策略属于 `domain`；既有配置与快照 wire models 仍属于 `infrastructure`。
`open_routing_inbox` 增加路由端口和 raw snapshot envelope 读取；原 `load_snapshot` 仍严格校验。
独立的 `open_delivery_inbox` 暴露 `DeliveryRepository`，不扩大旧端口或泄露 SQLite 连接。
Phase 5 的 polling storage 新增 backlog 端口并共享连接，不扩大旧 openers；
Phase 6 入口复用该 storage，既有 migration `0001` 不变。Phase 7 在 application 装配
Runtime、运维与 retention，不改变历史 wire/hash、旧 opener 行为或 schema-only registry。
仍无 metrics server，也不声称已获生产部署批准。
密钥、完整 webhook URL 和消息 payload 不得进入日志。SDK 日志防护覆盖已审计的实际
Apprise/transport emitters 与物理收尾，但不是任意插件的安全沙箱；仅安装可信代码。

## Dependency Resolution

All third-party repositories belong under `extra/`: the user clones them
from GitHub and manually installs dependencies from those local clones.
Agents must not clone repositories or install libraries, including via `pip install`.
`extra/` holds local upstream checkouts and is excluded from phase commits.
Report newly required phase dependencies; verify availability, versions, APIs
and compatibility after the user provisions them.

`pylock.toml` records the dependency resolution performed with `pip 26.2.2`
on Python 3.14/Linux. It is intentionally scoped to that interpreter and
platform; Python 3.12 and other platforms have not been verified.

Exact manifest requirements for the lock step:

```toml
[build-system]
requires = ["setuptools"]
build-backend = "setuptools.build_meta"

[project]
requires-python = ">=3.12"
dependencies = ["pydantic>=2,<3", "PyYAML>=6,<7", "aiosqlite>=0.22.1,<0.23", "apprise>=2.1.0,<2.1.1", "httpx>=0.28.1,<0.29", "APScheduler>=3.11,<4", "websockets>=17.4,<18"]

[dependency-groups]
dev = ["pytest", "ruff", "mypy", "types-PyYAML"]
```

Phase 1 adds PyYAML for safe configuration loading and types-PyYAML for checks.
Phase 2 adds `aiosqlite>=0.22.1,<0.23`; the user has already provisioned 0.22.1,
which is recorded in the current lockfile. Phase 3 adds no dependencies and
doesn't change the manifest or lockfile.
Phase 4 adds only `apprise>=2.1.0,<2.1.1` to direct requirements. The user provided
`extra/apprise` and manually installed Apprise 2.1.0; source/tag and published wheel
hash metadata were verified, not installed-source/wheel byte parity.
For Phase 4, the sole PEP 751 lock was refreshed by metadata resolution without installation:
the parent verified all 20 original package records, including hashes, unchanged,
10 new SDK-related records matching installed versions, and only root `.` editable.
Pre-existing lock/runtime differences for packaging and Pygments remain unchanged.
Tool and build-backend requirements remain unconstrained in the manifest; resolved
versions are recorded in `pylock.toml`. `argparse` replaces optional Typer.
Phase 5 adds `httpx>=0.28.1,<0.29` and `APScheduler>=3.11,<4`. The user provisioned
HTTPX 0.28.1 and APScheduler 3.11.3 through pip. The Phase 5 resolver-generated lock had
36 records: all 30 earlier records/hashes preserved plus HTTPX, APScheduler,
AnyIO 4.16.0, httpcore 1.0.9, h11 0.16.0 and tzlocal 5.4.5. Only root `.` is editable;
the old packaging/Pygments runtime-lock differences remain. Neither new direct SDK
has `direct_url` metadata, so this isn't a local-checkout or wheel-byte-parity claim.
Phase 6 adds the seventh requirement `websockets>=17.4,<18`; the user provisioned
17.4 through pip. Metadata-only resolution performed no installation or cloning:
the lock now has 37 records, with all 36 previous complete records/hashes unchanged
and only root `.` editable. Installed websockets has no `Requires-Dist` or `direct_url`
metadata; this doesn't prove local-checkout origin or installed-wheel byte parity.
The old packaging/Pygments differences remain. Receipt paths and platform limits are in
[Phase 6 dependency provenance](docs/decisions/phase-6-websocket.md#dependency-provenance)。
本次文档整理没有安装或克隆；不提前增加后续阶段依赖。

## Historical Phase 4 Evidence

Phase 3 的最终 gate 已批准，该结果不批准 Phase 4。主执行者亲自完成的 Phase 4 最终
根目录检查、源码与完整 wheel loopback QA、真实 PTY 和原样 ADR 示例均已通过，归属见
[验证记录](docs/decisions/phase-4-delivery.md#verification-status)。Phase 4 自身的最终独立
gate 已返回 APPROVE / HIGH，无 blockers，绑定 116-path frozen review tree
`e472c0308fb201e55c3d7c5c5f69f45e7df1e81a`。首次结果无法恢复，仅为历史 INCONCLUSIVE；
一次串行重试取得实际结论，不是 panel。39-prefix CP + Focus 已全部通过并由主执行者审计。
三份 verdict 文档每次交付均须在 commit 前刷新并通过 C37-C39 CP + Focus，
并重建、验证包含最终 README 的 wheel 及其 metadata；实际结果须在外部 checkpoint ledger
中绑定对应 tree/artifact，不得从旧 QA 或 APPROVE 推定新字节已 PASS。
验证仅限 Python 3.14.7/Linux；Python 3.12、其他平台及真实 Telegram/Feishu providers
均未验证。本地 QA 与独立 gate 不等于使用者验收、后续阶段或生产批准。
