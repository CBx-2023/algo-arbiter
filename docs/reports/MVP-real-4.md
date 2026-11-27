# MVP 真实运行 4（mvp-real-4）· 候选显著占优（p ≈ 0.006），但 3 对受 Docker 故障影响，按预登记判为无法判定

**按预登记规则，结论为 `inconclusive`。本记录如实保留，同一研究不重跑，也不事后改用别的规则重新解读。**

## 结果
- **席位**（pi 1.5.2 + `deepseek-flash`）：
  - 6 轮、17 秒，**43,251 输入 + 697 输出 = 43,948 token**，没有触发续跑；交付被验收；
  - 改动：在 `solvers/bga/bga.py` 中加入**幸存者截断**（+7 行）。每一代把子代并入种群后，只保留最好的 `pop_size` 个个体，避免种群无限增长、稀释选择压力。
- **配对评测**（holdout 9 个实例，n=10，27 对）：
  - 计分的 24 对里候选**赢 18、输 6**，Δ 中位数为 **−29.5 tick**；
  - 精确单侧 p = 52439/8388608 ≈ **0.0063 < α = 0.05**；
  - **3 对受 infra 影响**，规则规定"任何一对的 infra 故障没有消除，结论就是 inconclusive"，因此判为无法判定。
- **故障**：创建容器、启动、暂停和镜像查询都出现过空响应体的 500，相当于 Docker Desktop API 代理层的瞬时故障。重试是立刻发起的，多半仍落在同一个故障窗口里；或者第一次 attempt 的容器清理失败（DELETE 也返回 500），于是 Runner 拒绝重试（"previous attempt cleanup is not complete"）。

## 关于多次研究
到目前为止共有 4 次真实研究：
| 研究 | 结论 | 原因 |
|---|---|---|
| real-1 | inconclusive | lite 席位没有改代码，并且有 infra 故障 |
| real-2 | inconclusive | 13 胜 7 负，p = 0.28，并且有 infra 故障 |
| real-3 | no_candidate | pi 中途停下，没有交付 |
| real-4 | inconclusive | 18 胜 6 负，p = 0.006，并且有 infra 故障 |

每次研究都是单独预登记的，但**不能只挑结果好的那次来报**。将来汇报任何"支持"的结论时，都会把全部研究一并列出。

## 修复（D-019，用于后续研究）
1. 删除容器（DELETE，404 也算成功，是幂等的）和 GET 一样做有界重试，故障 attempt 的清理更容易完成。
2. infra 重试前先暂停 5 秒，再等 Docker 恢复响应 `/_ping`（最多 30 秒）。
3. 真实研究的评测并发从 4 降到 2，总墙钟从 210 秒放宽到 420 秒（单次 attempt 的 180 秒上限不变），给重试留出时间窗口。这两项写进研究文件，作为预登记的一部分。

## 自动生成的报告

**结论：无法判定（inconclusive）**　模式：`real`

## 预登记
- 主张：在预登记的 holdout 上，席位在 dev 上修改并冻结的 BGA 求解器，在相同入口、参数与预算下，目标值显著优于原版 BGA（按 rule 判定）。
- 研究文件摘要：`sha256:6d4af7bedb8620ece176f0b9a37bbf9ebe435943f4ceca35cd7f624512d5e19a`（holdout claim 绑定此摘要）
- holdout 预登记：`sha256:0737ec85fb494656179081601dee04f337b7abaddde99e19819e705d778bc9c6`
- 种子承诺：`sha256:57d1f9e2a44cfe92b63d6c09c1efc946ae4f7666be84839783e51cb8ebd6bb55`
- 判定规则：`mvp-paired-signflip@1`

## 席位开发
- 交付被验收：True
- 用量：`{"input_tokens": 43251, "output_tokens": 697, "turns": 6}`
- 起始 BGA bundle：`sha256:b962292985a0…`；冻结回执：`sha256:e17a2f7f0f7a…`
- 代码改动：1 个文件，+7 / −0 行（solvers/bga/bga.py）

