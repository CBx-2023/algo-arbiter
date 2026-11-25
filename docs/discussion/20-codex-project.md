# 从 sapper-v2 到算法研发 harness：哪些机制可以复用

审阅版本为 `7b75e6f`。建议第一轮从项目级 fact–intent 图开始：它已经能表达“基于哪些结果、谁领取了哪项工作、产出了什么”。算法实验还需要独立运行器和可复算的验收记录。直接启动比赛容器会引入题目生命周期、平台凭据和计分逻辑。README 还指向另一个已抽取通用能力的项目 nvwabase，本次只核查本仓库，未验证外部项目的接口或兼容性（README.md:106、README.md:129、CHANGELOG.md:3）。

## 1. 角色和进程

| 运行方式 | 谁决策，谁执行 | 源码依据 |
|---|---|---|
| 项目级图与单次派工 | 调用者可亲自领取 intent，也可用 dispatch 委派。reason、explore、verify 是单次调用的职责，auto 串起这些阶段。每次调用可启动独立 CLI 子进程，输入提示词，读取结构化结果，进程间依靠磁盘上的图交接。 | SKILL.md:119、lib/sapper.py:1427、lib/sapper.py:1488、lib/sapper.py:2869、lib/sapper.py:3727 |
| 批处理和早期 TUI 模式 | 默认容器入口驱动 bench，Python 支持逐题或并行调度。另有持续交互的 tmux 入口，由脚本维持 driver 和工作窗口。Python 的 command/fleet 也是独立入口。 | docker/entrypoint.sh:58、lib/sapper.py:2001、lib/sapper.py:2105、docker/entrypoint-tmux.sh:44、lib/sapper.py:2367、lib/sapper.py:2563 |
| Commander 模式 | 容器入口启动 commander TUI 和独立 watchdog。commander 根据 board 与书面状态分工。soldier 是常规执行者，scout 承担短时摸底，general 可再分派子任务。角色主要由任务书、模型选择和预算决定。worker 脚本新开 tmux 窗口；同题的多个 worker 可有独立工作目录并通过符号链接共用一张图。 | docker/commander/entrypoint.sh:104、docker/commander/entrypoint.sh:138、docker/commander/SKILL.md:33、docker/commander/SKILL.md:238、docker/commander/worker.sh:242、docker/commander/worker.sh:328、docker/commander/worker.sh:390 |

**替换模型和 CLI 是两件事。** Python 派工层从模型参数选模型，`SAPPER_BIN` 可换命令前缀；适配器须接收 stdin、翻译 Claude 风格参数，并输出带 `result` 的 JSON。Commander 容器的主进程直接启动 Claude，worker 对 Claude 和 Codex 分别构造 TUI 与非交互命令，并分别处理输入就绪。因此只改一个环境变量不能使整个容器换引擎（lib/sapper.py:1436、docker/commander/entrypoint.sh:26、docker/commander/entrypoint.sh:105、docker/commander/worker.sh:390、docker/commander/worker.sh:415）。

## 2. Create、Language、History 如何落地

