# Matrix E2EE 上手、信任与恢复

本手册面向已有 homeserver 授权的操作人员，说明专用发送设备的准备、接收设备信任与状态恢复。
通用启停、监控、DLQ 和 inbox 备份见[运行手册](operating-runbook.md)，
配置选择见[配置校验指南](configuration-validation.md)，代理设置见[SOCKS5 指南](network-proxy.md)。

## 1. 先确认身份与存储

- 使用已有完整 MXID，以及发送者已加入、获准使用且启用 Megolm 的 room。
  `matrix login` 会登录并创建专用 `relay-engine` device，不注册账号、不自动加入或创建 room，也不开启加密。
  不复用 Element 或其他客户端已发布 E2EE keys 的 device token，不复制其他 SDK 的 crypto store。
- Python 要求为 `>=3.12`，依赖由使用者预先准备，当前版本约束以 [pyproject.toml](../pyproject.toml) 为准。
  **当前 SAS 路径还要求 `matrix-nio 0.26.0` 的本地 fixed build `f8de51f`，包含 commitment/MAC 与 native emoji 修正。**
  仅版本号相同不能证明实际安装含补丁；更新 checkout 不会更新已复制的安装。
  TOFU 不执行 SAS，不依赖这些 SAS 修正。这是当前适配的兼容前提。
- 从仓库根目录执行下文命令。操作 YAML、日志、数据库、锁、备份及凭证均放在 `runtime/` 下。
  显式确认 `storage.sqlite_path` 与根 `matrix.base_path`，例如分别为 `./runtime/relay.db` 和 `runtime/matrix`。
  `matrix.base_path` 默认 `runtime/matrix`，`matrix: {}` 有效；根目录必须由操作人员预先准备，缺失时报错。
  **inbox 与 crypto store 是独立状态，相对路径按工作目录解析，不按 YAML 所在目录解析。**
  修改示例或切换源码目录不会迁移既有状态。
- inbox 使用可靠的本地 WAL 存储，父目录私有且由运行进程的 effective UID 拥有。
  Matrix 根目录及子目录须归该 UID 所有、权限为 `0700`，状态文件、凭证与锁为 `0600`，拒绝 symlink/hardlink。
  `run/start/login/resume` 按需创建根下的 credential/crypto 子目录，不创建缺失的根目录；
  已有身份丢失 crypto state 时拒绝继续，绝不重新生成其 keys。
