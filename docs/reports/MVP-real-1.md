# MVP 真实运行 1（mvp-real-1）· 闭环跑通，但席位没有改代码，评测遇到 Docker 故障

**按预登记规则，结论为 `inconclusive`。本记录如实保留，同一研究不重跑。**

## 发生了什么
- **闭环本身完整走通**：
  - 预登记 → DeepSeek 席位（`deepseek-flash`，非思考模式）→ 验收 → 派生 9 个 holdout 实例（n=10）→ 54 个配对 run → 判定 → 公开盐值，离线复核通过；
  - 全局计量：本卡 25 轮，**162,316 输入 + 534 输出 = 162,850 token**，全局累计 16,972 → **179,822**（上限 1,000,000），与网关账本一致。
- **席位没有改代码**：25 轮中有 19 次是 `read`，**没有一次 `edit` 或 `write`**，交付的代码与原版 BGA 逐字节相同；23 个计分对全部平局（Δ=0）。原因有两点：
  - 智能体每轮只完整保留最近 2 条结果，更早的截断到 400 字节，模型因此反复重读 `bga.py`（约 700 行，每次最多 12 KiB），token 被耗尽；
  - 剩余 token 低于 6 万时，智能体提示收尾，模型就冻结了未改动的代码。
  
  验收照常通过，因为机检只要求每个 case 都得到合法判定；"必须真的改了代码"不在本研究的预登记条件之内。
- **评测遇到 Docker 故障**：在一段 Docker 不稳定的窗口内，容器 GET、pause、镜像 inspect 都返回过 500，共 6 次 attempt 失败（D-007 规定只能重试一次），最终 4 对没有计分，因此判为 `inconclusive`。更严重的是，`ensure_solver_image` 把**任何** Docker 错误都当作"镜像不存在"，于是多个 worker **同时执行 `docker build`**，重新标记了 `sapper-lab-solver:v1`：
  - 镜像索引摘要从 `9c5875fd…` 变为 `bb66965a…`；
  - 创建时间仍是同一纳秒 `2026-11-25T10:47:14.907969258Z`，可见 config 与各层内容没有变化，变的只是构建附加的元数据，求解环境并未改变；
  - 但这个行为本身是错的，已在 D-015 修复。

## 修复（D-015，用于 mvp-real-2）
1. `ensure_solver_image` 只在 HTTP 404（确实不存在）时构建；按镜像 ID 引用时从不构建；构建在进程内串行。其他错误一律成为该 attempt 的 infra_failure，绝不改动镜像。新增 5 个测试。
2. 代码卡智能体：
   - 指令中加入工作步骤：先 search，再按行读，前约 8 轮内做一处小改动，并在 note 中记下改了什么；
   - 读满 5 次仍没有任何改动时，提示模型"马上做一处具体修改"。

## 自动生成的报告

**结论：无法判定（inconclusive）**　模式：`real`

## 预登记
- 主张：在预登记的 holdout 上，席位在 dev 上修改并冻结的 BGA 求解器，在相同入口、参数与预算下，目标值显著优于原版 BGA（按 rule 判定）。
- 研究文件摘要：`sha256:b322d68be88450c15b9eced988ed2915d9e9beb7f65322724075ca969503fb15`（holdout claim 绑定此摘要）
- holdout 预登记：`sha256:8ea38af4378f95f11fc654545b06ef36e65eba92634a7756483b74f67d937c32`
- 种子承诺：`sha256:143c4edefbd174ea531adcec12ed86ec8c8c992e97923f6f11eb4943e199b011`
- 判定规则：`mvp-paired-signflip@1`

## 席位开发
- 交付被验收：True
- 用量：`{"input_tokens": 162316, "output_tokens": 534, "turns": 25}`
- 起始 BGA bundle：`sha256:b962292985a0…`；冻结回执：`sha256:82d2fe8d0a9f…`
- 代码改动：0 个文件，+0 / −0 行（无）

