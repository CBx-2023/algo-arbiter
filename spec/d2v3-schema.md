# D2 v3.1.1 · 输入输出 schema（第三版 + R8、R9 补丁）

作者：Claude（协调）。依据：`r7-codex.md`、`r8-codex.md`。本文**自成一体，取代 v2**；v3.0 原文保留为 `d2v3.0-schema.md`。
可执行产物：`schema-v3/`
- `make_schemas.py` → `schemas/`（10 份 Draft 2020-12 schema）
- `ding_m0_ref.py`：规范参考判定器，以及收件、选取、展开、准入的参考函数（**规范附件，不是生产实现**）
- `build_examples.py` → `examples/`：
  - `cases/`：33 个判定样例，含 11 个 R7 调度攻击和 8 个 R8 攻击（7 个调度场景加 1 个置换变体）
  - `runtime/chain/`：一个 attempt 的完整链路（捕获事件 → 收据 → 判定 → 选取）
  - `protocol-vectors.json`：14 个收件向量
  - `canon-vectors.json`：17 个规范化向量
  - 运行展开与账本准入测试
- `negative_tests.py`：46 项反例，含 R7/R8 的运行期和编码攻击
- `vendor/`：R7、R8 攻击素材的原样副本，保证可以独立重建

**验证方式**：每个样例都有**手写预期**（`expect@2`，逐条精确），参考实现的输出必须与之完全一致；冻结还需要 Codex 的独立探针复核。

## v3.1 补丁（R8 → v3.1）
| R8 项 | v3.1 的处理 | 位置 |
|---|---|---|
| 必须改 1：批机释放 | 成员离开批机的时刻 = **本次访问实际离开批机的第一趟搬运**（route 或 unblock，不分末道还是非末道）。参考判定器之前错把下一道工序的 route 当成离场，已修正（R8 的 `unblock-between-batches` 现在判为 valid，23） | §2.9 |
| 必须改 2：同一批机上的原地交接 | **M0 不支持**：成员如果原地进入下一批（下一道工序也在这台批机上、中间没有 unblock），视为一直未离场，释放时刻为 +∞；要换批，必须先 unblock 再搬入。后一批没有入站搬运时，C5 的 refs 只写 [holder 批, 当前批]。另新增一条规则：一批最多包含同一作业的一道工序 | §2.9、§3.2 |
| 必须改 3：截止、重复与配额、选取 | 采用"**确认冻结 = 资格边界 + 预登记容差**"的口径，超出容差整个 attempt 记为 infra_failure，不宣称严格截止；收件状态机按固定优先级判定，去重只针对已接受的内容，快照文件按文件名排序，重启按捕获 ID 幂等重放；新增 `attempt-close@1`、`candidate-receipt@3`、`selection@2`，以及跨记录的选取校验 | §9 |
| 建议：协议与实例的兼容 | 删去"已注册就一定能提交"的说法；**展开父作业时**检查 `max_candidate_bytes` ≥ 每个实例的字节上界，不满足报 P.protocol_bytes，不会误报成算法的 R.bytes | §8、§11 |
| 建议：运行 ID | 账本保存完整的派生摘要；短 ID 相同而派生摘要不同，报 P.run_id_collision；同一幂等键对应不同规格，报 P.idempotency_conflict；换一个幂等键提交同一规格，复用已有的运行 | §8 |
| 建议：样本与重建 | 运行期样本改成一条前后一致的链路；攻击素材放进 `vendor/` | §15 |

## v3.1.1 补丁（R9 → v3.1.1）
R9 的独立复验：调度判定 33/33 精确一致，完整链路逐字段一致，原有的 9 个协议向量 9/9 一致（v3.1 的文档误写成"10 个"，已更正）。三处必须改：
| R9 项 | v3.1.1 的处理 | 位置 |
|---|---|---|
| 必须改 1：容差来源和时钟因果 | 容差**只取自冻结的 runspec**（`protocol.close_tolerance_ms`）。关闭输入中如果带了不同的值，报 R.close_tolerance_conflict；确认早于请求，报 R.close_inverted；按截止关闭却在 D 之前请求，报 R.close_premature。出现任何一项，该 attempt 一律 `within_tolerance = false`，不计分 | §9.1 |
| 必须改 2：先绑定收据与判定，再选胜 | 每张**被接受**的收据必须恰好对应一份判定，且 run_id、attempt、candidate_seq、schedule_raw（以及指定的 manifest、checker）逐项一致；缺失、多余、错接、同一判定挂在多个序号下，都报 S.binding，**不产出赢家**。R9 的"把已签名的 verdict-1 错接到 seq 3"现在会被拒 | §7.2 |
| 必须改 3：向量数与发布物一致 | 采纳 R9 建议的第十个向量（同一时刻多个事件、拒收上限、重放），并补上容差冲突、时钟倒置、提前关闭、捕获 ID 冲突，共 **14 个**，全部带手写预期 | §15 |
| 建议：捕获 ID 冲突 | 同一 capture_id 对应不同事件，报 R.capture_id_conflict：以第一次为准，不分配新 seq，也不当作新候选 | §9.2 |
| 建议：字节预算的措辞 | 明确 512 B/记录 是工程预算，不是语义证明；超出时报 R.bytes，不据此断言时间表不合法 | §11 |
| 建议：链路自包含 | `runtime/chain/` 带上三份被接受候选的原始字节、实例、规则、协议、关闭输入和一份 demo manifest；判定绑定这份 manifest 的摘要 | §15 |

