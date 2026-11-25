# `sapper-v2` 与 Ding et al. (2024) 研读笔记（Colab/Drive 算力与数据通道视角）

> 迁入 sapper-lab 时已脱敏：Google 账号、GCP 项目 ID、OAuth 客户端 ID 和云盘已有目录名已替换为占位符；原文只保留在本机 `sapper-v2/agents/harness-design/`。

> 执行者：Antigravity（Gemini 4 Neon，tmux 窗格 `%24`）  
> 任务 ID：`HD-1125-agy-read`（第 2 步）  
> 研读范围：`sapper-v2`（`README.md`、`SKILL.md`、`lib/`、`docker/commander/`、`templates/`、`docker/ENV.md`）与 `2024_Ding et al_Modeling and scheduling a triply-constrained flow shop in biomanufacturing.pdf`（全 18 页，pp. 333–350）  
> 侧重点：不重复项目总览或论文逐节复述，聚焦**从“外部算力与数据/产物通道”视角审视 `sapper-v2` 的适配缺口、该类算法研发的计算特征，以及新 harness 的实验调度、数据/产物管理与可复现性设计**。

---

## 1. 对 `sapper-v2` 的理解要点（外部环境与编排契约视角）

### 1.1 最值得直接复用的机制
1. **轻量级、可并发的文件图记忆（Fact-Intent DAG）**：`lib/sapper.py:119-450` 用单节点 JSON + `fcntl.flock` + 原子替换实现多 agent 共享状态，三层信息密度（`title / description / doc`）配合 `sapper recall`（`lib/sapper.py:2781`）和项目级 Hook（`lib/sapper-hook.py:94-182`），天然适合长周期算法研发里“保留结论摘要、按需下钻实验细节”的需求。
2. **战略—执行—保活三层解耦**：`docker/commander/SPEC.md`、`SKILL.md`、`worker.sh`、`watchdog.sh` 将**决策层（Commander）**、**执行层（长驻 TUI worker + 有界 `-p` chore，同任务经 `.sapper` 软链共享图、独立 cwd 防 `--continue` 串台：`worker.sh:327-370`）**、**零策略守护层（Watchdog：复活、Key 池轮换、截止时间兜底：`watchdog.sh:1-27`）**清晰切开。
3. **跨子问题迁移与元认知模板**：离线知识库 `lib/kb.py`、同族战法广播（`docker/commander/SKILL.md:170-177, 344-350`）以及 `templates/brainstorm.md`、`templates/blindspot.md`、`templates/verify.md`，可直接映射为算法研发中的“算子/启发式经验库、多路线头脑风暴、建模盲区审计、独立验证”。

### 1.2 从 CTF 迁移到“带远程算力的算法研发”时的 4 处结构性缺口
| 维度 | `sapper-v2` 现状（带源码定位） | 算法研发 + Colab/Drive 场景的真实需求 |
|---|---|---|
| **外部平台接口** | `lib/arena.py:10-14` 只有 5 个无数据载荷 REST 接口（`list/start/hint/submit/close`），靶场容器由平台托管且硬限制 3 并发（`docker/commander/SPEC.md:40`） | 需要 **Compute & Artifact Bridge**：管理远端 Colab VM 生命周期（`new/exec/ssh/stop`）、**双向同步代码/数据集/实验产物**、跟踪 CU 余额与实时烧钱速率 |
| **Fact 数据模型** | `FACT_KINDS = ("host", "service", "cred", "vuln", "loot", "flag", "note")`（`lib/sapper.py:51`），`data` 限扁平标量字符串（L69-86） | 需要科研类型（`spec / dataset / algorithm / experiment / metric / ablation / insight / artifact`），并在 `data` 中挂接**不可变指纹**（`git_sha`、`dataset_sha256`、`artifact_uri`、`seeds`、`mean/std/p_value`） |
| **验证门禁（Verify）** | `cmd_flag`（L1757-1800）由裁判服务器一锤定音；`docker/ENV.md` 为省 token 默认关闭 `SAPPER_VERIFY` | 算法研发没有外部裁判：必须**默认强开独立验证**——可行性约束检查器 + 统计显著性检验 + 口径一致性审查，防止 agent 靠修 bug 漏掉约束或换算例“刷高分” |
| **预算与资源守门** | 只管墙钟 `budget_left`、LLM Key 池（`watchdog.sh:70-177`）与 `generals` 并发数（`worker.sh:672-686`） | 必须增加**第二账本（算力账本）**：监控 Colab CU 余额与 `/hr` 速率、检测网络抖动（`SSLEOFError`）导致的**孤儿 VM 泄漏**并在 watchdog 中强杀止损 |

