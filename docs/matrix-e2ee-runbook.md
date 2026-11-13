# Polymarket 与 Matrix E2EE 运行手册

此手册面向有 homeserver 授权的操作人员。独立的
[profile](../configs/polymarket-matrix.example.yaml) 每小时观察一次 Polymarket 榜单，
仅在有序 event IDs 变化时，把完整文本摘要投递到强制 E2EE 的 Matrix room。
它不是已准备好的 provider 配置，也没有启动即发的测试消息。
旧 [Apprise 配置](../configs/relay.example.yaml) 的 Telegram、飞书行为保持不变，
不因新增 Matrix client 而获得 E2EE。完整实现契约见
[设计决策](decisions/polymarket-matrix-e2ee.md)，通用启停与 inbox 运维见
[运行手册](operating-runbook.md)。

需要代理时，在操作 YAML 顶层显式设置 `network.proxy.enabled: true`，默认关闭，详见[全局 SOCKS5 指南](network-proxy.md)。
启用后，Matrix 发送与 `matrix provision/devices/trust` 使用同一代理；`matrix inspect/untrust`
保持离线且不要求代理凭证值，原有 Matrix 身份要求不变。代理失败不回退直连，E2EE 与设备 pins 不变。
启用全局代理时，仍启用的 Apprise 或其他不支持该策略的网络绑定会在 SQLite 与运行任务之前拒绝启动。

## 1. 先确认范围与存储

- 实际验证范围为 Python `3.14.7/Linux` 与合成 loopback 上的真实加密组件；
  Python `>=3.12` 是声明要求，不是其他解释器或平台的验证结论。
- 使用者须预先提供依赖。当前固定版本为 `matrix-nio[e2e]==0.26.0`、
  `vodozemac==0.10.0`、`peewee==3.19.0`、`aiohttp==3.14.5`、`yarl==1.25.1`，
  以 [pyproject.toml](../pyproject.toml) 为准，不在此提供安装或升级流程。
- 示例的 `storage.sqlite_path: ./data/relay.db` 是 durable inbox；
  `crypto_store_path: ./data/matrix` 是另一个独立的加密状态目录。
  **两者均按工作目录解析，不按 YAML 文件目录解析。** 从仓库根目录执行全部源码命令，
  实际操作配置须确认选中的 inbox，而不是盲目复用旧示例数据库。
- inbox 父目录须私有、由运行进程的 Linux effective UID 拥有，并位于可靠本地 WAL 存储。
  crypto 目录必须为同一 effective UID 所有的 `0700` 目录，文件必须为 `0600`；
  不得有 symlink 路径或 hardlinked 文件。
- crypto 目录专用，只允许 `crypto.db`、稳定的 `owner.lock`、
  `crypto.db-wal`、`crypto.db-shm`。不要把 `.env`、日志或备份放进去。
  新建身份只接受空目录或新的私有目录；已有、部分写入或损坏的状态不能通过删除重建来处理。
- 状态使用 `WAL + FULL`，校验 SDK schema `2`、adapter identity version `1`、
  身份与 pickle。未知 schema 或身份不匹配会拒绝继续，不自动迁移或修复密钥。
- E2EE 不等于本地整库加密：inbox 仍保存消息内容，crypto DB 的 metadata 也不是秘密容器。
  私钥/session pickles 由持久 pickle key 保护；目录权限、磁盘与备份访问控制仍不可省略。
- **永远不要 unlink 或替换 `owner.lock`。** 不支持 stale clones、live path swaps、
  owner forks 或不遵守锁的其他写入者。维护前停止并 drain Runtime 及其他状态使用者，
  等待进程退出；锁忙时命令失败，不覆盖、不抢锁。

## 2. 环境引用与只读检查

[.env.example](../.env.example) 只列名称，**程序不会自动加载 `.env` 文件**。
由进程环境或 secret manager 注入实际值，不打印、提交或复制秘密到工单。

| 环境名称 | 实际运行含义 |
| --- | --- |
| `MATRIX_HOMESERVER` | 授权 homeserver 的 HTTPS origin，不带 API path、query 或 fragment。 |
| `MATRIX_USER_ID` | 与 token 对应的完整 Matrix user ID。 |
| `MATRIX_DEVICE_ID` | 此工具专用的 device ID，与 token 的 `whoami` 完全一致。 |
| `MATRIX_ACCESS_TOKEN` | 操作人员已取得的该 device token，不能为空。 |
| `MATRIX_PICKLE_KEY` | 至少 32 字符的私有高熵密钥，必须由 secret manager 持续保留。 |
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
成功不证明 placeholder 是有效 homeserver、room、token 或 pickle key。
**绝不使用 placeholder 执行 `run` 或任何 Matrix provider 操作。**