- 维护前停止并 drain Runtime 及其他状态使用者，等待进程退出。
  普通运维中保留 `owner.lock` 与根共享 gate 的稳定 inode；锁忙应排查持有者，不能抢锁。
  只有[终结删除 ID](#7-列出与终结删除-id)在证明实例完全停止并取得根独占 gate 后，才清理该 ID 的锁。
  不运行旧状态 clone，不替换运行中的路径，不让多个 writer 共用状态。

E2EE 不会加密整个本地 inbox，消息内容和 crypto metadata 仍需磁盘及备份访问控制。
私钥/session pickles 依赖持久 pickle key，重启或部署时不能重新生成该 key。

## 2. 受管身份与只读检查

每个 Matrix client ID 自动取随机 8 字节，转为 uint64 十进制**字符串**，范围为
`"0"` 到 `"18446744073709551615"`。在 YAML 和命令参数中保留引号，不手工分配或改写 ID；
ID 稳定，终结删除后也不再复用。根目录下的路径自动派生：

```text
runtime/matrix/
  credential/<id>.json
  crypto/<id>/crypto.db
  crypto/<id>/owner.lock
  crypto/<id>/crypto.db-wal    (optional)
  crypto/<id>/crypto.db-shm    (optional)
```

JSON 保存该 client 的 homeserver、MXID、专用 device/token、pickle key、room 绑定与阶段；
私钥、pins 和 sessions 位于 crypto store，JSON 不是它的备份。
不配置 client `credential_file`、`options.crypto_store_path` 或连接环境引用。
Matrix 直接读各自文件，不要求全局五个 Matrix 环境变量，不做环境合并或 fallback。
其他插件的环境引用保持原样，程序**不会自动加载 `.env`**。
秘密不写入 YAML、日志、终端记录或工单。

首次准备**新的操作配置**时，从仓库根目录执行；已有配置不要覆盖：

```bash
umask 077
mkdir -p runtime/matrix
chmod 700 runtime runtime/matrix
cp -i configs/polymarket-matrix.example.yaml runtime/relay.yaml
chmod 600 runtime/relay.yaml
PYTHONPATH=src python3 -m relay_engine config check -c runtime/relay.yaml
```

该 profile 保留 Polymarket 来源设置，`clients/targets/routes` 初始为空。先核对实际来源与存储位置，
再登录登记身份；未添加路由和显式启动前不会因登录而开始采集或发送。
`config check` 只读校验 YAML、schema、引用、binder metadata，以及已登记 client 的本地 Ready 文件与绑定；
不加载 Matrix SDK、不访问网络、不打开 inbox/crypto DB、不创建根或子目录。
其他插件仍检查所需环境名称，可能导入受信任插件。成功不证明认证有效或 provider 可达。
冷 `status`、queue/DLQ 查询不读取 Matrix 凭证；`matrix lsid` 只读结构化 YAML。
旧 Matrix 配置明确拒绝，不提供兼容读取或迁移工具；凭证 schema 1/2 则分别编码当前 SAS/TOFU 模式。

下文 `OPERATOR_CONFIG`、`CLIENT_ID`、`TARGET_ID` 应替换为实际操作配置、生成的 client ID 与登记的 target ID；
`RECEIVER`、`DEVICE`、`ED`、`CURVE` 是完整接收者身份及公钥。

## 3. 交互式 onboarding

停止并 drain 所有状态使用者后，在 POSIX 交互终端运行。新状态默认使用 SAS：

```bash
PYTHONPATH=src python3 -m relay_engine matrix login --help
PYTHONPATH=src python3 -m relay_engine matrix login -c runtime/relay.yaml
```

`login [-c CONFIG] [--trust-mode sas|tofu] [--target-id ID]` 自动分配 client ID 与路径；
可指定新 target ID，未指定时由流程生成。`-c` 指向当前选中的操作 YAML；控制器也可通过
`config use` 或会话 `-c` 选择它。仅在实例完全停止的 idle 状态操作，不隐式停机。

1. 输入已有完整 MXID，核对并确认 discovery 展示的 HTTPS homeserver origin，再隐藏输入密码。
   homeserver 须支持 password flow；流程不会改走 OAuth 或注册。
2. 流程创建专用 device，保存 token/device 和高熵 pickle key，再读取已有 room ID 并 provision 唯一 crypto store。
   保持 TLS 校验，检查精确 `whoami`、joined/encrypted room 及原始 signed device keys。
3. 选定模式完成信任后，重新观察完整 room-device coverage，等待实际工作 drain，才发布 `ready`。
   两种模式均覆盖发送者账号的其他设备，只排除精确的发送端 `(user_id, device_id)`。
4. Ready 后才向当前选中的 YAML 追加 client 与最小 target，并返回其 IDs。
   人工使用返回的 target ID 添加所需路由；流程不自动添加路由、reload、运行 Runtime 或 test-send。

### SAS：双方比对并确认

流程串行向每个待核验的精确 `(user_id, device_id)` 发送带时间戳的 to-device Request，
只有同一 peer/transaction 的 Ready 包含 `m.sas.v1` 后才进入 native 七 emoji SAS。
双方须确认精确 user/device、比对全部七个 emoji，一致后双方明确确认，并等待整个流程完成。
授信要求 native commitment/MAC 校验和当前设备双 key 绑定通过；本地点击确认、发送成功或 signed keys 本身均不够。
Web 客户端的 trust/cross-signing 不会自动传给此 Python device/store。

仍有效的既有双 key pins 与 SDK trust 可在重新观察后复用，包括合法的人工 pins；
因此 schema 1 凭证本身不能证明所有 pins 都来自 SAS。pins 为 store-global；同一 store
任意 room 已有 TOFU row 时，public SAS session 在 authentication 前、每次 coverage 在 peer I/O 前拒绝继续。
native SAS 可作 initiator 或 responder；同时 Start 按 `(user_id, device_id)` 字典序决定保留方。
native 完成后还须交换 Done，最终 fresh signed room-device coverage 与 physical drain 后才发布 Ready。
仅 SAS 的 Ready 与 peer Done wait 当前各为 30 秒，native timers 仍由 SDK 控制，不是硬 wall-clock 保证。
合法 native trust 后 Done 缺失、格式错误、迟到或中断不撤销已存 pins；恢复 fresh 重验，
未获授权设备用新 flow nonce，不保存或重放旧 handshake transaction IDs。
当前仅支持 to-device 七 emoji SAS，不提供 QR、in-room verification、cross-signing 或 server key backup。
**SAS 与 TOFU 不会互相自动 fallback，人工 `trust` 也不是 onboarding 的完成替代方式。**

### TOFU：显式接受首次观察

仅在新状态首次建立时，明确接受首次信任风险后选择：

```bash
PYTHONPATH=src python3 -m relay_engine matrix login -c OPERATOR_CONFIG --trust-mode tofu
```

TOFU 不进行 SAS、emoji 比对或接收端确认。它自动信任首次完整观察到的全部 joined-member devices，
并一次性冻结完整 joined-user roster，包括当时明确没有设备的成员，以及每个接收设备的
`(user_id, device_id, Ed25519, Curve25519)`。baseline 与本地授权一起提交，再次完整观察匹配后才进入 `ready`。

**TOFU 是本地首次使用信任，不是 SAS 或远端相互身份认证。**
TLS、`whoami` 和有效自签名不能证明首次成员/设备就是预期的人；首次认错或受到中间人攻击可能固定错误 keys。
baseline 一旦提交，成员或设备增减、任一 key 变化都会阻止恢复及后续分享/发送。
重启、恢复、重投或手工 retrust 均不会扩充、替换或重建它，已在其他 room pin 过的设备也不能自动加入。

### 保留同一身份恢复

已有身份必须显式恢复，使用原工作目录、同一 Matrix 根与生成的 client ID：

```bash
PYTHONPATH=src python3 -m relay_engine matrix resume -c OPERATOR_CONFIG --client-id "CLIENT_ID"
```

- 保留同一 token/device、pickle key、crypto store 和工作目录；不删除状态后重新登录。
  凭证 JSON 不保存密码、私钥或 pins，不能替代 crypto DB，也不能与 SQLite 一起回滚来恢复进度。
- 认证前取消且尚未产生 checkpoint 时，只有预留 ID，没有可恢复会话；可通过 `deleteid ID`
  的确认流程清理该预留后重新 login。已保存状态的丢失不属于这种情况，不能据此盲目重登。
- 省略模式参数时遵循保存版本，schema 1 为 SAS，schema 2 为 TOFU；显式模式不符会在修改凭证或访问网络前拒绝。
  SAS 中断后可复用重新观察仍有效的已存授权，缺授权的设备重新核验，不重放旧 handshake。
- 若停在 `login_pending`，远端可能已创建 session，但本地没有响应 token/device。
  流程拒绝静默重登，须先在授权 homeserver 对账处理，不能删除文件后盲目重试。
- 已 provision 的 store 必须完整且 pickle key 正确，缺失、部分写入或损坏不能靠 `resume` 修复。
  TOFU 只允许完成尚未提交的首次 baseline；已有 baseline 只能原样验证。
  v2 的 `verifying`/`ready` 缺失 baseline 时失败，不能重新学习。
- 若仅 Ready 后的 YAML 发布失败，`resume --client-id ID` 使用原身份完成发布，不再登录或新建设备，
  也不自动建立路由。不要再次执行 `login` 生成替代身份。

取消或失败不会把未完成流程标为 `ready`。等待 HTTP、SDK/SQL 和终端工作实际 drain 后再维护；
即使部分 pins 已保存，也须显式恢复并完成最终核验。`ready` 不证明服务健康、消息送达或持续在线。
onboarding 不发送 room data/group keys、不 test-send、不启动 Runtime，也不创建或打开 inbox。

## 4. 本地检查与人工双指纹维护

这些维护操作使用相应 managed client 的身份文件，不接收全局 Matrix 环境凭证。
先停止并 drain 状态使用者，保留同一身份与 crypto store。人工信任不执行登录或 SAS，
不是交互式 onboarding 的完成替代方式，也不能放行变化后的 TOFU baseline。

```bash
PYTHONPATH=src python3 -m relay_engine matrix inspect -c OPERATOR_CONFIG --client-id "CLIENT_ID"
```

`inspect` 的 `shared/unshared` 只是本地 SDK marker，不证明服务健康或送达。

查询 room 的 signed device candidates：

```bash
PYTHONPATH=src python3 -m relay_engine matrix devices -c OPERATOR_CONFIG \
  --client-id "CLIENT_ID" --target-id "TARGET_ID"
```

查询成功不授信。通过独立可信渠道与设备所有者核对完整 user/device，
分别比对**完整、未分组的 Base64 Ed25519 和 Curve25519 公钥**，不能仅看缩写、显示名或一把 key，
也不能把 server query 原样抄回当成独立核验。仅对已确认的一个设备执行：

```bash
PYTHONPATH=src python3 -m relay_engine matrix trust -c OPERATOR_CONFIG \
  --client-id "CLIENT_ID" --target-id "TARGET_ID" --user-id RECEIVER --device-id DEVICE \
  --ed25519 ED --curve25519 CURVE
```

所有接收设备须逐一授权，包括发送者账号的其他设备；精确发送端自身由本地身份检查，不接受手工 pin。
`trust` 重新查询并要求两把 keys 精确匹配后才提交本地授权。

撤销或替换 active pin 前，先停止并 drain Runtime：

```bash
PYTHONPATH=src python3 -m relay_engine matrix untrust -c OPERATOR_CONFIG \
  --client-id "CLIENT_ID" --user-id RECEIVER --device-id DEVICE
```

`untrust` 幂等，但**不能收回已分享的历史 group keys**。替换设备须重新执行 `devices`、独立双 key 比对和 `trust`。
这不会扩大 TOFU roster，也不能使不同于 baseline 的 keys 合法。

`inspect/untrust` 保持离线，读取本 client 的受管文件及所需 crypto state；
不能与无需凭证的结构化 `lsid` 混淆。这些维护命令均不打开 inbox、不发送 room data 或 group keys。

## 5. 启动与信任失败

onboarding 完成并发布 `ready` 后，先用返回的 target ID 人工配置路由、执行 `config check`，再显式运行：

```bash
PYTHONPATH=src python3 -m relay_engine run -c OPERATOR_CONFIG
```

每个 client 自动读取 `matrix.base_path/credential/<id>.json` 的 Ready 身份与绑定，
使用相应 `crypto/<id>/`；不选全局凭证文件，不写入全局环境，不以环境值兜底。
其他来源、目标及代理的环境名称与真实 secrets 仍须另行提供。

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
完成人工设备维护后，按[运行手册](operating-runbook.md)检查并受控 requeue；
**requeue/retrust 不能接受变化后的 TOFU baseline。** 运行中的 workers 也可能立即处理既有 pending 或重投工作。

投递为 **at-least-once**。超时或断连后的 `unknown` 可能已送达，重试或恢复 inbox 仍可能重复；
稳定 transaction ID 不保证 exactly-once，成功回执也不证明接收者已解密或已读。
排错使用安全的 `Verification [reason] phase=... origin=... cancel_code=...` 或 `Matrix [category]`，
不要分享 raw SDK logs、凭证、完整 URL 或 payload。代理开启条件与失败不直连规则见[代理指南](network-proxy.md)。

## 6. 备份与恢复的硬边界

**`db backup` 只备份 inbox，不包含 Matrix crypto state。不能恢复旧 crypto-state backup 后沿用同一设备。**
旧 Olm state 可能造成 ratchet rollback/key reuse；即使 schema、pickle 和文件完整性校验通过，
adapter 也不能检测结构合法的旧状态回滚。旧 crypto 副本不能作为同设备续跑备份。

- 持续保留当前 crypto state、原 pickle key 与受管凭证中的同一 token/device。
  凭证 JSON 不是 crypto backup，重启、部署或 inbox 恢复不能替换这些状态。
- crypto state 丢失、损坏或回滚后，通过 `matrix login` 建立**新的 ID、专用 device 和新 state**，
  由接收方明确核验并信任新发送身份，再重新核验本地接收设备授权。
  不能删除旧文件后用原 token/device 重建，也不能导入其他 SDK store。
  当前没有 Matrix backup、rekey 或 import 恢复命令。
- inbox 备份使用 SQLite Online Backup，不能单独复制运行中的 `.db`。
  按[运行手册](operating-runbook.md)停止并 drain **全部写入者**后恢复 inbox，
  **保留当前 crypto state 与 pickle key，不把它们回滚到 inbox 备份时刻。**
  确认原 pending IDs 实际续跑，并人工对账可能重复的远端发送。
- Ctrl-C 或 `SIGTERM` 后等待实际工作 drain 和进程退出；grace 到期只请求取消，不是硬 kill。
  锁保留到 HTTP、SDK/SQL 等实际工作结束。恢复或普通维护不能删除/替换锁、切换 live path 或同时启动新旧 writer。

## 7. 列出与终结删除 ID

```bash
PYTHONPATH=src python3 -m relay_engine matrix lsid -c runtime/relay.yaml
```

`lsid` 只读当前 YAML 结构，列出已登记的全部 Matrix clients，包括 disabled clients；
不读凭证、不发现 SDK、不访问网络或 inbox/crypto DB。登记存在不代表 Ready、provider 健康或在线。

删除前必须证明整个实例已完全停止，Runtime、控制器后台/前台任务和所有 Matrix 状态使用者均已 drain 退出；
无法证明时拒绝删除，不自动停机。所有同根状态 owner 共用根 gate，普通使用持共享 gate，终结删除须取得独占 gate。
将下列示例 ID 替换为 `lsid` 返回的实际 ID；ID 是**位置参数**：

```bash
PYTHONPATH=src python3 -m relay_engine matrix deleteid -c runtime/relay.yaml "14653128907430852617"
```

命令先展示精确的文件清单和 YAML 修改预览。只在交互终端人工输入小写 `y` 才确认；
`yes`、`Y`、非 TTY、EOF 或 Ctrl-C 均取消，不提供 `--yes` 或 force。
确认后移除该 client、关联 targets、路由中的引用、已空路由和 worker rate-limit maps 中的对应项，
清理该 ID 的凭证、crypto DB/sidecars 及锁。根共享 gate 与 retired-ID metadata 永远保留，ID 不再复用。
只有此终结操作可在独占保护下清理已退休 ID 的锁，普通运行和恢复仍须保持锁 inode 稳定。

中断后不会自动续删；核对现状，显式重试、重新查看预览并再次输入小写 `y`。
选中的 YAML、inbox、WAL/SHM 及 inbox 所有权目录不能与该 ID 的删除命名空间重叠；
冲突会在创建 inbox 所有权文件或展示删除计划前拒绝，不能用重试绕过。
删除不清空旧 inbox、历史快照或投递记录，也不将旧工作改投到新 ID；历史绑定缺失须按原恢复边界处理。
它是本地身份与配置删除，不证明远端 token 撤销或已分享的 group keys 被收回。
