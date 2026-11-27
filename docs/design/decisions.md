# 决策日志

每条决策写明依据（可复现的数据或评审结论）和生效范围。修改已生效的决策，必须新增一条记录，不改旧记录。

## D-001 · M0 的关闭容差与并发上限（2026-11-25，Claude）
- **决定**：M0 预登记 `close_tolerance_ms = 50`，并发上限 **4**，各 worker 的截止时间至少错开 50 ms。M1 的暂定值为 `close_tolerance_ms = 100`、并发 ≤ 8。M1 正式预登记前，须在真实 Runner + DockerBackend 下复测 30 次，用复测数据替代暂定值。
- **依据**：WP2c（agy）与 Claude 的复跑结果。错峰时冻结延迟最大值：C1 为 26.7 / 23.3 ms，C4 为 30.3 / 21.3 ms，C8 为 32.3 / 32.6 ms。8 个容器同时冻结时最大 65.9 ms，超过 50 ms，所以 M0 必须错峰。真实 Runner + DockerBackend 单并发下 F−D 为 6–28 ms（WP8b 报告与 Claude 的探针）。泄漏文件数为 0。
- **范围**：仅限本机 Docker Desktop（linux/arm64，18 vCPU，8 GB）。换主机或换文件共享方式都要重测。

## D-002 · 图投影只放身份（2026-11-25，Claude，采纳 R-WP9）
- **决定**：sapper 图中的 note 只含 run_id、attempt、seq 和已签 verdict 的摘要，不放状态和目标值。需要成绩的一方，按摘要从 L0 读取权威 verdict。是否把成绩投影给特定角色、在什么时点揭盲，留待以后另行决定。
- **依据**：DESIGN §3 中"图是工作记忆，不是证据"；Codex R-WP9 必须改第 4 项。

## D-003 · BGA 复现用论文忠实版解码器（2026-11-25，Claude）
- **决定**：复现论文结果时，只用忠实于 Ding 2024 Algorithm 1 的解码器。WP12b 若加入扩展解码器，必须用参数显式开启、默认关闭，并且只用于 M1 的对照实验。
- **依据**：WP12 复验时发现，odd-pair 和 buffer-detour 两例在 3 个种子下都比已证最优多 1 tick。原因需要 WP12b 判定。

## D-004 · 修订 D-001：50 ms 在 Runner 全链路上不成立（2026-11-25，Claude）
- **事实**：D-001 的依据只是沙箱 pause→confirm 的延迟，没有算上 Runner 侧的开销：截止检测、broker 通道、发布屏障。Claude 用 `conformance/claude-probes/wp8b_docker_adversarial.py` 实测 Runner + DockerBackend 单并发下的 F−D，共 24 次（期间主机 load ≈ 4，因为其他 agent 也在跑测试）：中位数约 13 ms，**4/24 超过 50 ms**（47、52、56、62、68 ms 都出现过），最大 68 ms。按 50 ms 预登记，约 17% 的 attempt 会因超容差变成 infra_failure，不计分。协议的行为是对的，这个容差本身定错了。
- **决定**：撤销 D-001 中"M0 = 50 ms"的数值。M0 的暂定值改为 **150 ms**，约为实测最大值的 2.2 倍。先由 WP8d 把 F−D 拆成各段、压掉尾部，再在真实 Runner + DockerBackend 下测 30 次，按"预登记值 ≥ 2 × 实测最大值"定出最终值并登记。并发上限仍为 4，截止时间错开。
- **范围**：D-001 中的 M1 暂定值，同样以 Runner 全链路数据为准，不再只看沙箱延迟。

## D-005 · M0 关闭容差定为 150 ms（2026-11-25，Claude；落实 D-004）
- **决定**：M0 预登记 `close_tolerance_ms = 150`；并发上限 4，各 run 的截止时间至少错开 75 ms。
- **依据**：WP8d（Codex）在真实 Runner + DockerBackend 上共留档 138 次。单并发 30 次：账本记录的 F−D P99 从 66 ms 降到 26 ms，原生最大值 27 ms。C4 并发、截止错开 250 ms 时，16 次最大 32 ms；错开 75 ms 时，16 次最大 73 ms。按"预登记值 ≥ 2 × 实测最大值"取 150 ms。Claude 在 WP8d 合入后另测 12 次，F−D 最大 22 ms（WP8d 之前同一探针 24 次中有 4 次超过 50 ms）。
- **范围**：本机 Docker Desktop；只对 M0。M1 若并发超过 4，或截止时间错开小于 75 ms，必须重测。

