# R17 · D3 v0.2 复审（R12 逐项核销与 `adapter-agy.json` 本机实测）

- **评审基线**：`docs/design/d3-agent-integration.md`（v0.2，`6f3dc03`）、`docs/design/d3/` 全部 schema / examples / `verbs.json` / `make_d3.py`（在临时副本以 `uv run --with jsonschema python -IB make_d3.py` 复验，7 个正例与 11 个反例全部按预期通过，生成物与仓库逐字节一致）、Codex 复审 `docs/discussion/r15-codex-d3v2.md`（`e5b0e64`），worktree 基线 `1261ffc`。
- **本机 CLI 基线**：`agy 1.5.16`（`Mach-O 64-bit executable arm64`，Darwin arm64）。所有隔离与协议探针均在临时空目录及仅监听 `127.0.0.1` 的本地合成 Gemini SSE 网关上完成，未修改仓库其它文件或宿主机持久配置。

## 总结论

1. **R12 的 5 项必须改并未全部闭环**：**1 项在设计层已解决**（项 1，但留有 `oauth_native` 凭据引导与 `HOME` 隔离冲突）、**1 项基本解决**（项 5，留任务卡级跨文件校验与阈值类型绑定）、**3 项仅部分解决**（项 2、项 3、项 4）。
2. **`adapter-agy.json` 与本机 `agy 1.5.16` 实测不一致**：`modes.protocol.argv` 不加 `-p` 恰好正确，但存在 **5 处实质偏差/硬错**：
   - `turn_boundary` 声称“R12 已实测”与事实不符，且未写明输入帧格式（`{"event":"user","message":{"content":...}}`）、终结事件名（`event=="result"`）、累计计数语义及权限软拒（`status=="SUCCESS"` + `denied_actions`）；
   - `unattended.isolation_env` 中的 `XDG_CONFIG_HOME` 本机实测完全无效，而在 `oauth_native` 下把 `HOME` 指向空白隔离目录会**直接阻塞等待浏览器 OAuth 登录**（非 TTY + `stdin=/dev/null` 依然挂死）；
   - `unattended.flags` 缺少命令放行配置，干净 `HOME` 默认 `request-review` 下模型调用 `run_command`（含 `lab` CLI）会被**静默软拒**；
   - `unattended.disabled_capabilities` 中的 `web_search` / `persistent_schedule` / `subagents` **无法通过 `--settings /seat/agy-settings.json` 关闭**，实测会被静默忽略并执行成功，必须改由 `$HOME/.gemini/config/hooks.json` 的 `PreToolUse` hook 硬拒绝；
   - `agy 1.5.16` 本机实测原生支持 `modelProvider: "gemini"` + `GEMINI_API_KEY` + `GOOGLE_GEMINI_BASE_URL` 走本地 HTTP 网关（可零交互在空白 `HOME` 启动），可与默认 OAuth 形态区分建模。

---

## 一、R12 五项“必须改”核销表

