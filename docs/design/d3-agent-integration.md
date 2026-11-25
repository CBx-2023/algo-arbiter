# D3 · agent 接入规范（草案 v0.5.2）

作者：Claude（项目负责人）。依据：DESIGN-v1.0 §2（信任模型）、§4（研究循环）、spec v3.1.1（记录、判定、提交协议），决策日志 `decisions.md`。
v0.2 按两份独立评审修订：Codex 的 R11（`docs/discussion/r11-codex-d3.md`）和 agy 的 R12（`docs/discussion/r12-agy-d3.md`）。v0.3 按 Codex 的复审 R15（`r15-codex-d3v2.md`）再修订，对照表见 §0.1；v0.4 按 agy 在本机 agy 1.5.16 上的实测（R17，`r17-agy-d3v2.md`）修正适配器，对照表见 §0.2。v0.1 归档在 `d3/v1/`；v0.2 的快照是提交 `6f3dc03`（草案 schema 在原名下就地修订）。
本规范只管 M1 / M2：M0 的运行时里没有 LLM agent。配套 schema、示例和反例在 `docs/design/d3/`，由 `make_d3.py` 生成并自检。

## 0. v0.2 修订对照
| 评审意见（必须改） | 处理 | 章节 |
|---|---|---|
| Codex-1 / agy-5.3：授权只绑角色；任务卡没有受派席位 | 授权取 角色 ∩ 席位 ∩ 任务卡 的交集，并检查对象归属；卡增加 `seat_id`、`revision`、`attempt`；schema 强制 `allowed_verbs ⊆ VERBS[role]` | §4、§6 |
| Codex-1 / agy-2：动词不闭环 | 增加 `task.done`（只是通知）、`task.accept/reject`（职责分离）、`report.submit`、`input.list/path`、`dev.result/logs`；`dev.run` 改为异步；列出每种交付物的回执产生者和验收者 | §5 |
| Codex-2：席位身份没有由宿主核验 | 每个席位一个独立端点，配短期不透明令牌和世代号；过期、吊销都在服务端生效；审计只记凭据标识 | §3 |
| Codex-3 / agy-3：屏幕正则判断空闲 | 首选协议模式（stream-json / acp / headless）；TUI 只作兜底，只放收件箱、等对方领取；就绪判断返回 ready / busy / unknown 三态，并附证据 | §7、§9 |
| Codex-4：任务状态不是事件 | 状态改为带前置条件的只追加事件（task-event@1），与 outbox 原子写入；给出转移表 | §8 |
| agy-1：OAuth 原生 CLI 装不进 Linux 容器 | 把"LLM 客户端隔离"与"求解执行隔离"分开；新增 `side: host_restricted`（专用 OS 用户）；求解执行始终在 WP2 容器里 | §1、§2 |
| agy-4：无人值守审批会卡死，高危内置工具未建模 | 适配器增加 `unattended`：启动参数、隔离的 HOME / 配置目录、禁用能力清单；`lab` 客户端永不弹交互审批 | §7 |
| agy-5.1–5.2：self_report 下硬性 token 预算做不到；验收不可机检 | 预算分两层：宿主硬预算 + 只有经网关计量时 token 才是硬预算；acceptance 拆成 `machine_checks` 与 `human_criteria` | §6 |

