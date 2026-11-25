# WP8 · Runner 核心与开发用本地后端

分支 `wp8-runner`。以冻结的 M0 收件语义和 WP1 账本为基础，完成准入、启动前封存、外部计量、实时/关闭收件、进程终止及崩溃恢复。Runner 不判解、不签 verdict。已用 LocalProcessBackend 跑真实子进程；Docker cgroup 后端是 WP2 的交接边界。

## 运行与小批证据

从本 worktree 根目录运行：

```sh
PY=/Users/hihi/Projects/Search/sapper-lab/.venv/bin/python
"$PY" -B -m unittest discover -s lab/runner/tests -p 'test*.py' -v
```

Python 3.12、macOS ARM64；本 WP 直接依赖 psutil==7.2.2（requirements.txt），使用既有 jsonschema。整套 **26 个测试通过，退出 0**，约 45 秒。

| 范围 | 实际结果 |
|---|---|
| 准入 | 同键重放不增加子运行，换键复用三个 run；同键异预算、实例未按该规则注册、P.protocol_bytes 及最后一个种子的短 ID 冲突均被拒，父作业无部分发布。 |
| 协议 | 14/14 冻结向量的收据顺序、状态、重复指向、容差与问题列表一致。chain 的 5 张收据与 attempt-close 完整相等；重放相同事件结果相同。Runner 使用冻结附件的纯 intake/admit 逻辑，独立一致性探针在既有 conformance/ 下。 |
| 本地端到端 | 2 秒墙钟，求解器以 200 ms 间隔原子发布 3 个文件。前两份是相同的 g11-none 原始字节，第三份只多一个换行。得到 seq1 accepted、seq2 duplicate→1、seq3 accepted；接受字节可由完整摘要在 CAS 取回。到期停组、做快照、写 deadline close、终止并记录 timeout。 |
| 崩溃恢复 | 三处各 **10 次真实 SIGKILL**：启动已确认、捕获事件持久但收据尚未写、实时收据已持久。重启后只执行同一个 solver，manifest 和原 D 不变，按原序交付 3 张收据，无重复。每处均包含一次 D+40 ms 才恢复；再次 recover 不新增记录。测试曾抓住 seq2 抢在 seq1 前发布：现已在新收件前先补齐全部持久 live 前缀。 |
| 预算及所有权 | 外部 CPU 采样超过 1 CPU 秒，整组 SIGKILL，状态 killed_budget；Runner 死亡时 broker 也能停组。验证过同组写者子进程被冻住、过期不启动、失去可信进程身份不发信号、不能确认冻结则记 infra_failure 且不伪造关闭记录。 |
| 文件与下游 | 直接创建终名不予收取；快速 rename 可被识别；链接、目录替换、采集中修改不能发布为完整内容。另用 WP9 当前工作分支做一次临时 L0 联调：两个 accepted 分别重算 24 tick、manifest 摘要都正确，best 平局选 seq1；此项是交接烟雾检查。 |

## WP8 API

`Runner(l0_root, backend=None)` 要求私有的 0700 宿主目录。与 WP9 一样，内部打开 `Ledger(l0_root / "ledger")`。下面是最小调用序列，参数 spec 使用冻结的 runspec@4：

```python
from lab.runner import Runner

r = Runner(l0_root)
iid, rules_digest = r.register(instance, rules)
bundle_digest = r.bundle({"solve.py": solver_source_bytes})
# spec.instances=[iid], spec.rules=rules_digest, spec.artifact.bundle=bundle_digest
# spec.package 和 artifact.resources 内的每个摘要也须指向本账本中的原始字节
answer = r.submit(spec)     # {"errors": [...], "new": [...], "reused": [...]}
outcome = r.run(answer["new"][0], attempt=1)
# 新控制进程启动后：
recovered = Runner(l0_root).recover()
```

submit 在宿主文件锁内按 spec 的完整派生摘要准入，jobs 与 runs 原子发布。run 对同一 run_id 串行；同 attempt 重入采用相同 launch request，已提交结局则返回原记录。恢复扫描尚未清理完的 attempt，跳过仍被其他控制器持锁的运行。run 与 recover 当前为同步调用；多个运行可由外部进程并行驱动。

计划中先记录原始 UTC/monotonic 时钟对、开机身份和总截止。代码 bundle 为 CAS 中的一张路径→内容摘要映射；实际部署字节在执行前重读验证。manifest 在 backend.launch 之前写入 CAS 与 manifests 流；草案 schema 在 `lab/runner/schemas/manifest-v1.schema.json`，不属于 spec。包含 checker、package、instance、rules、artifact/资源、seed、params、protocol、预算、线程数、硬件及架构、后端名、封存时刻与绝对 D。新 attempt 不越过首个总截止或前一已封存 D。包含 load 阶段时从计划开始计墙钟，否则从准备完成计；总墙钟始终包含准备。单个 local 求解进程没有独立的 warmup 阶段，其初始化时间随 solve 计入。

