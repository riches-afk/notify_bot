# Phase 5: HTTP Polling And APScheduler

**状态：Phase 5 已实现，源码与已审查工件 QA PASS；独立 APPROVE / HIGH，B1 CLOSED，无 blockers。**
截至 2026-11-08，candidate1 的主执行者源码检查、手工 QA 与首轮 wheel metadata/API QA
为历史局部 PASS，不覆盖首轮 REJECT / HIGH（B1，MEDIUM）。四文件根修复、主执行者
corrected-source/frozen gates 与完整 wheel/manual QA 已 PASS；一次新的串行独立 delta gate
`bg_fdd09c27` 已返回上述批准与 B1 closure。批准仅绑定下文列明的 reviewed `corrected-b1`
字节，不覆盖后续文档字节，也不等于使用者验收或生产批准。
Phase 4 的历史验证与批准只属于 Phase 4，不能转作本阶段证据。

## Context And Scope

依据 [设计](../../python_message_relay_engine_design.md) 的 Phase 5、§6、§8.1、§13.2，
增加显式 Python 装配：HTTP polling、持久化入站、既有路由与投递、定时调度、背压及停机收尾。
SQLite 仍是事实来源；调度器和内存唤醒不保存 checkpoint，也不替代持久化队列。
本阶段不接生产 CLI，不增加 WebSocket、retention、`status` / `db` / `queue`、
metrics server、部署或压力测试能力；不授权真实 provider 流量。

## Public API

`relay_engine.application.polling.open_polling` is an async context manager:

```text
open_polling(settings, *, parsed, secrets, reporter, registry=None,
             scheduler_factory=None, max_decoded_response_bytes=33_554_432,
             clock=..., jitter=...)
```

Inputs: `settings: SqliteSettings`, `parsed: ParsedConfiguration`,
`secrets: SecretProvider`, `reporter: PollingReporter`;
`scheduler_factory: Callable[[], PollingScheduler] | None`.
The caller supplies validated configuration, the intended database path and a nonblocking reporter.
`settings.database` selects the database; it isn't implicitly taken from `parsed.config.storage`.

| `PollingSession` member | Contract |
| --- | --- |
| `repository` | `PollingRepository[DedupPolicy]`, including `count_backlog()` |
| `deliveries` | `DeliveryRepository` |
| `await run() -> None` | Continuous execution until stop/failure; one invocation per session |
| `stop() -> None` | Request stop synchronously; reject fresh acquisition/claims |
| `await aclose() -> None` | Stop and await owned physical drain; idempotent cleanup |

Context entry performs preflight, opens SQLite and persists `parsed.snapshot`, but starts no
polling jobs, workers or HTTP requests. Overlapping or repeated `run()` raises
`ValueConstraintError`; a stopped session can't restart. The caller owns the run task
and signal handling. Context exit stops and drains it before resource closure.
`relayctl run` / `python3 -m relay_engine run` remain empty stubs, not polling commands.
There is no `run -c PATH` command yet.
`config check` remains schema/reference/secret-name checking without factory calls,
secret-value resolution, database writes or engine network work.

完整 `configs/relay.example.yaml` 启用了 `ws_json`，可通过配置检查，但不能原样用于本 pipeline。
在调用者提供的 Phase 5 配置中显式禁用或移除该 Source，并保持 route references 有效；
本阶段不修改该示例文件。Enabled `ws_json` fails preflight before SQLite or network I/O.

## Factory And Schema Separation

为保留历史配置与快照字节，canonical `HttpOptions` 及凭证规则仍在 `infrastructure`，
不把 wire schema 移入 Source。`application` 是唯一编排与依赖注入层。

- `builtin_registry()` retains schema-only Source metadata for configuration checks.
- `open_source_runtime()` binds one `HttpJsonPollFactory` per enabled built-in HTTP Source when
  no registry is supplied. It binds `SecretProvider`, Source timeout and execution budgets.
- `HttpJsonPollFactory.execution_settings(HttpOptions) -> HttpExecutionSettings` maps the
  canonical schema into a pure domain value; `create(config)` constructs the adapter.
- A supplied shared `Registry` must contain the executable Source, Client and Processor
  factories required by the configuration. Source entries require `api_version=1` and
  `SourcePluginCapabilities`; canonical `builtin_registry()` Source schemas aren't executable.
  Custom factories retain their own binding, not an implicit SourceRuntime configuration override.
- `PollingSource.fetch(checkpoint: JsonValue) -> SourceBatch` and
  `PluginFactory.create(config) -> Adapter` retain their signatures. Sources own acquisition,
  not repositories, routing, Clients or scheduling. Enabled `ws_json` is rejected here.

