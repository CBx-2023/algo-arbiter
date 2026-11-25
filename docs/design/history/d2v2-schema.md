# D2 v2 · 输入输出 schema 第二版（按 Codex R6 修订）

作者：Claude（协调）。依据：`r6-codex.md`、`codex-scratch/schema-test/`。上一版 `d2-size-schema-claude.md` 作废，只保留为历史。
**本版有可执行产物**：`schema-v2/schemas/`（8 份 Draft 2020-12 JSON Schema）、`schema-v2/examples/`（6 组 golden 样例、3 个运行期样本和规范化测试向量）、`schema-v2/build_examples.py`（生成并校验以上所有文件）。
**本版不包含**：通用裁判。样例的预期判定沿用附录 A 甘特图的计算逻辑和 Codex R6 探针的结果，M0 的裁判实现后必须重新推出一遍。

---

## 0. 修改对照（Codex R6 → v2）
| Codex 意见 | 级别 | v2 的处理 | 位置 |
|---|---|---|---|
| `load` 计量单位不明，同一 JSON 可能有两个成绩 | 必须 | M0 只支持**整件原子搬运**：每次搬运恰好一个 lot（一个真实作业的全部管数，或一个虚拟单位），不共载、不部分到达。`load` 数组改为单个 `lot` 字段 | §2.2、§6 |
| 虚拟件的生命周期没有规定 | 必须 | 规定供应点 `SUPPLY`、不占缓冲区、一个虚拟件只服务一批、需要几个由裁判按布局推算、出批规则二选一 | §2.7 |
| 工序和搬运的关联靠猜 | 必须 | 每次搬运都有 `id` 和 `purpose`；按 purpose 必带关联字段：`route→op`、`unblock→after_op`、`balance_in/out→batch`；批成员改为引用 op | §6 |
| 状态转移、半开区间、同 tick 次序、零时长工序、末道工序后的位置 | 必须 | §2 的状态模型逐条写死 | §2 |
| 式（2）–（14）落成可判条款 | 必须 | §3 的条款表，每条有代码、谓词和引用类型 | §3 |
| §4.3 示例自相矛盾（B1 成员 J4/J6，实例只有 J1） | 必须 | 示例全部由脚本生成，并互相校验摘要 | `examples/` |
| 布局谓词与物理容量混在一起；`capacity_check` 选项可能让超载合法 | 必须 | 实例只放物理属性（容量、布局 cross/circle）；规则放谓词；物理容量**永远**按实际装入量检查，删去 `capacity_check` | §4、§5 |
| `end_at_buffer` 与完成定义冲突 | 必须 | M0 不设这个开关：完成 = 实例路线中最后一道工序结束；附录 A 的回 M0 工序照常计入，不会重复计 | §2.8 |
| 枚举名不统一，未知值不能回落 | 必须 | 统一为 `transport_time: per_trip / per_unit_at_batch`；所有规则字段都用 `const`/`enum`，未知值在载入时报 `unsupported` | §5 |
| `provenance` 不能由求解器自封 | 必须 | 从时间表中删除；来源标注移到受信的 fixture 旁注 `provenance@1`，逐项标注 | §12 |
| 运行单位不明（实例 × 种子是交叉还是配对，预算对谁生效） | 必须 | 父作业展开为子运行（交叉积），预算按子运行计，并登记哪些阶段计费 | §8 |
| 判定没有绑定 manifest / attempt；失败类型混在 `feasible=false` 里 | 必须 | `status` 六种取值；绑定 manifest、attempt、候选序号、原始摘要和规范摘要；回执写明签名范围 | §7 |
| anytime 协议是最大缺口 | 必须 | 候选以原子重命名提交，由受信 Runner 立即复制并签发带时间的收据；只认截止前的收据；后到的非法候选不会抹掉之前的有效候选 | §9 |
| 规范化：集合排序、数值词法、Unicode、哈希域 | 必须 | 严格解析（拒绝 1.0、1e0、-0、重复键、BOM、NaN）+ JCS；时间表同时保留原始摘要和规范摘要；附测试向量 | §10 |
| "4×工序数" 上限没有依据 | 必须 | 改为由实例推出的**可证明上界** E_max；超限报 `resource_limit`，与不可行分开 | §11 |
| 大小估算单位、依据和缺项 | 建议 | 改为 KiB；按对象分类列账；补上正式运行和 anytime 候选的存储 | §13 |
| 只存最终解不足以复核 anytime | 建议 | 判定定稿前保留全部被接受的候选和收据；之后按预登记策略压缩 | §9.4 |
| 正式 schema 需要 `$id`、方言、未知字段策略、可运行的正反例 | 建议 | 全部具备：`additionalProperties: false`；6 组 golden 正反例 + 12 个负向测试 | §14 |