## WP9 读取约定

表中 key 用斜杠连接，record 都是直接的 JSON 对象，不需要解包 envelope。用 `ledger.records(stream)` 按 run_id、attempt 过滤；用 `ledger.get(digest)` 读原始字节。

| 流 | 业务键 | 内容及消费方式 |
|---|---|---|
| jobs、runs | idempotency_key；run_id | 父规格摘要、子运行完整 derivation/实例/seed。通过 spec_digest 读回去除幂等键的 runspec。 |
| manifests | run_id/attempt | attempt 的不可变 manifest；其摘要为 frozen.digest(manifest)。manifest.instance/rules 指向 CAS，manifest.protocol 给出候选上限与 best/last 规则。 |
| capture-events | run_id/attempt/capture_id | Runner 的恢复输入，含 event。ID 是按观察先后分配的固定宽度标识，某 attempt 内文件名必须唯一。 |
| receipts | run_id/attempt/capture_id | 冻结的 candidate-receipt@3。只把 status=accepted 的完整字节交给裁判；raw_sha256 即 CAS 地址。 |
| attempt-close | run_id/attempt | 冻结的 attempt-close@1；只有可信 F 成立才签发。按 §7.2/§9 结合 receipts/verdicts 选取。 |
| run-outcomes | run_id/attempt | 控制端运行结局及后端 usage（含 CPU 秒、墙钟秒等），预算终止写明原因。不能确认 F 时仅有 infra_failure 结局，WP9 不应由本地时间拼一条 close 去评分。 |

attempt-plans、launch-intents、close-requests、freeze-confirmations、runner-finished 属于 Runner 内部恢复流。停止证明与文件通知的 drain 分开；确认时间优先采用同一开机时钟内、在请求之后的后端可信时间。晚于预登记容差的 close 正常留档，但不计分。恢复不可信的 PID/冻结状态时 fail closed；若资源回收自身不确定，则保留未完成标记待对账。

## WP2 接口交接

`lab.runner.backend.Backend` 的 attempt_dir 是持久句柄。launch 必须可对同一目录和同一请求重入而不二次执行；状态接口要能在另一进程构造的新适配器中工作。Runner 将已封存的 manifest 副本放在 attempt_dir/manifest.json 供宿主适配器配置容器，**不挂给 solver**。

| 方法 | 约定 |
|---|---|
| launch(attempt_dir, argv, env) → None | 直接 argv。受信侧已准备 input、work、output。local 用 LAB_INPUT、LAB_OUTPUT、LAB_WORK 映射，LAB_DEADLINE_MS 和 LAB_CPU_SECONDS 给独立 broker；Docker 适配器负责固定 /input、/work、/output 的容器映射和只读挂载。 |
| poll(attempt_dir) → int 或 None | 整组已退出时才返回退出码。 |
| pause(attempt_dir)、confirm_paused(attempt_dir) → bool（后者） | 请求停组后独立确认；已知进程树退出也可确认。 |
| snapshot(attempt_dir, mode) → list[str] | 可实时调用，给出已原子发布的相对路径，例如 candidates/01.json；停止后必须等发布观察队列排空。候选读取使用已同步到宿主的 output 目录。 |
| kill(attempt_dir)、usage(attempt_dir) → dict（后者） | 回收前验证身份；usage 至少含 cpu_seconds、wall_seconds。可提供可信 pause_requested_monotonic_ns、confirmed_monotonic_ns、budget_exhausted。 |

## 验证边界

LocalProcessBackend 只运行可信的、不主动脱离进程组的开发代码，不提供 UID、网络、内存、线程数等正式隔离。控制循环空闲时每 15 ms 检查一次；CAS 写入、OS 调度和事件处理耗时另计，无硬实时保证。Darwin 用原生文件通知、Linux 用 inotify 记录 rename；本轮仅实测 macOS ARM64。外部 CPU 采样有超量，未归集到的短命孤儿也会造成漏计，不能用于发布等 CPU 预算的正式主张。截止先停组封存，随后 kill；未恢复的本地 broker 到期也会停组并在宽限期后清理。缺少可信启动/冻结证明、主机重启时均不得补造有效评分。

本轮没有做大规模吞吐、掉电、跨机时钟、Docker 沙箱或正式权限验收。WP2 的 Docker 后端须独立通过 cgroup 用量、整树冻结、身份恢复、发布事件和收件时间映射验收后才能进入正式比较。
