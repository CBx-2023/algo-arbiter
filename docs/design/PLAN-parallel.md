# 开发并行计划（迁移后执行）

前提：schema v3.1.1 由 Codex 签字冻结为 M0 互操作基线。之后对接口的任何修改，都必须串行评审。

## 0. 能并行的前提
1. **接口先冻结**：instance / rules / schedule / verdict / receipt / selection / runspec / attempt-close 这几个 schema，以及求解器 I/O 契约，都已冻结。各工作包只依赖这些契约，不互相等代码。
2. **目录所有权**：每个工作包只写自己的目录，用独立的 git worktree 和分支；集成由 Claude 统一负责。
3. **独立性约束**（来自研究条令）：裁判（校验器）、独立见证 / 枚举器、算法实现，三者由不同的人或 agent 编写；同一个 agent 不能既写裁判又写算法。
4. **共享资源**：Codex 周额度有限（当前约 15%）；Docker daemon 未运行；本机 18 核。并行度按这些实际约束来定，不按理论上限。

## 1. 依赖图
```
B0 迁移 + 仓库骨架 + CI（串行，Claude）
 │
 ├─▶ WP1 账本 / L0 存储库 ─────────┐
 ├─▶ WP2 沙箱镜像 + 隔离验收 ──────┤
 │                                 ▼
 │                         WP8 Runner 核心（收件状态机、预算计量、manifest、截止、恢复）
 │                                 │
 ├─▶ WP3 数据集工具 + tiny-v1 ──────┤
 ├─▶ WP4 独立的 tiny 枚举器 ────────┤
 ├─▶ WP5 一致性套件（两个实现）─────┤
 │                                 ▼
 │                         WP9 裁判服务（判定、签名、绑定、选取、发布）
 │                                 │
 │                                 ▼
 │                         WP10 端到端 M0 验收 + Store 适配器 + lab CLI
 │
 ├─▶ WP6 sapper 缺陷修复（另一个仓库，完全独立）
 ├─▶ WP7 D3 agent 接入规范（只做设计）
 ├─▶ WP11 Ding 生成规格 v0 + 结构诊断（M1 前置）
 ├─▶ WP12 BGA 求解器包（M1 前置，按 I/O 契约，离线用参考判定器自测）
 ├─▶ WP13 CP-SAT 精确模型 + 下界实现（M1 前置）
 └─▶ WP14 ColabDevRunner（可选，开发后端）
```

## 2. 分批
### 批 0：迁移（串行，Claude，约半天）
- 新建仓库 `~/Projects/Search/sapper-lab`：`docs/design/`（设计文档和讨论记录）、`spec/`（冻结的 schema-v3.1.1，含 vendor 和参考实现）、`packages/`、`lab/`、`conformance/`、`ci/`。
- sapper 以锁定 commit 的方式引入（子模块或安装脚本，二选一）。
- CI 第一版：跑 `make_schemas`、`build_examples`、`negative_tests`，退出码必须为 0。
- 写好 `CONTRIBUTING`：目录所有权、接口冻结规则、独立性约束、worktree 流程。