---

## 1. 范围：M0 语义子集 `ding-m0`
**支持**：单机械臂；整件原子搬运；搬运时间按 `per_trip`（每段计一次）或 `per_unit_at_batch`（进出批机时乘以 lot 的管数）；空载不计时；所有真实作业 t=0 时在缓冲区；离散机零缓冲；一台或多台批机，布局为 cross 或 circle；虚拟配平单位按需供应，出批规则为 `none` 或 `trip_to_supply`；目标为真实作业的 makespan。
**不支持**（载入时报 `unsupported`，到 M1 再按新规则版本加入）：部分载荷 / 逐管事件、共载、空载计时（需要机械臂位置和空驶事件）、作业释放时间、多台机械臂、回缓冲作为完成条件、其他目标。

## 2. 时间与状态模型（规范性）
### 2.1 时间
时间是整数 tick（`time_unit` 固定为 `0.1min`），所有区间都是**半开区间** [start, end)。相邻区间（前一个的 end 等于后一个的 start）不算重叠。零长度区间 [t, t) 只用于停留时间为 0 的缓冲区工序。

### 2.2 lot 与位置
- **lot**：搬运和占位的最小单位。每个真实作业是一个 lot（整件携带它的全部 `qty` 管）；每个虚拟配平单位是一个 lot（qty = 1）。
- **位置**：实例中的机器 ID，或保留名 `SUPPLY`（虚拟件供应点；机器 ID 不得使用这个名字）。lot 在搬运途中**不占任何位置**。
- **初始位置**：真实 lot 在 t=0 时都在缓冲区；虚拟 lot 在 `SUPPLY`。
- **路径连续**：每个 lot 的搬运按时间排列后，每次搬运的 `from` 必须等于它当时所在的位置。

### 2.3 机械臂
所有搬运两两不重叠（C3）。空载不计时：两次搬运之间，机械臂位置没有约束。一次搬运只运一个 lot。搬运时长：`per_trip` 时为 TT[from][to]；`per_unit_at_batch` 时，若 from 或 to 是批机，则为 TT × lot.qty，否则为 TT。`SUPPLY` 按缓冲区的位置查 TT。

### 2.4 缓冲区（实例中 `kind=buffer` 的机器，即 M0）
只计真实 lot。lot 在缓冲区的时段 = [到达搬运的 end，离开搬运的 start)，初始在缓冲区的 lot 从 0 算起。任一时刻在缓冲区的 lot 数 ≤ `capacity_lots`（C0）。

### 2.5 离散机（零缓冲）
一个 lot 对离散机 m 的一次访问，**预留区间** = [驶向 m 的搬运的 start，离开 m 的搬运的 end)。如果之后不再离开（路线终点在 m），则预留到 +∞。同一台离散机上的预留区间两两不重叠（C4）。这正是论文式（4）的含义："当一个作业开始驶向 Mk 时，Mk 上的前一个作业必须已被运走"，所以只比较加工区间是不够的（见 `zero-buffer-blocked` 样例）。

### 2.6 批机
- 一批 b 在批机 M 上的**占用区间** = [所有成员（真实 + 虚拟）驶向 M 的搬运中最早的 start，**释放时刻**)。释放时刻 = 所有真实成员离开 M 的搬运中最晚的 end，以及（`trip_to_supply` 时）虚拟成员离开 M 的搬运的 end，两者取较晚者；在 `none` 规则下，虚拟成员在批结束时直接消失。某个真实成员如果再也不离开，则释放时刻为 +∞。
- 同一批机上，各批的占用区间两两不重叠（C5）。
- 批开始时刻 ≥ 每个成员的到达时刻（C9）；批时长**严格等于**成员工序中最大的 p（C10）；每个成员工序的加工区间都等于批的区间。
- 物理容量：实际装入的总管数（真实 + 虚拟）≤ 容量（C13）。