---

## 0. 修改对照（R7 五项 → v3）
| R7 项 | v3 的处理 | 位置 |
|---|---|---|
| ① lot 的名字、访问和转移 | **全局单一命名空间**；搬运必须由 op / 批的真正所有者执行（S.owner）；route 搬运**当且仅当 lot 不在该工序的机器上**时才需要；禁止自环搬运，矩阵非对角元素 ≥ 1，非缓冲工序 p ≥ 1，所以零时长只会出现在缓冲区工序上；**允许末道工序之后 unblock 一次**；缺少必需的卸载时，批机**永不释放** | §2 |
| ② 验证阶段、诊断与证据一一对应 | 固定的阶段顺序和早停规则；每个代码的 refs 顺序写死；同一错误只归一类（原来的 C12 并入 S.*）；判定状态 × 字段矩阵由 schema 强制；注册错误（I.* / U.*）在运行前处理，不产生判定；"没收到候选"和"收到了但都不可行"分开（`selection@1`） | §3、§7 |
| ③ run_id 与必计阶段 | 子运行 ID = H(去掉幂等键的完整规格摘要, 实例, 种子)；预算、包、协议、资源都包含在内；`counted_phases` 必须含 `solve`；新增独立的总墙钟 `total_wall_seconds` | §8 |
| ④ 截止、序号、拒收、选取 | 收件时刻定义到具体步骤；截止时冻结进程树并做快照；序号只由 Runner 分配；重复、超频、超配额、读不出各有状态；oneshot 和 anytime 用同一条资格规则；收据 v2 的状态 × 字段矩阵 | §9 |
| ⑤ 字符串 / 摘要向量与求解器输入契约 | 严格解析检查**全部**字符串（拒绝孤立代理项）；ID 正则改为在 ECMA 和 Python 中语义一致的写法（修复尾部换行漏洞）；17 个向量同时给出原始摘要和规范摘要；签名覆盖签发者字段；重新列出求解器 I/O 契约（entry 改为 argv 数组，资源路径规范化） | §10、§12 |
| R7 建议：上界和字节预算 | 证明保留，并给出更紧的形式；"127 条记录"的算式改正；生效上限取最小值；超出绝对上限的实例在注册时拒收（I.too_large） | §11 |

## 1. 范围：`ding-m0`
与 v2 相同：单机械臂、整件原子搬运、`per_trip` / `per_unit_at_batch` 两种计时、空载不计时、t=0 时所有真实 lot 都在缓冲区、离散机零缓冲、批机布局为 cross / circle、虚拟配平件出批规则为 `none` / `trip_to_supply`、目标为真实作业的 makespan。不支持部分载荷、共载、空载计时、释放时间、多机械臂。

## 2. 状态模型（规范性）
### 2.1 时间
整数 tick，区间一律半开 [start, end)；首尾相接不算重叠。**零长度区间只允许出现在缓冲区工序上**：注册时要求非缓冲工序 p ≥ 1、矩阵非对角元素 ≥ 1，而自环搬运被禁止，所以每次搬运和每个非缓冲加工都有正长度。

### 2.2 命名空间与所有权
- **一个全局命名空间**：实例中的机器、作业、工序 ID，时间表中的搬运、批、虚拟件 ID，以及保留名 `SUPPLY`，两两不得相同（S.dup_id）。所以 `lot` 字段不会有歧义。
- **所有权**：`route` / `unblock` 搬运的 lot 必须是其 `op` / `after_op` 所属的作业；`balance_in` / `balance_out` 搬运的 lot 必须是虚拟件，并且该虚拟件的 `batch` 就是这次搬运的 `batch`（S.owner）。

### 2.3 每道工序要不要搬运（静态规则）
对作业 j 的第 k 道工序：
- k = 1：当且仅当它不在缓冲区时，需要一次 route 搬运（lot 初始在缓冲区）；
- k > 1：当且仅当它的机器与第 k−1 道不同，**或者**第 k−1 道之后有 unblock 时，需要一次 route 搬运。

需要时必须恰好一次（缺了报 S.route_missing），不需要时必须没有（多了报 S.route_extra）。连续两道工序在同一台机器上时，lot 原地不动，不需要搬运。

### 2.4 unblock（静态规则 + 时间规则）
- 静态：`from` 等于 `after_op` 的机器，`to` 是缓冲区；`after_op` 不能在缓冲区；如果有下一道工序，它不能在缓冲区（否则这次移动应该写成 route）；每道 op 之后至多一次（S.unblock_illegal / S.endpoint）。
- **末道工序之后允许 unblock 一次**：用来腾出机器，不改变该作业的完成时刻。
- 时间：start ≥ `after_op` 的加工 end（C2.unblock）。

### 2.5 机械臂、路径与搬运时长
- 所有搬运两两不重叠（C3）。
- 每个 lot 的搬运按 (start, end, id) 排序后，每次的 `from` 必须等于 lot 当时的位置（C2.path）。真实 lot 初始在缓冲区，虚拟 lot 初始在 `SUPPLY`。
- 时长 = TT[from][to] × 乘数（C6）。乘数：`per_unit_at_batch` 且 from 或 to 是批机时取 lot 的 qty，否则为 1。`SUPPLY` 按缓冲区位置查表。

