# D2 · 数据集大小预估与输入输出 schema（Claude 草案，冻结前请 Codex 评审）

## 1. 单个对象的大小（实测：按下文 schema 生成模拟数据，规范化 JSON）
脚本：`scratchpad/size/est.py`。实例按 §6.2 的推断规格生成；时间表按"每道工序一条搬运 + 一条加工，约 25% 的工序额外插一条解阻塞转运"模拟。

| 配置 | 工序数 | 时间表事件数 | 实例 | 实例 gzip | 时间表 | 时间表 gzip |
|---|---:|---:|---:|---:|---:|---:|
| 6×3×1（最小） | 18 | 41 | 1.1 KB | 0.4 KB | 3.7 KB | 0.7 KB |
| 10×6×2 | 105 | 242 | 4.5 KB | 0.9 KB | 20 KB | 2.5 KB |
| 15×10×5（论文最大） | 625 | 1,417 | 24 KB | 3.5 KB | 118 KB | 13 KB |
| 50×10×5（stress） | 2,089 | 4,692 | 79 KB | 10 KB | 398 KB | 43 KB |
| 100×10×5（stress 上限） | 4,156 | 9,379 | 156 KB | 20 KB | 804 KB | 85 KB |
| 论文 27 配置平均 | — | — | 6 KB | — | 27 KB | — |

## 2. 数据集规模预估
### 2.1 考题（实例）
| 分区 | 数量 | 大小 | 存放 |
|---|---|---|---|
| golden | ~10 个实例 + ~40 份时间表（合法 / 非法） | < 1 MB | L1 git |
| tiny | M0：10–20 个；M1：50–100 个，带证明日志 | 实例 < 0.5 MB；证明日志 < 10 MB | L1 git（大日志放 L0） |
| dev | 27 配置 × K。K=5 → 135 个（冒烟）；K=20 → 540 个（试点估方差用） | 1–3 MB | L1 git |
| appendix-derived-dev | 20–50 个 | < 1 MB | L1 git |
| stress-dev | 约 6 族 × 10 个，规模到 n=100 | ~5 MB | L1 git |
| 校准用实例 | ~2 万个（24 种规格组合 × 27 × 30） | **不存实例**，只存种子、哈希和结构统计，约 2 MB；需要时可几秒内重新生成 | L1 |
| 正式主张批 | 每个主张 N≈81–135 个（27 层 × 3–5），由功效分析定；全项目 10–20 个主张 | 每批 ~1 MB；合计 10–20 MB | **L0** |
| 学习型方法的训练集（M2） | 10⁵–10⁶ 个 | **不落盘**：从开发种子空间现场生成，只记种子范围 | — |

**结论：考题全部加起来不到 50 MB，公开部分约 10 MB，可以直接放进 git。**

### 2.2 结果（账本，大头在这里）
每次运行存：最终的最优时间表（平均 27 KB，gzip 后约 3 KB）+ 指标 + 降采样的收敛轨迹（2–5 KB）+ 判定（约 1 KB）。

| 阶段 | 运行次数 | 原始大小 | gzip 后 |
|---|---:|---:|---:|
| M1 复现矩阵 | ~4,050 | ~130 MB | ~15 MB |
| M1–M2 开发迭代 | 1–5 万 | 0.3–1.5 GB | 40–200 MB |
| 判定记录 | 同上 | 1 KB/条 | — |

**结论：账本在全项目周期约 0.2–2 GB，放在 L0 本地，gzip 压缩 + 内容寻址去重，不进 git。** 种群快照不存，只存每次运行的最终解；需要中间过程时，用 manifest 和种子重跑。

## 3. Schema 设计原则
1. **五层分离**：实例（输入语义）· 规则（解释）· 时间表（解）· 判定（裁判输出）· catalog（来源、分区、种子、版本）。实例正文里**不带**种子、分区和自身哈希。
2. **整数时间 tick**（Ding 用 0.1 min），避免浮点容差改变题意。
3. **显式 ID、按 ID 引用**；矩阵配一个 `order` 列表，说明行列对应哪台机器。
4. **物理属性放实例，计时语义放规则**：批容量 c、配平方式（even / circle）是设备属性，Table 8 正是把它们当实例变体来比；而虚拟件怎么搬、是否必须回 M0、数量如何影响搬运时间，属于规则。
5. **解交完整时间表，不交染色体**：校验器不依赖任何算法的解码器。
6. **规范化 JSON**（UTF-8、键排序、紧凑分隔、拒绝重复键和 NaN/Inf）→ 对字节取 SHA-256 作为对象 ID；每个文件带 `schema` 版本串。
7. **两级校验**：JSON Schema 2020-12 检查结构；校验器负责语义（外键、工序覆盖、约束）。
8. **体积上限**：时间表事件数 ≤ 4×工序数 + 批数，文件 ≤ 8 MB，防止恶意或失控的输出拖垮裁判。
9. **通用与问题特定分开**：harness 核心拥有 runspec / manifest / verdict / ledger / comparison 这些通用 schema；问题包自带 instance / rules / schedule 和 `check()`。M3 接 Taillard 时，只需换问题包。

## 4. 各 schema 草案（字段示意，非最终版）

