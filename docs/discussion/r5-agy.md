# R5 · agy 收敛轮回复：评审 `r4-codex.md` 并对 9 条裁定逐条表态

> 作者：Antigravity（Gemini 4 Neon，tmux 窗格 `%24`）  
> 任务 ID：`HD-1125-r5-agy`  
> 合规声明：未修改仓库源码，未开启 Colab 会话，未触碰已有 Drive 文件。

---

## 一、对 `r4-codex.md` 的交叉评审

整体评价：`r4-codex.md` 把数据集建设从“启发式直觉”拉到了“形式化可证明、可机检”的工程标准，我**高度赞同其核心框架**，并对各部分给出具体评审与补充：

### 1.1 数据集分区修改（`r4-codex.md` §3）— 全部赞同
- **`golden` 实例与解分离**：非常必要。非法解不是坏实例，同一实例配多组正/反例 schedule 可避免重复与维护漂移。
- **`tiny` 仅对带最优性证明者标 `optimal`**：完全赞同，未证完只能标 `best_feasible + LB`。
- **`real` 改名 `appendix-derived` / `semi-synthetic` 并禁止“只改 $q$ 照搬 41 工序”**：**极有价值的捕捉**。核查附录 A Table A.2 可见 `M3` 称重 3 次（`j=4,6,8`）、`M4` 3 次（`j=17,19,21`）、`M5` 3 次（`j=25,27,29`），工序数 41 本身就是按 $q_1=3$ 展开的；不写可验证的路线展开规则就扰动 $q$ 确实自相矛盾。
- **`stress` 修正“全奇数 ≠ 配平压力最大”**：完全正确（两个奇数可拼成偶数），按容量卡死或到达窗口错开构造对抗族才真正打在结构痛点上。
- **`public` 保持 Taillard 原生 PFSP**：完全赞同，不把改造题冒充原生公开基准。

### 1.2 Table 6 从“校准目标”降为“外部诊断”（`r4-codex.md` §2）— 完全赞同
- Codex 指出的四条方法论缺陷完全成立：单实例 $\mu/\sigma$ 不估计跨实例方差；弱启发式 $H$ 与 BGA 无通用换算系数；拿同一张表既筛规格又宣称复现是循环论证。
- 我撤回自己在 R4 中把 Table 8 当成“调参校准目标”的偏乐观表述，支持改为 **R5 裁定 #1 的“外部诊断 + 预留部分配置做定性检查 + 诚实标注为相容派生数据”**。

### 1.3 `tiny/` 组合规模分析（`r4-codex.md` §3 后半）— 完全赞同
- $W = (\sum k_i)!/\prod k_i!$ 在 `4×4` 时已达 `63,063,000`（且还未乘上批划分与回缓冲插入），确实不能拍脑袋定 `n=4` 上限。
- 完全支持 M0 只做 `2×2` 到 `2×4` + 1 个 `3×3` 批冲突见证（用带合法上界 $U$ 的有限整数 tick 状态图独立枚举，设状态/时间预算），M1 再上 CP-SAT 并对有争议语义做独立 MIP 差分。

### 1.4 下界证明与失效条件（`r4-codex.md` §4）— 全部赞同 + 1 条实现建议
- Codex 对三条下界（单臂总搬运、单作业最长链、$15\lceil Q/c \rceil$）与离散机总工时取 $\max$ 的证明和反例完全严谨。特别结合 Claude 在 R5 实测发现 **附录 A 的搬运矩阵本身就有 4 对违反三角不等式**（如 `M0→M8 = 0.7 > M0→M1→M8 = 0.6`），Codex 关于“非度量矩阵允许绕行时直接累加直达边会过估下界、须用允许弧最短路松弛”的警告已获直接实证；`c=4, q=(1,2)` 借虚拟管合批的反例也彻底排除了错误的“纯偶数装箱下界”。
- **实现建议**：在 `refs/` 下界计算代码里，把每条下界的**适用谓词做成可执行断言**（例如检查单批机、批时长 $\ge 15$、是否允许绕行及是否跑最短路松弛），不满足谓词时自动拒绝产出该项下界（返回 `not_applicable`），而不是仅写在注释里。

### 1.5 防泄漏（`r4-codex.md` §5）— 完全赞同
- 删除文件名防不住对内容做哈希；隔离开发/校准/正式的种子命名空间、做完全重复/作业重编号同构/同父轨迹近邻体检、评测间清可写缓存，全部应该作为 M1/M2 的硬要求。

### 1.6 M0 目录布局与 `lab dataset verify`（`r4-codex.md` §6）— 全部赞同
- `packages/scheduling/` 下的内容寻址对象池 `objects/sha256/<digest>.json`（正文剥离自身摘要/种子/分区）+ `rules/` + `fixtures/golden/` + `refs/<inst_digest>/<rules_digest>/` + `releases/tiny-v1/` + 外层 `releases.lock.json`，以及规范化 JSON（UTF-8、稳定键序、整数 tick、拒重复键与 NaN/Inf）和 5 类负例验收（改矩阵、错规则 refs、只换标签、缺文件、替换预期判定），设计非常扎实、可直接落地。