### 2.6 工序
- 到达时刻：若有 route 搬运，等于它的 end；若没有，等于上一道工序加工的 end（第 1 道为 0）。
- 非批工序：开始 ≥ 到达（C7），时长严格等于 p（C8）。
- 第 k 道工序的 route 搬运，start ≥ 第 k−1 道加工的 end（C2.route_order）。

### 2.7 缓冲区
只计真实 lot。lot 在缓冲区的时段 = [到达缓冲区的搬运 end（初始为 0），离开缓冲区的搬运 start)，长度为 0 的时段不计。任一时刻在缓冲区的 lot 数 ≤ `capacity_lots`（C0）；同一时刻的离开先于到达处理。

### 2.8 离散机（零缓冲）
lot 对离散机 m 的一次**访问预留** = [驶向 m 的搬运 start，离开 m 的搬运 end)。若不再离开，预留到 +∞。连续两道工序都在 m 上时，属于同一次访问。同一台机器上的预留两两不重叠（C4）。

### 2.9 批机
- **到达**：真实成员按 §2.6 计；虚拟成员取其 `balance_in` 的 end。批开始 ≥ 所有到达（C9）；每个成员的加工区间等于批区间（C9）；批时长 = 成员 p 的最大值（C10）；实际装入的总管数 ≤ 容量（C13）。
- **配平**：设批内真实管数为 r，布局谓词 P 为 cross → 偶数、circle → ∉ {1, c−1}。需要的虚拟件数 = 0（P(r) 成立）/ 1（r+1 ≤ c 且 P(r+1) 成立）/ 无解。实际数量不符或无解都报 B.balance。
- **占用** = [所有成员驶向批机的搬运中最早的 start，释放时刻)。若没有任何成员需要搬入，则从批开始算起。
- **释放时刻**（v3.1）= 以下各项的最大值：
  - 每个真实成员**本次访问实际离开批机的第一趟搬运**的 end。如果该批工序之后有 unblock（无论是不是末道），就是这次 unblock，因为它一定早于之后的任何 route；否则是下一道工序的 route。两者都没有时为 +∞：路线就终止在批机上，或者下一道工序也在这台批机上、成员原地不动。**M0 不支持跨批原地交接**，要换批，必须先 unblock 再重新搬入。
  - 虚拟成员：`none` 规则下为批结束时刻；`trip_to_supply` 规则下为其 `balance_out` 的 end；**缺少必需的 `balance_out` 时为 +∞**（`missing_unload_release: never`）。
- 同一台批机上各批的占用两两不重叠（C5）。
- **一批最多包含同一作业的一道工序**（S.batch_membership）；否则这件作业会在同一批里被计入两次载荷。
- 虚拟件生命周期：缺少 `balance_in` 报 V.supply_missing；`none` 规则下出现 `balance_out` 报 V.unload_forbidden；`trip_to_supply` 规则下缺少 `balance_out` 报 V.unload_missing，`balance_out` 早于批结束报 V.unload_early。

### 2.10 完成与目标
作业完成 = 路线中最后一道工序加工的 end；makespan = 所有真实作业完成时刻的最大值。末道之后的 unblock 和虚拟件的事件都不计入。注意：作业停在路线终点的机器上会一直占着它，所以**问题生成器**要知道，终点相同的作业需要靠末道 unblock 才能都完成（见 `terminal-unblock-needed` 样例）。

## 3. 判定流程、早停与诊断
### 3.1 阶段（按顺序；某一阶段有违反，就只报告该阶段的全部违反，不再进入后续阶段）
| 阶段 | 检查 | 失败时的 status |
|---|---|---|
| 0 字节准入 | 原始字节数 ≤ 生效上限（§11） | `resource_limit`（R.bytes） |
| 1 严格解析 | §10.1 | `invalid_format`（S.parse） |
| 1b 深度 | 容器嵌套 ≤ 6 层（根对象算第 1 层） | `resource_limit`（R.depth） |
| 2 结构 | schedule@3 schema | `invalid_format`（S.schema，**只报一条**，细节写在 message） |
| 3 数量 | §11 由实例推出的上界 | `resource_limit`（R.events） |
| 4a 摘要 | `instance`/`rules` 与已注册的对象一致 | `invalid_format`（**一条** S.ref, refs = []，message 写明哪个摘要不符） |
| 4b 命名空间 | §2.2 | `invalid_format`（S.dup_id） |
| 4c 引用存在 | 所有被引用的 ID 都存在 | `invalid_format`（S.ref） |
| 4d 所有权 | §2.2 | `invalid_format`（S.owner） |
| 4e 覆盖与静态规则 | §2.3、§2.4、端点、多重性、加工 / 批 / 虚拟件的成员关系 | `invalid_format`（S.*） |
| 5 物理 | §2.5–§2.9 的全部 C* / B* / V* | `infeasible` |
| — | 全部通过 | `valid`（objective = 重算值；`objective_matches_claim` = 是否等于自报值） |

**注册**（在任何运行之前）：实例必须通过 instance@3 的 schema 和 I.*（§4.2），规则必须通过 rules@3 的 schema（否则报 U.profile）。注册失败的组合**不会产生运行，也不会产生判定**。

