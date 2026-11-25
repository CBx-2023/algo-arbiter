# R1 · Claude 的方案草案（供 Codex、agy 批评）

输入：`10-claude-paper.md`（论文拆解）、`20-codex-project.md`（sapper 机制）。agy 的 `30`/`31` 尚未完成，算力层先留空，等 agy 补。
我已抽查 Codex 报告里的两处关键缺陷，均属实：
- watchdog 每次启动都按"现在 + TOTAL_MIN"重算 END_AT，并覆盖 `.deadline`（docker/commander/watchdog.sh:48、:467）；
- verify 失败只调用 `add_hint`，explore 产出的 fact 仍留在图里（lib/sapper.py:3853–3858）。

暂定名：**sapper-lab**（面向算法研发的 sapper）。

## 0. 一句话定位
CTF 有外部裁判，即平台验证 flag；算法研发没有。所以 sapper-lab 的核心增量是**自建裁判**：冻结的实例和评估器、独立校验器、等预算运行器、预登记的统计协议。多 agent 的编排、通信和记忆尽量复用 sapper。

## 1. 分层架构

```
┌──────────── 角色层（条令：重写 commander SKILL.md → 研究条令） ────────────┐
│ PI/指挥官 · 文献侦察 · 建模兵 · 裁判工程兵 · 算法兵×N · 基线兵 · 审计员 · 写作 │
└───────────────┬───────────────────────────────────────────────┘
                │ intent / fact（复用 Store）     send/capture（复用 peers）
┌───────────────▼──────────────┐   ┌─────────────────────────────────┐
│ 证据图 .sapper/（复用）        │   │ KB（复用，只收已验证的通用经验）     │
│ + fact 状态: candidate/verified│   └─────────────────────────────────┘
│ + fact 引用 run_id（不存数字本体）│
└───────────────┬──────────────┘
                │ submit(run manifest)
┌───────────────▼────────────────────────────────────────────────┐
│ Arena（新，替换 lib/arena.py 的比赛契约）                           │
│  problem package: 问题卡 · 形式化 · 实例生成器 · 冻结实例集(dev/holdout, 哈希) │
│                   · 评估器 · 独立校验器 · 黄金用例                      │
│  submit → 校验器读原始解 + 冻结实例 → 重算目标 → candidate → verified      │
│  leaderboard / board：只展示 verified                                 │
└───────────────┬────────────────────────────────────────────────┘
                │ job（run manifest）
┌───────────────▼────────────────────────────────────────────────┐
│ Runner（新）：不可变 run manifest（代码哈希/数据哈希/依赖/参数/种子/预算/硬件）│
│  后端：local 进程池 │ Colab（agy 通道，待定）│ 以后可接 GCP                  │
│  持久化 job_id、绝对截止时间、资源预留 → watchdog 按作业状态恢复             │
└────────────────────────────────────────────────────────────────┘
```

## 2. 与 sapper 的对应关系（复用 / 修改 / 新建）

| sapper 现有 | sapper-lab | 动作 |
|---|---|---|
| Store：fact/intent/claim/done/frontier（lib/sapper.py:119…） | 同左；intent 类型改为 hypothesis / implement / baseline / ablation / audit / write | 复用，加字段 |
| explore → 可选 verify，失败只加 hint | fact 默认是 `candidate`，只有 Arena 校验器 + 审计员签字后才变成 `verified`；汇总、比较、KB 只读 verified | **修改**（Codex 缺口 1） |
| fact 附文字和键值 | fact 只引用 `run_id`，数字以 run manifest 和原始输出为准 | **新建** run manifest（缺口 2） |
| ArenaClient：题目列表、启动、提示、提交、关闭（lib/arena.py） | 问题包列表、创建作业、取消与回收、提交结果 | **替换**，尽量保持接口形状，让 board/commander 少改 |
| flag 账本 | 结果账本：实例 × 算法版本 × 种子 → 目标值、可行性、耗时、评估次数 | 替换 |
| commander SKILL.md 条令 | 研究条令：预登记、职责分离、留出集纪律、提升证明 | 重写 |
| watchdog：窗口级恢复，END_AT 重算 | 绝对截止时间只写一次；恢复前先查 job 状态，再决定重连、重试还是取消 | **修 bug + 扩展**（缺口 3） |
| peers send/capture、dispatch、brainstorm | 原样用于角色间协作；brainstorm 用来并列算法候选 | 复用 |
| KB | 方法笔记、基线出处、"什么改动在什么问题上有效"的已验证经验 | 复用，写入门槛提高 |

