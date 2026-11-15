# Phase 7: Runtime And Non-Docker Operations

**状态：非 Docker Runtime/CLI 已实现；源码、source/wheel/manual 与完整负载 QA PASS；独立 APPROVE / HIGH，无 blockers。**
本 ADR 按实际执行归属记录已完成的 Phase 7 验证。一次串行独立 gate
`bg_4b145e92` / `ses_e41062beeffekAeA6fWvOKW0h5` 已返回上述结论，不是新的并行 panel。
独立批准只属于下述 reviewed candidate bytes 与 wheel，不自动覆盖后续文档或新工件。
每次交付的最终 README-bearing wheel 重建、metadata 审计和身份绑定仍由主执行者负责，
不能用本次批准代替，详见 [Provenance And Deferred Work](#provenance-and-deferred-work)。

## Context And Scope

依据 [设计](../../python_message_relay_engine_design.md) 的 Phase 7、§4.2、§5.4、§6、
§9.2 与 §13，将既有混合采集接入正式前台 CLI，补充只读运维、监控、备份恢复、retention
与有界压力验证。SQLite 仍是持久化事实来源，`application` 仍是唯一运行时编排层；
`cli.py` 与 `bootstrap.py` 只负责启动和装配，不把业务算法移入入口。

使用者明确延期全部 Docker 工作，这是范围选择，不是缺工具、待安装或阶段 blocker。
本次交付不包含 Docker artifacts、commands 或 verdict，也不包含 Phase 8 release/tag/freeze、
完整安全审计或部署承诺。原始设计与 `docs/commit_msg.md` 保持原样，不通过修改设计输入
掩盖延期范围。没有 metrics HTTP server、插件沙箱或真实 provider 授权。
本阶段验证仅限已有 Python 3.14.7/Linux 环境；Python >=3.12 是要求，
不是跨版本或平台验证结论。

使用者已授权在实际 QA 后自动执行 atomic commits，不 push；授权及提交计划不表示提交已执行，
也不等于使用者运行验收或生产批准。实际 commit identities 由主执行者写入外部 execution ledger。
当前文档刷新仅涉及 `README.md`、`AGENTS.md` 和本 ADR，不执行测试、服务、构建或 Git；
不修改旧 ADR、设计、`docs/commit_msg.md` 或另行维护的 `tests/manual/README.md`。

## Runtime And CLI Contracts

以下是已实现的当前契约，不是 Phase 6 baseline 行为；实际运行证据见 verification status。

- Reuse `application.streaming.open_streaming` and the existing `PollingSession`, with
  one SQLite/storage set, Router and Dispatcher. Preserve the original `parsed.snapshot`.
- Keep preflight before SQLite and explicit `session.run()` after context entry; recover
  expired claims before starting acquisition and workers. The formal CLI owns its run
  task, `SIGINT`/`SIGTERM` handling, maintenance, monitoring and resource drain.
- Existing explicit openers retain their boundaries: entry does not automatically start
  acquisition, routing or delivery. Their callers still drive work and own tasks/signals;
  adding the CLI must not silently turn them into process runtimes.
- Keep migration `0001`, configuration/snapshot wire formats, canonical hashes,
  dependency requirements and `pylock.toml` unchanged. No new dependency is approved here.

### Public APIs

- `application.runtime.Runtime(config_path: Path, *, session_factory=None)` starts no work
  at construction. Explicitly await `run()`, call synchronous `stop()`, then await
  `aclose()` to stop/drain. Overlapping or repeated runs and restart are rejected.
- The optional `session_factory: SessionFactory | None` receives `settings`, `parsed`,
  `secrets`, `reporter`, `stream_reporter` and `outcomes`; it returns an async context
  manager yielding the existing `PollingSession`. The default uses `open_streaming`.
- `bootstrap.run(config_path: Path)` is the synchronous foreground entrypoint. It owns
  `SIGINT`/`SIGTERM` handlers and restores previous handlers on exit. A synchronous stop
  latch queues shutdown work rather than reentering pipeline admission from a signal.
- `application.streaming.open_streaming` adds the optional keyword
  `outcomes: OutcomeObserver | None = None`, after the existing `clock` / `jitter`
  keywords. It observes normally acknowledged repository calls without starting work
  at entry or claiming remote success. Reporter/observer `emit` must remain synchronous
  and nonblocking, with no I/O. Existing signatures and behavior of other openers stay
  unchanged; canonical `builtin_registry()` Source entries remain schema-only.
- Cold application APIs are `read_status(config_path) -> StatusReport`,
  `read_queue(config_path, *, limit=50, status=None)`, `initialize_database(config_path)`
  and `make_backup(config_path, *, destination: Path)` in `application.operations`.
  They don't construct a Runtime or perform executable plugin discovery.

### CLI And Migration

| Current CLI | Contract |
| --- | --- |
| `run -c PATH` | Foreground continuous runtime; exit `0` after clean stop/drain, `1` for fatal failure, `2` for usage errors, including missing `-c` |
| `status -c PATH` | JSON `StatusReport(database, runtime, healthy)`; exit `0` on a valid DB read even if Runtime is absent/unhealthy |
| `health -c PATH` | Same JSON report; exit `0` only for verified `running`, heartbeat age `0..15s` and a successful read-only DB probe; otherwise `1` |
| `queue list -c PATH --limit 50 --status retry` | Safe routing/delivery metadata; limit `1..1000`, default `50`; optional status `pending`, `sending` or `retry` |
| `db backup -c PATH --output DEST` | Existing-only read-only source, no source migration; Online Backup to a new destination in an existing parent, including under an active owner |
| `db migrate -c PATH` | Explicit database create/migrate under cooperative ownership, no SDK/plugin or secret requirement |

Run these forms from the repository root with already provisioned dependencies,
without installing, cloning or resolving anything:

```bash
PYTHONPATH=src python3 -m relay_engine run -c PATH
PYTHONPATH=src python3 -m relay_engine status -c PATH
PYTHONPATH=src python3 -m relay_engine health -c PATH
PYTHONPATH=src python3 -m relay_engine queue list -c PATH --limit 50 --status retry
PYTHONPATH=src python3 -m relay_engine db migrate -c PATH
PYTHONPATH=src python3 -m relay_engine db backup -c PATH --output DEST
```

An already installed `relayctl` exposes the same command forms. `PATH` / `DEST` are
operator-selected; relative `storage.sqlite_path` values use the working directory.
Naked `run` is no longer a no-op: it now exits `2`. Update old scripts to supply
`-c PATH` and expect a foreground process, startup I/O and signal-driven shutdown.
Known operation failures exit `1`; usage errors exit `2`. There is no manual retention command.

`configs/relay.example.yaml` remains a provider example, not a runnable local fixture.
Placeholder environment values are only for its read-only `config check`, never `run`.
Use an operator configuration and valid credentials for authorized operation; don't
disable TLS or edit the provider example to manufacture local success.

`status`, `health`, `queue list` and the source side of `db backup` use existing-only SQLite with
`mode=ro` and `query_only`, including committed live-WAL data. They must not import
SDKs/plugins, resolve or require secrets, create a source DB, or run migrations.
Reading configuration for its storage path must not invoke executable plugin discovery.
Missing/incompatible databases fail safely rather than being initialized by inspection.
`config check` keeps its existing read-only contract; existing DLQ operations retain
their established read/requeue boundaries.

## Cooperative Ownership

Linux `flock` coordinates only the new Runtime and `db migrate`, not historical
explicit openers, DLQ mutations or arbitrary SQLite writers. Migration refuses an
active cooperating owner; inspection and Online Backup don't acquire that ownership.
Use a trusted local filesystem with working WAL locks.

- Require the selected DB parent to be effective-UID-owned and not group/world writable.
  Reject symlink path components and hardlinked databases; live DB/directory/lock swaps
  and forking an owner are unsupported.
- Store state beside the DB in `.<dbname>.runtime` at mode `0700`, with `owner.lock`
  and `snapshot.json` at `0600`. Keep the stable `owner.lock` inode through ALL physical
  send/DB/log drain. Never unlink or replace it, including during shutdown or cleanup.
- Ownership itself doesn't create/open SQLite. Cold inspection creates no DB or
  runtime sidecar; absent/invalid state can't become evidence of a running owner.

## Monitoring And Health

监控采用有界 sidecar，避免为只读运维引入网络服务或历史 schema 变更。SQLite gauges 与
进程观察分开陈述；最近一次有效观察不是瞬时存活证明，也不能当作持久化全历史统计。

- Publish an atomic sidecar of at most `256 KiB` (`262_144` bytes). Bound readers too;
  an oversized or invalid document is not a valid runtime observation.
- Bind observations to boot identity, PID, process start ticks, namespace provenance
  and DB device/inode. Verify PID/time namespaces and public process identity rather
  than accepting a PID alone; mismatched or unverifiable provenance cannot establish health.
- Emit the heartbeat and drain bounded diagnostic records from the application event
  loop every `5s`, including physical shutdown; freshness is `15s`.
  A blocked loop must not receive a fresh heartbeat from an independent background writer.
- Fix the Source inventory at startup. Reporter `emit` performs no I/O: it updates bounded
  process-local observations only, without DB/network/file access or blocking log writes.
- Source `last_success_at_ms` means this process observed a normally acknowledged `poll_ok` or
  `stream_ok`, including valid empty/all-duplicate batches. A handshake or attempted
  commit is insufficient. Success starts as unknown after restart; do not reconstruct
  it from a checkpoint or reuse a previous process's sidecar success timestamp.
  A quiet WebSocket isn't itself a fault or a reason to fabricate a recent success.
- Track application-owned tasks and bounded process-local counters, not durable all-time
  totals. Counter reset/restart and unavailable observations must remain explicit.
- Health requires a valid bounded sidecar, matching provenance, phase `running`, heartbeat
  age in inclusive `0..15s` using `CLOCK_BOOTTIME`, and a successful read-only DB probe.
  Reject negative ages.
  This is a recent-observation check, not instantaneous liveness or destination health.
- DB gauges remain available without a valid sidecar. Report their own `as-of` separately
  from heartbeat/Source observation times; stale runtime data must not hide durable work.
  SQL `as_of_ms` covers retained event/delivery inventory, open DLQ counts and oldest
  pending time. Filesystem DB/WAL/free-space measurements have their own
  `footprint.sampled_at_ms` and `provenance`, not a fictitious atomic SQL/FS sample.

### Structured Logs And Privacy

Use scoped engine JSON logs at `engine.log_level`. With `engine.log_file` omitted or `null`
(the default), output goes to stderr. A configured file is the only engine JSON output,
including reports, runtime phases, metrics and diagnostics. An explicitly supplied logger stream
retains its behavior only without a file; with a file it is ignored, never written, flushed
or closed. Startup/CLI errors before logger establishment may still use stderr.
Use fixed safe codes, bounded fields and IDs such as `event_id`, `delivery_id` and `target_id`.
IDs are log fields, not metric labels.
Exclude payloads, URLs, raw exception text, credentials, authorization values and secrets
from owned logs, sidecar and cold command output. Expected failures use safe categories.

The optional file is UTF-8 JSONL, append-only without truncation, with new-file mode `0600`
and existing permissions retained. Paths resolve from cwd and require an existing parent.
Reject blank/NUL paths at configuration parsing and nonregular/symlink/hardlinked endpoints
at open. Protect the active DB, WAL/SHM/journal and runtime owner directory by resolved path
and file identity. No rotation, size cap or live path replacement is supported.
There is no hot reload; stop/drain and restart to change the level/path or reopen the file.
Open only in Runtime, after acquiring ownership and before pipeline admission; open failure
is a fixed safe configuration error. Configuration checks, cold operations and explicit
storage/acquisition openers have no log-file side effects. All file I/O uses the existing
serialized executor, physically draining open/write/flush/close through repeated cancellation
before owner release. Known sink failures increment best-effort counts without recursive logs;
a configured file's later failure never falls back to stderr or an injected stream.
Close only engine-owned files. External/root/SDK logger state, existing guards and routing
snapshots are unchanged.

Every `60s`, the Runtime emits `27` fixed process-observed aggregate counts, separately
from SQL gauges and logging-failure counts. These cover acknowledged repository calls
and their operation-specific affected counts, Source reports, inserted/duplicate events,
routing/delivery observations and dropped diagnostic records. They reset on restart;
they aren't durable all-time totals, remote-delivery proof or reconstructed SQL history.
Unavailable latency and dead/retry totals aren't invented. Metrics are INFO records,
so `engine.log_level` can suppress them. Bounded log buffers drop records, never
durable work; reporter `emit` doesn't perform blocking log writes.

Ordinary `repository` reports for `operation=recover_expired_claims` use DEBUG when `affected=0`,
hidden at INFO; positive affected counts remain WARNING. Recovery scheduling and metric accounting
are unchanged. These reports retain batch-publication timestamps and the regular observation buffer,
not the diagnostic record's occurrence timestamp or `run_id`.

Optional `DiagnosticObserver` bindings forward one no-I/O observer through HTTP/WSS acquisition,
routing, delivery and lifecycle owners. Runtime enables its independent 1024-record buffer
only at DEBUG; encoded diagnostic records are capped at 4096 bytes, including the newline.
These diagnostic-specific bounds don't apply to every DEBUG log. Explicit openers start no acquisition,
routing or delivery tasks and own no log sinks. Pure processing returns bounded trace values;
application code emits them after
evaluation, without inventing per-processor timings or durable transitions from call ACKs.
Diagnostic records retain observation time and run ID; oversized correlation IDs are omitted,
not truncated. `diagnostic_records_dropped_total` is separate from existing outcome drops.
The [logging guide](../logging.md) defines the phase-specific fields and limitations.

既有 SDK 日志保护及共享 `aiosqlite` 抑制边界不因此扩大为任意插件日志沙箱。插件仍是可信
代码，不能宣称所有第三方日志或 traceback 都安全。Sidecar 不是任务队列，也不是 DB 真相来源。

## Retention

保留期沿用 `storage.retention_days`，默认 30 天。清理按完整 event family 判断，不能只看 event 年龄，
也不能删除仍可工作的子任务或 open DLQ 的来源。

- Run hourly, with at most `10` chunks of at most `100` parent events per invocation.
- Select and recheck eligibility inside each `BEGIN IMMEDIATE` transaction. Require a
  terminal parent with old, non-null `routed_at_ms`, and old, non-null
  `completed_at_ms` for every child delivery.
- Exclude any family with active children (`pending`, `retry`, `sending`) or an open
  family DLQ, whether the DLQ refers to routing or a child delivery.
- Protect unfinished attempt histories too, including missing `finished_at_ms` or a
  still-`started` outcome, even if parent/child status otherwise appears terminal.
- Delete attempts, deliveries and their parent event atomically within the chunk;
  preserve foreign-key enforcement and rollback/drain semantics.
- Keep ALL DLQ markers, including requeued/closed history, and keep ALL routing snapshots
  and Source checkpoints. Do not run `VACUUM`.

An already requeued DLQ ID remains a permanent no-op even after its family is pruned.
`100` 是 parent count，不是严格 SQL row count 或 wall-time 上限；一个 family 可含大量历史。
Pruning 会结束已删除 ID 的去重保护，旧 `external_id` 再出现可以重新入站，不承诺永久幂等。
保留 DLQ、snapshots 与 checkpoints 也意味着数据库空间不会被此策略完全封顶。

## Backup And Restore

Use SQLite Online Backup from an existing-only read-only source. Reject source aliases
and any existing destination, including symlink/hardlink aliases; require a new `DEST`
in an existing parent. It may run under an active Runtime owner. Never overwrite a
backup or copy a live `.db` alone. The explicit destination write doesn't grant source
mutation, and failure never initializes or migrates the source.

The command reserves a private `0600` destination. After reservation, failure or
cancellation drains SQLite and normally leaves a private empty file for operator
inspection/removal, not a valid backup. Filesystem failure may prevent invalidation;
only normal command success confirms completion, never mere file existence.

备份含消息内容，仍需可靠本地 WAL 存储、权限和访问控制。文件存在或完整性检查本身
不足以证明恢复成功。主执行者已在 source 与 wheel 的真实 CLI controls 中完成 live Online
Backup，并分别从原 DB 与备份恢复原始 pending IDs、历史快照及绑定，实际继续处理这些任务，
没有用新插入事件代替恢复。Source/wheel backup regressions 与独立 reviewer 的额外
19 项 wheel-first backup cases 均通过；证据归属见 verification status。
Restore QA must verify actual pending work and its historical bindings, then resume it.
Before selecting a restored DB via `storage.sqlite_path`, stop all cooperating owners
and legacy/arbitrary writers; don't replace a live DB pathname. Retain compatible
historical Source/Client/target/plugin bindings. A passing loopback drill doesn't prove
that an operator's future backup or restore is usable without its own verification.

## Shutdown And Reliability Limits

- Default shutdown grace is `30s`, shared from the first stop request, not renewed per
  component or repeated close. Stop fresh admission, then request cancellation on expiry.
- Grace is not a hard deadline. Drain through repeated cancellation before closing live
  resources; native SDK timeouts and physical send/DB/log tails may take longer. Keep
  lock ownership until ALL physical drain completes. The default claim lease stays `120s`.
- Preserve the first owned fatal exception-object identity, including falsy exceptions,
  over later body/cleanup failures. A handled caller exception is not an owned fatal.
- Uncertain sends remain `unknown` and possibly duplicate after lease recovery; do not
  mark unfinished requests succeeded. Cancellation after queued COMMIT may mean success.

不承诺端到端 exactly-once、严格顺序或无 replay WebSocket 的无损恢复。Linux lock/provenance
语义不能推定其他平台可用；Python >=3.12 是要求，不是已完成的跨版本验证。

## Predeclared Workload Contract

以下门槛在执行前声明，保持原值；主执行者已完成 source 与 wheel 两次完整运行，实际结果见
verification status。采用加速模拟，不称为 24-hour soak，也不把原设计“10,000 条/日”
改写成已证明的生产吞吐承诺。

| Dimension | Required observation |
| --- | --- |
| Input | `10_000` unique inputs; payload at most `1 KiB` each |
| Fan-out | Two targets per input; `20_000` unique deliveries, with no silent task loss |
| Elapsed time | At most `1800s` for the declared workload |
| Peak RSS | At most `512 MiB` |
| RSS tail growth | At most `32 MiB`, compared at equivalent drained checkpoints |

Record input/delivery uniqueness, terminal outcomes, memory sampling and the exact
measurement interval. Do not compare a busy checkpoint with a drained one to claim a
flat memory tail. Use loopback fixtures and fake destinations, not real provider traffic.

## Verification Status

**Phase 7 非 Docker 实现与主执行者 QA：PASS。独立 gate：APPROVE / HIGH，无 blockers。**
下表属于本阶段 reviewed candidate，不借用 Phase 4/5/6 的历史批准。主执行者亲自运行的
17-row QA matrix 位于 `../../tmp/opencode/phase7-parent-qa-matrix.md`；独立 reviewer 的
实际重跑和仅审计项目分别列于后文，不能把两者归属混用。

| Evidence scope | Required verification | Status / evidence |
| --- | --- | --- |
| Source gates | Full Pytest/unittest, architecture including CLI helpers and forbidden-edge control, Ruff, Mypy, `pip check`; protected input/wire/hash/lock checks | PASS / primary Pytest 1377 in 337.62s, unittest 1377 in 314.995s, architecture 30 in 0.63s; Ruff/Mypy425/pip clean; protected bytes unchanged |
| Source and wheel API/CLI | Real TLS mixed pipeline, normal stop, `run` exit `0/1/2`, manual commands and real PTY; wheel import origins, metadata and exact captured README parity | PASS / primary corrected wheel API 266 in 128.269s, 141 origins, separate 12 cold regressions in 2.118s; 154 package files audited; both PTY exit witnesses recorded |
| Monitoring and cold operations | Lock contention/stable inode, PID/start/boot/namespace/DB mismatch, stale/invalid/oversized sidecar, blocked-loop heartbeat, empty/duplicate success, restart unknown; DB gauges without sidecar and no SDK/plugins/secrets/create/migrate | PASS / source and wheel regressions; primary and independent source/wheel 16s blocked-loop and real-CLI checks |
| Retention and backup | Eligibility/active-child/open-family-DLQ/unfinished-history exclusions, atomic rollback/cancellation, retained markers/snapshots/checkpoints, alias/existing-destination rejection, failed reservation, live-WAL backup and actual pending-work restore | PASS / source and wheel tests, primary 22 direct backup cases in 3.78s and both real-CLI recovery controls; independent backup coverage below |
| Failure and shutdown | Startup/body/cleanup fatal identity including falsy errors, repeated cancellation, grace expiry and held physical tails, lease/unknown recovery, TLS/privacy failures and no surviving owned work | PASS / source/wheel lifecycle regressions and real controls; repeated signals share first grace and owner remains held through physical drain |
| Workload | All predeclared input, fan-out, time, peak RSS and drained-tail thresholds with measured logs | PASS / primary source and wheel each reconcile 10000 unique inputs / 20000 successful deliveries; measured results below |
| Independent review | One independent gate after actual source/wheel/manual QA, bound to reviewed bytes and explicit rerun/audit ownership | APPROVE / HIGH / no blockers; `bg_4b145e92`, saved verdict and exact binding below |

### Reviewed Byte Binding

以下全部身份只标识已审查的 `phase7-review-code-v1` candidate，不是本次新 Markdown、当前
doc-only delivery tree 或未来 wheel 的身份。Capture 是 sealed byte archive，不是新 Git commit/tree。
Review worktree 为 `../../tmp/opencode/phase7-independent-review-v1`，以 baseline
`50980c09b0f788f013f458fe900c341a13f43b14` detached/locked 后装入审查字节。

| Reviewed object | SHA-256 / fingerprint |
| --- | --- |
| Code/test/config | `671b3f704119f3eba26261d4c6d806929d66b2afc8060f26586587a02c40dea6` |
| Delivery | `3ff84ad8ae7faa07bed87478759423f96d99286ed42635e5affa34b91d18ca17` |
| Manifest | `35dffa6868cb0b52fccb688e91d18b4306a3202b9f17cbd1b03207436a95b57a` |
| Archive | `278c24e8572ca71799215b68130135641fc48dd97ec3f7f222ad91ec51ae8433` |
| Review wheel | `752045a521eb678053af9122f378714c9ada8cedcced18b30e01c2b30b7075f6` |
| Captured README | `f556d8416ccd3b12a06de92972c89ca67480d774cc8d3b22f9cd3d4254ec969f` |
| Saved independent verdict | `b1bb8315f3972e37f7c27d0e39b9b8253d2284eb6713dddfc3a1d3369fc8c4db` |

Artifact directory, relative to repository root:
`../../tmp/opencode/phase6-artifact-tools-20261108-9c62e1/runs/phase7-review-code-v1`.
沿用的 helper 名称/schema 是 generic artifact tooling，不转移 Phase 6 批准。
Reviewer 独立 before/after 核对全部 **445 delivery files** 的 bytes/modes，以及 archive、
frozen copy、helper bytes、wheel extraction、RECORD、metadata 与 captured README parity。
完整 verdict 已保存为 `../../tmp/opencode/phase7-independent-gate-verdict.md`。

### Primary Source And Wheel Evidence

主执行者实际完成 full source Pytest **1377 passed in 337.62s**、完整 unittest
**1377 OK in 314.995s**、architecture **30 passed in 0.63s**，含 forbidden-edge injection。
Ruff、Mypy **425 files**、`pip check` clean；全部 **107 changed Python files** 的主执行者
LSP clean。Maximum changed module 为 **229 pure lines**，changed production maximum **189**。
设计、`docs/commit_msg.md`、migration `0001`、`pyproject.toml` 与 `pylock.toml` 保持原字节；
provider example、既有 wire/hash 与依赖声明不变。

Reviewed wheel 已审计 **154 package files**、stubs、migration、RECORD、console entrypoint、
七项依赖、Python >=3.12 requirement 及 exact captured UTF-8 README/METADATA body parity。
主执行者 corrected wheel-first API run 为 **266 tests OK in 128.269s**，确认 **141** 个
main-runner relay module origins 来自 extraction；另有 **12** 项 cold regressions，**2.118s**。
这不是本次文档更新后的 wheel 审计，后续交付责任见文末。

首次 wheel API run 保留为 harness history：**266 tests / one setup failure in 126.157s**。
其中一个 test 子进程使用 CWD-relative `PYTHONPATH=src`，首次 external CWD 下无法 import，
未进入 API 行为。未改生产代码、测试或断言；在 owned external CWD 将 `src` symlink 只指向
已审计 wheel extraction 后，同一组 266 tests 全过。故意 hardcode checkout `src` 的测试
未被重标为 wheel coverage。失败与修正 transcript 分别位于：

- `../../home/work/.local/share/opencode/tool-output/tool_1bedb54c2001lB7vQ6EtCNJc2j`
- `../../home/work/.local/share/opencode/tool-output/tool_1bee09f61001H1zdCYH4g5UR0e`

### Declared Workload Results

两次均为主执行者亲自运行，使用实际 CLI、TLS loopback HTTPS/WSS 与 Apprise JSON loopback
sinks，不是 fake Session 或小样本。每次 first checkpoint 为 **2000 inputs / 4000 deliveries**，
final 为 **10000 / 20000**；两点均已 durable-drained，并逐项核对 IDs、receipt-target pairs、
终态及尝试历史。每个 serialized input 至多 **1 KiB**，padding **768 B**。

| Primary run | Final inputs / successful deliveries / success attempts / SDK sends | Elapsed | Daemon peak RSS | Drained-tail growth | Backlog / DLQ |
| --- | --- | --- | --- | --- | --- |
| Source | 10000 / 20000 / 20000 / 20000 | 612.4387545s | 103170048 B (98.39 MiB) | 6451200 B (6.15 MiB) | 0 / 0 |
| Wheel | 10000 / 20000 / 20000 / 20000 | 595.8191758s | 103690240 B (98.89 MiB) | 6070272 B (5.79 MiB) | 0 / 0 |

两者均满足 **1800s / 512 MiB peak / 32 MiB tail** 预声明预算；tail 比较等价 drained
checkpoints，不拿 busy checkpoint 冒充稳定内存。均 clean TERM exit0，无 forced kill、deadline
expiry 或 unexpected exit。精确 receipts：

- Source: `../../tmp/opencode/phase7-parent-source-acceptance.json`, **11360** RSS samples.
- Wheel: `../../tmp/opencode/phase7-parent-wheel-acceptance.json`, **11057** RSS samples.
- Matching final event digest: `d5eb4a79191f8ed9a81f7fec7aac2340a93aa0734e07c51854c22cb6462164b7`.
- Matching delivery/receipt digest: `eb730688065282e933b4cb1034eb402259afaa4312879667feb13d4da8a71f96`.
- Both final daemons: **147 relay modules**, matching module-byte digest `8285f2246e9683a8f52f46d50861ebb567a20bad7f83b32bce03cd728dc095b9`; selected-root bindings differ as required.

Source/wheel 的 **50000 / 45000 WSS wire frames** 是 fixture reconnect 时的 stable-ID
replays，不是 unique inputs，不证明 generic resume 或无损恢复，也不推测未观察到的重连原因。
这是加速模拟，不是 24-hour soak、真实 provider、跨平台或 universal-memory 结论。
RSS 只度量 owned Linux daemon PID，不把 fixture/helper 进程内存算作 daemon 的测量值。

### Actual CLI Controls And PTY

主执行者在 source 与 wheel 均亲自执行三类 controls，receipts 分别为
`../../tmp/opencode/phase7-parent-source-controls.jsonl` 与
`../../tmp/opencode/phase7-parent-wheel-controls.jsonl`：

- `dlq_requeue_debug_privacy`: real false send、DEBUG canaries、DLQ safe output、failed-target-only requeue；不重发成功 sibling，隐私断言通过。
- `sigkill_lease_backup_restore`: intentional SIGKILL exit `-9`，只对 persisted send lease 作 test-clock injection；live Online Backup 后原 DB 与 backup 都恢复 original pending IDs 和历史绑定并继续工作。`-9` 不是 clean shutdown。
- `repeated_signals_shared_grace_owner`: repeated TERM/INT 共用首个 grace，超出配置的 1s grace 后 physical tail 仍保持资源与 owner；release 后 exit0。该 control 故意留下供后续恢复的 work，不宣称全成功或普通 `send_cancelled`。

真实 source/wheel PTY 均观察到 live health0、idle recovery INFO、Ctrl-C 后 `stopping`/`stopped`，
随后 cold health1。主执行者明确 shell witnesses 分别为 **`QA_SOURCE_EXIT=0`** 与
**`QA_EXIT=0`**，不从空的 tmux status 字段猜测退出码；wheel 还实际观察到 60s metrics JSON。
Owned wrappers 位于 `../../tmp/opencode/phase7-wheel-regression-UNzWMMhC/qa-source-pty.sh`
和同目录的 `qa-pty.sh`。

Blocked-loop control 在 source/wheel 都先取得 fresh health0，再在真实 event loop 阻塞
**16s**，保持其他线程可运行。Snapshot bytes/boottime 不变，live running provenance 仍有效，
但 health 变为1，DB gauges 仍可读；release + TERM exit0。主执行者 driver 与 receipt 为
`../../tmp/opencode/phase7-parent-blocked-loop.py`、`../../tmp/opencode/phase7-parent-blocked-loop.jsonl`。
没有增加生产 clock/gate hook；不能把独立线程产生的新 heartbeat 当作 event-loop 存活证据。

### Actual Independent Reruns

以下仅列 reviewer 亲自执行的结果，完整归属以 saved verdict 为准：

| Check | Independent result | External evidence relative to repository root |
| --- | --- | --- |
| Full source Pytest | 1377 passed in 331.84s | `../../tmp/opencode/phase7-independent-source-gates.log` |
| Architecture, including forbidden-edge injection | 30 passed in 0.64s | Same source-gates log |
| Ruff / Mypy / `pip check` | Clean / 425 files clean / clean | Same source-gates log |
| Selected wheel-first lifecycle, telemetry, retention, health and real-CLI regressions | 176 tests OK in 126.643s; 136 main-runner relay origins under extraction | `../../tmp/opencode/phase7-independent-wheel-regressions.log` |
| Additional wheel-first backup cases | 19 tests OK in 2.328s; 73 relay origins under extraction | `../../tmp/opencode/phase7-independent-wheel-backup.log` |
| Source and wheel blocked-loop health | Both health0, 16s unchanged snapshot with live provenance, health1, release/TERM0 | `../../tmp/opencode/phase7-independent-blocked-loop.jsonl` |
| Source and wheel real PTY | Both live health0, Ctrl-C/drain exit0, stopping/stopped, cold health1 | `../../tmp/opencode/phase7-independent-pty.jsonl` |
| Before/after byte/lock/wheel audits | All 445 delivery files match bytes/modes; archive, extraction, RECORD, metadata and captured README parity verified | `../../tmp/opencode/phase7-independent-artifact-{before,after}.log` |

Reviewer 也亲自执行 workload runner 的 negative controls，拒绝 equal-count receipt corruption、
missing durable deliveries、wrong import roots 和 failed final origin receipts，并验证真实
DLQ/requeue、SIGKILL/lease-unknown recovery、shared grace/held-owner controls。
**完整 unittest、两次完整 10k/20k 负载、wheel 构建、resolver、tool self-tests 与 LSP 未独立重跑**，
只审计主执行者相应证据；不能将主执行者 runs 写成 independent reruns。没有执行完整安全审计。
负例中的 TLS/scheduler diagnostics 与偶发 asyncio slow-task notices 不代表 blanket
zero-diagnostic failure；隐私结论限于已测试 owned paths，不扩大为任意可信插件 traceback 保证。

## Verification Instructions

以下是已验证入口与 driver 的重跑形式，不是本次 doc-only 编辑执行的命令。使用已有依赖，
不安装、不解析、不克隆。完整源码 gates 从 repository root 运行：

```bash
timeout --signal=TERM --kill-after=5s 600s python3 -m pytest
PYTHONPATH=src timeout --signal=TERM --kill-after=5s 600s python3 -m unittest discover -s tests -t . -v
python3 -m pytest tests/architecture
python3 -m ruff check .
python3 -m mypy
python3 -m pip check
```

实际 operator `run` / status / health / queue / migrate / backup command forms 见
[CLI And Migration](#cli-and-migration)，`PATH` 必须是 operator 配置，不能用 placeholder
provider example 启动。Test-only API/flags 与 TLS/import-root 边界见
[tests/manual/README.md](../../tests/manual/README.md)。该文件保留编写时 component-only /
PENDING 说明，未在本次修改；本阶段最终结果以本 ADR 与 saved verdict 为准。

Source declared acceptance and all three controls:

```bash
PYTHONPATH=src:. timeout --signal=TERM --kill-after=10s 1830s python3 -m tests.manual.phase7_acceptance --relay-path src
PYTHONPATH=.:src timeout --signal=TERM --kill-after=15s 180s python3 -m tests.manual.phase7_controls --relay-path src --scenario all
```

Wheel-first rerun against the already audited review extraction, not a new installation:

```bash
WHEEL_IMPORTS=../../tmp/opencode/phase6-artifact-tools-20261108-9c62e1/runs/phase7-review-code-v1/wheel-imports
PHASE7_RELAY_PATH="$WHEEL_IMPORTS" PYTHONPATH=".:$WHEEL_IMPORTS" timeout --signal=TERM --kill-after=10s 1830s python3 -m tests.manual.phase7_acceptance --relay-path "$WHEEL_IMPORTS"
PHASE7_RELAY_PATH="$WHEEL_IMPORTS" PYTHONPATH=".:$WHEEL_IMPORTS" timeout --signal=TERM --kill-after=15s 180s python3 -m tests.manual.phase7_controls --relay-path "$WHEEL_IMPORTS" --scenario all
```

The reviewed extraction is an external QA artifact. For another audited wheel, set
`WHEEL_IMPORTS` to that extraction and record its identity with the results. Keep
checkout `src` out of wheel-mode import paths; the checkout supplies only test fixtures.
Controls accept `--scenario all|dlq|recovery|shutdown`; the default is `all`.
Small acceptance flags reduce counts, not the declared memory budgets, and don't prove
the full workload. Neither this documentation review nor the commands above create a new independent verdict.

## Provenance And Deferred Work

主执行者提供的 Phase 6 baseline 为 `50980c0`。其历史批准只属于
[Phase 6 ADR](phase-6-websocket.md#verification-status) 的范围，不是 Phase 7 证据。
预批准 baseline checks 同样不能替代本阶段实现后的验证，故本 ADR 不复制其 PASS 数字。

External execution ledger: `../../tmp/opencode/phase7-execution-20261109.md`, relative
to repository root. Each delivery requires the parent to rebuild and audit the wheel
containing the final README, preserving the reviewed code/test/config fingerprint.
Record exact final doc/tree/wheel identities, actual README/METADATA body parity,
parent QA results and actual commit identities there. Don't write a self-referential
final hash in these documents or infer new metadata approval from the reviewed wheel.

本次仅闭合三份文档，不运行测试、服务、构建或 Git，也不产生新的独立 verdict。
主执行者负责按实际发生顺序追加 final-artifact/commit 记录，不把授权或计划当作已执行，
不改写 ledger/matrix 中先前写入的历史状态。上述独立批准仅绑定 reviewed bytes；
后续 doc-only 工件的主执行者重建审计不是另一次独立 review。

Docker 由使用者延期，本次没有 Docker artifacts、commands 或 verdict；Phase 8 release/tag/freeze
artifacts 仍不在范围。真实 provider 联调、使用者运行验收、生产部署及跨平台结论均未完成，
不能从实施授权、历史 gate 或本文档刷新推定获得批准。
