# 批 2 · Codex 名下的工作包

共用规则不变（`docs/tasks/README.md`）。批 1 的 WP1 / WP3 / WP4 / WP13 / WP6 已由 Claude 独立复验并合入 main（WP6 的补丁留在 sapper 克隆中）。请以 main 的最新版本为基础。

| WP | worktree / 分支 | 目录所有权 | 优先级 |
|---|---|---|---|
| WP8 Runner 核心 | `sapper-lab-wt/wp8-runner` / `wp8-runner` | `lab/runner/` | **关键路径，最高** |
| WP3b 最优参考快照 | `sapper-lab-wt/wp3b-refs` / `wp3b-refs` | `lab/dataset/`、`packages/scheduling/` | 中 |
| R-D3 评审 D3 草案 | 只写 `docs/discussion/r11-codex-d3.md`（在 `wp3b-refs` 分支上提交即可） | — | 低 |

## WP8 · Runner 核心（先做与沙箱无关的部分）
**依据**：`spec/d2v3-schema.md` §8（运行身份、runspec@4、展开、准入）、§9（收件状态机、关闭、选取）、§12（求解器 I/O）；账本 `lab.ledger`（WP1，见 `docs/reports/WP1.md`）。参考实现 `spec/schema-v3/ding_m0_ref.py` 中的 `expand` / `admit` / `intake` 可以读，因为它是规范附件，不是独立性要求的对象：Runner 是生产实现，一致性由 CI 和 Claude 对拍。

**范围**：
1. **准入与展开**：把父作业和子运行持久化到账本（流 `jobs`、`runs`），语义与 §8 一致：幂等键冲突、按 run_id 复用、短 ID 冲突、P.protocol_bytes。
2. **manifest 封存**：每个 attempt 在启动前封存 manifest，内容包括 run_id、attempt、实例 / 规则 / 包 / 产物摘要、params、seed、预算、协议、硬件与架构、线程数、**绝对截止时间**。规范里还没有正式的 manifest schema：请在 `lab/runner/schemas/manifest-v1.schema.json` 起草一份，标注为草案，**不进 `spec/`**。
3. **后端接口**：定义 `Backend` 协议，包括 launch / poll / pause / confirm_paused / snapshot / kill / usage。先实现 `LocalProcessBackend`：普通子进程加临时目录，不隔离，只用于开发。WP2 的 Docker 后端由 agy 交付，之后按同一接口接入。在报告里写清接口签名，供 agy 对齐。
4. **收件**：实时捕获（轮询 `/output/candidates/` 的间隔 ≤ 50 ms，只接受原子重命名完成的文件）→ 字节存入账本 CAS → 按 §9.3 签收；截止时请求关闭 → pause → 确认 → 快照 → 摄入 → 写 `attempt-close@1`。容差只取自 runspec。
5. **恢复**：截止时间持久化在账本中；Runner 被 kill 后重启，读取未关闭的 attempt：按 capture_id 幂等重放；已过截止时间的，按 §9.1 处理（能确认冻结就快照，否则记 infra_failure）。**重启绝不延长截止时间。**
6. **预算**：墙钟和 CPU 秒由后端计量；超出预算就 kill，并在运行记录里写明原因。

**验收（小批）**：
- **一致性**：Runner 的收件逻辑对 `spec/schema-v3/examples/protocol-vectors.json` 的 14 个向量，产出与预期**逐条相同**的收据序列、`within_tolerance` 和问题列表；对 `runtime/chain/events.json` 重建出与发布文件逐字段相同的收据和关闭记录。
- **端到端**：用 `LocalProcessBackend` 跑一个玩具求解器（每 200 ms 原子写一个候选，内容取 `spec/schema-v3/examples/cases/g11-none/schedule.json`，其中夹一个重复文件），截止时间设为 2 秒。账本里应得到正确的收据、关闭记录和 manifest。
- **崩溃**：在 attempt 进行中 SIGKILL Runner，重启之后不出现重复收据，截止时间不变；每个注入点跑 10 次。
- **交接给 WP9（Claude）**：Runner 只负责写收据、关闭记录和 manifest，不做判定。在报告里写清楚 WP9 从哪些流、按什么键读取。

## WP3b · 最优参考快照
- 依据 WP4（枚举器）和 WP13（CP-SAT）一致的结果，为 tiny-v1 的 6 个实例发布**新的** refs 快照和新的发布版本（例如 `tiny-v1.1`）。**不覆盖 tiny-v1 已锁定的快照。**
- 每个 optimal 条目包含：目标值、最优见证摘要、方法（enumeration + cp-sat）、两者一致的证据摘要，以及 `packages/scheduling/bounds` 的适用下界。
- `lab.dataset verify` 增加对 optimal 条目的校验：重跑两个精确求解器（tiny 规模很快）并核对一致；见证必须经参考判定器判为 valid；所有适用下界 ≤ OPT。
- 验收：新版本 verify 通过；把某个 optimal 值改大或改小 1 tick，verify 都必须失败。

## R-D3 · 评审 D3 草案（低优先级）
读 `docs/design/d3-agent-integration.md` 和 `docs/design/d3/`，评审重点：动词表的授权是否完整、代理鉴权方案、适配器的空闲判断能否标准化、任务状态机和账本的对应关系。结论分"必须改 / 建议改 / 可以保留"，写到 `docs/discussion/r11-codex-d3.md`。
