# D3 · agent 接入规范（草案 v0.1，待 Codex / agy 评审）

作者：Claude（项目负责人）。依据：DESIGN-v1.0 §2（信任模型）、§4（研究循环）、spec v3.1.1（记录、判定、提交协议）。
本草案定义 M1 / M2 中研究角色 agent 如何接入 harness。M0 运行时里没有 LLM agent。
配套的草案 schema 和示例在 `docs/design/d3/`，由 `make_d3.py` 生成并自检。

## 1. 原则
1. **信任给流程，不给模型**：agent 的任何权威动作（冻结、登记、签署、发布）都只能通过 `lab` 动词完成，由宿主守护进程执行并记账。聊天和 tmux 按键不构成任何决定。
2. **角色与 agent 解耦**：角色由席位（seat）承载；同一个席位今天用 Codex，明天可以换成 Claude 或 Gemini。换人只需要换适配器。
3. **自报不算数**：agent 说"做完了"不是状态转移；状态转移只看 `lab` 动词的回执（例如冻结回执里的产物摘要）。
4. **最小权限**：每个席位只拿到自己角色的动词；算法席位整体运行在容器里，只能看到开发数据。

## 2. 席位（seat）
一个席位 = 角色 + agent 适配器 + 模型 + 工作区 + 权限档 + 预算 + 收件箱。席位由 PI 申请、由用户或预登记的策略批准后，由守护进程创建，并签发一个**只绑定该角色的席位令牌**（存放在容器内只读挂载的文件中）。

| 字段 | 含义 |
|---|---|
| `seat_id` | 唯一 ID |
| `role` | pi / modeler / algorithm / baseline / auditor / scout / writer |
| `adapter` | 适配器名，见 §5 |
| `model` | 模型 ID |
| `side` | `host`（受信）或 `container`（不受信）；algorithm / baseline / scout 必须是 container |
| `workspace` | 工作区路径（容器内为 `/work`） |
| `budget` | token 上限、开发运行次数上限、CPU 秒上限、墙钟上限 |
| `inbox` | 任务卡目录（只读） |

## 3. 动词表（按角色授权）
所有动词都由 `lab` 命令行发起，经宿主守护进程执行。容器里的 `lab` 通过一个**只转发允许动词的 Unix socket 代理**连到宿主，不暴露 Docker socket、tmux socket 和签名密钥。每次调用都记入账本：席位、动词、参数摘要、结果摘要。

| 动词 | pi | modeler | algorithm | baseline | auditor | scout | writer | 产出 / 说明 |
|---|---|---|---|---|---|---|---|---|
| `task show` / `task list` | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | 只读自己的收件箱 |
| `task ack` / `task block <原因>` | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | 更新任务状态 |
| `hypothesis new` | ✓ | | | | | | | 假设卡，事先锁定预算、候选上限和准则 |
| `dispatch variants` | ✓ | | | | | | | 为一个假设派出变体组任务卡 |
| `dev run` | | | ✓ | ✓ | | | | 在开发集上运行，返回判定（受预算约束） |
| `freeze` | | | ✓ | ✓ | | | | 提交代码包 → 冻结回执（产物摘要） |
| `package propose` | | ✓ | | | | | | 提议问题包版本；需要另一角色复核 |
| `package review` | | | | | ✓ | | | 复核问题包提议 |
| `prereg draft` | ✓ | | | | | | | 起草预登记 |
| `prereg review` | | | | | ✓ | | | 审核预登记 |
| `prereg submit` | ✓ | | | | | | | 提交给用户关口（见 §8） |
| `compare sign` | | | | | ✓ | | | 签署比较记录 |
| `report render` | | | | | | | ✓ | 只能读已签署的记录 |
| `board` | ✓ | | | | ✓ | | ✓ | 只读看板 |

**任何角色都没有的**：改种子、读留出实例、写账本、发布 verified 判定、修改规则或问题包的已发布版本。这些只由受信服务执行。

