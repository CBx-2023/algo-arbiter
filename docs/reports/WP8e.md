# WP8e · 真实 BGA 截止试验与试运行修复

四并发运行 WP11 的公开 n6 实例，**32/32** 个真实 BGA 子运行触及 10 秒截止，全部获得可信关闭，F−D 的 P50/P95/P99 为 **24/37/58 ms**。未丢掉超容差样本：本批确为 **0/32 超过 150 ms**。D-005 现行值可以保留；这组样本不是今后所有负载的上界。Runner/DockerBackend 的 #2–#6 已在独立分支修复。

## #2–#6 的复现、处理与验收

以 main `1261ffc` 为修改前基线，#2/#4/#6 用未改的代码及普通宿主用户复现，#3/#5 另跑真实子进程或容器。

| 问题 | 修改前观察 | 修改后行为与回归 |
|---|---|---|
| #2 目录不能清理 | uid 501 的宿主上，嵌套 bundle 目录被改成 0555；普通 rmtree 报 PermissionError。 | 宿主暂存目录为 0755，普通文件保持容器可读，外层 L0 保持私有；容器侧仍是只读 /solver bind mount。真实运行核对 mountinfo 后，未补 chmod，直接 shutil.rmtree(l0) 成功。 |
| #3 关闭失败缺少原因 | main 上以临时测试容差 0 ms 跑本地 deadline：F−D=20 ms，run-outcomes 为 infra_failure/timeout，但没有 detail。 | 超出关闭口径时仍为 infra_failure，detail 给出 code、close_kind、deadline_ms、requested_ms、confirmed_ms、f_minus_d_ms、tolerance_ms。独立测试强制推迟可信确认，将详情与实际关闭记录逐字段核对。冻结的 attempt-close@1 不变。 |
| #4 Python 隔离选项与 bundle 模块入口冲突 | 在同一受控工作目录，python3 -I -m bga.solve 返回 1 / ModuleNotFoundError；-B -m 可正常找到包。 | Docker bundle 的不兼容模块入口在 submit 阶段报 **P.docker_entry**，jobs/runs 不产生记录；直接调用后端也会检查。保留冻结示例，明确它不承诺每个后端都支持该入口。 |
| #5 Docker 冷准备占用求解时钟 | 3 秒 solve-only、10 秒总预算的同一短例，Docker 启动发生在 D 已经固定之后。 | Docker 先以镜像内可信的 python3 -I -S 启动准备门，拷贝代码但不导入或执行 bundle。输入准备完成、容器 READY 后，Runner 封存 manifest/D；broker 核对 manifest 与预准备内容并放行 solver argv，所用容器不换。 |
| #6 env 被静默丢弃 | main 的实际 SandboxSpec.env 缺少传入的 LAB_DEADLINE_MS 和 LAB_CPU_SECONDS。 | 采用封存值白名单；未知键或与封存值矛盾均显式失败。真实容器确认截止、CPU、线程数与 manifest 一致；宿主路径被翻译为容器路径，宿主单调时钟未传入容器。 |

## 预算与接入说明

- **阶段和上限。** total_wall_seconds 从原 attempt plan 开始，覆盖宿主准备、Docker 配置/创建、等待、放行和求解。容器 READY 后才封存求解截止；若 load 属计费阶段，仍扣除实际宿主输入装载时间。简化写法为 `D=min(初始总截止, 以前已封存的重试上限, seal时刻 + solver_wall − 已计费load)`。solver 自己的导入/初始化随实际执行计费。总预算紧时仍可能不足一个完整 solve 窗口，因此需要 10 秒求解时，应给 total 预留启动余量。§8 的 manifest 始终先于 solver 的第一条指令，§9 以同一已封存的绝对 D 和宿主确认的 F 评分，从未因恢复延长时限。
- **恢复。** 准备前先登记租约意图；相同 preflight 仅接管同一 CID。重启不重复装载已登记输入；未放行不能当作一次有效计算；已放行请求幂等。测试包括 READY 时杀死 Runner、恢复后才封存并只执行一次。Docker 的 solver wall 与 container_wall_seconds 分开，CPU 仍用外部 cgroup 的保守总量（含少量可信启动 CPU）。
- **入口。** /solver 是只读代码，/work 是该 attempt 的临时可写工作目录。普通包可使用 `["python3","-B","-m","bga.solve"]`；完全独立、不依赖同目录包导入的脚本可以用 `["python3","-I","/solver/SCRIPT.py"]`。不向 -I 的解释器注入搜索路径。Docker 拒绝将 -I/-P 与依赖 /work 搜索的 -m 组合；参数以 argv 直接执行。
- **环境。** LAB_INPUT/LAB_WORK/LAB_OUTPUT 映射为容器视角，LAB_DEADLINE_MS、LAB_CPU_SECONDS、OMP_NUM_THREADS、OPENBLAS_NUM_THREADS 来自封存的预算，PATH 使用容器的受控值。LAB_DEADLINE_MONOTONIC_NS 属宿主控制字段，不是 solver 配置；未知键的诊断只报键名。没有把任意宿主环境或凭据带入容器。
- **#7 的取舍。** 处理了 7a 中最直接的两点：包目录可以由普通宿主用户清理，复制到 /work 已移到可信预准备阶段；保留复制以兼容依赖工作目录相对资源的既有 solver。未增加 stderr 自动导出、跨批标签/清理工具，也未改变 Ledger 查询接口。这些分别牵涉日志披露、云/容器所有权和索引设计，与本次修复分开处理。