### 2.7 虚拟配平单位的生命周期
- **需要几个由裁判推算**，提交方声明了也不算数：设批内真实管数为 r，布局谓词为 P（§5）。若 P(r) 成立，则必须有 0 个虚拟件；否则若 P(r+1) 成立且 r+1 ≤ 容量，则必须恰好 1 个；否则这一批无法配平（B.balance）。
- 每个虚拟件只服务一批（`reuse: false`），有且只有一次 `balance_in`（`SUPPLY → 批机`，end ≤ 批开始）。
- `unload: none`：批结束时虚拟件消失，**不允许**出现 `balance_out`。`unload: trip_to_supply`：必须恰好一次 `balance_out`（`批机 → SUPPLY`，start ≥ 批结束），它的 end 参与批机释放。中间批和末批的规则相同；虚拟件的事件都不计入目标。

### 2.8 工序、完成与目标
- 离散机和缓冲区的工序：开始 ≥ 到达（允许等待，C7），时长严格等于 p（C8）；缓冲区工序的 p 必须为 0。
- 路线先后：第 k 道工序的 route 搬运，start ≥ 第 k−1 道工序加工的 end（C2）。第 1 道工序的 route 搬运从缓冲区出发。
- `unblock` 搬运：只能从非缓冲区的机器运到缓冲区，start ≥ 该处工序加工的 end，并且发生在下一道 route 搬运之前；之后下一道 route 搬运从缓冲区出发。
- **作业完成** = 其路线中最后一道工序加工的 end（附录 A 的最后一道是回 M0、p=0 的工序，自然计入）。**makespan** = 所有真实作业完成时刻的最大值（式 1）。工序完成后，lot 仍然占着所在的机器，直到被运走。

## 3. 可判条款（每条违反都用这个代码报告）
| 代码 | 论文 | 判定谓词（违反条件） | 引用类型 |
|---|---|---|---|
| S.parse | — | 不满足 §10 的严格解析 | — |
| S.schema | — | 不满足 JSON Schema | — |
| S.ref | — | 引用的 op / batch / lot / 机器不存在；`instance`/`rules` 摘要与载入的对象不一致 | 被引用对象 |
| S.dup_id | — | 搬运 ID、批 ID、虚拟件 ID 重复 | 重复对象 |
| S.coverage | (12) | 每道 op 不是恰好一条加工记录；route 搬运不是每道 op 恰好一次；批机上的 op 不是恰好属于一批；op 所在机器与批机不符 | op、batch |
| I.* | — | 实例载入检查（§4.2） | — |
| U.profile | — | 规则不是 `ding-m0`，或含 M0 不支持的值 | — |
| R.events / R.bytes / R.depth | — | 超出 §11 的资源上限（报 `resource_limit`，**不算不可行**） | — |
| C0.buffer_capacity | §3.1 | 任一时刻缓冲区内的真实 lot 数 > `capacity_lots` | lot、窗口 |
| C2.route_order | (2) | route 搬运早于上一道工序加工结束就出发 | transport、op |
| C2.path | (2)(6) | 搬运的 from 不是 lot 当时所在的位置；route 搬运的 to 不是该 op 的机器 | transport |
| C2.unblock | Alg.1 | unblock 不是从非缓冲区机器运往缓冲区，或在加工结束前出发 | transport、op |
| C3.robot_overlap | (3) | 两次搬运在时间上重叠 | 两个 transport，窗口 |
| C6.transport_time | (6) | 搬运时长 ≠ 规则算出的时长 | transport |
| C4.zero_buffer | (4) | 同一离散机上两段预留区间重叠 | 两个 transport，机器，窗口 |
| C5.batch_release | (5) | 同一批机上两批的占用区间重叠 | 两个 batch（或 batch + transport），机器 |
| C7.wait_for_arrival | (7) | 工序在 lot 到达前开始 | process、transport |
| C8.process_duration | (8) | 非批工序时长 ≠ p；缓冲区工序 p ≠ 0 | process |
| C9.batch_sync | (9)(11) | 批开始早于某成员到达；成员工序的加工区间 ≠ 批区间 | batch、transport / process |
| C10.batch_duration | (10) | 批时长 ≠ 成员 p 的最大值 | batch |
| C12.assignment | (12)(14) | 批为空、批机与 op 不符、op 属于两批 | batch、op |
| C13.capacity | (13) | 实际装入的总管数 > 容量 | batch |
| B.balance | §5.2/§5.4 | 装入总量不满足布局谓词，或虚拟件个数 ≠ 裁判推算的个数 | batch |
| V.supply_missing / V.unload_missing / V.unload_forbidden / V.reuse | §4.3 | 违反 §2.7 的生命周期 | virtual、batch |