第三方 Entry Points、factory 与 adapter 都是完全可信代码，不是沙箱。
配置检查可能导入插件；引擎不调用 factory，不代表插件导入自身绝无副作用。

## HTTP Mapping And Cursor Policy

内置 Source 选择明确的一页协议，避免把未知分页行为伪装成可靠续传。

- `HttpJsonPollSource` performs one `GET` page per tick, with no hidden pagination or retries.
  HTTPS only; TLS verification enabled; redirects disabled; `trust_env=False` by default.
  URLs reject credentials, query strings and fragments; use validated `query_params` instead.
  Only 2xx responses proceed to JSON mapping; handled `SourceError` retries on normal ticks.
- Dotted paths address object keys only, not JSONPath or array indexing. With no `items_path`,
  the response root must be an array. Records retain upstream order in `SourceBatch`.
- JSON must be valid UTF-8 with finite numbers and bounded depth. Text mapping requires a
  string; JSON content may be null, but a missing `content_path` fails mapping.
  A configured `external_id_path` requires a nonblank string, never numeric coercion.
  A configured `occurred_at_path` requires an aware ISO timestamp, normalized to UTC.
- `cursor_query_param` and `next_checkpoint_path` must be paired. A configured missing next
  cursor fails the whole page. A null next cursor sets `has_checkpoint=False`, retaining
  durable state rather than clearing it. Without cursor mapping, no cursor is sent or updated.
- Strings are sent verbatim as query values; finite numeric/Boolean scalars use canonical
  JSON text, including `0` and `false`. Containers and nonfinite cursors fail before commit.
- `SourceRunner` reads the durable checkpoint on each admitted tick, calls `fetch`, then
  submits `BatchCommit(source_id, batch, config_hash, dedup_policy)` atomically.
  Valid empty or all-duplicate pages can still commit a new cursor. Invalid pages aren't
  partially inserted or silently truncated; fetch failures don't advance the checkpoint.

沿用 `ExternalIdDedup` 的 NFC/trim、大小写与 `source_id` 隔离；
`ContentWindowDedup` 仍只是 receipt-time bucket 弱去重，跨桶重放可能重复。
取消已排队的 `COMMIT` 不证明回滚；重启须读取持久化 checkpoint。
批次顺序不承诺目标间严格投递顺序，也不承诺 exactly-once。

## Limits And Backpressure

| Setting | Current default / policy |
| --- | --- |
| `max_decoded_response_bytes` | `33_554_432` bytes, reducible; decoded body, not wire bytes |
| `max_batch_events` | `100`; reject an oversized page, never truncate it |
| `max_event_bytes` | `262_144`; serialized UTF-8 `SourceEvent`, not content alone |
| `workers.backlog_soft_limit` | `10_000` |
| `workers.backlog_hard_limit` | `50_000`, at least the soft limit |

为了让自定义 Source 与内置 Source 遵守同一持久化预算，`open_polling` 使用两侧限制的较小值：
`effective.max_event_bytes = min(settings.max_event_bytes, parsed.config.engine.max_event_bytes)`;
`effective.max_batch_events = min(settings.max_batch_events, parsed.config.engine.max_batch_events)`.
The effective settings apply at storage ingestion for every Source, including custom factories;
`settings.database` and `settings.busy_timeout_ms` are preserved. The default HTTP factory also
checks engine caps during mapping. Oversized batches/events don't advance the checkpoint.
32 MiB decoded-body cap 不等于整个进程内存上限，JSON 解码与对象构建另有开销。

`B = COUNT(incoming_events WHERE status='pending') +
COUNT(deliveries WHERE status IN ('pending','retry','sending'))`.
Future retries and unexpired sends count too; terminal work doesn't.
At `B >= soft`, skip fetch and retain checkpoint; at `B >= hard`, emit `backlog_hard`
instead of `backlog_soft`. Regular ticks keep checking and resume only at `B < soft`,
emitting `backlog_resumed`. Routing and delivery continue draining during a polling pause.

这是可恢复的采集门控，不是事务容量预留。并发 Sources、在途批次和 routing fan-out
都可能使 backlog 越过阈值；不能称为严格容量限制或无损上游保留保证。

## Startup, Scheduling And Shutdown

1. Validate references and snapshot/config consistency; preflight enabled Sources and Clients,
   compile routing, validate destinations and register jobs before opening SQLite.
2. Open shared polling storage and persist the snapshot. `PollingStorage` exposes separate
   inbox/delivery ports without exporting a SQLite connection or widening old openers.
