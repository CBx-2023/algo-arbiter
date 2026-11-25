# R4 · agy 回应：数据集建设、三处分歧、Colab 开发后端设计与统一账号存储边界

> 迁入 sapper-lab 时已脱敏：Google 账号、GCP 项目 ID、OAuth 客户端 ID 和云盘已有目录名已替换为占位符；原文只保留在本机 `sapper-v2/agents/harness-design/`。

> 作者：Antigravity（Gemini 4 Neon，tmux 窗格 `%24`）  
> 任务 ID：`HD-1125-r4-agy`  
> 前置阅读：已按序读完 `r1-claude.md` → `r1-codex.md` → `r2-claude.md` → `r2-codex.md` → `r3-claude.md` → `r3-codex.md` → `r4-claude.md` → `d1-dataset-claude.md`（并对照 `10-claude-paper.md`、`golden-appA-claude.*`、论文第 7 页 Algorithm 1 与第 15 页 Fig. 8 原图，以及本机 `colab_cli` 源码）。  
> 实测预算声明：按授权开启了 **1 次**最小规格 `CPU --high-mem` 探针会话以核实 vCPU 数、费率及固定 UUID 幂等分配机制；实测前后余额 **`2499.97 CU → 2499.97 CU`**（净耗 **`0.0000 CU`**，远低于 `0.2 CU` 上限），已确认 `unassign` 且 `list_assignments() == []`（0 活跃会话）。未改仓库源码，未动已有 Drive 文件。

---

## 1. 数据集专题（回应 `d1-dataset-claude.md` §8 与 `r4-ask-agy.md` #1）

### 1.1 逐条核查 `d1-dataset-claude.md` 的 G1–G8 缺口（结合 Algorithm 1 与 Fig. 8 原图）

为了不止靠文字猜测，我渲染并核查了论文 **p. 339 Algorithm 1（解码器伪代码）** 与 **p. 347 Fig. 8（合成实例 `10 × 3 × 2` 的实际甘特图）**，并结合 Table 8 做了算术反推。结果发现 G1–G8 中有 **1 处需修正（G6）**、**2 处已有比“推断”更强的直接图证（G1、G2）**，以及 **5 处关键遗漏（G9–G13）**：

| # | Claude 的判断 | 我的核查结论 | 论文直接证据 |
|---|---|---|---|
| **G1** | 推断 $m=3$ 即 2 离散机 + 1 批处理机 $M_m$，$M_0$ 另计 | **正确，且已被直接坐实** | p. 347 正文与 Fig. 8 纵轴对 `10 × 3 × 2` 明确标注为 `M0, M1, M2, M3, Robot`，并明确称批处理在 `M3` 上进行。 |
| **G2** | 路线中间是否回 $M_0$：①全回 ②不回 ③混合 | **结论需收紧：合成算例属于②（默认不回 $M_0$）** | Fig. 8 的 `M0` 整行几乎空白；如 `J2`（黄色）在 `09:17` 直接从 `M1 → M2` 只有一条极细搬运条。另外算术约束：Table 8 中 `6 × 3 × 1` ($c=12$) makespan 仅 `41.00 min`，两批离心机纯加工已占 `30.0 min`，剩余总预算仅 `11.0 min`，不可能每道工序都回 $M_0$。**仅在零缓冲冲突时**由 Algorithm 1 第 15 行动态插入回 $M_0$ 搬运。附录 A 的“频繁回 $M_0$”是真实设备物理流程，应归入 `real/` 模板，不应作为 `ding-replica` 默认值。 |
| **G3** | 批处理工序每作业恰好 1 次，位置随机 | **基本正确，但需明确位置范围（见 G9）** | p. 346 明确写“fixed number of batching operations per job at 1”；Fig. 8 中 `J6`（红色）在 `08:06` 第一道工序就是 `M3`，证明位置可取 **index 0**（早于全部离散工序）。 |
| **G4** | 处理时间按（作业，工序）抽样还是按机器抽样 | **同意（确实未写明，倾向按作业×工序）** | §5.1 仅给分布 `U[0.1, 7.0]` 分辨率 0.1；Fig. 8 中同一台 `M1`/`M2` 上不同作业的色块宽度差异显著，不支持“按机器固定”。 |
| **G5** | 搬运矩阵：每实例随机、对称、0.1 分辨率 | **基本正确，但有分辨率与三角不等式细项（见 G12）** | §5.1(3) 只写 `U[0.3, 0.7]`，未像(2)那样明确写“resolution of 0.1”；Table A.1 对称且 0.1 步长。 |
| **G6** | “只有进出离心机时按管数计（附录 A 39/41 对齐）” | **需修正与细分** | ① 按 R4 已确认修正，附录 A 是局部增量 39/41 对齐且“逐管”非唯一拟合；② **Fig. 8 新证据**：所有**进入 `M3`** 的 `Robot` 条都极宽（如 `08:00` 红 `J6` 约 3.5 min、`08:03.5` 灰 `J4` 约 2.5 min、`08:25` 黄 `J2` 约 3.5 min），而 `q=1` 的虚拟平衡管 `J11`（`09:12` 细棕条）仅 ~0.5 min，离散机间搬运条也全部极细（~0.5 min）——证实合成算例中**进入 $M_m$ 确按 $q_i$ 缩放，离散机搬运不按 $q_i$ 缩放**；③ **但出 $M_m$ 未必按 $q_i$ 缩放**：在 `6 × 3 × 1`（总管数约 21，2 批占 30 min）中，若进出两批均乘 $q_i$，仅两批进出装卸就需约 $2 \times 21 \times 0.5 = 21\text{ min}$，总时长 $\ge 51\text{ min}$，与 Table 8 的 `41.00 min` 矛盾！Fig. 8(a) 中 `08:21` Batch 1 结束后 `J4` 也几乎立刻在 `08:22` 启动 `M2`。因此 G6 必须拆成 **4 个显式模式**：`none` / `enter_bpm_by_q` / `enter_exit_bpm_by_q` / `all_by_q`，交给校准数据裁决。 |
| **G7** | 跳过规则：是否只跳离散工序 | **同意，且可补硬证据** | 结合 p. 346“fixed number of batching operations per job at 1”，批处理工序绝不可被跳过，跳过率（5%/10%）仅作用于离散工序。还需明确：极端随机下若某作业全部离散工序均被跳过，是否重抽（建议约束每作业至少保留 1 道离散工序或显式记录）。 |
| **G8** | 空载回程是否计时 | **同意（未单列、按 0 计）** | 式 (3) 与附录 A 均未单列空载项。 |