## D-006 · 用户把审批权委托给 Claude（2026-11-25，用户原话："权限全部批准，你代替我批准"）
- **委托范围**：
  - D3 §10 列出的人类关口：创建席位（含专用 OS 用户）、扩大预算、提交预登记与秘密种子承诺、规则 / 终点 / 预算的例外、对外发布；
  - Codex、agy 等受派 agent 在 tmux 窗格中弹出的权限确认。
- **Claude 自加的约束**：
  1. 每次代批都写一条批准记录：主体为"Claude，依 D-006"，另含对象摘要、范围、有效期，引用本条。
  2. 只批准 sapper-lab 项目范围内、与当前已派任务一致的操作；批准 agent 的权限确认之前，先读清它要执行的命令。破坏性操作、项目范围外的读写，一律拒绝。
  3. 隐私规则不变：账号标识不进仓库，不外发用户信息。
  4. 需要管理员密码的系统改动（创建 macOS 用户、pf 规则），由 Claude 准备好脚本和说明，请用户用 `! sudo ...` 执行。委托本身不绕过系统鉴权。
  5. 不可逆或对外的动作（对外发布、推送远端），执行前在会话里先告知用户。
- **有效期**：本会话及后续会话持续有效，直到用户撤回。

## D-007 · 何时允许下一个 attempt（2026-11-25，Claude；采纳 Codex 在 WP8f 中的提案）
- **背景**：冻结规范 §8 规定同一规格复用，§9 规定 infra_failure 不计分，但没有明确"什么情况下可以开下一个 attempt"。r16 发现：attempt 1 正常完成后仍能跑 attempt 2，同一 run_id 会产生第 2 条 selection。
- **决定**（M0 Runner 的准入规则；不改冻结 schema）：
  1. 只有前一个 attempt 的结局是 `infra_failure`、已完成清理、且原定的绝对总预算还没用完时，才可以**显式请求**下一个 attempt；
  2. 结局为 completed、timeout、crashed、oom、killed_budget、cancelled 的，一律不再开新 attempt：timeout 在 anytime 模式下本身就是有效结果；
  3. 同一个 attempt 重入，返回原结局（幂等）；
  4. 新 attempt 不得延长原定的绝对截止时间。
- **影响**：r16 的断言 `test_retry_attempt2_and_reentry_cannot_extend_sealed_deadline` 预期"timeout 之后 attempt 2 可运行、只是截止时间不延长"，与本决定不符；由 agy 在复验时按 D-007 改为"timeout 之后 attempt 2 被拒"。
- **以后**：若冻结规范升级，把这张许可表正式写进 §9。

## D-008 · 复现用的数量计时模式：入批和出批都按件计（2026-11-25，Claude；M1-3 第一步）
- **事实**（冻结裁判实测）：附录 A 在 rules@3 的 `per_unit_at_batch` 下（入批 4 份，含 1 个虚拟件；出批 3 份，只计真实件）逐条复现 Table A.2 的 **41/41** 个完成时刻，目标 760 = 76.0 min，判为 valid。整架计时 `per_trip` 下，只有 j=13（+2.1 min）和 j=14（+1.4 min）两处对不上。
- **推论**：只在入批时按件计（`enter_bpm_by_q`，WP11 v0 在 rules_contract 中的推断默认）会在 j=14 少 1.4 min，此后全部前移，最终 74.6 ≠ 76.0。也就是说，**除非另外假设一个固定的出批开销，这个模式已被论文自己的数据否定**。"整架搬运 + 固定装卸开销"同样能拟合这一个批次；附录 A 只有一次批访问（q=3），区分不了这两种解释（与 DESIGN §6.2 G6"出批模式不可辨认"一致）。
- **决定**：
  1. 复现实验默认用 `per_unit_at_batch`（= enter_exit_bpm_by_q，出批只计真实件），它是 rules@3 已支持、且与附录 A 逐条吻合的模式；
  2. `enter_bpm_by_q` 只作敏感性变体，并注明"需另设出批开销才与附录 A 相容"；
  3. "整架 + 固定装卸开销"以及其他 G6 模式，需要发 rules@4 才能裁判，作为低优先级的 M1-3 提案，走串行评审。
