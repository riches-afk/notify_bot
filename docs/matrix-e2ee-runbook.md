# Matrix E2EE 上手、信任与恢复

本手册面向已有 homeserver 授权的操作人员，说明专用发送设备的准备、接收设备信任与状态恢复。
通用启停、监控、DLQ 和 inbox 备份见[运行手册](operating-runbook.md)，
配置选择见[配置校验指南](configuration-validation.md)，代理设置见[SOCKS5 指南](network-proxy.md)。

## 1. 先确认身份与存储

- 使用已有完整 MXID，以及发送者已加入、获准使用且启用 Megolm 的 room。
  onboarding 会登录并创建专用 `relay-engine` device，不注册账号、不自动加入或创建 room，也不开启加密。
  不复用 Element 或其他客户端已发布 E2EE keys 的 device token，不复制其他 SDK 的 crypto store。
- Python 要求为 `>=3.12`，依赖由使用者预先准备，当前版本约束以 [pyproject.toml](../pyproject.toml) 为准。
  **当前 SAS 路径还要求 `matrix-nio 0.26.0` 的本地 fixed build `f8de51f`，包含 commitment/MAC 与 native emoji 修正。**
  仅版本号相同不能证明实际安装含补丁；更新 checkout 不会更新已复制的安装。
  TOFU 不执行 SAS，不依赖这些 SAS 修正。这是当前适配的兼容前提。
- 从仓库根目录执行下文命令。操作 YAML、日志、数据库、锁、备份及凭证均放在 `runtime/` 下。
  显式确认 `storage.sqlite_path` 与 `crypto_store_path`，例如分别为 `./runtime/relay.db` 和 `./runtime/matrix`。
  **inbox 与 crypto store 是独立状态，两种相对路径都按工作目录解析，不按 YAML 所在目录解析。**
  修改示例或切换源码目录不会迁移既有状态。
- inbox 使用可靠的本地 WAL 存储，父目录私有且由运行进程的 effective UID 拥有。
  crypto 目录及凭证父目录须归该 UID 所有、权限为 `0700`，状态文件、凭证与锁为 `0600`，拒绝 symlink/hardlink。
  crypto 目录专用，只放 `crypto.db`、`owner.lock`、`crypto.db-wal`、`crypto.db-shm`；
  凭证 JSON、onboarding lock、日志和备份放在目录外。新身份使用新的或空的私有 crypto 目录。
- 维护前停止并 drain Runtime 及其他状态使用者，等待进程退出。
  **永远不要删除或替换 `owner.lock` 或凭证旁的稳定 onboarding lock。**
  默认凭证的锁为 `.credentials.json.onboarding.lock`；锁忙应排查持有者，不能抢锁。
  不运行旧状态 clone，不替换运行中的路径，不让多个 writer 共用状态。

E2EE 不会加密整个本地 inbox，消息内容和 crypto metadata 仍需磁盘及备份访问控制。
私钥/session pickles 依赖持久 pickle key，重启或部署时不能重新生成该 key。

## 2. 凭证与只读检查

程序**不会自动加载 `.env`**。可由进程环境或 secret manager 注入真实值，
或在 onboarding 完成后显式给 `run` 提供私有凭证文件。秘密不写入 YAML、日志、终端记录或工单。

默认引用如下；若操作配置改了引用名称，应使用配置中的名称：

| 名称 | 含义 |
| --- | --- |
| `MATRIX_HOMESERVER` | HTTPS homeserver origin，不带 API path、query 或 fragment。 |
| `MATRIX_USER_ID` | 与 token 对应的完整 MXID。 |
| `MATRIX_DEVICE_ID` | 专用发送设备，与 token 的 `whoami` 完全一致。 |
| `MATRIX_ACCESS_TOKEN` | 该设备的非空 token，持续保留。 |
| `MATRIX_PICKLE_KEY` | 至少 32 字符的私有高熵密钥，与既有 crypto state 一起持续保留。 |
| `MATRIX_ROOM_ID` | 已加入的加密 room ID，不能是 alias 或 URL。 |

目标使用 `destination: {url_env: MATRIX_ROOM_ID}`，其中填写环境变量名称，实际值才是 room ID。
长度检查不能代替 pickle key 的熵；丢失或换错 key 会使既有状态不可用。

下文 `OPERATOR_CONFIG` 是另行准备、位于 `runtime/` 下的操作配置文件名，须替换后使用。
`matrix`、`matrix_room` 分别表示配置中的 client ID、target ID，须与实际配置一致；
`RECEIVER`、`DEVICE`、`ED`、`CURVE` 是待替换的完整接收者身份及公钥。文件名和参数按需引用。

只读检查可临时使用占位值，以下形式适用于采用默认六个引用名称的配置：

