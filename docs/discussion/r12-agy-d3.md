# R-D3 · agy（Antigravity / Gemini 终端）对 D3 草案的独立评审

- **评审者**：agy（Antigravity CLI `1.5.16`，实际被接入的研究终端 agent 视角）
- **评审基线**：`docs/design/d3-agent-integration.md`（草案 v0.1）及 `docs/design/d3/` 全部 schema、示例与 `verbs.json`（commit `ed1c183`）
- **独立性声明**：撰写本评审前**未阅读** `docs/discussion/r11-codex-d3.md`；关于 `agy` CLI 的全部能力与限制均基于本机实测（`which agy`、`file -L /Users/hihi/.local/bin/agy`、`agy --help`）与一线运行经验。

---

## 总评

D3 草案的顶层信任架构（“信任给流程，不给模型”“自报不算数，只看 `lab` 动词回执”“角色与适配器解耦”“Unix socket 代理隔绝宿主机”）方向非常扎实，和 M0/WP2 已落地的信任边界一脉相承。

但站在一线**实际被接入的 agent（尤其是 `agy` / Gemini 这类专有认证、支持异步子任务与弹窗审批的终端 CLI）**视角审视，草案目前有 **5 处必须修改的硬阻塞项**：如果不改，要么 `agy` 在 M1 第一天根本无法按规范启动，要么进入容器后因为缺少输入读取与交付动词而无法完成任务，要么被脆弱的 TUI 屏幕正则频繁误触发。

下文按 **必须改 / 建议改 / 可以保留** 三档展开，并在最后逐条回应草案 §11 的 4 个待评审问题。

---

## 一、必须改（Must Fix）

### 1. `side: "container"` + "只许访问模型网关" 与 `agy` 等 OAuth 专有 CLI 存在架构级硬冲突
- **问题定位**：§2 强制 `algorithm / baseline / scout` 必须是 `side: "container"`；§9 隔离验收要求“访问模型网关以外的网络必须全部失败”；§7 假设“模型网关按席位统计 token”。
- **在 `agy` 终端上为何实现不了（本机实测事实）**：
  1. **平台与分发形态**：本机 `/Users/hihi/.local/bin/agy`（`1.5.16`）是一个 **230 MB 的 macOS Mach-O 64-bit arm64 原生二进制**，无法直接挂载进 `linux/arm64` Docker 容器运行；也没有统一的开源单文件镜像。
  2. **认证与专有协议**：`agy` 使用 Google 账号 OAuth / 专有后端协议（而非简单替换 `OPENAI_BASE_URL` 即可透明代理的纯 HTTP JSON API）。把容器出口锁死在“仅限宿主模型网关”后，`agy` 连登录态续期和控制面握手都会直接失败，无法启动。
  3. **内置云端/工具侧通道**：`agy` 原生内置 `search_web`、远端插件/MCP、`invoke_subagent` 与本地对话服务，其网络与状态不经过简单的单点 OpenAI 代理。
- **修改方案**：
  - 在架构上将 **“LLM 推理客户端隔离”** 与 **“求解器执行与数据隔离（WP2 无网沙箱）”** 显式分层，并在 `agent-adapter@1` 增加能力声明字段（如 `runtime_compat: ["macos_host", "linux_container"]`、`auth_mode: "api_key" | "oauth_native"`、`gateway_compatible: bool`）：
    - **标准 API key 类代理**（可透明切 `BASE_URL`、可装进 Linux 容器）：走 `side: "container"` + 宿主模型网关 + 严断外网；
    - **OAuth 专有 CLI（如 `agy`、订阅制 Claude Code / Codex）**：若确需在容器内运行，必须在规范中补齐“Linux 容器构建方式 + 凭证投递 + 出口白名单”；在未具备条件前，允许其以**受限工作区席位**运行（独立 `HOME`、仅挂载 `/work` 与只读 `/inbox`、禁用 `search_web`/无关 MCP、只保留 `lab` socket），而真正的算法运行（`dev.run`）与数据读取全部在宿主守护进程拉起的 WP2 无网容器里执行。
  - 若坚持“不受信角色必须纯容器 + 仅模型网关”，则必须明确声明：**`agy` 等 OAuth 原生 CLI 仅可担任 `host` 侧角色（`pi / auditor / writer / modeler`），不可强塞进当前 `side: "container"` 的 `algorithm / baseline / scout` 席位**。

