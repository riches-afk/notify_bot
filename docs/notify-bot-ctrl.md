# notify_bot_ctrl 操作指南

`notify_bot_ctrl` 在固定 workspace 中提供交互控制台和一次性命令，复用既有 `relayctl`
操作，一个 workspace 管理一个后台 Runtime 绑定。SQLite 仍是已接收工作的事实来源，
消息、重试、snapshot 和 checkpoint 仍由既有 durable flow 管理；Matrix 使用按 client ID 派生的受管身份文件。
通用配置、DLQ、存储与备份恢复见[运行手册](operating-runbook.md)。

## 1. 入口与固定工作目录

使用已准备好依赖的 Python 环境，从仓库根目录执行：

```bash
PYTHONPATH=src python3 -m relay_engine.cli_ctrl --help
PYTHONPATH=src python3 -m relay_engine.cli_ctrl
```

已安装到预期环境时，可将源码前缀替换为 `notify_bot_ctrl`；旧引擎入口和 `relayctl` 仍可用。
无命令时要求 stdin/stdout 为可用交互 TTY，否则返回 `2`；打开 `notify> ` 不启动 Runtime
或访问 provider。入口后附命令会执行一次并返回；`--help` 不创建 runtime 目录或读取凭证。
完整命令、参数和副作用以 `help`、`help start`、`help dlq requeue` 等内置帮助为准，
也可在源码入口后使用这些命令或对应的 `--help`。

workspace 默认取调用时工作目录，也可用外层 `--workspace` 显式选择，进入后固定路径与目录身份。
所有子命令和 Runtime 使用该 cwd；相对配置、凭证、日志及 `storage.sqlite_path` 按 workspace
解析，不按 YAML 所在目录解析。`--workspace` 不负责查找 Python 包。

## 2. 配置选择与受管身份

