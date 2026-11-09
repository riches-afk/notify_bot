# Changelog

## Unreleased

本节汇总已实现的消息转发能力与兼容性边界，不代表已发布版本、tag 或发布批准。
Phase 8 已建立架构追踪矩阵和运行手册，主执行者 source/wheel/manual/full-load QA **PASS**，
整体 review 仍为 **IN PROGRESS**。ONE serial independent gate 与最终 README-bearing 工件仍为 PENDING。
本阶段新增两项已批准的 test-only coverage，不引入生产行为变更；生产源码、运行配置、
依赖、lock、版本、migration 与 wire/canonical hashes 保持不变。
当前结果由本阶段 execution ledger 归属，不继承历史 ADR 的 PASS 或独立批准。

### Added

- SQLite Durable Inbox with atomic event-batch/checkpoint commits, source-scoped
  external-ID deduplication and recovery from persisted work rather than memory signals.
  Canonical-hash-validated historical routing snapshots are immutable and remain
  bound to ingested events. See the [storage contract](docs/decisions/phase-2-durable-inbox.md).
- Pure routing with six processors: `keyword_filter`, `json_field_filter`,
  `text_replace`, `json_to_text`, `text_prefix` and `json_compact`.
  Whole-event fan-out and the `routed` transition commit atomically; historical
  rules never fall back to current rules. See the [routing contract](docs/decisions/phase-3-routing.md).
- Independent per-target claims, lease/token CAS, retry budgets and lifetime attempt
  history, plus separate routing/delivery DLQ records. `dlq list`, `dlq show` and
  `dlq requeue` support safe inspection and historical-binding checks; requeue itself
  sends nothing and doesn't resend succeeded siblings.
  See the [delivery contract](docs/decisions/phase-4-delivery.md).
- TLS-verified HTTPS polling through `application.polling.open_polling`, with
  interval scheduling, one-page fetches, atomic cursor persistence and backlog gating.
  See the [polling contract](docs/decisions/phase-5-polling.md).
- TLS-verified WSS and mixed HTTP/WS acquisition through
  `application.streaming.open_streaming`, sharing one storage set, Router and Dispatcher.
  Streaming commits each admitted batch before advancing; its supervisor owns reconnects.
  See the [streaming contract](docs/decisions/phase-6-websocket.md).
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
  See the [Runtime and operations contract](docs/decisions/phase-7-runtime.md).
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
- [架构审查矩阵](docs/architecture-review.md) 追踪设计故障、不变量、证据缺口和剩余 gates；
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

本节只汇总主执行者已完成的当前 runs，准确命令、退出码、logs 和六个实际 commit identities
见 repository-root-relative `../../tmp/opencode/phase8-execution-20261109.md` 及
[架构审查证据](docs/architecture-review.md#primary-qa-evidence)。本次文档更新没有重跑 QA。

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
  manual runs or the pending independent gate. No proven production defect was found.
- Audited candidate wheel SHA-256
  `061f413f6f71d6ecdd5af11fcb1d787365240f13f11987bc79905bfbe2b30d76`
  has package/metadata/RECORD/entrypoint and captured README parity PASS. Its API/manual/load
  results do not approve or identify the future final README-bearing artifact.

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
- Phase 8 主执行者 QA 与 `I05/F19` public-boundary inventory 均已核验；`run` 的错误脱敏边界保留。
  ONE serial independent gate、后续 verdict-doc refresh、最终 README-bearing wheel 重建审计及
  final doc/tree/wheel/README parity/实际 commit 身份绑定仍为 PENDING。
  当前 candidate-wheel PASS 不能替代最终工件审计，整体阶段尚未完成或获独立批准。
