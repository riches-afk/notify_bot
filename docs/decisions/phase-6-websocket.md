# Phase 6: WebSocket And Mixed Acquisition

**状态：Phase 6 已实现；主执行者源码与完整 source/wheel QA PASS；独立 APPROVE / HIGH，无 blockers。**
一次新的串行 leaf gate 已完成，批准绑定下文 `review-code-v3` 的 reviewed bytes，不覆盖
后续 Markdown、最终 doc-only 工件、使用者运行验收或生产部署。本次恢复文档任务不构成第二次 review。
[Phase 5](phase-5-polling.md#verification-status) 与
[Phase 4](phase-4-delivery.md#verification-status) 的历史批准保持各自范围，不替代 Phase 6 证据。

## Context And Scope

依据 [设计](../../python_message_relay_engine_design.md) 的 Phase 6、§2.2、§4.3、§6.4、
§6.5、§8.2 与 §13.2，新增独立 `application.streaming.open_streaming`，支持 WebSocket
与 HTTP 混合采集。SQLite 仍是持久化事实来源，复用一个 storage set、Router 和 Dispatcher。
不切分配置，不用另一份 snapshot 替代调用者传入的原始快照。

旧 `open_polling` / `open_source_runtime` 保持 HTTP-only，仍在 DB/network 前拒绝启用的
`ws_json`；旧 storage/routing/delivery openers 不扩大职责。本阶段不增加 Phase 7 的生产
Runtime/CLI、retention、`status` / `db` / `queue`、metrics server、部署或吞吐承诺。
CLI `run` 仍为空，`config check` 仍只读。真实 provider 测试未获授权。

## Public API

The [composition](../../src/relay_engine/application/streaming.py) defines an async
context manager with this signature:

```text
open_streaming(settings: SqliteSettings, *, parsed: ParsedConfiguration,
               secrets: SecretProvider, reporter: PollingReporter,
               stream_reporter: StreamReporter, registry: Registry | None = None,
               scheduler_factory: Callable[[], PollingScheduler] | None = None,
               max_decoded_response_bytes: int = 33_554_432,
               max_message_bytes: int = 1_048_576,
               clock: Callable[[], int] = now_ms,
               jitter: Callable[[], float] = _jitter) -> AsyncIterator[PollingSession]
```

`PollingReporter` is in `contracts/polling.py`; `StreamReporter` is in
`contracts/streaming.py`. Both reporters emit synchronously and must not block.
`settings.database` selects the database, not `parsed.config.storage.sqlite_path` implicitly.
The caller supplies validated `ParsedConfiguration`, a `SecretProvider`, reporters and the
intended `SqliteSettings`. The returned session is the existing `PollingSession`:

| Member | Contract |
| --- | --- |
| `repository` | `PollingRepository[DedupPolicy]`, including `count_backlog()` |
| `deliveries` | `DeliveryRepository` |
| `await run() -> None` | Continuous mixed acquisition and workers until stop/failure; one invocation |
| `stop() -> None` | Synchronous stop request; prevent fresh acquisition/claims |
| `await aclose() -> None` | Idempotent stop and owned physical drain |

Context entry validates configuration/snapshot consistency, preflights enabled Sources,
Clients, destinations and routing before SQLite, then persists the original `parsed.snapshot`.
No jobs, workers or network requests start before explicit `session.run()`.
On `run()`, expired delivery claims recover before workers, scheduler and stream roots start.
Overlapping/repeated runs and restart after stop raise `ValueConstraintError`.
The caller owns the run task and signals. Context exit stops and drains before resources close.

这里给出的是 API 使用契约，不是独立可执行的 daemon 示例。`configs/relay.example.yaml`
包含远端占位地址；不要配上真实凭证直接运行它，也不要把 `relayctl run` 当作入口。
下文提供源码 harness 重跑命令，不提供未经原样执行的 loopback 脚本。`tests/` 不包含在
wheel 中；已完成的 extracted-wheel API/CLI/manual QA 与源码执行分列于 verification status。

## Factory And Compatibility Decisions

为保留既有配置和历史路由含义，沿用 `WebSocketOptions`、凭证 validators、公共
`StreamingSource.stream(checkpoint)` / `PluginFactory.create(config)`、snapshot hashes
与 migration `0001`，不搬动 wire schema，不新增可假称恢复的通用 resume 开关。

- Canonical `builtin_registry()` Source entries remain schema-only; configuration checking
  does not execute factories. Default streaming composition binds executable
  `HttpJsonPollFactory` and `WsJsonFactory` for enabled built-ins.
- A supplied shared `Registry` must provide every required executable Source, Client and
  Processor factory. Source entries require `api_version=1` and `SourcePluginCapabilities`.
  Passing canonical schema-only Source entries is not executable composition.
- `WsJsonFactory` maps canonical `WebSocketOptions` into pure
  `WebSocketExecutionSettings`. Factories construct cold adapters without network I/O.
- Each actual Source implements exactly one of polling or streaming. Stream iterators must
  support explicit close through `ClosableSourceIterator`; custom resources remain owned.
- Generic `ws_json` retains `resume_supported: Literal[False]` and emits no checkpoint.
  Custom replay requires `StreamingPolicyProvider.streaming_policy` with explicit
  `StreamPolicy("checkpoint")` and a real upstream resume protocol. Without that policy,
  yielding `has_checkpoint=True` is a configuration error, not inferred replay support.

插件与 Entry Points 仍是完全可信代码。导入 schema 不执行 factory，不代表插件导入绝无
副作用。Sources 不访问 storage、Router、Client 或 scheduler；编排只在 `application`。

## Transport, Mapping And Replay

Source 与 Supervisor 分开持有职责，避免 SDK 隐式重连绕过持久化与背压控制。

- `WsJsonSource.stream(checkpoint)` owns one logical establishment with at most one
  established WSS session. It uses awaited public `connect`, not the SDK's reconnecting
  async iterator. Only `WebSocketSupervisor` reconnects indefinitely after an attempt ends.
- Verify TLS. `connect_timeout_seconds` defaults to 10 and bounds each establishment's
  `open_timeout`, not stream lifetime. `heartbeat_seconds=25` drives protocol Ping/Pong
  through `ping_interval` and `ping_timeout`, not application JSON heartbeat messages.
- Send configured `subscription_json` once after establishment, under a separate bounded
  send deadline using `connect_timeout_seconds`; null means no subscription message.
  Close uses an execution default of 5 seconds and owned transport drain. These deadlines
  do not promise a hard upper bound on whole shutdown.
- Valid UTF-8 JSON text/binary messages map to one `SourceEvent` in one `SourceBatch`.
  Dotted paths address object keys only, not arrays or JSONPath. Configured external IDs
  must be nonblank strings; text content must be a string. JSON content may be null, but
  a missing content key fails mapping. Reject nonfinite values, excessive depth and size.
- Application decode/mapping/limit failures reaching the adapter emit `frame_rejected`
  and skip that message on the same connection. SDK protocol errors or oversized messages
  can close the transport instead; not every bad message is locally skippable.
- Supervisor reads the durable checkpoint for each attempt and commits each admitted
  batch before requesting the next iterator result. A successful duplicate/empty commit
  is durable progress too. Batch/checkpoint persistence is atomic; no fabricated external
  ID or receipt-time cursor is substituted for an upstream replay protocol.

Generic `ws_json` doesn't use Source-level `interval_seconds` or `timeout_seconds` to pace
or time-limit streaming. Its `options.connect_timeout_seconds`, `options.heartbeat_seconds`
and `options.reconnect_max_seconds` control establishment, Ping/Pong and reconnect backoff.

`ExternalIdDedup` 保留 NFC/trim、大小写和 `source_id` 命名空间；重复上游事件不等于恢复了
断线区间。`ContentWindowDedup` 仍是弱去重，同桶可能合并真实相同事件，跨桶重放可能重复。
取消已排队的 `COMMIT` 也可能已经成功；恢复须读取 durable checkpoint 并遵守显式 replay
契约。Generic `ws_json` 不能承诺补回离线事件，端到端也不承诺 exactly-once 或严格顺序。

### Redirect Credential Scope

凭证隔离依赖已核对的 SDK 17.4 public 行为，不只依赖其常见认证 header stripping。
[Transport](../../src/relay_engine/sources/ws_connection.py) passes the original URI host
and effective port explicitly to public `connect`, with `proxy=None`. The audited SDK rejects
cross-origin redirects with explicit host/port, and rejects TLS downgrade before the target
request. This protects arbitrary secret-header names, not only `Authorization` or `Cookie`.
Bounded same-origin redirects remain allowed within one overall opening timeout.

同一个 origin 的全部路径均视为 Source 凭证可信域。不能描述为禁用所有 redirects，也不能
把一次 logical establishment 称为严格一次 TCP attempt；same-origin handshakes 可有多次。
没有 SDK private hooks、全局环境修改或 logger-level 修改。将来升级 SDK 须重新审计并重跑
redirect tests，不能只依赖版本范围推定同样的安全边界。

## Limits, Backpressure And Reconnect

| Setting | Default / policy |
| --- | --- |
| `max_message_bytes` | `1_048_576`; positive integer, caller-reducible, at most 1 MiB |
| SDK `max_queue` / `compression` | `1` frame-buffer high-water mark / `None` |
| `max_decoded_response_bytes` | `33_554_432`; caller-reducible HTTP decoded-body cap |
| Serialized event / batch caps | `262_144` bytes per event / `100` events |
| Backlog soft / hard | `10_000` / `50_000`, hard at least soft |
| Reconnect | One-second base; positive integer `reconnect_max_seconds`, default `60`; final jittered delay bounded by that cap |

Storage applies `min(settings.max_event_bytes, parsed.config.engine.max_event_bytes)` and
`min(settings.max_batch_events, parsed.config.engine.max_batch_events)` to every Source,
including custom factories, preserving `settings.database` and `busy_timeout_ms`.
Oversized batches/events are rejected without checkpoint advance. Message buffers, JSON
decoding, object copies and fan-out still consume memory; these caps aren't whole-process bounds.

`B = COUNT(incoming_events WHERE status='pending') +
COUNT(deliveries WHERE status IN ('pending','retry','sending'))`.
Future retries and unexpired sends count; terminal work doesn't. On pressure checks with
`B >= soft`, close/drain the stream and wait; report `backlog_hard` at `B >= hard`.
Resume only below soft while routing/delivery keep draining. Non-replayable Sources emit
`gap_risk` reasons `backpressure`, `disconnect` or `shutdown` for those possible gaps.
这是风险告警，不是已测量丢失数量或无损暂停保证，也不是事务容量预留；在途工作、并发
Sources 和 fan-out 仍可能越过阈值。

Expected `SourceError` retries indefinitely; normal stream end also reconnects.
The backoff base starts at 1 second, doubles with saturation, and uses
`delay = min(configured_cap, base * jitter())`, with default jitter in `[0.8, 1.2]`.
`reconnect_max_seconds` accepts positive integers without an artificial 60-second ceiling;
the default remains `60`. The backoff algorithm is unchanged: the final jittered delay
never exceeds the user's configured cap. Reset after every successful
durable commit, including all-duplicate progress, not merely after a successful handshake.
`StorageError` and unexpected trusted-plugin/reporter defects propagate as fatal errors.
A frame-rejection callback's own `SourceError` is promoted narrowly to a safe
`ValueConstraintError` raised `from None`, without retry. Other unexpected exception
identities remain unchanged.

## Shutdown And Failure Ownership

停机沿用首次共享 grace，不给每个 Source、调用者或重复关闭重新计时。Grace 默认 30 秒，
到期只能请求取消，不能把仍在物理收尾的任务当作已完成。

- Stop rejects fresh acquisition/routing/delivery admission and pauses polling scheduling.
- Cancel an idle iterator advance once and drain it before iterator close. An admitted
  commit finishes unless shared grace expires; cancellation then retains storage's
  queued-COMMIT ambiguity and durable replay rules.
- Keep SQLite, adapters, Clients and logging ownership live until physical drain completes,
  including repeated cancellation. Backoff and pressure waits wake on stop.
- Preserve the first fatal exception-object identity over later body/cleanup failures.
  `open_streaming` selects with explicit `None` checks, including falsy owned errors.
  An already handled caller exception is not an owned failure. External cancellation
  propagates after drain, and uncertain claimed sends retain lease/unknown recovery semantics.

## Safe Reporting And Privacy Limits

`StreamReporter.emit(StreamReport)` receives only `source_id`, `code`, optional `reason`,
`backlog` and `delay_seconds`. Codes: `stream_ok`, `stream_failed`, `stream_ended`,
`frame_rejected`, `reconnect_scheduled`, `backlog_soft`, `backlog_hard`, `backlog_resumed`,
`gap_risk`. Rejection reasons are `decode`, `mapping`, `limit`; other Source failures use
the existing safe `SourceError` codes. `stream_ok` means durable commit, not destination success.
No raw URL, headers, subscription, payload, cursor, SDK exception or close text enters reports.

非公开 headers 沿用精确 `${ENV:NAME}` 规则，预检可用性，每次 establishment 重新读取密钥。
不把真实密钥写入 URL、订阅字面量或 snapshot。Owned SDK protocol 与 cleanup 使用独立的
unregistered `logging.Logger`、`NullHandler`、`propagate=False`，保留外部 WebSocket 与
application markers。HTTPX/httpcore 的 owned-context 过滤保持原行为。

共享 `aiosqlite` logger 仍在任一 owned polling/streaming storage context 存续期间被全局
抑制，包括无关使用者；从 connection entry 覆盖到物理关闭及首次 public stop acknowledgement，
最后一个 context 退出后恢复，不改 levels。旧 openers 在 guard 外行为不变。
这不是任意插件日志沙箱，意外可信插件异常仍传播，不能保证所有 traceback 都不含敏感信息。
SQLite 与备份仍含消息内容，须控制访问权限；Phase 6 没有 retention 清理。

## Dependency Provenance

第七项直接依赖为 `websockets>=17.4,<18`，保留 `requires-python = ">=3.12"` 和六项旧依赖。
使用者通过 pip 提供 17.4；installed metadata 为 `Requires-Python >=3.11`，无
`Requires-Dist` 与 `direct_url`。这不证明本地 checkout 来源或 installed-wheel byte parity。
Metadata-only resolver 未安装或克隆：唯一 `pylock.toml` 共 37 records，36 条旧完整 records
及 hashes 全部保留，只新增 websockets 17.4，只有 root `.` editable。
既有 packaging lock/runtime `26.3/26.0` 与 Pygments `2.21.0/2.20.0` 差异保持不变。

Receipt: `../../tmp/opencode/phase6-dependencies.6L3zD4hj/RECEIPT.md`.
External ledger: `../../tmp/opencode/phase6-execution-20261108.md`.
以上 paths 均相对 repository root，属于外部证据而非仓库交付文件。
当前环境仅 Python 3.14.7/Linux；Python >=3.12 是要求，不是已验证的跨版本/平台结论。

## Verification Instructions

在已由使用者提供依赖的源码 checkout 根目录运行，不安装、不重新解析依赖。
以下为已完成源码 gates 的重跑命令；实际执行归属、结果和字节范围见 verification status：

```bash
python3 -m pytest
PYTHONPATH=src python3 -m unittest discover -s tests -t . -v
python3 -m pytest tests/architecture
python3 -m ruff check .
python3 -m mypy
python3 -m pip check
```

Domain/contracts、mapping、Source/factory 与 Supervisor focused modules：

```bash
python3 -m pytest -v tests/unit/test_streaming_*.py tests/unit/test_websocket_execution_values.py
python3 -m pytest -v tests/sources/test_json_mapping.py tests/sources/test_ws_*.py tests/application/test_websocket_factory.py
python3 -m pytest -v tests/application/test_ws_supervisor_*.py
```

混合装配、preflight、lifecycle 与真实 TLS 源码 surfaces：

```bash
python3 -m pytest -v tests/application/test_streaming_preflight*.py tests/application/test_streaming_composition*.py tests/application/test_streaming_lifecycle*.py
python3 -m pytest -v tests/application/test_streaming_session_wss.py tests/application/test_streaming_session_mixed.py tests/application/test_streaming_session_pressure.py
```

WSS/HTTPS harness 只用 loopback ephemeral ports、临时 SQLite、fake Clients 和已有
OpenSSL 生成的临时证书/密钥，不访问真实 provider。
旧 HTTP、CLI 与配置检查命令见 [Phase 5 验证指令](phase-5-polling.md#verification-instructions)，
Phase 6 已另行回归，不能将 Phase 5 历史结果归为本阶段新执行。`tests/` 不随 wheel 交付；
wheel-first regressions 使用独立提供的 frozen tests，并验证 relay imports 来自提取后的 wheel。
每次最终文档交付仍须重建审计 README-bearing wheel/metadata，不能从已审查旧工件推定新字节通过。

## Verification Status

主执行者 V3 源码与完整 source/wheel QA 均 PASS。随后一次新的串行独立 gate
`bg_cf28da10` / `ses_e44bb962fffeInSLeqO4M6fnY1` 返回 **APPROVE / HIGH，无 blockers**，
不是并行 panel，也不是从旧阶段批准推定。实际 verdict 为
`../../tmp/opencode/phase6-independent-gate-verdict.md`，保存的 SHA-256：
`924b82c1c57088e7644be006e2d09cc17db96b414d7244e3d0e252a072b5f3c9`。
Ledger 与 parent matrix 中更早的 gate pending 描述保留为历史，由该已完成 verdict 更新状态。

### Reviewed Byte Binding

以下外部路径均相对 repository root，不是仓库交付文件：

- `A = ../../tmp/opencode/phase6-artifact-tools-20261108-9c62e1/runs/review-code-v3`
- `F = A/frozen`, `W = A/wheel-imports`
- `P = ../../tmp/opencode/phase6-parent-review-v3`，主执行者日志为 `P-*.log`。
- `D = ../../tmp/opencode/phase6-independent-review-v3-DobawacC`，独立日志目录。
- Exact parent commands/scenarios: `../../tmp/opencode/phase6-parent-qa-matrix.md`.
- Chronological ledger: `../../tmp/opencode/phase6-execution-20261108.md`.

| Reviewed identity | Bound value |
| --- | --- |
| Baseline HEAD | `7f6c17eb4e646943713df424b661e0c7ed62633e` |
| Delivery inventory | 344 files |
| Manifest SHA-256 | `ac4afee50e6e521a42d46fc0b46b229c655e94dc492e9475d7ab4d5f41134145` |
| Archive SHA-256 | `67e6344a5810283700ef4fed5178dedda6d8e3afa449e935945d9f03b15378e6` |
| Delivery fingerprint | `203418c747b72ba3c1f165e73ea7021672801cd70558092a3f7c8b5526a2f1bc` |
| Code/test/config fingerprint | `fab44082e487be8e0255085f9e4132c6ad251f7543bd1f54982ebcb80282d725` |
| Reviewed documentation fingerprint, old bytes | `748142ade86733c895a0441cb4baf7618f4626e430e6b9cb96e7e6b4716beaf3` |
| Reviewed README SHA-256, old bytes | `34e16d299e8a82dbf3689c1279d9b5ab4978933caa5efe8a95db32ef8bede20a` |
| Reviewed wheel | `A/build/wheels/relay_engine-0.1.0-py3-none-any.whl` |
| Reviewed wheel SHA-256 | `4af73b821787c86238f5c922e011541ab4e575e9e94a22d9905d20f79423cfea` |

上表的 documentation/README hashes 属于旧 reviewed snapshot，不是这次刷新后的最终文档身份。
Code/test/config fingerprint 须保持不变；新 doc-only delivery 的 binding 按下文要求在外部记录。

### Execution Ownership And Results

下表主执行者列为亲自执行，不是 worker smoke；reviewer 列为独立重跑或明确标出的工件检查。
Reviewer 已核验 parent matrix 全部 16 rows，并分别检查主执行者日志。

| Check | Parent V3 | Independent reviewer |
| --- | --- | --- |
| Full frozen-source Pytest | 1055 tests / 1045 subtests, 167.16s | 1055 tests / 1045 subtests, 162.13s; `D/pytest.log` |
| Full unittest | 1055 OK, 159.636s | 1055 OK, 153.255s; `D/unittest.log` |
| Architecture | 18 tests / 178 subtests, 0.26s | 18 tests / 178 subtests, 0.23s; `D/architecture.log` |
| Actual forbidden-edge control | Temporary-copy Source-to-Client edge rejected by repository-wide test | Independently repeated; expected inner failure, wrapper exit 0; `D/architecture-mutation.log` |
| Static/runtime dependencies | Ruff clean; Mypy 326 files clean; `pip check` clean | Independently repeated, all clean; `D/{ruff,mypy,pipcheck}.log` |
| Source AND extracted-wheel manual QA | `selfcheck`, `pipeline`, `pressure`, `controls`, `falsy` all PASS | All independently repeated against F/src and W; `D/{source,wheel}-{selfcheck,pipeline,pressure,controls,falsy}.log` |
| Real PTY CLI | Help, DLQ help, empty run, config check and missing `-c` PASS for both origins | All independently repeated; `D/{source,wheel}-cli-{help,dlq,run,config,missing}.log` |
| New wheel-first regressions | 201 OK, 22.224s; 123 relay module origins under W | 201 OK, 21.729s; 123 origins under W; `D/wheel-regressions.log` |
| Offline wheel/package audit | Built and audited: 128 exact package files, stubs/migration/RECORD/relayctl, seven direct requirements, exact UTF-8 README/METADATA parity | Independently audited existing wheel before/after; did not rebuild; `D/audit-{before,after}.log` |
| Byte/lock/code audit | All 344 root paths match frozen bytes/size/mode; protected inputs unchanged; 36 old complete lock records preserved | Independent before/after seals, root/protected-input and structural lock audits; `D/audit-{before,after}.log` |

两种来源的 CLI 均保留配置 hash
`bb3be19a881f7f5429db952981c2297efac7e47ba50a81fa655d4aa2a562ba94`；`run` silent/0，
missing `-c` exit 2。真实 PTY 调用已审计的 `relay_engine.cli:main` console target，
不声称重新安装了 console script。Reviewer 的 PTY-log audit 确认 26 个 exit-0 与两个预期 exit-2。

Manual scenarios 覆盖真实 verified WSS、strict mapping、reconnect/reopen/dedup、native mixed
HTTPS 独立推进、真实 SQL soft/hard/resume、shared grace expiry、held physical tails、repeated
cancellation、fatal/reporter/handled-caller/falsy controls 与 DEBUG privacy/outside markers。
历史路由 driver 刻意预置事件 A，证明 two WS-namespace events/four sends，不冒充两个 fresh
live inserts；独立的已交付 acceptance test 覆盖 fresh live A/B。Pressure 每个 scenario 为 six sends。

主执行者与 reviewer 均已读全部 57 个 changed Python files，最大为 217 pure lines。
主执行者 Python LSP clean；reviewer **未独立重跑** wheel build、resolver、helper-tool self-tests
或 LSP，只检查这些主执行者工件。完整独立命令与 exit statuses 保留于 `D` 各日志头。
TLS rejection、scheduler diagnostics 与既有 slow-task notices 在负例和完整 suite 中可见；
zero extra tasks/threads/loop diagnostics 只属于受控正向 manual API/control scenarios，不代表整套测试零诊断。

### Repairs And Historical Scope

主执行者在 gate 前闭合的三个 Phase 6 findings 均已进入 V3 和独立验证：

| Repair | Reviewed behavior |
| --- | --- |
| Factory SSL draft | Removed application-layer SSL injection; TLS test injection stays in Source/test wrappers; architecture policy unchanged |
| Frame-rejection reporter failure | Callback-origin `SourceError` becomes safe `ValueConstraintError` raised `from None`, once, without retry; other unexpected identities remain |
| Falsy owned fatal | New `open_streaming` uses explicit `None` checks; exact first-fatal object survives later body/cleanup errors |

旧 `application/polling.py` 的 truthiness selection 仅是 inspection-only 历史范围外备注，
不是新的 Phase 6 blocker，也未在本阶段修复该 opener。早期 baseline/component runs、
首个引用不存在 `test_source_runner.py` 而未运行测试的命令、`review-code` bytecode build refusal
与被替代的 V2 结果均保留在 chronological ledger，不充作 V3 PASS 或新的独立 verdict。

### Final Documentation Delivery

独立批准仅绑定上述 reviewed bytes，不批准这次新增 Markdown。每次交付只串行刷新
`README.md`、`AGENTS.md` 与本 ADR，保持已审查的 code/test/config fingerprint。
主执行者须重建并审计包含最终 README 的 wheel/metadata，在实际执行后将 final doc-only
delivery identity、wheel identity 与 exact UTF-8 README parity 结果绑定外部 execution ledger。
ADR 不写自身 final hash，也不能由旧 wheel PASS 或 APPROVE 推定新文档工件已通过；
主执行者的最终字节审计不是一次新的独立 review。

使用者已批准 Phase 6 代码，并授权闭合后执行 31 个 atomic commits 与 prefix checks；
实际 commit/tree identities 与 prefix results 绑定外部 execution ledger，不 push。
没有 agent 安装、克隆或真实 provider 流量。
验证仅限 Python 3.14.7/Linux、loopback transports 与 fake destinations，不证明 Python 3.12、
其他平台、使用者运行验收、真实 provider 联调、后续阶段或生产部署。