- 自报目标值与重算值不一致，不算违反：判定为 `valid`，同时 `objective_matches_claim = false`。
- `message` 是给人读的说明，不具规范效力；机器只依据 `code`、`resource`、`window`、类型化的 `refs` 做断言。

## 4. instance@2（`schemas/instance-v2.schema.json`）
### 4.1 字段
`schema` · `time_unit`（固定为 `0.1min`）· `machines[]`（`buffer`: `capacity_lots`；`discrete`；`batch`: `capacity`、`layout ∈ {cross, circle}`）· `robot`（`id`、`home`）· `transport`（`order` 与 `matrix`，`order` 规定矩阵行列对应的机器）· `jobs[]`（`id`、`qty`、`route[]`：`id`、`machine`、`p`）。
**只放输入语义和物理属性**，不放种子、分区和自身摘要，这些放在 catalog。`capacity_lots` 是设备属性，生成器按论文设为 n。

### 4.2 载入检查（I.*，`build_examples.py` 已实现）
I.unique_ids（机器、作业、op 的 ID 全局唯一）· I.one_buffer · I.reserved_id（不得用 `SUPPLY`）· I.order_bijection（order 与机器集合一一对应）· I.matrix_shape · I.diag_zero · I.robot_home（home 必须是缓冲区）· I.op_machine_known · I.buffer_op_p0 · I.qty_fits_batch（作业管数 ≤ 它要进的批机的容量）· I.initial_buffer（作业数 ≤ `capacity_lots`）。

## 5. rules@2（`schemas/rules-v2.schema.json`）
除 `id` 外，M0 只有两个可选项：`transport_time ∈ {per_trip, per_unit_at_batch}` 和 `batch.virtual.unload ∈ {none, trip_to_supply}`，其余字段都是 `const`，逐条对应 §2 的语义。规则改名或加新值只能通过**新的规则版本**，未知值一律报 `unsupported`，不回落到默认值。
布局谓词 `ding2024_layout`：cross → 装入总量为偶数；circle → 装入总量 ∉ {1, c−1}。
DESIGN v1.0 §6.2 中 G6 的四种模式（`none / enter_bpm_by_q / enter_exit_bpm_by_q / all_by_q`），在 M0 中对应关系为：`none ≡ per_trip`，`enter_exit_bpm_by_q ≡ per_unit_at_batch`；其余两种到 M1 再按新版本加入。

## 6. schedule@2（`schemas/schedule-v2.schema.json`）——求解器的输出
```json
{
  "schema": "fsp-bpm-lb-t/schedule@2",
  "instance": "sha256:…", "rules": "sha256:…",
  "transports": [
    {"id": "T13", "lot": "J1", "from": "M0", "to": "M8", "start": 157, "end": 178, "purpose": "route", "op": "J1.13"},
    {"id": "T14", "lot": "V1", "from": "SUPPLY", "to": "M8", "start": 178, "end": 185, "purpose": "balance_in", "batch": "B1"}
  ],
  "processes": [{"op": "J1.13", "start": 185, "end": 335, "batch": "B1"}],
  "batches": [{"id": "B1", "machine": "M8", "ops": ["J1.13"], "virtual": ["V1"], "start": 185, "end": 335}],
  "virtual_units": [{"id": "V1", "qty": 1, "batch": "B1"}],
  "claimed_objective": 760
}
```
- `purpose` 与关联字段由 schema 的 `oneOf` 强制：`route` 必带 `op`、`unblock` 必带 `after_op`、`balance_in` / `balance_out` 必带 `batch`。
- 批成员引用 **op**，不引用作业。
- 加工记录以 `op` 为标识（每道 op 恰好一条），包括停留时间为 0 的缓冲区工序。
- 没有 `provenance` 字段（§12）。

