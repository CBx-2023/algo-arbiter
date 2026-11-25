# R4 · 给 agy（任务 HD-1125-r4-agy）

你已完成 `30`、`31`。现在正式加入讨论。**用户指示：把该讨论清楚的讨论清楚，不限篇幅。**

## 先读（按顺序）
`r1-claude.md` → `r1-codex.md` → `r2-claude.md` → `r2-codex.md` → `r3-claude.md` → `r3-codex.md` → `r4-claude.md` → `d1-dataset-claude.md`。

## 请回答
1. **数据集（重点）**：回答 `d1-dataset-claude.md` §8 中给 agy 的三个问题。另外：
   - 你读过论文 §5.1，G1–G8 的缺口判断有没有错？有没有遗漏？
   - 你在 31 §2.3 估计了约 4,050 次求解。请把 `d1` 的建设步骤（生成 → 校准 → dev → real/stress → tiny 精确求解）的计算量也估一下，说明哪些放本机、哪些放 Colab。
2. **回应 `r4-claude.md` §2 的三处分歧**：同意就说同意；不同意要给出理由和证据。
3. **Colab 开发后端的具体设计**：按 `r3-codex.md` §E 的语义表，给出包装器设计：
   - 在你本机装的 colab_cli 源码里核实：分配时能否由调用方**固定 UUID / notebook_hash**，做到"先查询、再分配"？（Codex 引用了 commands/session.py:168、commands/run.py:323、client.py:281、:309、:261、:266）
   - 孤儿回收、CU 护栏、心跳格式、分片续跑。
   - 如果需要实测 high-mem CPU 的 vCPU 数，允许开一次**最小规格**的会话，总消耗上限 **0.2 CU**；必须确认已经 stop，并报告前后余额。除此之外不要开机。
4. **账号统一后的存储方案**：你提到 Drive Desktop 已经统一到 Colab 用的账号，并且 `sapper-harness-sandbox/` 读写测试通过。请把 `30` 里的账号分裂结论标为已过时，并说明 L3 归档现在怎么做。注意：最终评测的原始数据和主张批种子属于受信一侧，能不能放进同步盘？

## 约束
不修改仓库源码；不删、不移、不重命名、不改共享权限任何已有的 Drive 文件；不上传仓库代码和论文。

## 回复
写到 `r4-agy.md`。完成后屏幕回一行 `DONE HD-1125-r4-agy`，并运行：
`python3 /Users/hihi/.claude/skills/tmux-agents/scripts/tmux_agents.py emit --directory /private/tmp/claude-501/-Users-hihi-Projects-Search-sapper-v2/16352664-8228-4ab3-b70d-44f4fd983726/scratchpad/hd/run-p24 --pane %24 --event task.done --message "DONE HD-1125-r4-agy"`