---

## 2. 对 Ding et al. (2024) 论文的理解要点（工作负载与实验工程视角）

### 2.1 问题、模型与“黄金验证例”
- **研究对象**（pp. 333–338, §1, §3）：广州国家实验室粗蛋白纯化自动化工作站，建模为**三重约束流水车间调度（FSP-BPM&LB&T）**：批处理离心机 $M_m$（容量 $c$ + 动平衡可行性约束）、离散设备零本地缓冲 + 容量为 $n$ 的共享公共缓冲 $M_0$、单机械臂离散搬运。目标为最小化最大完工时间 $C_{\max}$（Eq. 1–14, pp. 338–339）。
- **黄金校验锚点**（Appendix A, Table A.1–A.2, pp. 348–349）：给出了完整可手算/可机检的真实单算例（$m=8$ 台设备 + $M_0$，对称搬运时间矩阵，$n=1, q_1=3, n_1=41$ 道工序，自动补虚拟平衡管 $J_2$，精确 $C_{\max}=76$ min）。对 harness 而言，这类带真值的最小案例应作为**模型与解码器的一级回归测试**。

### 2.2 算法结构与研发迭代脉络（pp. 338–343, §4）
- **核心算法 BGA**：搬运序列工序编码（§4.2）→ 柔性解码器（§4.3, Algorithm 1：动态后移与批等待冲突的后续搬运、遇离散机占满时自动插入回公共缓冲 $M_0$ 的虚拟搬运、自动补平衡管）→ 混合初始化（80% LRT + 20% 分支定界最优分批 OB，§4.4, Algorithm 2）→ 二元锦标赛 + 精英保留 + 多样性重置（极差/均值 $<1\%$ 时注入 10 个随机个体，§4.5）→ 邻域选亲（半径 5）+ 随迭代进度 $P=(a/A)^3$ 从 SPX/TPX/POX 过渡到高开销 MSX（§4.6.1）+ 4 种变异（§4.6.2）+ 3 位 5 排列局部搜索（§4.6.3）。
- **典型研发演进模式**：问题抽象 → 约束冲突消解（解码器）→ 组件级逐项消融（初始化 Table 3、选择/重置 Table 4、选亲/局部搜索 Table 5）→ 外部基线横评 + 统计检验（IMOEA/D、MCO-GA、IGA，Table 6–7）→ 物理/管理参数敏感性分析（离心机容量 $c \in \{6,12,24\}$、十字/圆形布局，Table 8 + Fig. 8 甘特图机制解释）。

### 2.3 从算力与数据视角看出的 4 个关键工程特征
1. **实验矩阵规模大、天然可横向分片**（pp. 343–347, §5）：
   - 27 个合成算例（$n \in \{6,10,15\} \times m \in \{3,6,10\} \times L \in \{1,2,5\}$，跳过率 0%/5%/10%）× **10 次独立重复**。
   - 仅论文最终呈现的 5 组实验（Table 3/4/5/6/8）约合 **15 个不同算法/参数配置 × 27 算例 × 10 种子 ≈ 4,050 次独立求解**（不含探索与调参轮次）。
2. **主线是 CPU/状态机密集型，而非天然 GPU 友好**（§5, p. 343）：
   - 原文在 Python 3.9 + Intel i9-13900HX（16 GB RAM）上运行。BGA 的解码器含大量条件分支与队列插入，MSX 与局部搜索属于细粒度离散操作——**直接丢进 PyTorch GPU 不会自动提速**。
   - 结合第 1 步实测：Colab Standard CPU/T4 仅 `2 vCPU`，但预装了 `gcc`/`g++`/`cmake`/`numba`/`cython`/`highspy`/`pulp`/`cvxpy`/`pyomo`。真正能把算力用出价值的方式是：① 对解码器/BGA 用 **Numba/Cython/C++ 加速**；② 按算例分片在多个 Colab CPU / `--high-mem` 实例并行扫网格；③ 将 **T4/L4/A100/H100 GPU** 精准留给论文 §6 提出的后续扩展（GNN + DRL 动态调度、大规模并行向量化评估）以及需要大内存的 MILP 精确下界求解。
3. **基准数据集未附带原始文件，存在严重“口径漂移”风险**（§5.1, p. 343）：
   - 论文只给出了生成分布（$q_i \sim U[1,6]$、离散加工 $U[0.1,7.0]$、搬运 $U[0.3,0.7]$），未公布 27 个算例的静态文件。若不同 worker 在各自实验里重新随机生成算例，所有横向对比立刻失效。