- **Create。** Commander 让 worker 脚本创建工作目录、选择执行模式和模型、启动窗口、投递任务。创建前检查当前工作窗口数，默认上限为 8。研发版可以保留“任务说明、工作目录、执行器、资源上限”这组输入，改接实验运行器（docker/commander/worker.sh:46、docker/commander/worker.sh:255、docker/commander/worker.sh:303、docker/commander/worker.sh:378）。
- **Language。** 项目级 peers 配置维护获准通信的目标。send 校验目标，默认将带时间和发送者的消息追加到频道，再投递至 TUI；capture 读取窗口输出。日志写在投递之前，不能凭日志判断对方已接收。容器还有自己的窗口通信实现（skill/SKILL.md:48、lib/sapper.py:4040、lib/sapper.py:4141、lib/sapper.py:4171、lib/sapper.py:4188、docker/commander/entrypoint.sh:85）。
- **History。** 单项目 `.sapper/` 存项目元数据和每个 fact、intent、hint 的 JSON。intent 通过输入事实和输出事实串起依赖与来源。图锁串行化领取和结案，同目录临时文件替换保护单个节点写入。摘要可供浏览，doc 保存细节，recall 检索历史。Claude 的 SessionStart 与 UserPromptSubmit hook 在已有图的项目中补入上下文；commander 另用 STATE 记录跨任务的分配、搁置理由和队列（lib/sapper.py:119、lib/sapper.py:181、lib/sapper.py:479、lib/sapper.py:522、lib/sapper.py:790、lib/sapper.py:1058、lib/sapper-hook.py:112、lib/sapper-hook.py:139、docker/commander/SKILL.md:286）。
- **跨项目知识。** KB 是单独的条目目录，默认使用随仓库提供的 kb，也可用 `SAPPER_KB_ROOT` 指定根目录。支持关键词和标签检索、Markdown 导入；条目包含来源和详情。它与记录某次实验因果关系的图用途不同。KB 的自动编号、判重、写文件是分步操作，多写者并发入库可能覆盖同号条目（lib/kb.py:64、lib/kb.py:90、lib/kb.py:123、lib/kb.py:139、lib/kb.py:177）。
- **恢复与预算。** watchdog 监测窗口退出和输入卡住等状态，有限次重启 TUI，可从归档任务书重新投递；进程仍在但实验无进展，需要 commander 判断。入口还监护 watchdog 自身。Python auto 有调用超时、步数和探索次数上限，在外层步骤检查截止时间，进行中的调用可跨过该时刻。容器则用墙钟、窗口数和模型分层控制资源；board 读取磁盘上的截止时间显示余额。战报也记录了任务书重发的实际案例（docker/commander/watchdog.sh:333、docker/commander/watchdog.sh:608、docker/commander/watchdog.sh:643、docker/commander/entrypoint.sh:148、docker/commander/worker.sh:661、lib/sapper.py:3683、lib/sapper.py:3760、lib/sapper.py:3818、BATTLE-REPORT.md:53）。

## 3. 迁移时必须替换的比赛契约

| 现有契约 | 算法研发侧需要的行为 |
|---|---|
| ArenaClient 从环境或配置读取平台地址和凭据，接口围绕题目列表、启动、提示、提交、关闭。容器启动时预检平台（lib/arena.py:76、lib/arena.py:179、docker/commander/entrypoint.sh:32、docker/commander/entrypoint.sh:62）。 | 将“选题、启动实例、关题”映射到数据集或实例清单、创建实验作业、取消与回收；提供本地运行入口。 |
| flag 有独立账本与提交状态，bench 根据题目生成图并提交记录；board 汇总平台成绩与本地进度（lib/sapper.py:1757、lib/sapper.py:1938、lib/sapper.py:1971、docker/commander/worker.sh:536）。 | 用带运行编号的结果替代 flag。以调度算法为例，先由检查器确认解可行，再重算目标值，与相同实例和预算的基线比较。board 展示完成实例数、可行率、差距及耗时。 |
| 领域知识散布在 fact 类型、预装 KB、模板、会话 hook 和 commander 条令中。条令还规定何时更换人手、如何按比赛成绩排优先级（CHANGELOG.md:17、kb/entries/kb001.json:3、templates/explore.md:1、templates/verify.md:1、lib/sapper-hook.py:119、docker/commander/SKILL.md:146）。 | 重写默认词汇、提示、任务书和停止条件，采用假设、基线、实现、消融与复核等任务。清点安装时生成的 AGENTS.md 文本，以及 watchdog 的到期收尾逻辑，避免旧语义随安装或恢复再次出现（lib/sapper.py:4236、docker/commander/watchdog.sh:184）。 |

## 4. 可先接入的通用接口

