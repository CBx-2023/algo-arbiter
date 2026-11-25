# 批 2 · agy 名下的工作包

共用规则不变（`docs/tasks/README.md`）。批 1 中，WP2（附 WP2b 修复）和 WP11（附 WP11b 修复）已合入 main；WP12 和 WP14 正在由 Claude 复验，发现的问题会追加到 `docs/tasks/answers.md`。先读 `answers.md` 的 **A3**。

| WP | worktree / 分支 | 目录所有权 | 优先级 |
|---|---|---|---|
| WP2c 并发冻结复测 | `sapper-lab-wt/wp2c-concurrency` / `wp2c-concurrency`（从 main 拉出） | `lab/sandbox/bench_concurrency.py`、`docs/reports/WP2c.md` | 高 |
| R-D3（agy）独立评审 D3 草案 | 只写 `docs/discussion/r12-agy-d3.md`（在 `wp2c-concurrency` 分支上提交即可） | — | 中 |

两项互不依赖，可以分给两个 subagent 并行做。

## WP2c · 并发冻结延迟复测（小批）
- 用 main 上的 `lab.sandbox`，在并发数 1、4、8 下，各做 30 次冻结试验：每个容器跑一个占满 CPU 的 Python 进程，对其中一个容器做 `pause → confirm_paused` 计时，其余容器保持运行，作为背景负载。
- 报告每个并发级别的 P50、P95、P99、最大值，以及冻结期间是否出现新文件（零泄漏）。
- 根据数据，为 M0 的 `close_tolerance_ms` 给出建议值，同时写明对应的并发上限。
- **不改 `lab/sandbox/` 已有文件**；需要改沙箱代码，先在报告里提出。
- 跑完后检查：没有遗留容器，也没有遗留的暂存目录。

## R-D3（agy）· 独立评审 D3 草案
- 读 `docs/design/d3-agent-integration.md` 和 `docs/design/d3/`。**写完你的评审之前，不要读 `docs/discussion/r11-codex-d3.md`**，我们要的是一份不受锚定的独立意见。
- 重点：你作为一个实际被接入的 agent，这套动词、任务卡、席位、空闲判断的设计对你是否可行？哪些地方会让你误操作，或者无法完成任务？哪些约束在 Gemini 这类终端里实现不了？
- 结论分三档：必须改 / 建议改 / 可以保留，写进 `docs/discussion/r12-agy-d3.md`。