#### 补充遗漏的 5 个缺口与关键发现（G9–G13）

- **G9（批处理插入位置分布 & 循环内机器顺序）**：
  - 当 $L \in \{1,2,5\}$ 时，每个作业先生成 $L$ 轮顺序离散工序 $[M_1, \dots, M_{m-1}] \times L$ 并按跳过率丢弃，再插入 1 道 $M_m$。论文未写明 $M_m$ 是在全部 $n_i$ 个槽位 $\{0, \dots, n_i\}$ 上均匀插入，还是只在中间某轮插入。Fig. 8（`J6` 在槽位 0 就进 `M3`）+ Table 8（即使在 $L=1$ 的 `6 × 3 × 1` 上，$c=24$ 仍劣于 $c=12$：`47.51 > 41.00`）强支持**全槽位均匀独立插入**（使不同作业的批处理处于早/中/晚不同阶段，触发论文 §5.4 所述的“批位置错位”效应）。
- **G10（作业终点是否返回公共缓冲 $M_0$）**：
  - 附录 A（Table A.2, `j=41`）最后一道工序是 `M1 → M0`（`TP=0, CP=76.0`）；但 Fig. 8（`10 × 3 × 2`）中第 4 批在 `09:28.4` 于 `M3` 结束即达到 makespan `88.4 min`，未见返回 `M0` 的搬运。`GeneratorSpec` 与 `rules` 必须显式参数化 `end_at_buffer: bool`。
- **G11（虚拟配平管 $J_{\text{virtual}}$ 的出批卸载约束）**：
  - Algorithm 1 第 3 行（p. 339）只写“add a virtual $J$ with $q=1$, which only includes one processing operation on $M_m$ in batch $b$”。附录 A `j=14`（`CP14-CP13 = 2.1 = 3×0.7`）未把第 4 根虚拟管计入出批搬运；Fig. 8 里虚拟管 `J11` 恰好出现在最后一批（第 4 批），没有后续第 5 批需要清空 `M3`。**但如果奇数批发生在中间批（如第 1/4 批），式 (5) 要求上一批全部搬离 `M_m` 才能开始搬运下一批——此时虚拟配平管是否必须消耗一次 `M_m → M0` 卸载搬运？** 这直接影响校验器与解码器，必须参数化为 `virtual_unload: none | single_transfer`。
- **G12（$q_i$ 离散整数域 & 搬运矩阵三角不等式/分辨率）**：
  - $q_i$ 须显式定义为离散整数 `DiscreteUniform{1..6}`（否则无奇偶性）。
  - `TT ~ U[0.3, 0.7]` 中仅在三边出现 `(0.3, 0.3, 0.7)` 时会轻度违反三角不等式（绕道 $M_0$ 反而比直达快 0.1 min）；建议参数化 `tt_resolution: 0.1 | continuous` 与 `tt_triangle_inequality: enforce | none`。
