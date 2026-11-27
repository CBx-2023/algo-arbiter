# PI-P1 交付报告 · 网关支持工具调用与合成流式（pi 1.5.2）

- **分支**：`pi-gateway`。改动范围：`lab/gateway/`；`ops/seat/fake_model.py`（只做增量）；`ops/seat/model_pilot.py` 中 `GLOBAL_LIMIT` 的 3 处引用；本报告。
- **契约**：`docs/design/pi-seat.md` §2、§4，以及 D-016。
- **安全**：全程没有调用真实模型 API。pi 只连接过本机的转储服务和假上游。没有读取 `~/.sapper-lab/secrets/`，也没有动用真实计量卷。

## 1. pi 1.5.2 实际发送的请求
pi 1.5.2 安装在仓库外的临时目录。按契约 §3 写好临时 `models.json`，运行两次，共抓到 5 个请求：一次是"工具调用 → 文本"，另一次是"文本加两个工具调用（其中一个失败）→ 文本 → 第二条提示"。脱敏后存为 `lab/gateway/tests/fixtures/pi-1.5.2-requests.json`。
- **顶层**恰为 `model`、`messages`、`max_tokens`（8192）、`stream`（true）、`stream_options`（`{"include_usage":true}`）、`tools`。没有 temperature、tool_choice 或 thinking。
- **消息**：
  - system 的 content 为字符串；
  - user 的 content 为 `[{"type":"text","text":…}]`；
  - assistant 的 content 为字符串，只有工具调用时为 `null`，另带 `tool_calls[{id,type:"function",function:{name,arguments}}]`；
  - tool 为 `{role,content,tool_call_id}`，不带 name。
- **tools**：7 个 function（read/edit/write/bash/grep/find/ls），约 5.3 KB，不带 strict。
- **请求头**：Bearer 令牌，带 `Content-Length`，没有 chunked。**不发送 Idempotency-Key**。

## 2. 实现
- **白名单**：`payload()` 按抓取结果和契约 §2 逐字段列出允许的内容，其余一律拒绝，完整清单见 `lab/gateway/README.md`。
  - 网关自己消费 `stream` 和 `stream_options`，把 `max_completion_tokens` 改名为 `max_tokens`，去掉空的 `tools`，除此之外不静默丢弃任何字段。
  - tool 消息必须与前面的工具调用一一配对。不配对的请求会在预留之前被拒绝，不会先占用额度，再在上游以 400 失败。
- **预留**：在契约的口径之上，再按公开的 V4.1 编码器加上工具调用的渲染开销（每个 DSML 参数的标签、tools 模板）。原因是：800 个小参数的参数串只有 8.6 KB，渲染后约 67 KB；只按参数字节预留会被突破，触发 `bound_violation`，使整个部署停止接纳。测试用移植的编码器验证预留始终不小于渲染后的字节数。纯文本请求的预留和上游请求体与之前逐字节相同。
- **上游**：一律一次非流式请求，超时从 100 秒提高到 240 秒（pi 的空闲超时为 300 秒）。回答先校验 content、tool_calls、finish_reason 和 usage，再只返回已知字段。密钥检查新增一步：在 JSON 解码之后检查每个字符串，用来拦截通过 `\u` 转义绕过原始字节扫描的情况。
- **SSE**：依次为完整 delta 块、finish 块、可选的 usage 块（`choices: []`）和 `[DONE]`。整个事件流带 `Content-Length` 一次发出，不用 chunked。
- **请求上限**：请求体上限从 256 KiB 提高到 1 MiB，消息条数上限从 256 提高到 2048，以容纳 pi 131072 token 的上下文。
- **D-016**：`GLOBAL_LIMIT = 5_000_000`。`model_pilot` 改为引用这个常量；M1-10a 的历史检查（24 条请求、11,805 token）保持不变。
- **假上游**：新增 `--scenario tools --script FILE` 或 `--policy MOD:FN` 模式，接口写在 README 的"假上游的工具模式"一节。`pilot`/`code` 场景不变。

## 3. 测试
- `lab/gateway/tests` 共 25 个测试：原有 11 个，新增 14 个，其中 1 个需要真实 pi，默认跳过。
- 新增测试覆盖：
  - 抓取到的 pi 请求能被接受；
  - 未知字段、畸形的 tool_calls、超大或无效的 tools、开启思考、越界的 max_tokens 都被拒绝；
  - 预留覆盖 tools、参数和编码器渲染出的完整提示；
  - SSE 格式正确、可以解析，带 usage 和不带 usage 两种情况都测；
  - 经假上游完成一次工具调用往返，并核对计量；
  - 上游回答的校验，以及只返回已知字段；
  - 密钥（包括 `\u` 转义形式）不出现在回答中；
  - lite agent 的客户端照常工作，上游请求体不变；
  - 假上游的命令行接口。
- **真实 pi**：`RealPiTest` 设置 `PI_CLI` 后运行通过，完整链路为 pi 1.5.2 → 网关 → 假上游。pi 完成一个工具调用轮（`toolUse`，并实际执行了 ls）和一个文本轮（`stop`）；pi 记录的用量与网关账本一致。
- **全量 CI**：见文末。

## 4. P2 需要知道的
- `lab/mvp/seat_phase.py` 不在 P1 的范围内，但其中仍硬编码了 1,000,000：`token_budget` 的上限为 `1_000 <= token_budget <= 1_000_000`（第 173 行），`global_committed > 1_000_000`（第 241 行）。D-016 的卡上限是 1,500,000，这两处必须由 P2 改掉。
- pi 必须以 `stdin=/dev/null` 启动，否则会阻塞在读取 stdin 上。抓取时还用了 `--no-session`。
- pi 默认对 429 和 5xx 做 3 次 agent 级重试，每次重试都是新的接纳。因预算被拒的 429 不占轮次；上游未确认的 502 按预留计费。可以考虑在席位的 pi 设置中设 `retry.enabled:false`。
- 假上游的轮次 = 请求中 assistant 消息的条数，不保存状态。脚本可以放在 `ops/seat/pi/`，容器内对应 `/app/ops/seat/pi/`。`container_seat` 目前只传 `--scenario`，P2 需要再传 `--script` 或 `--policy`。
- 每次请求的预留约为"请求字节数 + 8192 + 3 KB + tools 字节数"，抓到的请求约为 19–20K。同一时刻只有在途的那一笔占用预留，结算后按实际用量计费。

## 5. 全量 CI
- **第二次运行全部通过**（`ci/check.sh`，exit 0）：
  - 其中 `lab/gateway/tests` 25 个；
  - 使用假上游和 `serve-fake` 的 MVP seat + e2e（Docker）13 个也都通过；
  - M0 验收 C1–C7 均为 PASS。
- **第一次运行失败**，失败项为 `lab/runner/tests/test_execution.py::test_runner_sigkill_after_launch`：确认时间比截止时间晚约 90 ms，超出容差。之后单独重跑 runner 模块两次，又先后失败在同一族的其他 SIGKILL 子测试上，包括 `..._after_live_receipt`。
- **对照结论**：在不含本分支改动的基线提交 `50d6c40` 上运行同一模块，同样失败（这次是 `..._after_capture_before_receipt`）。`lab/runner` 不引用网关和假上游。当时机器负载在 10–16 之间（有长时间的评测任务在运行）。由此判断：负载高时不稳定的是整个 `test_runner_sigkill_*` 系列，不只是 D-016 记录的那一个，与本次改动无关。
