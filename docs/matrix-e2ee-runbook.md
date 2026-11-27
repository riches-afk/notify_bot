# Polymarket 与 Matrix E2EE 运行手册

此手册面向有 homeserver 授权的操作人员。独立的
[profile](../configs/polymarket-matrix.example.yaml) 按配置的正整数 `interval_seconds` 观察 Polymarket 榜单，
仅在有序 event IDs 变化时生成完整文本摘要，经所选 inbox 去重策略后投递到强制 E2EE 的 Matrix room。
它不是已准备好的 provider 配置，也没有启动即发的测试消息。
旧 [Apprise 配置](../configs/relay.example.yaml) 的 Telegram、飞书行为保持不变，
不因新增 Matrix client 而获得 E2EE。完整实现契约见
[设计决策](decisions/polymarket-matrix-e2ee.md)，通用启停与 inbox 运维见
[运行手册](operating-runbook.md)。

需要代理时，在操作 YAML 顶层显式设置 `network.proxy.enabled: true`，默认关闭，详见[全局 SOCKS5 指南](network-proxy.md)。
启用后，Matrix 发送、onboarding 与 `matrix provision/devices/trust` 使用同一代理；`matrix inspect/untrust`
保持离线且不要求代理凭证值，原有 Matrix 身份要求不变。代理失败不回退直连，E2EE 与设备 pins 不变。
启用全局代理时，仍启用的 Apprise 或其他不支持该策略的网络绑定会在 SQLite 与运行任务之前拒绝启动。

## 1. 先确认范围与存储

- 实际验证范围为 Python `3.14.7/Linux` 与合成 loopback 上的真实加密组件；
  Python `>=3.12` 是声明要求；当前环境未提供 Python `3.12`，其他解释器与平台未验证。
- 使用者须预先提供依赖。当前固定版本为 `matrix-nio[e2e]==0.26.0`、
  `vodozemac==0.10.0`、`peewee==3.19.0`、`aiohttp==3.14.5`、`yarl==1.25.1`，
  以 [pyproject.toml](../pyproject.toml) 为准，不在此提供安装或升级流程。
- SAS onboarding 依赖使用者提供的 `matrix-nio 0.26.0` 本地 fixed build，
  对应 checkout commit `f8de51fcc8432616d325a32e00fc0155d4d3c432`。
  版本号相同不证明补丁已包含，原始未修补 SDK 未验证为等价；copied installation 不会随 checkout 更新。
  TOFU 不执行 SAS，不依赖这些 SAS 互通修正。固定依赖版本不变，不提供安装、clone、降级、替换或协议 workaround；
  本地控制帧 wrapper 的边界见第 3 节。
- 示例显式设置 `storage.sqlite_path: ./runtime/relay.db` 作为 durable inbox；
  `crypto_store_path: ./runtime/matrix` 是另一个独立的加密状态目录。
  **两者均按工作目录解析，不按 YAML 文件目录解析。** 从仓库根目录执行全部源码命令，
  实际操作配置须确认选中的 inbox，而不是盲目复用旧示例数据库。
- 操作 YAML、日志、DB/sidecars、锁、备份及凭证都保存在 `runtime/` 下；tracked example 仍在 `configs/`。
  示例路径变更不会迁移既有操作配置或 persisted snapshots，也不改变默认值与历史 wire format。
  旧路径需由操作人员在停止/drain 后单独处理，不能因此重写历史 snapshot 或复制旧 crypto clone。
- inbox 父目录须私有、由运行进程的 Linux effective UID 拥有，并位于可靠本地 WAL 存储。
  crypto 目录必须为同一 effective UID 所有的 `0700` 目录，文件必须为 `0600`；
  不得有 symlink 路径或 hardlinked 文件。
- crypto 目录专用，只允许 `crypto.db`、稳定的 `owner.lock`、
  `crypto.db-wal`、`crypto.db-shm`。不要把凭证 JSON、onboarding lock、`.env`、日志或备份放进去。
  新建身份只接受空目录或新的私有目录；已有、部分写入或损坏的状态不能通过删除重建来处理。
- 状态使用 `WAL + FULL`。既有 crypto schema v1 保留 identity version `1` 与 SDK schema `2`，
  身份与 pickle 校验不变。新增 room-baseline 的 crypto schema v2 使用精确的 additive 格式，
  只由 onboarding 在持有同一个 `owner.lock` 时显式迁移；普通 store opens 不迁移。
  私有凭证的 `schema_version` 与 crypto schema 是两个独立版本，不得仅改 JSON 版本来转换。
  未知 schema 或身份不匹配会拒绝继续，不自动修复或重置密钥。
- E2EE 不等于本地整库加密：inbox 仍保存消息内容，crypto DB 的 metadata 也不是秘密容器。
  私钥/session pickles 由持久 pickle key 保护；目录权限、磁盘与备份访问控制仍不可省略。
- **永远不要 unlink 或替换 `owner.lock`。** 不支持 stale clones、live path swaps、
  owner forks 或不遵守锁的其他写入者。维护前停止并 drain Runtime 及其他状态使用者，
  等待进程退出；锁忙时命令失败，不覆盖、不抢锁。

## 2. 环境引用与只读检查

[.env.example](../.env.example) 只列名称，**程序不会自动加载 `.env` 文件**。
原有 environment-only 模式由进程环境或 secret manager 注入实际值；onboarding 模式由
`run --matrix-credentials FILE` 提供选中绑定的进程内 overlay。两者都不将秘密写入 YAML、日志或工单。