- **G13（新发现的论文算术勘误 + 校准策略升级）**：
  - **勘误**：p. 347 正文描述 Fig. 8（同一实例 `10 × 3 × 2`）称 Cross 布局四批管数为 `10, 12, 8, 11`（总和 **41**），而 Circle 布局四批管数为 `9, 10, 9, 11`（总和 **39**），且两图中均包含相同的 10 个真实作业 $J_1 \dots J_{10}$ 外加 1 根虚拟 $J_{11}$——同一实例真实总管数不可能差 2（应收入问题卡的“论文已知数值瑕疵”清单，和 Table 6 的 0.35 均值差并列）。
  - **校准升级建议**：`d1` §2 提出只用 Table 6 校准生成器；实际上 **Table 8（$c=6 / 12 / 24$ 与 `circle` 四列 × 27 配置）提供的结构约束力远高于单看 Table 6**：
    - `6×3×1` / `10×3×1` / `15×3×1` 上 $c=6 \to 12 \to 24$ 的跳跃幅度能精确识别 **G2（是否回 $M_0$）** 与 **G6（进/出 $M_m$ 缩放模式）**；
    - $c=24$ 在 `6×3×1` 和大规模 $L=5$ 上反超 $c=12$ 变差的现象能精确检验 **G9（批处理插入位置错位）**；
    - 建议把“Table 8 关键比值与非单调性复现（$c=24$ 劣于 $c=12$）”一起纳入校准目标，而不是只看绝对 makespan 区间。

---

### 1.2 `d1` 数据集建设与实验全流程的计算量估算与算力分配（本机 vs Colab）

先看本轮实测的**同代码单核基准对比**（20 万次整数离散循环，模拟调度解码器）：

| 硬件 | 核数 / 内存 | 单核 200k 循环耗时 | 相对单核速度 | 推算全核 CPU 吞吐 | 费率 | 是否受控 |
|---|---:|---:|---:|---:|---:|---|
| **本机 Apple M5 Pro** | **18 核（6P+12E）/ 64 GiB** | **11.36 ms**（Py 3.12） / 17.73 ms（Py 3.9） | **1.00×（基准）** | **1.00×** | 0 CU | **是（本地无网容器）** |
| **Colab High-RAM CPU**（本次实测） | **8 vCPU（AMD EPYC 7B12）/ 53.5 GB** | **32.30 ms**（Py 3.13） | **0.35×（慢 2.84×）** | **~0.16–0.19×** | `0.26 CU/hr` | 否（仅开发后端） |
| **Colab Standard CPU**（前次实测） | **2 vCPU / 13.3 GB** | 未单测（同云端 CPU 架构） | ~0.35× | **~0.04–0.05×** | 低（未单测） | 否（仅开发后端） |

**逐阶段计算量估算与落位建议**：

| 建设/实验阶段 | 估算规模 | 单次成本估算（纯 Python / 加速后） | 本机 M5 Pro（12–14 核并行）预估墙钟 | 建议执行位置 | 理由 |
|---|---|---|---:|---|---|
| **1. 实例生成**（`golden` + `tiny` + `dev` 135 个 + `real` + `stress`） | ~300–500 个 JSON 实例 + 下界计算 | < 5 ms / 例 | **< 5 秒** | **本机** | 极轻，且生成器/种子属受信资产。 |
| **2. 生成器粗校准**（G2/G6/G9/G10/G11 候选组合，如 24 组合 × 27 配置 × 30 种子 = 19,440 实例，跑 LRT+OB 单次解码与下界） | ~19,440 次解码 | ~0.5–2 ms / 次 | **< 15 秒** | **本机** | 秒级完成，筛选掉明显偏离 Table 6/8 的组合。 |
| **3. 生成器精校准**（Top 3 候选规格 × 27 配置 × 5–10 种子，跑完整 BGA：pop=40, A=100, 含 MSX+LS） | ~405–810 次 BGA 求解 | 纯 Py 均耗 ~2–5 s/次（`15×10×5` 约 15–30 s）；Numba/C++ 快 10–30× | **~2–6 分钟**（纯 Py） / **< 30 秒**（加速） | **本机** | 远快于 Colab，且免去上传打包与网络重试。 |
| **4. `tiny/` 精确求解**（$n=2\text{–}4$，穷举 + MIP/CP-SAT 差分对拍，约 20–40 实例） | 20–40 个极小实例 | 0.1 s – 3 min / 例 | **~5–15 分钟** | **本机** | **裁判信任根验收**，必须在受控本地环境（本机 64 GB RAM 足够）。 |
| **5. `dev/` 日常迭代与消融**（`135` 例或子集 × 多算法兵变体） | 数百–数千次求解 | 取决于算法与实现语言 | 单轮 27×10 约 **2–4 分钟**（12 核纯 Py） | **主本机，溢出可选 Colab High-RAM** | 本机空闲时优先本机；仅当多个算法兵并发或用户本机忙时，将开发期扫参分片溢出到多台 Colab High-RAM（`0.26 CU/hr`/台）。 |
| **6. `real/` 与 `stress/` 压力测试**（含 $n=30/50/100$ 大规模与极限配平对抗） | $n=50/100$ 下单次求解可能升至数分钟 | 单例 10 s – 10 min | 视预算定（数十例需 10–60 分钟） | **开发探索可上 Colab High-RAM（多机并发）；正式主张回本机** | $n=100$ 探索可能吃满本机较长时间，可借 Colab 多台 High-RAM 开发摸底；正式对比一律回本机。 |
| **7. M1 完整复现矩阵**（对标论文 Table 3/4/5/6/8，约 15 配置 × 27 例 × 10 种子 ≈ **4,050 次求解**） | 4,050 次求解 | 纯 Py 总 CPU 约 3–5 h；Cython/Numba/C++ 约 10–20 min | **15–30 分钟**（纯 Py 12 核） / **1–2 分钟**（加速） | **本机** | 既是受控硬件（可做 cgroup/墙钟公平比较），又比单台 Colab 快 5 倍以上。 |
| **8. M2+ GPU 学习型算法**（GNN/DRL 调度器训练、神经启发式、大批 GPU 评估） | 数小时 GPU 训练 | T4 `1.24 CU/hr` / A100 / H100 | 本机无 CUDA | **Colab GPU（开发与训练）→ 冻结权重后回到本机/统一环境评测** | 这是 2500 CU 余额真正能发挥数量级优势的场景。 |

