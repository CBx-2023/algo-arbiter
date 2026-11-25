# 任务 HD-1125-agy-colab（Antigravity / Gemini 4 Neon，窗格 %24）

先读 `00-brief.md`（同目录）。

## 目标
打通 Google Colab 与 Google Drive，作为后续"算法研发 agent-harness"的远程算力与数据/产物存储通道。完成后再读项目和论文。

## 第 1 步：对接 Colab 与 Drive
1. 盘点可用通道：你（Antigravity）自带的 Google 集成/MCP/扩展、本机 `gcloud`（`/Users/hihi/google-cloud-sdk/bin/gcloud`）、Drive API、Colab 相关 CLI 或 API 等。说明每条通道是否可用、认证状态。
2. Drive：做只读验证（例如列出根目录前若干项、读取配额信息）。
3. Colab：验证能否以程序方式创建/连接运行时并执行一段代码（例如 `import sys, platform; print(sys.version)`，若可获得 GPU 则打印 `nvidia-smi` 摘要）。
4. 如果验证需要写入 Drive，只在一个新建的专用文件夹 `sapper-harness-sandbox/` 里写，并在报告里列出写了什么。
5. 禁止：删除、移动、重命名、改共享权限任何已有文件；不要把本仓库代码或论文上传到任何地方。
6. 需要用户本人交互登录/OAuth 授权时：停下，不要猜测或绕过，把用户需要执行的确切命令/操作写进报告，并上报 `task.blocked`。

在 `30-agy-colab-drive.md` 写：可用通道、认证方式、实际执行的命令与输出摘要、能力边界（GPU 类型/会话时长/配额/能否无人值守执行/文件进出路径）、给 harness 的接入建议（agent 如何提交实验、取回结果）。

第 1 步完成后，在屏幕回一行 `DONE HD-1125-agy-colab | 30-agy-colab-drive.md`，并运行：
`python3 /Users/hihi/.claude/skills/tmux-agents/scripts/tmux_agents.py emit --directory /private/tmp/claude-501/-Users-hihi-Projects-Search-sapper-v2/16352664-8228-4ab3-b70d-44f4fd983726/scratchpad/hd/run-p24 --pane %24 --event progress --message "DONE HD-1125-agy-colab"`

## 第 2 步：读项目和论文
- 项目：`/Users/hihi/Projects/Search/sapper-v2`（README.md、SKILL.md、lib/、docker/commander/SKILL.md、templates/）。只读。
- 论文：`/Users/hihi/Projects/Search/sapper-v2/2024_Ding et al_Modeling and scheduling a triply-constrained flow shop in biomanufacturing.pdf`。
- 在 `31-agy-project-paper.md` 写：你对两者的理解要点，以及从"Colab/Drive 算力与数据通道"视角，这个 harness 需要什么（实验调度、数据集/产物管理、可复现性）。不要求重复 Codex 的项目分析或 Claude 的论文分析，侧重你的视角。

全部完成后，屏幕回一行 `DONE HD-1125-agy-read | 31-agy-project-paper.md`，并运行：
`python3 /Users/hihi/.claude/skills/tmux-agents/scripts/tmux_agents.py emit --directory /private/tmp/claude-501/-Users-hihi-Projects-Search-sapper-v2/16352664-8228-4ab3-b70d-44f4fd983726/scratchpad/hd/run-p24 --pane %24 --event task.done --message "DONE HD-1125-agy-read"`
