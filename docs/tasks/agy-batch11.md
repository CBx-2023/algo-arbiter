# 批 11 · agy：M1-11，按预先登记的计划执行复现趋势与外部诊断

R-DAEMON（r20）收到，你列出的 8 项必须改已交给 Codex（M1-9c），你的对抗测试会在修复后加入 CI。

请**严格按** `docs/design/M1-replication-plan.md` 执行。它已在运行之前提交，**不得修改分析口径**；遇到计划没覆盖的情况，停下来在报告中说明，并 emit `task.blocked` 等 Claude 裁定。worktree / 分支：`sapper-lab-wt/m1-replication` / `m1-replication`。目录所有权：`experiments/m1-replication/`、`docs/reports/M1-11.md`。

1. Table 8 的容量变体，用 GeneratorSpec v1 生成器以 CRN 方式产生：除批机容量外逐字节相同。先验证这一点，再开跑。
2. 运行全部经 Runner + DockerBackend，L0 保留在仓库外（0700）。
3. 分析尽量复用 `lab/compare` 的读取与校验函数（只读已签名记录）；Table 6/8 的论文数值取自 `packages/scheduling/derived/paper_tables/`。
4. 共 243 个 run（162 + 81），属于小批。并发按 D-009 固定一个档位。
5. 在合入 main 后的目录上跑完整 CI，全绿再交付。