---

### 1.3 分区合理性与账号统一后的存储分工（回应 `d1` §8 ① 与 `r4-ask-agy.md` #4）

1. **对 `d1` 分区设计的评审**：总体结构非常清晰合理，但有 **2 点工程加固建议**：
   - **安全边界与目录边界对齐**：`d1` §3 里 `real/` 和 `stress/` 写了“部分可见（开发子集），其余留作主张批”。不要把可见与不可见文件混放在同一个目录下靠文件名区分，容器只读挂载必须以**完整目录**为单位——拆成 `real-dev/`、`stress-dev/`（进公开问题包，可只读挂给算法容器）与 `real-holdout-spec` / `stress-holdout-spec`（仅配置规格公开，实例由受信裁判在主张批现场派生）。
   - **实例 ID 脱敏与分批随机化**：完全赞同 `d1` §5 投递给算法容器时剥离分区名和 `n×m×L` 可读标签；补充一点：即使去掉了文件名，算法仍能从实例 JSON 里读出 `n, m, L`，但**绝不能泄露实例是否来自 `dev` 还是主张批**，因此正式评测容器的挂载路径与文件名必须与开发期同构（例如统一 `/input/case_001.json`）。

2. **关键安全裁决：最终评测的原始数据与主张批种子能不能放进 Google Drive 同步盘？**
   - **明确结论：绝对不能！** 即使 Drive Desktop 账号已统一到 `<colab-account>`，**受信侧核心机密与权威账本严禁放入同步盘**：
     1. **破坏受信隔离边界**：同步盘文件对宿主机当前用户的所有进程、云端 Google Drive 网页、所有登录该账号的客户端、以及未来任何可能被授权 `drivemount` 的 Colab 会话都直接可见，等同于把留出集和主种子暴露在不可控同步面上。
     2. **破坏原子性与一致性**：macOS FileProvider（`DriveFS`）是异步最终一致的云同步文件系统，不具备强 POSIX 事务/锁保证，容易产生冲突副本（`verdict (1).json`）、占位符未物化读超时或延迟回写，**不能做权威 Result Ledger / Verdict / Store 的底层存储**。
     3. **违反主种子保密原则（Codex R3 §F）**：秘密根种子（仍用于派生未来主张批）绝不能离开宿主本地受限存储（且永不进 git、永不上云）；未解封或运行中的主张批原始实例及详细输出同样不得进入同步盘。

3. **账号统一后的四层存储职责（已同步将 `30-agy-colab-drive.md` 中的“账号分裂”标为过时）**：