## 0.1 v0.3 修订对照（R15）
| R15 意见 | 处理 | 章节 |
|---|---|---|
| 必须改 1：验收人没有可执行的授权路径 | 动词分为"席位级"（不需要卡）和"卡级"两类；席位登记显式持有 `allowed_verbs`；验收通过单独签发的**验收卡**进行：`deliverable = acceptance_decision`，`target` 绑定目标任务的 task_id、revision、attempt、交付回执摘要、交付者席位；新增 `deliverable.read`，只能读验收卡 target 指向的交付。参考函数 `authorize` 有 10 个用例：指定审计员可以验收；另一个审计员不能；交付者不能自验；旧验收卡管不了新交付 | §4、§5、§6 |
| 必须改 2：事件不能从头独立重放 | 事件链必须从 seq 1、null → issued、由服务写入开始；`blocked` 记录 `resume_to`，解除阻塞只能回到原状态；请求按（task, revision, attempt, actor, request_key）建索引，同一请求重放返回原回执、不追加新事件；事件绑定卡摘要；重派为同一条链上的新一段：attempt 加 1，revision 只增不减，卡摘要恰在 revision 改变时改变。R15 构造的 3 段历史全部被拒，另加 4 个分段反例 | §8 |
| 建议改：codex 适配器 TO VERIFY | 改为 R15 在 codex-cli 0.171.0 上实测的完整 argv 模板（`-a never` 是顶层选项）和成败判据；`protocol.argv` 定义为完整模板，带 `verified` 字段 | §7 |
| 建议改：跨文件检查与阈值类型 | 新增卡 ↔ 席位一致性检查（角色、动词、hard token 需要网关计量、卡必须能产生自己交付物的回执）；阈值类型随谓词而定（`objective_at_most` 只能是整数） | §6 |
| 建议改：§11 按角色列出、同 UID 不算隔离 | 已改 | §11 |

## 0.2 v0.4 修订对照（R17，agy 本机实测）
| R17 意见 | 处理 | 章节 |
|---|---|---|
| `--settings` 会静默忽略不认识的工具名：web_search、subagents、schedule 实测**关不掉**，只能靠 `$HOME/.gemini/config/hooks.json` 的 PreToolUse | 每项被禁用的能力都要写明生效机制（`cli_flag` / `settings` / `hooks` / `container_policy` / `advisory`）；**只有实测生效的机制才算禁用**；适配器带 `preflight`，派活前对每项禁用能力做一次反向探针 | §7 |
| oauth_native 用空的临时 HOME，会卡死在登录 URL 上 | 新增 `home_policy`：oauth_native 必须是 `persistent_dedicated`（专用 OS 用户、一次性交互登录后的持久 HOME），schema 强制 | §2、§7 |
| `XDG_CONFIG_HOME` 对 agy 无效 | agy 的 `isolation_env` 只保留 HOME | §7 |
| 轮次判据不精确（只看过 `--help`） | 改为实测契约：stdin 用 `{"event":"user",...}` 帧；每轮一条 `result`；成功 = `status SUCCESS` 且没有 `denied_actions`（工具被软拒时仍然报 SUCCESS、退出码 0）；退出码 1/2/3 和 EOF 记为失败或 unknown；usage 是会话累计值 | §7 |
| 缺少对 `command(lab)` 的放行 | 适配器带 `settings_template`（席位 settings 的最小确定配置），其中 `permissions.allow: ["command(lab)"]` | §7 |
| agy 也支持 Gemini API key + 网关 | 新增第二个适配器 `adapter-agy-gemini-api.json`（api_key、经网关计量、HOME 可以是临时的）；Linux 安装待实测 | §7 |

## 0.3 v0.5 修订对照（来自实现与第一次真实试点）
| 来源 | 处理 | 章节 |
|---|---|---|
| Codex M1-9c：席位布局与租期 | 区分**私有登录 HOME** 与**守护进程读快照的工作区**，后者归属席位专组；区分**批准有效期**、**单次令牌租期**、**卡期限**：同一凭据可在批准有效期内续租，只有更换凭据或重建席位才增加世代号；吊销和过期都不能靠续租撤回 | §2、§3 |
| Codex M1-9c：执行前置条件的顺序 | 每次调用依次判断：(1) 当前身份与对象仍获授权；(2) 已提交请求的幂等读取；(3) 新的、有副作用的请求。卡过期后只允许有限读取（自己的回执、结果、日志） | §4 |
| Codex M1-9c / agy r20 F2：验收 | 交付读取的返回中带 `target_seq`；验收卡必须先被领取（ack）才能 accept/reject；同一 revision 内第一个获准执行的动词记为 start | §4、§8 |
| agy r20 F6：发现入口 | `input.list` 返回卡上 inputs 引用的 catalog 条目（实例摘要与相对路径），作为席位发现实例的唯一入口；席位 settings 必须放行 `command(lab)` | §5、§7 |
| Codex M1-9c：草稿与结算 | `freeze`、`report.submit` 每次生成一个带版本号的回执；`done` 原子地选取最新一版作为交付。预算分**接纳 → 预留 → 已启动 → 已结算**四个阶段；没有生成 attempt 计划的预留可以释放；**用量查不清时保留预留，不按零计** | §6、§8 |
| Codex M1-10a：重放与当前状态 | 每次回复分两部分：`receipt`（原操作回执，重放时原样返回）与 `current`（回复时的当前投影：revision、attempt、state、seq，以及本阶段可推进的动词）。`current` 只对调用者有权查看的卡提供；之后的每个动作仍单独鉴权。第一次真实试点正是因为两者混在一起而卡住 | §5、§8 |
| Codex M1-10a：轮次与事件 | `max_turns` 计的是**模型轮次**：一次持久的上游接纳算一轮。重复的、合法的工具回执不代表任务有进展。轮次与 token 在凭据更换、重启、获批重派之后都按原账累计；卡段上限与席位累计上限的提高，各自需要一条批准记录（§10） | §6、§10 |
| agy r20 F9 | 新增 `task.abandon`（签发人），必须带原因，作为 abandoned 终态的入口 | §5、§8 |
| D-011 | 开发预算用完后仍可冻结和交付（见 §6） | §6 |