3. On explicit `run()`, call `recover_expired_claims(clock())` before starting routing,
   delivery, failure monitoring and the scheduler. Periodic scans remain the recovery path;
   commit notifications only accelerate work.
4. `ApsPollingScheduler` uses APScheduler v3 `AsyncIOScheduler`, UTC, `MemoryJobStore`,
   `AsyncIOExecutor`, one interval job per Source, `max_instances=1`, `coalesce=True`,
   `misfire_grace_time=1`. Source defaults are interval 60 seconds and timeout 15 seconds.
   `SourceRunner` also skips overlapping entry; a logical fetch deadline drains cancellation.

停机先阻止新 fetch、routing 与 delivery claims，并暂停调度。已开始操作共享首次
`shutdown_grace_seconds` 预算，默认 30 秒；到期请求取消，仍须等待物理收尾。
`run()` / context exit 不以 grace 到期冒充完成，也不先关闭仍被任务使用的 SQLite 或 adapters。
External cancellation propagates after drain; uncertain claimed sends retain lease-recovery
semantics. Unexpected worker/plugin/storage failures stop the composition rather than becoming
ordinary fetch failures. Scheduler failures surface through `wait_failure()` / `SchedulerError`.

`infrastructure/scheduler_api.py` / `.pyi` 描述所用 public SDK subset，无 private futures
访问或 runtime fallback。`shutdown(wait=True)` 与 `EVENT_SCHEDULER_SHUTDOWN` 仅是
SDK shutdown acknowledgement，不是应用操作已物理结束的证明；任务由 application 持有并 drain。

## Safe Reporting And Privacy Limits

`PollingReporter.emit(PollingReport)` is synchronous and must not block;
unexpected reporter errors propagate rather than becoming ordinary fetch failures.
Fields: `source_id`, `code`, optional `reason`, optional `backlog`.
Codes: `poll_ok`, `poll_failed`, `fetch_timeout`, `backlog_soft`, `backlog_hard`,
`backlog_resumed`, `scheduler_failed`.
`SourceError.code`: `request`, `response`, `decode`, `mapping`, `checkpoint`, `limit`.
`poll_ok` means batch commit completed, not that any destination send succeeded.

Reporter 不接收 raw URL、headers、cursor、payload 或 exception。非公开 headers 仅接受
精确 `${ENV:NAME}`，预检可用性，每次 fetch 重新读取相关密钥；禁止凭证 query 参数。
HTTP 日志过滤仅覆盖已审计的 HTTPX/httpcore emitters 及其 owned cleanup context，
通过 `ContextVar` 限于 owned Source I/O，保留 context 外的 HTTP/application markers。
Known `httpx.RequestError` failures during response cleanup normalize to `SourceError("request")`,
including cleanup after a non-2xx response; cleanup remains owned through physical drain.

新增 polling storage 另持有 `aiosqlite` logger filter，从 connection entry 到物理关闭及
首次 public `Connection.stop()` acknowledgement 完成才移除，不改 logger levels。
由于 driver worker thread 不继承调用者 `ContextVar`，任一 owned polling storage context
存续时，该共享 logger 的全部日志都会被抑制，包括无关使用者；最后一个 context 退出后恢复。
旧 openers 在 guard 之外的日志行为不变。此全局副作用只针对已审计的 `aiosqlite` logger，
不是任意 SDK/plugin 日志沙箱。Unexpected trusted-plugin exceptions propagate unchanged;
not all tracebacks are guaranteed secret-free.
调用者不得直接打印任意异常或把敏感数据塞入配置字面量。
SQLite 与备份仍含消息内容，须自行控制权限与访问；本阶段没有 retention 清理。

## Dependency Provenance

当前 manifest 为 `httpx>=0.28.1,<0.29`、`APScheduler>=3.11,<4`，保留 Python `>=3.12`。
主执行者已审计环境：Python 3.14.7/Linux、HTTPX 0.28.1、APScheduler 3.11.3。
这两个直接依赖由使用者通过 pip 提供；不把它们归为已确认的本地 checkout 安装。
Resolver-generated `pylock.toml` 共 36 records，原 30 records 及 hashes 保持不变；
新增 HTTPX、APScheduler、AnyIO 4.16.0、httpcore 1.0.9、h11 0.16.0、tzlocal 5.4.5，
仅根目录 `.` editable。既有 packaging/Pygments lock/runtime 差异保留。
这是主执行者已有 dependency audit 的归属记录，不是本次文档整理重新执行的检查。
两个新增直接依赖无 `direct_url` metadata，不能声称来自本地 checkout 或证明 wheel byte parity。
本次没有 install/clone；不从 lock 推定 Python 3.12、其他平台或真实 provider 已验证。