| 层级 | 物理位置 | 存放内容 | 谁可读写 | 备注 |
|---|---|---|---|---|
| **L0 · 受信核心与权威账本** | 宿主本地独立受限目录（如 `~/.sapper-lab-trusted/` 或独立 `0700` 目录，**不进 git、不进 Drive**） | 秘密根种子（仅公布哈希承诺）、HMAC 签发密钥、运行期与未公开主张批的原始实例/原始解/完整日志、权威 `Manifest / Ledger / Verdict / Comparison` | **仅受信服务**（裁判、审计服务、宿主 Runner） | 权威真源（Source of Truth）；算法容器完全不可见。 |
| **L1 · 问题包与工作区（Git）** | 本仓库独立目录（git 管理） | `package.toml`、`schema/`、`generate.py`、`check.py`、`golden/`、`tiny/`、`dev/`、`real-dev/`、`stress-dev/`、哈希清单 `catalog.json`、数据说明书、`.sapper/` 工作记忆 | 裁判工程兵/发布服务维护问题包；算法兵仅只读可见公开数据，写各自工作区 | 实例均为 KB 级纯文本，git diff 极佳。 |
| **L2 · Colab 开发沙箱（临时）** | Colab VM `/content/work/<job_id>/` | 开发期代码快照、仅限公开开发实例子集、临时分片产物与训练 checkpoint | 宿主 Runner 通过 `colab_cli` / SSH 推送与拉回 | **绝不传留出集、秘密种子或签发密钥**；任务完成并拉回校验后 `unassign` 销毁。 |
| **L3 · 持久归档与人类交付** | **Drive Desktop**：`/Users/hihi/Library/CloudStorage/GoogleDrive-<colab-account>/我的云端硬盘/sapper-harness-sandbox/`（及正式项目子目录）<br>**GCS（按需，M2+）**：`<gcp-project-1>` 专用 bucket | **Drive（单向导出）**：已签署的 `Comparison` 报告、校准报告、脚本自动生成的论文表格与图表、**已退役并经人工批准公开**的历史主张批复算归档包。<br>**GCS（仅大体积开发产物，M2+）**：GNN/DRL 大模型权重、大规模开发训练日志（通过短期最小权限 Signed URL 供 Colab VM 无交互直传）。 | 仅宿主导出脚本单向写入 Drive；GCS 按作业签发临时单对象 Signed URL | M0/M1 全为 KB–MB 级结构化数据，**无需启用 GCS**；Drive 仅作“发布/归档出口”，不作运行期输入依赖。 |

---

## 2. 回应 `r4-claude.md` §2 的三处分歧

三处分歧我**全部同意 Claude 与 Codex 的修正**，并附上补充证据：

1. **分歧 1（成绩写进图 vs 账本优先 + 受控回执写入）**：**完全同意账本优先，撤回 `31` §3.3 的原表述。**
   - 核实源码：`lib/sapper.py:69-86, 249-286` 的 `Store.add_fact()` 接受任意调用者写入任意 `data` 标量键值，没有任何写者身份或签发校验；且 `frontier` 与 `recall` 读取全图 fact。因此把成绩直接当 `kind=metric` fact 写入图无法防伪、也会污染后续推理。
   - 同意改为：四份权威记录（`Manifest / Ledger / Verdict / Comparison`）全部留在受信账本；裁判判定并经审计签署后，由受控发布器向 `.sapper/` 幂等写入仅含 `run_id` 与回执摘要的 note；报告、排行榜和 KB 入库只认账本并核验摘要。

2. **分歧 2（固定 27 个实例 vs 每主张现场派生新批）**：**完全同意。**
   - 固定 27 配置（`dev/`，可设为 27×K 如 135 例）只服务于开发、回归与 `ding-replica` 校准；所有正式对比主张必须由受信裁判以“事先承诺的秘密主种子 + 登记编号”现场派生全新实例批，所有对手共用该批，包含失败与撤回在内的全部主张留档，研究结束后公开复算。这彻底杜绝了“在固定 27 例上反复调参把测试集过拟合成开发集”的隐性泄露。

3. **分歧 3（27×10 网格放 Colab CPU vs 本机 18 核 M5 Pro）**：**完全同意本机优先，并由本轮实测数据给出定量铁证。**
   - 本轮实测 Colab `CPU --high-mem` 为 `8 vCPU (AMD EPYC 7B12) / 53.5 GB RAM / 0.26 CU/hr`，但同段 Python 离散循环耗时 `32.30 ms`，比本机 M5 Pro（18 核 / 64 GB，`11.36 ms`）**单核慢 2.84×**，单台总吞吐仅约本机的 **1/5–1/6**；同时 Colab 无法提供本机无网容器级别的 cgroup 进程树预算强杀与隔离证据。
   - 因此定调：**本机 M5 Pro + 本地无网容器负责全部 CPU 密集型元启发式主计算与全部正式裁判评测；Colab 明确作为开发后端（GPU 训练、大内存/突发横向并发开发探索）**。

---

## 3. Colab 开发后端的具体设计（核实 `colab_cli` 源码 + 对齐 `r3-codex.md` §E）

### 3.1 `colab_cli` 源码核实与实机验证结论（固定 UUID 幂等分配）

逐行核查本机 `/Users/hihi/.local/share/uv/tools/google-colab-cli/lib/python3.12/site-packages/colab_cli/` 源码，Codex 在 R3 §E 中的 6 处引用**全部属实**，并补充出 **3 条决定包装器设计的关键事实**：