| R12 必须改项 | 裁定 | v0.2 落实证据与剩余缺口 |
|---|---|---|
| **1. `side: container` + 单一模型网关与 OAuth CLI 硬冲突** | **已解决（设计层）** | §1.5（L24–27）、§2（L36–50）、`seat-v2.schema.json`（L49–59, L130–190）、`agent-adapter-v2.schema.json`（L27–46, L171–187）与 `make_d3.py` `cross_errors`（L194–205）已把“求解执行隔离（WP2）”与“LLM 客户端隔离”拆开，新增 `host_restricted`（强制 `os_user`）、`runtime_compat` / `auth_mode` / `gateway_compatible`，并明示残余网络风险。<br>**剩余落地缺口**：§2 L48 要求 `host_restricted` 的 `HOME` 按 §7 隔离，但未说明 `oauth_native` 专用 OS 用户的一次性登录引导与凭据持久化边界（每次启动置空 `HOME` 会挂死，见下文实测）。 |
| **2. 动词表与任务闭环缺口（盲操 / `scout` / `task.done` / `dev.run` 异步）** | **部分解决** | R12 列出的 5 个具体缺口均已写入 §5（L74–80）与 `verbs.json`（L1–108）：全角色补 `task.done`（明确只是通知）、`input.list` / `input.path`；`algorithm`/`baseline` 补 `dev.result` / `dev.logs` 且 `dev.run` 改为异步；`scout` 等 5 角色补 `report.submit`。<br>**剩余缺口（与 Codex R15 必须改 #1 交叉吻合）**：<br>① `seat-v2.schema.json`（L7–20）无“席位允许的动词”字段，与 §4 L61 交集公式脱节；<br>② 外部 `auditor`/`pi` 如何合法读目标卡并调用 `task.accept/reject` 尚未闭环（原卡归交付席位、且 `allowed_verbs ⊆ VERBS[algorithm]` 不含验收动词）；<br>③ §5 交付物表（L91–96）未覆盖 `writer` 的 `report.render`、`modeler` 的 `package.propose` 与 `auditor` 的 `compare.sign`；<br>④ §2 L40 与 §11 L170 仍把只读输入路径写死为 `/inputs`，未定义 `host_restricted`（macOS）上的对应只读目录约定。 |
| **3. 废除屏幕正则判空闲 + 修正 `adapter-agy.json`** | **部分解决** | 屏幕正则已在设计层彻底移除：`agent-adapter-v2.schema.json`（L47–112）改为 `modes.preferred` + `protocol` + `tui_fallback`（`delivery: "inbox_only"`）；§7（L122, L128–131）规定 `ready / busy / unknown` 三态证据合同，点名把 `agy` 响应式唤醒判为 `unknown` 且一律不投递；§9 L157 以 `task.ack` 为领取准绳。<br>**剩余缺口**：① `adapter-agy.json` 多处与本机实测不符（见第二节）；② §7 L128 的就绪探针结果尚无 JSON Schema，且未纳入 `agy` 原生 `Stop` hook 的 `fullyIdle` 字段作为后台任务判空证据。 |
| **4. 无人值守审批死锁与内置高危工具未建模** | **部分解决** | `agent-adapter-v2.schema.json`（L126–162）已新增必填 `unattended: {flags, isolation_env, disabled_capabilities}`。<br>**剩余缺口（实测阻断）**：<br>① §7 L133 只说“`lab` 客户端不弹交互审批”，漏掉真正会拦截 `lab` 的是 **agent 自身工具权限引擎**：`agy` 在干净 `HOME` 默认 `request-review` 下对 `run_command` 静默软拒，TUI 兜底下会弹窗挂死；<br>② `disabled_capabilities` 只是愿望清单，未绑定落实载体：`agy` 的 `--settings` 根本关不掉 `search_web` / `subagents` / `schedule`，必须落到 `$HOME/.gemini/config/hooks.json`；<br>③ `unattended.flags` 未区分协议模式与 TUI 模式适用性（`--disable-slash-commands` 仅对 print/headless 生效；亦呼应 R15 指出 Codex `-a never` 需按位置拼装）。 |
| **5. `budget.tokens` 无法在 `self_report` 硬执行 + `acceptance` 不可机检 + 卡缺 `seat_id`/`attempt`/角色约束** | **基本解决** | §6（L100–111）、`seat-v2.schema.json`（L76–124）与 `task-card-v2.schema.json`（L33–44, L134–269, L286–513）已落地两层预算（`tokens: {limit, enforcement}`）、`machine_checks` + `human_criteria`（`anyOf` 禁双空）、必填 `seat_id` / `revision` / `attempt` 与 `allOf` 强校验 `allowed_verbs ⊆ VERBS[role]`。<br>**剩余小缺口（与 R15 一致）**：<br>① `make_d3.py` `cross_errors`（L194–205）只校验 `seat@2 ↔ adapter@2`，未校验 `task-card@2` 的 `seat_id`/`role`、`tokens.enforcement=="hard"` 与席位/适配器的一致性，也未校验 `task.budget <= seat.budget`；<br>② `task-card-v2.schema.json`（L226–241）未按 `predicate` 约束 `threshold` 类型（接受 `objective_at_most: true`），且 `threshold` 无 `number` 类型（非整数目标值无法表达）。 |

