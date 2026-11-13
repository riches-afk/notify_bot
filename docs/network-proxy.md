# 全局 SOCKS5 网络代理

在操作配置的顶层设置 `network.proxy.enabled: true`，为引擎支持的网络传输统一指定 SOCKS5 代理。
开关默认 `false`；省略 `enabled` 或设为 `false` 都不启用引擎显式代理。
这不是整台机器的系统代理，不接管其他进程或任意插件的网络访问。
关闭或不配置 `network.proxy` 时，保持引入显式代理前的行为，不新增对任意第三方 SDK 环境代理行为的保证。

## 配置与凭证

把下列块加入另行准备的操作 YAML，与 `engine`、`storage` 同级。
示例端点是本机监听地址，不表示该处已有可用代理；请按实际环境确认地址。

```yaml
network:
  proxy:
    enabled: true
    url: socks5://127.0.0.1:1080
    username_env: RELAY_PROXY_USERNAME
    password_env: RELAY_PROXY_PASSWORD
```

- 配置 `network.proxy` 时，`url` 仍为必填，关闭代理也不例外；它只表示代理端点，
  不支持内嵌用户名或密码，也不支持 path、query、fragment。
- `username_env` 与 `password_env` 可选，但必须同时配置或同时省略。
  无认证代理应省略这两项；需要认证时，填入的是环境变量名称，不是凭证值。
  启用代理时，实际用户名与密码各须为 `1..255` 个 ASCII 字节；这是各 SDK 共同支持的认证范围，值不会被自动裁剪。
- 关闭时可保留端点与成对认证引用，仍校验端点格式与引用配对，但不检查代理环境名称是否存在、不读取代理凭证值，
  也不施加代理专用的 Apprise、自定义 execution registry 或 `Runtime.session_factory` 限制。
- [.env.example](../.env.example) 列出这两个可选名称，程序**不会自动加载 `.env`**。
  实际凭证由进程环境或 secret manager 注入，不写入 YAML、日志、终端记录或工单。
- 启用后，目标主机名统一交给代理远端解析。适配器按各 SDK 要求规范化 SOCKS URL 拼写，
  不因 SDK 差异改用本地目标 DNS，也不要求逐个适配器配置代理。

[Polymarket → Matrix 示例](../configs/polymarket-matrix.example.yaml) 中的可选代理块已全部注释，
默认不启用代理。需要时在自己的操作配置中取消该块的注释，并按认证方式保留或移除两项凭证引用。

**兼容性变更**：旧配置若只设置 `url`（及可选认证引用）而没有 `enabled`，现在不会启用显式代理。
要继续使用 SOCKS5，须补上 `enabled: true`。

## 覆盖范围与拒绝绕过

- 仅当 `network.proxy.enabled: true` 时，受支持的 HTTPS 采集、WSS 流与 Matrix E2EE 发送统一使用全局代理。
  Matrix 网络运维 `matrix provision`、`matrix devices`、`matrix trust`
  **使用与发送相同的代理**，不能另走直连。
- `matrix inspect`、`matrix untrust` 保持离线，不读取或要求代理凭证值。
  它们原有的本地身份与 Matrix 环境值要求不变，详见 [Matrix 手册](matrix-e2ee-runbook.md)。
- 显式 SOCKS5 模式不自动发现 `HTTP_PROXY`、`ALL_PROXY` 等环境代理，不修改进程环境或全局 socket 行为。
  代理连接、认证或传输失败时，**绝不回退直连**。
- 启用代理时，拒绝调用者提供的 execution registry 与 `Runtime.session_factory`，
  即使其中使用内置插件名称也不能绕过检查；不支持的已启用 Source/Client 插件同样拒绝启动。
  关闭或未配置代理时，这些注入入口保持原有行为；不能把全局配置当成任意插件代码的沙箱。

### Apprise 的重要限制

**Apprise `2.1.0` 没有受支持的显式代理注入接口。全局代理不表示所有 Apprise 目标已实现 SOCKS5 发送。**
设置 `network.proxy.enabled: true` 时，只要仍启用 Apprise 或其他不支持该策略的网络绑定，
启动就会在打开 SQLite、创建运行任务之前失败，而不是让这些绑定静默直连。
不要依赖环境代理或全局 socket 修改来绕过这一限制。
关闭或未配置 `network.proxy` 时，旧 Apprise 配置保持原有 SDK 行为，不属于此处的显式 SOCKS5 保证范围。

## 检查、历史数据与安全边界

