# R6 · 请 Codex 评审 schema 草案（任务 HD-1125-r6-codex）

用户要求：请 Codex 评审 `d2-size-schema-claude.md`（数据集大小预估和输入输出 schema 草案）。不限篇幅，**请以找问题为目标**，不必先肯定。

## 背景
- 设计依据：`DESIGN-v1.0.md`（尤其 §3 记录体系、§6 数据集、§7 裁判、§8.3 存储）。
- 大小是实测的：脚本在 `/private/tmp/claude-501/-Users-hihi-Projects-Search-sapper-v2/16352664-8228-4ab3-b70d-44f4fd983726/scratchpad/size/est.py`（模拟数据，不是真实生成器）。

## 请重点检验
1. **表达力实测（最重要）**：不要只读文档推理，请在 `codex-scratch/` 里**真的用 d2 的 schema 写出以下样例**，然后报告哪些表达不了、哪些有歧义：
   - (a) 附录 A：41 道工序，加配平虚拟件，在 `single-transfer` 和"入批 4 份 / 出批 3 份"两种规则下各写一份时间表。你在 R3 构造过见证区间，可以直接用；
   - (b) G11 的区分例：两个连续批，中间批含一个虚拟件，分别按 `virtual_unload = none / single_transfer` 写出时间表；
   - (c) 一个非法例：两个作业在零缓冲的离散机上时间重叠；看 verdict 的违反项能否精确定位到这两个对象。
2. **校验器能否只凭这份时间表检查式（2）–（14）**：事件里缺不缺必要的信息？例如搬运事件与工序的对应关系、批的进场 / 离场时刻、机械臂"空手"状态、M0 占用。`load` 用作业 ID 列表，能否表达逐管或部分载荷？
3. **归属划分**：批容量和配平方式放在实例里、计时语义放在规则里，站得住吗？`rules` 里的字段（`transport_qty_mode`、`virtual_balance`、`end_at_buffer`、`empty_travel`、`buffer_capacity`、`capacity_check`、`objective`）有没有遗漏、冗余，或者对同一语义给出了两种表达？
4. **通用部分与问题特定部分的边界**：runspec / verdict / 求解器 I/O 协议对 M3 的 Taillard PFSP 和 M2 的学习型方法（例如需要加载权重文件）是否够用？anytime 的 `progress.jsonl` 怎么与"外部计量预算"和"最后一个封存的可行解"配合，才不会被利用？
5. **大小预估是否合理**：模拟时间表按"每道工序一条搬运 + 约 25% 额外解阻塞转运"估算，这个比例有没有依据？体积上限"事件数 ≤ 4×工序数 + 批数，文件 ≤ 8 MB"合不合理（是否会误拒合法解，或放过恶意输出）？账本"只存最终解"会不会让后续审计缺材料？
6. **规范化与内容寻址**：键排序 + 紧凑分隔 + 拒绝重复键和 NaN 就够了吗？整数和字符串的表示、Unicode 规范化、数组顺序的语义（例如 `events` 是否需要按时间排序、`members` 是否无序）要不要写死？
7. 其他你认为 M0 冻结 schema 之前必须改的地方。

## 输出
- 写到 `r6-codex.md`。结论按"必须改 / 建议改 / 可以保留"分级；每条给出理由，以及实测样例或代码证据。
- 样例文件和脚本放在 `codex-scratch/schema-test/`。不修改仓库其他文件。
- 完成后屏幕回一行 `DONE HD-1125-r6-codex`，并运行：
`python3 /Users/hihi/.claude/skills/tmux-agents/scripts/tmux_agents.py emit --directory /private/tmp/claude-501/-Users-hihi-Projects-Search-sapper-v2/16352664-8228-4ab3-b70d-44f4fd983726/scratchpad/hd/run6-p22 --pane %22 --event task.done --message "DONE HD-1125-r6-codex"`
