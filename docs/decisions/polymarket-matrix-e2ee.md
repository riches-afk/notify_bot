# Polymarket Top 10 与 Mandatory Matrix E2EE

**状态：实现已接入默认 Runtime；组件自测已有合成 loopback 真实加密证据，外部验收待完成。**
本记录说明当前代码契约，不改写原始设计输入或旧阶段批准；实际 QA 由当次执行记录给出，
不以本文本身作为最终批准。
操作入口见 [Matrix 运行手册](../matrix-e2ee-runbook.md)，独立配置见
[polymarket-matrix.example.yaml](../../configs/polymarket-matrix.example.yaml)。

## Context And Decisions

目标是每小时检查一次 Polymarket 的 24 小时交易量榜单，在成员或排序变化时通知 Matrix，
并且只允许发送到显式核验设备的 E2EE room。它不是交易信号、净流入榜、网页 Trending
抓取器，也不是通用 Matrix 客户端。

- 来源采用固定 Gamma 查询，不 flatten 子 markets、不混合多个排行榜，避免结果定义漂移。
- 使用 durable intake checkpoint 判定变化，不等待远端发送确认；让已有 inbox、retry/DLQ
  负责发送失败，避免 provider 故障破坏采集 baseline。
- Matrix 采用独立的 `matrix_e2ee` client 与持久 crypto state，不走 Apprise，
  不在 E2EE 失败后退回明文或其他目标。旧 Telegram、飞书与 Apprise 行为保持原样。

继续使用单进程 `asyncio`、SQLite durable inbox 与 application 编排。
不修改 inbox migration、既有 `destination.url_env` wire format 或历史 routing snapshot。
独立示例不会将旧 [relay.example.yaml](../../configs/relay.example.yaml) 转为新 profile。

## Source Contract

实现入口为 [domain/polymarket.py](../../src/relay_engine/domain/polymarket.py) 与
[sources/polymarket_top10.py](../../src/relay_engine/sources/polymarket_top10.py)。

Each tick performs one TLS-verified HTTPS GET to `https://gamma-api.polymarket.com/events`:

```text
active=true
closed=false
archived=false
order=volume24hr
ascending=false
limit=10
offset=0
```

榜单由返回的 **parent events** 定义，保留接口返回顺序，不在本地按 volume 重新排序。
不是子 markets、网页 Trending，也不计算 net inflow。
不跟随重定向，没有隐藏重试、分页或历史补采。
`polymarket_top10` 要求 `interval_seconds: 3600`、`dedup.mode: external_id` 与空 `options: {}`；
默认 source timeout 为 `15` 秒。每次启动后首轮调度等待完整 interval，
没有立即 fetch/test-send，也不追补停机期间各小时的榜单。

有效 page 是最多十条、ID 唯一的列表，零条或不足十条都有效。`id` 为非空且无空白的字符串。
`title`、`slug`、`volume24hr` 可缺失或为 null：

- Missing/null `title`: render `Event {id}`; a present blank title is invalid.
- Missing/null `volume24hr`: omit the volume line; a present value must be finite and nonnegative.
- Missing/null `slug`: omit the event link; a present slug must match `[A-Za-z0-9_-]+`.
- Empty list: render the digest header and `No active events available.`.

可忽略上游多余字段，但不把格式错误、重复 IDs、超过十条、响应超限、event 超限或未知版本
checkpoint 当成空榜。失败不推进 baseline。未知未来 checkpoint version 在 fetch 前拒绝。
decoded response 最大 `33_554_432` bytes，摘要还受 caller/engine event 限额约束，
默认上限 `262_144` bytes；这些限额不是 process-memory 保证。

### Signature And Durable Intake

The version-1 checkpoint has exactly these modeled fields:

```text
version: 1
last_signature: SHA-256 of UTF-8 compact JSON containing the ordered parent event IDs
revision: positive integer
```

The transition is:

