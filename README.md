# relay-engine

Python >=3.12 的消息转发引擎，架构基线为单进程 `asyncio` + SQLite。
**当前 Phase 6 已实现：显式 WebSocket/混合采集的源码与 wheel 本地 QA PASS；独立 APPROVE / HIGH，无 blockers。**
入口为 `application.streaming.open_streaming`，不是 CLI daemon；接口、执行归属与完整
review binding 见 [Phase 6 决策](docs/decisions/phase-6-websocket.md)。批准仅绑定已审查的
`review-code-v3` 字节，不覆盖后续 Markdown、使用者验收或生产部署。最终 doc-only 身份与
实际 README/wheel parity 结果须在主执行者重建审计后绑定外部 execution ledger，不能从本批准推定通过。
下述 Phase 4/5 历史批准保持各自范围，不覆盖 Phase 6。
Phase 5 已实现：通过显式连续 HTTP API，连接 polling、持久化入站、
纯路由、按目标独立发送、APScheduler、背压与停机收尾。保留 Apprise adapter、租约、
尝试历史、重试恢复，以及 `routing` / `delivery` 两类 DLQ 查看与重投。
CLI `run` 仍为空，不是该 pipeline 的启动命令，也没有 `run -c PATH` 接线。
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
PYTHONPATH=src python3 -m relay_engine config check --help
PYTHONPATH=src python3 -m relay_engine dlq --help
MARKET_API_AUTH=placeholder STREAM_AUTH=placeholder \
TELEGRAM_APPRISE_URL=placeholder FEISHU_APPRISE_URL=placeholder \
PYTHONPATH=src python3 -m relay_engine config check -c configs/relay.example.yaml
PYTHONPATH=src python3 -m relay_engine run
```

`config check -c PATH` / `config check --config PATH` securely loads YAML,
rejects duplicate keys and unknown fields, validates built-in plugin schemas,
references, secret environment names and routing snapshots. It may import
trusted local plugin Entry Points to inspect schema metadata; it does not call
factories, resolve secret values, perform network I/O or write a
database. Missing required arguments and unknown commands exit with status 2.
The example requires the four environment variable names listed in `.env.example`
to exist; their contents are never included in the snapshot or command output.
`run` starts an empty `asyncio` runtime and immediately exits silently with status 0;
it doesn't consume configuration or open SQLite. Storage, routing, dispatch and acquisition
remain explicit Python APIs, not a daemon started by this command.

`configs/relay.example.yaml` 含启用的 `ws_json`，只读配置检查仍支持其 schema。
旧 `open_polling` 仍不执行 WebSocket，调用者须显式禁用或移除该 Source 并保持 route
references 有效，否则在 SQLite 与网络 I/O 之前拒绝启动。Phase 6 入口是独立的
`open_streaming`；示例中的远端地址不是本地可运行服务，也未授权真实 provider 流量。

After the project has been installed in the verified development environment,
the console script exposes the same entrypoint:

```bash
relayctl --help
relayctl config check -c configs/relay.example.yaml
relayctl run
```

For an existing database, use a configuration whose `storage.sqlite_path` points
to that file. Paths below are operator-supplied, not files created by `run`:

```text
relayctl dlq list -c PATH --limit 50
relayctl dlq show -c PATH DEAD_LETTER_ID
relayctl dlq requeue -c PATH DEAD_LETTER_ID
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

Phase 2 的持久化 API 保持原有行为，尚未接入生产 Runtime，也未建立生产数据库。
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
主执行者 `review-code-v3` Pytest 1055 tests / 1045 subtests、unittest 1055 OK，源码与
完整 wheel API/CLI/manual QA 均 PASS。一次串行独立 gate `bg_cf28da10` 返回
APPROVE / HIGH，无 blockers；reviewer 独立重跑完整 suites、两种来源的 manual/PTY 与
201 项 wheel-first regressions。精确时间、工件 hashes 及未独立重跑的项目见 ADR。
这是显式 Python API，不是 Phase 7 daemon。

Use `application.streaming.open_streaming(settings, *, parsed, secrets,
reporter: PollingReporter, stream_reporter: StreamReporter, registry=None,
scheduler_factory=None, max_decoded_response_bytes=33_554_432,
max_message_bytes=1_048_576, clock=..., jitter=...)` as an async context manager.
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

## Tests And Checks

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
Phase 6 入口复用该 storage，既有 migration `0001` 不变。尚无 retention、完整生产 Runtime、
`status` / `db` / `queue` 命令、部署或 metrics server。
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
