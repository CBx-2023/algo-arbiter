# 批 13 · Codex：M1-9b D3 守护进程第二段（接 Runner）

M1-9a 和 M1-9a.1 已合入 main（Claude 的 7 项对抗探针全部通过，见 `conformance/claude-probes/daemon/`）。worktree / 分支：`sapper-lab-wt/m1-daemon-b` / `m1-daemon-b`（从 main 拉出）。目录所有权：`lab/daemon/`、`docs/reports/M1-9b.md`。

**范围**：
1. **`dev.run`（异步）**：只接受本席位登记工作区中的代码，打成 bundle；实例只能来自卡上 inputs 引用的、已批准的开发 catalog（例如 GeneratorSpec v1 的 `dev/` 或 tiny-v1.1）；用 Runner + **DockerBackend** 运行，预算取自卡（宿主硬预算：dev_runs、cpu_seconds、wall_seconds），立即返回 `dev_run_id`。并发请求争最后一个 dev_runs 名额时只能成功一个；同一请求重放不重复扣费。
2. **`dev.result` / `dev.logs`**：只能读本席位、本任务的开发运行。结果走裁判生产入口（`judge_capture` / `select_attempt`），返回判定、目标值、资源用量；日志有大小上限。
3. **`freeze`**：把本席位工作区的代码冻结为产物摘要，生成冻结回执，作为 `freeze_receipt` 交付物的证据。`task.done` 触发服务核对。
4. **`report.submit`**：生成报告回执（内容摘要），作为 `report` 交付物的证据。
5. 预算用尽时，服务写 `budget_exhausted` 事件并冻结席位（D3 §8）。

**验收（小批，真实 socket + 真实 Docker）**：
- 一个算法席位用测试客户端，对 tiny-v1.1 的 2 个实例发起 3 次 `dev.run`，用 BGA 论文忠实版作为工作区代码，`dev.result` 拿到裁判判定；第 4 次超出 dev_runs=3，被拒，并写入 budget_exhausted。
- 完整流程：卡 → ack → start → dev.run → dev.result → freeze → done → 签发验收卡 → 审计员 deliverable.read 读到冻结产物 → accept。
- 越权：别的席位读不到这次开发运行的结果；工作区以外的路径不能被冻结；不在卡上的实例不能被 dev.run。
- 守护进程在一次 dev.run 进行中被 SIGKILL，重启后：这次运行仍可恢复或明确失败，不会被重复扣费。
- 在合入 main 后的目录上跑完整 CI，全绿再交付。
