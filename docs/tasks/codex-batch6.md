# 批 6 · Codex

| 项 | 产出 | 优先级 |
|---|---|---|
| R-D3v2 复审 D3 v0.2 | `docs/discussion/r15-codex-d3v2.md`；如需改适配器示例，只在报告里写出建议，不改 `docs/design/d3/` | 中 |

**R-D3v2**：读 `docs/design/d3-agent-integration.md`（v0.2，§0 是逐条对照你的 R11 和 agy 的 R12）以及 `docs/design/d3/make_d3.py` 生成的 schema、示例、反例。
1. 你在 R11 提的 4 项必须改，逐项判断是否已解决。没解决的，写出最小改法。
2. **在本机核实 codex 适配器的协议模式**：`codex exec --json`（或你实测可用的等价方式）的 argv、轮次结束证据、指定模型参数、无人值守与隔离参数（例如 `CODEX_HOME`、审批模式）。写出版本号和命令输出摘要。`adapter-codex.json` 目前标着 "TO VERIFY"。
3. 结论分三档：必须改 / 建议改 / 可以保留。

M0 验收脚本（WP10b，Claude）完成后，会另派 **M0 独立验收**。