`config check` 仍离线校验配置，仅在启用代理时检查代理认证所引用的环境名称是否存在，不读取秘密值，不访问代理或 provider，
不打开 SQLite；成功不代表代理可达、认证有效或运行时网络绑定受支持。
启用代理后，实际运行及 Matrix 网络运维才解析所需代理凭证值，离线 Matrix 操作不因此增加代理凭证要求。
命令形式沿用 [运行手册](operating-runbook.md#2-启动前检查)，不需要新增代理 CLI flags。

代理只改变运行时传输，不写入历史 routing snapshots，也不参与 `route_config_hash`。
启停代理、调整代理端点或代理凭证不会改写历史路由；旧待办工作仍按原有历史路由和当前运行时传输策略处理。

以下安全与运行契约不因代理而放宽：

- TLS 证书校验保持开启。WSS 同源与禁止降级的限制不变，
  仍只有 `WebSocketSupervisor` 负责持续重连。
- Matrix 强制 E2EE、逐设备双指纹 pins 与出口请求限制保持不变，不允许明文或越权 key-sharing。
- 原有 retry、timeout、租约和停机物理 drain 规则不变；代理不会带来硬停止或 exactly-once 保证。
- 代理可见目标路由元数据。TLS 与 E2EE 不构成完整匿名性保证，
  不应在日志或检查输出中粘贴真实凭证、完整代理 URL 或目标 URL。
- SOCKS5 本身不加密到代理的认证交换；请使用可信本地代理或受保护的代理网络链路。

## HTTP 代理实现与升级边界

`http_json_poll` 与 `polymarket_top10` 的显式代理路径使用公开 API 桥接：
`httpx.AsyncBaseTransport` 通过 `httpcore.AsyncConnectionPool(network_backend=...)` 管理 HTTP 连接，
由 `httpcore.AsyncNetworkBackend` 实现调用 PythonSocks asyncio 的公开 `Proxy.connect()`，
再把已协商的 socket 交给标准库 `asyncio.StreamReader` / `StreamWriter`，实现公开的 `httpcore.AsyncNetworkStream`。
该路径不依赖 trace 事件或 payload 修改，不读写 SDK 私有连接池，也不手写 SOCKS parser。

PythonSocks 处理合法 TCP 分片；协商 EOF、拒绝和认证失败经公开异常映射为脱敏的 `SourceError("request")`。
每次采集保持单次请求，协商失败不隐藏重试，也不回退直连；目标 DNS 仍由代理解析。
代理连接、SOCKS 协商、socket 接管与 TLS 握手共用 connect 预算，TLS 证书校验与重复取消下的物理 drain 保持不变。
未启用代理时仍使用默认 HTTPX transport；`SourceRunner` 与 `PollingTasks` 的调度和失败处理策略不变。

当前依赖声明为 `httpx>=0.28.1,<0.29`、`httpcore==1.0.9`、`python-socks[asyncio]==3.2.1`
与 `aiohttp-socks==0.12.0`，以 [pyproject.toml](../pyproject.toml) 为准。
`httpcore` 固定版本限定公开桥接的兼容边界，不是 trace 事件契约；本功能不依赖 HTTPX SOCKS extra 或 `socksio`。
既有 Matrix 依赖不变，依赖声明与锁文件更新不表示运行环境中的包已安装、卸载或升级。

升级 HTTPX、HTTPcore、PythonSocks 或修改 HTTP 桥接时，须重新验证以下边界；列出用例不代表已通过升级验收：

- [test_proxy_negotiation.py](../tests/sources/test_proxy_negotiation.py)：真实协商中 method、auth、CONNECT 回复的合法分片，
  IPv4、域名与 IPv6 回复，以及 EOF、畸形回复、拒绝、认证失败、取消、单次尝试、秘密脱敏与禁止直连回退。
- [test_source_proxy_recovery.py](../tests/application/test_source_proxy_recovery.py)：通过实际 Source、`SourceRunner`、
  `PollingTasks` 与 SQLite，检查协商 EOF 时不提交事件或 checkpoint、不触发 fatal，下一次显式 tick 可恢复，且同一 tick 不隐藏重试。
- [test_http_proxy_backend.py](../tests/sources/test_http_proxy_backend.py)：公开异常映射、socket 接管时的重复取消与清理所有权，
  以及拒绝不支持的 backend 绑定。
- [test_http_proxy_stream.py](../tests/sources/test_http_proxy_stream.py)：共享 connect/TLS 预算、有界读取、空闲数据与 EOF 可读性，
  以及首个失败身份保留、重复取消和物理 drain。
- [test_http_proxy_transport.py](../tests/sources/test_http_proxy_transport.py)：请求、响应流和关闭边界的异常映射，
  健康 keepalive 复用、空闲 EOF/非请求数据后的连接淘汰，以及取消与清理错误的先后关系。
- [test_http_proxy.py](../tests/sources/test_http_proxy.py) 与
  [test_polymarket_proxy.py](../tests/sources/test_polymarket_proxy.py)：认证、远端 DNS、禁止直连回退、TLS、限额、握手超时与 socket drain。

这些 HTTP 用例不能代替 WSS 或 Matrix 的传输升级回归。

本文说明配置契约与限制，不是代理连通性、真实 provider、wheel、跨平台或负载验收记录，
也不扩大既有批准或 QA 证据的适用范围。
