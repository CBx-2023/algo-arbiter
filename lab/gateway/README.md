# D-010 模型网关

网关服务在持久、私有的 `--state` 下使用 WP1 账本。一个部署中的所有真实席位、签发器和网关进程必须共用这一目录，以便累计全局 5,000,000 token（D-016，此前为 1,000,000）。使用 D3 的 `--daemon-l0` 检查已批准的当前席位、模型、世代、凭据、审批有效期、工作卡段和卡/席位硬限额。撤销 D3 凭据或替换世代会使对应的网关凭据失效；一张卡签发多个凭据仍共用额度。

`python -m lab.gateway issue` 将随机网关凭据写入调用者指定的新文件（0600）。`serve` 只向固定的官方 HTTPS Chat Completions 路径转发，显式关闭思考模式，关闭重定向、代理环境和自动重试。`serve-fake` 用内置测试凭据，只接受指定的本地假服务。请求为 OpenAI 形状的 `POST /v1/chat/completions`，需要 Bearer 网关凭据、`model=deepseek-flash` 和显式 `max_tokens`（或 `max_completion_tokens`）；另可提供 `temperature` 及 `Idempotency-Key`。自 line P1 起还接受原生工具调用和流式请求，白名单见下文“工具调用与流式”。重用已接纳的请求键返回 409，避免再次发起可能计费的调用。网关不缓存回答正文。

## 硬预算的计量口径