## 7. verdict@2 与 expect@1
### 7.1 verdict@2（`schemas/verdict-v2.schema.json`），只能由裁判签发
| `status` | 含义 |
|---|---|
| `valid` | 可行；`objective` 为重算值，`violations` 为空 |
| `infeasible` | 有 C* / B* / V* 违反；`objective` 为 null |
| `invalid_format` | S.*（解析、schema、引用、覆盖） |
| `unsupported` | U.*（规则组合不在裁判的支持范围内） |
| `resource_limit` | R.*（超出上限） |
| `no_submission` | 截止前没有被接受的候选 |

- **绑定**：`run_id`、`attempt`、`candidate_seq`、`manifest`、`instance`、`rules`、`checker`、`schedule_raw`（收到的字节）、`schedule_canonical`（§10）。签发前裁判要核对：时间表中的 `instance`/`rules` 与受信 manifest 一致。
- **回执**：`alg = HMAC-SHA256`，`covers = jcs(verdict minus receipt)`，`key_id`、`signer` 必填。样例使用公开的演示密钥 `demo-key-not-secret`，**不具任何保密性**。
- **运行结局不写在判定里**：超时、OOM、崩溃、被预算终止、基础设施失败、取消，记录在运行记录中（§8）；"超时但已有截止前的有效候选"由 §9 的选取规则处理。

### 7.2 expect@1（`schemas/expect-v1.schema.json`），golden 的预期
`status`、`objective`、`violations_include[]`（`code` + 类型化 `refs`，可加 `resource`、`window`）。裁判的输出必须**包含**这些违反项，可以多报。

## 8. 运行：runspec@2 与子运行（`schemas/runspec-v2.schema.json`）
- 父作业：`instances[] × seeds[]` **交叉展开**（M0 只支持 `design: cross`），子运行 = (instance, rules, artifact, params, seed, protocol)。`run_id` 由这 6 项的摘要派生。
- 预算 `scope = per_child_run`；`counted_phases ⊆ {load, warmup, solve}`，必须预登记。裁判计算不计入求解预算。
- `artifact.resources[]`：权重等只读资源按内容摘要供给，为学习型方法预留，不依赖网络。
- `params`：只允许整数、布尔、字符串。需要小数时写成十进制字符串，例如 `"0.80"`。
- 每个 attempt 单独记录：manifest 摘要、绝对截止时间、资源计量、结局（`completed / timeout / oom / crashed / killed_budget / infra_failure / cancelled`）、所有候选收据。同一个幂等键配不同规格，报冲突。

## 9. 提交协议
### 9.1 oneshot
求解器写 `/output/solution.json` 后退出。Runner 在进程退出时（或截止时终止进程后）**读取一次**，签发收据。
### 9.2 anytime
- 求解器先写临时文件，再**原子重命名**为 `/output/candidates/<seq>.json`（seq 从 1 递增）。
- 受信 Runner 在容器外监视这个目录，立即把字节复制到 L0，签发 `candidate-receipt@1`：`seq`、`received_at_ms`（Runner 的时钟）、`deadline_ms`、`raw_sha256`、`bytes`、`status`。
- 只有 `received_at_ms < deadline_ms` 且 `status = accepted` 的候选参与评分。迟到、超大、超频、读不出、超配额的候选，各自记一种状态。
- `progress.jsonl` 只是遥测，没有规范效力：里面的 elapsed、best、FE 都不作数；半行记录忽略；任何东西都不能延长截止时间。预算由 Runner 在外部按进程组 / cgroup 和墙钟计量。
### 9.3 选取
`selection` 必须预登记：`best_valid_before_deadline`（默认；所有被接受的候选都判定，取重算目标最好的；平局取 seq 较小者）或 `last_valid_before_deadline`。**后到的非法候选不会抹掉之前的有效候选**。裁判可以在截止后才算完。
### 9.4 保留
判定和比较签署完成之前，保留全部被接受的候选字节和所有收据。之后按预登记的策略压缩：保留被选中的候选，其余只留摘要和收据。如果要发表"最优值随时间变化"的曲线，曲线上每个点都必须对应一个有收据的候选。