### 3.2 每个代码的 refs（顺序固定；比较时 message 不参与）
| 代码 | refs | resource / window |
|---|---|---|
| S.parse / S.schema / R.bytes / R.depth / R.events | [] | — |
| S.ref | [] 表示摘要不符；否则为 [含悬空引用的对象] | — |
| S.dup_id | [使用该 ID 的所有类别，按类别名排序] | — |
| S.owner | [transport, op 或 batch] | — |
| S.self_transport / S.endpoint | [transport] | — |
| S.unblock_illegal | [transport, op] | — |
| S.balance_multiplicity | [virtual] | — |
| S.route_missing / S.process_missing / S.process_duplicate / S.process_batch | [op] | — |
| S.route_extra | [transport, op] | — |
| S.batch_membership | [op]（批机工序不在恰好一批中，或非批工序在批中）、[op, batch]（工序机器与批机不符，或同一作业已有工序在该批中：报路线中靠后的那道）或 [batch]（批的机器不是批机） | — |
| S.virtual_membership | [virtual, batch] | — |
| C0.buffer_capacity | [当时在缓冲区的作业，按 ID 排序] | 缓冲区；[开始超额, 恢复不超额) |
| C2.path / C6.transport_time | [transport] | — |
| C2.route_order | [route transport, 上一道 op] | — |
| C2.unblock | [transport, op] | — |
| C3.robot_overlap | [holder, 后到的 transport] | 机械臂；[后到者 start, 两者 end 的较小值) |
| C4.zero_buffer | [后到访问的入站 transport, holder 的出站 transport；若 holder 永不离开，则为它在该机器上的最后一道 op] | 机器；[后到者 start, holder 的 end 或 null) |
| C5.batch_release | [holder batch, 后到 batch, 后到 batch 最早的入站 transport]；**后到 batch 没有任何入站搬运时只写 [holder batch, 后到 batch]**（v3.1） | 批机；[后到占用的 start, holder 的释放时刻或 null) |
| C7.wait_for_arrival | [op, 到达用的 transport 或上一道 op]（第 1 道在缓冲区时只有 [op]） | — |
| C8.process_duration / C10.batch_duration / C13.capacity / B.balance | [op] 或 [batch] | — |
| C9.batch_sync | [batch, 迟到成员的 transport 或上一道 op] 或 [batch, 区间不一致的成员 op] | — |
| V.supply_missing / V.unload_missing | [virtual, batch] | — |
| V.unload_forbidden / V.unload_early | [virtual, transport] | — |

**holder** 是扫描线中的记录：把同一资源上的区间按 (start, end, id) 排序，依次扫描，始终记住已扫过区间中 end 最大的那个（并列时取先出现的）。只要当前区间的 start < holder 的 end，就报告 (holder, 当前)。这样每个实现对同一批冲突给出的报告完全相同。

### 3.3 已被独立探针确认唯一的诊断
- `g11-rebind`（R7）：V.unload_missing [V1, B1]，以及 C5.batch_release [B1, B2, T4]，资源 M2，窗口 [13, null)。
- `r8-batch-no-inbound`（R8，v3.1）：C5.batch_release [B1, B2]，资源 M2，窗口 [3, null)。B1 的成员原地留到 B2，按规则视为从未离开；B2 没有入站搬运。
- `r8-triple-holder`（R8）：两条 C3（holder 都是 T1）和两条 C4（holder 都是永不离开的 J1，引用其最后一道 op O1）；把 transports 数组的顺序打乱，结果不变。

## 4. instance@3
### 4.1 字段
与 v2 相同：`machines`（buffer: `capacity_lots`；discrete；batch: `capacity`、`layout`）、`robot`（`id`、`home`）、`transport`（`order` + `matrix`）、`jobs[].route[]`（`id`、`machine`、`p`）。只放输入语义和物理属性。

### 4.2 注册检查（全部在 `ding_m0_ref.register` 中实现）
I.schema · I.unique_ids（全局）· I.reserved_id · I.one_buffer · I.order_bijection · I.matrix_shape · I.diag_zero · **I.matrix_positive**（非对角 ≥ 1）· I.robot_home · I.op_machine_known · I.buffer_op_p0 · **I.positive_p**（非缓冲工序 p ≥ 1）· I.qty_fits_batch · I.initial_buffer · **I.too_large**（实例推出的字节上界超过 32 MiB）。规则不合 rules@3 时报 U.profile。

## 5. rules@3
可选项仍然只有两个：`transport_time ∈ {per_trip, per_unit_at_batch}` 和 `batch.virtual.unload ∈ {none, trip_to_supply}`。新增的 `const` 字段把 §2 的决定写进规则对象本身：
- `route.transport_required = iff_lot_not_at_op_machine`、`route.self_transport = forbidden`；
- `unblock.{to = buffer, max_per_op = 1, after_last_op = allowed, when_next_op_at_buffer = forbidden}`；
- `zero_duration = buffer_ops_only`；
- `batch.virtual.missing_unload_release = never`。

这些语义要改，只能发新的规则版本。

## 6. schedule@3
字段和 v2 相同（`transports` / `processes` / `batches` / `virtual_units` / `claimed_objective`），只是 ID 正则改了（§10.2）。`purpose` 与关联字段的对应关系仍由 `oneOf` 强制。