```diff
--- baseline/solvers/bga/bga.py
+++ candidate/solvers/bga/bga.py
@@ -746,6 +746,13 @@
             population.extend(offspring_pop)
             fitness.extend(offspring_fit)
 
+            # Survivor truncation: keep only the best `pop_size` individuals so the
+            # population cannot grow unboundedly and selection pressure stays high.
+            if len(population) > cfg.pop_size:
+                keep = sorted(range(len(population)), key=lambda idx: fitness[idx])[: cfg.pop_size]
+                population = [population[idx] for idx in keep]
+                fitness = [fitness[idx] for idx in keep]
+
             # 5. Local Search (§4.6.3): 3 random positions -> up to 5 unique
             # permutations; accept strictly better replacement.
             if cfg.local_search and L >= 3 and n_jobs >= 2:
```

## holdout
- 成员数：9；批次：`sha256:e3d61e5654f7b429af5ebf006386f5c2321a3e7c455b2a5526611d65f1226603`

## 配对评测

| 实例 | 种子 | 候选 | 基线 | Δ |
|---|---:|---|---|---:|
| `d53558b5d023` | 1001 | valid 907 | valid 921 | -14 |
| `d53558b5d023` | 1002 | valid 907 | valid 913 | -6 |
| `d53558b5d023` | 1003 | valid 908 | valid 922 | -14 |
| `916b45f15bf2` | 1001 | valid 1133 | valid 1116 | 17 |
| `916b45f15bf2` | 1002 | valid 1061 | valid 1093 | -32 |
| `916b45f15bf2` | 1003 | valid 1103 | valid 1053 | 50 |
| `a2d53920476d` | 1001 | valid 2135 | valid 2158 | -23 |
| `a2d53920476d` | 1002 | valid 2187 | valid 2203 | -16 |
| `a2d53920476d` | 1003 | valid 2183 | valid 2222 | -39 |
| `04aa0e240ab3` | 1001 | valid 1031 | valid 1012 | 19 |
| `04aa0e240ab3` | 1002 | valid 1014 | valid 1113 | -99 |
| `04aa0e240ab3` | 1003 | valid 1076 | infra_failure  | — |
| `b7c62cdeff6e` | 1001 | infra_failure  | infra_failure  | — |
| `b7c62cdeff6e` | 1002 | valid 1667 | valid 1732 | -65 |
| `b7c62cdeff6e` | 1003 | valid 1692 | valid 1719 | -27 |
| `c153e20b461f` | 1001 | valid 3856 | valid 4031 | -175 |
| `c153e20b461f` | 1002 | valid 3934 | valid 4081 | -147 |
| `c153e20b461f` | 1003 | valid 3992 | valid 4100 | -108 |
| `26cf87910a11` | 1001 | valid 1750 | valid 1824 | -74 |
| `26cf87910a11` | 1002 | valid 1823 | valid 1807 | 16 |
| `26cf87910a11` | 1003 | valid 1867 | valid 1712 | 155 |
| `e6e55076be18` | 1001 | valid 2652 | valid 2773 | -121 |
| `e6e55076be18` | 1002 | infra_failure  | valid 2733 | — |
| `e6e55076be18` | 1003 | valid 2707 | valid 2752 | -45 |
| `3f755965e7b3` | 1001 | valid 5780 | valid 5747 | 33 |
| `3f755965e7b3` | 1002 | valid 5714 | valid 6056 | -342 |
| `3f755965e7b3` | 1003 | valid 5807 | valid 5986 | -179 |

infra_failure：5 个

## 判定
```json
{
  "alpha": "0.05",
  "baseline_failures": 0,
  "candidate_failures": 0,
  "conclusion": "inconclusive",
  "losses": 6,
  "median_delta": -29.5,
  "n_infra_pairs": 3,
  "n_nonzero": 24,
  "n_pairs": 27,
  "n_scored": 24,
  "p_exact": "52439/8388608",
  "p_value": 0.006251215934753418,
  "rule": "mvp-paired-signflip@1",
  "statistic": -25.0,
  "ties": 0,
  "wins": 18
}
```

## 公开与复核
- 公开文件：`release/mvp-real-4-holdout-release.json`（`sha256:9b1b5abf4080dbf6414be0065ed2dd9683b63b5c0d9efc649a66555bae508283`）
- 离线复核：承诺可打开，重派生得到同一批 9 个实例（`sha256:e3d61e5654f7b429af5ebf006386f5c2321a3e7c455b2a5526611d65f1226603`）
- 任何人可复核：
  `bin/lab mvp verify --release <公开文件> --preregistration sha256:0737ec85fb494656179081601dee04f337b7abaddde99e19819e705d778bc9c6`
