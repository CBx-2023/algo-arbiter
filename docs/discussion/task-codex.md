# 任务 HD-1125-codex-read（Codex Sol，窗格 %22）

先读 `00-brief.md`（同目录）。

## 目标
通读 sapper-v2 项目本身，为"基于 sapper 开发面向算法研发场景的 agent-harness"这一讨论提供事实基础。

## 范围
仓库根：`/Users/hihi/Projects/Search/sapper-v2`。重点：`README.md`、`SKILL.md`、`skill/`、`lib/`（sapper.py、arena.py、kb.py、sapper-hook.py）、`docker/`（尤其 `docker/commander/SKILL.md` 条令）、`templates/`、`kb/`、`tests/`、`CHANGELOG.md`、`BATTLE-REPORT.md`。论文 PDF 不需要你读。

## 请在 `20-codex-project.md` 中回答（引用文件:行号）
1. 架构总览：角色（commander/soldier/scout…）、进程模型、agent 如何被 spawn、模型/CLI 如何可替换。
2. 三大能力（Create / Language / History）分别落在哪些代码与文件上；通信、共享记忆（fact-graph / kb）、自愈/看门狗、预算与截止时间如何实现。
3. 与 CTF/渗透场景强耦合的部分（arena/BENCHMARK_BASE_URL、flag 提交、条令内容等）——换到算法研发场景必须替换什么。
4. 场景无关、可直接复用的部件清单，以及各自的接口/入口。
5. 你认为把它改造成"算法研发 harness"的 3 个最大技术风险或缺口。
6. 已有测试怎么跑、是否通过（可以运行 `tests/` 里的测试，只读运行，不改代码）。

## 约束
只读；不修改仓库文件；不 commit。注意你的周额度不多（约 19%），请高效阅读，不需要逐行复述代码。

## 完成后
1. 在你屏幕上回一行：`DONE HD-1125-codex-read | 20-codex-project.md`
2. 运行：`python3 /Users/hihi/.claude/skills/tmux-agents/scripts/tmux_agents.py emit --directory /private/tmp/claude-501/-Users-hihi-Projects-Search-sapper-v2/16352664-8228-4ab3-b70d-44f4fd983726/scratchpad/hd/run-p22 --pane %22 --event task.done --message "DONE HD-1125-codex-read"`
受阻时把 `task.done` 换成 `task.blocked`，message 写清原因。
