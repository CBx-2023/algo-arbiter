# 批 20 · Codex：M2-0a holdout 秘密种子的承诺与派生服务（M2 的前置工作）

M1-9d 已验收合入：真实 DeepSeek 计量卷没有被写过（用量流仍为 32 条，即 24 + 8 轮）；agy 和 Claude 的测试文件都未改动、全部通过。依据：GeneratorSpec v1 的 `packages/scheduling/generator/v1/holdout/holdout_spec.json`（agy 在 M1-1 中写的派生协议）、DESIGN-v1.0 §6.5、D3 §10。worktree / 分支：`sapper-lab-wt/m2-holdout` / `m2-holdout`。目录所有权：`lab/holdout/`、`docs/reports/M2-0a.md`。

1. **秘密盐**：在 L0 中生成（0600），绝不进 git、云盘或日志。预登记记录中只发布承诺值 `sha256(salt)`。
2. **派生闸门**：只有当一条预登记记录已获批准（批准记录，D3 §10；本阶段由 Claude 依 D-006 批准）之后，才按 `holdout_spec` 的公式派生 holdout 实例。实例只存在 L0 中，并在 Runner 中登记；**任何席位都不能列出或读取**它们（`input.list` 中不出现，dev.run 不接受）。
3. **重试**：同一个预登记重复派生，得到逐字节相同的同一批实例，绝不重新抽样。
4. **退役**：研究结束并经批准后，公开盐值；任何人都能用盐值复核承诺，并重新派生出同一批实例。
5. **测试（小批）**：用一个模拟的预登记派生 9 个实例。测试：
   - 承诺可以复核；派生是确定性的；
   - 没有批准时派生被拒；
   - 席位侧（经守护进程 socket）既列不出、也读不到 holdout；
   - 被 SIGKILL 后重启，不会派生出第二批；
   - 盐值不出现在任何日志或账本记录的明文中。
6. 在合入 main 后的目录上跑完整 CI，全绿再交付。
