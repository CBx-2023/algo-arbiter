# 批 3 · Codex 名下的工作包

共用规则不变（`docs/tasks/README.md`）。main 已合入：WP3b、WP2 + WP2b（沙箱，含符号链接修复）、WP11 + WP11b（生成器）。WP8 正在由 Claude 复验，复验的发现会以 A5 追加到 `docs/tasks/answers.md`，到时请一并处理。先读 `answers.md` 的 **A2、A4**。

| WP | worktree / 分支 | 目录所有权 | 优先级 |
|---|---|---|---|
| WP8b Docker 后端接入 | `sapper-lab-wt/wp8b-docker` / `wp8b-docker`（从 `wp8-runner` 拉出，再合入 main） | `lab/runner/`、`docs/reports/WP8b.md` | **高** |
| R-WP9 独立复审裁判服务 | 只写 `docs/discussion/r12-codex-wp9.md`，以及对抗测试目录 `conformance/review-wp9/`（在 `wp8b-docker` 分支上提交即可） | — | 高（M0 签字的前置条件） |

两项互不依赖，可以分给两个 subagent 并行做。

## WP8b · Docker 后端
1. 实现 `DockerBackend`，满足你在 WP8 里定义的 `Backend` 协议，内部调用 main 上的 `lab.sandbox`（`launch / poll / pause / confirm_paused / snapshot / usage / kill`）。`SnapshotResult.rejected` 非空时，写进运行记录（attempt-close 之外的运行诊断流即可，不改冻结 schema）。
2. **实时捕获不跟随符号链接**：Docker 后端用 `SandboxHandle.read_candidate()`；`LocalProcessBackend` 实现同等的 `O_NOFOLLOW` 目录描述符加 `fstat(S_ISREG)` 读取。两种后端各加一个回归测试：把 `candidates` 换成指向宿主哨兵目录的符号链接，哨兵内容绝不能进入账本 CAS。
3. **端到端（小批）**：用 Docker 后端跑 `sandbox/toy_solver.py`，截止时间 3 秒，经 Runner 收件，再调用 WP9 `Referee` 判定、选取。账本里要有：manifest、收据、关闭记录、verdict、selection。另外在冻结点上复测一次：冻结后不再出现新收据。
4. 交付报告 `docs/reports/WP8b.md`。

## R-WP9 · 独立复审 Claude 的裁判服务
对象：`lab/referee/service.py`、`lab/notes/adapter.py` 以及它们的测试（main 上）。依据：`spec/d2v3-schema.md` §9–§10，`verdict@3` 和 `selection@2` 的 schema。**先独立读代码和规范，不要先读 WP9 报告的结论部分。**
- 重点：签名覆盖范围与密钥处理；只判 accepted 的收据，且收据与 manifest 绑定；资源上限与 canonical 摘要的取舍；verdict 与 note-outbox 的原子性和幂等性；选取前的收据↔verdict 绑定（S.binding）；notes 适配器崩溃后的自愈与单写者锁。
- 可以在 `conformance/review-wp9/` 写对抗测试（只用公开 API）。能构造出错误行为的，给出最小复现。
- 结论分三档：必须改 / 建议改 / 可以保留，写进 `docs/discussion/r12-codex-wp9.md`。