## Verification Instructions

在依赖已由使用者提供的源码 checkout 根目录运行，不安装、不解析依赖：

```bash
python3 -m pytest
PYTHONPATH=src python3 -m unittest discover -s tests -t . -v
python3 -m pytest tests/architecture
python3 -m ruff check .
python3 -m mypy
python3 -m pip check
```

现有 HTTPS integration surface 使用真实 TLS、native scheduler、临时 SQLite 与 fake Client，
验证 checkpoint 重启重放，不等同于真实 Apprise/provider 全链路 QA：

```bash
python3 -m pytest -v tests/application/test_polling_session_https.py
```

Harness 在 `tests/sources/http_fixture.py`，绑定 `127.0.0.1` ephemeral port，
用现有 `openssl req` 临时生成 EC certificate/key 并验证 TLS；不提交静态 private keys。
主执行者 preflight 记录 OpenSSL 4.1.0。`tests/` 是源码测试 harness，不包含在 installed wheel；
以上命令不是 wheel 操作示例。最终 wheel API/loopback 流程须单独验证。

重跑两项修复与 SQLite 日志生命周期回归：

```bash
python3 -m pytest -v tests/application/test_polling_limits.py tests/sources/test_http_poll_cleanup.py tests/infrastructure/test_polling_storage_logging.py
```

重跑真实 CLI surface，以下占位值仅用于只读配置检查，不发起网络请求：

```bash
PYTHONPATH=src python3 -m relay_engine --help
PYTHONPATH=src python3 -m relay_engine config check --help
PYTHONPATH=src python3 -m relay_engine dlq --help
PYTHONPATH=src python3 -m relay_engine run
MARKET_API_AUTH=placeholder STREAM_AUTH=placeholder \
TELEGRAM_APPRISE_URL=placeholder FEISHU_APPRISE_URL=placeholder \
PYTHONPATH=src python3 -m relay_engine config check -c configs/relay.example.yaml
```

## Verification Status

下表为截至 2026-11-08 主执行者亲自运行的 candidate1 历史源码证据，不是修正候选版结果，
也不是本次文档整理重新执行的测试或独立批准。所有 artifact paths 相对 repository root，位于外部临时目录
`../../tmp/opencode/`，不是仓库交付测试；部分早期 component reports 已无法从 harness 恢复，
不补写或归到主执行者名下。主执行者随后实际完成的单独 architecture、`pip check`、
source/wheel SDK/PTY 与 frozen-tree 检查另列如下，不再把它们写作尚未运行。
外部执行 ledger 为 `../../tmp/opencode/phase5-execution-20261107.md`，current-state 记录为
`../../tmp/opencode/phase5-current-state.md`；较早的 PENDING 描述不覆盖下述两次实际 verdict
及首轮 review 完成后的 cleanup receipt。修正源码、frozen artifact 与独立批准结果单列于
后文，不覆盖 candidate1 历史；实际 delta verdict 为 `../../tmp/opencode/phase5-delta-gate-verdict.md`。

| Parent-executed check | Observed result | External artifact |
| --- | --- | --- |
| Full Pytest | PASS: 844 passed, 910 subtests passed in 136.57s | `../../tmp/opencode/phase5-parent-pytest-candidate.log` |
| Full unittest | PASS: 844 tests, OK in 131.110s | `../../tmp/opencode/phase5-parent-unittest-candidate.log` |
| Ruff | PASS: All checks passed | `../../tmp/opencode/phase5-parent-ruff-candidate.log` |
| Mypy | PASS: 274 source files, no issues | `../../tmp/opencode/phase5-parent-mypy-candidate.log` |
| Architecture | PASS: 18 tests / 178 subtests after the deliberate forbidden Source-to-Client import failed the guard and the owned probe was removed | `../../tmp/opencode/phase5-parent-architecture-injected-red.log`, `../../tmp/opencode/phase5-parent-architecture-green.log` |
| Dependency consistency | PASS: no broken requirements | `../../tmp/opencode/phase5-parent-pip-check.log` |
| Continuous public API | 4 PASS: real HTTPS/native intervals/SQLite/Router/Dispatcher with fake sinks, 2 events/4 sends; upstream 500 retains cursor and run; restart adds nothing; DEBUG privacy, outside HTTP markers and no surviving tasks | `../../tmp/opencode/phase5-parent-continuous-green.log` |
| Pressure and cancellation | 3 PASS: per-Source single flight and independent progress; real soft/hard/resume; controlled grace expiry, repeated cancellation, one budget, resources live until drain, no surviving tasks | `../../tmp/opencode/phase5-parent-pressure-cancel.log` |
| Custom Source caps | PASS: lower event-byte and batch-count caps both reject ingestion without setting a checkpoint | `../../tmp/opencode/phase5-parent-limits-green.log` |
| HTTP response cleanup | PASS: late response cleanup exposes safe `SourceError`, not raw SDK failure | `../../tmp/opencode/phase5-parent-http-cleanup-green.log` |
| Legacy SDK/API/CLI and real PTY on source | PASS: existing loopback behavior preserved; PTY HTTP_POSTS=0 | `../../tmp/opencode/phase5-parent-legacy-delivery-sdk-source.log`, `../../tmp/opencode/phase5-parent-legacy-cli-pty-source.log` |