| 环境名称 | 实际运行含义 |
| --- | --- |
| `MATRIX_HOMESERVER` | 授权 homeserver 的 HTTPS origin，不带 API path、query 或 fragment。 |
| `MATRIX_USER_ID` | 与 token 对应的完整 Matrix user ID。 |
| `MATRIX_DEVICE_ID` | 此工具专用的 device ID，与 token 的 `whoami` 完全一致。 |
| `MATRIX_ACCESS_TOKEN` | 与专用 device 对应的 token，不能为空。 |
| `MATRIX_PICKLE_KEY` | 至少 32 字符的私有高熵密钥，须由 secret manager 或私有 onboarding 文件持续保留。 |
| `MATRIX_ROOM_ID` | 已获授权、发送者已加入且启用 Megolm 的 room ID，不是 Apprise URL。 |

不要每次启动生成新 pickle key；长度检查不能代替足够的熵。丢失或换错 key 会使既有状态不可用。
`destination` 必须原样保持 `{url_env: MATRIX_ROOM_ID}`，其中存的是环境变量名称。
其值接受安全的传统 `!opaque:server` room ID，以及 room version 12 的
`!` 后接 43 个 Base64url 字符的无域名格式；拒绝 alias、URL、控制字符和路径形式。
这只是 ID 格式支持，不是完整 room-version 管理功能，也不会自动创建、加入或开启 room 加密。

以下是唯一可直接使用 placeholder 的检查形式，从仓库根目录执行：

```bash
MATRIX_HOMESERVER=placeholder MATRIX_USER_ID=placeholder \
MATRIX_DEVICE_ID=placeholder MATRIX_ACCESS_TOKEN=placeholder \
MATRIX_PICKLE_KEY=placeholder MATRIX_ROOM_ID=placeholder \
PYTHONPATH=src python3 -m relay_engine config check -c configs/polymarket-matrix.example.yaml
```

`config check` 校验 YAML、schema、引用、环境名称存在性与 canonical snapshot，
不解析秘密值、不调用 adapter factory、不加载 Matrix SDK、不打开 inbox 或 crypto store，
也不访问网络；受信任的插件 Entry Points 仍可能被导入。
它不接受 `--matrix-credentials`，也不读取该文件；onboarding 不会替 `config check` 设置环境名称。
成功不证明 placeholder 是有效 homeserver、room、token 或 pickle key。
**绝不使用 placeholder 执行 `run` 或任何 Matrix provider 操作。**

以下命令均使用另行准备、已获授权的 `OPERATOR_CONFIG`，它是待替换的文件名，
应位于 `runtime/` 下，不是已提供的配置或 shell 环境变量赋值。`FILE`、`ID`、`RECEIVER`、`DEVICE`、`ED`、`CURVE` 与
`DEAD_LETTER_ID` 也是替换标记；文件名和参数按需引用。

## 3. 取得专用设备并 provision

### 控制台 login / resume

也可从 [notify_bot_ctrl 控制台](notify-bot-ctrl.md) 调用同一个 onboarding 流程。
先停止并 drain 使用当前 inbox/crypto state 的 Runtime，再从固定 workspace 执行：

```bash
PYTHONPATH=src python3 -m relay_engine.cli_ctrl matrix login -c OPERATOR_CONFIG \
  --credentials runtime/matrix-onboard/credentials.json
PYTHONPATH=src python3 -m relay_engine.cli_ctrl matrix resume -c OPERATOR_CONFIG \
  --matrix-credentials runtime/matrix-onboard/credentials.json
```

两条命令分别表示新登录或显式恢复，不是一组自动重放步骤。控制台 alias 要求本条命令
显式提供 `--credentials` 或 `--matrix-credentials` 输出；外层或已选 run 凭证不充当隐式输出。
可选 target 仍由 `--target-id` 指定，没有 onboarding `--client-id`。既有 `--trust-mode`、
`--resume --migrate-tofu` 与所有 SAS/TOFU 校验原样保留，下面的脚本入口继续可用。

REPL 先释放 prompt renderer、恢复 canonical terminal，再交给原有隐藏密码输入；
密码不进入命令 argv 或 history。取消和失败等待 physical drain 后回到可用提示符，
不自动重登。成功只保存输出文件引用并更新当前会话选择，不复制 token、pickle key 或 crypto state。
后续 controller `run`/`start`/`config preflight` 可使用该选择；普通 `config check`、cold reads
不消费它。`reload` 继续沿用 active launch 的记录绑定，只有本条 reload 的显式参数可覆盖。
控制台不改变 identity/trust/backup 格式，也不把 TOFU 或人工 trust 当作 SAS fallback。

### 交互式 onboarding

已有账号与已加入、启用 Megolm 的 room 才能使用此流程，不注册账号。先停止并 drain Runtime
及其他 crypto state 使用者，在 POSIX 交互终端执行：

```bash
PYTHONPATH=src python3 scripts/matrix_onboard.py --help
PYTHONPATH=src python3 scripts/matrix_onboard.py -c OPERATOR_CONFIG
```

常用参数形式为 `-c PATH [--credentials FILE] [--target-id ID] [--trust-mode {sas,tofu}] [--resume [--migrate-tofu]]`。
新状态省略 `--trust-mode` 时默认 SAS；首次全 room TOFU 必须显式选择 `--trust-mode tofu`。
恢复时省略模式参数遵循已保存版本，v1 为 SAS，v2 为 TOFU；显式模式不符在修改凭证或访问网络前拒绝，不能自动转换。
`--resume --migrate-tofu` 是唯一显式 v1 到 v2 转换；不提供 TOFU 到 SAS 转换，也不在 SAS 失败后转为 TOFU。
`--migrate-tofu` 单独使用或与 `--trust-mode sas` 同用均为 exit `2` 的用法错误，转换步骤见下文。
`--credentials` 默认 `runtime/matrix-onboard/credentials.json`；只有一个可选 Matrix target 时自动选择，
多个时提示选择，也可显式给 `--target-id matrix_room`。client 从 target 推导，**没有 `--client-id`**。
`--help` 是 cold help，不读取配置或凭证、不加载 SDK、不请求网络。