### 2. 动词表与任务闭环存在缺口，会导致 agent 根本无法完成交付或处于“盲操”状态
- **具体缺口（对照 `verbs.json`、§3、§6、`task-card-v1.schema.json`）**：
  1. **`scout` 角色没有产出任何回执的动词**：`verbs.json` 中 `scout` 只有 `task.show / task.list / task.ack / task.block`。按 §6 状态机，“`delivered` 必须满足对应回执，自报不算数”，`scout` 永远无法进入 `delivered` 态。
  2. **`deliverable: "report"` 缺少通用提交动词**：`writer` 仅有只能读已签署记录的 `report.render`，但 `pi`、`scout`、`modeler`、甚至 `algorithm` 在交付调研报告或诊断说明时没有任何 `report.submit` / `artifact.submit` 动词拿回执。
  3. **`lab task done` 幽灵命令**：§5 `completion.method` 写明“由 agent 运行 `lab task done` 或 emit”，但 `verbs.json` 与 `task-card-v1.schema.json` 的 `allowed_verbs` 枚举里**完全没有 `task.done`**。agent 按文档执行会直接被代理拒收。
  4. **任务卡 `inputs` 只有 `sha256` 摘要，容器内无读取入口**：`task-card-example.json` 里 `inputs` 仅给出 `{"kind": "dataset", "digest": "sha256:..."}`，既没有约定容器内只读挂载路径（如 `/inputs/<kind>/<sha256>`），动词表里也没有 `input.fetch` / `input.inspect` 或 `dev.status` / `dev.logs`。一个在 `/work` 里的 `algorithm` agent 拿到这张卡，**既看不见基线源码和开发集，也看不到 `dev.run` 失败时的错误明细与目标值曲线**。
  5. **`dev.run` 同步/异步契约缺失**：一次开发集运行可能耗时数分钟，如果不定义它是阻塞返回还是异步返回 `run_id` + `dev.wait` / `dev.result`，agent 侧工具调用会频繁触碰单次命令超时。
- **修改方案**：
  - 补齐最小闭环动词：`input.list` / `input.path`（或固定只读挂载目录映射规范）、`dev.result` / `dev.logs`、`report.submit`（给 `scout` / `pi` / `modeler` / `algorithm` 提交带摘要回执的非冻结报告）、以及统一对齐 `task.done`（明确它是“触发宿主检查交付回执的通知动词”，而非直接推进状态）。

### 3. `ready.prompt_regex` / `ready.busy_regex` 屏幕正则判空闲必出误判，且 `adapter-agy.json` 与实测 CLI 能力严重不符
- **屏幕正则在 `agy` 上的 3 类真实失效模式**：
  1. **状态栏串台与内容自匹配**：`adapter-agy.json` 把 `prompt_regex` 设为 `\\? for shortcuts`、`busy_regex` 设为 `esc to cancel`。在 `agy` TUI 中，底部快捷键提示在弹窗、滚动查看历史、甚至输出正文提及这两个字面量时（例如本评审文件）都可能同时出现或误匹配，直接触发误判。
  2. **异步后台任务与 subagent 唤醒陷阱（高危）**：`agy` 原生采用**响应式唤醒（Reactive Wakeup）**——当我在后台跑 `bench` 或派了 subagent 时，我会主动结束当前 turn 等待系统回调。此时 TUI 屏幕看起来完全像“空闲、输入框为空”；若调度器凭 `prompt_regex` 误判空闲并注入下一张任务卡，会直接劫持并破坏正在等异步回调的会话状态！
  3. **审批弹窗假空闲**：当命令命中权限确认弹窗时，画面既不是 `esc to cancel` 也不是可输入新任务的真正空闲态。
- **`adapter-agy.json` 事实错误（经 `agy 1.5.16 --help` 核实）**：
  - `adapter-agy.json` 漏写了无头/结构化模式，且把 `"model": {"flag": null}` 写错了。实测 `agy 1.5.16` **原生支持**：
    - 非交互单次模式：`agy -p` / `--print`（配合 `--print-timeout`）；
    - 结构化流模式：`agy --input-format stream-json --output-format stream-json`（双向 NDJSON，明确区分每轮 turn 的开始/结束）；
    - 标准协议服务：`agy acp`（Agent Client Protocol stdio server）；
    - 模型与模式参数：`--model`、`--mode accept-edits|auto|plan`、`--dangerously-skip-permissions`、`--disable-slash-commands`、`--conversation` / `--resume`、`--settings`。
- **修改方案**：
  - **废弃“屏幕正则作为唯一/主空闲判据”的设计**。在 `agent-adapter@1` 中将执行模式分为 `protocol`（首选：`stream-json` / `acp` / `headless` 单轮退出码）与 `tui_fallback`（仅在人工旁观或无协议模式时使用，且必须以“宿主侧 `task.ack` + 原生 hook 事件”为准，禁止在未确认 `turn.idle` 且无后台任务时向交互输入框注入按键）。
  - 修正 `examples/adapter-agy.json`：补上 `launch.headless`（`["agy", "-p", "--output-format", "stream-json"]`）、`model.flag: "--model"`，并记录 `acp` / `stream-json` 能力。