### 批 1：互不依赖的工作包（并行）
| WP | 内容 | 建议负责 | 输入 | 交付与验收 | 并行安全性 |
|---|---|---|---|---|---|
| WP1 | 账本 / L0 存储库：只追加记录、内容寻址对象、原子写（fsync + rename）、按幂等键重放 | Codex | 冻结的 schema | 崩溃注入测试：在"判定已写、note 未写"处中断，重放后只发布一份 | 独占 `lab/ledger/` |
| WP2 | 求解器沙箱镜像：无网络、只读挂载、每次只放当前实例、cgroup 计量 CPU / 墙钟 / 内存、freezer | agy | 求解器 I/O 契约 | 从 agent shell 实测：写不了规则、写不了账本、读不到 L0、碰不到 Docker / tmux socket；freezer 延迟分布 | 独占 `sandbox/`；**需要先启动 Docker Desktop** |
| WP3 | 数据集工具：catalog、`releases.lock`、`lab dataset verify` 及 5 类负例；手写 tiny-v1 实例 | Codex（第二个会话）或 Claude | schema、参考判定器 | 干净目录下 verify 通过，5 类篡改都以非零退出 | 独占 `packages/scheduling/releases/`、`lab/dataset/` |
| WP4 | **独立**的 tiny 枚举器：在整数时间域上做状态搜索，给出已证最优值 | Codex（作者必须不是校验器作者） | instance / rules schema | 2×2 到 2×4 加一个 3×3：LB ≤ OPT ≤ 每个可行见证；与 WP3 的参考值互相对拍 | 独占 `conformance/enumerator/` |
| WP5 | 一致性套件：把 Codex 在 R8–R10 写的独立探针收进 `conformance/probe/`，CI 同时跑两个实现，逐条精确比对 | Claude 集成，Codex 维护探针 | 冻结的 golden | 33/33 + 14/14，两个实现输出一致 | 独占 `conformance/probe/` |
| WP6 | sapper 的 3 个缺陷：watchdog 截止时间被重算、verify 失败不撤回 fact、KB 并发写 | Codex 或 agy | sapper 源码 | 各一个回归测试 + 小补丁（提交到 sapper 仓库） | 另一个仓库，零冲突 |
| WP7 | D3 agent 接入规范：席位、`lab` 动词表、任务卡 schema、适配器 schema、容器隔离验收清单 | Claude 起草，Codex / agy 评审 | DESIGN v1.0 §2 | 一份像 d2v3 那样可验证的契约 | 只写 `docs/` |
| WP11 | Ding 生成规格 v0：G1–G13 参数化，结构诊断脚本，Table 6/8 诊断报告，Fig.8 矢量坐标提取 | agy（读过论文，提出过 G9–G13） | d2v3、论文 | 生成器 + 诊断报告，不拿结果表反推参数 | 独占 `packages/scheduling/generator/` |
| WP12 | BGA 求解器包：按 I/O 契约实现，用参考判定器离线自测 | **不能**由裁判作者来写；建议一个新的 Codex 会话 | 求解器 I/O 契约 | 在附录 A 和 tiny 上产出合法解；所有输出都过判定 | 独占 `solvers/bga/` |
| WP13 | CP-SAT 精确模型（第二种独立建模）+ 带可执行适用谓词的下界 | Codex 或 agy | schema | 与 WP4 的枚举器对拍；下界验收 LB ≤ OPT | 独占 `conformance/cpsat/`、`packages/scheduling/refs/` |
| WP14 | （可选）ColabDevRunner：固定 nbh、WAL、对账回收、CU 护栏 | agy | DESIGN v1.0 §8.2 | 三个恢复验收场景；花费上限另定 | 独占 `runners/colab/` |

### 批 2：依赖批 1 的核心（WP1、WP2 完成后）
| WP | 内容 | 依赖 | 建议负责 |
|---|---|---|---|
| WP8 | Runner 核心：父作业展开与准入、manifest 封存、子运行在沙箱中执行、收件状态机落到真实文件系统和 freezer、绝对截止时间持久化、重启恢复 | WP1、WP2 | Codex |
| WP9 | 裁判服务：用参考判定器加固成生产版（流式读取、资源限制）、HMAC 签名（密钥在 L0）、绑定校验、选取、幂等发布 | WP1、WP5 | Claude（裁判工程兵角色；不碰算法） |

### 批 3：集成与验收（串行收口）
- WP10：`lab` 命令行、Store 薄适配器（幂等补写回执 note）、端到端 M0 验收（设计文档 §10 的完成条件，加上本计划的崩溃 / 隔离 / 重放场景）。
- M0 签字：由**未参与实现的一方**做独立验收。

## 3. 关键路径与工期（粗估）
- **关键路径**：批 0（0.5 天）→ WP1 + WP2（1–1.5 天，并行）→ WP8（1.5–2 天）→ WP9 收尾 + WP10（1 天）→ 签字。合计约 **4–5 个工作日**。Codex 早先对 M0 的串行估计是 3–6 人日；并行之后墙钟时间主要由 WP8 决定。
- **不在关键路径上**：WP3–WP7、WP11–WP14 都可以与关键路径同时进行。其中 WP11–WP13 属于 M1 的前置工作，提前做可以把 M1 的启动时间往前拉。

## 4. 必须串行的事
- 任何 schema 或接口的修改：提案 → 两个实现对拍 → 签字。
- WP8 必须等账本格式（WP1）和沙箱的计量 / 冻结接口（WP2）定下来。
- M0 签字必须由未参与实现的一方完成。
- 合并到主干由集成负责人（Claude）串行执行，每次合并都跑 CI 的一致性套件。

## 5. 开始批 1 之前需要用户决定或操作
1. 启动 Docker Desktop（WP2 的前提）。
2. sapper 的引入方式：git 子模块（指向 GitHub 上的 sapper-v2）或按 commit 安装。
3. 要不要多开 Codex 会话（例如 WP3 和 WP12 各一个）；这取决于 Codex 的额度。
4. WP14（Colab 开发后端）是否启动，以及 CU 上限。