1. 输入现有完整 MXID，不是新账号名。nio discovery 解析 HTTPS homeserver，展示实际 origin；
   操作人员明确同意后才检查 password flow 并隐藏输入密码。无 password flow 不会改走 OAuth 或注册。
2. 登录创建新的专用 `relay-engine` device，登录 client 关闭 crypto initialization，
   不预建另一套 SDK crypto account。密码不持久化；响应 token/device 与高熵 pickle key
   先保存为 `authenticated`，再提示输入既有 room ID，并按 engine 的授权检查 provision 唯一 crypto store。
3. 保持 TLS 校验，用 `whoami` 核对精确发送者 user/device，确认发送者已加入且 room 启用 Megolm，
   再完整查询 joined members 与 fresh 原始 signed device keys，校验签名、身份和两把公钥。
   两种模式都覆盖所有未删除的 joined member devices，包括本人其他设备；
   只排除精确的发送端 `(user_id, device_id)`，不按 device ID 字符串批量排除。

**SAS 模式，`--trust-mode sas`，新状态默认值：**

1. fresh 核对仍有效的既有双 key pins 与 SDK trust 授权可复用，包括 legacy/no-row store 中合法的人工本地 pins；
   v1 本身不证明这些 pins 来自 native SAS。pins 为 store-global，public SAS session 入口在 client authentication 前、
   每次 coverage 在 peer I/O 前，均拒绝同一 store 任意 room 的已持久化 TOFU row，不只检查当前 room。
   TOFU 授权不能重解释为 native proof，选择参数本身也不是证明。
   其余待核验设备按精确 `(user_id, device_id)` 串行处理，
   本工具逐个发送带毫秒时间戳、声明 `m.sas.v1` 的 to-device Request，等待同一 user/device/transaction
   的 Ready 也包含 `m.sas.v1` 后才进入 native SAS。bot 可以是 native initiator 或 responder；
   同时 Start 时保留 `(user_id, device_id)` 字典序较小方的 Start，已经冻结的交换不能被后来的 Start 替换。
   双方比较全部七个 emoji，只有一致才由双方明确确认。
2. 本地确认或 Start 发送成功不是成功凭据。须等 native commitment/MAC 校验完成、`Sas.verified` 成立，
   且精确 transaction/peer/Ed25519 与 fresh signed Curve25519 关联成功，
   才原子保存该设备的双 key pin 与 SDK trust。
   server 返回的 signed keys 只是 candidates，任何发送成功也不能替代 native SAS 与明确人工比对。
   native completion 后还须发送 Done 并等待该 peer/transaction 的 Done；这是独立的流程阶段，Done 本身不授信。
3. 最后重新核对 fresh signed room-device coverage；新增设备须完成核验，变更 keys 会阻止完成。
   只有待核验流程、全部覆盖检查与 physical drain 完成后才发布 `ready`；发送时仍执行独立的实时检查。

自动发起不等于自动验证或授信。
Request/Ready/Done 由本地 wrapper 处理，Start/Accept/Key/MAC 仍使用已 provision 的 fixed build native SDK crypto，
不修改该 crypto，也不表示 upstream nio 已原生实现 modern verification framework。
没有 legacy direct-start fallback、QR、in-room verification、cross-signing、key backup 或人工 trust fallback。
Matrix 对 same-user to-device 与 cross-user 优先 in-room 的建议是 SHOULD，不是 MUST；
当前产品只实现 exact to-device/device-key SAS，不实现 in-room/cross-signing。
增加控制帧不证明所有跨账号 Element X 场景可用；live Element X `26.09.1`、实际 account/provider 与其他平台未验收。
Web 客户端已有的 trust/cross-signing 不会自动传给专用 Python `relay-engine` device/store。

**TOFU 模式，显式 `--trust-mode tofu`：**

1. 首次完整 signed 观察自动信任所有当前 joined-member devices，不发送 Request/Start，
   不比对 emoji，也不等待任何接收端确认。
2. 为该 room 一次性冻结 joined-user roster，包括完整 query 明确返回空设备 map 的 joined users，
   以及接收设备精确的 `(user_id, device_id, Ed25519, Curve25519)` baseline。
   baseline、双 key pins 与 SDK trust 必须在同一个 crypto SQLite 事务中原子提交，
   提交前凭证阶段一直是 `provisioning`，不能先写成 `verifying`。
3. baseline 提交后进入 `verifying`，第二次 fresh 完整观察须严格匹配同一 roster、设备和双 keys，
   重验与 HTTP、SDK/SQL physical drain 完成后才发布 `ready`。
   新增或移除成员/设备、keys 变化均失败，不把变化重新吸收进 baseline。

**TOFU 是本地一次性首次使用信任，不是 SAS、cross-signing 或远端相互身份认证。**
TLS、`whoami` 和 signed keys 检查不能证明首次观察中的接收者就是预期的人。
若首次成员/设备识别有误，或首次观察受到中间人攻击，错误 keys 可能直接被授信并固定下来；
此模式没有独立可信渠道比对来消除这项首次信任风险。
一旦 baseline 提交，`--resume`、重启与 Runtime 都不能扩充、替换或重新初始化它。
成员或设备增减、任一 key 变化都会阻止恢复或后续分享/发送；新成员即使已在其他 room 获得 pins，
也不属于本 room 的冻结 roster。发送时检查的边界与失败处理见第 5 节。

两种模式都不注册账号、自动 join/create room、开启或切换加密、test-send，
不发送 room data/group keys，也不启动 Runtime 或创建/打开 inbox。
登录成功、origin 确认或已有部分 pins 均不等于完成；`ready` 也不证明 provider 健康、送达或持续在线。
跨用户相同 device ID 可在验证时按完整身份区分，但 native delivery sharing 的碰撞限制仍然存在，
因此完成验证不保证这种配置可以发送，须保留后文的 fail-closed 限制。