```bash
MATRIX_HOMESERVER=placeholder MATRIX_USER_ID=placeholder \
MATRIX_DEVICE_ID=placeholder MATRIX_ACCESS_TOKEN=placeholder \
MATRIX_PICKLE_KEY=placeholder MATRIX_ROOM_ID=placeholder \
PYTHONPATH=src python3 -m relay_engine config check -c OPERATOR_CONFIG
```

`config check` 只校验配置、引用及环境名称存在性，不解析秘密值，不打开 inbox/crypto store，也不访问网络；
可能导入受信任的插件。其他来源、目标或代理所需的环境名称仍须提供。
它不接受 `--matrix-credentials`，也不读取 onboarding 文件。检查成功不代表凭证有效或服务可达。
**占位值只能用于只读检查，不能用于 `run` 或任何 Matrix provider 操作。**

## 3. 交互式 onboarding

停止并 drain 所有状态使用者后，在 POSIX 交互终端运行。新状态默认使用 SAS：

```bash
PYTHONPATH=src python3 scripts/matrix_onboard.py --help
PYTHONPATH=src python3 scripts/matrix_onboard.py -c OPERATOR_CONFIG
```

可加 `--credentials FILE`、`--target-id ID` 或显式 `--trust-mode sas`。
默认凭证路径为 `runtime/matrix-onboard/credentials.json`；唯一 Matrix target 自动选择，多个时提示选择。
client 从 target 推导，脚本没有 `--client-id`。

1. 输入已有完整 MXID，核对并确认 discovery 展示的 HTTPS homeserver origin，再隐藏输入密码。
   homeserver 须支持 password flow；脚本不会改走 OAuth 或注册。
2. 脚本创建专用 device，保存 token/device 和高熵 pickle key，再读取已有 room ID 并 provision 唯一 crypto store。
   保持 TLS 校验，检查精确 `whoami`、joined/encrypted room 及原始 signed device keys。
3. 选定模式完成信任后，重新观察完整 room-device coverage，等待实际工作 drain，才发布 `ready`。
   两种模式均覆盖发送者账号的其他设备，只排除精确的发送端 `(user_id, device_id)`。

### SAS：双方比对并确认

脚本逐一请求待核验的接收设备执行 to-device 七 emoji SAS。
双方须确认精确 user/device、比对全部七个 emoji，一致后双方明确确认，并等待整个流程完成。
授信要求 native commitment/MAC 校验和当前设备双 key 绑定通过；本地点击确认、发送成功或 signed keys 本身均不够。
Web 客户端的 trust/cross-signing 不会自动传给此 Python device/store。

仍有效的既有双 key pins 与 SDK trust 可在重新观察后复用，包括合法的人工 pins；
因此 v1 凭证本身不能证明所有 pins 都来自 SAS。
当前仅支持 to-device 七 emoji SAS，不提供 QR、in-room verification、cross-signing 或 server key backup。
**SAS 与 TOFU 不会互相自动 fallback，人工 `trust` 也不是 onboarding 的完成替代方式。**

### TOFU：显式接受首次观察

仅在新状态首次建立时，明确接受首次信任风险后选择：

```bash
PYTHONPATH=src python3 scripts/matrix_onboard.py -c OPERATOR_CONFIG --trust-mode tofu
```

TOFU 不进行 SAS、emoji 比对或接收端确认。它自动信任首次完整观察到的全部 joined-member devices，
并一次性冻结完整 joined-user roster，包括当时明确没有设备的成员，以及每个接收设备的
`(user_id, device_id, Ed25519, Curve25519)`。baseline 与本地授权一起提交，再次完整观察匹配后才进入 `ready`。

**TOFU 是本地首次使用信任，不是 SAS 或远端相互身份认证。**
TLS、`whoami` 和有效自签名不能证明首次成员/设备就是预期的人；首次认错或受到中间人攻击可能固定错误 keys。
baseline 一旦提交，成员或设备增减、任一 key 变化都会阻止恢复及后续分享/发送。
重启、恢复、重投或手工 retrust 均不会扩充、替换或重建它，已在其他 room pin 过的设备也不能自动加入。

### 保留同一身份恢复

已有凭证必须显式恢复，使用原配置、凭证路径和相同 target：

```bash
PYTHONPATH=src python3 scripts/matrix_onboard.py -c OPERATOR_CONFIG \
  --credentials runtime/matrix-onboard/credentials.json --resume
```

- 保留同一 token/device、pickle key、crypto store 和工作目录；不删除状态后重新登录。
  凭证 JSON 不保存密码、私钥或 pins，不能替代 crypto DB，也不能与 SQLite 一起回滚来恢复进度。
- 省略模式参数时遵循保存版本，v1 为 SAS，v2 为 TOFU；显式模式不符会在修改凭证或访问网络前拒绝。
  SAS 中断后可复用重新观察仍有效的已存授权，缺授权的设备重新核验，不重放旧 handshake。