unittest 的两条既有 DLQ slow-task debug notices 与刻意触发的 scheduler misfire/
`max_instances` warnings 不影响 `OK`。两项旧 manual QA blockers 已修复并由上述行为检查关闭，
不能继续表述为实现中或未解决；首轮独立 gate 新发现的 B1 是另一项 blocker。

### Candidate1 Frozen Artifact And First Independent Gate

以下 fingerprints 从实际首轮 verdict `../../tmp/opencode/phase5-first-gate-verdict.md` 抄录，
只绑定已拒绝的 candidate1，不是 Git tree/commit IDs，也不是修正候选版的 fingerprints：

| Candidate1 identity | Value |
| --- | --- |
| Delivery fingerprint | `b78cab7d513c44085f39ebf6f342931257decdc9ca92fff514cd5630593e3ade` |
| Code/test/config fingerprint | `4d14b5670cc9c1b182cbe298a6e90dff405df8b70728b30538aff17c0c19b720` |
| Wheel SHA-256 | `1c2250aea97884f17f00a3f937814917df115037dd89c9940bd449e400f58f6d` |

封存目录为 `../../tmp/opencode/phase5-artifact-tools-20261108-f3a91c/runs/review-candidate/`，
保留 `snapshot.tar`、manifest、context、`build/wheels/relay_engine-0.1.0-py3-none-any.whl`
及日志。review 完成后旧 worktree 已移除，`cleanup.json` 记录
`review_complete_acknowledged=true`。封存 archive/wheel 不回写，首轮 REJECT 不丢弃；
构建时 metadata 中旧 PENDING 字段不替代实际 verdict。

| Candidate1 parent artifact check | Observed result | External artifact |
| --- | --- | --- |
| Frozen-tree full gates | PASS: Pytest 844/910 in 133.38s; unittest 844 OK in 127.936s; Ruff clean; Mypy 274 files clean | `../../tmp/opencode/phase5-parent-frozen-pytest.log`, `../../tmp/opencode/phase5-parent-frozen-unittest.log`, `../../tmp/opencode/phase5-parent-frozen-ruff.log`, `../../tmp/opencode/phase5-parent-frozen-mypy.log` |
| Wheel metadata/package audit | PASS: 116 package files, stubs/migration/RECORD, dependencies and exact UTF-8 README | `wheel.json` in the sealed directory above |
| Wheel-first continuous/pressure/caps/cleanup API | PASS: asserted wheel origin; HTTPS/native intervals/SQLite/Router/Dispatcher, 2 events/4 sends, cursor/restart/privacy/drain behavior | `../../tmp/opencode/phase5-parent-wheel-candidate-continuous.log`, `../../tmp/opencode/phase5-parent-wheel-candidate-pressure-cancel.log`, `../../tmp/opencode/phase5-parent-wheel-candidate-limits.log`, `../../tmp/opencode/phase5-parent-wheel-candidate-http-cleanup.log` |
| Wheel-first legacy SDK/API/CLI and real PTY | PASS: existing loopback behavior; PTY HTTP_POSTS=0 | `../../tmp/opencode/phase5-parent-wheel-candidate-legacy-sdk.log`, `../../tmp/opencode/phase5-parent-wheel-candidate-cli-pty.log` |
| Wheel physical tail/fairness/cancellation and SDK privacy | PASS: B drains 60, late send remains unknown, repeated close drains and lease recovery; SDK privacy preserves app logs | `../../tmp/opencode/phase5-parent-wheel-candidate-physical.log`, `../../tmp/opencode/phase5-parent-wheel-candidate-sdk-privacy.log` |