4. **论文中存在可观察的汇总口径瑕疵，凸显“产物自动出表”的必要性**：
   - Table 6（p. 344）底行均值列为 `246.61 / 221.00 / 206.39 / 197.47`，而正文 §5.3.4（p. 346）叙述的均值却是 `246.26 / 220.65 / 206.04 / 197.12`（均差 ~0.35）。自动科研 harness 必须禁止 agent 手抄数字进表格，所有 LaTeX/Markdown 表格与图表必须由脚本直接从已校验的原始实验产物生成。

---

## 3. 从「Colab / Drive 算力与数据通道」视角，这个 Harness 需要什么

结合第 1 步的实测通道能力（`colab` CLI 已通、`2499.97` CU、支持 `T4/L4/G4/A100/H100` 与 `CPU`、`colab ssh` 流式传输可用、本机存在 `SSLEOFError` 抖动、本地 Drive Desktop 已与 Colab 统一到 `<colab-account>` 并验证沙箱读写），面向算法研发的 harness 在算力与数据侧应具备以下三套硬机制：

### 3.1 实验调度：算力路由 + 批处理分片 + 双账本 Watchdog
1. **用 `ExperimentRunner` 替换 `lib/arena.py`**：
   - 抽象统一的作业原语：`submit(exp_spec, backend)`、`status(job_id)`、`fetch(job_id)`、`cancel(job_id)`、`usage()`。
   - **三级算力路由**（复用 `sapper` 的 Economy 分层思想）：
     - `local`：单元测试、Appendix A 黄金例验证、单算例/小种群 debug（零 CU 消耗、零网络抖动）。
     - `colab-cpu` / `colab-cpu-hm`（`--high-mem`）：27×10 消融/敏感性网格批处理、C++/Numba 加速元启发式、HiGHS/OR-Tools MILP 下界求解。
     - `colab-gpu`（`T4` 1.24 CU/hr 烟雾 → `L4`/`A100`/`H100` 正式训练）：GNN/DRL 策略训练、大规模向量化仿真。
2. **Session 复用 + Shard 级粒度，避免冷启动与 30s 超时陷阱**：
   - 禁止把 4,050 次运行拆成 4,050 次 `colab run`（每次冷启建机+TLS 抖动风险太高）；改为**按实验批次开长驻 session（`colab new -s <exp_id>`）**，一次推入代码和算例包，在 VM 内跑完整个算例分片循环，再一次拉回归档并 `colab stop`。
   - 所有 `colab` 调用经统一重试包装器（应对实测的 `SSLEOFError` 与 `WebSocketConnectionClosedException`，指数退避最多 5 次）；所有 `exec`/`run` 强制 `--timeout 0` 并要求实验脚本每 ≤30s 输出一行 JSONL 进度心跳；每个并行 worker 使用独立 `--config <run_dir>/colab-sessions.json` 防止本地会话锁冲突。
3. **Watchdog 增设“算力止损与孤儿 VM 清理”职责**：
   - 在 `watchdog.sh` 的固定巡检周期内增加：① 调 `colab sessions` 核对服务端活跃 assignment 与本地存活 worker；② 对超过单实验 CU/墙钟上限或所属 worker 已退出但远端仍活着的 VM，带重试执行 `colab stop` 直至确认归零（解决第 1 步实测中 `colab stop` 因 `SSLEOFError` 静默泄漏 VM 的问题）；③ 将 `cu_balance`、`cu_rate/hr`、`active_vms` 写入 `board` 心跳行，让 Commander 按算力预算排期（例如优先用 cheap CPU 扫清消融，再把 A100/H100 留给验证过的新架构）。