- 若停在 `login_pending`，远端可能已创建 session，但本地没有响应 token/device。
  脚本拒绝静默重登，须先在授权 homeserver 对账处理，不能删除文件后盲目重试。
- 已 provision 的 store 必须完整且 pickle key 正确，缺失、部分写入或损坏不能靠 `--resume` 修复。
  TOFU 只允许完成尚未提交的首次 baseline；已有 baseline 只能原样验证。
  v2 的 `verifying`/`ready` 缺失 baseline 时失败，不能重新学习。

取消或失败不会把未完成流程标为 `ready`。等待 HTTP、SDK/SQL 和终端工作实际 drain 后再维护；
即使部分 pins 已保存，也须显式恢复并完成最终核验。`ready` 不证明服务健康、消息送达或持续在线。
onboarding 不发送 room data/group keys、不 test-send、不启动 Runtime，也不创建或打开 inbox。

### 例外：单向迁移为 TOFU

仅在明确接受上述 TOFU 风险和冻结规则后，将保留的 v1 凭证显式转换为 v2：

```bash
PYTHONPATH=src python3 scripts/matrix_onboard.py -c OPERATOR_CONFIG \
  --credentials runtime/matrix-onboard/credentials.json --resume --migrate-tofu
```

迁移保留原 target/client、room、连接身份、token、pickle key、crypto store 和合法 pins，
不重新登录或生成替代 keys；原 ready 撤回，完成首次 baseline 与重验后才能再次运行。
`--migrate-tofu` 必须与 `--resume` 同用，不能与 `--trust-mode sas` 同用；不确定的 `login_pending` 不能迁移。
已有 v2 重复给此参数按普通 TOFU 恢复处理，不重建 baseline。
**没有 TOFU 到 SAS 的反向转换。** 不要修改 JSON 版本来转换模式；同一 store 任意 room 已有 TOFU baseline 时，SAS 流程会拒绝继续。

## 4. 独立人工 provision 与双指纹信任

此流程独立于 onboarding，使用进程环境或 secret manager 提供的真实六个值，人工命令不读取 onboarding 凭证文件。
它不执行登录或 SAS，不是 onboarding fallback，也不能放行变化后的 TOFU baseline。
先通过授权 homeserver 流程取得专用 device/token，该设备不能已有其他客户端发布的 E2EE keys。

在 Runtime 停止时创建身份并离线检查：

```bash
PYTHONPATH=src python3 -m relay_engine matrix provision -c OPERATOR_CONFIG \
  --client-id matrix --target-id matrix_room
PYTHONPATH=src python3 -m relay_engine matrix inspect -c OPERATOR_CONFIG --client-id matrix
```

`provision` 核对 `whoami` 和远端设备尚无 keys 后，才在新空目录创建 account；可上传公共 device/one-time keys。
若上传响应丢失，只有完整既有身份、原连接/device/pickle key 全部保留时，才显式恢复：

```bash
PYTHONPATH=src python3 -m relay_engine matrix provision -c OPERATOR_CONFIG \
  --client-id matrix --target-id matrix_room --resume
```

这不会重生 keys 或修复缺失/损坏状态。本地已标记 `shared` 而远端身份缺失时须人工处理。
`inspect` 的 `shared/unshared` 只是本地 SDK marker，不证明服务健康或送达。

查询 room 的 signed device candidates：

```bash
PYTHONPATH=src python3 -m relay_engine matrix devices -c OPERATOR_CONFIG \
  --client-id matrix --target-id matrix_room
```

查询成功不授信。通过独立可信渠道与设备所有者核对完整 user/device，
分别比对**完整、未分组的 Base64 Ed25519 和 Curve25519 公钥**，不能仅看缩写、显示名或一把 key，
也不能把 server query 原样抄回当成独立核验。仅对已确认的一个设备执行：

```bash
PYTHONPATH=src python3 -m relay_engine matrix trust -c OPERATOR_CONFIG \
  --client-id matrix --target-id matrix_room --user-id RECEIVER --device-id DEVICE \
  --ed25519 ED --curve25519 CURVE
```

所有接收设备须逐一授权，包括发送者账号的其他设备；精确发送端自身由本地身份检查，不接受手工 pin。
`trust` 重新查询并要求两把 keys 精确匹配后才提交本地授权。

撤销或替换 active pin 前，先停止并 drain Runtime：

```bash
PYTHONPATH=src python3 -m relay_engine matrix untrust -c OPERATOR_CONFIG \
  --client-id matrix --user-id RECEIVER --device-id DEVICE
```

`untrust` 幂等，但**不能收回已分享的历史 group keys**。替换设备须重新执行 `devices`、独立双 key 比对和 `trust`。
这不会扩大 TOFU roster，也不能使不同于 baseline 的 keys 合法。