## 10. 规范化与摘要
- **严格解析**：UTF-8，不带 BOM；拒绝重复键、NaN/Infinity、任何非整数数值词法（`1.0`、`1e0`）、`-0`，以及超出 ±(2⁵³−1) 的整数。各字段的范围再由 schema 限定（例如 tick ≤ 2³¹−1）。
- **ID**：ASCII，`^[A-Za-z][A-Za-z0-9_.-]{0,63}$`，按类型唯一。人读的 `message`/`note` 可以是 UTF-8，不做 Unicode 归一化，也不参与任何比较。
- **JCS（RFC 8785）**：在 M0 的取值域内（整数、ASCII ID、UTF-8 文本），等价于"键排序 + 紧凑分隔 + 不转义非 ASCII"。跨语言实现以 `examples/canon-vectors.json` 为准。
- **摘要** = `sha256:` + SHA-256(JCS(对象 − 自引用字段))。每个对象都带 `schema` 字段，作为哈希域分隔。自引用字段：`verdict.receipt`。
- **实例和规则**由受信一侧以规范形式发布，摘要按发布时的数组顺序计算（`route` 和 `transport.order` 的顺序有语义）。同构实例的去重是另一项检查。
- **时间表**（来自不受信一侧）有两个摘要：`schedule_raw` = 收到的原始字节，作为证据；`schedule_canonical` = 规范化后的 JCS，用于身份判断和去重。规范化把集合性的数组排序：搬运按 (start, end, id)，加工按 (start, end, op)，批按 (start, id)，`batch.ops`/`batch.virtual` 按字典序，`virtual_units` 按 id。原始字节永远不被排序结果覆盖。

## 11. 资源上限（由实例推出的可证明上界）
设 L = 所有作业的路线工序总数，B = 落在批机上的工序数。在 `ding-m0` 下，任何合法时间表都满足：
- 加工记录 = L；批 ≤ B；虚拟件 ≤ B；
- 搬运 ≤ 2L + 2B。理由：每道 op 恰好一次 route 搬运；每次访问非缓冲区机器，之后至多一次 unblock；每批至多 1 个虚拟件，每个虚拟件至多进出各 1 次搬运。

因此 E_max 不会误拒合法解；超出就报 `R.events`（`resource_limit`）。
- 字节上限：`max_bytes = 512 B × (2L + 2B + L + 2B) + 64 KiB`，封顶 32 MiB。附录 A 为 (84 + 41 + 2) × 512 B + 64 KiB ≈ 128 KiB，实测文件 5.9 KiB。
- 嵌套深度 ≤ 6；ID ≤ 64 字符；按流读取，超过上限立即停止。
- 输出目录只接受普通文件，拒绝符号链接和越界路径。
- 资源冲突用按资源分组排序 / 扫描线检查，不用两两比较。
- 这些上界只在 M0 子集下成立。M1 加入逐管事件后必须重新推导（Codex 的反例：q=5 的逐管搬运会超出原来的"4×工序数"）。

## 12. 来源标注 provenance@1（只出现在受信的 fixture 中）
时间表里不再有来源字段。golden 的旁注逐项标注：`ref`（类型化）、`field ∈ {start, end, interval, whole}`、`tag ∈ {reported, derived, inferred, constructed}`、`source`（文字出处）。例如附录 A：41 道工序的完成时刻为 `reported`（Table A.2）；普通搬运区间为 `derived`；按管数计时的两段搬运为 `inferred`；配平管的搬运为 `constructed`。求解器提交的任何东西都不能带来源标签。