## 7. 判定类记录
### 7.1 verdict@3：每个被判定的候选一份
状态 × 字段矩阵由 schema 的 `if/then` 强制：
| status | candidate_seq | schedule_raw | schedule_canonical | objective | claimed | matches | violations |
|---|---|---|---|---|---|---|---|
| valid | 整数 | 摘要 | 摘要 | 整数 | 整数 | 布尔 | 空 |
| infeasible | 整数 | 摘要 | 摘要 | null | 整数 | null | ≥1，代码 C* / B* / V* |
| invalid_format | 整数 | 摘要 | 摘要或 null | null | 任意 | null | ≥1，代码 S.* |
| resource_limit | 整数 | 摘要 | null | null | null | null | ≥1，代码 R.* |
| no_submission | null | null | null | null | null | null | 空 |

- 签名覆盖 `jcs(verdict 去掉 receipt.sig)`，**因此 `alg`、`key_id`、`signer` 都在被签的字节里**。验签方用受信的 key_id → signer 映射核对。样例中的密钥 `demo-key-not-secret` 是公开的。
- 签发前必须核对：时间表中的 `instance`/`rules` 与 manifest 一致；valid 必须对应一张 `accepted` 收据。

### 7.2 selection@2：每个 attempt 一份（v3.1）
- 字段：`rule`、`close`（该 attempt 的 `attempt-close@1` 摘要）、`candidates`（每个被接受候选的序号、判定摘要、状态、目标值）、`outcome`、`selected_seq`。
- `outcome ∈ {selected, no_valid_candidate, no_submission, infra_failure}`：
  - `no_valid_candidate`："收到了候选，但都不可行"；
  - `no_submission`："一个被接受的候选都没有"；
  - `infra_failure`：冻结确认超出了容差，**整个 attempt 不计分**。
- `selected_seq` 与 outcome 的一致性由 schema 强制。**跨记录一致性由选取校验负责**（`ding_m0_ref.check_selection`）：用同一组收据和判定重新推导一遍，结果必须与记录逐字段相同。R8 的 `unbound-selected-seq`（`selected_seq = 999`）能通过 schema，但会被这一步拦下。
- **绑定校验在选胜之前**（v3.1.1，`ding_m0_ref.bind_verdicts`）：每张 `accepted` 收据恰好对应一份判定，`run_id`、`attempt`、`candidate_seq`、`schedule_raw`（= 收据的 `raw_sha256`）逐项一致；若指定了 manifest、checker，也必须一致。缺失、多余、错接、同一判定挂在多个序号下，都报 S.binding，选取器**不产出任何结果**。只重新执行选取算法，查不出"输入本身被错接"，所以绑定校验必不可少。

### 7.3 expect@2：golden 的精确预期
`stage = registration` 时给出 `registration_errors`；`stage = judge` 时给出 `status`、`objective`、`objective_matches_claim` 和 `violations_exact`（code、refs、resource、window **全部精确匹配**，不比较顺序和 message）。

## 8. 运行身份、runspec@4、展开与准入
- **规格摘要** = digest(runspec 去掉 `idempotency_key`)，包含 package、rules、实例列表、artifact（bundle、entry、resources）、params、seeds、design、protocol、budget。
- **派生摘要** = digest({spec: 规格摘要, instance: 实例摘要, seed: 种子})；**子运行 ID** = `r-` + 派生摘要的前 32 位十六进制。短 ID 只用于展示和定位，**账本保存完整的派生摘要**。预算、包、协议或资源中任何一项不同，ID 就不同；幂等键不影响 ID（实测：预算 60 和 600 得到不同的 ID）。
- 账本中的唯一键：判定为 (run_id, attempt, candidate_seq, checker)；收据为 (run_id, attempt, capture_id)。
- `budget.counted_phases` 非空且必须包含 `solve`；`total_wall_seconds` 是独立的总墙钟，包含装载和预热，必填。
- `protocol` 包含：`max_candidates`、`min_interval_ms`、`max_candidate_bytes`、`max_total_candidate_bytes`、`max_rejections`，以及 v3.1 新增的 **`close_tolerance_ms`**（冻结确认的预登记容差，≤ 10 s）。所以 runspec 升为 @4。
- **展开**（`ding_m0_ref.expand`）：父作业按实例 × 种子交叉展开之前，先检查每个实例都已注册（P.instance_unregistered），并且 `max_candidate_bytes` ≥ 该实例的字节上界（§11）。不满足就报 **P.protocol_bytes，整个父作业被拒**。这样，实验配置不当不会被记成算法失败（R8 的 `tiny-protocol-budget`）。
- **准入**（`ding_m0_ref.admit`）：
  - 同一幂等键对应不同规格摘要，报 P.idempotency_conflict；
  - 子运行 ID 已存在且派生摘要相同，**复用**已有运行，不重复执行（例如换一个幂等键提交同一规格）；
  - 子运行 ID 已存在但派生摘要不同，报 P.run_id_collision，并拒绝整个父作业。
  - P.* 是作业层面的错误，不会产生判定。