- **影响**：GeneratorSpec v1（M1-1）的 rules_contract 默认值改为与本决定一致。

## D-009 · M1 正式比较的运行条件（2026-11-25，Claude；采纳 M1-8 的建议）
- **决定**：M1 中凡是要进入比较报告的运行，都按以下条件执行：
  - 并发**固定**为一个档位，上限 4，同一份报告内不混用档位；
  - `close_tolerance_ms = 150`；
  - 相邻 run 的截止时间间距目标约 100 ms（实测 96–118 ms）。
- **依据**：M1-8（Codex）在 C1、C2、C4 下各采 32 次真实 BGA 截止关闭，F−D 最大值分别为 22、39、28 ms，96/96 在容差内；吞吐每分钟 5.71、11.15、19.81 个 run，近似线性。Claude 独立重跑 C4，32 次 F−D 最大 40 ms，吞吐每分钟 19.45 个。
- **范围**：本机 Docker Desktop。并发超过 4 要重新测。

## D-010 · M1-10 的第一个席位走 container 路线，模型用 DeepSeek（2026-11-26，Claude，依 D-006）
- **背景**：用户提供了一个 DeepSeek API key，并把后续工作整体交给 Claude 接管。key 只存在仓库外的 `~/.sapper-lab/secrets/deepseek.key`（0600），不进 git、不进云盘备份、不进日志。
- **决定**：
  1. M1-10 先上 **container 席位**：宿主上运行**模型网关**，由它持有 key，按席位签发令牌，按 API 返回的 usage 记账并做**硬性** token 上限；agent 在 Linux 容器里运行，网络只能到达网关，容器内拿不到 key。
  2. agent 先用一个自研的极简循环 `lab-lite-agent`：调用 DeepSeek 的 chat 接口，带少量工具（在 `/work` 里执行命令，经 socket 调 `lab` 动词）。它作为第一个 D3 适配器（protocol 模式），之后再评估第三方 CLI。
  3. 费用上限：M1-10 试点**全部席位合计不超过 1,000,000 token**，由网关强制执行，到上限即拒绝请求。
  4. 需要 OAuth 交互授权的 host_restricted 席位（agy）推迟：OAuth 授权必须由用户本人在场完成。
  5. 不使用用户提供的电脑密码；container 路线不需要 sudo。
