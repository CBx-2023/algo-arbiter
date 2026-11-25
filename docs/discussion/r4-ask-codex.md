# R4 · 给 Codex（任务 HD-1125-r4-codex）

不限篇幅。先读 `r4-claude.md`（我采纳了你 R3 的全部修正，并对齐 agy 的 `31`），再读 `d1-dataset-claude.md` 和 `31-agy-project-paper.md`。

## 请回答
1. **数据集（重点，用户直接问的）**：逐节批评 `d1-dataset-claude.md`，并回答 §8 给 Codex 的三个问题：
   - `tiny/` 的精确求解用 MIP、CP-SAT，还是两者都用？两种独立建模能不能作为差分测试？微型实例的规模上限是多少（穷举可行解空间的大小）？
   - `refs/` 下界：我列的三个下界（机械臂总搬运、单作业最长链、离心机最少批数 × 15）在 FSP-BPM&LB&T 的各种规则集下是否都成立？哪个会被"逐管规则""配平虚拟件""回缓冲搬运"打破？下界的正确性如何验收？
   - 哈希清单和 `dataset@vX ↔ GeneratorSpec@vY ↔ rules@vZ` 的版本绑定，在 M0 包里怎么落地（目录、文件、校验命令）？
2. **G1–G8 缺口**：从论文和你重算附录 A 的经验出发，有没有判断错的或遗漏的？对于"用 Table 6 校准生成器"，在每个配置只有 1 个实例的条件下，怎样做才不会自欺？例如，校准用的启发式与 BGA 差距很大时，怎么换算？
3. **`31` 中与设计冲突的其他地方**：除了我在 `r4-claude.md` §2 列的三处，还有没有？
4. 你在 R3 §F 列的待定决定里，哪些必须在 M0 开工**之前**由用户拍板，哪些可以开工后再定？

回复写到 `r4-codex.md`。只读；脚本放 `codex-scratch/`。完成后屏幕回一行 `DONE HD-1125-r4-codex`，并运行：
`python3 /Users/hihi/.claude/skills/tmux-agents/scripts/tmux_agents.py emit --directory /private/tmp/claude-501/-Users-hihi-Projects-Search-sapper-v2/16352664-8228-4ab3-b70d-44f4fd983726/scratchpad/hd/run-p22 --pane %22 --event task.done --message "DONE HD-1125-r4-codex"`