## 9. 提交协议（v3.1：收件状态机）
### 9.1 公平口径：以确认冻结为资格边界
- **边界 F** = Runner **确认**整个进程树已停止的时刻：截止时由 cgroup freezer 冻结并确认，或确认进程树已全部退出。F 之前已经完整写出的候选都有资格。
- 截止关闭（`kind = deadline`）时，要求 F − D ≤ `close_tolerance_ms`（D 为名义截止时刻，容差预登记在 runspec 中）。超出容差，整个 attempt 记为 **infra_failure，不计分**。
- **容差只取自冻结的 runspec**（v3.1.1）。关闭记录中的 `tolerance_ms` 由 runspec 派生；触发输入里如果也带了这个值且与 runspec 不同，报 R.close_tolerance_conflict。
- **时钟因果**：确认时刻 ≥ 请求时刻，否则报 R.close_inverted；按截止关闭时，请求时刻 ≥ D，否则报 R.close_premature。出现任何一项，`within_tolerance = false`，整个 attempt 不计分。
- 退出关闭（`kind = exit`）时，要求退出在 D 之前被观察到，且 F ≤ D。
- **本口径不宣称"严格在 D 之前"**。R8 的 `delayed-freeze` 两条历史（文件在 D−2 或 D+4 写完，冻结确认于 D+8）在受信事件上完全相同，因此按定义得到相同结果；冻结的请求时刻、确认时刻和 `snapshot_id` 都记入 `attempt-close@1`，供审计。

### 9.2 事件与顺序
- 求解器先写临时名，再原子重命名为 `/output/candidates/<名>.json`（anytime）或 `/output/solution.json`（oneshot）；以 `.` 开头或以 `.tmp` 结尾的文件不处理。
- Runner 产生两类**捕获事件**，每个事件有唯一的 `capture_id`：
  - `live_capture`：收件开放期间，Runner 把完整字节复制进 L0 并落盘完成，`captured_at` 为完成时刻，必须早于关闭请求时刻。否则是 Runner 错误（R.capture_after_close），不签收据；
  - `snapshot`：关闭时扫描输出目录，捕获在边界 F 已存在、但尚未被实时捕获的完整文件，`captured_at = F`。
- **处理顺序**：实时事件按 (captured_at, capture_id)，然后快照事件按 (文件名, capture_id)。**文件名按字节序排序，不受目录遍历顺序影响**（向量 `last-slot-snapshot-order` 及其输入逆序版本）。
- 关闭的步骤：先关闭实时收件，再按上述顺序摄入同一份快照，最后写 `attempt-close@1`，关闭 attempt。
- **重放**：重启后再次出现同一个 `capture_id`，不产生新收据（幂等键是 capture_id）。用户**重新提交**相同内容，是一个新的捕获事件，按下面的规则处理。
- **捕获 ID 冲突**（v3.1.1）：同一 `capture_id` 再次出现但事件内容（basis、file、captured_at、complete、bytes、bytes_read、raw_sha256）不同，说明受信生产者出了错，报 R.capture_id_conflict。以第一次为准，不分配新 seq，也不当作新候选。

### 9.3 状态判定（按优先级，第一条命中即定）
1. 读不完整 → `unreadable`（不填摘要和字节数，只记 `bytes_read`）
2. 字节数 > `max_candidate_bytes` → `oversize`（不填摘要）
3. 摘要与某个**已接受**候选相同 → `duplicate`（`duplicate_of_seq` 指向它）。**去重只针对已接受的内容**：被限频或超配额拒收过的内容，之后在合法时窗再交，仍可被接受（向量 `rate-limited-then-resubmitted`）
4. 实时事件且距上一个**已接受**候选的捕获时刻 < `min_interval_ms` → `rate_limited`（快照事件不受限频约束）
5. 已接受数 ≥ `max_candidates`，或已接受字节 + 本件 > `max_total_candidate_bytes` → `over_quota`（**配额只计已接受的候选**）
6. 否则 → `accepted`

- 每份收据按处理顺序获得递增的 `seq`。
- 拒收（1–5）累计超过 `max_rejections` 后不再签收据，只在 `attempt-close@1` 中记录 `rejections_total` 与 `rejections_recorded`。

### 9.4 选取
只在 `within_tolerance = true` 时进行，候选只取 `accepted` 的收据。
- `best_valid_before_deadline`（默认）：在 valid 的候选中取裁判重算目标值最小的，平局取 seq 小的；
- `last_valid_before_deadline`：取 valid 候选中 seq 最大的。

后到的非法候选不会抹掉之前的有效候选。结果写入 `selection@2`，并且必须能通过 §7.2 的选取校验。

### 9.5 保留
签署之前，保留全部被接受候选的字节和所有收据。签署之后按预登记的策略压缩；但凡要发表"最优值随时间变化"的曲线，曲线上每个点对应的候选**字节**都必须保留，只留收据无法重新验证可行性。

## 10. 规范化、摘要与签名
### 10.1 严格解析（`ding_m0_ref.strict_loads`）
UTF-8，不带 BOM；拒绝非法 UTF-8 字节、重复键（**含转义后才相同的键**：例如一个键直接写成字母 a，另一个键用 Unicode 转义序列写出同一个字母，见向量 `reject-dupkey-escaped`）、NaN / Infinity、非整数数值词法（`1.0`、`1e0`）、`-0`、超出 ±(2⁵³−1) 的整数，以及**任何字符串（键和值，包括人读的 message）中的孤立代理项**（向量 `reject-lone-surrogate`）。合法的转义代理对（例如 U+1F600 的一对高低代理转义，见向量 `ok-surrogate-pair`）会被解码成一个字符，允许。

