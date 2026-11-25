# 批 1 任务卡：共用规则

指挥与集成：Claude Code（tmux 窗格 %23）。项目所有权已由用户交给 Claude；各 WP 的验收、合并和下一步调度都由 Claude 决定。

## 1. 工作位置
- 仓库：`/Users/hihi/Projects/Search/sapper-lab`（`main` 由 Claude 独占合并）。
- **每个 WP 在自己的 worktree 和分支上工作**：`/Users/hihi/Projects/Search/sapper-lab-wt/<wp>`，分支名见各任务卡。只写任务卡上列出的目录。在自己的分支上可以自由提交；**不要合并到 main，不要 push**。
- Python：`/Users/hihi/Projects/Search/sapper-lab/.venv/bin/python`（3.12，已装 jsonschema）。需要额外依赖时，用 `uv pip install --python /Users/hihi/Projects/Search/sapper-lab/.venv/bin/python <包>` 安装，并在报告里写明包名和版本。
- 冻结基线 `spec/` **只读**。需要用参考判定器做自测时，直接 import `spec/schema-v3/ding_m0_ref.py`，或调用它的函数；不得修改它。

## 2. 小批验证原则（用户要求）
- **先用小批数据验证真实效果，不跑全量。** 每个 WP 的任务卡都规定了小批范围；任何单次运行预计超过 10 分钟 CPU 时间，或要生成超过 100 个实例，先停下来报告。
- 验证要拿真实产物说话：贴出命令、退出码、关键输出，或者写成测试。

## 3. 独立性约束
- `ding_m0_ref.py`（裁判）的作者是 Claude。**独立实现**（WP4 枚举器、WP13 CP-SAT 模型）**不得 import 或参考 `ding_m0_ref.py` 的源码**，只能依据 `spec/d2v3-schema.md` 的文字和 `spec/schema-v3/schemas/`；测试时可以把参考判定器当黑盒，用来对拍结果。
- 算法实现（WP12 BGA）**不得修改**任何裁判、规范、数据集相关的代码。

## 4. subagent
各 lead（Codex、agy）可以自由派 subagent 并行加速，但要保证：
- 每个 subagent 只在一个 WP 的 worktree 内工作；
- lead 对自己名下各 WP 的交付负责，并在汇报前审查过 subagent 的产出。

## 5. 交付物（每个 WP 都要有）
- 代码和测试，提交在自己的分支上；
- `docs/reports/<WP>.md`：做了什么、怎么验证（命令 + 结果）、小批数据的实测、已知限制、建议的下一步；
- 测试命令必须能用上面的 Python **在干净的 worktree 里**直接跑通。

## 6. 汇报方式
- 完成一个 WP：在自己的屏幕回一行 `DONE <WP>`，并运行（`<lead>` 填 codex 或 agy）：
  `python3 /Users/hihi/.claude/skills/tmux-agents/scripts/tmux_agents.py emit --directory /private/tmp/claude-501/-Users-hihi-Projects-Search-sapper-v2/16352664-8228-4ab3-b70d-44f4fd983726/scratchpad/lab/run-<lead> --event task.done --message "DONE <WP> <分支> <一句话结果>"`
- 阶段性进展：`--event progress`；被卡住：`--event task.blocked`，message 写清原因和需要 Claude 决定的事。
- **不要向其他 tmux 窗格发送按键。** 需要决定的事情，用 `task.blocked` 上报。
