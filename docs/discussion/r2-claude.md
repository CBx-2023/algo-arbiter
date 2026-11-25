# R2 · Claude：吸收 Codex R1 批评后的方案 v0.2

Codex 的四点（`r1-codex.md`）我全部接受，并抽查了一处：`cmd_brainstorm_pick` 的文档字符串就是"confirm it, abandon siblings from same batch"（lib/sapper.py:3172），确实不能直接用于消融。下面是修正后的设计。算力层仍等 agy 的 `30`/`31`。

## 1. 修正一：证据不进图，图只是工作记忆
R1 想把 fact 分成 candidate/verified。Codex 指出这样不行：`data` 里的字段谁都能写（含 status），而 frontier 和 recall 会读到所有 fact，未经复核的成绩照样会影响下一轮推理。改为**四份记录 + 一个受控写入者**：

| 记录 | 内容 | 谁能写 | 性质 |
|---|---|---|---|
| Run manifest | 代码哈希、问题包摘要、实例 ID、参数、种子、预算（FE 与墙钟）、硬件、依赖锁 | Runner 生成 | 不可变 |
| Result ledger | 原始解、自报目标值、日志；**失败的运行也保留** | 算法进程只能追加到自己的输出目录，由 Runner 收进账本 | 只追加 |
| Verdict | 可行性、重算后的目标值、与自报值的差异、校验回执摘要 | **只有裁判进程** | 每个 run_id 幂等，只有一份 |
| Comparison | "A 优于 B"：一组 run_id、统计脚本哈希、预登记版本、结论 | **只有审计员**签署 | 不可变 |

- 图（Store）里只出现由受控写入者发布的 note，内容是 run_id 加回执摘要。旧 fact 继续作为工作记录，但**没有回执的记录不能作为成绩证据**。报告和 KB 入库时都要对着账本核验。
- 发布顺序与 sapper 的 auto 相反：先由裁判判定，再写图。auto 的"先结案、再选择是否验证"（lib/sapper.py:3841）不能沿用。

## 2. 修正二：职责分离靠隔离，不靠约定
Codex 指出，worker 不同 cwd 仍共享图，启动命令可以跳过权限检查，peers/send 也证明不了是谁批准的（docker/commander/worker.sh:327、:394；lib/sapper.py:4144、:4167）。所以建立**信任边界**：
- **受信侧**（裁判/审计进程，独立 OS 用户或宿主机）：持有冻结问题包、完整留出集、账本写权限和签发密钥（例如 HMAC）。
- **不受信侧**（算法进程，放在容器或独立用户下）：只拿到当前实例输入和专属输出目录，接触不到裁判的 tmux socket、密钥和留出集。sapper 已经有 docker 基础设施，本机版用容器隔离最省事（待 Codex 确认）。
- 用算法身份实测三条验收：✅ 能提交原始解；❌ 不能修改冻结评估器；❌ 不能自行发布 verified 判定。

## 3. 修正三：Arena 不是即插即用，改为两个新接口
board、spawn、worker 都依赖比赛语义（lib/sapper.py:2230；docker/commander/worker.sh:340、:565），保留方法名也没用。M0 只定义：
- `Runner.submit(manifest) -> job_id`，`Runner.status(job_id)`，`Runner.cancel(job_id)`；后端先做 local，Colab 待 agy 确认；
- `Referee.judge(run_id) -> verdict`：读取原始解和冻结实例，独立重算；
- 研究 board 由账本加判定生成，不再沿用 flag board。
- 消融和多变体不用 brainstorm-pick，新增"变体组"派工：同组变体全部保留，分别派工。

## 4. 修正四：M0 收成一个可验收的本地闭环（采纳 Codex 的定义）
1. 一个可以穷举的微型实例，加上两份原始解：合法解能被重算；非法解即使自报更优，也不得入榜。
2. 同一 run_id 重复投递，只产生一份判定。
3. 在"判定已写、图未更新"时人为中断进程，重启后能补建图引用（Store 跨文件写入不是事务，lib/sapper.py:514、:519）。
4. Runner 重启后沿用原来的绝对截止时间。
5. 上面三条职责分离验收。
- 工作量（Codex 估）：3–6 人日。旧 docker watchdog 的 deadline bug 推迟到接回 commander 时再修，本机 Runner 不走那条路径。

## 5. 里程碑（更新）
- **M0** 本地闭环（如上）。用 Ding 附录 A（76 min）作为第一个"非穷举"的黄金用例，接在 M0 末尾。
- **M1** 复现 Ding 2024：问题包（解码器 + 式（2）–（14）独立校验器 + 27 个同分布实例，分 dev/holdout）；BGA 与消融变体复现趋势；至少 1 个基线；审计员自动指出论文里正文与表格数字不一致、预算不对等。
- **M2** 在研究条令下并行改进，完整走一遍"预登记 → 留出集 → 审计签署"。
- **M3** 第二个问题包（例如 Taillard PFSP），检验通用性。

## 6. 仍然开放的问题
- 算力后端：Colab 能否满足 `submit/status/cancel` 的语义和无人值守执行？结果回传、凭据和隔离怎么做？（等 agy）
- 开发位置和路径选择（需要用户拍板）：本仓库新目录 / fork / nvwabase；本机 Python 路径先行，还是直接改 commander。
