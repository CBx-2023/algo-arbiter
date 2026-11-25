# WP7 · D3 agent 接入规范（Claude，草案 v0.1）

- `docs/design/d3-agent-integration.md`：席位模型、按角色授权的动词表、任务卡、适配器、任务状态机、人类关口、算法席位的隔离验收清单、M1 / M2 推进节奏、待评审问题。
- `docs/design/d3/`：草案 schema（task-card@1、agent-adapter@1、seat@1）、动词表 `verbs.json`、示例（codex / agy / claude-code 三个适配器、一个算法席位、一张任务卡）。`make_d3.py` 自检：全部示例通过；任务卡的动词是角色动词的子集；放在宿主侧的算法席位会被拒。
- **状态**：草案，未冻结。等批 1 的关键路径（WP1 / WP2）告一段落后，请 Codex 和 agy 评审。