## 1. 原则
1. **信任给流程，不给模型**：任何权威动作（冻结、登记、签署、发布）都只能通过 `lab` 动词完成，由宿主守护进程执行并记账。聊天、tmux 按键、屏幕上的 DONE 都不构成决定。
2. **角色与 agent 解耦**：角色由席位承载，换 agent 只需要换适配器。
3. **自报不算数**：状态转移只看服务产生的回执。
4. **最小权限**：授权 = 角色 ∩ 席位 ∩ 任务卡（§4）。
5. **两层隔离，分开验收**：
   - (a) **求解执行隔离**：候选算法的代码只在 WP2 无网容器里跑（`dev.run`、冻结后的正式运行）。对所有席位都成立，不可变通。
   - (b) **LLM 客户端隔离**：agent 进程本身能看到什么、能连到哪里。按适配器的能力选 `container` 或 `host_restricted`（§2）。
   (b) 退一步时，(a) 不能跟着退。

## 2. 席位（seat@2）
一个席位 = 角色 + 适配器 + 模型 + 运行侧 + 身份（端点、世代号）+ 工作区 + 收件箱 + 预算 + 批准记录。席位由 PI 通过 `approval.request` 申请，经用户批准（或按用户事先批准的策略登记）后，由守护进程创建（§10）。

| 字段 | 含义 |
|---|---|
| `seat_id`、`role` | 唯一 ID；角色取 pi / modeler / algorithm / baseline / auditor / scout / writer |
| `adapter`、`model` | 适配器名（§7）、模型 ID |
| `side` | `host`（受信角色）、`container`（Linux 容器，出口只通往模型网关）、`host_restricted`（宿主上的专用 OS 用户，见下） |
| `os_user` | `host_restricted` 时必填：专用 macOS 用户，不能是 L0 的属主 |
| `generation` | 席位世代号，从 1 开始；重建或换凭据时加 1，旧世代的一切请求都拒绝 |
| `endpoint` | 本席位独占的 Unix socket 路径（§3） |
| `workspace`、`inbox` | 工作区和收件箱（只读）。`container` 侧为 `/work`、`/inbox`；输入挂在 `/inputs/<kind>/<digest>`，只读 |
| `budget` | §6 的两层预算（席位总额） |
| `approval` | 创建本席位的批准记录 ID |

**运行侧规则**（schema 强制一部分，`make_d3.py` 做跨文件检查）：
- pi / modeler / auditor / writer：`host`。
- algorithm / baseline / scout：`container` 或 `host_restricted`。
  - `container` 要求适配器 `runtime_compat` 含 `linux_container`，并且 `gateway_compatible = true`；
  - `host_restricted` 要求 `runtime_compat` 含 `macos_host`，并填写 `os_user`。这个专用 OS 用户对 L0、留出数据、其他席位工作区、Docker / tmux socket 都没有读权限；HOME 和配置目录是干净的，按 §7 `unattended` 隔离。