### 10.2 ID
`^[A-Za-z][A-Za-z0-9_.-]{0,63}(?![\s\S])`。用 `(?![\s\S])` 表示"字符串真正结束"：在 Python 的 `re` 里，`$` 会匹配末尾换行之前的位置，这正是 R7 中 `"demo\n"` 能通过 schema 的原因。所有正则都改用这种写法。

### 10.3 摘要
- 对象摘要 = `sha256:` + SHA-256(JCS(对象))。每个对象都带 `schema` 字段，起哈希域分隔的作用。签名时只去掉 `receipt.sig`。
- 在 M0 的取值域（整数、ASCII ID、不含孤立代理项的 UTF-8 文本）内，JCS 等价于"键排序 + 紧凑分隔 + 非 ASCII 字符原样输出"。**前提是先经过严格解析**：任意输入用某种语言默认的"排序输出"，并不等于 JCS。
- 时间表有两个摘要：`schedule_raw` 是对**原样收到的完整字节**取 SHA-256；`schedule_canonical` 是先按语义排序（规则同 v2：搬运按 (start, end, id)、加工按 (start, end, op)、批按 (start, id)、批的 ops / virtual 按字典序、virtual_units 按 id），再取 JCS 的 SHA-256。

### 10.4 向量（`examples/canon-vectors.json`，共 17 个）
- 接受 6 个：普通对象、键顺序不同、带空白（原始摘要不同，JCS 摘要相同）、安全整数上界、合法转义代理对、UTF-8 中文文本。
- 拒绝 10 个：浮点、指数、-0、安全上界 + 1、重复键、转义后重复的键、BOM、NaN、孤立代理项、非法 UTF-8。
- 另有一对时间表：原始字节不同，规范摘要相同。

每个被接受的向量都同时给出 `raw_sha256` 和 `jcs_sha256`。

## 11. 资源上限
- 设 L = 路线工序总数，B = 批机上的工序数，J = 作业数，A = 实际非空批数（≤ B）。合法时间表中：加工记录 = L；批数 ≤ B；虚拟件数 ≤ B；搬运数 T = route + unblock + 虚拟件搬运。其中 route ≤ L；每次非缓冲访问之后至多一次 unblock，所以 unblock ≤ L；每批至多一个虚拟件，每个虚拟件至多两次搬运，合计 ≤ 2B。因此 **T ≤ 2L + 2B**（若不允许末道 unblock，可以收紧到 L + (L − J) + 2A）。
- **记录上界** = (2L + 2B) + L + B + B = **3L + 4B**。附录 A：3×41 + 4×1 = 127 条记录。
- **字节上界** = 512 B × (3L + 4B) + 64 KiB。附录 A 为 130,560 B，即 127.5 KiB。这是准入预算，不是编码长度的证明；附录 A 的实际时间表只有 5.9 KiB。
- **生效上限** = min(字节上界, `protocol.max_candidate_bytes`, 32 MiB)，作用于原始字节。字节上界超过 32 MiB 的实例在注册时拒收（I.too_large）。
- **更正（v3.1）**：v3.0 写过"已注册的实例，其合法解一定能被提交"，这**不成立**，因为运行规格可以把 `max_candidate_bytes` 设得比实际解还小（R8 实测：附录 A 加上 1 KiB 的上限，合法解在阶段 0 就会被拒）。现在的保证是：**通过展开检查（§8）的父作业**，每个实例的字节上界都 ≤ `max_candidate_bytes`，此时 R.bytes 只可能由真正失控的输出触发。
- **字节预算不是语义证明**（v3.1.1）：512 B/记录 是工程上的准入预算。语义合法的 JSON 如果带了大量空白之类的表示开销，仍可能超出原始字节上限；此时报 R.bytes 即可，**不能据此断言时间表不合法**。
- 判定顺序见 §3.1：先字节，再解析和深度，再 schema（含固定的 `maxItems`），最后数量。

## 12. 求解器 I/O 契约（重新列出）
| 项 | 约定 |
|---|---|
| 输入（只读） | `/input/instance.json`、`/input/rules.json`、`/input/params.json`（`{"params": {…}, "seed": <整数>, "run_id": "…", "wall_seconds": <整数>}`）、`/input/resources/<path>`（按 `artifact.resources` 的摘要供给） |
| 工作目录 | `/work`，可写，每个子运行结束后清空 |
| 输出 | oneshot：`/output/solution.json`；anytime：`/output/candidates/<唯一名>.json`（先写临时名，再原子重命名）；`/output/progress.jsonl` 只是遥测 |
| 入口 | `artifact.entry` 是 **argv 数组**，在 `/work` 中直接执行，**不经过 shell** |
| 资源路径 | 相对路径，各段不以 `.` 开头，不含 `..`，不以 `/` 开头，最多 16 段，路径不重复 |
| 网络 | 无 |
| 退出码 | 0 = 正常结束；非 0 = 崩溃。结局记在运行记录里，**不影响已收下的有资格候选** |
| 日志 | stdout / stderr 有大小上限，只用于诊断 |

## 13. 来源标注 provenance@2
与 v2 相同，只在受信的 fixture 中出现；ID 正则同步更新。附录 A 的 per_trip 版本，41 道工序中只有前 12 道标 `reported`，其余标 `constructed` 并注明差值。

## 14. 大小与保留
沿用 v2 §13 的修正：单位用 KiB；实测附录 A 时间表 6,037 B；正式运行单独列账；anytime 候选按 §9.5 保留。