上游 I/O 前，按“每段内容的 UTF-8 字节数与 NFKD 分解后字节数取较大值 + 每段 128 + 全请求 1024 + max_tokens”预留；工具相关的附加项见下文“工具调用的预留”。纯文本 system/user/assistant 对话的预留与 P1 之前完全相同。公开编码器在非思考模式将每段内容加入一次，使用固定角色、开始、结束和轮次标志。公开 tokenizer 使用无规范化、无前置空格的 byte-level BPE；从字节合并成 token 只会减少数量。网关拒绝媒体、搜索、输出模板、前缀续写和白名单之外的任何字段，输出上限由上游执行。这个推导依赖供应方遵守其文本编码与 max_tokens 契约。换模型或扩大消息类型前应重审上界。[DeepSeek V4.1 提示编码器](https://huggingface.co/deepseek-ai/DeepSeek-V4.1-Flash/blob/dba1be0a40aa45a94ad051997016db3960a90277/encoding/encoding.py) · [官方 tokenizer](https://huggingface.co/deepseek-ai/DeepSeek-V4.1-Flash/blob/dba1be0a40aa45a94ad051997016db3960a90277/tokenizer.json) · [DeepSeek usage 说明](https://api-docs.deepseek.com/quick_start/token_usage/)

卡段、席位和全局三重检查在跨进程锁内完成，确认预留已落账才调用供应方。正常结束时以 API 返回的 prompt/completion/total 三项整数确认实际用量，释放余额；缓存命中的输入同样包含在 prompt_tokens。响应丢失、使用量缺失或发送后进程中断时，全部未确定额度继续占用，重启后也不会自动退款。若供应方报告任一类别超出预留，记录实际值并停止该部署后续接纳。

`report --state DIR` 输出每次接纳及实际或未确认占用，`audit --state DIR --key-file FILE [--log-file FILE] [--stdin-log]` 在网关内扫描自己的落账与日志并仅输出检查结果。可用 `--stdin-log` 经管道逐块扫描容器日志，处理跨块字节串，输出结果及计数字节。假上游自检改为 `--fake-key`。请求、回答、Authorization、原始幂等键和上游错误正文不写账本或 HTTP 访问日志。真实 key 只由服务凭受限文件权限加载；账本中供应方标识为 SHA-256 的前 8 位。

D-010 补充 4 的轮次上限在同一接纳锁内核对。每条 `gateway-reservations` 计一轮，包括旧格式、在途及用量未确认的请求；转发前被拒绝的请求不占轮次。席位按 seat_id 跨世代、跨卡段合计；卡段按当前事件中的 revision/attempt 和已发布卡摘要计数。服务重派同一版本时继续读取原始卡的 max_turns，并从新的 attempt 计算该段用量。B18c 的每段 24 轮、同席累计最多 48 轮取自 D3 批准记录；重启、换凭据和重派均保留已耗 token 的席位与全局统计。`report` 的 `admitted_turns` 包含未确认的预留。

## 工具调用与流式（line P1，pi 1.5.2）

### 抓取到的 pi 请求
`tests/fixtures/pi-1.5.2-requests.json` 是 pi 1.5.2 发给本地转储服务的真实请求，共两次运行、5 个请求，已去掉本机路径和令牌，全程没有连接真实供应方。pi 使用契约 §3 的 `models.json`：`openai-completions`，`reasoning:false`，`maxTokens` 8192，compat 关闭 developer 角色、store、reasoning_effort 和 prompt_cache_key，`maxTokensField:"max_tokens"`。
- **顶层字段**恰为 `model`、`messages`、`max_tokens`（8192）、`stream`（true）、`stream_options`（`{"include_usage":true}`）和 `tools`。没有 `temperature`、`tool_choice` 或 `thinking`。
- **消息**：
  - `system` 的 content 为字符串；
  - `user` 的 content 为只含一个 `{"type":"text","text":…}` 的数组；
  - `assistant` 为 `{role, content}`。content 是字符串，只有工具调用时为 `null`，另带 `tool_calls:[{id, type:"function", function:{name, arguments:字符串}}]`；
  - `tool` 为 `{role, content:字符串, tool_call_id}`，不带 `name`。
- **tools**：7 个 `{type:"function", function:{name, description, parameters}}`（read、edit、write、bash、grep、find、ls），紧凑 JSON 约 5.3 KB，不带 `strict`。
- **请求头**：`Authorization: Bearer <令牌>`、`Content-Type: application/json`、`Content-Length`（没有 chunked）、`Accept: application/json`、`Accept-Encoding: gzip, deflate`、`User-Agent: pi/1.5.2 …`，以及 OpenAI SDK 的 `x-stainless-*`。**pi 不发送 `Idempotency-Key`**，网关为每个请求生成随机键，因此 pi 的每次重试都是一次新的接纳。

### 白名单（`server.payload`）
- **顶层**只允许以下字段：
  - `model`；
  - `messages`；
  - `max_tokens` 或 `max_completion_tokens`，二者只能有一个，取值 1–8192，转发上游时一律改名为 `max_tokens`；
  - `temperature`，取值 0–2；
  - `thinking`，只能是 `{"type":"disabled"}`，否则返回 403 `thinking_not_allowed`；
  - `stream`，布尔值；
  - `stream_options`，仅在 `stream:true` 时允许，只能含布尔值 `include_usage`；
  - `tools` 与 `tool_choice`。

  其他任何字段一律返回 400，例如 `store`、`prompt_cache_key`、`parallel_tool_calls`、`reasoning_effort`、`response_format`、`n`、`top_p`。`stream` 和 `stream_options` 由网关自己消费，不转发；空的 `tools: []` 直接去掉。除此之外，网关不会静默丢弃任何字段。
- **消息**最多 2048 条，请求体最多 1 MiB，因为 pi 每轮都重发完整上下文（`contextWindow` 131072）。
  - `system`、`user`、`tool` 的 content 可以是字符串，也可以是 1–256 个只含 `type:"text"` 与 `text` 的部分；后者转发前按编码器的方式用 `\n\n` 拼成一个字符串。
  - `assistant` 只能有 `role`、`content` 和可选的 `tool_calls`。`tool_calls` 有 1–32 个；每个的 id 符合 `[A-Za-z0-9_.:-]{1,128}`，且在该消息内唯一；`type` 为 `"function"`；`function` 恰好含 `name`（`[A-Za-z0-9_-]{1,64}`）与字符串 `arguments`。content 为字符串，只有带工具调用时才可以为 `null`。
  - `tool` 恰好含 `role`、`content`、`tool_call_id`。它必须紧跟在带 `tool_calls` 的 assistant 消息（或同组的 tool 消息）之后，回答其中一个还没回答的 id。在下一条非 tool 消息之前，以及在请求结尾，所有工具调用都必须已经回答。
  - 不符合以上任一条即返回 400。这在预留之前拒绝，不占额度，也不占轮次。
- **tools** 最多 32 个，只允许 `{type:"function", function:{name, description?, parameters?}}`。名称唯一，并符合同一正则；`parameters` 必须是对象。紧凑 JSON 总量超过 64 KiB 时返回 400 `tool_schema_too_large`。`tool_choice` 只能是 `auto`、`none` 或 `required`，且只能与非空的 `tools` 同时出现。

### 工具调用的预留
在原有口径之上增加以下几项。每个字符串都取 UTF-8 字节数与 NFKD 字节数中的较大值。
- **tool 消息**：加上 `tool_call_id` 的字节数。
- **回放的工具调用**：每个加 128，再加 id、名称和 `arguments` 的字节数。此外，按 V4.1 编码器的 DSML 渲染方式解析 `arguments`（编码器也接受双重编码的 JSON 字符串），每个参数另加 96、参数名和渲染后的值。字符串值按原样计；其他值按 `json.dumps` 默认的 `", "`、`": "` 分隔符重新序列化后计。
- **tools**：有 tools 时加 2048，覆盖约 1.4 KB 的固定 "## Tools" 系统提示模板，并为 tool_choice 留出余量；再加全部 function 定义按默认分隔符序列化后的字节数。

**为什么不能只按 `arguments` 的字节数预留**：编码器为每个参数渲染一组 `<｜DSML｜ parameter …>` 标签，因此大量小参数或嵌套数组渲染后可以比 `arguments` 本身长好几倍。例如 800 个小参数的 8.6 KB 参数串，渲染后约 67 KB。如果只按 `arguments` 预留，席位可以构造出突破预留的请求，触发 `bound_violation`，使整个部署停止接纳。`tests/test_pi_gateway.py` 用移植的编码器渲染整段提示，检查预留始终不小于渲染后的字节数，其中包括这类对抗性的形状。

### 上游与回答
- **上游请求**：一律是一次**非流式**请求，内容为 `model`、规范化后的 `messages`、`max_tokens`、可选的 `temperature`/`tools`/`tool_choice`，以及 `thinking:{"type":"disabled"}`。纯文本请求的上游请求体与 P1 之前逐字节相同。上游超时为 240 秒，低于 pi 默认 300 秒的 HTTP 空闲超时。
- **回答校验**：
  - 恰好一个 choice，`role` 为 assistant；
  - `content` 为字符串，有工具调用时也可以为 null；
  - `tool_calls` 最多 32 个，结构同上，id 唯一，并且只有请求提供了 tools 时才允许出现；
  - `finish_reason` 属于 {`stop`, `length`, `tool_calls`, `content_filter`, `insufficient_system_resource`}，为 `tool_calls` 时必须至少有一个调用；
  - `usage` 的三项必须存在且自洽。
- **只返回已知字段**：`id`、`object`、`created`、`model`、`usage`（三项），以及 `choices[0]` 的 `index`、`finish_reason`、`message{role, content, tool_calls[{id, type, function{name, arguments}}]}`。`reasoning_content`、`logprobs`、`system_fingerprint` 和缓存命中计数等都不返回。
- **密钥检查**：除了扫描上游的原始字节，网关还在 JSON 解码之后检查回答中的每个字符串，因为 `\u` 转义可以绕过字节扫描。

### 合成的 SSE
`stream:true` 时，网关拿到完整的非流式回答后一次性发出：状态 `200`，`Content-Type: text/event-stream; charset=utf-8`，`Content-Length` 为整个事件流的长度（不用 chunked），`Cache-Control: no-store`，发完后关闭连接。每个事件是一行 `data: <紧凑 JSON>` 加一个空行，依次为：
1. `{"id","created","model","object":"chat.completion.chunk","choices":[{"index":0,"delta":{"role":"assistant","content":<字符串或 null>,"tool_calls":[{"index":i,"id","type":"function","function":{"name","arguments"}}]},"finish_reason":null}]}`，没有工具调用时不带 `tool_calls`；
2. `{…,"choices":[{"index":0,"delta":{},"finish_reason":<原因>}]}`；
3. 仅当 `stream_options.include_usage` 为 true 时：`{…,"choices":[],"usage":{"prompt_tokens","completion_tokens","total_tokens"}}`；
4. `data: [DONE]`。

所有拒绝，无论发生在预留之前还是之后，都仍是普通的 JSON 错误（`{"error":{"code":…}}`，状态码同前），不会出现半截事件流。`RealPiTest` 验证 pi 1.5.2 能解析工具调用轮和文本轮；设置 `PI_CLI=<pi 包>/dist/bundle/cli.js` 后运行，全程离线，使用假上游。

### 假上游的工具模式（`ops/seat/fake_model.py`）
用于在 CI 中脚本化地驱动 pi，例如 line P2 的席位：

```
python -m ops.seat.fake_model --port 8001 --scenario tools --script FILE
python -m ops.seat.fake_model --port 8001 --scenario tools --policy MODULE:FUNCTION
```

`pilot` 和 `code` 两个场景保持不变，供 lite agent 使用。`--script` 和 `--policy` 只能与 `--scenario tools` 一起使用。脚本文件为 JSON：

```json
{"turns": [
  {"content": "先看看状态。", "tool_calls": [{"name": "bash", "arguments": {"command": "seat status"}}]},
  {"expect": {"last_role": "tool", "contains": "\"in_progress\""},
   "tool_calls": [{"name": "bash", "arguments": {"command": "seat run --all"}}]},
  {"content": "完成。"}
]}
```

- **轮次**：等于请求中已有的 assistant 消息条数，第一次请求为第 0 轮。轮次由请求本身决定、不保存状态，所以重试或重放同一请求会得到同一回答。脚本用完之后，回答文本 `fake-script-exhausted`。
- **每一轮**包含三个可选字段：
  - `content`：字符串；
  - `tool_calls`：`[{name, arguments}]`，`arguments` 为对象时序列化为 JSON 字符串，也可以直接给字符串；
  - `expect`：见下。

  工具调用的 id 为 `call_<轮>_<序号>`。有工具调用时 `finish_reason` 为 `tool_calls`，没有文本时 content 为 null；没有工具调用时 `finish_reason` 为 `stop`。
- **`expect`**：`last_role` 检查最后一条消息的角色；`contains` 检查最后一条消息的文本包含给定子串（数组形式的各部分以 `\n\n` 拼接）。如果不符合，或者调用了请求的 tools 中没有的工具名，就回答以 `fake-script-mismatch:` 开头的文本并以 `stop` 结束。pi 随即结束，原因留在 pi 的事件流里。
- **`--policy MODULE:FUNCTION`**：签名为 `FUNCTION(request) -> 一轮`。`request` 是网关转发给上游的请求体，已经规范化，content 都是字符串；返回值的格式与脚本中的一轮相同，但不处理 `expect`。模块必须能从 `PYTHONPATH` 导入，容器内为 `/app`，例如 `ops.seat.pi.fake_policy:respond`。
- **用量**：`prompt_tokens` 为所有消息内容、工具调用参数和 tools 的字节数除以 4（取整），`completion_tokens` 为回答 JSON 的长度除以 4 再加 1。这始终低于网关的预留。
- **它也检查网关**：如果上游请求中出现 `stream` 或 `stream_options`，`model` 不是 `deepseek-flash`，或者没有关闭思考，就返回 400。

### pi 侧需要知道的
- stdin 不是终端时，pi 会读取 stdin。席位里必须以 `stdin=/dev/null` 启动 pi，否则它会一直阻塞。
- pi 默认对 429 和 5xx 做最多 3 次 agent 级重试（设置项 `retry.enabled`、`retry.maxRetries`），每次重试都是一个带新随机键的新请求。因预算被拒的 429 不占轮次，也不产生用量；上游未确认的 502 按预留计费。是否在席位的 pi 设置中关闭重试，由 P2 决定。
- pi 发送的 `max_tokens` 为 `min(8192, contextWindow - 估计输入 - 余量)`，接近上下文窗口时会变小。压缩（compaction）请求同样经过网关，由同一段 openai-completions 代码构造（读源码可知，但没有单独抓取）。