```diff

```

## holdout
- 成员数：9；批次：`sha256:540e48bd6558ef32a103c51c73db104b214eaa9a3a58a92f1078f2f48ec57b6b`

## 配对评测

| 实例 | 种子 | 候选 | 基线 | Δ |
|---|---:|---|---|---:|
| `3711ab568eb3` | 1001 | infra_failure  | infra_failure  | — |
| `3711ab568eb3` | 1002 | valid 964 | valid 964 | 0 |
| `3711ab568eb3` | 1003 | valid 958 | valid 958 | 0 |
| `df60bd5d6bd6` | 1001 | valid 1022 | valid 1022 | 0 |
| `df60bd5d6bd6` | 1002 | valid 1059 | valid 1059 | 0 |
| `df60bd5d6bd6` | 1003 | valid 1065 | valid 1065 | 0 |
| `ab582a33294c` | 1001 | valid 2438 | valid 2438 | 0 |
| `ab582a33294c` | 1002 | valid 2472 | valid 2472 | 0 |
| `ab582a33294c` | 1003 | valid 2455 | valid 2455 | 0 |
| `65d0c5c11fd9` | 1001 | valid 1116 | valid 1116 | 0 |
| `65d0c5c11fd9` | 1002 | valid 1078 | valid 1078 | 0 |
| `65d0c5c11fd9` | 1003 | infra_failure  | infra_failure  | — |
| `4c1afb34a6f3` | 1001 | valid 1888 | valid 1888 | 0 |
| `4c1afb34a6f3` | 1002 | valid 1869 | valid 1869 | 0 |
| `4c1afb34a6f3` | 1003 | valid 1842 | valid 1842 | 0 |
| `89140a361afa` | 1001 | valid 4045 | valid 4045 | 0 |
| `89140a361afa` | 1002 | valid 3915 | valid 3915 | 0 |
| `89140a361afa` | 1003 | valid 4021 | valid 4021 | 0 |
| `1bee19b58cf8` | 1001 | valid 1703 | valid 1703 | 0 |
| `1bee19b58cf8` | 1002 | valid 1773 | valid 1773 | 0 |
| `1bee19b58cf8` | 1003 | valid 1707 | valid 1707 | 0 |
| `6d79e06100c9` | 1001 | valid 2525 | valid 2525 | 0 |
| `6d79e06100c9` | 1002 | infra_failure  | valid 2499 | — |
| `6d79e06100c9` | 1003 | valid 2615 | infra_failure  | — |
| `6e89649708fc` | 1001 | valid 6280 | valid 6280 | 0 |
| `6e89649708fc` | 1002 | valid 6061 | valid 6061 | 0 |
| `6e89649708fc` | 1003 | valid 6040 | valid 6040 | 0 |

infra_failure：6 个

## 判定
```json
{
  "alpha": "0.05",
  "baseline_failures": 0,
  "candidate_failures": 0,
  "conclusion": "inconclusive",
  "losses": 0,
  "median_delta": 0,
  "n_infra_pairs": 4,
  "n_nonzero": 0,
  "n_pairs": 27,
  "n_scored": 23,
  "p_exact": "1/1",
  "p_value": 1.0,
  "rule": "mvp-paired-signflip@1",
  "statistic": 0.0,
  "ties": 23,
  "wins": 0
}
```

## 公开与复核
- 公开文件：`release/mvp-real-1-holdout-release.json`（`sha256:d6f57835829cf1de3beb190c69f62efbc6093bb0edf5b873d4c03337ba1712b6`）
- 离线复核：承诺可打开，重派生得到同一批 9 个实例（`sha256:540e48bd6558ef32a103c51c73db104b214eaa9a3a58a92f1078f2f48ec57b6b`）
- 任何人可复核：
  `bin/lab mvp verify --release <公开文件> --preregistration sha256:8ea38af4378f95f11fc654545b06ef36e65eba92634a7756483b74f67d937c32`
