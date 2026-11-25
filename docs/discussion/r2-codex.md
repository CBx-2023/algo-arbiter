# R2 · Codex 对 v0.2 的意见

v0.2 有一处接口歧义：manifest 同时由调用方提交、由 Runner 生成。建议调用方提交 RunSpec 和幂等键；Runner 在启动前封存 manifest，记录实际镜像、实例摘要和绝对截止时间。同键同规格返回原作业，同键异规格报冲突。

**1 · 隔离整个算法兵。** 是。作者 agent 的 shell 能读到的数据，事后隔离求解器也收不回来。现有镜像以 agent 用户启动，但所有 worker 同属一个容器和 tmux 会话，部分共享图；入口还预检比赛平台。建议改用精简的开发镜像，裁判和派工器放宿主，算法兵只见开发集和专属工作区、只通模型网关。最终评测由宿主另起无网容器，运行冻结代码、逐实例投递输入，作者 agent 看不到评测日志或输出目录。本机优先 Docker Desktop，daemon 启动后再验收；独立 macOS 用户可做文件隔离，仍需另配资源计量。Desktop 允许共享某目录不等于它已挂入容器；宿主家目录、裁判目录及 Docker/tmux socket 均不得暴露给算法兵。隔离验收要从 **agent 的 shell** 再做一次。（docker/Dockerfile.commander:46、docker/commander/entrypoint.sh:32、docker/commander/worker.sh:327、:394；[Docker Mac 权限说明](https://docs.docker.com/desktop/setup/install/mac-permission-requirements/)）

**2 · 分两种实验口径。** 对自带解码器的 BGA，主张可写为“相同硬件、核数、内存和时限下解更好”。固定线程与并发条件，超时/OOM 也入账。CPU 配额限制消耗速率；累计 CPU 秒须统计整个作业的进程组或 cgroup，由外部 Runner 达限终止，并记录采样超量。墙钟用独立计时器。并报插桩 FE；缓存、增量更新和批量评估会改变单次耗时，CPU/平均耗时只能筛查异常。若主张“用更少评估达到同等质量”，另设必须经受控黑盒 oracle 才能取得目标值的实验，按实际查询计费，预登记批量和重复查询规则。已知目标可自行重算时，只能报告所观察到的调用数。（[Docker 资源限制](https://docs.docker.com/engine/containers/resource_constraints/)）

**3 · 每个预登记主张用一批新实例，所有对手共用该批。** 先锁生成器版本、分层样本量、算法摘要、比较族与停止规则，再从事先承诺的秘密主种子按登记编号派生种子；保留所有主张，包括失败与撤回，封存实例字节及哈希，研究结束后公开复算。否则改名重试仍可挑中偶然显著的一批。知道生成分布可以合理设计专用算法，结论限于该分布；跨分布主张要另验。Taillard 等公开固定集应标作公开基准，登记开发时接触过的实例，全量报告分层结果。若要主张对未见实例泛化，另取独立来源的未公开集。

**4 · M0 问题包与接口。** 包内只放问题语义；manifest 与作业生命周期由 harness 统一定义。

```text
ding/  package.toml     # 版本、时间单位、目标与优化方向、入口
       schema/{instance,schedule}.json
       generate.py  check.py
       golden/{tiny-valid,tiny-invalid,appendix-A}/  # instance、schedule、expected
```

每条 OT/OP 记录工件、工序、类型、起止时刻、资源和批号；OT 另含起讫位置，显式标明虚拟作业与回缓冲的搬运。裁判从实例核对工序覆盖、先后关系、搬运、资源占用和批约束，再从真实作业完成时刻重算 makespan。非法表返回原因、目标为空。附录 A 的 76 min 校验给定表，不能据此认定全局最优。（10-claude-paper.md:27、:66）

```python
generate(seed: int, spec: GeneratorSpec) -> Instance
check(i: Instance, s: Schedule) -> CheckResult  # feasible, objective?, violations
golden_cases() -> Iterable[tuple[Instance, Schedule, CheckResult]]
Runner.submit(spec: RunSpec, key: str) -> JobId
Runner.status(job: JobId) -> JobStatus
Runner.cancel(job: JobId) -> JobStatus
Referee.judge(run: RunId) -> Verdict
```

Manifest 必填 schema 版本、run/job ID、问题包和校验器摘要、实例摘要、代码/镜像/依赖摘要、算法参数与种子、预算和计量口径、硬件/架构、线程数、绝对截止时间。输出摘要进结果账本，verdict 绑定 manifest 与输出摘要。

**5 · M0 选本仓库新目录下的独立 Python 包，核心零 sapper 依赖。** 只用假发布器演练“判定已写、图未更新”能证明事件可重放；若保留 v0.2 的真实图验收，M0 末加薄适配器，按 run_id 与回执摘要查重、补写 Store note，串行执行并测试重复重放。Store.add_fact 每次分配新 ID，自身没有这项幂等语义。M2 再接编排。这样可在同一版本核对接口，也不必提前 fork 或押注未经核实的 nvwabase。（lib/sapper.py:249、:267、:279；README.md:129）