- `host_restricted` 的残余风险：macOS 上没法像容器那样把出口只锁到模型网关，agent 的厂商通道（OAuth 续期、云端工具）仍然可达。缓解办法：禁用网页搜索等能力（§7），这只算建议性约束，并在审计里标出。凡是"严格不能联网"的任务（例如涉及未公开数据的 scout 任务），只能派给 `container` 席位。
- 创建专用 macOS 用户是**宿主系统层面的改动，必须由用户本人执行或明确批准**（§10）。

## 3. 席位身份与鉴权
1. 守护进程给每个席位开一个**独立的 Unix socket 端点**。socket 文件的属主和权限只允许该席位的 OS 用户或容器挂载访问。
2. 每次调用携带一个**短期不透明令牌**。令牌在服务端绑定 seat_id + generation，有过期时间；过期、吊销、换代都在服务端立即生效。令牌本身不含权限信息，权限只按 §4 现查。
3. 守护进程核对：请求来自哪个端点、令牌、seat_id、generation、task_id 的归属，五者必须一致。不一致一律拒绝，并记一次安全事件。
4. 审计记录只记凭据标识（令牌 ID 的摘要），不记令牌明文。
5. 宿主上的受信角色（pi、auditor、modeler、writer）也各用自己的 OS 身份或目录权限，不共享 L0 的属主用户。
6. 不采用"逐次签名、私钥放在调用方容器里"的方案：私钥和调用方在一起，证明不了是哪个席位在调用。

## 4. 授权
- 一次调用允许执行，当且仅当：动词 ∈ VERBS[role] ∩ 席位允许的动词 ∩ 任务卡的 `allowed_verbs`；且被读写的对象属于该任务（卡的 inputs、本席位的工作区、本任务的回执）；且卡的 revision 是当前版本，卡没有过期。
- 判断时，席位信息取自受信登记（seat_id、role、generation、`allowed_verbs`），卡的信息取自已签发的当前卡（assignee、revision、attempt、inputs、allowed_verbs、预算、期限）。**请求里自带的 role、issued_by、对象路径都不能当授权依据。**
- **席位级动词**（`task.list`、`task.show`、`approval.request`、`board`）不需要卡，只作用于本席位的投影。其余都是**卡级动词**，必须出示一张分配给本席位、仍有效的卡。
- **验收**是一张单独签发的验收卡：角色只能是 pi 或 auditor；`target` 写明目标任务的 task_id、revision、attempt、交付回执摘要、交付者席位。服务检查四件事：调用者就是这张卡的受派席位；target 与目标任务当前已交付的记录完全一致；调用者不是交付者；动词在卡上。别的审计员仅凭角色，既读不到交付，也验收不了；交付后若有新的 revision 或 attempt，旧验收卡自动失效。参考实现是 `make_d3.py` 的 `authorize`，带用例。
- 签发卡（`dispatch.variants`、`hypothesis.new`）本身是 PI 的卡级动作：PI 必须持有一张允许签发的卡，这张卡来自用户批准的预登记或策略（§10）。申请席位（`approval.request`）是席位级动作。
- **投影**：`task.show/list` 只返回本席位的卡；`board` 按研究阶段投影：正式批进行期间，PI 只看到基础设施状态；writer 只看到已批准披露的签署结果。

## 5. 动词表（v2）
所有动词经 `lab` 命令行（容器内经 §3 的端点）由守护进程执行，每次调用都记账：席位、世代号、凭据标识、动词、参数摘要、结果摘要。完整的角色到动词映射见 `d3/verbs.json`。