### 4. 无人值守权限审批死锁与内置高危工具未在 `agent-adapter@1` 中建模
- **问题定位**：`adapter-agy.json` 在 `limits` 里写了一句文本 `"auto mode approves edits and safe commands only"`，但 schema 对“审批模式、禁用工具、隔离配置目录”完全没有结构化字段。
- **两难风险**：
  - 若用 `auto` 模式无人值守跑席位，一旦调用 `lab` socket 代理、运行未白名单命令或访问临时目录，触发审批弹窗就会**永久挂死**直至墙钟耗尽；
  - 若直接开 `--dangerously-skip-permissions` 却不隔离运行环境，`agy` 默认会加载用户主目录 `~/.gemini/` 下的**全部全局 skills、plugins、MCP、以及历史会话 transcript**（本会话目录里就存有完整讨论与工作区信息），并且保留 `search_web`、`invoke_subagent`、`schedule`（可建持久化 cron！）等能力，极易引发**越界泄密、外部搜索作弊、隐式成本失控或 slash command 误触发**。
- **修改方案**：
  - 在 `agent-adapter@1` 增加 `unattended_flags`、`isolation_env` 与 `disabled_capabilities` 字段：例如启动 `agy` 席位时必须使用**干净的隔离 `HOME`/配置目录**、传入 `--disable-slash-commands`、通过 `--settings` 禁用 `search_web` / 非必要 MCP / 持久化 `schedule`，并确保 `lab` 客户端命令在无人值守模式下不会弹交互审批框。

### 5. `budget.tokens` 无法在 `self_report` 适配器上硬执行，且 `acceptance` 尚不可机检
- **问题定位**：
  1. 当前全部 3 份示例适配器（`codex`、`claude-code`、`agy`）的 `metering` 都是 `"self_report"`，与 §1.3“自报不算数”及 §7“超 token 预算自动进入 `budget_exhausted` 并冻结席位”直接矛盾。
  2. `task-card@1` 中的 `acceptance` 目前是自由英文字符串 `{"check": "...", "expect": "..."}`，与 §4“可机检的条件”不符，无法由宿主自动验证。
  3. `task-card@1` 缺少 `seat_id`（目标席位）、`attempt`（重派计数，防止 watchdog 重发产生歧义），且 JSON Schema 未校验 `allowed_verbs ⊆ VERBS[role]`（仅在 `make_d3.py` 脚本里用 Python 补了一句检查）。
- **修改方案**：
  - 区分 **宿主硬预算**（`dev_runs`、`cpu_seconds`、`wall_seconds`、`deadline_utc_ms`、`max_turns`）与 **条件硬预算**（仅当 `metering == "gateway"` 时 `tokens` 硬拦截；`self_report` 时标为 `advisory` 并由宿主硬预算兜底）；
  - 将 `acceptance` 拆分为 `machine_checks`（结构化谓词 enum + 参数）与 `human_criteria`（供审计员/PI 复核）；
  - 在 `task-card@1` 补 `seat_id`、`attempt`（`>= 1`），并用 schema `allOf` 强制 `allowed_verbs ⊆ VERBS[role]`。

---

## 二、建议改（Should Fix）

### 1. 增加面向 agent 的“防误操作自检”和统一回执预算回显
从被接入 agent 的实际工作体验看，以下 3 个小改动可以大幅降低误操作率：
- **新增只读自检动词 `seat.whoami`**（所有角色可用）：返回当前 `seat_id`、角色、允许动词、只读/可写目录清单、以及当前任务卡与剩余预算，让 agent 启动后一条命令就能校准边界，不靠猜。
- **所有 `lab` 动词回执统一附带 `budget_remaining` 与 `deadline_remaining_s`**：否则 agent 在循环做 `dev.run` 时无法感知还剩多少次运行或多少秒墙钟，极易在最后关头启动超长任务被强行截断。
- **`lab freeze --dry-run` 预检**：在真正落账前打印待打包文件列表、字节数，并提前拦截符号链接、隐藏临时文件、`__pycache__` 和禁止路径，减少无效冻结次数。

### 2. 统一动词命名与 CLI 映射（消除空格 vs 点号歧义）
- 草案正文 §3 写空格（`dev run`、`package propose`），`verbs.json` 和任务卡写点号（`dev.run`、`package.propose`）。建议明确规定：schema/代理/账本中的规范动词 ID 一律用点号（`dev.run`），CLI 调用映射规则明确写死为 `lab <namespace> <verb>`（单段动词直接 `lab board` / `lab freeze`），并在代理拒绝或报错时回显精确 CLI 语法。