- **安全检查**（M1-10 验收的一部分）：容器内读不到 key；容器只能访问网关，访问其他地址都失败；网关的日志和账本里只有 key 的指纹，没有明文。
- **D-010 补充（2026-11-26，Codex 在 M1-10a 中请示）**：DeepSeek 官方公告（api-docs.deepseek.com/news/news260424，Claude 已核实）写明：`deepseek-chat` 和 `deepseek-reasoner` 在 2026-07-24 15:59 UTC 之后完全停用，新型号 ID 为 `deepseek-v4-flash` 与 `deepseek-v4-pro`，接口地址不变。白名单唯一模型改为 **V4 Flash，非思考模式**。实际 ID 以接口 `GET /models` 的返回为准（这个调用不消耗 token）；若返回的 ID 与公告不同，停下来报告。token 硬上限不变。
- **D-010 补充 2（2026-11-26）**：Codex 用 key 调用 `GET /models`，返回 `deepseek-flash` 与 `deepseek-v4-pro`。官方价格页（api-docs.deepseek.com/quick_start/pricing，Claude 已核实）写明："Use `deepseek-flash` as the model name"，对应 DeepSeek-V4.1-Flash-1017；旧名 `deepseek-v4-flash` 仍被接受，但已路由到同一新模型。**批准唯一上游模型 ID `deepseek-flash`，关闭思考模式**；限额不变（每卡 200,000，全局 1,000,000）。按价格页，全局上限对应的最高费用约 1.2 美元。更正记录：补充 1 中 Claude 依据较早的公告给出的 `deepseek-v4-flash` 已经过时，以本条为准。
- **D-010 补充 3（2026-11-26）：M1-10a 第一次真实试点的负结果与重派。** agent（deepseek-flash，非思考模式）领卡、开始之后，反复调用 task.ack 和 input.list，直到用满封存的 max_turns=24；共消耗 11,805 token，没有发起任何 dev.run，key 扫描通过。Codex 找到的原因：重放旧的 ack 回执时，返回内容被 agent 当成了当前状态；服务没有提示当前阶段可以做哪些动作。**裁定**：
  1. 负结果完整保留：事件链、全部用量、agent 的轮次记录，写进 M1-10a 报告。这是"服务对真实 agent 是否可用"的第一份数据。
  2. 修复后，在假上游上做离线回归，**必须重放这次失败的模式**（重复 ack、重复 input.list），确认 agent 能拿到当前状态和可行动作。之后批准按 D3 §8 由服务**重派 attempt 2**：保留原段和全部用量，席位累计（200,000）和全局（1,000,000）都不重置；max_turns 仍为 24。
  3. 若 attempt 2 仍未在轮次内发起 dev.run，停下来报告。**没有 Claude 的批准，不得开 attempt 3。**
  4. 修复的方向：重放仍返回原回执（D3 §8 不变），但要同时附上当前的任务状态和本阶段的可行动作，且两者清楚区分。如需修改 D3 正文，列出建议，由 Claude 修改。
- **D-010 补充 4（2026-11-26）：预算扩大的批准记录**（D3 §10 的人类关口，Claude 依 D-006 代批）。对象：M1-10a 试点所用的那一个席位。范围：席位累计 max_turns 从 24 提高到 **48**，attempt 2 这一段最多 24 轮。不变：席位累计 token 上限 200,000、全局 1,000,000、已用掉的 11,805 token 原样计入、同一席位、同一工作任务、同一全局账本。有效期：仅限这次重派；attempt 3 需另行批准。

## D-011 · 开发预算用完后仍可交付（2026-11-26，Claude，D3 规范所有者）
- **决定**：卡上的 `dev_runs` 或开发用的 CPU、墙钟用完，只关闭 `dev.run`（拒绝原因为 `dev_budget_exhausted`），任务不进入 budget_exhausted；`freeze`、`report.submit`、`done` 在卡的截止时间和 `max_turns` 内仍然允许。只有限定任务本身的硬上限（`max_turns`、token、`deadline_utc_ms`）用完，才进入 budget_exhausted，此后只能重派。
- **理由**：用完开发预算的席位，仍应能交出它最好的代码；冻结和交付本身不消耗算力，宿主上限（轮次、token、截止）依然兜底。Codex 在 M1-9c 中指出，按旧版 §8，额外一次合法但已无名额的 dev.run 就会冻结席位，使其无法交付。
- **影响**：写入 D3 v0.5 §6；服务实现由 Codex 在 M1-9d 中对齐。

## D-012 · Codex 周用量将尽时的分工（2026-11-26，Claude）
- **事实**：Codex 界面显示 `weekly limit: only 5% left · resets at 6:31 PM on 2 Dec`。Codex 弹出"是否切换到 gpt-6-luna"的菜单时，Claude 选择了保持当前模型（用户此前说过"不用考虑额度问题"，后续工作也需要强模型）。
- **决定**：
  1. Codex 剩下的额度优先用于完成 M2-0a（holdout 服务）；
  2. 后台额度哨兵监视两个 agent 的窗格，一旦出现额度耗尽的提示就通知 Claude；
  3. 若 Codex 中途停下，由 Claude 从它已提交的进度接手；在 12 月 2 日额度重置之前，需要独立复审的工作交给 agy。