首轮独立 gate `bg_c7129024` 实际返回 **REJECT / HIGH**，仅 B1，severity MEDIUM。其缺陷为：
`PollingSession.run()` calls `scheduler.start()` synchronously and raises the first exception A.
If `scheduler.aclose()` later raises B, teardown records B as `PollingLifecycle.error`
and the surrounding composition raises B instead of preserving A's exception-object identity.
该 wheel-first 复现未观察到资源泄漏或未收尾任务；问题是 error precedence，不是已观察到的
drain 失败。独立复现见 `../../tmp/opencode/phase5-gate-independent-first-fatal-probe.log`。

该 reviewer 实际重跑 Pytest 844 passed in 134.20s、architecture 18 tests / 178 subtests、
Ruff clean、Mypy 274 files clean 与 `pip check` clean，日志分别为
`../../tmp/opencode/phase5-gate-independent-pytest.log`、
`../../tmp/opencode/phase5-gate-independent-architecture.log`、
`../../tmp/opencode/phase5-gate-independent-ruff.log`、
`../../tmp/opencode/phase5-gate-independent-mypy.log`、
`../../tmp/opencode/phase5-gate-independent-pip-check.log`。
reviewer 检查了 parent unittest logs，但未重跑完整 unittest。其余目标与分层、lock 的
30 条旧 records/hashes 保留及六项新增、wheel metadata/package bytes 和 wheel-first
continuous/pressure/caps/cleanup/SDK/CLI/PTY manual rows 已独立核验，归属见首轮 verdict
及 `../../tmp/opencode/phase5-gate-independent-*.log`。这些局部 PASS 与 REJECT 并存，
不表示 wheel 整体无功能，也不构成 Phase 5 批准。

### Corrected Source PASS

2026-11-08，B1 根修复及主执行者源码 QA 已完成，不再是 worker 进行中状态。相对
candidate1 的 code/test delta 为四个既有文件（两个 production modules、两个 tests），
不是仅修改 session，也不是 verdict-only delta；旧封存工件不修改。

- `src/relay_engine/application/polling_session.py`: Use `completed` to register `sys.exception()`
  only on actual exceptional exit before lifecycle teardown, preserving startup A over cleanup B.
- `src/relay_engine/application/polling.py`: Guard normal completion with `completed`; capture the
  owned primary error before resource teardown, without treating inherited handled caller state as failure.
- `tests/application/test_polling_lifecycle_failures.py`: Cover startup-only, startup+cleanup,
  cleanup-only, direct-await handled caller state, cancellation and same-object startup re-raise.
- `tests/application/test_polling_preflight.py`: Cover whole-context handled caller state,
  cleanup-only propagation and first exception-object identity for body/cancellation/preflight errors.

首个四行补丁通过 A/B identity 后，主执行者发现 direct-await inherited-state 回归；
另在原始 rejected wheel 证明 whole-context 正常退出也会重新抛出 handled caller exception。
两处现在都以 actual exceptional exit 注册，不能用 caller exception identity 比较代替。
历史证据保留：`../../tmp/opencode/phase5-parent-b1-caller-state-red.log`、
`../../tmp/opencode/phase5-parent-b1-context-caller-old-red.log`；旧 wheel identity RED 与
direct-await passing control 分别为 `../../tmp/opencode/phase5-parent-b1-rejected-wheel-identity-red.log`、
`../../tmp/opencode/phase5-parent-b1-caller-state-old-control.log`。
这四文件不改变 public API、historical wire、limits 或依赖，也不重新打开先前已关闭的
manual QA 问题；cursor、backpressure、privacy 等功能说明保持不变。

下表为 **2026-11-08 主执行者亲自完成的根目录 corrected-source QA**，本次文档整理读取
持久证据，未重新执行检查。主执行者已读四个文件且 LSP clean；这些 root-specific 结果
不能替代下述 frozen/wheel QA 或独立 B1 closure，旧 844/910 记录仍只属于 candidate1。

| Corrected-source parent check | Observed result | External artifact |
| --- | --- | --- |
| Full Pytest | PASS: 854 passed, 913 subtests passed in 137.09s | `../../tmp/opencode/phase5-parent-corrected-pytest.log` |
| Full unittest | PASS: 854 tests, OK in 130.496s | `../../tmp/opencode/phase5-parent-corrected-unittest.log` |
| Ruff | PASS: All checks passed | `../../tmp/opencode/phase5-parent-corrected-ruff.log` |
| Mypy | PASS: 274 source files, no issues | `../../tmp/opencode/phase5-parent-corrected-mypy.log` |
| First-fatal public API probe | PASS: startup-only/startup+cleanup/cleanup-only identities all True; direct-await/whole-context handled caller state ignored; cleanup-only errors propagate | `../../tmp/opencode/phase5-parent-corrected-first-fatal.log` |

