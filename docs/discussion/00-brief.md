# 讨论简报：基于 sapper 开发面向「算法研发」场景的 agent-harness

发起人：用户（项目所有者）。协调人：Claude Code（Opus 5.5，tmux 窗格 %23）。
共享目录：`/Users/hihi/Projects/Search/sapper-v2/agents/harness-design/`（已被 .gitignore 忽略，不进 git）。

## 参与方与第一阶段分工

| 角色 | 窗格 | 第一阶段任务 | 产出文件 |
|---|---|---|---|
| Claude Code（Opus 5.5） | %23 | 精读论文 `2024_Ding et al_Modeling and scheduling a triply-constrained flow shop in biomanufacturing.pdf`，提炼"一个真实算法研发项目"的工作流 | `10-claude-paper.md` |
| Codex（GPT-6.2-Astra，原 Sol 窗格） | %22 | 读 sapper-v2 项目本身，讲清它的机制和可复用部件 | `20-codex-project.md` |
| Antigravity（Gemini 4 Neon） | %24 | 先对接 Google Colab 与 Google Drive（可用的算力/存储通道）；完成后再读项目和论文 | `30-agy-colab-drive.md`，之后 `31-agy-project-paper.md` |

## 第二阶段：讨论（协调人会另行发起）

主题：在 sapper 的编排机制之上，做一个面向算法研发（建模 → 设计算法 → 实现 → 实验 → 对比 → 迭代 → 写作）的 agent-harness。
以 Ding et al. 2024 这类"生物制造三重约束流水车间调度"研究作为样例场景，Colab/Drive 作为可能的算力与数据通道。
讨论采用分轮文件：`r1-<name>.md`、`r2-<name>.md` …，每人只写自己的文件，读别人的文件，避免同时改一个文件。

## 通用规则

- 第一阶段只读：不要修改项目源码、不要 git commit/push、不要改 README 等仓库文件。只写入本目录下属于你自己的文件。
- 不要向任何 tmux 窗格发送按键；与协调人的沟通方式是：写好产出文件 + 在你自己的屏幕上回一行 + 运行协调人给的 `emit` 命令上报 hook 事件。
- 结论要可核查：引用到文件路径/行号（项目）、页码/章节（论文）、实际命令及输出（Colab/Drive）。不确定的写"未核实"。
- 涉及外部服务（Google 账号、Colab、Drive）：不删除、不移动、不改共享权限任何已有文件；需要用户本人交互登录/授权时，停下来，在产出文件和屏幕里写清用户需要执行的确切命令或操作。
