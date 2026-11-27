# Operating Runbook / 运行手册

本手册面向已有授权配置的操作人员，说明当前单进程 `asyncio` + SQLite 的操作边界。
Phase 8 主执行者 source/wheel/manual/full-load QA **PASS**；reviewed candidate `c9205c4`
的一次串行独立 gate 为 **APPROVE / HIGH，无 blockers**。精确字节与执行归属见
[独立审查记录](architecture-review.md#independent-gate-status)，不从历史批准推定本阶段结果。
批准只属于该 candidate，不覆盖本次新文档或新 wheel，也不是正式 v1 发布、freeze/tag 或生产批准。
当前契约参照 [README](../README.md#current-commands) 与
[Phase 7 ADR](decisions/phase-7-runtime.md)。旧阶段的空 `run` 只是历史行为。
命令可逐项核对 [CLI arguments](../src/relay_engine/cli_arguments.py) 与
[operations facade](../src/relay_engine/application/operations.py)，不从设计示意推断 flags。
本文不提供 Docker、metrics HTTP server、真实 provider 联调或部署承诺。

新增 Polymarket 可配置间隔的榜单观察与强制 Matrix E2EE 的当前契约见
[专用运行手册](matrix-e2ee-runbook.md)及[设计决策](decisions/polymarket-matrix-e2ee.md)。
上述 Phase 8 记录不覆盖此功能；组件、合成 loopback 与工件验证须绑定本次实际执行记录，
真实 provider、UI 互通与人工设备授权另行验收。
旧 Apprise、Telegram、飞书配置不因此变为 E2EE。

`notify_bot_ctrl` 的当前入口、全部命令和私有状态见[控制台指南](notify-bot-ctrl.md)。
它复用本文的 engine/storage/Matrix 合同，新增控制平面不改变单进程数据面。
本页历史 Phase 8 PASS 不覆盖控制台；最终集成 QA 结果须单独绑定实际源码和执行记录。

## 1. 执行环境与占位符

Python `>=3.12` is required. Recorded verification is limited to Python `3.14.7/Linux`;
it does not establish Python 3.12 or other-platform compatibility.
Use dependencies and tools already provisioned manually by the user. No installation,
clone or dependency-resolution procedure is part of this runbook.

源码方式从 repository root 执行；已由使用者配置的 installed `relayctl` 提供同一入口：

```bash
PYTHONPATH=src python3 -m relay_engine --help
relayctl --help
```

Use one execution form consistently. Replace `PYTHONPATH=src python3 -m relay_engine`
with `relayctl` only when using the intended provisioned installation, not another checkout.
`PATH` is an operator-selected YAML configuration file, `DEST` a new backup filename,
and `DEAD_LETTER_ID` an ID returned by DLQ inspection. Replace these literal tokens;
do not assign a configuration filename to the shell's `PATH` environment variable.
Quote substituted filenames when needed. All examples are command forms, not prepared files.
Relative `storage.sqlite_path` values resolve against the **working directory**, not
the YAML directory. Record that directory and use it consistently across all commands.

## 2. 启动前检查

先明确要读取和写入哪个数据库，避免一次拼写错误创建新库，或把测试配置带入运行环境。

- [ ] Confirm the interpreter, selected source/installation, config path and working directory.
- [ ] Review `storage.sqlite_path`, enabled Sources/Clients, routes and intended destinations.
- [ ] Use a trusted local persistent filesystem with SQLite WAL locks and Online Backup support.
- [ ] Keep the DB, backups and configs private; SQLite and backups legitimately contain messages.
- [ ] Provide required environment names through the process environment, without printing values.
- [ ] Preserve stable Source/Client/route/target IDs, plugin compatibility and secret-reference meaning.
- [ ] Arrange an authorized stop/recovery window and identify all writers, including old API callers.

Source secret references use `${ENV:NAME}`; target `destination.url_env` contains an
environment-variable **name**, not a URL. `.env.example` lists example names, not credentials.
`.env` 文件不会自动加载；由进程环境或 secret manager 注入值，不打印秘密。
Matrix target 的 `url_env` 引用的是 room ID，而不是 Apprise URL。
Keep the meaning of each reference stable: credential rotation for the same destination
is different from repointing the same target/reference at a different recipient.
不要把真实 URL、token 或授权值写入 YAML 路由字面量、终端记录或工单。

顶层 `network.proxy.enabled` 默认 `false`，仅显式设为 `true` 才启用全局 SOCKS5，配置与限制见[代理指南](network-proxy.md)。
省略或关闭时保持原有行为；旧配置要继续使用代理，须补上 `enabled: true`。
仅启用时，仍启用的 Apprise 或其他不支持该策略的网络绑定会在打开 SQLite、
创建运行任务之前拒绝启动。代理失败不回退直连，不读取环境代理，也不改变 TLS、retry 或 drain。
`config check` 仅在启用代理时检查其环境名称存在性，不验证代理连通性；实际运行才解析所需代理凭证值。
代理仅影响运行时传输，不进入历史 routing snapshots 或 `route_config_hash`。

```bash
PYTHONPATH=src python3 -m relay_engine config check -c PATH
```

`config check` validates YAML, schemas, references, required environment names and
the canonical routing snapshot. It doesn't resolve secret values, call factories,
write SQLite or access the network. Trusted plugin Entry Points may be imported.
A successful check is not proof that credentials authenticate or destinations are reachable.
以下四个 placeholder 只允许用于示例的只读检查，**绝不能用于 `run`**：

```bash
MARKET_API_AUTH=placeholder STREAM_AUTH=placeholder \
TELEGRAM_APPRISE_URL=placeholder FEISHU_APPRISE_URL=placeholder \
PYTHONPATH=src python3 -m relay_engine config check -c configs/relay.example.yaml
```

Provider example addresses aren't local fixtures. Use a separate operator configuration;
don't edit the example or disable TLS to manufacture a successful startup.

使用 [Polymarket → Matrix 示例](../configs/polymarket-matrix.example.yaml)时，
先按[专用手册](matrix-e2ee-runbook.md#2-环境引用与只读检查)用六个 Matrix placeholder 做只读检查，
再另行准备授权操作配置、专用 device/token、持久 pickle key、provision 与接收设备双指纹 pins。
不使用 placeholder 执行 `run` 或 Matrix 网络操作。`storage.sqlite_path` 与 `crypto_store_path`
都按工作目录解析，inbox 与 crypto 分开存放；crypto 目录只能放其专用状态文件。
factory、preflight 与 DLQ requeue 不打开 crypto；缺失状态在首次发送时拒绝继续，不自动建 keys。
Matrix maintenance 前停止/drain Runtime，锁忙时不覆盖或删除 `owner.lock`。
Polymarket 的 `interval_seconds` 可配置为正整数，示例显式使用 `3600` 秒；省略时仍为通用默认值 `60` 秒。
每次启动后首轮轮询等待完整的配置 interval，不立即 fetch/test-send 或补采；已有 pending deliveries
可以先续跑。checkpoint baseline 代表 durable intake，不是 Matrix 收取确认，也不保证每个 interval 都有通知。
`external_id` 默认且推荐；显式 `content_window` 要求正整数窗口，其同桶抑制、策略切换和其他保留检查见
[配置校验指南](configuration-validation.md)。配置通过不证明符合上游速率限制。

## 3. 所有权、初始化与前台运行

Linux `flock` is cooperative: Runtime and `db migrate` participate; old explicit openers,
DLQ mutations and arbitrary SQLite writers aren't excluded by that lock.
The selected DB parent must be effective-UID-owned and not group/world writable.
Symlink path components and hardlinked DBs are rejected; live path swaps and owner forks
aren't supported. Resolve ownership/path issues before starting, not by weakening checks.
Sibling `.<dbname>.runtime` uses `0700`; `owner.lock` and `snapshot.json` use `0600`.
**Never unlink or replace `owner.lock`**, even when a snapshot looks stale.

只在明确需要创建或迁移时执行下列写操作；先停掉所有 writer：

```bash
PYTHONPATH=src python3 -m relay_engine db migrate -c PATH
PYTHONPATH=src python3 -m relay_engine run -c PATH
```

`db migrate` needs cooperative ownership, refuses an active Runtime owner, and requires
no provider secrets, plugins or SDKs. It may create/migrate the selected DB.
`run -c PATH` preflights before SQLite, may create/migrate it, persists the original
snapshot and runs HTTP/WS acquisition, routing and dispatch in the foreground.
Don't run these two commands concurrently. Naked `run` is a usage error, not a no-op.
Clean stop/drain exits `0`; fatal failure exits `1`; usage errors exit `2`.

### 控制台管理的后台 Runtime

从本 checkout 根目录执行 `PYTHONPATH=src python3 -m relay_engine.cli_ctrl` 打开 TTY prompt，
或在该入口后附加命令执行一次；只有使用者已安装预期版本后才改用 `notify_bot_ctrl`。
固定 invocation cwd 或显式 `--workspace DIR`，相对 DB 路径按这个 workspace 解析。
选定操作配置后，`config check` 保持环境名称校验，`config preflight` 使用所选 ready 凭证
做本地启动检查，两者均不证明 provider 可达。`--environment-only` 显式跳过所选凭证文件。

`run` 附着终端，Ctrl-C 等待 drain；`start` 才是独立 session、stdin DEVNULL、
私有捕获日志的后台启动。普通 quit/EOF 不停后台任务，`exit --stop` 等到物理退出及
launch reservation 释放才退出，pending 时保留提示符。startup 默认观察 30 秒，
stop/reload/wait 默认 60 秒；期限只结束观察，不重置 engine grace 或升级信号。

重新打开同一 workspace 后用 `process status`、`wait`、`recover`、`stop` 管理记录的进程。
旧 YAML/凭证删除或默认选择变化不使旧进程失管；这些管理命令不从当前 YAML 重定向 DB。
控制器只通过精确身份核验的 Linux pidfd 停止自己登记的 launch，外部 Runtime 由原 owner 管理。
`recover` 只核对记录，不 signal/start/replay。engine stopped 或 owner 释放不足以证明进程退出。
不要删除、替换 controller/foreground/launch/engine locks；cooperative engine owner 仍是最终仲裁。

controller-launched `db migrate` 在 managed/attached/未解决任务活跃时拒绝；
Matrix login/resume/provision/trust/untrust 要求 safely idle reservation，不能自动停启旧任务。
`db backup` 继续使用本手册第 7 节的 existing-only cold source 与新目标语义。
Cold DB 读取和离线 Matrix inspect 不消费 run 凭证；Matrix devices 仍是 provider 查询。

## 4. 日常监控与健康判断

```bash
PYTHONPATH=src python3 -m relay_engine status -c PATH
PYTHONPATH=src python3 -m relay_engine health -c PATH
PYTHONPATH=src python3 -m relay_engine queue list -c PATH --limit 50
PYTHONPATH=src python3 -m relay_engine queue list -c PATH --limit 50 --status retry
```

这些 cold reads 以及 `dlq list/show` 不需要 provider secrets、SDK 或 plugin discovery。
They use existing-only `mode=ro` / `query_only` reads, see committed live-WAL data,
and cannot create or migrate a missing/incompatible DB. Inspection creates no runtime sidecar.
`queue list` defaults to `--limit 50`, accepts `1..1000`, and optionally filters
`pending`, `sending` or `retry`. It returns safe routing/delivery metadata, not payloads.

`status` and `health` return JSON with `database`, nullable `runtime` and `healthy`.
`status` exits `0` for a valid DB read even if no healthy Runtime is observed.
`health` exits `0` only for verified `running`, a successful read-only DB probe and
inclusive heartbeat age `0..15s` on `CLOCK_BOOTTIME`; negative ages fail. Otherwise it exits `1`.
验证还绑定 boot/PID/start ticks、PID/time namespaces 和 DB device/inode，PID 存在本身不够。
The event loop publishes every `5s`. A fresh observation isn't instant liveness or
provider health. A quiet WebSocket isn't itself a fault.
managed readiness 另要求精确 registered child/process、DB identity 和一次绑定的 engine run_id，
再通过同一个 fresh cold probe/freshness 合同；单独新鲜 sidecar 或另一个健康进程不够。
Source `last_success_at_ms` starts unknown after restart and advances only on acknowledged
`poll_ok` / `stream_ok`, including valid empty/duplicate batches, not handshakes or checkpoints.
Stale/invalid sidecars don't hide SQL gauges. Compare SQL `as_of_ms` separately from
`database.footprint.sampled_at_ms`; SQL and filesystem samples aren't one atomic measurement.

观察 retained inventory、oldest pending、open DLQ、DB/WAL 大小与可用空间的趋势，不只看一次 health。
Backlog is pending events plus pending/retry/sending deliveries, including future retries.
At the configured soft threshold acquisition pauses; hard pressure is reported;
below soft it resumes while routing/delivery keep draining. This isn't a capacity reservation.
Runtime emits `27` fixed process-observed aggregate counts every `60s` as INFO JSON to the selected sink.
`engine.log_level` may suppress them; restart resets them. SQL gauges aren't all-time totals.
诊断缓冲可丢日志而不丢持久化工作。没有 metrics HTTP port，也不伪造 unavailable latency/totals。

With `engine.log_file` omitted or `null` (the default), Runtime emits engine JSON to stderr.
A configured file is the **only engine JSON output**, including reports, runtime phases,
metrics and diagnostic records, filtered at `engine.log_level`. An explicitly supplied logger
stream retains its behavior only without a file; with a file it is ignored, with no write,
flush or close. Relative paths use the process working directory, not the YAML directory.
Prepare an existing parent directory; Runtime does not create log directories.
Files use UTF-8 JSONL in append mode, without truncation; new files have mode `0600`.
Existing file permissions are retained. Blank/NUL paths, symlink/hardlink/nonregular endpoints,
and the selected DB, WAL/SHM/journal or runtime owner directory are rejected.

The file opens only during Runtime startup, after ownership acquisition and before pipeline
admission. An open failure exits `1` with `invalid runtime configuration`, without exposing
the path or OS error. Startup/CLI errors before logger establishment may still use stderr.
`config check` validates the path's syntax only, not writability;
it and cold `status`, `health`, `queue` and DLQ reads never open or create the log file.
Explicit acquisition/storage openers do not acquire a log sink. File open/write/flush/close
run off the event loop and physically drain through repeated cancellation before owner release.
Runtime counts known write/flush/close failures best-effort without recursively logging them;
a configured file's later failure never causes fallback to stderr or an injected stream.
Only engine-opened files are closed; stderr and injected streams remain caller-owned.
There is no built-in rotation or size cap: monitor disk usage, stop/drain before replacing
the log, and restart to reopen it. Live path swaps are unsupported; external/root/SDK logger
state and existing guards are unchanged.

Ordinary `repository` reports for `operation=recover_expired_claims` use DEBUG when `affected=0`,
hidden at INFO; positive affected counts remain WARNING. Recovery scheduling and metric accounting
are unchanged. These reports keep the regular observation buffer and batch-publication timestamp,
without diagnostic `run_id` or `timestamp_ms` fields.

At DEBUG, allowlisted diagnostic phase observations add detail, not raw request/response dumps.
Diagnostic records retain observation time and `run_id`, use a separate 1024-record buffer and
report `diagnostic_records_dropped_total`; each encoded diagnostic record is at most 4096 bytes,
including its newline. These diagnostic-specific fields and bounds don't apply to every DEBUG log.
See the [logging guide](logging.md) for configuration, stage/ACK semantics,
timing, privacy limits and the troubleshooting workflow.

控制台 `logs --lines N [--follow]` 只查看当前记录 launch 的捕获输出，默认 100 行、
范围 `1..1000`，固定 launch/inode 并转义终端控制字符。follow 是前台操作，
Ctrl-C 不停后台 Runtime，也不随 reload 自动切换。若设置 `engine.log_file`，
engine JSON 仍只写该文件，捕获输出不是其副本；两者均无自动轮转或大小上限。

## 5. 排错顺序与隐私

先记录时间、退出码、安全 error category 与 event/delivery/target IDs，再决定是否停机。
Keep tokens, authorization values, complete URLs and message payloads out of logs and tickets.
All plugins and Entry Points are fully trusted code. Owned-output whitelists and SDK guards
aren't a sandbox or a guarantee that arbitrary plugin logs/tracebacks are secret-free.

| 现象 | Safe next action |
| --- | --- |
| Exit `2` | Check the command's `--help`, required `-c PATH`, spelling and limit `1..1000`. |
| Config/preflight failure | Check environment-name presence, schemas and stable bindings privately; never print secrets. |
| Missing DB or schema error on cold read | Verify cwd/path and selected artifact; don't use migrate merely to silence inspection failure. |
| Ownership failure | Identify the actual owner and UID/permissions/path issue; never remove the lock or start a second writer. |
| `status` succeeds, `health` fails | Inspect phase, freshness/provenance and process state; keep reading DB gauges. Don't edit the sidecar. |
| `busy`, `full` or `io` storage category | Stop competing writers or address space/filesystem faults; preserve DB/WAL and avoid destructive SQL. |
| Growing retries/DLQ | Inspect safe DLQ history and relevant credential/destination compatibility before retrying. |
| Source errors or `gap_risk` | Check authorized connectivity/TLS and upstream protocol; keep TLS verification enabled. |

Apprise `NotifyBase.notify` returns Boolean: remote `False` is normally `unknown`,
not evidence of HTTP `429`, permission `4xx`, Retry-After or a remote message ID.
Generic Clients can report trusted rate-limit/permanent categories; don't infer those from SDK Boolean.
Generic `ws_json` has no replay/checkpoint. Reconnects continue with final jittered delay
bounded by `options.reconnect_max_seconds`, a positive integer with default `60` and no
artificial 60-second ceiling; the backoff algorithm is unchanged. Source-level
`interval_seconds` and `timeout_seconds` aren't streaming controls; use WS options
`connect_timeout_seconds`, `heartbeat_seconds` and `reconnect_max_seconds` instead.
`gap_risk` means possible loss, not measured loss or guaranteed recovery.

## 6. DLQ 检查与受控重投

```bash
PYTHONPATH=src python3 -m relay_engine dlq list -c PATH --limit 50
PYTHONPATH=src python3 -m relay_engine dlq show -c PATH DEAD_LETTER_ID
PYTHONPATH=src python3 -m relay_engine dlq requeue -c PATH DEAD_LETTER_ID
```

先 `list/show` 确认 routing 或 delivery origin，修正相关 credential 或兼容性问题后再重投。
`show` includes the latest `100` attempts, total/omitted counts and truncation flag;
it excludes content, destinations, URLs, tokens, remote IDs and raw persisted error text.
`list` has default limit `50`, range `1..1000`.
Requeue validates historical hash/graph and relevant current bindings/secrets without sending.
It retains origin IDs and lifetime history, resets the retry cycle, and doesn't resend a
succeeded sibling. An already requeued DLQ ID remains a permanent no-op; later death gets a new ID.
`requeued` / `already_requeued` exit `0`; not-found/conflict/known errors exit `1`; usage exits `2`.
已有 Runtime 可以立即捡起重投工作；若需要人工批准后才发送，应先停 Runtime 和其他 workers。
No current-rule fallback repairs incompatible history. Finalized delivery requires its
Client; routing requeue also needs compatible historical Processors. Drain or obtain approval
for an explicit migration rather than changing stored snapshots or stable target meaning.

## 7. 安全 Online Backup

**本节 `db backup` 仅备份 inbox，不包含 Matrix crypto store。** crypto state 与 pickle key
须单独保护；旧 crypto 副本不能用于同一 device 的自动恢复续跑，避免 Olm ratchet rollback/key reuse。
adapter 不能检测结构合法的旧状态回滚，详细边界见 [Matrix 恢复手册](matrix-e2ee-runbook.md#6-备份与恢复的硬边界)。

备份包含消息内容，应保存在私有目录并限制访问。正常命令成功只是备份完成，不是恢复验收。
The source must already exist and have a compatible schema. Backup neither creates nor
migrates it and may run while Runtime owns it; the source is opened read-only.
Choose a **new** `DEST` in an **existing** trusted local parent with sufficient space,
private access and support for hardlinks/WAL locks. No existing destination or source alias
is accepted, including symlink/hardlink aliases. The command reserves a private `0600` file.

```bash
PYTHONPATH=src python3 -m relay_engine db backup -c PATH --output DEST
```

Record the selected source/config/cwd, destination, time, exit code and completion result
in a private operations record. Normal CLI success is exit `0` with `{"result": "completed"}`.
Failure/cancellation normally leaves a private empty reservation; filesystem failure may
prevent invalidation. **Never accept a failed artifact because a file exists or has bytes.**
For a retry, select another new destination; inspect failed reservations under site policy.
不要覆盖 live source、WAL、`owner.lock` 或旧备份，也不要单独复制 live `.db`。
A live backup and a separate `status` sample can differ as work continues. Validate the
selected backup's own pending inventory, historical snapshots/bindings and checkpoints.
Integrity/file-existence checks alone don't prove that pending work can resume.

## 8. 恢复检查清单

没有 `restore` CLI。恢复通过新 operator config 的 `storage.sqlite_path` 选择数据库，
不替换正在使用的 pathname。先在隔离、仅 loopback 的演练中验证流程，再执行获准的恢复。

**Matrix 配置还必须保留当前 crypto state 与 pickle key，不随 inbox 备份回滚。**
下列旧 DB 回退步骤只适用于 inbox，不授权回滚 crypto。
若 crypto state 丢失、损坏或已回滚，须人工取得新专用 device、新 state 并重新核验信任，
不能清空目录后用同一 token 重建。没有 Matrix backup、rekey 或 import CLI。
旧 crypto 副本只保留作取证/历史，不能启动 stale clone 或替换 live state/`owner.lock`。

1. 停止全部写入者。 Stop Runtime and wait for physical drain/process exit; stop old explicit
   openers, DLQ mutations and arbitrary writers too. Cooperative ownership alone isn't sufficient.
2. 保留回滚资料。 Leave the old DB and any WAL companions untouched in their private parent;
   preserve its config, cwd and compatible code/plugins. If readable, take a separate Online Backup.
3. 选择已验证备份。 Require recorded normal backup success and private access; retain a protected
   master. To make a working copy, point an operator config at that backup and use `db backup`
   with a new `DEST`. Don't copy a live database or overwrite the old source.
4. 建立新配置。 Set a new config's `storage.sqlite_path` to the selected working DB; preserve stable
   Source/Client/route/target IDs, compatible plugins and destination/secret-reference meanings.
   Don't copy runtime sidecars or `owner.lock` inodes; the new Runtime establishes its own state.
5. 核对恢复内容。 Use cold `status`, `queue list` and `dlq list/show` with the new config; compare
   original pending event/delivery IDs, checkpoints, snapshot hashes and historical bindings
   through controlled read-only inspection or the recovery harness. Don't insert replacement events.
6. 实际续跑。 After authorized config/preflight checks, run with the new config, observe fresh health,
   and verify the **original** pending IDs actually progress with compatible historical bindings.
   Don't count new input, file existence, receipt arrival alone or an empty new DB as restore success.
7. 决定回滚。 If validation fails, stop/drain every writer of the restored DB before selecting the
   preserved original. Reconcile any sends after the backup point; rollback can't undo remote sends.

启动恢复库可能立即发送。不要同时运行旧库和恢复库；它们共享 domain IDs 但有独立锁和文件身份，
无法彼此阻止重复发送。保留失败现场和私有记录，待核验后再处理旧工件。

## 9. 停机、崩溃与租约恢复

Use Ctrl-C in the foreground terminal or send `SIGTERM` to the verified owned process.
Stop fresh admission and wait for drain/exit. Repeated signals share the first grace budget;
they don't reset it. The default `engine.shutdown_grace_seconds` is `30`.
Grace expiry requests cancellation, not hard thread termination. Native SDK/DB/log physical
tails may outlast it; ownership remains held until all physical drain completes.
controller-managed Runtime 使用 `stop` 请求 shutdown；观察超时后请求仍有效，
继续 wait 或显式 stop，直到 OS 进程退出及 reservation 释放，包括解释器 finalization。
不要用 numeric PID、fresh heartbeat 或进程名称绕过控制器的 verified pidfd 合同。
不要因为超过 30 秒就删除锁、替换 DB 或把 unfinished send 标成 succeeded。
After clean exit expect cold health `1`; DB gauges and remaining durable work remain inspectable.

After a crash, first confirm the old process and all writers are gone and storage is sound.
Restart against the same selected DB/config with compatible historical bindings.
The default `workers.delivery_lease_seconds` is `120`; only expired claims are recoverable.
Wait for real persisted lease expiry and periodic scans; **don't edit lease timestamps**.
`sending`/timeout recovery may produce `unknown` and retry. The remote side may already have
received the message, so duplicates are possible. This isn't exactly-once or strict-order delivery.
Cancellation after queued `COMMIT` may mean success; recover from durable state/checkpoints,
not an assumption of rollback. Non-replay WebSocket gaps can't be filled by a restart alone.

## 10. 升级与配置变更

无 hot reload。按维护窗口变更，先保留可回滚资料；依赖和插件仍由使用者手动准备。
Matrix crypto state 不适用普通数据回滚：即使回退代码或 inbox，也不能恢复旧 crypto snapshot；
先确认候选依赖与现有 state schema 兼容，不能为启动旧版本而重置 keys 或数据。

1. 检查候选兼容性。 Review the candidate's schema, plugin APIs and historical snapshot support;
   preserve required dependencies, stable IDs and destination-reference meaning.
2. 准备回滚。 Take a private Online Backup, record pending IDs/config/cwd/code identity, and
   rehearse actual pending-work restore on a separate DB. Don't assume downgrade compatibility.
3. 停旧进程再切换。 Stop/drain all writers; select the intended provisioned code and run
   `config check -c PATH`. Run `db migrate -c PATH` only when explicitly intended, under ownership.
4. 重启核验。 Start `run -c PATH`, check health/queue/DLQ and original pending IDs, and keep the
   old artifacts private until the rollback decision. Stop all new writers before any rollback.

Newly ingested events bind the active routing snapshot hash; old work keeps its historical
`route_config_hash`. A changed canonical routing projection gives new input a new hash,
not rewritten old work. Secret-value rotation alone doesn't change that hash.
Snapshots don't pin plugin distribution versions or isolate code. Missing/incompatible old
plugins or changed Client/target/reference meaning require drain or a separately approved migration.

控制台 `reload` 是 preflight、完整 stop/drain/physical exit、fresh child，不是 hot reload。
默认候选沿用 active launch 的配置引用与凭证策略；新选 credentials 不会自动生效，
必须在该条 reload 显式覆盖。候选完整文件 digest 在 stop 前和 replacement 前再次核验；
要求同 DB，默认 60 秒预算覆盖全过程。停止后文件变化、超时或替换失败可以留下 stopped，
没有 rollback/自动 replay/force kill。recover/wait 不自动执行中断的后半段。

## 11. Retention 与空间管理

`storage.retention_days` defaults to `30`; Runtime runs retention hourly, at most `10`
chunks of `100` parent event families. Active children, open routing/child-delivery DLQ,
recent/missing completion times and unfinished attempt histories protect the whole family.
Eligible events/deliveries/attempts are pruned atomically; **all** DLQ markers, snapshots and
checkpoints remain. Old requeued DLQ IDs stay no-ops even after family pruning.
Pruning ends deleted IDs' dedup protection. Content-window dedup is weak across time buckets.
清理不承诺硬 SQL-row、wall-time 或 disk-size 上限，也不自动回收所有文件空间。
There is no manual retention command or automatic `VACUUM`; don't invent cleanup SQL.
Monitor free space and DB/WAL growth, keep private backups, and plan capacity before storage fills.

## 12. 可重复演练与证据边界

演练入口见 [manual fixtures](../tests/manual/README.md) 和
[Phase 7 verification instructions](decisions/phase-7-runtime.md#verification-instructions)。
Only in a controlled checkout with already provisioned dependencies and OpenSSL:

```bash
PYTHONPATH=.:src python3 -m tests.manual.phase7_controls --relay-path src --scenario all
python3 -m pytest tests/architecture tests/infrastructure/test_operations_backup.py tests/infrastructure/test_inbox_snapshots.py
```

`--scenario` also accepts `dlq`, `recovery` or `shutdown`. These test-only controls own
temporary DBs, TLS loopback listeners and fake credentials. Recovery intentionally kills its
owned child and injects a persisted lease clock; **never transfer that SQL/clock manipulation
to operator recovery**. Controls check failed-target-only requeue/privacy, live backup plus
original-ID recovery, and shared-grace physical drain with ownership held.
这些 controls 不是 provider 流量或完整负载验收；本阶段 source/candidate-wheel 完整负载与实际
独立 gate 的结果见当前审查记录，不能把演练入口本身当作执行证据。本次刷新不产生新行为 QA 或新独立 verdict。
最终交付遵守 [G04/G07 交付契约](architecture-review.md#gate-status-and-delivery-contract)：协调者在
verdict-doc commit 后重建、审计最终 README-bearing wheel，并执行 API/CLI/PTY/runtime/origin checks
与 fresh full 10000/20000 load。实际 committed docs/tree/wheel、exact UTF-8 README parity、结果、
执行者和实际 commit identities 须绑定 repository-root-relative
`../../tmp/opencode/phase8-execution-20261109.md`；candidate PASS 不代替最终工件结果，不预填 final PASS/hash。
协调者最终审计不是新独立批准。此手册不提供 Docker、完整安全审计、真实 provider、生产、跨平台或 24-hour 保证。
旧外部证据未在本阶段恢复核验，不能从历史 ADR 的 PASS 推定当前恢复演练或新工件通过。

控制台本地 detached/session/PTY 证据不验证目标 SSH 的 logout/cgroup 策略；
`KillUserProcesses` 等主机策略可结束独立 session，须在授权目标主机实测，当前未验证。
raw PTY 行为记录不等于像素验收；缺少 `puppeteer-core`/browser，未取得截图。
Python 3.12、其他平台和真实 provider 不因文档或 Python 3.14/Linux 本地证据得到验收。
控制台最终 repository gates 与独立 review 归属另记，不从本页历史 test 数量推定通过。