SAS 组件失败时可核对安全的 `Verification [reason] phase=... origin=... cancel_code=...`：
`phase` 标明 Ready、native SAS 或 Done 所处阶段，`origin` 区分 `local`/`peer`，
`cancel_code` 仅输出 allowlisted Matrix code 或 `none`。本地 `timeout` 不等于对端取消；
只有实际收到绑定 flow 的 peer Cancel 才报告 `peer_canceled`，malformed control 可报告 `protocol_canceled`，不等于收到 Cancel。
其他 Matrix/网络失败仍可能报告安全的 `Matrix [category]`。
客户端没弹出提示不能证明 peer 已取消，也不表示会自动切换协议。
排错只使用这些安全诊断，不分享 raw SDK logs、凭证、完整 URL 或 payload。
TOFU 不执行这些 SAS 阶段。控制台 sender/ready 文案描述 retained/selected mode 的信任与 fresh validation，
不宣称所有流程都做 SAS；`prepare_device()` 与 `compare_emoji()` 提示只用于 SAS 的待核验设备。

### 私有凭证与显式恢复

私有凭证以版本编码模式：SAS 使用 `schema_version: 1`，一次性 TOFU 使用 `schema_version: 2`，
不增加 schema 3 或模式字段。保留的字段为 `phase`、`client_id`、`target_id`、`homeserver`、
`user_id`、`device_id`、`access_token`、`pickle_key`、`room_id`、`crypto_store_path`。
它不保存密码、私钥或 pins，也不替代 `crypto.db`。始终保留同一个 token/device、高熵 pickle key
和同一份 engine crypto store，不复制其他 SDK store，也不恢复旧 crypto clone。
成功后保留专用 session，不 logout；关闭连接不等于撤销 token。

已有 `schema_version: 1` ready 文件保留既有 SAS/manual `run` 策略；普通 `--resume` 不转换模式，
不指定模式时继续 SAS。v2 普通恢复继续 TOFU。显式模式与版本不符在修改凭证或访问网络前拒绝。
显式 v1 到 v2 转换只使用 `--resume --migrate-tofu`，可同时显式选择 `--trust-mode tofu`；
与 `--trust-mode sas` 同用或单独给 `--migrate-tofu` 均为 exit `2` 的用法错误。
转换必须保留原 target/client、room、连接值、专用 user/device、token、pickle key 与同一 crypto store，
不重新登录、不重置 keys、不撤销合法 pins；由 onboarding 在 `owner.lock` 下显式迁移 crypto schema，
只允许首次显式建立一次 baseline。v1 `ready` 在转换时先退回 v2 `provisioning`，
不再授权按旧 ready 启动；`login_pending` 的不确定登录不能转换后静默重登。
已有 v2 再给转换参数按普通 TOFU 恢复处理，不重新执行 v1 转换或退回 `provisioning`，已有 baseline 必须原样验证。
不提供 TOFU 到 SAS 转换；把模式 flag 或 JSON 版本改为 SAS 不能把 TOFU 授权变成 native proof，
同一 store 任意 room 已有 TOFU row 时 SAS session/coverage guard 都拒绝，不能借此绕过冻结 roster。

对保留的 v1 文件显式转换，仍使用原配置、凭证路径和 target：

```bash
PYTHONPATH=src python3 scripts/matrix_onboard.py -c OPERATOR_CONFIG \
  --credentials runtime/matrix-onboard/credentials.json --resume --migrate-tofu
```

凭证父目录为 effective UID 所有的 `0700`，凭证及锁为 `0600`，拒绝 symlinks/hardlinks。
凭证通过原子文件替换写入；默认文件的稳定 sibling lock 为 `.credentials.json.onboarding.lock`，
自定义文件名时仍在凭证同目录生成对应锁。两者都在 crypto 目录之外，永远不要删除或替换锁。
JSON 与 crypto SQLite **没有跨文件原子事务**，
恢复依赖已保存阶段与身份，不是两个文件的同步回滚。

已有状态只接受显式恢复，使用原配置、原凭证路径及相同 target：

```bash
PYTHONPATH=src python3 scripts/matrix_onboard.py -c OPERATOR_CONFIG \
  --credentials runtime/matrix-onboard/credentials.json --resume
```

从另一 checkout 选择源码时，仍须保留原操作工作目录和同一配置、凭证及 crypto 路径，
并显式选对脚本与 `PYTHONPATH`。相对 storage/crypto 路径按工作目录解析，不随 YAML 或源码目录移动；
不得新建、复制或删除 crypto state 来迁就 checkout 切换。

| 已保存阶段 | 恢复边界 |
| --- | --- |
| `login_pending` | 没有响应 token/device，远端却可能已创建 session；脚本拒绝静默重登。先由操作人员在授权 homeserver 对账处理远端 session，不删除文件后盲目重试。 |
| `authenticated` | 保留登录与 pickle key；可继续 room 输入及首次 provision，不再登录。 |
| `provisioning` | 只恢复完整的既有 crypto store；missing/partial/corrupt 或 wrong-key 均失败。v2 首次 baseline 尚未提交时，只能在该阶段完成一次原子初始化；若 baseline 已提交而 JSON 尚未推进，只验证既有 baseline，不重建或扩充。 |
| `verifying` | v1 SAS 复用同一身份，fresh 重验既有合法双 pins/SDK trust，不额外证明其 native 来源；仍缺授权的 peer 使用新 nonce 的 Request/Ready/SAS/Done flow，并重验 coverage。store 中任意 TOFU row 均阻止 SAS。v2 TOFU 必须已有 baseline，否则失败；只验证冻结 roster、设备、双 keys 和既有授权，不补录新设备。 |
| `ready` | 两种模式都在网络重验前先持久退回 `verifying`，重验与 physical drain 完成后才能再次发布 `ready`。v2 缺失 baseline 时失败，不能重新学习。 |