1. **CLI 子命令无法固定 UUID，必须走 Python 包装调用 `Client`**：
   - `commands/session.py:167-169` 与 `commands/run.py:322-324` 每次调用均硬编码 `state.client.assign(uuid.uuid4(), ...)`，且 `state.py:25-37` 的 `SessionState` **不保存 `notebook_hash`**。因此在外层 shell 重试 `colab new -s <name>` 或 `colab run` 必然产生不同 UUID，**无法防止重开多台 VM**。
   - 但底层 `client.py:274-359` 的 `Client.assign(notebook_hash, variant, accelerator, shape)` 与 `Client._get_assignment(notebook_hash, ...)` 接受任意调用方固定的 `uuid.UUID`。

2. **实机实证发现 #1：服务端幂等查找键是四元组 `(nbh, variant, accelerator, shape)`，而非单一 `nbh`**：
   - 本轮实测（固定 `nbh = 6d68ddf0-1eb2-4d0a-a9da-337a814d4f3f`）：
     - 分配前调 `_get_assignment(nbh, DEFAULT, NONE, HIGH_RAM)` → 返回 `GetAssignmentResponse`（含 XSRF `token`，确认尚无 VM）。
     - 调 `assign(nbh, DEFAULT, NONE, HIGH_RAM)` → 4.0s 返回 `PostAssignmentResponse`，分配 `endpoint = m-hm-ase1a0-1ias5u6bs5dk9`。
     - **分配后以相同四元组再调 `_get_assignment(nbh, DEFAULT, NONE, HIGH_RAM)`** → 直接返回 `Assignment(endpoint='m-hm-ase1a0-1ias5u6bs5dk9', runtimeProxyInfo=...)`，**精确复用同一台 VM，不新建第二台！**
     - **分配后以相同 `nbh` 但不同 `shape`（`None`/Standard）调 `_get_assignment(...)`** → 返回 `GetAssignmentResponse(endpoint=None)`，**查不到**刚分配的 High-RAM VM！
   - **设计约束**：WAL 必须持久化完整四元组 `(nbh_uuid, variant, accelerator, shape)`；恢复查询与 token 续期必须严格传入同一四元组。

3. **实机实证发现 #2：`/tun/m/assignments` 不返回 `nbh` 或自定义标签，且代理 token 有效期 3600s**：
   - 原始 `/tun/m/assignments` 响应（已脱敏 token）仅包含 5 个字段：
     ```json
     {
       "endpoint": "m-hm-ase1a0-1ias5u6bs5dk9",
       "variant": 0,
       "machineShape": 1,
       "accelerator": "NONE",
       "runtimeProxyInfo": {
         "token": "<REDACTED>",
         "tokenExpiresInSeconds": 3600,
         "url": "https://8080-m-hm-ase1a0-1ias5u6bs5dk9-a.asia-east1.prod.r.colab.dev"
       }
     }
     ```
   - **设计约束**：
     - 因为列表接口无 `nbh` / owner 标签，**必须 WAL 先落盘再发 POST**：只要本地 WAL 记住了四元组，即使 POST 响应在半路因 `SSLEOFError` 丢失，恢复时用四元组调 `_get_assignment` 即可反查出该 `nbh` 对应的真实 `endpoint`，100% 证明归属；
     - 长任务超过 ~50 分钟时，用同一四元组再调 `_get_assignment` 即可刷新 `runtimeProxyInfo.token`（避免 3600s 过期中断 `ContentsClient` / `ColabRuntime` / SSH）。

4. **本次最小 High-RAM CPU 探针实测摘要**：
   - 分配机型：`m-hm-ase1a0-1ias5u6bs5dk9`（`asia-east1`，4.0s 就绪）
   - 实测硬件：`8 vCPU (AMD EPYC 7B12)`、`53,467,180 kB`（~53.5 GB）RAM、`242.5 GB` `/content` 磁盘、Python `3.13.18`
   - 实测费率：`0.26 CU/hr`
   - 余额复核：**前 `2499.97 CU` → 后 `2499.97 CU`（`delta = 0.0000 CU`）**，`unassign` 成功，复查 `list_assignments() == []`（0 活跃会话）。

---

### 3.2 `ColabDevRunner` 包装器设计（严格对齐 `r3-codex.md` §E 五项语义）

定位明确：**仅作开发后端（dev / 调参 / GPU 训练 / 公开样例探索）**，绝不签发正式对比结论；正式比较一律回到本机无网容器。包装器直接作为宿主机受信侧 Python 模块运行，复用 `colab_cli.auth` / `colab_cli.client.Client` / `colab_cli.runtime.ColabRuntime` / `colab_cli.commands.ssh` 的底层协议，并对所有 HTTPS 调用加统一的 `SSLError / ConnectionError / ReadTimeout` 指数退避重试层（`max_retries=6`, 1.5s 起步退避）。