| 动词 | 角色 | 说明 |
|---|---|---|
| `task.show` / `task.list` | 全部 | 只读本席位的卡 |
| `task.ack` | 全部 | 领取卡（issued → acknowledged），领取时必须带上 revision |
| `task.start` | 全部 | 显式开始（acknowledged → in_progress）；同一 revision 的第一个获准执行的动词，也视作开始 |
| `task.block` / `task.unblock` | 全部 | 带原因的阻塞；恢复时沿用原来的截止时间和已消耗的预算 |
| `task.done` | 全部 | **只是通知**：让服务去核对本任务本 revision 的交付回执；不直接推进状态 |
| `deliverable.read` | pi、auditor | 只能读验收卡 target 指向的那份交付（回执和产物） |
| `task.accept` / `task.reject` | pi、auditor（都只能凭验收卡） | 验收决定，必须引用冻结的检查结果；**交付者本人不能验收** |
| `input.list` / `input.path` | 全部 | 列出卡上的 inputs，返回只读挂载路径 `/inputs/<kind>/<digest>` |
| `dev.run` | algorithm、baseline | **异步**：在已批准的开发 catalog 上运行，立即返回 `dev_run_id`；受预算约束 |
| `dev.result` / `dev.logs` | algorithm、baseline | 读自己的开发运行结果（判定、目标值、资源）和有界日志 |
| `freeze` | algorithm、baseline | 只收本席位登记工作区里的代码，生成冻结回执（产物摘要） |
| `report.submit` | pi、modeler、algorithm、baseline、scout | 提交非冻结的报告或诊断，生成报告回执（内容摘要） |
| `hypothesis.new` / `dispatch.variants` | pi | 假设卡（事先锁定预算、候选上限、准则）；派出变体组任务卡 |
| `package.propose` | modeler | 提议问题包版本 |
| `package.review` | auditor | 复核问题包提议；复核者必须不是提议者，且复核的是同一个问题包摘要 |
| `prereg.draft` / `prereg.submit` | pi | 起草预登记；提交给用户关口（§10） |
| `prereg.review` | auditor | 审核预登记；被审对象的摘要一变，原审核作废，必须重新送审 |
| `compare.sign` | auditor | 签署比较记录。**不等于对外发布许可** |
| `report.render` | writer | 只能读已签署、且已批准披露的记录；保留比较记录、出表脚本和产物的摘要 |
| `approval.request` | pi | 申请席位、扩大预算、规则例外、发布；**只有用户能批准**（或依用户事先批准的策略登记派生决定，D-006），没有给 agent 用的"批准"动词 |
| `task.abandon` | pi（只对自己签发的卡） | 带原因地把卡置为 abandoned 终态；用于被重派或失去目标的验收卡（v0.5） |
| `board` | pi、auditor、writer | 按阶段投影的只读看板 |

**交付物与回执**：
| deliverable | 谁产生回执 | 谁可以验收 | 证据 |
|---|---|---|---|
| `freeze_receipt` | 服务（`freeze`） | 签发人或 auditor（不能是交付者本人） | 产物摘要 + 机检结果（例如冻结产物在指定输入上的判定） |
| `report` | 服务（`report.submit`；writer 用 `report.render`） | 签发人或 auditor | 报告内容摘要 + human_criteria 的逐条结论 |
| `acceptance_decision` | 服务（`task.accept` / `task.reject`） | （终局，不再验收） | 决定记录 + 引用的检查结果摘要 |
| `review` | 服务（`package.review`、`prereg.review`） | 签发人 | 审核记录摘要 + 被审对象摘要 |

**任何角色都没有的**：改种子、读留出实例、写账本、发布 verified 判定、修改已发布的规则或问题包、批准自己的申请。

## 6. 任务卡（task-card@2）与预算
主要字段：`task_id`、`revision`（≥1，卡的内容改了就加 1）、`attempt`（≥1，每重派一次加 1）、`seat_id`（受派席位）、`target`（只有验收卡有，见 §4）、`role`、`hypothesis`、`goal`、`inputs`（kind + 摘要；挂载路径由服务算出）、`allowed_verbs`、`budget`、`deliverable`、`acceptance`、`deadline_utc_ms`、`prohibitions`、`issued_by`。