## D-013 · M1-11 判定阶段中断后由 Claude 续跑（2026-11-27，Claude）
- **事实**：243 个 run 已于 11-26 00:51–01:19 全部跑完。判定阶段是串行的，到 11-26 13:48 已判完并择优 128 个 run（6,823 条判定）。随后 agy 所在的 tmux 服务器被重启（新服务器启动于 14:50），驱动进程随之终止。账本完整性校验通过，没有半截记录。agy 留下的代码未提交，但其修改时间早于 L0 的创建时间，已原样提交为 `64ae0a7`。
- **决定**：不重跑、不改计划。新增 `resume_judging.py`：在同一个 L0 上、用同一份代码，通过裁判生产入口补判剩余的 8,320 条；抽 24 条已发布的判定重判，必须逐字节相同；然后对全部 243 个 run 做择优。M1-11 报告中如实写明这次中断与续跑。
- **发现**：判定每条约 8 秒，几乎全花在 `Ledger.records()` 每次调用都对整本账本重新校验、重新解析上，所以判定总耗时随账本增长而呈平方增长。这不影响正确性，但 **M2 正式研究之前必须解决**，见 `docs/tasks/codex-batch21-draft.md`。M1-11 本身不改代码，以免同一批判定混用两个版本的账本实现。

## D-014 · MVP-0.1 的收口取舍（2026-11-27，Claude）
- **网关令牌 15 分钟窗口**：网关令牌在签发时就固定了到期时间，取当时席位凭据的 15 分钟租期，之后的续租不会延长它。这是有意的设计，防止续租悄悄扩大已签发的授权。MVP 不改这一点：真实席位阶段必须在 15 分钟内完成，智能体在第 540 秒提示模型收尾。M1-10a 第二段只用了 8 轮。正规的令牌刷新路径，即席位凭据续租后由受信控制重新签发网关令牌，放到 MVP 之后。
- **调度器隐患**（line B 发现）：`lab/compare/dispatch.retained_schedule` 的线程局部变量 `local.start`、`local.origin`、`local.load` 不会按 run 重置。恢复一个"已有计划、但还没有 manifest"的 attempt 时，可能抛出 `AttributeError`，也可能沿用上一个 run 的值，算错间隔。MVP 的评测使用自己的调度器，不受影响；修复列入批 21。
- **holdout 复审 R21**：3 项必须改、8 项建议改，正在 `holdout-fix` 分支修复；修复后由原复审者独立复核，必须改的项清零后才打 `mvp-0.1` 标签。真实 `--real` 研究在修复合入之后再跑，保证它用的是最终的派生代码。

## D-015 · mvp-real-1 的两项发现与修复（2026-11-27，Claude）
- **结论保留**：mvp-real-1 按预登记判为 `inconclusive`（4 对 infra），报告见 `docs/reports/MVP-real-1.md`；同一研究不重跑，新研究用新 ID（mvp-real-2）。
- **镜像在研究中途被重新标记**：`ensure_solver_image` 把任何 Docker 错误都当作"镜像不存在"，在 Docker 抖动时由多个 worker 并发重建。已改为只在 404 时构建、按 ID 引用时从不构建、构建串行。镜像内容未变（创建时间同一纳秒），但索引摘要变了，因此 **M1-11 身份文件中的 `image_id` 应取运行时的 `sha256:9c5875fdf3af047b214e3b933c270abc427f71766fea6d8fa93a3cdea50eaed5`**：该值由 Claude 于 11-27 续跑开始前查得，创建时间相同。续跑脚本在结束时读到的会是新的索引摘要，写报告时需要更正。
- **真实模型只读不改**：智能体的历史截断让模型反复重读同一文件。已加入工作步骤和"只读不改"提示。是否"必须改了代码才算候选"，作为后续研究预登记条款的候选，MVP-0.1 不加。

## D-016 · 席位智能体换成开源 pi，并提高预算（2026-11-27，Claude，依用户指示）
- **用户决定**：容器席位换用成熟的开源 pi coding agent（`@earendil-works/pi-coding-agent` 1.5.2，MIT 许可）来驱动 DeepSeek。契约见 `docs/design/pi-seat.md`。网关、计量、隔离、守护进程、holdout 与评测都不变；lite agent 保留为另一种 harness。
- **预算**：pi 每轮都会重发完整上下文。真实运行的卡上限为 1,500,000 token，`max_turns` 为 150；全局上限从 1,000,000 提到 5,000,000（此前已用 179,822）。用户此前明确表示"不用考虑额度问题"。
- **会话时长**：网关令牌的 15 分钟窗口保持不变（D-014），pi 会话的墙钟上限为 780 秒。
- **已知不稳定**：`lab/runner/tests/test_execution.py::test_runner_sigkill_after_live_receipt` 在机器负载高时偶尔失败（崩溃时序断言）。单独连续跑 3 次都通过，它不涉及 Docker，也不涉及 D-015 的改动。

