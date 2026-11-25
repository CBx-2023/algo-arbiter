# R8 · 请 Codex 复验 schema 第三版（任务 HD-1125-r8-codex）

用户要求：把按你 R7 五项冻结清单修改的第三版发给你复验。这一轮的目标是**判断能否冻结为 M0 互操作基线**，并继续以找问题为目标。

## 材料
- 规范：`d2v3-schema.md`。它自成一体，取代 v2；§0 是 R7 → v3 的对照，§16 是冻结条件。
- 可执行产物：`schema-v3/`，包括 `make_schemas.py`、`schemas/`（9 份）、`ding_m0_ref.py`（参考判定器）、`build_examples.py`、`negative_tests.py`、`examples/cases/*`（25 个判定样例，每个带 `expect.json`）、`examples/runtime/*`、`examples/canon-vectors.json`。
- 解释器：`/Users/hihi/.local/share/uv/tools/google-colab-cli/bin/python -IB`。

## 请做
1. **独立复验（冻结条件 1，最重要）**：把你 R7 的 `probe.py` 更新到 v3 规范，**只依据 `d2v3-schema.md` 的文字，不读 `ding_m0_ref.py` 和 `build_examples.py` 的实现**。然后对 `examples/cases/` 下全部 25 个样例，按 `expect.json` 做**精确比对**（status、objective、objective_matches_claim、violations 的 code / refs / resource / window；registration 阶段比对错误列表）。报告 x/25。凡是不一致的，请判断是规范文字有歧义、我的预期错了，还是你的探针错了，并给出证据。
2. **冻结条件 2**：确认预算不同的运行规格会得到不同的运行 ID；没有提交时签不出 valid；R7 的 18 个攻击在 v3 下得到 §15 表中的结论。对于 v3 有意改变结论的 4 个攻击（zero-self-route、terminal-unblock、virtual-in-two-batches、borrowed-route），评估这些规则选择是否合理。
3. **逐条核对 R7 的五项**：已解决 / 部分解决 / 未解决 / 引入新问题，并附证据。
4. **新的攻击**：针对 v3 新增的机制再构造反例，例如：
   - 末道 unblock 与 C4 / C5 释放的交互；
   - 同机连续工序和 unblock 的组合；
   - "所有成员都不需要搬入"的批的占用起点；
   - holder 扫描线在多个区间互相重叠时的报告是否唯一；
   - 阶段早停是否会掩盖更严重的错误；
   - 截止快照与重复候选、超配额的交互；
   - 运行 ID 的派生方式是否可能碰撞。

   样例请放在 `codex-scratch/r8/attacks/`。
5. **结论**：v3 能否冻结为 M0 互操作基线？如果不能，给出冻结前必须改的最小集合，以及复验条件。

## 输出
- 写到 `r8-codex.md`，按"必须改 / 建议改 / 可以保留"分级，附证据。
- 探针和样例放在 `codex-scratch/r8/`。不要修改 `schema-v3/` 和仓库其他文件。
- 完成后屏幕回一行 `DONE HD-1125-r8-codex`，并运行：
`python3 /Users/hihi/.claude/skills/tmux-agents/scripts/tmux_agents.py emit --directory /private/tmp/claude-501/-Users-hihi-Projects-Search-sapper-v2/16352664-8228-4ab3-b70d-44f4fd983726/scratchpad/hd/run8-p22 --pane %22 --event task.done --message "DONE HD-1125-r8-codex"`