1. Validate the existing checkpoint, fetch and validate the complete page.
2. Compare the ordered-ID signature with `last_signature`.
3. If unchanged, return an empty event batch without advancing the checkpoint.
4. If changed, emit one whole text digest, increment `revision` (initially `1`), and return the new checkpoint.
5. Commit the Source event and checkpoint atomically through the existing ingestion repository.

标题或 volume 等 metadata 单独变化不会产生新通知。成员或排序变化则发送**完整榜单摘要**，
不只发送新增项。external ID 形态为 `polymarket-top10:v1:{revision}:{signature}`，
revision 区分 A-B-A 的再次出现，不会因旧 A 的 signature 相同而吞掉新 occurrence。
持久化后即成为新 baseline，不等 Matrix receipt；重启后相同榜单被抑制，
原 pending deliveries 仍按 durable 状态续跑。失败发送沿用已有 bounded retry 与 DLQ，
不把发送成功标志写回来源 checkpoint。

## Configuration And Composition

新示例将 `top10` 来源经 `top10_to_matrix` 路由发送到 `matrix_room`，
client ID 为 `matrix`、plugin 为 `matrix_e2ee`。来源产出 text，路由无需 processor。
目标精确保持 `destination: {url_env: MATRIX_ROOM_ID}`；环境值是 room ID，不是 Apprise URL。
相对 `storage.sqlite_path` 与 `crypto_store_path` 均相对于工作目录，不相对于 YAML。
示例现在显式使用 `./runtime/relay.db` 与 `./runtime/matrix`；操作配置、日志、备份、锁和凭证也在 `runtime/` 下，
tracked example 留在 `configs/`。这里只改示例，不迁移既有操作配置或 persisted snapshots，
不改变 schema/defaults、历史 `crypto_store_path` 默认值或 `destination.url_env` wire format。

`MatrixOptions` 默认引用 `MATRIX_HOMESERVER`、`MATRIX_USER_ID`、`MATRIX_DEVICE_ID`、
`MATRIX_ACCESS_TOKEN`、`MATRIX_PICKLE_KEY`。目标再引用 `MATRIX_ROOM_ID`。
`config check` 只检查这些环境名称存在，不读值、不创建 SDK、inbox 或 crypto store，不发网络请求。
它可能导入受信任的 Entry Points，不是插件沙箱。`.env` 不自动加载，environment-only 模式由环境或 secret manager 注入秘密；
新增凭证文件仅在显式 `run --matrix-credentials FILE` 时消费，`config check` 与 cold reads 不读取该文件。

`builtin_registry()` 仍是 schema-only。默认 polling/streaming acquisition 已绑定
`polymarket_top10`；默认 [client_registry](../../src/relay_engine/application/client_registry.py)
同时注册可执行 Apprise 与 Matrix factory。
[create_matrix_session](../../src/relay_engine/application/matrix_runtime.py) 首次 send 才导入并创建
`NioMatrixSession`。factory、destination preflight、Runtime preflight 与历史 DLQ requeue
均不打开 crypto 或网络；缺失 state 的首次发送拒绝继续，不自动 provision。
调用者若供应 registry，必须提供所需 executable factory，不隐式回退。

## Encrypted-Only Delivery

当前依赖固定为 `matrix-nio[e2e]==0.26.0`、`vodozemac==0.10.0`、`peewee==3.19.0`、
`aiohttp==3.14.5`、`yarl==1.25.1`。SDK 和持久化适配在 infrastructure 内，
client 对外只暴露 text-only encrypted session 契约。
onboarding 的 SAS 依赖同版本的本地 fixed build，checkout commit 为
`f8de51fcc8432616d325a32e00fc0155d4d3c432`，包含已核验的 commitment/MAC 与 native emoji 修正。
版本号不足以证明实际安装含这些修正；原始未修补 `0.26.0` 未验证为等价，copied installation 也不会随 checkout 更新。
固定依赖不变，不安装、降级或加入协议 workaround。

