# R2 · 给 Codex 的深入问题（任务 HD-1125-r2-codex）

先读 `r2-claude.md`（v0.2，已采纳你 R1 的四点）。若对 v0.2 有不同意见，先在开头指出。
然后回答下面 5 个问题。**额度有限：每题给结论 + 最关键的理由或代码证据，整份控制在约 1 屏半。** 第 4 题可以直接给目录树和函数签名。

新事实（我刚实测）：本机是 Apple M5 Pro，18 核，64 GB 内存；`/usr/local/bin/docker` 已安装，但 daemon 没运行（Docker Desktop 未启动）；没有 colima/podman。

## Q1 威胁模型：要隔离的不只是算法进程，还有 agent 本身
v0.2 只把"算法进程"放进容器。但写算法的 agent（例如 YOLO 模式下的 Codex）本身就在宿主机上拥有完整 shell，它可以直接读留出集、改评估器、伪造账本。所以真正需要放进不受信侧的是**算法兵 agent 的整个工作区和 shell**。
- 这个判断对吗？
- sapper 现有的 commander 容器和 worker 机制（docker/commander/*）能否直接承载"agent 在容器内、裁判在宿主"？需要改哪几处？
- 在 macOS 上，"独立 OS 用户 + 文件权限"和"Docker 容器"哪个更现实？Docker Desktop 的文件共享和 socket 会不会把边界打穿？

## Q2 预算到底能强制什么
在 Ding 的 BGA 里，解码器（评估器）就嵌在算法内部，用来算适应度。算法完全可以自带一份评估器副本，绕过任何"计数版评估器"。所以 FE 只能靠自报，不能强制。
我的提议：Runner 在容器层强制 **CPU 时间 / 墙钟 / 内存**，作为主预算；FE 只作参考，通过 arena 提供的插桩库测量，并且在审计时抽查（例如对比"自报 FE"和"CPU 时间 / 单次评估耗时"是否吻合）。
- 同意吗？在算法研发圈里，等 FE 是主流的公平口径。这样做会不会让结果在学术上站不住？有没有更好的折中方案？

## Q3 留出集：固定冻结，还是按主张即时生成
Ding 的实例来自分布生成器（q~U[1,6] 等）。所以裁判可以持有**秘密种子**，在每次"A 优于 B"的主张时，现场生成一批新的留出实例；不存在一个固定的留出集被反复偷看、逐渐变成开发集。
- 这个设计有什么漏洞？例如生成器本身泄露分布，或者算法对分布过拟合。
- 对于只有固定基准集的问题（例如 Taillard），怎么办？

## Q4 问题包规范（M0 要实现的东西）
请给出一个具体的问题包目录树，以及以下接口的 Python 签名：生成器、校验器（可行性 + 重算目标）、黄金用例、manifest schema 的关键字段、Runner 和 Referee 的接口。以 Ding 的 FSP-BPM&LB&T 为例：解的表示用"完整时间表"（每个 OT/OP 的开始和结束时间、机器、批号），而不是染色体。这样校验器就不依赖任何算法的解码逻辑。

## Q5 在哪里开发
本仓库新目录 / fork 本仓库 / 基于 README 推荐的 nvwabase（你没有核实过它）。从代码耦合的角度，你推荐哪个？M0 需要依赖 sapper 的哪些模块？如果 M0 根本不需要 Store，是否应该做成一个独立的包，到 M2 再接 sapper？

## 回复
写到 `r2-codex.md`。仍然只读，不改仓库文件。完成后屏幕回一行 `DONE HD-1125-r2-codex`，并运行：
`python3 /Users/hihi/.claude/skills/tmux-agents/scripts/tmux_agents.py emit --directory /private/tmp/claude-501/-Users-hihi-Projects-Search-sapper-v2/16352664-8228-4ab3-b70d-44f4fd983726/scratchpad/hd/run-p22 --pane %22 --event task.done --message "DONE HD-1125-r2-codex"`