SAS 恢复不持久化或重放旧 handshake transaction IDs。合法 native trust 已持久化后，
Done 缺失、格式错误、迟到或流程中断不会撤销这些 pins，也不会让失败的本次流程发布 `ready`；
新的 `--resume` 可在 fresh 重验后复用有效授权，不等待旧 Done，changed keys 仍 fail closed。

拒绝、取消或意外错误不会把未完成流程标为 `ready`；保留已落盘的身份与进度，
等待 terminal、HTTP、SDK/SQL physical drain 后才释放所有权。不要强杀后删除状态或换身份重跑。
cleanup 的意外 fatal error 不得被取消或预期 Matrix 错误掩盖；已有首个 fatal 保持其身份。
以上 TOFU baseline 恢复规则适用于 v2；v1 的兼容读取不授权按此表自动建立 TOFU baseline。

### 独立手工 provision 模式

以下是原有 environment-only/manual operator 模式，供 TOFU rooms 之外的独立手工运维使用，
不是 onboarding 的 fallback 或完成替代方式，也不能扩充冻结 TOFU roster。
账号、token 和 device 由操作人员通过授权 homeserver 的登录或设备流程取得；
`matrix provision` 本身不 login 或执行 SAS。各模式都不做 cross-signing 或 server key backup。
**不要复用已经由 Element 或其他客户端发布过 E2EE keys 的 device token，
不要从其他 SDK 复制 crypto state。** 为此发送端使用唯一、专用的 device ID。

先准备私有存储与持久 secret，然后在 Runtime 未运行时显式 provision：

```bash
PYTHONPATH=src python3 -m relay_engine matrix provision -c OPERATOR_CONFIG \
  --client-id matrix --target-id matrix_room
PYTHONPATH=src python3 -m relay_engine matrix inspect -c OPERATOR_CONFIG --client-id matrix
```

新 provision 先用 `whoami` 核对精确 user/device，再 fresh query 证明该远端 device
尚无已发布 keys，才在空的新目录创建本地 account。远端已有 keys 时拒绝创建；
不能靠清空目录、删除远端 keys 或重跑普通 provision 绕过。
provision 可以上传本设备的公共 device keys 与 one-time keys，**不会发送 room data 或分享 group keys**。

上传可能已完成但响应丢失。仅当本地是**完整的既有身份**，且原连接、device 和 pickle key
保持一致时，才用下面的显式恢复继续核对远端 absence 或完全匹配的身份：

```bash
PYTHONPATH=src python3 -m relay_engine matrix provision -c OPERATOR_CONFIG \
  --client-id matrix --target-id matrix_room --resume
```

`--resume` 用于不确定 key upload 后复用同一身份，不生成替代 keys，
不修复 missing、partial、corrupt 或 wrong-key 状态。
完整 `unshared` 身份可以按核验结果继续上传；若本地已经 `shared`，远端却缺失该身份，
必须人工恢复，不能自动重发或重新创建同一身份。
`inspect` 的 `state: shared/unshared` 只是本地 SDK account marker，**不是 provider 健康或送达证明**。

## 4. 查询 candidate，独立核对两把公钥

本节只适用于 TOFU rooms 之外的独立人工双指纹模式，不作为 TOFU onboarding 的替代完成流程。
手工 `trust` 不会扩充冻结的 room roster，也不能使与 baseline 不同的替换 keys 合法。

发送者须已加入获授权的加密 room。先查询当前成员的 signed device candidates：

```bash
PYTHONPATH=src python3 -m relay_engine matrix devices -c OPERATOR_CONFIG \
  --client-id matrix --target-id matrix_room
```

输出中的 `user_id`、`device_id`、`ed25519`、`curve25519` 是公共身份信息。
`pin`、`sdk_trust`、`authorized` 说明本地授权状况；`devices` 只认证 candidate，
**查询成功不代表设备已获信任**，也不会因为查询结果自动授信。

操作人员必须通过独立可信渠道，与接收设备所有者核对完整 user/device，
并分别核对**完整、未分组的 Base64 Ed25519 和 Curve25519 公钥**。
不是仅核对缩写、显示名或一把 key。不要把 server query 的两列原样复制后当成独立核验，
也不要写 `trust all`、`--yes` 或自动批量授信脚本。
此手工命令不执行 SAS/cross-signing；若接收端界面不能可靠提供两把完整公钥，
应另行建立可信核对方法，不声称该 UI 已经互通。

仅对已独立确认的一个 device 执行：

```bash
PYTHONPATH=src python3 -m relay_engine matrix trust -c OPERATOR_CONFIG \
  --client-id matrix --target-id matrix_room --user-id RECEIVER --device-id DEVICE \
  --ed25519 ED --curve25519 CURVE
```

`trust` 会重新观察并要求两把 keys 精确匹配，再原子提交双指纹 pin、SDK device keys
与 verification；失败时回滚信任变更。所有接收设备均需逐一核验，包括**发送者账号的其他设备**。
精确的发送端自身 `(user_id, device_id)` 则自动与本地身份核对，不接受手工 pin。
因此 `devices` 自身那一行的 `authorized: false` 不表示应给自己执行 `trust`。

unknown、新增、指纹变化、ignored、blacklisted、deleted 或证据不完整的设备都会阻止发送，
不会被跳过后继续。当前 SDK 还存在跨用户相同 device ID 字符串的 sharing 限制，
尤其与发送端 device ID 相同的接收设备会导致覆盖不全并 fail closed。
选用唯一专用 device IDs，不得静默忽略冲突设备。

## 5. 启动、观察与维护

onboarding 已发布 `ready` 后，显式使用它保留的身份和 crypto store：