Each serial send attempt follows these gates:

1. Open existing-only crypto state under its stable exclusive lock; verify schema, pickle and identity.
2. Require `whoami` to match the configured user/device and compare fresh remote own keys with local identity.
3. Full-sync and require `m.megolm.v1.aes-sha2`; reconcile joined members with the synced room roster.
4. Fresh-query the exact user set; authenticate complete original signed device JSON, both keys and supported algorithms.
5. Require active matching dual pins and verified SDK trust for every recipient except the exact sender device.
6. Create a fresh outbound Megolm session; share only to the authorized recipient set through Olm.
7. Require exact acknowledged sharing coverage, then permit one encrypted room send for the expected transaction/session.
8. Physically drain HTTP, close SQL and release the lock; discard the outbound Megolm session for this attempt.

exact sender device 的 keys 自动核对，其余包括同账号其他设备都要匹配的双 key pin 与 SDK trust，
可来自已完成的 onboarding SAS 或独立人工双指纹模式。
unknown、新增、changed、ignored、blacklisted、deleted 或不完整证据均阻止发送。
签名有效只认证 candidate，不授信。当前 SDK 跨用户同 device ID 字符串可能跳过 sharing，
尤其与 sender device ID 相同时；覆盖检查会 fail closed，不允许静默漏发。
安全的传统 `!opaque:server` 与 v12 `!` 加 43 位 Base64url room IDs 均受支持，
alias、URL、控制字符与路径注入被拒绝；不查询或管理 room version。

受控 transport 保持 TLS verification，关闭 redirects、隐式环境代理与 SDK/HTTP 隐藏 retry。
全局 SOCKS5 默认关闭，仅通过顶层 `network.proxy.enabled: true` 显式启用；启用后目标 DNS 统一远端解析，失败不回退直连；
配置、Apprise 限制与兼容边界见[代理指南](../network-proxy.md)。该设置不进入历史 routing snapshots 或 hash，
不改变 Matrix E2EE、设备 pins 与出口请求限制。
不允许明文 room mutation 或越权 key-sharing。device/one-time keys 在网络 upload 前持久化。
`timeout_seconds` 默认 `30`，`max_concurrency` 只能为 `1`，lease 必须严格满足
`delivery_lease_seconds > timeout_seconds + 5`，默认 lease `120`。
同步 SDK SQL 和 full-sync 处理可能超过异步 timeout，关闭必须等物理 drain；
grace 取消不是 hard kill，也不承诺硬 wall-clock 或 process-memory 上限。

身份、双指纹 pins 与 Olm state 持久保留，每次 attempt 的 Megolm session 则是新的。
transaction ID 由 durable delivery ID 稳定派生，只在同一设备、endpoint 和 server 缓存范围内减少重复。
进入 room send 后超时或断连可留下 `unknown`，远端也许已收到；仍是 at-least-once，
不是 exactly-once。不推断接收者已解密或已读。

## Onboarding And Run-Only Credentials

新增脚本面向**已有 MXID**，不注册账号：
`PYTHONPATH=src python3 scripts/matrix_onboard.py -c PATH [--credentials FILE] [--target-id ID] [--resume]`。
凭证默认 `runtime/matrix-onboard/credentials.json`，唯一 Matrix target 自动选择，多个时提示选择；
client 从 target 推导，没有 `--client-id`。`--help` 不读取配置、凭证或 SDK，也不访问网络。
nio HTTPS discovery 后先展示并明确确认 origin，再隐藏输入密码；login 禁用 crypto initialization，
返回的专用 device/token 和持久高熵 pickle key 先落盘，再输入既有 room 并授权 provision 唯一 engine store。
流程不自动 join/create、切换加密、test-send 或启动 Runtime，也不创建/打开 inbox。