corrected unittest 的两条既有 DLQ slow-task notices 与刻意 scheduler warnings 不影响 `OK`。

### Corrected-B1 Reviewed Artifact And Independent Approval

`corrected-b1` capture、frozen gates、offline wheel build/metadata 与完整 wheel-first manual
QA 已由主执行者实际完成并 PASS。封存目录为
`../../tmp/opencode/phase5-artifact-tools-20261108-f3a91c/runs/corrected-b1/`，含 archive、
manifest、context、`build/wheels/relay_engine-0.1.0-py3-none-any.whl` 与审计记录。
以下 fingerprints 由实际 delta verdict 抄录，只属于独立 reviewer 已审查并批准的
`corrected-b1` 字节，不是 Git tree/commit IDs，也不是本次或后续文档刷新的交付身份。

| Approved reviewed identity | Value |
| --- | --- |
| Delivery fingerprint | `7e52256ac1e16efee22bca1eb15d8c2424fecbd4bc530a4ecba98b8b973c3168` |
| Code/test/config fingerprint | `f1d2f57f895e7ea48664eb4fc88a130a37a5144df799a1c6b9acecfc4b8ad34f` |
| Wheel SHA-256 | `15d21984fe60992be3233b97efc01f1190d350d501d3d2db47eac428c148abd7` |
| README SHA-256 | `d1d03e5f9d155c9b4661de73834efe421cb541785d0b9d3b89f29c557bd3573b` |

相对 rejected candidate 的 path set 不变，恰有四个 code/test paths 及三份状态文档变化。
下表是主执行者针对该 corrected artifact 的实际新执行，不从 root QA 或旧 wheel PASS 推定。

| Corrected-artifact parent check | Observed result | External artifact |
| --- | --- | --- |
| Capture delta audit | PASS: unchanged path set; exactly four code/test paths plus README/AGENTS/Phase 5 ADR changed | `../../tmp/opencode/phase5-parent-corrected-capture-delta.log` |
| Frozen-tree full gates | PASS: Pytest 854/913 in 132.35s; unittest 854 OK in 125.728s; Ruff clean; Mypy 274 files clean | `../../tmp/opencode/phase5-parent-corrected-frozen-pytest.log`, `../../tmp/opencode/phase5-parent-corrected-frozen-unittest.log`, `../../tmp/opencode/phase5-parent-corrected-frozen-ruff.log`, `../../tmp/opencode/phase5-parent-corrected-frozen-mypy.log` |
| Offline wheel build and parity audit | PASS: 116 package files, stubs/migration/RECORD/entrypoint, six dependencies and exact UTF-8 README; no install | `wheel.json` in the corrected-b1 sealed directory above |
| Wheel-first first-fatal public API | PASS: startup-only/startup+cleanup/cleanup-only identities all True; direct-await/whole-context handled-caller controls pass | `../../tmp/opencode/phase5-parent-wheel-corrected-first-fatal.log` |
| Wheel-first continuous API | PASS: real HTTPS/native intervals/SQLite/Router/Dispatcher, 2 events/4 sends; 500 retains cursor/run; restart adds nothing; DEBUG privacy/outside markers/no surviving tasks | `../../tmp/opencode/phase5-parent-wheel-corrected-continuous.log` |
| Wheel-first pressure and cancellation | PASS: single flight/Source independence, soft/hard/resume, shared grace/repeated cancellation/resources live until physical drain | `../../tmp/opencode/phase5-parent-wheel-corrected-pressure-cancel.log` |
| Wheel-first caps and HTTP cleanup | PASS: both lower caps reject without checkpoint; safe late cleanup error | `../../tmp/opencode/phase5-parent-wheel-corrected-limits.log`, `../../tmp/opencode/phase5-parent-wheel-corrected-http-cleanup.log` |
| Wheel-first legacy SDK/API/CLI and real PTY | PASS: existing loopback behavior preserved; PTY HTTP_POSTS=0 | `../../tmp/opencode/phase5-parent-wheel-corrected-legacy-sdk.log`, `../../tmp/opencode/phase5-parent-wheel-corrected-cli-pty.log` |
| Wheel physical tail/fairness/cancellation and SDK privacy | PASS: B drains 60, late send remains unknown, repeated close drains and lease recovery; SDK privacy preserves app logs | `../../tmp/opencode/phase5-parent-wheel-corrected-physical.log`, `../../tmp/opencode/phase5-parent-wheel-corrected-sdk-privacy.log` |