```bash
PYTHONPATH=src python3 -m relay_engine run -c OPERATOR_CONFIG \
  --matrix-credentials runtime/matrix-onboard/credentials.json
```

`--matrix-credentials FILE` 只属于 `run`，仅接受 ready 文件；要求选中 target/client 与配置的
crypto path 精确绑定。六个值通过配置已有环境引用名称进入进程内 mapping，
与 ambient environment 冲突或同一引用名承载不同值时拒绝，不静默覆盖。
不修改 `os.environ`、YAML 或 secret-free historical snapshots，也不打开另一套 crypto store。
仍执行完整配置验证，无关来源/目标/代理引用的环境名称及实际运行 secrets 仍须单独提供。
v2 文件还携带进程内的 required-room intent，经默认 Runtime/session factory 绑定到同一连接、
规范化 crypto path 与精确 room；它不是新增 YAML 或环境字段，也不进入 snapshots。
v1 SAS/manual 文件保留既有逐设备授权策略，不自动增加 TOFU required-room intent；
但 store 中任何已存在的 room baseline 仍须执行，不能通过旧凭证或模式选择绕过。
原 mapping-only API 保留；注入 `session_factory` 的调用签名不变，默认绑定不向它追加 kwargs，
不能把自定义 factory 的执行视为默认工厂 required-room 检查的证据。

原有 environment-only 路径保持有效：准备真实环境值、provision 与所有接收设备 pins 后执行：

```bash
PYTHONPATH=src python3 -m relay_engine config check -c OPERATOR_CONFIG
PYTHONPATH=src python3 -m relay_engine run -c OPERATOR_CONFIG
```

默认 registry 已连接 `polymarket_top10` 与独立的 `matrix_e2ee`。factory、Runtime preflight
和 DLQ requeue preflight 不打开 crypto store；首次发送才进入 SDK session。
没有事先 provision 的 store 会在发送时 fail closed，而不是自动建 keys 或降级到 Apprise/明文。
对 TOFU room，Runtime 在任何 group-key sharing 以及 room send 之前，
都必须用 fresh 观察严格核对冻结 joined-user roster、完整设备集合与两把 keys，并检查当前授权。
成员/设备新增或移除、key 变化、required baseline 缺失或格式损坏均不能被自动修复或授信；
即使新 joined member 的设备已经 pin，也不能因此加入本 room。
这些信任检查失败时，不分享 group keys、不写 room，该 delivery 以 `send_permanent` 进入 DLQ，
不会因此终止 Runtime；其他工作继续运行。
已冻结的 TOFU room 可以包含无设备的 joined user，但 fresh query 必须完整覆盖 roster，
并为该 user 明确返回空 map。缺失 user、query failures 或签名错误仍被拒绝；
无 baseline 的普通 manual room 保留原有每个 user 必须有设备的策略。
无 baseline 的 v1 SAS room 同样保留原有 Runtime 逐设备授权策略，不在发送时自动执行 SAS 或 TOFU。
不要通过反复 requeue、手工 retrust 或重新执行 onboarding 来接受变更后的 baseline。
这些是分享/发送时的观察，不是即时成员监控，也不能消除观察与网络操作之间的 TOCTOU 窗口。
客户端只发送文本；`timeout_seconds` 默认 `30`，`max_concurrency` 必须为 `1`，且
`workers.delivery_lease_seconds` 必须严格大于 `timeout_seconds + 5`，示例为 `120`。

**每次启动后，首轮来源轮询等待完整的 `interval_seconds`**，不是整点触发、立即 fetch/test-send 或历史补采。
该间隔可配置为正整数，示例显式使用 `3600` 秒；省略时采用通用 `SourceConfig` 默认值 `60` 秒。
已持久化的 pending deliveries 仍可先被 workers 处理，不能把等待首轮采集当成禁发窗口。
来源只比较榜单有序 IDs；列表不变或 title、volume 等 metadata 单独变化不会产生事件。
成员或顺序变化生成整个摘要，空榜与不足十条的有效列表也支持。
`dedup.mode` 默认且推荐为 `external_id`，其 revision 可保留 A-B-A 的再次出现；
显式选择 `content_window` 时必须提供正整数 `dedup.window_seconds`。
这是按接收时间固定桶的弱去重：同桶内 A-B-A 的第二次相同 A 摘要可能被抑制，但 checkpoint 仍推进；
跨桶不保证去重，切换策略也不重算已有 stored rows 的 dedup keys。
这里 Polymarket 的榜单 baseline 表示 intake 已成功提交，**不表示一定插入新事件或 Matrix 已确认收取**；
它不是 TOFU room 信任 baseline。发送失败走既有 retry/DLQ，不要清榜单 baseline 或重建 inbox 来强制重发。
不保证每个 interval 都有通知，也不证明所选间隔符合上游速率限制。配置边界见[校验指南](configuration-validation.md)。

另开终端观察时可用：

```bash
PYTHONPATH=src python3 -m relay_engine status -c OPERATOR_CONFIG
PYTHONPATH=src python3 -m relay_engine health -c OPERATOR_CONFIG
PYTHONPATH=src python3 -m relay_engine queue list -c OPERATOR_CONFIG --limit 50 --status retry
PYTHONPATH=src python3 -m relay_engine dlq list -c OPERATOR_CONFIG --limit 50
```

这些 inbox cold reads 不要求 Matrix secrets/SDK 或 onboarding 文件；`health` 只是近期 Runtime 观测与 DB probe，
不是 homeserver 健康、消息解密或接收者已读检查。
每次实际发送都新建 Megolm session，持久保留本地身份、pins 与 Olm state。
稳定 delivery transaction ID 只在**同一设备、同一 endpoint 与 server 去重缓存范围内**减少重复。
at-least-once 投递中，`unknown` 可能已经送达，重试仍可能重复，不保证 exactly-once。

Matrix 五类运维操作的依赖与副作用不同：