| 部件 | 可直接复用的入口 | 在研发中的用途 |
|---|---|---|
| 图存储与工作领取 | Store；init、fact、intent、frontier、claim、release、done、validate（lib/sapper.py:119、lib/sapper.py:868、lib/sapper.py:938、lib/sapper.py:2821） | 多人协调实验工作，把结果与前置观察关联。 |
| 证据浏览与召回 | doc、recall、view；render_history_block（lib/sapper.py:1118、lib/sapper.py:2741、lib/sapper.py:2781、lib/sapper.py:3550） | 让新会话找到旧结论并下钻到证据。 |
| 方案选择与提示渲染 | dispatch brainstorm、brainstorm-pick 对应的处理函数；render_prompt、render_intent_prompt（lib/sapper.py:1186、lib/sapper.py:1208、lib/sapper.py:3082、lib/sapper.py:3171、templates/brainstorm.md:11） | 并列记录算法候选方案及取舍，选定后推进。 |
| 知识条目与检索 | KnowledgeBase.search、import_markdown、kb 子命令（lib/kb.py:139、lib/kb.py:177、lib/sapper.py:1857） | 独立维护方法笔记、数据说明和基线出处。 |
| 本机协作与进程调用 | 已配置 peer 的 send/capture；独立 CLI 的 run_claude 适配入口（lib/sapper.py:4141、lib/sapper.py:4188、lib/sapper.py:1427） | 人或 agent 发起协作，确定性实验程序单独返回正式结果。 |

## 5. 三个最大的技术缺口

1. **“任务已完成”与“实验结论成立”之间缺一道验收。** auto 中 explore 可先结案，随后可选 verify 若失败，现有逻辑追加 hint，先前产出的 fact 仍在图中。研发版应把候选结果和已验证结果设成不同状态，由独立检查器读取原始解和冻结实例重算指标。只有通过复核的运行才进入汇总表，否则一次错误结案就能影响后续比较（lib/sapper.py:479、lib/sapper.py:3841、templates/verify.md:24）。
2. **证据图无法单独支持复现。** 节点可附文字和键值数据，但图结构校验不会重建数据、代码或环境。若两位 worker 使用不同种子或基线版本，他们可能都正确记录了结果，数字却不可比。建议用不可变运行清单关联代码版本、数据摘要、依赖、参数、种子、硬件、时限与原始输出；fact 引用清单和结果摘要，KB 仅收录经过复核的通用经验（lib/sapper.py:249、lib/sapper.py:647、lib/sapper.py:868、lib/kb.py:112）。
3. **窗口恢复和作业恢复之间缺少可靠映射。** tmux 窗口重启可以重发任务，但远端求解器可能仍在运行。另有具体时钟问题：入口保存总截止时间，watchdog 每次启动却从当前时刻重算并覆盖同一文件。入口发现 watchdog 活着便继续等待，故截止前一次重启就可能延长任务。研发版应持久化绝对截止时间、运行 ID、资源预留和远端作业 ID；重启先核对作业状态，再决定重连、重试或取消，并按实际 CPU/GPU 使用结算（docker/commander/entrypoint.sh:148、docker/commander/entrypoint.sh:162、docker/commander/watchdog.sh:48、docker/commander/watchdog.sh:467、docker/commander/watchdog.sh:349）。

## 6. 已运行的验证

在仓库根目录，以 Python 3.9.6 运行以下命令。禁用字节码写入也适用于测试启动的 hook 子进程。

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -p 'test_*.py'
```

实测输出为 `Ran 48 tests in 1.751s`、`OK`，退出码 0。有本机回环 socket 未关闭的 ResourceWarning。采用 discovery 是因为文件中段已调用 unittest.main()，其后还有多个测试类，直接执行脚本会漏跑。覆盖包括图完整性、配置、deadline、模拟平台 HTTP 契约、窗口命令构造与真实 hook 子进程。真实模型、Docker/watchdog 跨进程恢复、远端算力和算法指标均未经本轮实测（tests/test_sapper.py:23、tests/test_sapper.py:293、tests/test_sapper.py:390、tests/test_sapper.py:428、tests/test_sapper.py:684、tests/test_sapper.py:745）。