bot 按精确 `(user_id, device_id)` 串行向各待核验设备发送 native Start，发起 direct-start emoji SAS；
接收端响应/接受，双方比较全部七个 emoji，一致后双方明确确认。范围覆盖 joined members 的全部
nondeleted devices，包括自己的 sibling devices，只排除精确 sender `(user_id, device_id)`；
仅 fresh 核对仍具备双 key pin 与 SDK trust 完整授权的设备可跳过 SAS。
用户确认须与真实完成的 native commitment/MAC、精确 transaction/peer/Ed25519、fresh signed Curve25519 绑定，
再在既有 SQLite 边界原子写入双 key pin 与 SDK trust；server-signed keys 本身只是 candidates。
ordinary production trust guard 与独立人工 `MatrixTrustProof` 语义不放宽，人工双指纹不是 onboarding fallback。
两个 native confirmation orders 均由同一 proof 约束，不能把发送成功、UI 输入或注入 store 当成协议完成；
自动发起不等于自动验证或授信。

凭证 schema version 为 `1`，阶段依次为 `login_pending`、`authenticated`、`provisioning`、`verifying`、`ready`。
只有 native completion 与最终 fresh signed room-device coverage 均通过，才发布 `ready`；
新增设备须补验证，changed keys 阻止完成。它不是登录成功、provider 健康、送达或持续 liveness 声明。
已有状态要求显式 `--resume`，精确字段与恢复操作见[运行手册](../matrix-e2ee-runbook.md#私有凭证与显式恢复)：

- `login_pending` 没有响应 credentials，远端 session 可能已创建；拒绝静默重登，须先由操作人员对账处理。
- `authenticated` 保留登录后可继续 room/provision；`provisioning` 只恢复完整既有 store，missing/partial/corrupt 不删除重建。
- `verifying` 保留完成的设备信任，只为缺失授权重做 SAS；`ready` 重验前先持久退回 `verifying`。
- 取消或意外错误不发布未完成的 ready，保留同一身份与进度，physical drain 后才释放文件/crypto 所有权。

JSON 不保存密码、私钥或 pins，不复制其他 SDK store；同一 token/device/pickle key 与唯一 crypto store 直接交给 engine。
凭证目录 `0700`、文件与锁 `0600`，校验 effective UID 并拒绝 symlinks/hardlinks。
原子替换凭证文件，稳定 sibling onboarding lock 位于 crypto 目录之外且不删除/替换；
crypto 仍只允许 `crypto.db`、`owner.lock`、WAL/SHM。JSON 与 SQLite 没有跨文件原子事务，不支持旧 crypto clone 恢复。

`run --matrix-credentials FILE` 仅接受 ready 与精确 target/client/crypto-path binding，
按既有环境引用名构造进程内 mapping，冲突 ambient values 或承载不同值的 aliases 均拒绝。
不修改 `os.environ`、YAML 或 historical snapshots；完整配置验证仍要求其他引用的环境名称和运行 secrets。
未给此 flag 时原有 environment-only 路径不变，手工 operator commands 也不消费该文件。

整体应用入口负责 credential lock、登录、设备验证、physical drain 与 ready 发布；
直接调用低层入口时，调用者仍须拥有 onboarding files，并在完整验证与 drain 后才发布 ready/释放锁：

| API | 结果与边界 |
| --- | --- |
| `application.matrix_onboarding.complete_matrix_onboarding(binding, credentials_path, prompts, *, resume=False)` | Await for retained `MatrixReady`; owns the credential lock through completion and durable publication. |
| `application.matrix_onboarding_login.login_matrix_onboarding(binding, files, prompts, *, resume=False)` | Await for `MatrixVerifying`, not ready. |
| `application.matrix_onboarding_verification.verify_matrix_onboarding(settings, room_id, prompts)` | Await for `MatrixVerificationReport` after fresh coverage; does not publish credential state. |
| `application.matrix_credentials.matrix_credentials_environment(config_path, credentials_path)` | Return a process-local `Mapping[str, str]` for run; does not mutate `os.environ`. |

## Operator And State Contracts

原有独立手工 CLI 为 `matrix provision / inspect / devices / trust / untrust`，完整 flags 与例子见
[运行手册](../matrix-e2ee-runbook.md)。此模式由操作人员提供专用 token/device，不执行 login/password/SAS，
也不替代 onboarding 完成。两种模式都不实现账号创建、OAuth、cross-signing、server key backup 或 Matrix backup/rekey/import。
不得复用已发布 E2EE keys 的 Element device 或复制其他 SDK 状态。

provision 先验证精确 `whoami` 与 fresh remote device absence，才在新空私有目录建 account。
只有显式 `--resume` 能在不确定 upload 后重用完整既有身份，不能重生 keys；
本地 `shared` 而远端身份丢失必须人工处理。`inspect` 的 shared marker 仅为本地 SDK 状态。
`devices` 只列 authenticated candidates，`trust` 必须独立核对完整未分组 Base64 Ed25519 与
Curve25519，不能盲抄 server query。active pin 变更须先离线 `untrust`，再 fresh 人工核验；
pin、SDK keys/trust 原子提交，失败回滚。`untrust` 幂等，但不能撤回已分享的历史 keys。

network commands 选择 client 与 target；offline `inspect/untrust` 只选择 client，
无需 room secret 或 HTTP，但仍解析该 client 的五个连接环境值，包括非空 token。
离线 token 可已撤销。无关 secrets、plugins 与 inbox 均不需要。
所有 operator commands 均不发送 room data 或 group keys，provision 仅可上传公共 device/one-time keys。
成功报告允许公共身份和指纹，不包含 homeserver 完整 URL、token、pickle key 或 payload。

应用 API 位于 [application/matrix_operations.py](../../src/relay_engine/application/matrix_operations.py)：

| API | 结果与执行方式 |
| --- | --- |
| `provision_matrix(selection, *, resume=False)` | Await for `MatrixIdentityReport`. |
| `inspect_matrix(selection)` | Synchronous offline `MatrixIdentityReport`. |
| `matrix_devices(selection)` | Await for `MatrixDevicesReport`. |
| `trust_matrix(selection, proof)` | Await for `MatrixDeviceReport`. |
| `untrust_matrix(selection, user_id, device_id)` | Synchronous offline `MatrixUntrustReport`. |

`selection` 为 `MatrixOperationSelection(config_path, client_id, target_id=None)`；
网络 API 要求 target，`proof` 为 `MatrixTrustProof(user_id, device_id, ed25519, curve25519)`。
这些短流程拥有各自的 state lock 与 cleanup，不启动 Runtime。

crypto 目录独立使用 `0700`，其 `crypto.db`、`owner.lock`、WAL/SHM 使用 `0600`，
绑定 Linux effective UID，不接受 symlinks/hardlinks 或其他文件。
稳定 lock 保持至 HTTP/SQL physical drain，`WAL + FULL`、SDK schema `2` 与 adapter version `1`
均受验证，未知格式 fail closed。维护前停 Runtime，锁忙不覆盖，不删除锁文件。

## Recovery Risks

**`db backup` 只备份 inbox，不备份 crypto。不能恢复旧 crypto-state backup 后沿用同一设备。**
即使 SQLite/schema/pickle 校验通过，合法旧状态回滚仍可能造成 Olm ratchet rollback/key reuse，
adapter 没有这种 rollback 的检测机制。旧副本仅用于取证或历史，不能自动恢复续跑。
保留当前 state 与持久高熵、至少 32 字符的 pickle key；丢失、损坏或回滚后须人工取得
新专用 device、新 state，并由接收方明确核验新发送身份，再建立本地接收 pins，不自动修复。

恢复 inbox 前停止/drain 全部 writers，使用 Online Backup 而不是 live `.db` copy，
保留**当前** crypto state，不能随 inbox 一同回滚。
禁止 stale clones、live path swaps、forks、不合作 writers、替换 `owner.lock` 或 reset 数据。
恢复及重试可能重复发送，必须对账。设备修正后的历史 DLQ 走既有 inspect/requeue，保留 IDs/history，
旧 requeued ID 为 no-op；requeue 不直接发送，但 live workers 可立即处理。

## Verification And Limits

当前组件证据范围是 Python `3.14.7/Linux`、合成 TLS loopback 与独立 nio receiver 的真实
Olm/Megolm 加解密，不是 live provider 或 UI 互通批准。可核对现有测试定义：

- [Source behavior](../../tests/sources/test_polymarket_top10.py) 与
  [boundaries](../../tests/sources/test_polymarket_boundaries.py)：有序 IDs、A-B-A、metadata 抑制与错误拒绝。
- [Durable checkpoint](../../tests/application/test_polymarket_checkpoint.py)：原子 intake 与持久 baseline。
- [CLI provision](../../tests/application/test_matrix_operator_provision.py)：专用身份、upload 不确定恢复与离线 inspect。
- [CLI device trust](../../tests/application/test_matrix_operator_devices.py) 与
  [rotation](../../tests/application/test_matrix_operator_rotation.py)：逐设备双 key、真实解密与撤销后再授权。
- [Session device gates](../../tests/infrastructure/test_matrix_session_devices.py)：未知、changed 与跨用户 ID 冲突拒绝。
- [Onboarding login resume](../../tests/application/test_matrix_onboarding_login_resume.py)：保留登录、显式恢复及重验前撤回 ready。
- [Native bot-initiated SAS](../../tests/application/test_matrix_onboarding_verification.py) 与
  [coverage](../../tests/application/test_matrix_onboarding_verification_coverage.py)：真实 direct-start 交换、本人其他设备与 fresh coverage。
- [Run-only credentials](../../tests/application/test_matrix_credentials_validation.py)：非 ready、绑定、ambient conflict 与 aliases 拒绝。

这些链接标明当前组件自测范围，不是此文档执行了这些测试或最终验收的证明。
legacy direct-start 在当前 Matrix 协议中已弃用，现有 direct-start 证据仅限合成 loopback。
native modern `request/ready/done` 不支持并会明确报错，
完整 legacy-only negotiation 与 live Element/account/provider 未验证，不承诺 UI 兼容或协议转换。
验证可区分跨用户相同 device ID，但不会解除 native delivery sharing 的碰撞限制，发送仍可 fail closed。
最终脚本 CLI tests/交互验收须由当次执行记录证明，不能从既有手工 trust 验收推定通过。
脚本的独立真实 PTY 与同一 store 加密交接入口是
[matrix_onboard_acceptance](../../tests/manual/matrix_onboard_acceptance.py)，
其安全报告保存在 `runtime/`；命令与证据边界见[运行手册](../matrix-e2ee-runbook.md#7-超时关闭与验收限制)。
整条 real-CLI 验收入口为 [polymarket_matrix_acceptance](../../tests/manual/polymarket_matrix_acceptance.py)，
精确源码与解包 wheel 命令见 [运行手册](../matrix-e2ee-runbook.md#7-超时关闭与验收限制)。
它核对 18 项限定场景、独立解密、持久化历史与实际子进程来源；最终全量 gates 和工件身份
仍须绑定当次实际执行记录，不从入口存在或本文链接推定 PASS。
没有本功能的 10k stress 结论，旧 Phase 8 的 PASS、负载结果与 candidate 批准不能继承。
既有记录中的公开 Gamma 只读 probe 为 connect timeout，没有获取数据；当时真实 Matrix credentials
缺失，未进行真实 login/send/trust。外部接受性验收待完成，其他 Python、平台和 UI 仍未验证。