| 操作 | 所需选择与环境 | 副作用边界 |
| --- | --- | --- |
| `provision` | `--client-id`、`--target-id`，该 client 的五个连接值及 room 值 | 新身份创建或显式 resume；可上传公共 device/one-time keys。 |
| `devices` | 同上 | 网络认证与 candidate 查询，不授信。 |
| `trust` | 同上，加 user/device 与两把完整公钥 | fresh 网络核验，提交一个本地 pin。 |
| `inspect` | 仅 `--client-id` 与该 client 的五个连接值 | 离线查看本地公共身份，无 room secret、无 HTTP。 |
| `untrust` | 同上，加 user/device | 离线撤销本地 pin，无 room secret、无 HTTP。 |

离线不等于无需环境：`inspect/untrust` 仍需合法 homeserver、user/device、正确 pickle key，
以及非空 access token；token 可以已撤销，因为不会请求网络。
五类操作不要求无关 secrets、插件发现或 inbox，也不发送 room data 或分享 group keys。
成功报告可含公共指纹；不输出完整 homeserver URL、token、pickle key 或 payload。
已知失败返回 exit `1` 与安全 `category`，成功 exit `0`，用法错误 exit `2`。

### 指纹变化或撤销

以下是 TOFU rooms 之外独立人工双指纹模式的维护步骤，不是 onboarding 的补验证或完成方式；
TOFU onboarding 中断按第 3 节显式 `--resume` 处理，但恢复只核对既有 baseline。
TOFU room 的成员/设备或 baseline keys 变化不能用 `untrust` 后 `trust` 来放行，
撤销、重信任或旧 v1 凭证也不能绕过已冻结的 room baseline。

维护前停止并 drain Runtime，确保锁所有者已退出。不要尝试直接信任替换后的 active pin：

```bash
PYTHONPATH=src python3 -m relay_engine matrix untrust -c OPERATOR_CONFIG \
  --client-id matrix --user-id RECEIVER --device-id DEVICE
PYTHONPATH=src python3 -m relay_engine matrix devices -c OPERATOR_CONFIG \
  --client-id matrix --target-id matrix_room
```

`untrust` 幂等，远端设备缺失或本地原本没有 pin 也可执行。
它不能收回以前已经分享的历史 group keys。
重新独立核对双方完整公钥后，再按第 4 节执行 `trust`；后台查询不能替换 active pin。
确认设备问题已解决，再检查并受控重投原 DLQ：

```bash
PYTHONPATH=src python3 -m relay_engine dlq show -c OPERATOR_CONFIG DEAD_LETTER_ID
PYTHONPATH=src python3 -m relay_engine dlq requeue -c OPERATOR_CONFIG DEAD_LETTER_ID
```

requeue 保留原 IDs 与历史，只重置 retry cycle；旧的已 requeue ID 永久 no-op。
requeue 自身不发送，但运行中的 workers 可以立即处理。需要人工放行窗口时保持 Runtime 停止。

## 6. 备份与恢复的硬边界

**inbox CLI backup 不备份 crypto store。恢复旧 crypto-state backup 后继续使用同一设备是不安全的。**
Olm ratchet rollback 与 key reuse 的风险不能靠文件完整性检查解决，
本 adapter **不能检测一个结构合法但已经回滚的旧状态**。

- 分别保护当前 crypto state 与持久 pickle key；secret manager 与私有状态不能因重启或部署被替换。
  onboarding 模式还须保留当前凭证文件中的同一 token/device 与 pickle key，但该 JSON 不是 crypto backup。
  保存的旧 crypto 副本只能用于获准取证或历史用途，不能作为同设备自动续跑备份。
- 丢失、损坏或回滚过的 crypto state 必须人工恢复：取得新的专用 device，使用新的 state，
  重新 provision，并让接收方明确核验和信任新发送身份，再重新核验本地接收设备 pins。
  这不是删除旧文件后用原 token 重建，也不是把其他 SDK 的 store 导入。
- 未实现 Matrix backup、rekey 或 import 命令。不要自行编造恢复命令，
  不要恢复旧 Olm state、复制 live `crypto.db` 或启动旧 state clone。