## 冷启动实测

相同本地已缓存镜像、公开 g11-none、一份极小的真实 Docker 求解器。宿主以 1 ms 周期观察 solver 启动时创建的标记，记录 **D − 宿主首次观察到 solver 动作**；这是对剩余可用时间的保守观测，与容器创建完毕或收到关闭回执不同。每侧各 3 次，全部正常退出。

| 3 s solve-only，10 s 总额 | 三次剩余可用墙钟（ms） | 中位数 |
|---|---|---:|
| 旧 main | 2672.9、2658.8、2658.8 | 2658.8 |
| 新 gate | 2905.4、2905.4、2886.5 | 2905.4 |

中位数增加 **246.6 ms**；封存、放行与 Python 启动仍然有开销。该值来自单容器短例，不能按比例外推 WP15 的 0.9–5.3 秒高并发冷启。逐次时间见 [cold-wall.json](../../lab/runner/benchmarks/wp8e/cold-wall.json)。

## #1 · 四并发真实 BGA 与 D-005

8 波 × 4 个不同算法种子，共用主机，每波共享一个临时 L0。问题为 WP11 `n6_m10_L5_s0`；使用 WP12 原始 BGASolver 与 faithful 解码器，pop=40、max_iter=100000，不设算法内部主动软停，以真实目标评估/优化持续至外部截止，没有用 sleep 或无关计算占用剩余时间。预登记 solver wall=10 s、total=30 s、单线程单核、CPU 上限 20 s、冻结容差 150 ms。单纯错开容器启动不能保证 D 错开；本测试在容器准备完毕后错开封存，实际 D 间距 **322–422 ms**，均高于 75 ms。每波四席均已收到 live accepted 后距最早 D 还有 **8.343–8.595 s**。

| 指标 | 实测 |
|---|---|
| 尝试 / 触及 D / 合格 / 可信关闭 | 32 / 32 / 32 / 32，无补跑 |
| F−D，nearest-rank P50 / P95 / P99 / 最大 | 24 / 37 / 58 / 58 ms |
| Q−D 与 F−Q 范围 | 0–3 ms；11–57 ms |
| CPU 实耗与工作量 | 每例 8.71–9.20 core-s / 10 s，中位利用率 89.6%；每例最后一次已记录进度为 43,114–50,149 次 FE、132–154 代 |
| 有效求解证据 | 每例接受 52–84 份候选，最后一份接受见证均由冻结裁判重算为 valid 且目标一致；算法没有自行提前返回 |

“CPU 满载”在此指求解器持续做真实计算；外部计量不是每例恰为 100%。计入系统调度和候选 I/O 后，本轮每例至少仍消耗 8.71 core-s。32 个样本的 P99 即本组最大值，不能据此降低 D-005；更短错峰与不同 Docker VM 配额仍需分别验收。[逐例数据与测试文件指纹](../../lab/runner/benchmarks/wp8e/bga-deadline.json)。采样时 gated 路径对应 `30fdefd` 的实际代码；之后兼容补丁 `e9c968c` 将 *直接、未预准备* 的启动分支从空 argv 占位改为非空标记，普通 gate 继续使用相同的租约 tag。

重放命令（在本 worktree 根目录；结果文件名须未存在）：

```sh
PY=/Users/hihi/Projects/Search/sapper-lab/.venv/bin/python
"$PY" -B -m lab.runner.bench_bga_deadline --out /tmp/wp8e-new-results.json
```

## 完整集成 CI 与 C6 独立核对

在单独的干净检出中，从 main `62b49ee` 建集成分支，实际合入 WP8e 可执行代码 `e9c968c`，生成合并提交 `f94522a`；固定子模块为 `7b75e6f`。未在项目负责人的 main 工作树执行合并或 push。使用项目 Python 3.12.14 运行：

```sh
PY=/Users/hihi/Projects/Search/sapper-lab/.venv/bin/python bash ci/check.sh
```

**退出码 0，`ci: OK (251 frozen files)`。** 独立探针 33/33、协议 14/14、完整链 5 张收据与关闭/选取一致；Runner **56/56**（含准备阶段 SIGKILL 后同容器恢复）、沙箱 **10/10**、WP9 独立复核 **17/17**。tiny 两版、两个精确求解器、生成器及 54 份静态重建、BGA、Colab 和 D3 自检均通过。CI 实际调用 `lab m0 accept`，Docker 路径 **C1–C7 全 PASS，无跳过**。第一次合并检出在旧版“直接 launch”进入 SandboxSpec 时因空占位 argv 报错；修复后先专项 3/3，再在新检出上完整从头重跑，没有将首次失败当作绿色交付。

按 A10 单独核对 C6 的**沙箱隔离部分**：在同一合并检出再次运行原 C6，额外于求解器放行时只读检查实际容器。容器用户 10001:10001，network=none，rootfs 只读、cap-drop=ALL、no-new-privileges；三个 bind 为 /input 只读、/solver 只读、/output 可写，均未暴露权威 ledger。原探针的 8 个具名拒绝结果均存在，规则摘要未变、ledger.verify 通过、L0 内无额外探针文件。本结论覆盖这次真实容器和受检路径，不替代 agy 对整个 M0 的独立验收。