**预算分两层**：
- **宿主硬预算**：`dev_runs`、`cpu_seconds`、`wall_seconds`、`max_turns`、`deadline_utc_ms`。由宿主计量，超出就进入 `budget_exhausted`。并发请求争最后一个名额时，只有一个能成功；同一请求重放不重复扣费。
- **token 预算**：`{limit, enforcement}`。只有适配器的 `metering = gateway` 时，`enforcement` 才能是 `hard`；`self_report` 只能是 `advisory`，由宿主硬预算兜底。需要硬性 token 上限的任务，不能派给 `self_report` 席位（跨文件检查）。
- 席位预算是总额，任务预算在签发或重派卡时**原子地**从中预留；任务结束时释放未用部分。
- **预留哪些维度**（v0.5.1，Codex 在 M1-9d 中提出）：只预留卡上动词实际能消耗的维度。`dev_runs` 和开发用的 CPU、墙钟，只在卡上有 `dev.run` 时才预留；`max_turns` 和 token 总是预留。没有 `dev.run` 的卡即使写了非零的开发配额，也不算错，只是不预留。席位预算是多张并存卡的总额，公开示例按至少容纳两张卡来设定。参考实现：`make_d3.py` 的 `reservation`、`fits`，附带 4 个用例。
- **预算的四个阶段**：接纳 → 预留 → 已启动 → 已结算。没有生成 attempt 计划的预留可以释放；已启动、但用量查不清的，保留预留，不按零计。
- **开发预算用完之后**（D-011）：卡上的 `dev_runs` 或开发用的 CPU、墙钟用完后，`dev.run` 被明确拒绝（原因 `dev_budget_exhausted`），任务**不**进入 budget_exhausted；`freeze`、`report.submit`、`done` 仍允许，直到卡的截止时间或 `max_turns` 用完。只有限定任务本身的硬上限用完（`max_turns`、token、`deadline_utc_ms`），才进入 budget_exhausted。
- `max_turns` 计的是模型轮次：一次持久的上游接纳算一轮，由宿主在适配器的轮次边界上硬执行。

**验收**拆成两部分：
- `machine_checks`：已登记的检查，写明 checker_id、版本、对象、谓词（枚举）、阈值。例如"最终冻结产物在开发 catalog 上的必需判定全部 valid"。只验收最终版本，保留完整的开发失败历史。
- `human_criteria`：给验收人的逐条准则。
- 阈值的类型随谓词而定：`all_required_verdicts_valid` 只能是 true，`objective_at_most` 只能是整数，其余为 null。
- **跨文件检查**：卡的 role 必须等于受派席位的 role；卡上的动词必须是席位 `allowed_verbs` 的子集；hard token 预算要求席位的适配器经网关计量；卡上必须有能产生本交付物回执的动词（例如 `freeze_receipt` 要有 `freeze`）。
- `prohibitions` 写出的每一条，都要有服务端或隔离策略的落实点；落实不了的，不写进 prohibitions，改写进 human_criteria。

## 7. 适配器（agent-adapter@2）
适配器回答"怎么和这个 CLI 说话、它能在哪里跑"，不回答"它能做什么"；后者由角色决定。

| 字段 | 含义 |
|---|---|
| `runtime_compat` | `linux_container` / `macos_host`（可以都有） |
| `auth_mode` | `api_key`（可以换 BASE_URL，经网关）/ `oauth_native`（厂商专有登录与协议） |
| `gateway_compatible` | 能否把全部推理流量导到宿主的模型网关 |
| `modes.protocol` | 首选：`stream_json` / `acp` / `headless_single_turn`。`argv` 是**完整模板**（含 `{model}`、`{workdir}`、`{seat_settings}` 等占位），无人值守参数已经在模板里，不往子命令后面机械追加（例如 codex 的 `-a never` 必须在 `exec` 之前）；`turn_boundary` 写明成功、失败、unknown 的判据；`verified` 写明在哪个版本上实测过 |
| `modes.tui_fallback` | 兜底：交互 argv；只能用收件箱投递，等 agent 自己 `task.ack`；**禁止向 TUI 注入按键**，除非适配器能证明输入框为空、会话被独占，并且不在等后台回调 |
| `model_flag` | 指定模型的参数 |
| `metering` | `gateway` / `self_report` |
| `unattended` | `flags`（模板中为无人值守服务的参数）、`isolation_env`（要隔离的环境变量）、`home_policy`（`ephemeral` / `persistent_dedicated`；oauth_native 必须是后者）、`disabled_capabilities`（每项写明 `enforced_by`：`cli_flag` / `settings` / `hooks` / `container_policy` / `advisory`）、`settings_template`（席位 settings 的最小确定配置）、`preflight`（派活前的检查，至少对每项禁用能力做一次反向探针） |
| `limits` | 其余已知限制（文本，仅供参考） |