## D-017 · Docker 镜像查询的瞬时 500（2026-11-27，Claude）
- **事实**：mvp-real-1 与 mvp-real-2 的评测期间，Docker Desktop（containerd 镜像存储）在容器频繁创建、删除时，对 `GET /images/.../json` 间歇返回 500；空闲时测得 0/120 失败。real-2 因此有 7 对受影响，按预登记判为 `inconclusive`，结论保留。
- **决定**：
  - 镜像 ID 在进程内只解析一次；
  - 只读 GET 请求有界重试 3 次（最多 1.75 秒），非幂等请求不重试；
  - 不降低 D-009 的并发档位。
  
  下一次真实研究使用新 ID mvp-real-3，研究文件不变（席位 pi、模型 deepseek-flash、规则 `mvp-paired-signflip@1`）。

## D-018 · pi 的会话续跑、按卡对账、席位失败按 no_candidate 收尾（2026-11-27，Claude）
- **事实**：mvp-real-3 中，模型回复纯文字后 pi `--print` 就结束了，卡没有交付；退出时一个在途请求成了 `upstream_unconfirmed`；按全局范围做的对账检查把席位阶段判为失败，编排器随之崩溃。报告见 `docs/reports/MVP-real-3.md`。
- **决定**：
  - 启动器在卡未交付、剩余时间足够时续接同一会话，最多 6 次，仍受 780 秒总上限约束；
  - 对账只核对本卡的请求，`upstream_unconfirmed` 按预留全额计入；
  - 编排器把 `SeatPhaseError` 视为 `no_candidate`，holdout 不派生；
  - mvp-real-3 以 `no_candidate` 收尾，下一次真实研究使用 mvp-real-4。

## D-019 · 评测在 Docker 抖动下的稳健性（2026-11-27，Claude）
- **事实**：mvp-real-4 中，候选在计分的 24 对里 18 胜 6 负（p ≈ 0.006），但 3 对受 infra 影响，按预登记判为 `inconclusive`。故障是 Docker Desktop API 的瞬时 500，涉及创建、启动、暂停、查询镜像和删除容器；重试要么被立刻发起，要么因为清理失败被拒绝。
- **决定**：
  - DELETE 与 GET 一样做有界重试；
  - infra 重试前暂停 5 秒，再等 `/_ping` 恢复（最多 30 秒）；
  - 真实研究的评测并发设为 2，总墙钟 420 秒，写入研究文件作为预登记内容；
  - 判定规则不变：仍然是"任何一对的 infra 故障没有消除，结论就是 inconclusive"，不放宽，也不对已完成的研究重新解读；
  - 汇报任何结论时，都把全部真实研究一并列出。

## D-020 · 以 algo-arbiter 为名公开发布（2026-11-27，依用户指示）
- **用户决定**：项目改名为 **algo-arbiter**，在 GitHub 上创建公开仓库 `CBx-2023/algo-arbiter`，推送 `main`、`m1-replication` 以及标签 `m0`、`mvp-0.1`。
- **发布前的全历史扫描**：
  - 模型 key（包括片段）、电脑密码、用户的邮箱都没有出现过；没有论文 PDF 或页面图片；提交作者邮箱是 GitHub 的匿名地址；
  - 历史中有若干本机绝对路径，会暴露本机用户名，用户知情；
  - 论文衍生数据在 README 中注明出处与权利归属。
- **待用户决定**：许可证（目前没有 LICENSE 文件，默认保留所有权利）。
- **补充（同日）**：依用户指示，添加 MIT 许可证（`LICENSE`，版权人为 CBx-2023）。README 写明它不覆盖论文及其衍生数据的权利，以及子模块和 pi 各自的许可证。
