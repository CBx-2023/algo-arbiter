# 批 11 · Codex：M1-9a D3 守护进程最小实现（第一段）

依据：`docs/design/d3-agent-integration.md`（v0.4）与 `docs/design/d3/`。其中 `make_d3.py` 的 `authorize`、`events_errors`、`card_cross_errors` 是**参考语义和测试基准**：服务端行为必须与它们一致，它们的正例、反例要在服务上逐个复现。worktree / 分支：`sapper-lab-wt/m1-daemon` / `m1-daemon`。目录所有权：`lab/daemon/`、`docs/reports/M1-9a.md`。

**本段范围**（不接 LLM，不跑求解器）：
1. **席位登记**：seat@2 记录写入账本流 `seats`，含世代号。每个席位附一条批准记录（流 `approvals`），记录主体、对象摘要、范围、有效期；本阶段由 Claude 依 D-006 批准。
2. **端点与凭据**：每个席位一个独立的 Unix socket（文件权限只开给该席位的属主）。短期不透明令牌在服务端只存摘要，绑定 seat_id + 世代号，有过期时间，可吊销；换代后旧令牌立即失效。审计只记凭据标识。
3. **任务卡与验收卡**：task-card@2 签发写入流 `cards`，含跨文件检查。
4. **事件链**：task-event@1 写入流 `task-events`。请求索引按（task, revision, attempt, actor, request_key）建立，记录参数摘要和原回执；请求索引、事件、outbox 三者用同一个 `append_batch` 写入。
5. **动词**：
   - 实现 `task.list/show/ack/start/block/unblock/done`、`input.list/path`、`deliverable.read`、`task.accept/reject`；
   - `dev.*`、`freeze`、`report.submit` 留给 M1-9b，先返回明确的"未实现"；
   - 所有调用都先过 `authorize`（角色 ∩ 席位 ∩ 卡，加上对象归属）。
6. 一个**测试客户端**（不是 LLM），经 socket 调用。

**验收（小批，全部是真实 socket 上的测试）**：
- D3 §11 的身份清单：准备两个同角色的测试席位，分别用换令牌、换端点、换 task_id、已退役世代的会话发请求，全部被拒；正确的组合能读到自己的卡。
- `make_d3.py` 的 10 个授权用例和 7 个事件反例，在服务上复现为同样的允许或拒绝。
- 一条完整流程：签发工作卡 → ack → start → （模拟交付回执）→ 签发验收卡 → 指定审计员 `deliverable.read` → accept。另一个审计员和交付者本人都无法验收。
- 守护进程被 SIGKILL 后重启：事件链从账本完整重放；同一请求重放返回原回执，不追加事件。
- 在合入 main 后的目录上跑完整 CI，全绿再交付。