> **与 Codex R15 的交叉确认**：认同 R15 的两项必须改（① 交付人与验收人的可执行授权路径 + `seat@2` 补 `allowed_verbs`；② `task-event@1` 重放校验缺起点、跳过 `ack`、`request_key` 复用及跨 `revision` 连接规则）。`make_d3.py` L208–219 确如 R15 所证存在这 3 类覆盖缺口。

---

## 二、`adapter-agy.json` 逐字段本机实测对照（`agy 1.5.16`）

### 1. 逐字段核对结果

| `adapter-agy.json` 字段 | 当前值 | 核对结论 | 本机 `agy 1.5.16` 实测事实 |
|---|---|---|---|
| `runtime_compat` | `["macos_host"]` | **有前提成立** | 本机 `~/.local/bin/agy` 为 `Mach-O 64-bit executable arm64`，无法直接挂载进 `linux/arm64` 容器；但上游官方提供 Linux 安装脚本（`antigravity.google/cli/install.sh`），若在 Linux 容器镜像内独立安装并走 API key 模式，技术上不限于 `macos_host`。 |
| `auth_mode` / `gateway_compatible` / `metering` | `"oauth_native"` / `false` / `"self_report"` | **OAuth 形态一致；遗漏 API-key 形态** | 默认账号登录走 Google OAuth + OS Keychain，无法透明改 `BASE_URL`，仅能由 `result.usage` 自报。<br>**新发现**：实测 `agy 1.5.16` 原生支持 `--settings '{"modelProvider":"gemini"}'` + `GEMINI_API_KEY` + `GOOGLE_GEMINI_BASE_URL`；在空白隔离 `HOME` 下跳过 OAuth，直接向本地 `127.0.0.1` 模拟网关发送 `POST /v1beta/models/<model>:streamGenerateContent?alt=sse`（合成 200 SSE 下 2 轮成功 `rc=0`；合成 403 下返回 `rc=3` 并输出 `AGY_ERROR` JSON）。若 M1/M2 需要网关硬计费或进容器，可另建 `adapter-agy-gemini-api.json`（`api_key` / `gateway_compatible: true` / `metering: "gateway"`）。 |
| `model_flag` | `"--model"` | **一致** | `agy --help` 确认存在 `--model`。实测 `--model gemini-4-neon`（`seat-algorithm-host-restricted.json` 所用）和 `--model gemini-3.8-flash-low` 均可正常完成（`rc=0`，`init.model` 原样回显）；未知模型名立即失败退出 `1` 并输出 `event:"result", status:"ERROR"`（不会静默回退）。注：`agy models` 规范 slug 带 effort 后缀（如 `gemini-4-neon-high`），建议显式写全或配 `--effort`。 |
| `modes.protocol.argv` | `["agy", "--input-format", "stream-json", "--output-format", "stream-json"]` | **argv 本身一致（不含 `-p` 是对的）** | 实测 `agy` 的 `-p` 是带值选项（`-p <prompt>`），不是布尔开关：传入 `agy -p --input-format stream-json ...` 报错 `rc=2`（`-p took "--input-format" as its prompt`）；同时传 `-p "hi"` 与 `--input-format stream-json` 也报错 `rc=2`。不带 `-p` 的当前 `argv` 确实启动多轮 NDJSON 会话，先输出 `event:"init"`，空输入 EOF 干净退出 `0`。 |
| `modes.protocol.turn_boundary` | `"stream-json turn end event (verified on agy 1.5.16 in R12)"` | **不一致 / 不精确** | ① R12 仅核对了 `--help`，并未实跑 `stream-json`；<br>② 实测输出流结构为 `init`（仅会话首条）→ 若干 `step_update`（`state: ACTIVE|DONE|ERROR`）→ 每轮 1 条 **`event=="result"`**；<br>③ **`result.num_turns`、`result.duration_seconds`、`result.usage` 均为会话累计值**（2 轮实测分别为 `num_turns: 1→2`、`total_tokens: 13→26`）；<br>④ 必须同时校验 `result.status == "SUCCESS"` **且无 `result.denied_actions`**（工具权限被软拒时 `status` 仍为 `"SUCCESS"`、`response` 为 `""`、退出码为 `0`）；<br>⑤ **缺失输入帧协议**：stdin 必须为 `{"event":"user","message":{"content":"..."}}`。实测 `{}` 报 `rc=1`（`missing the "event" field`），非法 JSON 报 `rc=1`，未知 `event`（如 `"prompt"`/`"user_input"`）仅打印 stderr warning 且静默忽略（`rc=0`，不执行任何轮次）。 |
| `modes.tui_fallback` | `{"argv": ["agy"], "delivery": "inbox_only"}` | **一致** | `agy` 进入 TUI；注意不要把仅适用于 print/headless 的 `--disable-slash-commands` 当作 TUI 有效保障。 |
| `unattended.flags` | `["--disable-slash-commands", "--settings", "/seat/agy-settings.json"]` | **不一致（2 处缺口）** | ① **缺权限放行策略**：空白 `HOME` 默认 `permission_mode: "request-review"`（且 `--mode auto` 并非所有账号可用，不可用时打印 warning 并退回默认 `request-review`）。实测无头模式下模型调用 `run_command`（例如执行 `lab`）被软拒：`TOOL_ERROR: permission check failed for command ...`，`result.status=="SUCCESS"`，`denied_actions:[{"action":"command","display_name":"Bash"}]`。实测在 `--settings` 中加入 `"permissions":{"allow":["command(echo)"]}` 后，无需 `--dangerously-skip-permissions` 即可放行（`state:"DONE"`, `rc=0`）；对正式席位应在 `/seat/agy-settings.json` 显式配置 `permissions.allow: ["command(lab)"]`（或仅在完全受限 OS 用户下用 `--dangerously-skip-permissions`）。<br>② `--settings` 路径若不存在，进程直接 `rc=1` 失败；且 `--settings` 严格校验顶层键名（传入未知键如 `"disabled_capabilities"` 直接 `rc=1` 报 `unknown setting`）。 |
| `unattended.isolation_env` | `["HOME", "XDG_CONFIG_HOME"]` | **严重不一致（2 处硬错）** | ① **`XDG_CONFIG_HOME` 无效**：实测隔离运行后该目录始终为空（`[]`），`agy 1.5.16` 全部读写 `$HOME/.gemini/config/` 与 `$HOME/.gemini/antigravity-cli/`；<br>② **`oauth_native` 下将 `HOME` 设为干净临时目录会挂死**：实测在空 `HOME` + 非 TTY + `stdin=/dev/null` 下，`agy --input-format stream-json --output-format stream-json` 不退出，而是向 stderr 输出 OAuth 登录 URL 并无限阻塞等待回调。在 `host_restricted` 下，OAuth 席位必须使用该专用 `os_user` 已完成一次性交互登录的持久化专属 `HOME`（只清理其 `mcp_config.json`/插件/历史，不能用空临时 `HOME` 覆盖）。 |
| `unattended.disabled_capabilities` | `["web_search", "mcp_nonessential", "persistent_schedule", "subagents", "slash_commands"]` | **严重不一致（3/5 无法由 `--settings` 兑现）** | 实测 `agy 1.5.16` 的 `settings.json` `permissions.deny` 仅识别 `read_file`/`write_file`/`read_url`/`execute_url`/`command`/`unsandboxed`/`mcp` 七类 `action(target)`，**无法解析的工具名会被静默忽略**。<br>- **反例实测**：仅靠 `--settings` 写入 `permissions.deny: ["read_url(*)","execute_url(*)","mcp(*)","define_subagent","invoke_subagent","schedule"]` 时，`init.tools` 仍暴露全部 60 个工具，模型发起 `define_subagent` 调用直接返回 `state:"DONE"`（`"Subagent \"probe_sub\" defined successfully"`）！同理 `search_web` 与 `schedule` 均无法被 `--settings` 拦截。<br>- **正例实测**：在 `$HOME/.gemini/config/hooks.json` 配置 `PreToolUse` hook（注意 `settings.json` 不加载 `hooks` 键），用 `matcher: "search_web|invoke_subagent|define_subagent|schedule|call_mcp_tool|browser_.*|read_url_content"` 输出 `{"decision":"deny","reason":"blocked by seat policy"}` 后，即使同时开启 `--dangerously-skip-permissions`，模型调用 `search_web` 也会被硬拒并返回 `state:"ERROR"`（`tool call denied by pre-tool hook`）。 |
| `limits` | 2 条文本 | **基本一致，需补充** | 建议把第 1 条限定为“本机已安装二进制为 macOS arm64，不可直接挂载进容器”；补第 3 条说明 `oauth_native` 需专用 `os_user` 预先交互登录且不能覆盖为空 `HOME`；补第 4 条说明 `web_search`/`subagents`/`persistent_schedule` 必须靠 `$HOME/.gemini/config/hooks.json` 的 `PreToolUse` 禁用（且 `Stop` hook 的 `fullyIdle` 可用于确认无后台回调）。 |