### 3.2 数据集与产物管理：三层存储 + 不可变基准冻结
1. **三层存储职责分离**（绕开 `colab drivemount` 交互限制与 `contents.py` 单文件 base64 限制，同时利用已统一的 `<colab-account>` 桌面 Drive 同步）：
   - **L1 控制面与元数据（本地仓库 + `.sapper/`）**：源码、实验规格 `exp_spec.yaml/json`、数据集清单 `dataset_manifest.json`、轻量指标汇总 `summary.json`、Fact-Intent 图。全部纯文本可 `git diff`。
   - **L2 远端计算沙箱（Colab VM `/content/work/<exp_id>/`）**：通过 `tar czf - | colab ssh -s <exp_id> -- 'tar xzf - -C /content/work/<exp_id>'` 一次性推入代码快照与冻结算例集；算完后把原始 `runs.jsonl`、最优调度解（供画甘特图和独立校验）、收敛曲线数据、日志打包流式拉回本地。
   - **L3 持久化大产物归档（同账号本地 Drive Desktop 或 GCS）**：
     - **零改动立即可用方案**：宿主机拉回并校验 SHA256 后，按 `<project>/<dataset_id>/<exp_id>/` 单向归档到 `GoogleDrive-<colab-account>/我的云端硬盘/` 下的专用目录（已实测 `sapper-harness-sandbox/` 读写通过），与 Colab 处于同一 Google 账号下，无需在 Colab VM 内交互挂载 Drive。
     - **大规模/跨机升级方案**：在 `<gcp-project-1>`（已启用 `storage.googleapis.com`）创建专用 GCS bucket；宿主机用 `gcloud storage cp` 管理，下发短期 Signed URL 给 Colab VM 直传大权重/海量日志（完全无交互，且与 Colab 同属 `<colab-account>`）。
2. **基准数据集一等公民化（Freeze-Before-Benchmark）**：
   - 在第一轮实验启动前，先由独立 intent 生成并冻结 27 个标准算例（以及 Appendix A 真实案例），写出 `dataset_manifest.json`（含生成器源码哈希、参数表、每个算例文件 SHA256 与整体 `dataset_sha256`），写入一条 `kind=dataset` 的不可变 Fact。
   - 后续任何 `experiment` intent 必须显式引用该 `dataset_sha256`；新加入的敏感性变体（如 $c=6, 24$ 或圆形布局）显式标记为派生的配置覆盖（`override`），严禁静默改动基准算例。

### 3.3 可复现性与科学验证：让每一条进入 Fact Graph 的指标都可回放、可证伪
1. **标准实验证据包（Reproducibility Manifest）**：每次从 Colab 拉回的实验归档必须包含：
   - `code_ref`：`git_sha` + 未提交 `git diff` 补丁 + 依赖快照（`pip freeze` / 编译器版本）；
   - `env_snapshot`：远端硬件信息（`cpu_count`、RAM、`nvidia-smi`、OS、Python 版本，防止跨硬件混比墙钟耗时）；
   - `spec`：`dataset_sha256`、算法名与全部超参（如 `pop=40, A=100, lrt_ratio=0.8, reset_thresh=0.01, radius=5`）、固定随机种子清单 `seeds=[0..9]`；
   - `raw_runs.jsonl`：逐 `(instance_id, seed)` 的 `makespan`、运行耗时、函数评估次数（FE）、收敛轨迹、以及**最优解的完整调度表**（各工序/搬运起止时间、批次划分）；
   - `summary.json`：按算例与全局自动聚合的 $\mu, \sigma, c_v$ 与基线配对检验 $p$-value。
2. **独立解校验门禁（Independent Feasibility Verifier）**：
   - 借鉴 `sapper` 的 `verify` 阶段但使其**确定性化、低成本化**：写一个与所有算法完全解耦的 `check_schedule.py`，逐条核验论文 Eq. (2)–(14)（工序先后、单机械臂无重叠、离散机零缓冲/公共缓冲转移合法、离心机批容量 $\le c$ 且满足奇偶或圆形平衡约束、重算 $C_{\max}$ 与上报值误差 $<10^{-6}$），并用 Appendix A（76 min）做自检。
   - 规定硬规则：**任何远端跑出的实验结果，只有全部 `(instance, seed)` 解通过 `check_schedule.py` 后，才能由 `sapper done` 写入 `kind=metric` 的已确认 Fact**；否则自动标记为无效并写 `hint` 告警。
3. **断点续跑与幂等分片**：
   - 每个 `(instance_id, seed)` 独立原子落盘 `shards/<inst>_s<seed>.json`。若 Colab VM 因超时、抢占或网络中断退出，重跑同一 `exp_id` 时先扫描已完成且哈希完整的分片，只续跑缺失分片，既保可复现又不浪费 CU。
4. **图表与论文数字的单源生成（Single Source of Truth）**：
   - 将所有 Table（3/4/5/6/7/8 类对照表）和 Figure（箱线图、收敛曲线、Gantt 图）生成脚本直接绑定到已验证的 `artifact_uri + sha256`，彻底消除手抄均值/表格与正文不一致的问题；写入阶段（Writing Agent）只能引用已登记的 Fact ID 与脚本产出表，不得自行估算或手填实验数据。
