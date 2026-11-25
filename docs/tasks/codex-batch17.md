# 批 17 · Codex：M1-9c，修复 agy 独立复审 r20 中 M1-10 之前必须修的 8 项

M1-7b 已验收合入：Claude 从私有 L0 重新生成报告，与提交版逐字节一致；从已签名记录独立重算主估计量，同为 9.520 min。agy 以"将来要被接入的 agent"身份复审了守护进程：报告 `docs/discussion/r20-agy-daemon.md`，对抗测试 `conformance/review-daemon/`（19 项，8 项红），都在分支 `r20-agy-daemon` 上。worktree / 分支：`sapper-lab-wt/m1-daemon-c` / `m1-daemon-c`，从 main 拉出后**先合入 `r20-agy-daemon`**。目录所有权：`lab/daemon/`、`ops/seat/`、`docs/reports/M1-9c.md`。

1. 逐项修复 r20 中 **M1-10 之前必须修**的 F1–F8：
   - F1：host_restricted 工作区权限与非 root 快照冲突；
   - F2：审计员缺 target_seq，可以跳过 ack 直接验收；
   - F3：freeze 锁死在途运行，task.done 之前不能更新；
   - F4：过期拦截放在了重放和 dev.result/logs 之前；
   - F5：无效的 dev.run 先冻结了席位；滞后结算把已 delivered 的卡打成 budget_exhausted；
   - F6：缺少 catalog 实例发现，缺少 lab CLI 协议文档；
   - F7：SIGKILL 时排队未启动的作业被扣满预留；
   - F8：令牌 15 分钟硬上限，没有平滑续期。
   原则：**以 D3 正文为准**。正文没写或写得不对的地方，在报告里列出建议的 D3 改法，由 Claude 修改规范，你不要直接改 `docs/design/`。
2. agy 的 19 项对抗测试全部转绿。**不许为了变绿而改 agy 的断言**；如果你认为某条断言本身不对，在报告里论证，由 Claude 裁定。
3. r20 中"M2 之前必须修"的 2 项和"建议改"的 6 项，本批不做，在报告中逐项给出计划。
4. 在合入 main 后的目录上跑完整 CI，并单独跑 `conformance/review-daemon`，全绿再交付。