## 13. 大小与保留（修正）
- 单位统一为 KiB / MiB / GiB。
- **实测**（v2 格式）：附录 A 时间表 6,037 B（41 道工序，42 次搬运），G11 为 984 B 和 1,090 B，零缓冲反例 661 B。
- 旧版 D2 用模拟数据估出"27 配置平均 27.4 KiB"。那份估算的模拟器允许非法区间、矩阵不对称、字段缺失，**只能说明字段长度的量级**。v2 去掉了 `type`/`robot`/`machine` 等冗余字段，同等事件数下大约小 20–25%。
- **M1 要按层实测**：在基线算法跑通后，记录每层的 P50 / P95 / 最大值、每道工序额外的 unblock 次数、失败率和超限率，再据此定预算。
- **正式运行要单独列账**（Codex 的例子）：20 个主张 × 135 个实例 × 2 个算法 × 10 个种子 = 54,000 次运行。时间表按 20–27 KiB 计约 1.0–1.4 GiB；再加每次运行 3–6 KiB 的收据、判定和 manifest（约 0.2–0.3 GiB）；anytime 模式下候选数还要乘上去（上限是 `max_candidates`），签署后按 §9.4 压缩。开发运行、重试、备份、证明日志和权重另计。
- 按对象类别分别统计压缩后的大小，并注明是按文件压缩还是整卷压缩。
- 校准集和训练集不落盘，但必须冻结生成器的代码和环境、PRNG、子流派生方式、拒绝重抽策略和样本顺序。重要的争议样本、秘密确认批和正式见证，仍然保留原始字节。

## 14. 文件清单与验证结果
```
schema-v2/
  schemas/  instance-v2 · rules-v2 · schedule-v2 · verdict-v2 · expect-v1 · runspec-v2 · candidate-receipt-v1 · provenance-v1  (.schema.json)
  examples/
    appendix-a-units/   instance · rules(per_unit_at_batch, none) · schedule · provenance · expect(valid, 760)
    appendix-a-trip/    同上，rules(per_trip, none) · expect(valid, 732)
    g11-none/           两个连续批，中间批含虚拟件 · expect(valid, 24)
    g11-trip/           同一实例，unload=trip_to_supply · expect(valid, 25)
    g11-rebind/         none 的时间表放到 trip 规则下 · expect(infeasible: V.unload_missing + C5.batch_release)
    zero-buffer-blocked/ 加工区间不重叠、预留区间重叠 · expect(infeasible: C4.zero_buffer, M1, [5,9))
    runtime-samples/    verdict（演示签名）· runspec · candidate-receipt
    canon-vectors.json  2 个接受 + 6 个拒绝
  build_examples.py     生成以上所有文件，并做严格解析、schema 校验、实例 I.* 检查、摘要互验、E_max 检查
  negative_tests.py     12 个负向样例 + 规范摘要一致性检查
```
运行：`<带 jsonschema 的 python> -I schema-v2/build_examples.py && <同一 python> -I schema-v2/negative_tests.py`（本机可用 colab-cli 工具环境里的 python）。结果：
- 8 份 schema 通过元校验；29 个样例文件全部通过严格解析和 schema 校验（脚本退出码 0）；所有时间表的事件数都在 E_max 之内；
- 规范化测试向量：键顺序不同的两个输入摘要相同；6 种非法词法全部被拒；
- 12 个负向测试全部被 schema 拒收：时间表带旧版 `provenance` 字段、route 搬运缺 `op`、负 tick、未知 purpose、批成员重复、旧枚举名、`co_loading=true`、未知 unload 值、批机带旧版 `balance` 字段、缓冲区没有数值容量、`valid` 判定带违反项、违反项用未类型化的字符串引用；
- 跑的过程中还抓到两个我自己写错的地方，已经修正：provenance schema 有一个悬空引用；严格解析器的整数上限设得太低，把毫秒时间戳拒掉了。

## 15. 留给 M1 的扩展（各自需要新的规则版本和新的上界证明）
部分载荷与逐管事件（lot 要细化到 unit ID，并做数量守恒）；共载；空载计时（机械臂起点、空驶事件、是否归位）；`end_at_buffer` 作为完成条件；释放时间；`enter_bpm_by_q` / `all_by_q` 两种计时模式；圆形布局的完整规格文字；Taillard 原生问题包（不虚构机械臂）；学习型方法的资源加载与预热计费。