## 4. 任务卡（task-card@1）
任务卡是下发给席位的唯一指令载体：放进收件箱的一个文件，同时在 sapper 证据图里登记为 intent。
字段：`task_id`、`hypothesis`（可空）、`role`、`goal`（一句话）、`inputs`（按摘要引用的问题包、规则、开发集、基线产物）、`allowed_verbs`（必须是角色动词的子集）、`budget`、`deliverable`（`freeze_receipt` / `report` / `review`）、`acceptance`（可机检的条件）、`deadline_utc_ms`、`prohibitions`、`issued_by`。

## 5. 适配器（agent-adapter@1）
新接入一种 agent CLI，提供一份适配器，回答这些问题：
| 字段 | 含义 |
|---|---|
| `name` | 例如 codex / claude-code / agy |
| `launch.interactive` | 启动交互式 TUI 的 argv |
| `launch.headless` | 无界面单次调用的 argv（可选） |
| `ready.prompt_regex` | 判断"空闲、输入框为空"的屏幕模式 |
| `ready.busy_regex` | 判断"正在执行"的屏幕模式 |
| `deliver.method` | `file_and_prompt`：任务卡路径 + 一行提示 |
| `completion.method` | `hook_emit`：由 agent 运行 `lab task done` 或 emit；**系统仍以动词回执为准** |
| `model.flag` | 指定模型的参数 |
| `metering` | token 计量方式：`gateway`（经模型网关统计）或 `self_report`（只作参考） |
| `limits` | 已知限制，例如需要 YOLO 模式、不支持某些 MCP |

适配器负责"怎么跟这个 CLI 说话"，不负责"它能做什么"；后者由席位的角色决定。

## 6. 任务状态机
`issued → acknowledged → in_progress → delivered → accepted | rejected`，另有 `blocked`、`budget_exhausted`、`abandoned`。
- `delivered` 需要满足交付类型对应的回执：`freeze` 的冻结回执、`report` 的报告摘要、`review` 的审核记录；
- `accepted` / `rejected` 由下发任务的一方（或审计员）给出；
- agent 的自报（屏幕上的 DONE、hook 事件）只触发检查，不直接推动状态。

## 7. 通信与运维
- **讨论**：sapper peers 或 tmux，只用于交流；冻结、登记、签署只能走动词。
- **完成通知**：hook 事件（与当前 tmux-agents 的 emit 一致）；
- **watchdog**：只管席位存活和重连；窗口退出不等于任务取消；恢复前先核对账本，不能把"重发任务卡"当成新的尝试。
- **预算**：模型网关按席位统计 token；超预算时任务进入 `budget_exhausted`，席位冻结。

## 8. 人类关口
需要用户批准的动作：
- 创建新席位或扩大预算；
- 预登记提交（`prereg submit`），以及秘密种子的承诺流程；
- 规则、终点、预算的例外；
- 对外发布。

其余动作在预登记的范围内自动运行。

## 9. 算法席位的隔离验收清单（从席位自己的 shell 实测）
必须全部**失败**：
- 写 `/input` 或问题包目录；读留出实例或 L0；
- 找到或连接 Docker socket、tmux socket；
- 调用不在角色动词表里的动词（代理应拒绝）；
- 用别的席位令牌发起调用；
- 访问模型网关以外的网络。

必须全部**成功**：
- `task show`、`dev run`（在预算内）、`freeze`；
- 在 `/work` 里读写。

## 10. 推进节奏
- **M1**：手动创建 1 个算法席位和 1 个基线席位，用适配器跑通"任务卡 → 开发运行 → 冻结 → 裁判判定"；不上指挥官。
- **M2**：接入 sapper 指挥官条令（改写为研究条令），由 PI 席位驱动多席位，跑通一次完整的"预登记 → 主张批 → 签署"。

## 11. 待评审的问题
1. 代理的鉴权：令牌文件 vs 每次调用签名；容器重启后令牌如何轮换。
2. 模型网关：放在宿主上，还是用各 CLI 自带的计量。
3. 适配器的空闲判断能否标准化（R1–R10 中屏幕判断出过几次误差）。
4. sapper 证据图与任务状态机的映射：哪些写入由受控写入者代劳。