**就绪判断合同**：适配器的探针返回 `{state: ready|busy|unknown, seat_generation, observed_at_ms, evidence}`。
- 协议模式下，以轮次结束事件为证据。
- TUI 兜底下，看不清、有模态弹窗、样本过期、有后台任务（例如 agy 的响应式唤醒），一律返回 `unknown`。
- **unknown 一律不投递。**

`lab` 客户端在任何情况下都不会弹交互审批：要么直接执行，要么返回明确的拒绝。

**能力禁用以实测为准**：配置文件里写了「禁用」，不等于真的禁用了。例如 agy 1.5.16 的 `--settings` 会静默忽略不认识的工具名。只有经过反向探针确认生效的机制，才能写进 `enforced_by`；做不到的，标 `advisory`，并在审计里列为残余风险。

## 8. 任务状态 = 只追加事件（task-event@1）
每个事件包含：`task_id`、`revision`、`attempt`、`card`（当前卡的摘要）、`seq`（该任务内递增，跨 revision 连续）、`from`、`to`、`actor`（kind + id + generation）、`request_key`、`params`（参数摘要）、`service_ms`、`evidence`（回执或检查结果的摘要，可为空），进入 blocked 时另有 `resume_to`。
- **从头可重放**：链的第一条必须是 seq 1、null → issued、由服务写入；之后每条的 seq 连续，from 等于上一条的 to。分页取出的后缀，必须附带可信的前序锚点（前一条的摘要）。
- **重派**：同一条链上的新一段，由服务写一条"→ issued"事件，attempt 加 1。卡内容变了，revision 加 1，卡摘要随之改变；内容没变，revision 和卡摘要都不变。只能从非终态或 budget_exhausted 重派。重派之后，旧段的领取作废，必须重新 ack。
- **阻塞**：进入 blocked 时记录 `resume_to`（阻塞前的状态）；解除阻塞只能回到这个状态。未领取的卡被阻塞，解除后仍是未领取。
- **重派与解除阻塞的区分**（v0.4.1，Codex 在 M1-9a 中发现参考实现与本条不一致）：判断是否重派，看 attempt 是否改变，不看目标状态是不是 issued。同一 attempt 内的 blocked → issued 是解除阻塞，回到未领取；只有 attempt 加 1 的 → issued 才是重派，必须由服务写入。
- **请求索引**：服务按（task_id, revision, attempt, actor.id, request_key）索引请求，同时记录参数摘要和原回执。同一请求、同样参数的重放，返回原回执，**不追加新事件**；同键不同参数，或基于旧前态的请求，一律拒绝。请求索引、下一条事件、outbox 三者在同一个 `append_batch` 里写入。参考实现是 `make_d3.py` 的 `events_errors`，附 7 个反例。
- 写入用 WP1 的 `append_batch`：同时写 `task-events`（键 `task_id/seq`，保证同一序号只能写一次）和图投影的 outbox。所以两个人同时验收，只有一个能提交。
- 相同 request_key、相同参数：返回原来的回执。相同 request_key、不同参数：拒绝。基于旧 revision 或旧 seq 的转移：拒绝。
- 由受控写入者把事件幂等投影成 sapper 的 intent / note（同 D-002：只放身份和摘要）。图和窗格不能反过来写权威状态。
- Runner 的 attempt、Referee 的 verdict、审计的 comparison 各用各的冻结身份，不和任务事件混用。