## 15. 文件清单与验证结果
运行（任一带 jsonschema 的 Python；整个 `schema-v3/` 目录自成一体，不再依赖 `codex-scratch/`）：
```
python -IB make_schemas.py && python -IB build_examples.py && python -IB negative_tests.py
```
v3.1 结果（三个脚本退出码均为 0）：
- **33 个判定样例，全部与手写的精确预期一致**：
  - 自有 15 个：附录 A ×2、G11 ×3、错误自报、零缓冲、circle 边界、无法配平、批内 p 不等、需要末道 unblock、无需搬运、事件超限、浮点解析，以及 v3.1 新增的"同一作业两次进同一批"；
  - R7 的 11 个：touching / same-tick / zero-self-route / terminal-unblock / batch-too-early / virtual-in-two-batches / borrowed-route / missing-route / ambiguous-lot-id / wrong-claim / initial-overflow；
  - R8 的 7 个，按原样载入、不重算摘要：unblock-between-batches（**v3.1 修正后为 valid 23**）/ terminal-unblock-batch / batch-no-inbound / triple-holder / triple-holder-permuted / same-machine-unblock-shuffled / wrong-digest-and-overlaps。
  - 修正批机释放规则后，原来的 25 个样例结论**全部不变**。
- **完整链路**（`runtime/chain/`）：6 个捕获事件，含一次重启重放 → 5 份收据（接受 / 重复 / 接受 / 限频 / 快照接受）→ 3 份签名判定（不可行 / 24 / 24）→ 选取 seq 3（两个 24 并列，取 seq 小的）。全部通过 schema、收据语义检查、选取校验和验签。R8 的 `unbound-selected-seq` 移植到这条链路上能通过 schema，但被选取校验拦下。 v3.1.1 起，链路目录自包含：带有三份被接受候选的原始字节（`candidates/`，按摘要前缀命名）、实例、规则、协议、关闭输入和 demo manifest，判定绑定的就是这份 manifest 的摘要。
- **14 个协议向量**（`protocol-vectors.json`）全部符合手写预期：
  - v3.1 的 9 个：延迟冻结 ×3（D−2 和 D+4 两条历史结果相同；超出容差的记 infra_failure）、重复与配额冲突（含重放）、限频后重交、快照的最后一个名额（正序输入和逆序输入结果相同）、关闭后的实时捕获、拒收上限；
  - v3.1.1 新增 5 个：同一时刻的多个事件加拒收上限与重放（R9 建议的第十个，总拒收 3、记录 2）、容差冲突、时钟倒置、提前关闭、捕获 ID 冲突。
- **R9 错接判定**：seq 3 错接到已签名的 verdict-1，选取器报 S.binding，不产出赢家；正确接线时选 seq 3，last 规则选 seq 5。
- **展开与准入**：预算 60 / 600 得到不同的 ID；R8 的 `tiny-protocol-budget` 在展开时被拒（P.protocol_bytes）；换幂等键提交同一规格，复用 3 个运行；同一幂等键对应不同规格，报 P.idempotency_conflict；人为制造短 ID 冲突，报 P.run_id_collision。
- 17 个规范化向量符合预期。
- **46 项反例全部被拒收或标出**：37 个 schema 级反例；R7/R8 的 valid-without-candidate、valid-without-submission、newline-id 和两个 empty-counted-phases；lone-surrogate 被严格解析器拒收；关闭后的实时捕获、快照时刻不符、读取不完整，由跨记录检查标出。

**R7 攻击在 v3 下的结论**（其中 4 个与 R7 探针的结果不同，均出于 v3 有意做出的规则选择）：
| 攻击 | R7 探针 | v3 | 原因 |
|---|---|---|---|
| zero-self-route | infeasible（C6） | invalid_format（S.route_extra + S.self_transport） | 同机连续工序不需要搬运，自环被禁止，属于静态错误 |
| terminal-unblock | infeasible（C2.unblock） | valid（3） | v3 允许末道之后 unblock |
| virtual-in-two-batches | infeasible（V.reuse 等） | invalid_format（S.virtual_membership） | 成员关系属于静态结构 |
| borrowed-route | invalid_format（S.ref） | invalid_format（S.owner） | 新增了所有权代码 |

其余 7 个的判定状态与 R7 探针一致；其中 missing-route 的代码由 S.coverage 细化为 S.route_missing。

## 16. 冻结条件（v3.1.1，请 Codex 签字）
R9 已经确认：33/33 判定样例一致、原有 9/9 协议向量一致、完整链路逐字段一致、运行身份和准入正确。v3.1.1 只需复验以下三处：
1. 33/33 保持不变。
2. 14 个正式协议向量独立跑到 **14/14**；容差冲突、时钟倒置、提前关闭都不能得到有效评分（`within_tolerance = false`）。
3. 把已签名判定挂错序号，必须在选胜前被拒（S.binding）；正常链路仍选 seq 3，last 规则仍选 seq 5。

通过后，v3.1.1 冻结为 **M0 互操作基线**，迁入新仓库。生产裁判、Runner 和签名服务在 M0 中另行实现和验收。

M1 的扩展（部分载荷、共载、空载计时、释放时间、其他计时模式、Taillard 原生包、学习型方法的资源）都要发新的规则版本，并重新推导 §11 的上界。
