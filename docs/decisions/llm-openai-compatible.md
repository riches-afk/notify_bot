# 独立 OpenAI-compatible LLM 服务

## SDK 选择与能力边界

服务使用 `openai==3.60.0` 的公开 `AsyncOpenAI` 和 `DefaultAsyncHttpx2Client`。
原生 HTTP 依赖 `httpx2` 由 SDK 间接提供，现有其他传输依赖仍服务于各自绑定。
相较于原先的私有传输方案，原生 helper 让 SDK 负责认证、序列化、连接池、解析和重试，
避免维护传输桥接、严格 wire parser 与第二套重试引擎。SDK 导入留在 infrastructure，
application 只组合配置与资源所有者，公共协议和返回值不依赖 SDK。

唯一业务方法是异步单轮 `complete`，内部调用一次
`chat.completions.create(..., stream=False)`，内部重试由 SDK 独自负责。
每次请求只有可选 system 和一条 user 消息，不保存会话历史、不自动切换 node，
不提供流式输出、工具执行或模型发现，也没有 LLM CLI、插件或 Runtime 自动接入。
未配置的生成参数保持省略，使用 SDK/provider 的原生默认行为。

可选顶层 `llm` 使用同一份 `relay.yaml` 和 `RelayConfig`，不另建 LLM 配置文件。
pipeline `run` 不会因此发起推理。没有 SQLite 状态或迁移；`llm` 不进入 routing snapshot，
仅修改 LLM 设置不会改变历史快照内容或哈希。省略或设为 null 时保持旧配置序列化。
字段、默认值、名称检查与实际凭证预检见[配置指南](../configuration-validation.md#independent-llm-nodes)。

## 公共调用

`relay_engine.application.llm.open_llm(config_path: Path, *, environment: Mapping[str, str] | None = None)`
是异步 context manager，产出 `LlmService`。进入时创建本地客户端和连接池，不做 DNS、
模型探测或推理，也不初始化 pipeline、插件 registry 或 SQLite；成功进入不证明 provider 可用。
它校验整份根 schema，独立预检 LLM 凭证，不要求无关 pipeline 的运行检查或密钥。

`LlmService.complete(prompt: str, *, system: str | None = None, node: str | None = None) -> LlmReply`
是异步方法。prompt 和提供的 system 必须为非空白有效 Unicode，接受后原样发送。
`node=None` 使用精确配置的 `default_node`；显式 `node="secondary"` 选择同名节点，
未知名称报错，不按配置顺序或失败情况选择其他节点。

从仓库根目录、已准备项目依赖的 Python 环境使用下例。先在实际操作文件
`runtime/relay.yaml` 配好 `llm` 的真实 HTTPS API root、model 与所需环境密钥，
保留同文件中的其他 relay 配置；受版本管理的 `.example` 地址和演示 model 不可用于推理。
prompt 与 system 是调用方明确提供的单轮输入：

```python
import asyncio
from pathlib import Path

from relay_engine.application.llm import open_llm
from relay_engine.domain.llm import LlmError


async def main() -> None:
    config_path = Path("runtime/relay.yaml")
    prompt = "Explain why TLS certificate verification matters in one sentence."
    system = "Answer concisely in English."
    async with open_llm(config_path) as service:
        try:
            reply = await service.complete(prompt, system=system)
        except LlmError as error:
            print(f"code={error.code} status={error.status_code}: {error.message}")
            return
        print(reply)


if __name__ == "__main__":
    asyncio.run(main())
```

若要显式选择示例中的另一个节点，可将调用写为
`await service.complete(prompt, system=system, node="secondary")`。
上例顺序等待唯一调用完成后退出；`print(reply)` 使用隐藏文本与 provider 元数据的安全 repr，
业务正文通过 `reply.text` 显式读取，不要把正文写入诊断日志。
配置或凭证预检失败使用安全的 `ConfigurationError`，发生在原生客户端创建之前。

## 返回值与错误

不可变 `LlmReply` 包含 `text`、`node`、`finish_reason` 和 `complete`。
`finish_reason="stop"` 表示 `complete=True`，允许空字符串；`"length"` 保留部分文本并设为
`complete=False`，原生解析为 null 的 content 转为空部分文本，不自动续写。
可选 `model`、`response_id`、`usage` 仅保留可用 provider 数据；`LlmUsage` 的
`prompt_tokens`、`completion_tokens`、`total_tokens` 各自可为 `None`，不推算缺失总数。
reply repr 隐藏正文及这些元数据，usage repr 也隐藏计数；显式读取仍由调用方负责保密。

预期失败使用 `LlmError`，只有安全 `code`、可选整数 `status_code` 和固定 `message`；
`str(error)` 返回固定消息，不包含 provider 原文、请求体或 SDK 响应对象。

| 情况 | `code` |
| --- | --- |
| 输入无效、未知节点、context 已退出 | `invalid_request`、`unknown_node`、`service_closed` |
| 最终 HTTP 401 / 403 / 429 | `authentication_failed` / `permission_denied` / `rate_limited` |
| 最终 HTTP 5xx / 其他拒绝状态 | `provider_error` / `request_rejected` |
| SDK 网络阶段超时 / 连接失败 | `request_timeout` / `connection_failed` |
| 外层逻辑预算到期 | `total_timeout` |
| 无法使用的解析结果 / 拒绝或 content filter / 工具或其他不支持的结果 | `invalid_response` / `refused` / `unsupported_response` |

HTTP 错误携带最终 status，其余通常为 `None`；429 也可能表示额度问题。
分类发生在 SDK 内部重试结束后，不报告准确尝试次数或自定义 retryable/停止原因。
结果检查只覆盖消费字段，不重建原始 JSON 的严格类型或 missing/null 区别。
调用方取消和未识别的程序错误继续传播。

服务不记录 prompt、reply、密钥、完整 URL 或预期 SDK 错误原文，并在其拥有的构造、调用和
关闭期间按 context 过滤指定 SDK/HTTP logger。该范围不保证任意第三方或插件日志安全，
也不全局关闭 SDK 日志。调用方记录错误时只使用上述安全字段。

## 传输、环境与原生行为

每个 node 复用一个原生客户端，直连且开启 TLS 证书校验，显式设置
`trust_env=False`、`follow_redirects=False`，不传入代理。独立 LLM 按设计绕过
`network.proxy`，也不读取 HTTP 环境代理；没有 LLM SOCKS5 或代理远端 DNS 能力。
同文件启用 pipeline 代理本身不阻止 `open_llm`，边界见[代理指南](../network-proxy.md)。

API key 与 base URL 显式传入。只捕获配置引用的不同密钥，各值读取一次；`environment=None`
使用进程环境，显式空映射不会回退。密钥通过非空白、header-safe ASCII 检查后原样保留，
不加载 `.env`。进程 `OPENAI_CUSTOM_HEADERS` 非空时，即使提供独立映射也在构造前拒绝；
缺失或空值可接受，进程 headers 不被修改。

连接池默认值、cookie、URL 规范化和 SDK 可选账户环境设置沿用原生库行为。
`trust_env=False` 不隔离 SDK 自己的环境读取，也不承诺无 cookie。
普通响应及错误体由原生库缓冲，没有项目设置的字节或解压内存上限；
`max_output_tokens` 不能充当响应字节或进程内存上限。

## 重试、超时与关闭责任

`max_retries` 默认 `2`，表示首次请求之后的 SDK 重试次数；`0` 禁用重试。
连接失败及符合 SDK 策略的状态、退避和 Retry-After 均按原生行为处理，项目不再额外重试。
重试可能重复生成和计费，没有幂等或远端恰好执行一次保证。

每个节点有独立 `max_concurrency` 信号量，许可覆盖整个 SDK 调用及内部重试。
外层 `timeout_seconds` 包含等待许可、网络调用和重试退避；
`request_timeout_seconds` 约束 SDK 网络阶段，不是整次 attempt 的截止时间。
原生连接池容量沿用库默认值，不等于逻辑并发数。
外层超时与调用方取消都是协作取消，清理可能超过预算，也不能证明 provider 已停止执行。
它们不是远端取消或硬 wall-clock 保证。

调用方必须在离开 `open_llm` 前停止提交新调用，等待全部在途调用完成，
或逐个 `cancel()` 后 `await asyncio.gather(*tasks, return_exceptions=True)`。
服务不登记、自动排空业务调用，不提供公共 close 或任意并发 close 保证。
资源所有者先标记服务关闭，后续及排队调用重新检查后报错，不再进入 SDK；
它负责部分构造失败与正常退出的原生资源关闭，即使反复收到取消也等待 physical close 完成。
已有业务异常或取消保持首要身份；无此前失败时保留关闭过程中的首个失败。