### 4.1 instance（问题包，输入）
```json
{
  "schema": "fsp-bpm-lb-t/instance@1",
  "time_unit": "0.1min",
  "machines": [
    {"id": "M0", "kind": "buffer"},
    {"id": "M1", "kind": "discrete"},
    {"id": "M2", "kind": "discrete"},
    {"id": "M3", "kind": "batch", "capacity": 12, "balance": "even"}
  ],
  "robot": {"id": "R1"},
  "transport": {"order": ["M0","M1","M2","M3"], "matrix": [[0,3,6,6],[3,0,7,5],[6,7,0,3],[6,5,3,0]]},
  "jobs": [
    {"id": "J1", "qty": 3, "ops": [
      {"id": "J1.1", "machine": "M1", "p": 18},
      {"id": "J1.2", "machine": "M3", "p": 150},
      {"id": "J1.3", "machine": "M2", "p": 33}
    ]}
  ]
}
```

### 4.2 rules（问题包，冻结的规则集）
```json
{
  "schema": "fsp-bpm-lb-t/rules@1",
  "id": "single-transfer-v1",
  "transport_qty_mode": "none",
  "virtual_balance": {"allowed": true, "qty": 1, "unload": "none"},
  "end_at_buffer": false,
  "empty_travel": "ignored",
  "buffer_capacity": "n_jobs",
  "capacity_check": "after_balance",
  "objective": "makespan_real_jobs"
}
```
附录 A 的另一个解释版本是 `appendix-a-v1`，只改 `transport_qty_mode`（例如 `enter_exit_bpm_by_units`）。

### 4.3 schedule（算法的输出 = 提交给裁判的解）
```json
{
  "schema": "fsp-bpm-lb-t/schedule@1",
  "instance": "sha256:…",
  "rules": "sha256:…",
  "virtual_jobs": [{"id": "V1", "qty": 1}],
  "batches": [{"id": "B1", "machine": "M3", "members": ["J4","J6","V1"], "start": 210, "end": 360}],
  "events": [
    {"type": "transport", "robot": "R1", "load": ["J1"], "from": "M0", "to": "M1", "start": 0, "end": 3, "reason": "route"},
    {"type": "process", "op": "J1.1", "machine": "M1", "start": 3, "end": 21},
    {"type": "transport", "robot": "R1", "load": ["J1"], "from": "M1", "to": "M0", "start": 21, "end": 24, "reason": "unblock"},
    {"type": "process", "op": "J1.2", "batch": "B1", "start": 210, "end": 360}
  ],
  "claimed_objective": 812,
  "provenance": "solver"
}
```
- `reason` ∈ {route, unblock, balance, return}：区分路线规定的搬运、为解阻塞插入的转运、配平件的搬运和收尾回程。
- `provenance` 只在 golden 里使用，可取 observed / inferred / constructed，用来区分论文原文的观测值和我们补出来的区间。

### 4.4 verdict（裁判的输出）
```json
{
  "schema": "lab/verdict@1",
  "run_id": "…", "instance": "sha256:…", "rules": "sha256:…",
  "checker": "sha256:…", "schedule": "sha256:…",
  "feasible": false, "objective": null, "claimed_objective": 812,
  "violations": [{"constraint": "C4.zero_buffer", "refs": ["J2.3","J5.1"], "detail": "M2 occupied [140,152) when J5 arrives at 145"}],
  "receipt": "…"
}
```
约束编号对应论文的式（2）–（14），方便追溯。合法时 `objective` 由裁判重算，和 `claimed_objective` 的差异也要记录。

### 4.5 runspec（交给 Runner 的输入）与求解器 I/O 协议
```json
{
  "schema": "lab/runspec@1",
  "idempotency_key": "…",
  "package": "sha256:…", "instances": ["sha256:…"], "rules": "sha256:…",
  "artifact": "sha256:code-bundle", "entry": "solve",
  "params": {"pop": 40, "iters": 100},
  "seeds": [101, 102, 103],
  "budget": {"cpu_seconds": 60, "wall_seconds": 90, "mem_mb": 2048, "threads": 1}
}
```
求解器协议（与语言无关）：
- 输入：`/input/instance.json`、`/input/rules.json`、`/input/params.json`（含种子），只读，每次只放当前这一个实例；
- 输出：`/output/schedule.json`；
- 可选的 anytime 进度：`/output/progress.jsonl`，每行是一个已封存的当前最好解摘要；超时后，以最后一个封存的可行解为准（是否计入，按预登记规定）；
- stdout / stderr 只作日志；退出码 0 = 正常，非 0 = 失败（失败也入账）。

### 4.6 catalog 与 reference（数据集元数据）
- `catalog.json`：每个实例的摘要、分区、分层标签（n×m×L / stress 族）、来源（generated / hand-authored / appendix-derived）、GeneratorSpec 摘要、种子（只有公开分区才写）、父本摘要。
- `reference.json`（按"实例摘要 × 规则摘要"组织）：`lower_bounds[]`（每项带名称、值、适用谓词、证明版本）、`bks`（值、时间表摘要、来源 run_id）、`optimal`（值、证明类型：enumeration / cp-sat / mip、日志摘要）、`paper_reported`（值、出处页码）。

## 5. 请 Codex 评审（M0 开工时）
- 时间表的事件模型能否表达所有规则版本（尤其是批的进出、配平件、逐管搬运的 `load`）？
- 体积上限是否合理？
- `capacity`/`balance` 放在实例里，而不是规则里，是否站得住？