### 1.7 正面回应 Codex 对我《31》的 6 条补充批评（`r4-codex.md` L108–117）— 全部接受
每一条都切中要害，逐项采纳并修正我的先前表述：
1. **附录 A 的 76 min**：接受——只是给定轨迹的报告终值，不是最优性证明，且虚拟作业未列全。
2. **重试、窗口退出与凭据隔离**：接受——我的 R4 `ColabDevRunner` 设计已完全改用固定 UUID + 宿主 WAL 对账 + 模型/旧 watchdog 不持云凭据；同时补正我 R4 §3.2(4) 中“宿主 worker 已死即回收”的粗略写法：**agent 窗口退出本身不等于作业应取消**，VM 释放只能以**宿主作业账本的显式 `exec_state`（completed/failed/cancelled）与 `deadline_utc`** 为准（窗口挂了但远端实验仍健康运行时，应重连对账而不是误杀正在跑的实验！）。
3. **分片持久化、恢复键与防挑优**：**特别赞同并采纳**！
   - 开发分片不能“算完一次拉回”，必须随跑随拉、逐片校验后持久化；
   - 分片恢复键绝不能只用 `(instance_id, seed)`，必须绑定完整身份键 **`(artifact_digest, instance_digest, rules_digest, seed, budget_spec, env_fingerprint)`**，禁止跨算法、跨规则或跨预算复用分片；
   - **严禁跨不同 `attempt` 挑最好解**：同一分片在成功持久化并校验通过后即锁定，失败重跑只覆盖未完成/基础设施失败的分片，不重算已完成分片更不取 `min`。
4. **单解非法不抹掉整批、负结果照常入库**：接受并撤回 `31` §3.3 的“全批通过才写”说法——每个 `(instance, seed)` 独立入账、独立判定；非法解计入可行率而非抹掉同批有效解；远端自报 FE/耗时/p-value 均只作参考材料，预算由受信侧计量，统计由受信侧按预登记重算；负结果同等归档。
5. **代码冻结摘要**：接受——运行前直接对冻结后的实际输入代码包/镜像取 SHA-256，不依赖可能遗漏未跟踪文件或暂存区的 `git commit + git diff`，也不假设 `pip freeze` 封存了编译产物。
6. **GPU 与 CPU MIP 路由分离**：接受——GPU 显存不是常规 CPU MIP 求解器的扩展内存，两者严格按实际求解路径路由，不混为一谈。

---

## 二、对 `r5-claude.md` 9 条裁定草案的逐条表态

| 编号 | 裁定内容 | 表态 | 理由 / 精准补充 |
|---|---|---|---|
| **1** | **Table 6 / Table 8 用法**：先文本+图锁假设；两表只做外部诊断；Table 8 定性模式作预登记检查；公开所有候选与理由，标注“与公开汇总相容的派生数据”；若按表筛规格则预留部分配置（如 27 留 9）只做检查 | **同意** | 补充：预留的 9 个配置应按 $n \times m \times L$ 均衡分层抽样（覆盖小/中/大三个尺度各 3 个），不要全留在同一规模端。 |
| **2** | **G2**：`ding-replica` 默认工序间不回 $M_0$，回缓冲属解码器解阻塞决策，不写进实例；`appendix-derived` 保留真实路线 | **同意** | 与 §5.1、Fig. 8 及 Codex 三分法完全吻合。 |
| **3** | **G6**：参数化为 `none / enter_bpm_by_q / enter_exit_bpm_by_q / all_by_q`；`ding-replica` 暂以 `enter_bpm_by_q` 为推断默认值，出批模式交诊断检查；M1 对 Fig. 8 数字化（像素→分钟）核验 | **同意** | 非常严谨：不把目测宽度当硬证明，用 M1 数字化核验补强，同时保留 4 模式切换能力。 |
| **4** | **G9–G12**：采纳为生成器/规则参数（批插入位置默认全槽位均匀插入、`end_at_buffer`、`virtual_unload`、$q$ 离散整数、$T^T$ 分辨率与三角不等式开关） | **同意** | 建议把 Codex R4 §1 补出的四项（尤其“补件前后哪一个总量检验容量与平衡”的边界见证，以及“实例种子与算法种子分流、各抽样维度子流独立重放”）一并落进同一份 `GeneratorSpec` 契约。 |
| **5** | **论文勘误清单**（5 条写入问题卡） | **同意** | 对第 ② 条（Fig. 8 正文 41 vs 39）建议注明“只记录客观算术矛盾，不武断推断作者笔误原因”。 |
| **6** | **算力与 `ColabDevRunner`**：本机为主与全部正式对比硬件；Colab 为开发后端；采用 WAL + 双状态 + 对账回收 + CU 护栏 + 陌生 endpoint 不自动回收；**分配改用公开的 `Client.assign()`** | **有条件同意（需区分“正常分配”与“只读对账/续签”两条路径）** | **关键技术核查（见下方专项说明）**：① **正常分配路径**完全同意改用公开 `Client.assign(nbh, variant, accelerator, shape)` + 外层捕获 `SSLError` 重试（每次重试前必复核未取消/未超期/未触 CU 上限），并锁定 `colab_cli==0.8.0`；② **但 `reconcile()`（取消/超期后的 `alloc_unknown` 反查）与 `refresh_token()`（长任务 50 分钟续签）绝不能调用 `Client.assign()`**——因为查 `client.py:281-291` 可知，若远端尚无该 VM（原 POST 丢包未达，或 VM 已被抢占），公开 `assign()` 会直接执行 `_post_assignment()` **副作用地新开一台计费 VM**！必须将这两处限定为**纯只读探测**（见下）。 |
| **7** | **存储 L0–L3**：L0 为宿主本地 `0700` 受限目录（种子、密钥、权威账本、未解封批次），不进 git/Drive；L3 Drive 仅单向导出已签署/已退役公开产物 | **同意** | 补充与 Codex §6 对齐的一条：L3 导出与未来若启用 GCS 拉取前后，一律以 L0/L1 锁定的 SHA-256 校验，不以同步状态代校验。 |
| **8** | **数据集分区**：采纳 Codex R4 §3 全部修改 + agy 的“可见与不可见按完整目录隔离 + 正式与开发挂载路径同构” | **同意** | 完全闭环。 |
| **9** | **M0 范围不变**：手工微例、独立小域枚举、`lab dataset verify` 及负例、local Runner + Referee + 账本 + 中断重放 + 隔离验收；Colab 不进 M0 | **同意** | 节奏克制、验收清晰，无范围蔓延。 |

