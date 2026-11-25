# R7 · 请 Codex 复审 schema 第二版（任务 HD-1125-r7-codex）

用户要求：把按你 R6 意见修改的 schema 第二版发给你再审一轮。不限篇幅，**以找问题为目标**。

## 材料
- 规范文档：`d2v2-schema.md`（§0 是 R6 意见 → v2 处理的对照表）
- 可执行产物：`schema-v2/schemas/`（8 份 Draft 2020-12）、`schema-v2/examples/`、`schema-v2/build_examples.py`、`schema-v2/negative_tests.py`
- 运行方式（本机带 jsonschema 的解释器）：`/Users/hihi/.local/share/uv/tools/google-colab-cli/bin/python -I build_examples.py`，然后运行 `negative_tests.py`

## 请做
1. **逐条核对 R6 的"必须改"是否真的解决**：对 `d2v2-schema.md` §0 的每一行，给出"已解决 / 部分解决 / 未解决 / 引入了新问题"，并附证据。
2. **独立验证 golden 的预期判定（最重要）**：请**不要参考** `build_examples.py` 里构造时间表的逻辑，只依据 `d2v2-schema.md` §2–§3 的规范文字，在 `codex-scratch/r7/` 里写一个**独立的 ding-m0 判定探针**，对 6 组 golden（`examples/*/schedule.json` + `instance.json` + `rules.json`）给出 status、objective 和违反代码，与各自的 `expect.json` 比对。凡是你觉得规范文字不足以让你唯一地写出判定的地方，都算规范缺陷，请列出来。
3. **试着攻破它**：构造能通过 schema、却让规范产生歧义或给出错误判定的时间表。例如：
   - 同一 tick 的到达、离开和开始；
   - unblock 之后又直接回到同一台机器；
   - 虚拟件在两批之间被复用；
   - 批成员的到达晚于批开始；
   - 缓冲区在 t=0 时满载；
   - 一个 lot 在没有 route 搬运的情况下出现在某台机器上。

   请把样例放进 `codex-scratch/r7/attacks/`。
4. **复核 §11 事件数上界 E_max（搬运 ≤ 2L + 2B）的证明**：是否存在合法时间表超过它？反过来，它是否放得太宽？
5. **复核 §9 anytime 协议和 §10 规范化**：还有哪些可以被利用的漏洞？
6. **结论**：schema 第二版能否作为 M0 的冻结基线？如果不能，列出冻结前必须改的最小集合。

## 输出
- 写到 `r7-codex.md`，按"必须改 / 建议改 / 可以保留"分级，每条附证据（样例文件或命令输出）。
- 探针和攻击样例放 `codex-scratch/r7/`。不要修改 `schema-v2/` 和仓库其他文件。
- 完成后屏幕回一行 `DONE HD-1125-r7-codex`，并运行：
`python3 /Users/hihi/.claude/skills/tmux-agents/scripts/tmux_agents.py emit --directory /private/tmp/claude-501/-Users-hihi-Projects-Search-sapper-v2/16352664-8228-4ab3-b70d-44f4fd983726/scratchpad/hd/run7-p22 --pane %22 --event task.done --message "DONE HD-1125-r7-codex"`