### 3. 补全 `blocked` 态的恢复与单源指令规范
- §6 有 `blocked` 态和 `task.block`，但缺少 `blocked → in_progress` 的恢复动作（建议增加 `pi` 侧的 `task.unblock` / `task.answer`，带回复摘要并记账，或明确 `blocked` 后改派新 `attempt` 的任务卡）。
- 对 `deliver.method = "file_and_prompt"`，建议锁定提示行为固定最小模板（只给任务卡路径、`task_id` 与任务卡 SHA-256），禁止在提示行里夹带任务卡之外的口头补充指令，防止“文件一套、口头一套”引起 agent 冲突。

### 4. 明确 `seat.budget` 与 `task.budget` 的层级扣减语义
- `seat@1` 和 `task-card@1` 都有相同的 4 项 `budget` 结构，建议写明：任务卡预算是席位剩余预算的子配额（签发任务卡时校验 `task.budget <= seat.remaining_budget`），两者同步扣减，任意一方耗尽即停止执行。

### 5. 对子 agent 与定时器的显式政策
- `agy` 等现代终端支持 `invoke_subagent` 与 `schedule`。建议在 `seat@1` 或角色策略中明确：容器/不受信席位默认禁止持久化 `schedule`；若允许内部并行 subagent，所有子调用必须继承同一席位权限与同一 `lab` socket 预算（不可绕过角色限制）。

---

## 三、可以保留（Keep As-Is）

1. **四条核心信任原则（§1）**："信任给流程，不给模型"、"角色与 agent 解耦"、"自报不算数"、"最小权限"——非常精准，直击 LLM 研究编排的根本风险。
2. **宿主 Unix socket 代理隔绝敏感面（§3 + §9）**：不暴露 Docker socket、tmux socket、签名密钥和 L0，且隔离清单从席位自身 shell 实测（与 WP2/WP2b 实证方法一致）。
3. **全局禁区与人类关口（§3 末段 + §8）**：任何角色都无权改种子、读留出集、写账本、发布 verified 判定或篡改已发布版本；新席位、扩预算、预登记提交、规则例外、对外发布必须经过人类关口。
4. **角色职责与单一 `verbs.json` 真值表**：7 个角色边界清晰（`pi / modeler / algorithm / baseline / auditor / scout / writer`），解耦了提案、实现、审计与成文。
5. **M1 → M2 渐进路线（§10）**：M1 先人工创建 1 个算法席位 + 1 个基线席位跑通端到端回执链、不上指挥官，能以极低成本暴露并打磨适配器细节，再在 M2 接管研究条令。

---

## 四、对 §11 四个待评审问题的直接回答

1. **代理鉴权（令牌文件 vs 每次调用签名；重启轮换）**：
   - 在容器内同一进程/UID 下，静态令牌文件和私钥签名文件面临相同的“同容器窃取”威胁，单独换签名意义有限。
   - **更有效的宿主机隔离**：为**每个席位绑定独立的宿主 Unix socket 端点**（`/run/lab/seat-<seat_id>.sock` 仅挂载到该席位），代理直接以**连接来源的 socket 端点**确定 `seat_id`（外加带 `epoch` 的短效令牌文件做二次校验）。这样即使令牌泄露，另一席位也根本连不到该 socket，彻底堵住“拿别人令牌冒充”的攻击；容器重启时由宿主生成新 `epoch` 令牌并覆盖挂载源，旧 `epoch` 立即作废。
2. **模型网关（宿主网关 vs CLI 自带计量）**：
   - 短期（M1）不建议强制一刀切走宿主网关，因为 `agy` 等 OAuth 原生 CLI 在技术上无法无损接入普通 HTTP 模型网关。
   - 建议采用**双层计量**：宿主对所有适配器统一硬控 `dev_runs`、`cpu_seconds`、`wall_seconds`、`max_turns` 和 `deadline_utc_ms`；`tokens` 仅在 `adapter.metering == "gateway"` 时作为硬停机条件，在 `self_report` 模式下明确记为参考值（`advisory`），不伪造“可硬拦截”的假象。
3. **适配器的空闲判断能否标准化**：
   - **屏幕正则无法标准化**（且会与 `agy` 的响应式异步等待机制冲突）。
   - 正确标准化方向是**脱离屏幕 scraping**：首选结构化无头/流协议（`agy --print --output-format stream-json` / `agy acp`、`claude -p`、`codex exec`）；若必须保留交互式 TUI，则由 CLI 原生 hook 上报 `turn.busy / turn.idle / waiting_approval` 结构化状态，屏幕正则只作异常兜底，不直接驱动新任务投递。
4. **sapper 证据图与任务状态机的映射**：
   - 坚持**单一受控写入者**：所有权威状态转移（`issued / acknowledged / delivered / accepted / rejected / blocked / budget_exhausted`）及对应的 sapper `intent / fact / receipt` 记录，全部由宿主 `lab` 守护进程在校验动词回执后**通过幂等 outbox 原子代写**（复用 WP1/WP5 模式）。agent 席位自身禁止直接写 sapper store 文件，从机制上杜绝并发覆盖与状态分叉。