- inbox 备份仍用 `db backup` 的 SQLite Online Backup，不能单独复制 live `.db`。
  按[通用恢复流程](operating-runbook.md#8-恢复检查清单)停止并 drain **全部**写入者后，
  选择恢复 inbox；必须保留**当前** crypto state 与 pickle key，不把它们回滚到 inbox 备份时刻。
  恢复后的原 pending IDs 需实际续跑核验，可能重复的远端发送须人工对账。
- 任何恢复都不能 reset 数据、删除或替换 `owner.lock`、换动 live path，或同时运行新旧 writer。
  恢复旧 inbox 的回退流程也不授权回滚 crypto state。

## 7. 超时、关闭与验收限制

Ctrl-C 或 `SIGTERM` 请求停机后，等待物理 drain 和进程退出。
默认 grace `30` 秒只请求取消，不是强制 kill；同步 SDK SQL/full sync 可能阻塞事件循环，
超过 timeout 或 grace。锁保留至 HTTP、SQL 与其他工作实际结束。
这些设置不承诺硬 wall-clock deadline 或 process-memory 上限。
仅 SAS 的 Ready wait 与 peer Done wait 当前各为 `30` 秒，native SAS timers 仍由 SDK 控制；
这些限额到期请求取消并等待 physical drain，不是整个流程或退出时间的硬 wall-clock 保证。

各验收入口覆盖不同范围，入口存在不等于本次执行通过；SAS、TOFU 与 manual trust 的结果不能相互替代。
组件定义见[实现与证据边界](decisions/polymarket-matrix-e2ee.md#verification-and-limits)，
完整命令与 focused tests 分类见[测试手册](../tests/manual/README.md#matrix-onboarding-pty-acceptance)。

### Modern SAS 组件与 PTY helpers

现有 [handshake](../tests/application/test_matrix_onboarding_modern_handshake.py)、
[native roles](../tests/application/test_matrix_onboarding_modern_roles.py)、
[binding](../tests/application/test_matrix_onboarding_modern_binding.py)、
[controls](../tests/application/test_matrix_onboarding_modern_controls.py) 与
[resume](../tests/application/test_matrix_onboarding_modern_resume.py) 定义现代 SAS 的限定组件检查。
[matrix_onboard_sas_flows.py](../tests/manual/matrix_onboard_sas_flows.py) 提供真实 PTY helpers
`complete_native()` 与 `interrupted_sas_resume()`；目前没有独立 SAS acceptance runner，不能把下面 TOFU 命令称为 SAS 验收。
[CLI mode tests](../tests/unit/test_matrix_onboard_cli_modes.py) 驱动真实脚本与这些 helpers，定义新状态省略模式时默认 SAS、
显式两种模式、按版本恢复及冲突拒绝的检查；[mode assurance](../tests/application/test_matrix_onboarding_mode_assurance.py)
另行检查 store-global TOFU guard。这些测试定义不等于完整仓库 gates 或最终验收已通过。
peer fixtures 手工适配控制帧，密码学交换仍由未改动的 provisioned native SDK 完成；这不是真实 Element X UI 证据。

### TOFU onboarding 与同一 store 交接

[matrix_onboard_acceptance](../tests/manual/matrix_onboard_acceptance.py) 通过真实 PTY 驱动脚本，
检查隐藏密码、保留登录、无 SAS traffic、首次全 room 自动授信，包括发送者账号的 sibling device。
它覆盖 baseline 提交前后的中断、`provisioning`/`verifying` 恢复、重复 ready resume，
以及显式 TOFU 与 v1 版本冲突时拒绝、显式转换保留身份。onboarding 自身无 room send、无 inbox DB。
随后 runner 单独显式调用真实 engine Client factory，让两个 native peers 解密，
并核对同一 sender、凭证和 crypto DB inode；这不是 onboarding test-send，也不是默认 Runtime/DLQ 验收。

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src:. python3 -m tests.manual.matrix_onboard_acceptance
```

### TOFU 默认 Runtime 与 DLQ

[matrix_tofu_runtime_acceptance](../tests/manual/matrix_tofu_runtime_acceptance.py) 单独运行真实默认
`run --matrix-credentials` CLI，而不是注入 session factory。它检查 v2 required baseline 缺失时
`send_permanent` DLQ 且零 shares/room writes；有效 baseline 包含 device-less joined member 时可独立解密；
随后已在别处 pin 的 outsider 加入仍被拒绝，不增加分享或 room writes。
两个场景都检查 DLQ 后 daemon 继续采集，以及单次 `SIGTERM` 后正常 exit `0`，不强杀。

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src:. python3 -m tests.manual.matrix_tofu_runtime_acceptance --relay-path src
```

这两个 TOFU runners 使用临时 loopback TLS 与合成账户，临时状态和安全 JSON 报告均在 `runtime/` 下。
报告只含安全计数、布尔值和摘要，不包含秘密或终端录屏。
它们没有覆盖全部 denial、key-change、malformed-baseline、atomic rollback 或 migration 边界；
这些由测试手册列出的独立 focused tests 覆盖，不能归为某一个 runner 的结果。

### 独立 legacy/manual 端到端场景

以下 runner 使用真实 CLI、受控 Gamma TLS、默认 Matrix client 和独立 nio receiver，不接触生产 provider：

```bash
PYTHONPATH=src:. python3 -m tests.manual.polymarket_matrix_acceptance --relay-path src --deadline-seconds 90
PYTHONPATH=.:wheel-imports python3 -m tests.manual.polymarket_matrix_acceptance --relay-path wheel-imports --deadline-seconds 90
```

`wheel-imports` 是操作人员已解包、审计的相对目录，不是安装命令。
此 runner 是单独的 legacy/manual 场景，不使用冻结 TOFU room baseline。
其 18 项检查包含榜单/重启抑制、A-B-A、unknown ACK 重试、新设备 DLQ 与显式授权后重投，
并核对实际解密、原始持久化 IDs、日志 canaries 和子进程 module origins。
每次执行的 PASS JSON 只证明该次 `loopback_small` 范围，不证明真实服务互通或 Matrix 负载能力。
详细入口见 [测试手册](../tests/manual/README.md#polymarket-to-mandatory-matrix-e2ee)。

所有结果都须绑定当次源码或工件与实际执行记录，不能继承旧 Phase 8 PASS、负载数字或历史批准。
TOFU 不依赖 direct-start SAS 互通，保留的 standalone SAS tests 不能替代这些验收。
以上均不证明真实 homeserver、Element UI、其他 Python 版本、跨平台或生产互通；
live Element X `26.09.1`、真实 account/provider 及 Python `3.12` 均未验收，当前解释器证据仅限 `3.14.7/Linux`。
既有记录中对公开 Gamma 的只读探测为 connect timeout，未取得数据；当时没有真实 Matrix credentials，
未执行真实 provider login、send 或 trust。**外部验收仍待完成。**

可以安全核对当前操作语法：

```bash
PYTHONPATH=src python3 scripts/matrix_onboard.py --help
PYTHONPATH=src python3 -m relay_engine run --help
PYTHONPATH=src python3 -m relay_engine matrix --help
PYTHONPATH=src python3 -m relay_engine matrix provision --help
PYTHONPATH=src python3 -m relay_engine matrix inspect --help
PYTHONPATH=src python3 -m relay_engine matrix devices --help
PYTHONPATH=src python3 -m relay_engine matrix trust --help
PYTHONPATH=src python3 -m relay_engine matrix untrust --help
```
