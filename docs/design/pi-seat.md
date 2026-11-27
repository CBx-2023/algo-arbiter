# pi 席位：用开源 pi coding agent 驱动 DeepSeek（契约）

作者：Claude。用户于 2026-11-27 决定：把容器席位里的"大脑循环"从自写的 `lab-lite-agent` 换成成熟的开源 **pi**（`@earendil-works/pi-coding-agent`，MIT 许可），继续使用 DeepSeek。网关、计量、隔离、守护进程、holdout 和评测**一律不变**，换掉的只是容器里的智能体。

## 1. 版本与来源
- 固定为 **pi 1.5.2**（2026-11-10 发布，距今已超过两周；不用最新的 1.6.x）。安装用提交进仓库的 `package-lock.json` 执行 `npm ci`，镜像在构建时联网，运行时不联网。
- Node：官方 `node:22-bookworm-slim` 镜像，按摘要固定。

## 2. 网关（line P1，`lab/gateway`）：在 OpenAI chat-completions 子集之上，新增工具调用与流式
现有的限制、计量、轮数上限、强制关闭思考、只返回已知字段，**全部保留**。新增的能力：

- **请求**：
  - 允许的消息角色为 `system`、`user`、`assistant`、`tool`；`user` 和 `system` 的 content 可以是字符串，也可以是只含 `{"type":"text","text":…}` 的数组；
  - `assistant` 消息可以带 `tool_calls`：`[{id, type:"function", function:{name, arguments:str}}]`；
  - `tool` 消息带 `tool_call_id` 与 content；
  - `tools` 只允许 `type:"function"` 的项，最多 32 个，schema 总量不超过 64 KiB；`tool_choice` 为 `auto`、`none`、`required` 或不提供；
  - `max_tokens` 或 `max_completion_tokens`，均不超过 8192；`temperature`；`stream`；`stream_options.include_usage`；
  - **其余字段必须先抓取 pi 1.5.2 实际发送的请求，逐个列入白名单**（无害的丢弃，其余的拒绝），不要猜。
- **上游**：一律以**非流式**请求 DeepSeek，计量仍取响应中的 `usage`。
- **响应**：
  - 校验 `content`（字符串或 null）、`tool_calls` 的结构，以及 `finish_reason`（`stop`、`length`、`tool_calls`、`content_filter`、`insufficient_system_resource`）；
  - `stream:true` 时**合成 SSE**：一个携带完整 delta 的块（role、content、tool_calls），一个 finish 块，`include_usage` 时再加一个 usage 块（`choices: []`），最后是 `[DONE]`。
- **预留**：所有消息内容、tool_call 参数和 tools schema 的字节数，每条消息另加 128，再加 `max_tokens` 与 1024。
- **D-016**：`GLOBAL_LIMIT` 改为 5,000,000。

## 3. pi 席位（line P2，`ops/seat/pi/`、`lab/mvp/seat_phase.py`）
- **镜像** `sapper-lab-pi-seat:v1`：node 22、python3（供 `lab` 席位客户端使用，只需标准库）、pi 1.5.2；以席位用户运行。
- **pi 配置**：
  - `PI_CODING_AGENT_DIR` 位于席位私有 HOME，不在工作区内；
  - `models.json` 配置 provider `gateway`：`baseUrl` 指向网关的 `/v1`，`api` 为 `openai-completions`，`apiKey` 用 `"$LAB_GATEWAY_TOKEN"`；
  - 模型 `deepseek-flash`：`reasoning: false`，`contextWindow` 131072，`maxTokens` 8192，compat 设为 `supportsDeveloperRole:false`、`supportsStore:false`、`supportsReasoningEffort:false`、`maxTokensField:"max_tokens"`、`promptCacheKeyMode:"disabled"`；
  - 设置 `PI_OFFLINE=1`、`PI_TELEMETRY=0`、`PI_SKIP_VERSION_CHECK=1`；启用 `--no-extensions --no-mcp --no-skills --no-context-files --no-prompt-templates`；工具为 `read,edit,write,bash,grep,find,ls`。
- **运行**：`pi --print --mode json … --append-system-prompt <席位说明> "<任务>"`。JSONL 事件流有界地记入 evidence。**墙钟上限 780 秒**，必须赶在网关令牌 15 分钟到期之前（D-014）；到点就终止 pi。pi 退出后，以卡的状态为准：没有 `task.done` 就是没有交付。
- **`seat` 辅助命令**：席位镜像内的 Python 程序，封装 `lab` 客户端，自动带上卡坐标和请求键。命令有 `seat status`、`seat cases`、`seat run --all | --case NAME`、`seat result [--wait]`、`seat freeze`、`seat done`，输出简短的 JSON。pi 通过 bash 工具调用它。
- **`run_seat_phase(..., harness="pi"|"lite")`**：两种 harness 共用同一张卡、同一套验收和同一个返回形状；evidence 中记录 harness、pi 版本和席位镜像 ID。
- **假上游**：能返回脚本化的 `tool_calls`，例如 `read`、`edit`、`bash: seat run --all`、`seat result --wait`、`seat freeze`、`seat done`，让 CI 在 Docker 中用真实的 pi 和网关跑通整条路径。

## 4. 预算（D-016）
pi 每轮都会重发完整上下文，token 用量远高于 lite。真实运行：卡上限 1,500,000 token，`max_turns` 150，全局上限 5,000,000（此前全局已用 179,822）。