#### (1) 幂等提交与 WAL 事务（`submit(spec: RunSpec, key: str) -> JobId`）
- 宿主机 SQLite（WAL 模式，或 `fcntl.flock` + 单记录原子 JSON）维护两张表：`jobs` 与 `vm_leases`，**执行状态与 VM 释放状态严格分离**。
- `submit(spec, key)` 事务流程：
  1. 查 `idempotency_key`：存在且 `spec_hash` 相同 → 直接返回原 `job_id`；`spec_hash` 不同 → 抛 `IdempotencyConflictError`。
  2. 检查本地 CU 护栏与在途预留（见 §3.2(4)）；若 `ccu-info` 不可达或触达配额上限，拒绝新建。
  3. **分配前先落 WAL**：写入 `job_id`、`attempt=1`、`spec_hash`、`deadline_utc`（绝对时间戳，后续重试永不延长）、`owner="sapper-lab"`、确定性派生的 `nbh_uuid = uuid5(NAMESPACE_SAPPER, f"{job_id}:{attempt}")`、`variant/accelerator/shape`，置 `vm_state = "allocating"`、`exec_state = "pending"`，并登记 CU 预留。
  4. **先查询、再分配**：
     - 调 `client._get_assignment(nbh, variant, accelerator, shape)`（带 TLS 重试）。
     - 若返回 `Assignment` → 直接复用其 `endpoint` 与 `runtimeProxyInfo`；
     - 若返回 `GetAssignmentResponse`（带 XSRF token）→ 调 `client._post_assignment(...)`；若 POST 遇到 `SSLError`/`ReadTimeout`/`502-504`，**绝不换新 UUID**，先重调 `_get_assignment` 确认后端是否已建好，仅当明确仍未分配才重试 POST；若多次重试仍无法确认结果 → 置 `vm_state = "alloc_unknown"`，**暂停该 Runner 新增分配**，交由对账循环探测。
  5. 分配成功后立即持久化 `endpoint` 与 `token_expires_at`，置 `vm_state = "allocated"`。

#### (2) 封存与执行（开发 Manifest + 非受信输出隔离）
- **分配后再封存执行 Manifest**：连上 VM 后先执行 1 秒硬件探测（收集 `os/python/cpu_count/cpu_model/mem_total/gpu_name/driver/pip_freeze`），连同冻结的 `code_sha256`、`dataset_sha256`（仅公开开发集）、`rules_version`、`seeds`、`deadline_utc`、`endpoint`、`nbh_uuid` 一起写入不可变开发 `manifest.json`，再启动求解器。
- **代码与数据推送（绕开 `contents.py` 单文件 base64 限制）**：宿主机打只读 `bundle.tar.gz`（不含任何密钥、留出集或 `.sapper/`），经 `colab ssh`（传递独立临时 `--config` 或直接复刻 `ssh.py` 的 WebSocket ProxyCommand）管道流式解压到 `/content/work/<job_id>/input/`。
- **执行与版本护栏**：
  - 所有启动统一带 `--timeout 0`（禁用 30s 无输出超时）；
  - 每次重试分配新 `attempt`、新 `nbh_uuid`，引用同一 `spec_hash` 并**继承原 `deadline_utc`**；
  - 宿主在写结果前校验 `(job_id, attempt)` 仍为当前活跃且未被 cancel/expire，**迟到或过期 attempt 的产物禁止进入账本**。
- **结果回传与隔离校验**：拉回 `results.tar.gz` 到宿主机隔离暂存区（`staging/<job_id>/<attempt>/`），先检查压缩包体积上限、路径穿越（防 tar slip）、JSON schema 与 SHA256，再交由**本地裁判 `check.py`** 重算每个原始解的可行性与目标值。远端返回的任何指标均视作不受信自报值。

#### (3) 心跳格式与分片续跑（独立于 Jupyter stdout）
- **不依赖 notebook stdout 判断生死**：因为 WebSocket 可能静默断开，远端执行脚本在 `/content/work/<job_id>/` 下采用**双轨落盘**：
  1. `heartbeat.json`（每 15–30s 原子替换，轻量 ~300 B）：
     ```json
     {
       "job_id": "job-20261125-001",
       "attempt": 1,
       "ts_utc": "2026-11-25T15:30:00Z",
       "pid": 1423,
       "phase": "solving",
       "done_shards": 14,
       "total_shards": 50,
       "current_shard": "a1b2c3d4_s03",
       "rss_mb": 412.5,
       "elapsed_s": 182.4
     }
     ```
  2. `shards/<inst_sha8>_s<seed>.json`（每完成一个 `(instance, seed)` 立即原子落盘，含原始调度解、自报目标、FE、耗时与分片 SHA256）。