### 2. 对 `adapter-agy.json` 及 `agent-adapter@2` 的最小修正建议

1. **修正 `adapter-agy.json`（OAuth + `host_restricted` 形态）**：
   - `modes.protocol.turn_boundary` 改为实测契约：
     - 输入帧：`{"event":"user","message":{"content":"<prompt>"}}`（每行一条 NDJSON）；
     - 终结判据：收到对应轮次 `event=="result"`（`num_turns` 递增），且 `result.status=="SUCCESS"` 且 `result.denied_actions` 为空；异常退出码（`1` 参数/帧错、`2` CLI 标志/保留 slash 错、`3` 后端 HTTP/执行错）或突然 EOF 一律记失败/未知并对账；`usage`/`duration_seconds` 按会话累计差值读取。
   - `unattended.isolation_env`：移除无效的 `XDG_CONFIG_HOME`；明确 `oauth_native` 使用专用 `os_user` 的受控持久化 `HOME`（非每次置空），并补充对 `$HOME/.gemini/config/hooks.json`（`PreToolUse` 拒用高危内置工具）和 `$HOME/.gemini/config/mcp_config.json`（清空非必要 MCP）的启动前校验。
   - `/seat/agy-settings.json` 必须包含最小确定配置（而非空文件）：
     ```json
     {
       "agentMode": "",
       "toolPermission": "request-review",
       "artifactReviewPolicy": "always-proceed",
       "allowNonWorkspaceAccess": false,
       "disableSlashCommands": true,
       "permissions": {
         "allow": ["command(lab)"],
         "deny": ["read_url(*)", "execute_url(*)", "mcp(*)"]
       }
     }
     ```
     （具体 `command(...)` 白名单按席位需要补充，或仅在专用 `os_user` 权限边界已通过 §11 验收后再评估是否放开其它命令。）
2. **可选增补第二适配器 `adapter-agy-gemini-api.json`**：若 M1/M2 需要把 `agy` 纳入宿主模型网关硬计量或放入 Linux 容器，使用 `auth_mode: "api_key"`、`gateway_compatible: true`、`metering: "gateway"`、`isolation_env: ["HOME"]`、环境变量 `GEMINI_API_KEY` + `GOOGLE_GEMINI_BASE_URL` 及 `--settings` 中 `"modelProvider": "gemini"`。