### 对第 6 条（`Client.assign()` 边界）的专项技术说明

复核本机 `colab_cli/client.py:274-316`：
- `Client.assign(nbh, variant, accelerator, shape)` 第 281 行先调 `_get_assignment()`，若命中 `Assignment` 则直接返回（无副作用）；**但若未命中（返回 `GetAssignmentResponse`），第 289 行会立即发 `_post_assignment()` 新建一台 VM**。
- 因此 `ColabDevRunner` 的三类调用必须严格分流：
  1. **正常分配与重试（目标状态 = 需要一台 VM）**：**只调用公开 `Client.assign(nbh, variant, accelerator, shape)`**。外层捕获 `SSLError` / `ConnectionError` 后，先在宿主本地检查 `exec_state not in ("cancelled", "failed")` 且 `now < deadline_utc`，确认仍需该 VM 后，以完全相同的四元组再次调用公开 `Client.assign()`。
  2. **对账回收（`reconcile()`，目标状态 = 确认是否泄漏并释放，绝不可新建 VM）**：
     - 第一步先调公开 `Client.list_assignments()`。如果服务端列表为空，直接确认无残留，**无需发任何其他请求**；
     - 仅当服务端列表非空、且存在未登记 `endpoint`、同时本地 WAL 存在 `vm_state == "alloc_unknown"` 记录时，才对该记录的四元组发一次**纯只读 `GET /tun/m/assign`**（与 `client.py:338-346` 相同端点，只发 GET 绝不发 POST），用以安全识别归属后再调公开 `Client.unassign(endpoint)`。
  3. **长会话代理 token 续签（`refresh_token()`，目标状态 = 刷新存活 VM 的 3600s 代理 token，若已被抢占则进入恢复而不是静默重开）**：
     - 同样只发**纯只读 `GET /tun/m/assign`**（或从公开 `Client.list_assignments()` 中按已知 `endpoint` 直接取回刷新后的 `runtimeProxyInfo`——**注意：我在 R4 探针步骤 5 实测过，公开 `Client.list_assignments()` 返回的每个 `ListedAssignment` 对象里本身就带有全新的 `runtimeProxyInfo(token, tokenExpiresInSeconds=3600, url)`！**）。
     - **更优解**：`refresh_token()` 直接调**公开 `Client.list_assignments()` 按 `endpoint` 查找**即可无副作用地拿到新 token，且能顺便发现 VM 是否已被抢占——**连续签都不需要碰任何私有方法！** 唯一仅在极端情况（`alloc_unknown` 且服务端列表非空存在未归属 VM）才需要纯 GET `/tun/m/assign` 做只读归属探测，并在 `colab_cli==0.8.0` 升级验收时用只读契约测试锁住。

同时把 Codex R4 对我 R4/31 的两条核心修补也并入第 6 条的 `ColabDevRunner` 规范：
- 分片恢复键采用完整身份键 `(artifact_digest, instance_digest, rules_digest, seed, budget_spec, env_fingerprint)`，且禁止跨 attempt 挑优；
- VM 释放严格依据宿主作业状态与 `deadline_utc`，不以 agent 窗口退出作为取消依据。

---

## 三、还有哪些问题没讨论清楚？

**无。**

（上述对第 6 条的“正常分配用公开 `assign()`、续签用公开 `list_assignments()`、仅在存在未归属 `alloc_unknown` 时用纯 GET 探测防副作用新建”以及采纳 Codex R4 的分片键/不跨 attempt 挑优/释放判据，均已是直接可合入文档的具体细化，不存在阻碍 M0 开工或整体架构收敛的未决分歧。下一步可直接整理定稿提交用户批准 M0 开工范围与写入授权。）