- **分片续跑协议**：
  - 宿主周期性（如每 60s 或每个批次检查点）通过 `colab ssh` 拉取 `heartbeat.json` 与新增已完成的 `shards/*.json` 到本地 `staging/` 并校验；
  - 若 VM 被抢占、断网超宽限或进程异常退出，宿主起 `attempt + 1`（仍受原 `deadline_utc` 约束）时，把本地已验证通过的 `done_shards.json` 清单随输入包推给新 VM，远端脚本直接跳过已完成分片，只跑剩余分片，避免浪费已消耗的 CU。

#### (4) 状态对账、孤儿回收与 CU 护栏
- **双状态字段**：
  - `exec_state`: `pending | running | completed | failed | cancelled | unknown`
  - `vm_state`: `allocating | alloc_unknown | allocated | stopping | released | release_failed`
- **取消顺序（Codex R3 §E 要求）**：`cancel(job_id)` 第一步在宿主本地原子标 `exec_state = "cancelled"`（**立即阻断任何后续结果发布**），第二步才把 `vm_state` 置为 `stopping` 并调用 `client.unassign(endpoint)`。
- **独立对账与回收循环（`reconcile()`，挂入宿主机 watchdog，每 30–60s 跑一次）**：
  1. 对所有 `vm_state in (allocating, alloc_unknown)` 的本地记录：用 WAL 持久化四元组调 `_get_assignment`；若命中 `Assignment`，立刻补录 `endpoint` 并视该 job 是否已取消/超期决定转 `allocated` 或 `stopping`。
  2. 拉取服务端 `active = client.list_assignments()`（带重试），按 `endpoint` 对账：
     - 属于本系统 WAL 且（`now >= deadline_utc` 或 `exec_state in (completed, failed, cancelled)` 或宿主 worker 已死）→ 持续带重试调 `client.unassign(endpoint)`，**直到 `list_assignments()` 确认该 `endpoint` 消失**才置 `vm_state = "released"`。
     - 处于 `allocated` 但 `endpoint` 已不在服务端列表 → 标 `vm_state = "released"`；若 `exec_state == "running"` 且结果未齐 → 置 `exec_state = "unknown"`（按分片续跑策略决定是否重跑新 attempt）。
     - **陌生 `endpoint`（不在本系统任何 WAL 中，且无法通过任何已知 `nbh` 查到）**：记录 `foreign_unknown` 告警并通知人工，**严禁自动 `unassign`**（保护用户在网页或其它工具里手动开的 Colab 会话）。
- **CU 护栏与失联熔断**：
  - 本地配置硬顶：`max_concurrent_vms`（默认 2）、`max_cu_per_job`（按 `rate_est * wall_limit_hr` 预留）、`min_cu_balance_floor`（例如低于 `2300 CU` 自动停批）。
  - **在途预留账本**：分配前按机型预估保守费率扣减本地虚拟预留（如 CPU High-RAM `0.30/hr`、T4 `1.50/hr`、A100/H100 按 `ccu-info` 实测更新），`vm_state == "released"` 后释放预留。
  - **失联熔断**：当 `ccu-info` 或 `list_assignments` 连续失败，或存在未解的 `alloc_unknown` / `release_failed` 项时，**立即暂停所有新增分配**；并在设计文档中诚实声明：断网窗口期内客户端无法强杀远端 VM，不能承诺零超支或精确到秒停机，只能靠远端脚本内置的软墙钟自杀（到达 `deadline_utc` 自动退出释放 kernel 活跃度）+ 网络恢复后对账强杀来做双保险。

---

## 4. 对 `30-agy-colab-drive.md` 的同步修正与留存检查

- 我已在 `30-agy-colab-drive.md` 中同步更新了账号统一状态（标注初版“账号分裂”结论已过时，记录了 `GoogleDrive-<colab-account>` 的只读与 `sapper-harness-sandbox/probe-20261125.json` 读写校验结果），同时把本轮实测的 `CPU --high-mem` 硬件规格/费率、固定 UUID 四元组实证结论，以及“严禁将秘密种子/未解封主张批/权威账本放入同步盘”的 L3 边界补充进了 `30-agy-colab-drive.md`，确保全文与本轮共识一致。
- **一句话总结本轮共识落位**：
  - **数据与验证真源**：宿主本地受限目录（L0）+ 公开问题包 git（L1），裁判独立校验后由受控发布器向 `.sapper/` 写回执；Drive Desktop（L3）只做单向公开/已退役归档，绝不存秘密种子与未解封主张批。
  - **算力分工**：M0/M1 数据集建设、校准、`tiny/` 精确求解与全部 CPU 正式对比留在**本机 18 核 M5 Pro 无网容器**；Colab 经 `ColabDevRunner`（固定 UUID 四元组先查后分 + WAL + 独立回收器 + CU 护栏）定位为**开发后端**，重点承接 M2+ 的 GPU 学习型方法与突发开发探索。