`inspect/untrust` 离线且无需 room 值，但仍需该 client 的五个合法连接值及正确 pickle key；
token 须非空，可已撤销。五个运维命令均不打开 inbox、不发送 room data 或 group keys。

## 5. 启动与信任失败

onboarding 完成并发布 `ready` 后运行：

```bash
PYTHONPATH=src python3 -m relay_engine run -c OPERATOR_CONFIG \
  --matrix-credentials runtime/matrix-onboard/credentials.json
```

`--matrix-credentials` 仅属于 `run`，只接受 ready 文件，绑定所选 target/client 与规范化 crypto path。
它按配置已有引用名提供进程内凭证，遇到环境值冲突会拒绝，不静默覆盖；
其他来源、目标及代理的环境名称与真实 secrets 仍须另行提供。
独立人工模式在 provision 和全部接收设备授权完成后，使用环境值启动：

```bash
PYTHONPATH=src python3 -m relay_engine run -c OPERATOR_CONFIG
```

Matrix 仅发送加密文本，没有明文或 Apprise fallback；未 provision 的 store 不会在发送时自动创建。
每次分享 group keys 和发送前均检查当前 room、设备双 keys 和本地授权。
未知、新增、指纹变化、ignored、blacklisted、deleted 或证据不完整的设备会阻止发送，不跳过后继续。
TOFU 还须严格匹配冻结的完整成员/设备/key baseline；v2 所需 baseline 缺失或损坏也会拒绝。
这些信任失败不分享 group keys、不写 room，该投递以 `send_permanent` 进入 DLQ，Runtime 可继续处理其他工作。
检查发生在分享/发送时，不是即时监控，也不能消除观察与网络操作之间的时间窗口。

带 presentation 的文本使用原生 HTML 的 `b`/`strong`、`a` 和 `br` 展示，文本与链接属性均先转义。
HTML `formatted_body` 与纯文本 fallback `body` 在加密前放入同一消息，经既有 E2EE 路径发送；
没有 presentation 的旧 pending 仍按纯文本 body 加密发送。展示无需新增配置或依赖，
不改变设备信任检查，也不增加明文发送路径。持久化与旧 binary 回退边界见[核心保证](README.md#data-and-delivery-guarantees)。

当前 SDK 对跨用户相同 device ID 字符串存在 sharing 限制，覆盖不完整会拒绝发送；选用唯一专用 device ID，不忽略冲突设备。
修复独立人工模式的设备问题后，按[运行手册](operating-runbook.md)检查并受控 requeue；
**requeue/retrust 不能接受变化后的 TOFU baseline。** 运行中的 workers 也可能立即处理既有 pending 或重投工作。

投递为 **at-least-once**。超时或断连后的 `unknown` 可能已送达，重试或恢复 inbox 仍可能重复；
稳定 transaction ID 不保证 exactly-once，成功回执也不证明接收者已解密或已读。
排错使用安全的 `Verification [reason] phase=... origin=... cancel_code=...` 或 `Matrix [category]`，
不要分享 raw SDK logs、凭证、完整 URL 或 payload。代理开启条件与失败不直连规则见[代理指南](network-proxy.md)。

## 6. 备份与恢复的硬边界

**`db backup` 只备份 inbox，不包含 Matrix crypto state。不能恢复旧 crypto-state backup 后沿用同一设备。**
旧 Olm state 可能造成 ratchet rollback/key reuse；即使 schema、pickle 和文件完整性校验通过，
adapter 也不能检测结构合法的旧状态回滚。旧 crypto 副本不能作为同设备续跑备份。

- 持续保留当前 crypto state、原 pickle key；onboarding 还须保留当前凭证中的同一 token/device。
  凭证 JSON 不是 crypto backup，重启、部署或 inbox 恢复不能替换这些状态。
- crypto state 丢失、损坏或回滚后，使用**新的专用 device 和新 state**重新 provision，
  由接收方明确核验并信任新发送身份，再重新核验本地接收设备授权。
  不能删除旧文件后用原 token/device 重建，也不能导入其他 SDK store。
  当前没有 Matrix backup、rekey 或 import 恢复命令。
- inbox 备份使用 SQLite Online Backup，不能单独复制运行中的 `.db`。
  按[运行手册](operating-runbook.md)停止并 drain **全部写入者**后恢复 inbox，
  **保留当前 crypto state 与 pickle key，不把它们回滚到 inbox 备份时刻。**
  确认原 pending IDs 实际续跑，并人工对账可能重复的远端发送。
- Ctrl-C 或 `SIGTERM` 后等待实际工作 drain 和进程退出；grace 到期只请求取消，不是硬 kill。
  锁保留到 HTTP、SDK/SQL 等实际工作结束。恢复或维护都不能删除/替换锁、切换 live path 或同时启动新旧 writer。
