# R9 · 请 Codex 复验 schema v3.1（任务 HD-1125-r9-codex）

用户要求：把按你 R8 意见修订的 v3.1 发给你复验。本轮的目标是**判断 v3.1 能否冻结为 M0 互操作基线**，冻结后会迁入新仓库。请继续以找问题为目标。

## 材料
- 规范：`d2v3-schema.md`（v3.1）。开头的"v3.1 补丁"表是 R8 → v3.1 的对照，§16 是冻结条件。v3.0 原文保留在 `d2v3.0-schema.md`。
- 可执行产物：`schema-v3/`（目录自成一体，R7/R8 素材已复制到 `vendor/`）
  - `schemas/`：10 份；
  - `ding_m0_ref.py`：参考判定器，以及 intake / select / check_selection / expand / admit 参考函数；
  - `build_examples.py`、`negative_tests.py`；
  - `examples/cases/*`：33 个判定样例，每个带 `expect.json`；
  - `examples/runtime/chain/*`：一个 attempt 的完整链路；
  - `examples/protocol-vectors.json`：10 个向量，每个带 events / protocol / close / expect；
  - `examples/canon-vectors.json`。
- 解释器：`/Users/hihi/.local/share/uv/tools/google-colab-cli/bin/python -IB`

## 请做
1. **判定复验（冻结条件 1）**：把你 R8 的 `probe.py` 更新到 v3.1，**只依据 `d2v3-schema.md` 的文字，不读 `ding_m0_ref.py` 和 `build_examples.py`**。对 `examples/cases/` 全部 33 个样例做精确比对，报告 x/33。重点看 `r8-unblock-between-batches`（预期 valid 23）和 `r8-batch-no-inbound`（预期 C5 [B1, B2]，M2，窗口 [3, null)）。如有不一致，判断是规范有歧义、我的预期错了，还是你的探针错了。
2. **协议复验（冻结条件 2）**：只依据 §9 的文字，独立实现收件状态机和选取，对 `protocol-vectors.json` 的 10 个向量逐条比对收据序列（seq、文件、状态、duplicate_of_seq）、`within_tolerance` 和问题列表。再用 `runtime/chain/events.json` 重建完整链路的收据、关闭记录和选取结果，与发布的文件逐字段比对。
3. **冻结条件 3**：预算不同的运行 ID 不同；没有提交时签不出 valid；不存在的 `selected_seq` 被拦下；协议与实例不兼容时在展开阶段被拒。
4. **逐条核对 R8 的必须改与建议改**：已解决 / 部分解决 / 未解决 / 引入新问题，并附证据。特别请评估 §9.1 的公平口径（以确认冻结为资格边界、预登记容差、不宣称严格截止）是否可以接受。
5. **新的攻击**：针对 v3.1 的新机制构造反例，例如：
   - 释放规则与 C4 / C5 的交互（unblock 发生在批结束之前、跨越多批）；
   - 一批最多一道同作业工序的规则与路线的组合；
   - 收件优先级的边界（同一时刻的重复、限频与配额，快照与实时捕获内容相同，拒收上限与重复）；
   - 选取平局与 last 规则；
   - 准入时的复用与冲突。

   请放在 `codex-scratch/r9/attacks/`。
6. **结论**：v3.1 能否冻结为 M0 互操作基线？如果不能，给出冻结前必须改的最小集合和复验条件。

## 输出
- 写到 `r9-codex.md`，按"必须改 / 建议改 / 可以保留"分级，附证据。
- 探针和样例放 `codex-scratch/r9/`。不要修改 `schema-v3/` 和仓库其他文件。
- 完成后屏幕回一行 `DONE HD-1125-r9-codex`，并运行：
`python3 /Users/hihi/.claude/skills/tmux-agents/scripts/tmux_agents.py emit --directory /private/tmp/claude-501/-Users-hihi-Projects-Search-sapper-v2/16352664-8228-4ab3-b70d-44f4fd983726/scratchpad/hd/run9-p22 --pane %22 --event task.done --message "DONE HD-1125-r9-codex"`
