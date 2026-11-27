# Phase 8 Architecture Review

**Status: Reviewed Candidate APPROVED. 主执行者 Phase 8 QA PASS；独立 APPROVE / HIGH，无 blockers。**
最终交付 identities/results 由外部 ledger 绑定。本文记录 candidate verdict，不是正式 v1 发布、
version freeze 或生产批准，也不把 candidate 批准扩展到本次新文档或最终 README-bearing wheel。
阶段起点及实际 commit identities 由协调者记录于 repository-root-relative
`../../tmp/opencode/phase8-execution-20261109.md`；本次文档更新只读该 ledger、测试及引用，未重跑 QA。
实施按 [Incremental Commit Workflow](../AGENTS.md#incremental-commit-workflow) 分片，
七个既有切片均已由协调者实际提交，未等到 full QA 或最终工件审计后才开始提交。

## Scope And Evidence Status

依据 [原始设计](../python_message_relay_engine_design.md) §10、§10.1、§12.2 建立逐项追踪。
该设计是使用者提供的 untracked 外部上下文，保留原件，不属于 tracked source export。
编号按原文顺序固定：`F01..F19`、`I01..I08`、`D01..D14`，不是原设计已有编号。
现行接口与限定以 `AGENTS.md` 和 [Phase 7 ADR](decisions/phase-7-runtime.md) 为准，
不把设计中的示意 API、早期空 CLI 或推荐指标当成当前契约。
All test paths and commands below are relative to the repository root.
`path.py::Class::test_method` identifies a test; execution scope and attribution are recorded below.

| Code | Status | 本文中的含义 |
| --- | --- | --- |
| I | inspected-existing-test | 已读现有测试及相关断言，只证明引用和测试意图存在 |
| V | primary verified | 主执行者已实际执行所引断言或人工核验；只关闭该行明示的范围，不是独立批准 |
| P | pending execution | 当前候选版尚待实际运行、人工检查或补足证据，不是通过 |
| L | accepted limitation | 按现行契约保留的语义限制，不是完整设计字面保证 |
| D | deferred | 使用者明确排除或延期，不算本阶段待安装工具问题 |
| H | missing historical external evidence | ADR 留有历史记录，原始外部工件未在本阶段重新核验 |
| C | delivery contract | 永久交付要求；具体 final identities/results 由外部 ledger 归属，不预先判定新工件通过 |

`V/L` 是按限定核验，不是设计字面全保证；`V/P` 表示已有通过证据但仍有明确未闭合项。
G06 单列记录实际独立 verdict；其余 primary V 不因此变成 reviewer 重跑。
通过测试不自动关闭更宽的 inventory；`I05` 与 `F19` 另有下述主执行者 public-boundary witnesses。
阶段开始时 `../../tmp/opencode` 为空，旧 logs、wheel、receipts、ledger 与 verdict 原件不可用。
Phase 7 ADR 的 `1377` tests、source/wheel `10000/20000`、独立 `APPROVE / HIGH`
均为 **H：仓库记录的历史**，不是本阶段新跑结果，也不是已重新检查的原始证据。
不补造旧日志，不把新执行归为历史执行者，不从旧批准推定新 tree 或 wheel 已通过。
环境边界为已有 **Python 3.14.7/Linux**；`requires-python >=3.12` 是要求，
不是 Python 3.12、其他解释器或跨平台验证。

## Controller Contracts And Verification Scope

`notify_bot_ctrl` 的操作合同见[控制台指南](notify-bot-ctrl.md)。以下为控制平面 source/fixture
追踪，不继承本文历史 Phase 8 的 PASS、test 数量、wheel 身份或独立批准，
也不预判最终 T8 集成 gate/review 结果。它保持单进程 asyncio 数据面、原 inbox schema、
snapshot/checkpoint、at-least-once 和 Matrix SAS/TOFU durable contracts。

| 合同 | 当前 source 与 evidence definition |
| --- | --- |
| 入口、共享目录与旧命令复用 | [cli_ctrl](../src/relay_engine/cli_ctrl.py)、[command catalog](../src/relay_engine/domain/ctrl_commands.py)、[forwarding](../src/relay_engine/application/ctrl_forwarding.py)；CLI 负责 composition，application 不回调 root CLI，toolkit 仅 infrastructure。 |
| 实际 REPL 与前台交接 | [console](../src/relay_engine/application/ctrl_console.py)、[actions](../src/relay_engine/application/ctrl_console_actions.py)、[entrypoint](../src/relay_engine/application/ctrl_entrypoint.py)；一个同步会话保留 dispatcher/process adapter，prompt 返回后才执行前台命令，外层没有活动 asyncio loop。默认退出保留 detached child，pending `exit --stop` 留在提示符。 |
| 私有记录与稳定锁 | [record publication](../src/relay_engine/infrastructure/ctrl_records.py)、[files](../src/relay_engine/infrastructure/ctrl_files.py)、[foreground reservation](../src/relay_engine/infrastructure/ctrl_foreground.py)；version-1 bounded metadata、0700/0600、atomic fsync、身份/ownership 校验，损坏记录拒绝 mutation。 |
| 精确进程与启动登记 | [spawn](../src/relay_engine/infrastructure/ctrl_spawn.py)、[pidfd](../src/relay_engine/infrastructure/ctrl_process.py)、[child registration](../src/relay_engine/application/ctrl_child.py)；inherited reservation 到物理退出，不使用 numeric signaling，不 adopt external Runtime。 |
| readiness 与 cold DB 读取 | [readiness](../src/relay_engine/application/ctrl_readiness.py)、[database-bound status](../src/relay_engine/application/operations.py)；精确 child/process/run_id/DB 加 successful fresh cold probe，sidecar 新鲜度不证明 provider 健康。 |
| stop/reload/recover | [stop](../src/relay_engine/application/ctrl_stop.py)、[reload](../src/relay_engine/application/ctrl_reload.py)、[recovery](../src/relay_engine/application/ctrl_recovery.py)；recorded binding、完整文件 digest、同 DB、旧 child 退出/reservation 释放后 fresh start、一个观察预算，无 replay/rollback/force kill。 |
| 凭证与 Matrix | [local preparation](../src/relay_engine/application/ctrl_preparation.py)、[onboarding forwarding](../src/relay_engine/application/ctrl_forwarding.py)、[credential tests](../tests/application/test_ctrl_credentials.py)、[onboarding PTY tests](../tests/application/test_ctrl_onboarding.py)；reference-only settings、局部环境、explicit output/resume，保留原信任与 cold-read 边界。 |
| 编辑、历史与日志 | [terminal](../src/relay_engine/infrastructure/ctrl_terminal.py)、[history policy](../src/relay_engine/domain/ctrl_history_policy.py)、[logs](../src/relay_engine/infrastructure/ctrl_logs.py)、[real PTY definitions](../tests/infrastructure/test_ctrl_terminal.py)；safe whole-line history 最多 200、日志固定 launch/inode、控制文字转义。 |

上述链接定义可审查路径，不表示本次文档执行了测试。真实 local-child、finalizer、
PTY/onboarding fixtures 与清理通道见 [manual 说明](../tests/manual/README.md)。
cooperative engine owner 仍最终仲裁 DB 归属，控制器锁不隔离任意 writer。
attached run 的 terminal/drain 与 detached start 的 session/DEVNULL/output 合同分开保持；
控制台不是 supervisor，不增加 hot reload、autorestart、systemd 或 multiworker engine。

实际运行环境证据限 Python 3.14/Linux，最低 `>=3.12` 未改；Python 3.12/跨平台未验。
user-provisioned `prompt_toolkit==3.0.52`/`wcwidth==0.8.1` 与现有 pip lock 的 64 项旧
package/artifact 记录保留，lock 范围仍是 3.14/Linux，不代表旧 Matrix fixed build 被替代。
目标 SSH/logind `KillUserProcesses`/cgroup logout 存活未验证，不能由本地 session/PTY 推断。
缺少 `puppeteer-core`/browser，只有 raw PTY 行为证据，没有像素截图验收。
真实 provider、目标主机及最终集成 gate 的结果必须按实际执行另行归属。

## Primary QA Evidence

以下结果均来自当前 ledger 的主执行者实际 runs，不继承 Phase 7 verdict。
两个 delegated read-only contributions 分别检查全部五个 core layers 及 input/privacy 路径、
recovery/snapshot/retention/drain 路径，均未证明生产缺陷；指出的两个覆盖缺口由 E43/E44 补齐。
这些 contributions、worker development runs 均不是独立 gate，也不冒充主执行者 manual runs。
主执行者重读全部 changed Python files，亲自检查退出码、摘要与负控失败位置。

| Primary scope | Actual result / evidence boundary |
| --- | --- |
| Full source gates, after both test commits | Pytest `1378 passed in 347.13s`; unittest `1378 OK in 339.872s`; architecture `30 passed / 598 subtests in 0.65s`; Ruff clean; strict Mypy `426` files clean; `pip check` clean. Both changed repository Python files have clean LSP and remain below 250 pure lines. |
| Original explicit P0 selection | E01..E42: `76 passed / 161 subtests in 78.97s`. E43 and expanded E44 have separate focused runs below and are included in the later full source suites; the original selection count is not relabeled. |
| Candidate wheel API | `141 tests OK in 15.626s`, with `133` audited main-runner relay origins. This does not establish arbitrary subprocess origins; E43 separately audits its actual CLI child. |
| Source and candidate-wheel real CLI controls | All three scenarios PASS: failed-target-only DLQ requeue/privacy/no sibling resend; intentional SIGKILL, persisted-lease clock injection and live Online Backup/original-ID restore; repeated signals sharing one grace with owner/resources held through physical drain. |
| Source and candidate-wheel PTY / blocked-loop | Both real daemons have all three descriptors on TTYs, two events/four durable successes, health `0`, TERM `0`, cold health `1`, witness `QA_RELAY_PTY_EXIT=0`. Blocking the loop for over `16s` leaves the sidecar unchanged and makes health `1` while status/SQL gauges and live provenance remain valid; release + TERM exits `0`. Each block produces one recognized scheduler warning, not blanket zero diagnostics. |
| Protected inputs | Coordinator comparison against baseline `9cdfe74` confirms `src`, `configs`, `pyproject.toml`, `pylock.toml` and `docs/commit_msg.md` unchanged. Version `0.1.0`, seven dependency ranges, migration `0001`, wire/canonical hashes and provider example remain unchanged. |

### Public Boundary Inventory

主执行者另以外部 `boundary_witness.py` 在 source 和 candidate wheel 各执行 `11` 个有效模型
往返检查，覆盖 text、JSON null/nested values、SourceEvent、InboundMessage 与两类 null-checkpoint
SourceBatch，检查 message schema version 和 selected import root（各 `18` 个 relay modules）。
唯一名称的 API-version `2` descriptor 在空 Registry 中被拒绝；同名 version `1` 随后可注册，
排除 duplicate-name 假阳性。真实 `config check` 与 `run` 均在 DB/sidecar 创建前退出 `1`。
`config check` 提供 `plugin.processors.phase8_api_mismatch` 路径；`run` 按既有隐私契约保留
通用脱敏错误，不能宣称启动命令本身回显该插件名。初始外部见证误将两种诊断形态等同，
失败与诊断记录已保留；按实际 CLI 契约修正见证后两种来源均 PASS，未修改生产输出。
实际证据为 repository-root-relative `../../tmp/opencode/phase8-source-boundary-witness-corrected.log`
与 `../../tmp/opencode/phase8-wheel-boundary-witness-corrected.log`；不是新增仓库测试计数或独立 gate。

### Verified Test-Only Additions

- E43: one old unrouted event is committed through a public inbox session that closes before
  current Processor options and route targets change. A fresh real CLI, without a notify,
  preserves the original ID/payload/hash and old rendering/two-target fan-out; new HTTPS/WSS
  inputs use the new hash/rendering/second target. Four delivery IDs, success histories,
  exact receipts, both snapshots, checkpoints, zero backlog/DLQ and clean exit are checked.
  主执行者 source run `1 passed in 8.88s` with `-W error`; candidate-wheel run
  `1 test OK in 8.404s`, `48` main-runner origins plus actual child creation/final origins checked.
  隔离副本故意误用 current routes 后实际 RED，失败在 old rendering/fan-out；恢复后
  GREEN `1 passed in 8.78s`。不是 import/setup failure，也不是精确 commit-before-wake crash hook。
- E44: expanded existing `dlq show/requeue` coverage checks five unknown IDs, including
  SQL-shaped values. Every invocation requires exit `1`, exact `not_found` JSON, empty
  stderr, no ID echo and unchanged complete logical DB/schema dump. 主执行者 full module
  `13 passed / 17 subtests in 24.11s`; isolated unsafe-interpolation control is actual RED:
  four hostile show subtests fail behavior assertions while the plain ID passes.
  正常实现为 GREEN，root production SQL 从未修改。Fixture hardcodes checkout `src`，
  E44 仅为 source 证据，不是 wheel case 或完整安全审计。

### Declared Load And Candidate Binding

主执行者 source 与已审计 candidate wheel 各完成 `10,000` unique inputs、`20,000`
successful deliveries、durable success attempts 和实际 SDK sends；两次实际退出码均为 `0`。
First `2000/4000` 与 final `10000/20000` 均 durable-drained、backlog/DLQ `0`，
event/delivery/receipt digests 完全一致。两者均满足 `<=1024 B/input`、`<=1800s`、
`<=512 MiB` peak RSS、`<=32 MiB` drained-tail growth。

| Origin | Elapsed | Peak RSS | Drained-tail growth |
| --- | --- | --- | --- |
| Source | `612.5148307229997s` | `103309312 B` | `6242304 B` |
| Candidate wheel | `613.5620025029993s` | `102711296 B` | `4231168 B` |

两者 daemon creation/final origins 均为 `136/147`，final module-byte digest 一致。
各 `50000` WSS wire frames 是 fixture stable-ID replay，不是 unique inputs、generic resume、
no-loss、24-hour soak、真实 provider 吞吐或通用内存上限证明。
实际 logs 为 repository-root-relative `../../tmp/opencode/phase8-source-load.log` 与
`../../tmp/opencode/phase8-wheel-load.log`；完整 digests、命令与执行归属见当前 ledger。

Candidate wheel SHA-256 为 `061f413f6f71d6ecdd5af11fcb1d787365240f13f11987bc79905bfbe2b30d76`，
来自已提交 `1620551` export；package inventory/bytes、stubs、migration、RECORD、entrypoint、
七项依赖与 Python metadata、该次 captured README 的 exact UTF-8 METADATA body parity 均 PASS。
它不是后续最终 README-bearing 工件，不能替代 G04/G07 的最终重建、审计和身份绑定。

| Already executed slice | Actual commit identity |
| --- | --- |
| Acceptance traceability | `2844b663db6bcc06502152ea6816a946d4f99ecc` |
| Operating runbook | `666483bc14a4800b6d1367dc5db7647d7254d30f` |
| Unreleased changelog | `58eb5d8d61ac91795336f0f0b28fdd6770942b79` |
| Current Phase 8 scope/links | `1620551c035ed88c7c3dddd2de08c0ab449f0e18` |
| E44 SQL-shaped DLQ inputs | `d426b9a9e48883e5512c5a072a583b456f90948a` |
| E43 fresh-CLI historical snapshot | `5948a45d8b1656e418f00efa7b9b07d1859c6283` |
| Primary-evidence documentation / reviewed HEAD | `c9205c4661005da102c030d2daea7cbf855de815` |

Full source QA 针对 test-only commit `5948a45d8b1656e418f00efa7b9b07d1859c6283`；
`c9205c4` 仅记录主执行证据。Test-only/doc changes 不改变 candidate wheel 的 runtime bytes。
上述都是已执行身份，不是本次 verdict-doc slice 或最终交付身份；不预填新 SHA 或自引用 final hash。

## Independent Gate Status

唯一串行 gate `bg_55393d44` / `ses_e3f0e64bdffeMHZnpakDvLFWXL` 已返回
**APPROVE / HIGH，Blocking Issues: None**。这是主执行 QA 后在冻结 candidate 上运行的 ONE
read-only leaf review，无 panel、无 sub-reviewer，不继承历史批准，也不因本次文档刷新重开 gate。
原样 verdict 保存在 repository-root-relative `../../tmp/opencode/phase8-independent-gate-verdict.md`，
SHA-256 为 `b1f2685d599fa35be6d0c0cc6e59fc73972de962533001b577e55eadf9494f6b`，保持原件不变。

### Reviewed Candidate Binding

| Object | Exact reviewed identity, not final delivery |
| --- | --- |
| Baseline commit | `9cdfe741a9ed20d5c41d6bdf8655ee36968bea14` |
| Reviewed HEAD | `c9205c4661005da102c030d2daea7cbf855de815` |
| Reviewed tree, recorded in freeze ledger | `7a6d61a5798c0a9ef113fa2d193c6d2dc6f64256` |
| 449-path manifest SHA-256 | `ab1b8fd5e950a2857959ef7f26cec3c3d68e92ae62d1a8df4f1a88cf62d9e6f3` |
| Code/test/config Git-object-list SHA-256 | `c92930a8d8a051659e9ea855ecdb59acf1fadbbe5809d128db30428f99f7a1de` |
| Full reviewed diff SHA-256 | `20769c8d0147cf555228e7887d16e45e96784480a582efd9f565283e1fae5a92` |
| Supplied design SHA-256 | `d7f5ff034d88624ef779ddd8536c29fbb087f389a47c74d87b8c9246429b1838` |
| Candidate wheel SHA-256 / size | `061f413f6f71d6ecdd5af11fcb1d787365240f13f11987bc79905bfbe2b30d76` / `181744 B` |
| Captured README SHA-256 | `5b1887853b3bf4eec6003d28ff1c8ba9a6676ae19c32b0808bbc4852b553f68f` |
| Source/wheel package manifest SHA-256, 154 files | `c58be65a56e7efc91ad54858d8cf64185310e50e49fd12468b458b140d8c095f` |
| Primary execution-ledger SHA-256 as audited | `29b9adfe137e7d1614867d0f791c50e8d6f81499632ee1174b986f942efe4214` |
| Primary 22-row QA matrix SHA-256 as audited | `20e4a891950e59c834833c4d20ae3a031a283d150912c32a54435f8839707e0f` |

Manifest 与 code inventory 分别为 repository-root-relative
`../../tmp/opencode/phase8-review-files.sha256` 和 `../../tmp/opencode/phase8-review-code-tree.txt`。
Code inventory 是 literal Git-object listing，不是历史 Phase 7 fingerprint 算法；reviewer 核对其 hash，
未重新生成 Git objects 或独立重算 tree ID。其 before/after/final 三次核对均通过全部 449 files。
Review worktree 只在 terminal verdict 后由协调者解锁移除；clean archive 保留于
`../../tmp/opencode/phase8-review-source.tar`。本次仅改五份文档，保持 reviewed Python/tests/configs、
上述 code/test/config inventory、154-file runtime package manifest、依赖、migration 与版本不变。

### Independent Execution Attribution

| Check | Reviewer disposition / actual result |
| --- | --- |
| Full source Pytest | Independently reran: `1378 passed in 354.03s`, exit `0`; primary `1378 / 347.13s` remains a separate run. |
| Architecture and static gates | Independently reran: `30 passed / 598 subtests in 0.68s`; Ruff clean, strict Mypy `426` files clean, `pip check` clean. |
| Current matrix inventory | Independently collected `78` test nodes in `1.10s`; does not relabel the original primary `76 / 161` selection. |
| Focused E44 CLI | Independently reran `1 passed / 10 subtests in 5.52s`; source-only, not wheel coverage. |
| Candidate wheel API | Independently ran `18` modules, `142 tests OK in 22.428s`, `133` main-runner relay origins. E43 separately checks actual child creation/final origins; the wrapper does not prove arbitrary subprocess origins. |
| Candidate wheel real CLI | Independently ran all three DLQ/recovery/shutdown controls; expected intentional SIGKILL only. Corresponding source control tests also ran in the independent full Pytest suite. |
| Source and candidate-wheel PTY / blocked loop | Independently ran actual PTYs and stale-heartbeat controls: unchanged sidecar for `16.101173180s` source / `16.101067170s` wheel, health `0` to `1`, status/SQL/provenance still valid, release + TERM `0`. One recognized scheduler warning per intentional block, not universal zero diagnostics. |
| Source and candidate-wheel boundary witnesses | Independently ran `11` model round trips and unique API2 rejection followed by same-name API1 acceptance, `18` relay modules per origin; config/run exit `1` before DB/sidecar. Detailed config-check path and generic redacted run error remain distinct. |
| Origin negative control and read-only CLI | Independently reproduced passing behavior followed by wrong-root audit exit `1`; help/read-only example config check exit `0`, naked run exit `2`. No provider run. |
| Candidate artifact audit | Independently audited `154` package files, `159` archive files/RECORD rows, exact bytes/stubs/migration/entrypoint, seven dependencies, Python metadata and raw UTF-8 README/METADATA parity. Package-after comparison and ZIP integrity also passed. |
| Full unittest, both full loads, build/tool self-tests/LSP and isolated mutation controls | Audited primary evidence only, not independently rerun. Unittest `1378 OK / 339.872s` and the two `10000/20000` load metrics above remain primary results; behavioral RED/restored GREEN logs were inspected, mutations not recreated. |

准确命令与个人执行证据见原样 verdict 的 Personal Reruns，工件前缀均为 repository-root-relative
`../../tmp/opencode/phase8-independent-`。Wheel audit receipt 为
`../../tmp/opencode/phase8-independent-wheel-audit.json`，SHA-256
`c7f4e7d2406119c20a79db198962ef7784ec956b847f64a97a38e307b32ae1c1`。
初始 external boundary helper 的失败和修正记录保持原样，不能把 corrected PASS 倒写为首跑通过。
本批准保留 F04/F10/F12/F16/F19、V/L、source-only E44、隐私、opaque SDK 与 WS replay 的全部限定。
它仅批准该 review/candidate 范围，不是正式 v1 release/freeze/tag、Docker、真实 provider、完整安全审计、
生产、跨平台或 24-hour 结论，不覆盖后续新文档字节或新 wheel。

## Contract Qualifications

| ID | 决策与限定 |
| --- | --- |
| Q01 | SQLite 是持久化事实来源；内存 wake notifications 仅加速扫描。批次与 checkpoint、fan-out 与 routed 状态分别原子提交；取消已排队的 COMMIT 可能已成功。 |
| Q02 | 保留 at-least-once attempts，绝不承诺 exactly-once。远端已收但本地超时或崩溃后记为 unknown，租约恢复可能重复；grace 请求取消，不是物理硬停。 |
| Q03 | Generic Client 可给出可信 rate_limited / retry_after_seconds 或 permanent。Apprise 的 NotifyBase.notify 只给 Boolean，False 通常是 unknown，不能推断 429、权限 4xx、Retry-After 或 remote ID；空 body 等本地确定错误另行分类。 |
| Q04 | Generic ws_json 无 replay/checkpoint；gap_risk 的 disconnect、backpressure、shutdown 表示可能丢数，不是测得丢数或完整恢复。无限重连及最终 jittered delay <=60s 不补齐缺口。 |
| Q05 | 每条 event 保留原始 route_config_hash；快照 canonical hash 校验及 immutable UPDATE trigger 不可绕过。当前规则变化不改历史路由；Client/target/plugin/destination-reference 改义须拒绝，先 drain 或显式迁移，无 hot reload。 |
| Q06 | Retention 保护 active children、open family DLQ 与 unfinished history，保留全部 DLQ markers、snapshots、checkpoints。删除 ID 后失去去重保护；parent chunk 不是硬 SQL-row、wall-time 或 disk-size bound，也不执行 VACUUM。 |
| Q07 | Runtime/polling/operations 的 guarded storage 存续期间全局抑制共享 aiosqlite logger，包括无关使用者，直至 physical close 和首次 stop acknowledgement 收尾。旧 openers 在 guard 外不变；其他 scoped logger 保留 outside markers，不能宣称所有日志完全隔离。 |
| Q08 | Entry Points 和所有 plugins 是完全可信代码，非 sandbox。owned 输出白名单不能保证任意插件日志/traceback 无敏感内容；SQLite/backup 合法保存消息内容，需私有权限，不能宣称整库无敏感数据。 |
| Q09 | Online Backup 成功及 integrity 检查不等于恢复完成。必须恢复原有 pending event/delivery IDs、checkpoint、历史快照及绑定并真正继续处理；切换路径前停止全部 cooperating 和 legacy writers，不替换 live DB。 |
| Q10 | Runtime/显式 db migrate 的 Linux ownership 是 cooperative，不约束旧 openers 或任意 writer。health 是事件循环最近观察加只读 DB probe，不是即时存活或 provider 健康保证。 |

本阶段保持 migration `0001`、版本、依赖、lock、wire/canonical hashes 与 provider example 不变。
全部 Docker、release/tag、真实 provider 流量、生产部署及完整安全审计均为 D，不产生相应工件。
常见 YAML/模板注入及 owned-output 泄漏检查仍在本次 review 范围，不等于完整安全审计。

## Test Evidence Inventory

E01..E42 的实际 selected run 和 full suites、E43/E44 的 focused results 见 Primary QA Evidence。
这些均为主执行者证据；除明示 wheel scope 外，其余节点只归为 source tests。
同一行多个 node IDs 是互补证据；不得把分开的 component tests 写成已完成的整体验证。

| ID | Concrete test nodes |
| --- | --- |
| E01 | `tests/architecture/test_boundaries.py::ImportBoundaryTests::test_rejects_import_when_adapters_cross_layers`; `tests/architecture/test_boundaries.py::PackageArchitectureTests::test_package_obeys_boundaries_when_all_source_files_are_checked` |
| E02 | `tests/architecture/test_phase7_cli_boundaries.py::PhaseSevenCliBoundaries::test_rejects_source_client_edge_when_injected_into_a_repository_snapshot`; `tests/architecture/test_phase7_cli_boundaries.py::PhaseSevenCliBoundaries::test_rejects_import_when_cli_helpers_access_drivers_or_third_party_libraries` |
| E03 | `tests/application/test_source_runner_errors.py::SourceRunnerErrorTests::test_reports_fixed_reason_when_source_raises_an_expected_failure`; `tests/application/test_source_runner_errors.py::SourceRunnerErrorTests::test_propagates_unchanged_when_storage_commit_fails` |
| E04 | `tests/infrastructure/test_inbox_batches.py::InboxBatchTests::test_rejects_batch_when_external_id_is_missing_or_blank` |
| E05 | `tests/infrastructure/test_inbox_batches.py::InboxBatchTests::test_rolls_back_batch_when_second_insert_fails_a_real_sql_trigger`; `tests/infrastructure/test_inbox_batches.py::InboxBatchTests::test_rolls_back_events_when_checkpoint_write_fails` |
| E06 | `tests/application/test_source_runner_transactions.py::SourceRunnerTransactionTests::test_keeps_gate_through_rollback_when_insert_is_cancelled_repeatedly`; `tests/application/test_source_runner_transactions.py::SourceRunnerTransactionTests::test_recovers_persisted_cursor_when_cancellation_follows_queued_commit` |
| E07 | `tests/application/test_routing_periodic.py::RoutingPeriodicTests::test_scans_without_notifications_when_periodic_wait_completes` |
| E08 | `tests/application/test_routing_session.py::RoutingSessionTests::test_completes_without_delivery_when_no_route_matches`; `tests/application/test_routing_session.py::RoutingSessionTests::test_retries_entire_event_when_later_route_fails`; `tests/application/test_routing_session.py::RoutingSessionTests::test_exhausts_poison_event_when_fixed_clock_reaches_each_retry` |
| E09 | `tests/infrastructure/test_routing_atomicity.py::RoutingAtomicityTests::test_rolls_back_fanout_when_the_second_insert_aborts` |
| E10 | `tests/application/test_dispatcher_delivery.py::DispatcherDeliveryTests::test_finishes_siblings_independently_when_one_client_keeps_failing` |
| E11 | `tests/application/test_dispatcher_physical.py::DispatcherPhysicalTests::test_records_unknown_after_drain_when_timeout_has_a_late_success` |
| E12 | `tests/infrastructure/test_delivery_recovery.py::DeliveryRecoveryTests::test_marks_unknown_and_retries_when_expired_claim_has_budget`; `tests/infrastructure/test_delivery_recovery.py::DeliveryRecoveryTests::test_rejects_all_old_results_when_recovery_and_takeover_change_token` |
| E13 | `tests/infrastructure/test_delivery_results.py::DeliveryResultTests::test_caps_without_jitter_when_rate_limit_has_trusted_retry_after`; `tests/infrastructure/test_delivery_results.py::DeliveryResultTests::test_persists_fixed_failures_when_each_category_is_recorded` |
| E14 | `tests/clients/test_apprise_client.py::AppriseClientTests::test_maps_unknown_when_http_status_is_failure`; `tests/clients/test_apprise_client.py::AppriseClientTests::test_resolves_fresh_secret_when_validating_then_sending` |
| E15 | `tests/sources/test_ws_source.py::WsSourceTests::test_skips_invalid_messages_when_valid_message_follows` |
| E16 | `tests/application/test_ws_supervisor_reconnect.py::WsSupervisorReconnectTests::test_reconnects_forever_when_empty_attempts_keep_ending`; `tests/application/test_ws_supervisor_reconnect.py::WsSupervisorReconnectTests::test_caps_final_delay_when_jitter_would_exceed_sixty_seconds` |
| E17 | `tests/infrastructure/test_inbox_storage.py::InboxStorageTests::test_classifies_busy_when_an_external_writer_holds_the_database`; `tests/infrastructure/test_inbox_boundaries.py::InboxBoundaryTests::test_classifies_full_when_real_sqlite_page_limit_is_reached` |
| E18 | `tests/infrastructure/test_operations_retention.py::OperationsRetentionTests::test_keeps_family_when_any_child_is_active`; `tests/infrastructure/test_operations_retention.py::OperationsRetentionTests::test_protects_all_siblings_when_any_delivery_has_open_dlq`; `tests/infrastructure/test_operations_retention.py::OperationsRetentionTests::test_protects_family_when_parent_has_open_routing_dlq`; `tests/infrastructure/test_operations_retention.py::OperationsRetentionTests::test_keeps_history_when_terminal_child_has_unfinished_attempt` |
| E19 | `tests/unit/test_configuration.py::ConfigurationTests::test_rejects_config_when_environment_name_is_unset` |
| E20 | `tests/application/test_polling_preflight.py::PollingPreflightTests::test_cleans_sources_when_destination_preflight_fails`; `tests/application/test_polling_preflight.py::PollingPreflightTests::test_rejects_before_database_when_snapshot_differs_from_current_config` |
| E21 | `tests/unit/test_registry.py::RegistryTests::test_rejects_plugin_when_duplicate_or_api_is_invalid`; `tests/unit/test_registry.py::RegistryTests::test_discovers_plugin_when_entry_point_has_a_descriptor` |
| E22 | `tests/infrastructure/test_inbox_replay.py::InboxReplayTests::test_recovers_one_event_when_fake_source_replays_after_reopen`; `tests/infrastructure/test_inbox_batches.py::InboxBatchTests::test_deduplicates_when_ids_repeat_in_one_source_namespace` |
| E23 | `tests/infrastructure/test_routing_fanout.py::RoutingFanoutTests::test_keeps_existing_delivery_when_pending_event_has_the_same_target`; `tests/infrastructure/test_routing_fanout.py::RoutingFanoutTests::test_distinguishes_routes_when_target_identifiers_match` |
| E24 | `tests/infrastructure/test_delivery_results.py::DeliveryResultTests::test_changes_nothing_when_completion_is_repeated`; `tests/infrastructure/test_delivery_results.py::DeliveryResultTests::test_keeps_siblings_independent_when_one_succeeds_and_one_retries` |
| E25 | `tests/unit/test_models.py::ValueModelTests::test_retains_schema_when_message_round_trips`; `tests/unit/test_models.py::ValueModelTests::test_rejects_batch_when_limits_are_exceeded` |
| E26 | `tests/unit/test_config_normalization.py::ConfigNormalizationTests::test_hashes_equally_when_equivalent_plugin_defaults_are_explicit`; `tests/unit/test_configuration.py::ConfigurationTests::test_hash_is_canonical_when_yaml_keys_or_secret_values_change`; `tests/unit/test_configuration.py::ConfigurationTests::test_preserves_semantic_order_when_routes_or_processors_change` |
| E27 | `tests/infrastructure/test_json_logging.py::JsonLoggingTests::test_whitelists_fields_when_repository_outcomes_include_private_state`; `tests/infrastructure/test_polling_storage_logging.py::PollingStorageLoggingTests::test_hides_sql_parameters_when_root_logging_is_debug` |
| E28 | `tests/infrastructure/test_inbox_snapshots.py::InboxSnapshotTests::test_rejects_update_when_snapshot_mapping_is_modified_directly`; `tests/infrastructure/test_inbox_snapshots.py::InboxSnapshotTests::test_rejects_snapshot_when_hash_does_not_identify_the_canonical_rules` |
| E29 | `tests/infrastructure/test_inbox_storage.py::InboxStorageTests::test_keeps_snapshot_when_configuration_changes_after_ingestion` |
| E30 | `tests/application/test_routing_compiler.py::RoutingCompilerTests::test_routes_historic_bytes_when_current_configuration_has_changed`; `tests/application/test_routing_compiler.py::RoutingCompilerTests::test_revalidates_envelope_when_forged_bytes_reuse_a_cached_hash` |
| E31 | `tests/application/test_delivery_binding.py::DeliveryBindingTests::test_rejects_redirect_when_current_target_identity_changes`; `tests/application/test_delivery_binding.py::DeliveryBindingTests::test_compiles_historical_rules_when_current_processors_have_changed` |
| E32 | `tests/infrastructure/test_routing_snapshots.py::RoutingSnapshotReadTests::test_preserves_malformed_json_when_routing_reads_historic_snapshot` |
| E33 | `tests/infrastructure/test_operations_backup.py::OperationsBackupTests::test_processes_original_pending_ids_when_backup_is_restored`; `tests/infrastructure/test_operations_backup.py::OperationsBackupTests::test_restores_committed_state_when_source_has_live_wal` |
| E34 | `tests/infrastructure/test_operations_cold.py::OperationsColdTests::test_creates_nothing_when_existing_database_is_missing`; `tests/infrastructure/test_operations_cold.py::OperationsColdTests::test_imports_no_adapters_when_reader_is_used_in_fresh_process` |
| E35 | `tests/application/test_runtime_failures.py::RuntimeFailureTests::test_publishes_failed_before_drain_when_startup_fatal_is_falsy` |
| E36 | `tests/application/test_runtime_lifecycle.py::RuntimeLifecycleTests::test_holds_owner_when_repeated_cancellation_meets_physical_tail` |
| E37 | `tests/application/test_phase7_cli_controls.py::Phase7CliControlTests::test_preserves_ids_when_killed_cli_and_online_backup_restart`; `tests/application/test_phase7_cli_controls.py::Phase7CliControlTests::test_requeues_only_failed_targets_when_real_sdk_returns_false`; `tests/application/test_phase7_cli_controls.py::Phase7CliControlTests::test_retains_owner_when_repeated_signals_exceed_shared_grace` |
| E38 | `tests/unit/test_config_input_boundaries.py::ConfigurationInputBoundaryTests::test_cli_fails_safely_when_boundary_inputs_are_invalid`; `tests/unit/test_configuration.py::ConfigurationTests::test_rejects_yaml_when_keys_or_tags_are_unsafe` |
| E39 | `tests/unit/test_processing_processors.py::ProcessorSchemaTests::test_rejects_template_when_syntax_exceeds_simple_named_fields` |
| E40 | `tests/application/test_polling_session_https.py::PollingHttpsTests::test_runs_native_intervals_when_https_events_repeat_across_restart` |
| E41 | `tests/infrastructure/test_inbox_storage.py::MigrationTests::test_reopens_idempotently_when_migration_was_already_applied`; `tests/infrastructure/test_inbox_boundaries.py::InboxBoundaryTests::test_sets_pragmas_when_each_connection_opens` |
| E42 | `tests/infrastructure/test_delivery_atomicity.py::DeliveryAtomicityTests::test_rolls_back_death_and_history_when_dlq_insert_aborts`; `tests/infrastructure/test_delivery_atomicity.py::DeliveryAtomicityTests::test_rolls_back_success_when_attempt_update_aborts` |
| E43 | `tests/application/test_runtime_snapshot_restart.py::RuntimeSnapshotRestartTests::test_preserves_historical_work_when_fresh_cli_uses_changed_rules` |
| E44 | `tests/unit/test_dlq_cli.py::DlqReadCliTests::test_reports_not_found_when_untrusted_id_has_no_record` |

## Design Section 10 Failure Matrix

每行都是本 review 的 P0 inventory 项，验收断言用 English 精确描述。限定见 Q01..Q10。
V 仅代表明示断言已经主执行核验；未注入的精确 instruction windows 不据此声称已经复现。

| ID | 原设计故障 | Verified assertion / remaining qualification | Current status |
| --- | --- | --- | --- |
| F01 | Source 获取失败 | No commit or wake; persisted checkpoint unchanged; E03. | V |
| F02 | Batch 第 N 条校验失败 | Reject the whole batch; zero inserted events and unchanged checkpoint; E04. | V |
| F03 | 入站写后、commit 前中断 | Roll back events and checkpoint; drain repeated cancellation before reuse; E05, E06. | V |
| F04 | commit 后、唤醒前崩溃 | Fresh CLI resumes old committed pending work after the seeding session closes, without notify; E43 plus E06/E07/E22. This is restart recovery proof, not a literal crash at the commit-before-wake instruction. | V/L |
| F05 | 路由零 target | Mark routed with zero deliveries; repeated scans do no work; E08. | V |
| F06 | Processor 抛错 | Typed routing failure retries whole event, then routing DLQ; zero partial deliveries; E08. Unexpected trusted-plugin bugs propagate. | V/L |
| F07 | 部分 fan-out 后事务失败 | Roll back all deliveries and parent routed transition; E09. | V |
| F08 | A 成功、B 失败 | A sends once; only B retries/exhausts; independent attempts and DLQ; E10, E24 and source/wheel CLI controls. | V |
| F09 | B 超时但远端已收到 | Keep started until physical drain, then unknown/send_timeout; remote duplicate remains possible; E11, Q02. | V/L |
| F10 | 发送成功、记账前崩溃 | CLI is killed after remote receipt while the response is gated; lease recovery and E12/E42 component assertions preserve unknown/atomic accounting. Not an exact post-SDK-return/pre-accounting hook; E37, Q02. | V/L |
| F11 | 旧 claim 回包 | Stale token success/failure/refund returns False and changes no durable row; E12. | V |
| F12 | 多次 429 | Generic typed rate_limited/Retry-After cap and sibling isolation are verified separately in E13/E24, with repeated-failure isolation in E10. Not a separately injected repeated-rate-limit composition or Apprise HTTP 429 inference; Q03. | V/L |
| F13 | 明确权限/永久 4xx | Explicit generic permanent classification creates delivery DLQ atomically; E13, E42. Apprise remote False remains unknown, E14, Q03. | V/L |
| F14 | WS 非法 JSON | Reject/report invalid application messages and process the following valid message; E15. SDK oversize may instead close transport. | V/L |
| F15 | WS 长断网且无 replay | Reconnect indefinitely with capped delay and gap_risk; no fabricated loss/recovery count; E16, Q04. | V/L |
| F16 | SQLite busy/disk full | Real SQL page-limit/lock controls preserve batch/checkpoint; E17. Storage-error propagation E03 and Runtime failed-publication/drain E35 are component proofs, not one host-disk-exhaustion/runtime-alarm scenario. | V/L |
| F17 | 删除未完结数据 | Retention excludes pending/retry/sending, open family DLQ and unfinished history; E18, Q06. | V/L |
| F18 | 目标密钥未配置 | Config/preflight fails before DB work or sends; E19, E20. These assertions establish config/application boundaries, not provider authentication. | V |
| F19 | 重复插件/API 错误 | E21 plus source/wheel public-boundary witnesses reject a unique unsupported API before insertion/DB work. Config check reports the plugin path; run deliberately emits the generic safe configuration error. | V/L |

## Design Section 10.1 Invariants

| ID | 原设计不变量 | Evidence and remaining qualification | Current status |
| --- | --- | --- | --- |
| I01 | 相同 source/dedup_key 重复提交只保留一条 | E22 tests replay across reopen and source namespaces; full loads reconcile repeated stable IDs against unique durable inputs. Content-window cross-bucket replay is not strong idempotency. | V/L |
| I02 | 每个 routed intent 最多一个 Delivery | E23 checks existing tuple preservation and distinct route identities; retain UNIQUE(event_id, route_id, target_id). | V |
| I03 | succeeded 无自动回退 | E24 rejects repeated completion; E10 never resends succeeded sibling; E12/E37 verify recovery with existing IDs and settled siblings. | V |
| I04 | target attempts/next_attempt 互不串改 | E24 compares sibling rows/history; E10 checks six B failures against one A send. | V |
| I05 | Event/Content JSON 往返等价 | E25 plus source/wheel public-boundary witnesses verify 11 representative text/JSON-null/nested-JSON, SourceEvent/InboundMessage and SourceBatch round trips, schema version and checkpoint flag distinctions. | V |
| I06 | 同规范化规则同 hash，不同规则不同 hash | E26 covers effective defaults, secret-value independence and semantic ordering; E30/E43 verify historical/new rules and hash separation across restart. | V |
| I07 | 日志/SQLite 无凭证泄漏 | E27/E26/E13 and source/wheel E37 controls verify owned output/snapshot/error-field canaries; E44 adds source-only SQL-shaped ID/no-echo/no-write coverage. Legitimate message content remains in SQLite; Q07/Q08 apply. | V/L |
| I08 | 所有相关模块禁止跨层 import | E01/E02 AST and forbidden-edge control pass. Bounded manual review reads all five core layers and relevant indirect-I/O/input paths, with no proven violation; not a plugin sandbox or full security audit. | V/L |

## Design Section 12.2 Definition Of Done

十四项保持原始顺序；V 是当前主执行证据，不代表全部 gates 完成或独立批准。

| ID | 原设计 DoD | Concrete trace / remaining acceptance | Current status |
| --- | --- | --- | --- |
| D01 | Source/Processing/Client 无互导或直接具体调用 | I08, E01/E02; AST controls and bounded manual five-core-layer review complete; no proven production violation. | V/L |
| D02 | SourceBatch/checkpoint 同事务、故障回滚 | F01..F04, E04/E05/E06/E22/E43; rollback, queued-COMMIT and fresh-CLI durable-work recovery pass within F04's stated scope. | V/L |
| D03 | 不可变快照、路由/fan-out 同事务 | F07, E28/E29/E30/E31/E32/E43; stored-byte validation, immutable snapshots, historical/new rules across restart and changed-target rejection pass. | V |
| D04 | 每个 event/route/target 独立重试/死信 | F08/F13, I02/I04, E23/E24/E42 and source/wheel E37 controls verify independent retries, lifetime attempts and failed-target-only requeue. | V |
| D05 | sending 租约/token/重启恢复 | F10/F11, E12/E37; explicit unknown, stale CAS rejection and original-ID recovery; F10's exact-window limitation remains. | V/L |
| D06 | 不承诺 exactly-once，说明含糊超时重复风险 | F09/F10, E11/E12; Q02 remains explicit here, in README and the runbook. Final documentation/artifact binding stays G07. | V/L |
| D07 | HTTP/WS 本地上游和故障测试 | E40, E15/E16/E37/E43 and primary source/wheel TLS mixed CLI controls pass; generic WS still has no replay guarantee. | V/L |
| D08 | text/JSON 校验、大小限制、受限模板 | E25/E38/E39 and full source cap regressions pass, including custom Sources; I05 has separate source/wheel public-boundary variant witnesses. | V |
| D09 | YAML/Registry/Entry Points/密钥与脱敏 | F18/F19, E19/E20/E21/E26/E38/E44 and unique-API source/wheel command witnesses pass within their stated privacy boundaries. Trusted import is not a sandbox. | V/L |
| D10 | Migration/外键/WAL/备份/retention 可执行 | E41/E17/E18/E33/E34 and source/wheel E37 controls verify original pending-ID resume, checkpoints and bindings under Q09, not file-exists proof. | V/L |
| D11 | CLI 启动/config/status/DLQ 查看重投 | E35/E36/E37/E38/E34/E43/E44 plus actual exits 0/1/2, real PTY and blocked-loop stale-health/visible-DB controls pass; E44 is source-only. Old inert openers stay explicit. | V/L |
| D12 | Telegram/飞书 env 凭证、单目标结果 | E19/E14/E10/E37 are adapter/loopback evidence only. Real Telegram/Feishu traffic is deferred; no provider delivery claim. | V/L/D |
| D13 | 本地 E2E 与 10,000 条/日仿真 | `tests/manual/phase7_acceptance.py::run_acceptance`: fresh source/candidate-wheel 10000/20000 loads PASS with reconciled identities and declared budgets. Accelerated simulation only; final artifact remains G04/G07. | V/L |
| D14 | README/Runbook 操作、限制、排错、备份升级 | [README](../README.md), [runbook](operating-runbook.md) and [Unreleased changelog](../CHANGELOG.md#unreleased) record current guidance, limits and candidate verdict; primary rehearsals and the c9205c4 gate support the reviewed guidance. G06 approves only candidate bytes; G04/G07 define final-artifact verification and external binding, not approval of this refresh. | V/L |

## P0 Inventory And Qualified Evidence

这里的 P0 是 review inventory，不是仓库 pytest marker；不使用或虚构 `pytest -m p0`。
Original P0 selection = all nodes in E01..E42, actually run as recorded above.
Current inventory also includes E43/E44, with separate primary focused/sensitivity evidence.
完整 suites 不能代替更宽场景的核验；以下保留实际证明边界，不为凑数增加测试或扩大生产修复授权。

| Gap | Current status | Verified scope / remaining qualification |
| --- | --- | --- |
| P0-G01 | V/L | E01/E02 controls and bounded manual five-core-layer/input review found no proven architecture violation. AST alone is not the proof; trusted plugins remain outside sandbox guarantees. |
| P0-G02 | V/L | E43 closes the fresh-CLI/historical-work composition gap, not a literal F04 crash hook. F10 uses remote receipt plus lease/atomic-storage proof; F12 uses separate typed-rate-limit/sibling assertions; F16 uses real page-limit/lock plus propagation/Runtime component proof. F19 has independent unique-API rejection and qualified command diagnostics. |
| P0-G03 | V/L | E26/E28/E29/E30/E31/E32 and source/wheel privacy controls pass under Q07/Q08; E44 adds source-only SQL-shaped-ID/no-write/no-echo coverage with an actual unsafe-query negative control. I05 has separate source/wheel valid-variant round-trip witnesses. |
| P0-G04 | V/L | E33/E37 and actual source/wheel recovery controls compare original IDs, historical bindings/checkpoints and complete pending work from original and backup. See `tests/infrastructure/operations_backup_fixture.py::OperationsBackupFixture::assert_restores_pending_work` and `tests/manual/phase7_control_recovery.py::crash_backup_control`; test lease-clock injection is not operator recovery guidance. |

## Gate Status And Delivery Contract

主执行者 QA 与 inventory 核验已完成，唯一独立 candidate gate 已 APPROVE / HIGH，无 blockers。
下表区分 primary PASS、实际独立批准与永久交付契约；C 不预填未来 final-wheel PASS，
也不要求交付后反复改写 PENDING 文档。具体生产修复仍须另行批准。

| Gate | 状态 | Required scope |
| --- | --- | --- |
| G01 源码与边界 | V | Full source gates, architecture forbidden-edge control, both changed Python files' Ruff/Mypy/LSP and size checks, protected-byte comparison PASS; actual results above. |
| G02 人工架构与风险 | V/L | Bounded primary architecture/input/privacy/reliability review complete, no proven production defect; E43/E44 close its two coverage gaps. I05/F19 public-boundary inventory witnesses pass for source and wheel. Not a full security audit. |
| G03 实际运维 | V/L | Primary source/candidate-wheel API/CLI, real PTY, cold reads, blocked-loop stale health/visible DB, DLQ privacy/requeue, lease/backup restore and shared-grace physical drain PASS within recorded origin/fixture limits. |
| G04 最终工件 | C | After the verdict-doc commit, the coordinator must rebuild the final README-bearing wheel without install/resolution, audit package/stubs/migration/RECORD/entrypoint, dependencies/Python metadata and exact UTF-8 README/METADATA parity, and execute final API/CLI/PTY/runtime/origin checks plus a fresh full 10000/20000 load with reconciled identities and declared budgets. Delivery requires the external ledger to bind the actual final wheel and successful results; candidate PASS is not a substitute or a preclaimed final result. |
| G05 完整负载 | V/L | Fresh source and audited candidate wheel each PASS 10000 unique inputs/20000 successful deliveries and all declared time/RSS/input budgets, with identical digests and backlog/DLQ0. This binds candidate 061f...d76 only, not a future final wheel. |
| G06 独立审查 | V | Actual ONE serial leaf gate bg_55393d44 / ses_e3f0e64bdffeMHZnpakDvLFWXL returned APPROVE / HIGH, no blockers, bound only to c9205c4 and the exact reviewed identities above. Reruns and audited-only primary artifacts remain separate. This doc refresh does not reopen the gate or extend independent approval to later bytes. |
| G07 文档与交付绑定 | C | Delivery is complete only when the external execution ledger binds actual committed final docs/tree/wheel, exact README parity, G04 runtime/full-load results, executors and actual commit identities. Preserve the raw verdict and candidate binding; no self-referential final hash, invented future PASS or new independent verdict from coordinator audit. Final checks do not gate earlier behavior-slice commits. |

### Source Reproduction Commands

主执行者已运行对应入口，准确命令、退出码与 logs 见当前 ledger；本文更新没有重跑。
Use only already provisioned dependencies. Run from the repository root.

```bash
python3 -m pytest
PYTHONPATH=src python3 -m unittest discover -s tests -t . -v
python3 -m pytest tests/architecture
python3 -m ruff check .
python3 -m mypy
python3 -m pip check
PYTHONPATH=src:. timeout --signal=TERM --kill-after=10s 1830s python3 -m tests.manual.phase7_acceptance --relay-path src
PYTHONPATH=.:src timeout --signal=TERM --kill-after=15s 180s python3 -m tests.manual.phase7_controls --relay-path src --scenario all
```

### Wheel Reproduction Scope

`wheel-imports` below is a caller-selected relative extraction, not a supplied artifact.
Recorded candidate runs used `../../tmp/opencode/phase8-wheel-imports`; future final-artifact
checks must select and bind the actual final wheel. Do not install it; keep checkout `src`
out of wheel-mode import paths and avoid Pytest's source-path injection.

```bash
PHASE7_RELAY_PATH=wheel-imports PYTHONPATH=.:wheel-imports python3 -m unittest tests.application.test_phase7_cli_controls -v
PHASE7_RELAY_PATH=wheel-imports PYTHONPATH=.:wheel-imports python3 -m unittest tests.application.test_runtime_snapshot_restart -v
PHASE7_RELAY_PATH=wheel-imports PYTHONPATH=.:wheel-imports timeout --signal=TERM --kill-after=10s 1830s python3 -m tests.manual.phase7_acceptance --relay-path wheel-imports
PHASE7_RELAY_PATH=wheel-imports PYTHONPATH=.:wheel-imports timeout --signal=TERM --kill-after=15s 180s python3 -m tests.manual.phase7_controls --relay-path wheel-imports --scenario all
```

这些是 G03/G05/E43 的重跑入口，不替代完整 wheel API/metadata 审计或 source-hardcoded test 筛选。
E44 的 CLI fixture 固定 checkout `src`，不能列为 wheel coverage。
完整负载比较 first `2000/4000` 与 final `10000/20000` 的 equivalent durable-drained checkpoints；
小样本、wire-frame 数、sink 到达或累计 attempts 不能代替唯一任务与持久化终态核对。
加速模拟不是 24-hour soak、provider 吞吐或通用内存上限证明；fixture stable-ID replay 不改变 Q04。

## Coordinator Handoff

本次只刷新 `README.md`、`AGENTS.md`、本文、`docs/operating-runbook.md` 与 `CHANGELOG.md`，
按原样 verdict 记录已完成的唯一独立 candidate APPROVE / HIGH 和主执行 QA 的准确归属。
本切片只执行文档/引用静态核对，不运行 Git、tests、build、services、network 或安装；原 verdict 不改。
协调者须手工核验本切片并立即原子提交，记录实际 commit identity，再执行 G04 最终 README-bearing
wheel 重建、审计、API/CLI/PTY/runtime/origin QA 与 fresh full 10000/20000 load，最后按 G07 绑定实际
committed docs/tree/wheel、exact README parity、结果与执行者到当前外部 ledger。
当前 PASS 的完整负载仅属于 source 和 reviewed candidate wheel，不替代新最终 wheel 的 fresh load。
候选批准不覆盖本次新文档或新 wheel；协调者最终审计不是新独立 verdict，无须再启动 reviewer。
文档不写自引用 final hash，不预填尚未执行的结果，也不把本次 review/candidate 批准写成正式 v1、
release/tag/version freeze、Docker、provider、完整安全审计、生产、跨平台或 24-hour 批准。
