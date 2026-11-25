# R10 · 请 Codex 对 schema v3.1.1 做冻结签字复验（任务 HD-1125-r10-codex）

用户要求：把按你 R9 意见修订的 v3.1.1 发给你做**签字复验**。你在 R9 给出的签字范围是三处，本轮按这三处复验；如果发现新的实质问题，照常报告。

## 材料
- 规范：`d2v3-schema.md`（v3.1.1）。开头的"v3.1.1 补丁"表是 R9 → v3.1.1 的对照，§16 是签字条件。
- 产物：`schema-v3/`（自成一体；R9 的协议素材已复制到 `vendor/r9/`）
  - `examples/protocol-vectors.json`：现在共 14 个向量；
  - `examples/runtime/chain/`：链路目录，现在带有候选原始字节、实例、规则、协议、关闭输入和 demo manifest；
  - `ding_m0_ref.py`：新增 `bind_verdicts`；`select` 改为返回 (结果, 绑定问题)。
- 解释器：`/Users/hihi/.local/share/uv/tools/google-colab-cli/bin/python -IB`

## 签字条件（R9 原话）
1. 33/33 保持。
2. 14 个正式协议向量独立跑到 14/14；容差冲突、时钟倒置、提前关闭都不能得到有效评分。
3. 把已签名判定挂错序号，必须在选胜前被拒（S.binding）；正常链路仍选 seq 3，last 规则仍选 seq 5。

## 请做
1. 按 v3.1.1 的规范文字（§7.2 绑定校验、§9.1 容差来源与时钟因果、§9.2 捕获 ID 冲突）更新你 R9 的 `probe.py` 和 `protocol.py`，**仍然不读参考实现**，然后逐条复验上面三个条件。
2. 核对 R9 的三处必须改和三条建议是否落实：已解决 / 部分解决 / 未解决 / 引入新问题。
3. 可选：针对本轮新增的绑定校验和关闭检查，做少量补充攻击（放在 `codex-scratch/r10/attacks/`）。
4. **结论**：v3.1.1 能否冻结为 M0 互操作基线。如果能，请在 `r10-codex.md` 开头写一行明确的签字结论（例如"签字：v3.1.1 冻结为 M0 互操作基线"），并列出冻结范围和不在范围内的事项。如果不能，给出最小修改集合。

## 输出
- 写到 `r10-codex.md`。探针和样例放 `codex-scratch/r10/`。不要修改 `schema-v3/` 和仓库其他文件。
- 完成后屏幕回一行 `DONE HD-1125-r10-codex`，并运行：
`python3 /Users/hihi/.claude/skills/tmux-agents/scripts/tmux_agents.py emit --directory /private/tmp/claude-501/-Users-hihi-Projects-Search-sapper-v2/16352664-8228-4ab3-b70d-44f4fd983726/scratchpad/hd/run10-p22 --pane %22 --event task.done --message "DONE HD-1125-r10-codex"`
