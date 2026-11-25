# R1 · Codex 对四个问题的意见

**① §2 把 Arena 的可替换程度估高了。** Python board 直接按 flag 状态计数，容器 board 另读平台的正确数和总数，spawn 又把启动结果解释为容器地址。即使保留 API 方法名，这三个调用方仍须改。建议 M0 为研究任务定义两个接口：Runner 接收运行清单并返回作业状态，裁判读取原始解并发布判定；研究 board 从这两份记录生成。另外，brainstorm 可用于提案，但 brainstorm-pick 会放弃同组其他选项，消融实验需要保留多个变体并分别派工。（lib/sapper.py:2230、docker/commander/worker.sh:340、docker/commander/worker.sh:565、lib/sapper.py:3171）

**② 最小方案无需新节点类型，也无需把全部 fact 改成 candidate。** 现有 note 的 data 可容纳 run_id，但调用者能自行填写任何标量，包括 status。frontier 只检查依赖 ID 是否存在，recall 也会读取所有 fact。如果把未复核成绩写成 fact，过滤排行榜仍会让它影响下一轮推理。（lib/sapper.py:51、lib/sapper.py:69、lib/sapper.py:249、lib/sapper.py:842、lib/sapper.py:940、lib/sapper.py:1067）

建议候选原始解先存结果账本，失败也保留。裁判重算成功后，由受控写入者发布带 run_id 和校验回执摘要的 note；报告与 KB 入库时对账本核验。旧 fact 继续作工作记录，缺少回执的记录不能作成绩证据。单次运行由机器裁判判定可行性；“A 优于 B”另由审计员签署比较记录，引用一组 run_id、统计脚本和预登记版本。这样均值和表中差值也能溯源。现有 auto 会先结案再选择是否验证，实验发布不能沿用这个顺序。（lib/sapper.py:514、lib/sapper.py:3841、lib/sapper.py:3853）

**③ 现有 worker/peers 不能强制职责分离。** worker 的不同 cwd 仍共享证据图，启动命令允许跳过 CLI 权限检查；peers 检查的是收件窗口，send 在真正投递前就写日志。窗口名、sender 文本和频道记录均不足以证明是谁批准了结果。（docker/commander/worker.sh:327、docker/commander/worker.sh:394、lib/sapper.py:4144、lib/sapper.py:4167）

本机版至少用独立 OS 身份或隔离容器运行算法代码，只给当前实例输入和专属输出目录。受信进程掌握冻结包、完整留出集、结果账本及签发权限，算法进程不能接触裁判的 tmux socket 或凭据。CI 校验包摘要，运行时仍需隔离。验收应以算法身份实测三件事：能提交原始解、不能修改冻结评估器、不能自行发布 verified 判定。

**④ M0 建议收为一个可验收的本地闭环。** 用一个可穷举的小实例和两份原始解跑通：合法解可重算，非法解即使自报更优也不得入榜；对同一 run_id 重复投递只能生成一份判定。再在“判定已写、图尚未更新”时中断，重启后应能补建图引用。现有 Store 在锁内分两次写 fact 和 intent，单文件替换不能使跨文件发布在进程崩溃时成为一个事务。（lib/sapper.py:492、lib/sapper.py:514、lib/sapper.py:519、lib/sapper.py:790）

粗估一名熟悉仓库的工程师，以已有可用的本机隔离环境为前提：清单、微型问题包及裁判 1–2 人日，本地运行与账本 1–2 人日，权限、故障重放与验收 1–2 人日，共 **3–6 人日**。主要不确定性是运行中断后能否识别已有作业。M0 就应测试重启后沿用原绝对截止时间；旧 Docker watchdog 的修补可排到首次接回 commander 时，因为它从自身启动时刻重算并覆盖 deadline，本机 Runner 不经过这条路径。（docker/commander/entrypoint.sh:148、docker/commander/watchdog.sh:48、docker/commander/watchdog.sh:467）