上述 manual set 均断言 wheel-first import origin。Frozen unittest 的既有 slow-task notices
与刻意 scheduler warnings 不影响 `OK`；132.35s / 125.728s 属于 frozen gates，不能与
137.09s / 130.496s 的根目录源码结果混用。

实际 fresh serial leaf gate `bg_fdd09c27` / `ses_e48a43ac4ffe662LzAuezQruTW` 返回
**APPROVE / HIGH，B1 CLOSED，无 blockers**，完整持久 verdict 为
`../../tmp/opencode/phase5-delta-gate-verdict.md`。这是首轮 REJECT 后根修复、新 capture 与
工件 QA 完成后的一次新串行 delta review，不是并行 panel，也不是 verdict-only delta。
Reviewer 确认两处 `completed` flags 只在 actual exceptional exit 注册异常，composition
在 cleanup 前保留 owned primary；B1 的 exception-object identity 与 caller-state controls
均通过，并验证 cancellation/body/preflight precedence、same-object re-raise、资源关闭与任务 drain。

| Independent delta check | Actual result | External artifact |
| --- | --- | --- |
| Full frozen-source Pytest | PASS: 854 passed in 147.47s | `../../tmp/opencode/phase5-delta-gate-independent-pytest.log` |
| Wheel-first changed regression modules | PASS: 21 unittest tests, including ten added behaviors | `../../tmp/opencode/phase5-delta-gate-independent-wheel-regressions.log` |
| Wheel-first B1 public API | PASS: all three identities and direct-await/whole-context handled-caller controls | `../../tmp/opencode/phase5-delta-gate-independent-wheel-first-fatal.log` |
| Architecture | PASS: 18 tests / 178 subtests | `../../tmp/opencode/phase5-delta-gate-independent-architecture.log` |
| Ruff / Mypy / pip check | PASS: clean; Mypy 274 files | `../../tmp/opencode/phase5-delta-gate-independent-ruff.log`, `../../tmp/opencode/phase5-delta-gate-independent-mypy.log`, `../../tmp/opencode/phase5-delta-gate-independent-pip-check.log` |
| Wheel-first continuous API | PASS: 2 events/4 sends, 500 retains cursor/run, restart no duplicate, DEBUG privacy/no tasks | `../../tmp/opencode/phase5-delta-gate-independent-wheel-continuous.log` |
| Wheel-first pressure/drain | PASS: single flight/independence, soft/hard/resume, shared grace/repeated cancellation/live resources | `../../tmp/opencode/phase5-delta-gate-independent-wheel-pressure-cancel.log` |
| Wheel-first caps / cleanup | PASS: both smaller caps reject without checkpoint; safe late cleanup error | `../../tmp/opencode/phase5-delta-gate-independent-wheel-limits.log`, `../../tmp/opencode/phase5-delta-gate-independent-wheel-http-cleanup.log` |
| Artifact before/after byte audit | PASS: captured/build bytes and modes unchanged; 116 package files/stubs/migration/RECORD/entrypoint/six dependencies/exact README verified; index and lock retained | `../../tmp/opencode/phase5-delta-gate-independent-artifact-before.log`, `../../tmp/opencode/phase5-delta-gate-independent-artifact-after.log` |

Reviewer 检查了主执行者 corrected full unittest 854 OK / Pytest 854/913，以及 legacy
SDK/API/CLI、physical/fairness、SDK privacy、真实 PTY（HTTP_POSTS=0）logs，
但未独立重跑完整 unittest 或全部 legacy drivers。上述 parent runs 不归为独立执行。
首轮 candidate1 REJECT / HIGH 与全部旧 fingerprints/counts 保留，Phase 4 批准也不转作本次证据。

独立批准仅绑定上述 reviewed `corrected-b1` 字节；后续 doc-only 工件的主执行者审计
不构成一次新的独立 review。每次 verdict-doc 刷新须重建并验证最终 README/metadata，
最终交付工件身份与实际结果绑定外部 ledger，不得据本 review 推定新字节 PASS。
Keep the approved code/test/config fingerprint unchanged across verdict-doc refreshes.
本次仅更新结论与证据文字，不运行测试或构建；Markdown LSP 未配置时人工审阅，不安装工具。
Phase 4 的 gate/tree/test counts 保持历史归属，不转作 Phase 5 批准。所有验证仅限
Python 3.14.7/Linux，不证明 Python 3.12、其他平台、真实 provider、吞吐或生产适用性。
后续阶段仍须保留无限 WebSocket reconnect、每连接 timeout 与 60 秒 backoff cap、
retention 排除 open DLQ origins，以及 unknown sends 可能重复的既有约束；这些不是
本阶段新增能力。