以下命令均使用另行准备、已获授权的 `OPERATOR_CONFIG`，它是待替换的文件名，
不是已提供的配置或 shell 环境变量赋值。`RECEIVER`、`DEVICE`、`ED`、`CURVE` 与
`DEAD_LETTER_ID` 也是替换标记；文件名和参数按需引用。

## 3. 取得专用设备并 provision

账号、token 和 device 必须由操作人员通过授权 homeserver 的登录或设备流程取得。
本工具不创建账号，不做 login、password、OAuth、SAS、cross-signing 或 server key backup。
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
本工具没有 SAS/cross-signing 流程；若接收端界面不能可靠提供两把完整公钥，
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

准备好真实配置、provision 与所有接收设备 pins 后，才启动 pipeline：

```bash
PYTHONPATH=src python3 -m relay_engine config check -c OPERATOR_CONFIG
PYTHONPATH=src python3 -m relay_engine run -c OPERATOR_CONFIG
```

默认 registry 已连接 `polymarket_top10` 与独立的 `matrix_e2ee`。factory、Runtime preflight
和 DLQ requeue preflight 不打开 crypto store；首次发送才进入 SDK session。
没有事先 provision 的 store 会在发送时 fail closed，而不是自动建 keys 或降级到 Apprise/明文。
客户端只发送文本；`timeout_seconds: 30`、`max_concurrency: 1`，且
`workers.delivery_lease_seconds` 必须严格大于 `timeout_seconds + 5`，示例为 `120`。

**每次启动后，首轮来源轮询等待完整一小时**，不是整点触发、立即测试发送或历史补采。
已持久化的 pending deliveries 仍可先被 workers 处理，不能把等待首轮采集当成禁发窗口。
来源只比较榜单有序 IDs；title、volume 等 metadata 单独变化不会发消息。
成员或顺序变化发送整个摘要，空榜与不足十条的有效列表也支持。
baseline 表示摘要已持久化入 inbox，**不表示 Matrix 已确认收取**；发送失败走既有 retry/DLQ，
不要清 baseline 或重建 inbox 来强制重发。

另开终端观察时可用：

```bash
PYTHONPATH=src python3 -m relay_engine status -c OPERATOR_CONFIG
PYTHONPATH=src python3 -m relay_engine health -c OPERATOR_CONFIG
PYTHONPATH=src python3 -m relay_engine queue list -c OPERATOR_CONFIG --limit 50 --status retry
PYTHONPATH=src python3 -m relay_engine dlq list -c OPERATOR_CONFIG --limit 50
```

这些 inbox cold reads 不要求 Matrix secrets/SDK；`health` 只是近期 Runtime 观测与 DB probe，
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

当前已有组件自测覆盖合成 TLS loopback、真实 Olm/Megolm 加解密、持久身份重启、
拒绝未授权设备及 CLI 运维路径；相关代码入口见
[实现与证据边界](decisions/polymarket-matrix-e2ee.md#verification-and-limits)。
这不等于真实 homeserver、Element UI 或生产互通已通过。
当前环境对公开 Gamma 的只读探测为 connect timeout，未取得数据；没有真实 Matrix credentials，
未执行真实 provider login、send 或 trust。**外部验收仍待完成。**
完整 gates 必须绑定本次交付的源码、wheel 与实际执行记录，不能继承旧 Phase 8 PASS、
旧负载数字或历史批准作为本功能结果。以下已实现的限定验收入口使用真实 CLI、
受控 Gamma TLS、默认 Matrix client 和独立 nio receiver，不接触生产 provider：

```bash
PYTHONPATH=src:. python3 -m tests.manual.polymarket_matrix_acceptance --relay-path src --deadline-seconds 90
PYTHONPATH=.:wheel-imports python3 -m tests.manual.polymarket_matrix_acceptance --relay-path wheel-imports --deadline-seconds 90
```

`wheel-imports` 是操作人员已解包、审计的相对目录，不是安装命令。
runner 的 18 项检查包含榜单/重启抑制、A-B-A、unknown ACK 重试、新设备 DLQ 与显式授权后重投，
并核对实际解密、原始持久化 IDs、日志 canaries 和子进程 module origins。
每次执行的 PASS JSON 只证明该次 `loopback_small` 范围，不证明真实服务互通或 Matrix 负载能力。
详细入口见 [测试手册](../tests/manual/README.md#polymarket-to-mandatory-matrix-e2ee)。

可以安全核对当前操作语法：

```bash
PYTHONPATH=src python3 -m relay_engine matrix --help
PYTHONPATH=src python3 -m relay_engine matrix provision --help
PYTHONPATH=src python3 -m relay_engine matrix inspect --help
PYTHONPATH=src python3 -m relay_engine matrix devices --help
PYTHONPATH=src python3 -m relay_engine matrix trust --help
PYTHONPATH=src python3 -m relay_engine matrix untrust --help
```