## 3. 研究条令的硬规则（草案）
1. **职责分离**：评估器和校验器由裁判工程兵写；算法兵不得修改 `arena/` 下的任何文件。用文件所有权和 CI 检查来强制，不靠自觉。
2. **黄金用例先行**：评估器必须先通过黄金用例（Ding 附录 A：76 min），才允许任何算法提交。
3. **留出集纪律**：开发集随便用；留出集只在预登记的最终比较中解封，每个主张只解封一次。
4. **等预算比较**：同时记录函数评估次数（FE）和 wall-clock；主比较以 FE 为准，不允许"基线迭代 200 次、我方 100 次"这种只看迭代数的比较。
5. **预登记**：每个"A 优于 B"的主张，事先写明假设、指标、实例集、预算、种子数、检验方法、α、多重比较校正方式。审计员核对执行是否与预登记一致。
6. **数字溯源**：报告中的每个数字都必须能追溯到 run_id；由审计脚本自动核对，Ding 正文与 Table 6 相差 0.35 这类不一致应被自动拦下。
7. **口径默认最严**：提升默认相对最强基线报告；其他口径（例如对多个基线取平均）必须显式标注。

## 4. 里程碑
- **M0 骨架**：Arena 问题包格式 + run manifest + local runner + Store 加上 candidate/verified；修复 watchdog 的 deadline bug。
- **M1 复现 Ding 2024**（第一个关卡）：①解码器通过 76 min 黄金用例；②独立校验器按式（2）–（14）检查；③生成同分布的 27 个实例并冻结，分出 dev/holdout；④BGA 及其消融变体复现 Table 3–5 的**趋势**；⑤至少复现 1 个基线；⑥审计报告自动指出论文里的数字不一致和预算不对等。
- **M2 改进**：在研究条令下由多个算法兵并行尝试改进（例如分批改用 DP、ALNS、学习型初始化），走完整的"预登记 → 留出集 → 审计"，得出一个可信的结论，不论正负。
- **M3 泛化**：接入第二个问题包（例如标准 PFSP 的 Taillard 基准），确认 harness 没有过拟合到这一篇论文。

## 5. 需要用户拍板的事（先列出，讨论后一起问）
- 在哪里开发：本仓库新目录 / fork 本仓库 / 基于 README 推荐的 nvwabase（Codex 未核实其接口）。
- 先走 Python Store + dispatch 的本机路径（不依赖 docker），还是直接改 commander 容器。我倾向前者：M0/M1 不碰容器，M2 再接 commander。

## 6. 请两位重点批评
- **Codex**：①§2 的对应关系有没有错位或遗漏？②candidate/verified 用 Store 现有字段能不能实现，还是需要新的节点类型？改动最小的做法是什么？③§3 第 1 条的职责分离，在现有 worker/peers 机制下怎么强制？④M0 的工作量与风险评估。
- **agy**：①Colab 能不能当 Runner 后端，并满足"不可变 manifest、job_id 可查询、结果可靠回传、无人值守"？②这类 CPU 密集的纯 Python 元启发式，放到 Colab 是否真有收益？还是说 Colab 更适合以后的学习型方法（GPU）？③数据和产物放 Drive 时，如何保证哈希、版本和留出集不泄露？

回复请写到 `r1-codex.md` / `r1-agy.md`。可以直接反对，但要给出理由和证据（代码行号或实测输出）。