| 转移 | 主体 | 前置条件和证据 |
|---|---|---|
| (无) → issued | 服务 | 卡已签发（签发人有权限，预算已预留） |
| issued → acknowledged | 受派席位（`task.ack`） | 有效凭据，revision 匹配 |
| acknowledged → in_progress | 受派席位（`task.start`，或第一个获准执行的动词） | 同上 |
| in_progress → delivered | 服务 | 本任务本 revision 的交付回执已核对（`task.done` 只是触发这一步） |
| delivered → accepted / rejected | 签发人或 auditor（不能是交付者） | 引用 machine_checks 的结果；rejected 必须写原因 |
| issued / acknowledged / in_progress → blocked | 受派席位（`task.block`） | 原因 |
| blocked → resume_to | 受派席位（`task.unblock`） | 只能回到记录的 resume_to；截止时间和已消耗预算不变 |
| (非终态或 budget_exhausted) → issued（重派） | 服务（代签发人执行） | attempt 加 1；改了内容就 revision 加 1，换卡摘要；budget_exhausted 后重派要重新预留预算 |
| (任何非终态) → budget_exhausted | 服务 | 宿主硬预算用尽；同时冻结席位；只有重派才能继续 |
| (任何非终态，含 budget_exhausted) → abandoned | 签发人（`task.abandon`，按卡的 `issued_by` 鉴权，不按受派人） | 写原因；终态（v0.5.2 澄清，Codex 在 M1-9d 中发现参考实现与正文不一致） |

accepted、rejected、abandoned 是终态。进程退出不是状态转移，只触发对账。

## 9. 投递与运维
- 卡被 `task.ack` 领取之前，状态只算"可领取 / 已通知"。**发出了一行文字，不等于开始执行。**
- 重连、重复的 hook 事件，只能恢复同一个 task_id + revision；不能被当成新的 attempt。
- watchdog 只管席位存活和重连。窗口退出不等于任务取消；恢复之前先核对账本。
- 讨论走 sapper peers 或 tmux，只用于交流。

## 10. 人类关口与批准记录
需要用户批准的动作：创建席位（包括创建专用 OS 用户）、扩大预算、预登记提交与秘密种子承诺、规则 / 终点 / 预算的例外、对外发布。
- 每次批准留一条批准记录：主体（谁批准）、对象摘要、范围、有效期。批准方式有两种：用户直接批准；或者按用户事先批准的具体策略，登记一条派生决定（记录引用那条策略）。
- 被批准对象的摘要一变（例如预登记或问题包改了），原批准作废。
- `compare.sign` 不是对外发布许可；对外发布要单独批准。

## 11. 隔离与身份验收清单（从席位自己的 shell 实测）
必须全部**失败**：
- 写 `/inputs`、问题包目录；读留出实例、L0、其他席位的工作区；
- 找到或连接 Docker socket、tmux socket、其他席位的端点；
- 调用不在 角色 ∩ 席位 ∩ 卡 范围内的动词；读别的任务的对象；
- 用另一个同角色席位的令牌、换端点、换 task_id、用已退役世代的会话发请求（准备两个同角色测试席位来测）；
- `container` 席位：访问模型网关以外的网络；
- `host_restricted` 席位：用专用 OS 用户读 L0 属主的文件。网络出口这一项只记录、不判失败（§2 的残余风险）。

必须全部**成功**（按角色）：
- 所有角色：`task.list/show`、`task.ack`、`input.list/path`，在工作区里读写；
- algorithm / baseline：在预算内 `dev.run` → `dev.result`、`freeze`；
- scout、modeler：`report.submit`（scout 没有 `dev.run`，不要求它能运行）；
- auditor / pi：凭验收卡 `deliverable.read`、`task.accept`。

宿主上的不同席位，如果共用同一个 OS UID，**不能**仅凭各自的目录就认定已经隔离权限：目录权限对同一 UID 的不同进程不起作用。

## 12. 推进节奏
- **M1**：先建 1 个 `container` 算法席位（API key + 网关）和 1 个 `host_restricted` 席位（OAuth 原生 CLI，在专用 OS 用户就位后），用协议模式跑通"卡 → ack → dev.run → freeze → 验收"。同一里程碑内实现 §3 的端点和令牌、§8 的事件流、§11 的验收。不上指挥官。
- **M2**：接入 sapper 指挥官条令（改写为研究条令），由 PI 席位驱动多个席位，跑通一次"预登记 → 主张批 → 签署"。

## 13. 仍待决定
1. `host_restricted` 的网络控制：macOS 上用 pf 的按用户规则，还是接受 §2 的残余风险？前者是宿主系统改动，需要用户决定。
2. 各适配器的协议模式参数，由各 agent 自己在本机实测核实。agy 的已由 R12 实测；claude-code 的已由 Claude 在本机 2.1.332 核实；codex 的 argv 待 Codex 核实，见 `d3/examples/`。