先在 `runtime/` 下准备获准的操作 YAML、私有目录和真实凭证，不用示例 provider 地址或
placeholder 启动。Matrix 根 `matrix.base_path` 默认 `runtime/matrix`，`matrix: {}` 有效。
Direct mutating engine provider operations require an existing, effective-UID-owned `0700` root.
The controller's explicit first-use creation exception is described in
[local repair](#controller-diagnostics-and-local-repair); manual preparation is in the
[Matrix guide](matrix-e2ee-runbook.md#2-受管身份与只读检查).
以下是已备好配置并完成身份登记、人工添加路由后的 REPL 用法：

```text
config use runtime/relay.yaml
settings show
config preflight
start
process status
quit
```

`config use` 校验本地文件引用后保存配置路径，不证明 YAML 可运行或身份 Ready。
单条命令显式 `-c` 优先于会话选择和持久默认；外层 `-c` 只覆盖本会话，
交互中的 `config use` 同时更新当前选择。`settings show` 显示配置路径与等待默认值，没有凭证选择。
Matrix 身份操作中的“当前选中配置”就是 `config use` 或会话 `-c` 选定的 YAML，
不是从正在运行的 launch 推断的配置；login/resume/deleteid 只允许在实例已完全停止的 idle 状态执行。

Matrix client ID 是自动生成、稳定且退休后不复用的 uint64 十进制字符串，YAML 和参数均须引用。
凭证与 crypto 路径自动派生为 `credential/<id>.json` 和 `crypto/<id>/`。
`start/run` 按 client 读取各自 Ready 文件，保留 SAS schema 1 或 TOFU schema 2 的信任语义；
不做全局环境合并或 fallback。子目录按需创建为 `0700`、文件 `0600`，已有身份丢失 crypto 不会被重建。
不自动加载 `.env`；其他插件继续使用自身环境引用，秘密不写入 argv、YAML 字面量或历史。

`config check` 只读检查 YAML、schema、引用、binder metadata 与本地 Matrix Ready 文件及绑定；
其他插件检查所需环境名称。它不加载 Matrix SDK、不访问网络或 inbox/crypto DB、不创建目录，可能导入受信任插件。
`config preflight` 进一步检查启动所需的相关秘密与本地约束，不构造 live clients、不创建或迁移 inbox。
两者成功均不证明认证、provider 可达或投递成功，实际 `start/run` 仍执行 Runtime 启动检查。
冷 `status/health`、queue/DLQ 和结构化 `matrix lsid` 不读 Matrix 凭证、不发现 SDK/plugins；
存储写操作和人工 Matrix 维护仍须满足各自的授权、历史绑定和停机要求。

Help and one-shot `status`, `health`, `queue list`, `dlq list/show`, `config check` and
`matrix lsid` bypass controller creation, repair prompts and operation admission.
Forwarding keeps the configuration precedence above, reading existing controller settings
only when needed for the default; an unsafe existing controller path is not treated as absent.

## 3. 启动、观察与停止

`start` 创建独立 session 的子进程，stdin 为 DEVNULL，stdout/stderr 写入私有 launch
`output.log`。重复 start 只观察相同绑定；冲突绑定或未解决 launch 阻止重复创建。
`run` 为附着终端的前台操作，Ctrl-C 后等待 drain 和物理退出才回到提示符；存在 managed
或未解决 launch 时拒绝附着 run。两者都可能创建或迁移 inbox，并立即续跑已有 pending 工作。

`process status`、`wait`、`recover`、`stop` 使用已记录的 launch/DB 绑定，即使原 YAML 或
凭证已变更、删除仍可核验旧任务；普通 `status`、queue/DLQ 查询继续使用所选 YAML。
readiness 要求已登记且未退出的精确 child、预期 DB identity、同一 engine run_id、
phase `running`、成功的 fresh cold DB probe 和含端点 `0..15` 秒的 `CLOCK_BOOTTIME` 心跳年龄。
spawn 成功、别的健康进程或单独新鲜 sidecar 均不够，也不证明 provider 健康或消息送达。

启动观察默认 `30` 秒，stop、reload、wait 默认 `60` 秒，`--wait-seconds` 为正有限秒数。
这些是控制台观察期限，不改变 engine 默认 `30` 秒 shutdown grace，也不是硬停止期限。
启动 ready 或完成停止返回 `0`，失败或 pending 返回 `1`，参数错误返回 `2`。
timeout 仍为 pending；重复 Ctrl-C 或 stop 不撤销已保存请求，也不重置首次 engine grace。

`stop` 先保存请求，再经核验的进程句柄请求 graceful SIGTERM；child 尚未登记时等待其消费请求，
不能猜 PID 发信号。完成停止必须同时确认物理退出和 launch reservation 释放，包含解释器 finalizers；
Runtime stopped 或 engine owner 释放不够。未登记但 reservation 仍持有时也不能另启 replacement。
附着任务与身份变更同样保留 foreground reservation 到物理退出，不会隐式停旧 Runtime 做维护。

普通 `exit/quit`、空输入 Ctrl-D 保留后台 Runtime；`exit --stop` 仅在完成停止后退出，
超时或中断留在提示符。前台 run 不承诺控制台或 SSH 退出后存活。
detached session 仍受主机 logout 策略影响，`systemd-logind KillUserProcesses` 或登录 cgroup
清理可结束它；需按目标主机策略安排运行，控制器当前没有常驻 supervisor 或自动重启。

## 4. reload 与中断恢复

`reload` 默认沿用 active launch 的配置引用，不采用后来更改的选择或外层默认；
更换候选须在该条命令显式传 `-c`，Matrix 身份始终从候选配置的受管路径读取。
它要求同一 DB 路径、父目录和文件身份；换库应先 stop，再选择配置并 start。

reload 先 preflight 并固定完整配置文件 digest，失败时保留旧进程；之后再次核验、保存停止请求，
等待旧进程物理退出及 reservation 释放，确认候选与 DB 绑定未变后 fresh start 并等 readiness。
Candidate local prerequisites are checked before requesting the old process to stop;
any repair consent remains bound to that candidate configuration.
digest 覆盖整个文件，不能用省略 source options 的 routing snapshot hash 替代。
preflight、停止和新启动共用一个观察预算。停止后文件变化、预算耗尽或新启动失败可能留下
stopped/pending；没有 rollback、旧配置自动重启、force kill 或自动重放。无 active launch 时提示 start。

中断后先看 `process status`，再用 `recover` 核对并保存观察结果；它不 signal、启动、重新登录、
requeue 或 replay。`wait` 只观察，不发信号，也不继续中断 reload 的后半段。
旧任务仍在时选择 wait 或显式 stop；确认已退出且 reservation 释放后，才显式 start。
重开控制台通常不能取得 orphan 的真实 OS exit code，应保留 unknown，不从 Runtime stopped 推定 `0`。
身份、namespace、reservation 不符或记录损坏时保留状态排错，不删锁或 force-clear。
前台副作用中断后核对原命令的持久结果；onboarding 显式 resume，备份重试选新目标，不重放命令。

## 5. Matrix login / resume / lsid / deleteid

先停止并 drain 所有状态使用者，保留当前凭证、crypto store、pins 和 TOFU baseline。
`matrix login` 与 `matrix resume` 转发到主 CLI 的交互式流程，不使用独立脚本。
login 自动生成 client ID 和路径，隐藏输入现有账号密码；Ready 后才向当前选中的 YAML
追加 client 与最小 target。可加 `--trust-mode sas|tofu` 和 `--target-id ID`，省略模式默认 SAS。
在控制台中先选定配置，然后按需执行以下命令，`CLIENT_ID` 须替换为生成的字符串 ID：

```text
config use runtime/relay.yaml
matrix login
matrix lsid
matrix resume --client-id "CLIENT_ID"
```

一次性入口同样可用：

```bash
PYTHONPATH=src python3 -m relay_engine.cli_ctrl matrix resume -c runtime/relay.yaml --client-id "CLIENT_ID"
```

resume 保留同一 token/device、pickle key 和 crypto state；若仅 YAML 发布失败则完成发布，不再次登录。
`login_pending` 的不确定认证仍须先在 homeserver 对账，不能删除文件后重登。
成功后人工按返回的 target ID 添加路由，再显式 `config check`、`start`；不会自动建立路由、reload 或 run。
密码仅输入隐藏提示，不输入 `notify> `、argv 或历史；Ctrl-C 后等待 physical drain 和终端恢复。
两种模式不打开 inbox、不发送 room data/group keys 或 test-send。
SAS/TOFU 的信任与恢复边界见 [Matrix 手册](matrix-e2ee-runbook.md#3-交互式-onboarding)。

`matrix lsid` 只读所选 YAML 结构，包含 disabled Matrix clients，不读凭证或数据库。
终结删除使用位置参数，下面的示例 ID 须替换为实际 ID：

```text
matrix deleteid "14653128907430852617"
```

删除要求已证明实例完全停止，不会自动 stop；所有同根 owners 使用共享 gate，删除持根独占 gate。
先查看精确文件与配置修改预览，仅人工输入小写 `y` 确认，`yes`、`Y`、非 TTY、EOF、Ctrl-C 均取消，
没有 `--yes` 或 force。移除 client、关联 targets、路由引用、空路由及 worker rate-limit maps 对应项，
清理该 ID 的文件与锁，保留根共享 gate 和 retired-ID metadata；旧 inbox 与历史不删除、不改投。
中断后须显式重试并重新输入 `y`，详见[完整删除边界](matrix-e2ee-runbook.md#7-列出与终结删除-id)。

## 6. 历史、日志与私有状态

每行只执行一个 argv 命令，不调用 shell；支持引用路径、转义空格、Tab 补全和 Ctrl-R 历史检索，
不支持管道、重定向、命令串联或 shell expansion。提示符 Ctrl-C 清除输入，wait 中 Ctrl-C 只中断观察。
历史最多 `200` 条，只保存可证明安全的完整可执行行；含路径、IDs、指纹、秘密、未知命令或
任意自由文本的整行不进入内存/磁盘，载入时再次过滤。`history clear` 同时清空内存与磁盘历史。

`logs` 仅查看当前记录 launch 的捕获输出，固定 launch 与 inode，reload 后不自动切换；
控制字符会转义，长行与读取窗口可能截断。`logs --follow` 的 Ctrl-C 只结束查看，不停后台任务。
配置 `engine.log_file` 时引擎 JSON 仍写原 sink，捕获 stderr 不等于完整引擎日志。
当前没有日志轮转或大小上限；按[日志指南](logging.md)监控空间，停止并 drain 后维护工件，
不分享凭证、完整 URL、payload 或 raw SDK logs，插件输出也不保证 secret-free。

### Controller diagnostics and local repair

Command error reports retain `result`, `category` and `next_action`. The additive `diagnostic`
provides a stable `code`, fixed safe `summary`, `stage`, `operation`, `resource` kind and
optional relative `path`, typed `detail`, normalized `os_cause` when observed, and `effects`.
Lifecycle reports may also provide a top-level `log_reference` to the launch output.
These fields describe observed local facts. Missing effect fields remain unknown;
for example, `record_replaced: true` alone does not confirm durability, and
`signal_sent: true` does not prove physical exit or reservation release. Pending readiness
or an observation deadline does not prove failure, provider health or remote delivery.

The same legacy ownership classification now distinguishes these cases. Selected fields
are shown below; JSON permission modes are integers, interpreted here in octal.

| Legacy fields | Concrete diagnostic fields | Meaning |
| --- | --- | --- |
| `result=failed`, `category=ownership` | `code=path_missing`, `operation=lstat`, `resource.path=runtime/notify_bot_ctrl`, `os_cause=not_found` | The required controller directory is absent. Only eligible first-use setup may create it. |
| `result=failed`, `category=ownership` | `code=path_mode_mismatch`, `operation=validate`, `resource.path=runtime/notify_bot_ctrl`, `detail.actual_mode=493`, `detail.expected_mode=448` | The directory is `0755`; the required mode is `0700`. |

For eligible missing paths or mode mismatches, the controller prints the diagnostic and
an exact `repair_preview` plan to stderr before asking for approval. The preview identifies
each relative path, operation, prior observation and target mode. Only a complete lowercase
`y` line approves it, and both stdin and stderr must be terminals. `Y`, `yes`, a blank or
whitespace-padded reply, EOF, Ctrl-C or a non-TTY stream authorizes no changes. There is no force/automatic approval
flag, separate repair command or `/dev/tty` fallback.

Repair can explicitly bootstrap an absent or existing empty controller root and its initial
stable locks, or adjust only the inspected, owned paths listed in the plan. Directories use
`0700`, files `0600` (JSON mode values `448` and `384`). A nonempty root with a missing stable
lock is refused. Symlinks, hardlinked files, foreign owners, busy locks or changed pinned
identities are refused; repair never uses `chown`, `sudo`, recursive `chmod`, lock removal
or crypto recreation.

Before controller `start`/`run`, prerequisites cover the selected database parent and any
needed Matrix root. Consent is bound to the selected configuration and pinned paths;
changes across approval are refused. A missing database parent is eligible only for first
use, never to replace a lost historical database parent or locks. A needed Matrix root may
be created only with explicit first-use approval and no registered Matrix clients,
including disabled clients. Existing identity crypto and historical locks are never recreated.
Direct engine `config check`/`run` keep their existing validation and execution behavior;
the controller owns these repair prompts.

The stderr repair receipt records consent, completed actions and any failure or cleanup
diagnostic; completed actions alone do not prove durability. After successful apply and
cleanup, the controller rechecks only safe setup
before entering the original command once. Failure or partial application preserves
completed changes and stops continuation; inspect the receipt before an explicit retry.
Repair never restarts an old launch or replays a command that has already begun side effects.

控制器状态位于 `runtime/notify_bot_ctrl/`，只保存选择引用与生命周期绑定，不复制 YAML 或秘密。
`runtime/` 与控制器目录须为 effective-UID-owned `0700`，状态、锁和输出文件为 `0600`，拒绝
symlink/hardlink、错误 ownership/provenance 和未知格式；不手改损坏记录或删除状态绕过冲突。
不读取或迁移旧 version-1 控制器记录，旧格式和旧 Matrix 配置明确拒绝。
旧部署须通过原版本或原管理方式核验并停止；新版本不承诺管理旧记录中的进程，不能删记录绕过它们。
普通运行和恢复中锁须保留稳定 inode；终结删除只可在根独占 gate 下清理该退休 ID 的锁，
根 gate、控制器锁与 engine `owner.lock` 不属于清理范围。engine `owner.lock` 仍协调跨 workspace 的 Runtime/migration，
不替代 crypto locks，也不能阻止任意 SQLite writer。外部 Runtime 仅由原 owner 管理，不自动 adopt/signal。
managed lifecycle 当前要求可工作的 Linux pidfd，能力检查失败不创建子进程，查询仍可用；
SIGTERM 只发给精确身份核验后的 pidfd，没有数字 PID、进程名或进程组信号 fallback。
