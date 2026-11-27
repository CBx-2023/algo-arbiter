# MVP 真实运行 5（mvp-real-5）· 第一个干净的阳性结论：席位改写的 BGA 在 holdout 上显著优于原版

**按预登记规则，结论为 `supported`。27 对全部计分，没有 infra 故障。**

## 结果
- **席位**（pi 1.5.2 + `deepseek-flash`，非思考模式）：
  - 8 轮、28 秒，**54,619 输入 + 844 输出 = 55,463 token**，没有触发续跑；交付被验收；
  - 改动（`solvers/bga/bga.py`，+22 / −1 行）：
    - 对锦标赛选出的个体池去重，避免同一个精英个体的多份副本互相交叉；
    - 局部搜索只作用于前 `pop_size` 个个体。
- **配对评测**（holdout 9 个实例，n=10，3 个种子，共 27 对；并发 2，总墙钟 420 秒，D-019）：
  - 候选**赢 20、输 7、平 0**，Δ 中位数为 **−19 tick**；
  - 精确单侧 p = 858355/134217728 ≈ **0.0064 < α = 0.05**。
- **用时**：席位阶段 4.6 分钟，评测与公开 4.4 分钟，全程 9.0 分钟。

## Claude 的独立复核
- 公开文件离线复核通过：承诺可以打开，重派生得到同一批 9 个实例。
- p 值用另一份独立实现（实例内符号秩的精确翻转）重算，结果与报告逐位相同。
- 54 个 run 的签名判定全部通过验签，每个报告中的目标值都有对应的合法判定；账本完整性校验通过。
- 席位一侧的全部文件中，没有任何 holdout 实例摘要或盐值。
- 本卡 8 条计量记录全部已结算，与报告的用量一致。

## 必须一起看的：全部真实研究
| 研究 | 席位 | 结论 | 计分对（胜 / 负 / 平） | p | 说明 |
|---|---|---|---|---|---|
| real-1 | lite | inconclusive | 23 对，全部平局 | 1.0 | 席位没有改代码；6 次 attempt 出现 infra 故障 |
| real-2 | pi | inconclusive | 13 / 7 / 0 | 0.28 | 7 对受 infra 影响 |
| real-3 | pi | no_candidate | — | — | pi 中途停下，没有交付（D-018） |
| real-4 | pi | inconclusive | 18 / 6 / 0 | 0.0063 | 3 对受 infra 影响 |
| **real-5** | pi | **supported** | **20 / 7 / 0** | **0.0064** | 27 对全部计分 |

- 每次研究都是新的席位会话、新的候选、新的 holdout，并且各自预登记。
- 如果把这 5 次看作同一个问题（"席位改写后的 BGA 是否更好"）的多次检验，用最保守的 Bonferroni 校正：0.0064 × 5 = **0.032**，仍然低于 0.05。
- 主张的范围：在这个问题族（n=10，规则 `ding-m0-per-unit-at-batch-none`）、论文参数（pop 40、iter 100）下，**这一版**席位改写的代码优于原版 BGA。这**不**等于说"席位总能改进"，也不能外推到其他规模和规则。

## 自动生成的报告

**结论：支持（supported）**　模式：`real`

## 预登记
- 主张：在预登记的 holdout 上，席位在 dev 上修改并冻结的 BGA 求解器，在相同入口、参数与预算下，目标值显著优于原版 BGA（按 rule 判定）。
- 研究文件摘要：`sha256:cd8d9ef42a48642ba1c17cf3c8809d2f16e477b1f4f8b0e86915ddb20e152a3d`（holdout claim 绑定此摘要）
- holdout 预登记：`sha256:3dae55dcedcdd240512c8008dfca838721c1fb8e5aa35a109ed69da8c76bff1d`
- 种子承诺：`sha256:a595cd9e23dd5a8ea04b05686f472ffbb10246929d22c9f476feb65adacfebde`
- 判定规则：`mvp-paired-signflip@1`

## 席位开发
- 交付被验收：True
- 用量：`{"input_tokens": 54619, "output_tokens": 844, "turns": 8}`
- 起始 BGA bundle：`sha256:b962292985a0…`；冻结回执：`sha256:a0fb12e21fb1…`
- 代码改动：1 个文件，+22 / −1 行（solvers/bga/bga.py）

```diff
--- baseline/solvers/bga/bga.py
+++ candidate/solvers/bga/bga.py
@@ -670,6 +670,20 @@
 
             population = selected_pop
             fitness = selected_fit
+            # Deduplicate the selected pool so crossover pairs differ from the
+            # elitist duplicate copies created by the tournament.
+            seen_k: dict[tuple[int, ...], int] = {}
+            dedup_pop: list[list[int]] = []
+            dedup_fit: list[int] = []
+            for ind, fit in zip(population, fitness):
+                k = tuple(ind)
+                if k in seen_k:
+                    continue
+                seen_k[k] = 1
+                dedup_pop.append(ind)
+                dedup_fit.append(fit)
+            population = dedup_pop
+            fitness = dedup_fit
 
             # 3. Diversity Reset (§4.5): if (max - min) / mean < reset_threshold,
             # inject reset_count random chromosomes.
@@ -749,7 +763,7 @@
             # 5. Local Search (§4.6.3): 3 random positions -> up to 5 unique
             # permutations; accept strictly better replacement.
             if cfg.local_search and L >= 3 and n_jobs >= 2:
-                for idx_ind in range(len(population)):
+                for idx_ind in range(min(len(population), cfg.pop_size)):
                     if deadline_hit():
                         stop_reason = "deadline"
                         break
@@ -777,6 +791,13 @@
                         population[idx_ind] = best_local_chrom
                         fitness[idx_ind] = best_local_fit
 
+            # Survivor selection: truncate the augmented pool back to pop_size
+            # (best individuals survive).
+            if len(population) > cfg.pop_size:
+                order = sorted(range(len(population)), key=lambda idx: fitness[idx])
+                population = [population[idx] for idx in order[: cfg.pop_size]]
+                fitness = [fitness[idx] for idx in order[: cfg.pop_size]]
+
             iterations_completed = a
             if on_iteration is not None:
                 on_iteration(
```

## holdout
- 成员数：9；批次：`sha256:a98fa0be9d4f76892db9ea069ea00d1ad242644aff38576fdb266ed259c67709`

## 配对评测

| 实例 | 种子 | 候选 | 基线 | Δ |
|---|---:|---|---|---:|
| `49df26e173b6` | 1001 | valid 743 | valid 833 | -90 |
| `49df26e173b6` | 1002 | valid 833 | valid 839 | -6 |
| `49df26e173b6` | 1003 | valid 807 | valid 833 | -26 |
| `8d6a4445826b` | 1001 | valid 986 | valid 1005 | -19 |
| `8d6a4445826b` | 1002 | valid 1019 | valid 1025 | -6 |
| `8d6a4445826b` | 1003 | valid 1018 | valid 1025 | -7 |
| `878fe7ec2a03` | 1001 | valid 2393 | valid 2349 | 44 |
| `878fe7ec2a03` | 1002 | valid 2400 | valid 2419 | -19 |
| `878fe7ec2a03` | 1003 | valid 2420 | valid 2363 | 57 |
| `e2033cfe2bf1` | 1001 | valid 1213 | valid 1268 | -55 |
| `e2033cfe2bf1` | 1002 | valid 1194 | valid 1211 | -17 |
| `e2033cfe2bf1` | 1003 | valid 1154 | valid 1187 | -33 |
| `bf2ec69a87d4` | 1001 | valid 1790 | valid 1884 | -94 |
| `bf2ec69a87d4` | 1002 | valid 1599 | valid 1825 | -226 |
| `bf2ec69a87d4` | 1003 | valid 1752 | valid 1808 | -56 |
| `a3f35d2ff89f` | 1001 | valid 4044 | valid 4038 | 6 |
| `a3f35d2ff89f` | 1002 | valid 3948 | valid 3942 | 6 |
| `a3f35d2ff89f` | 1003 | valid 4031 | valid 4216 | -185 |
| `650b2cca722c` | 1001 | valid 1763 | valid 1857 | -94 |
| `650b2cca722c` | 1002 | valid 1676 | valid 1704 | -28 |
| `650b2cca722c` | 1003 | valid 1783 | valid 1718 | 65 |
| `d21b8af98e9a` | 1001 | valid 2477 | valid 2468 | 9 |
| `d21b8af98e9a` | 1002 | valid 2346 | valid 2649 | -303 |
| `d21b8af98e9a` | 1003 | valid 2458 | valid 2532 | -74 |
| `1f6bcbaa6433` | 1001 | valid 6099 | valid 6336 | -237 |
| `1f6bcbaa6433` | 1002 | valid 6369 | valid 6222 | 147 |
| `1f6bcbaa6433` | 1003 | valid 6372 | valid 6386 | -14 |

## 判定
```json
{
  "alpha": "0.05",
  "baseline_failures": 0,
  "candidate_failures": 0,
  "conclusion": "supported",
  "losses": 7,
  "median_delta": -19,
  "n_infra_pairs": 0,
  "n_nonzero": 27,
  "n_pairs": 27,
  "n_scored": 27,
  "p_exact": "858355/134217728",
  "p_value": 0.0063952431082725525,
  "rule": "mvp-paired-signflip@1",
  "statistic": -28.0,
  "ties": 0,
  "wins": 20
}
```

## 公开与复核
- 公开文件：`release/mvp-real-5-holdout-release.json`（`sha256:e6505e514e652c59f29c734967c4b2f04fe1140268a195a2fade19a4202655e6`）
- 离线复核：承诺可打开，重派生得到同一批 9 个实例（`sha256:a98fa0be9d4f76892db9ea069ea00d1ad242644aff38576fdb266ed259c67709`）
- 任何人可复核：
  `bin/lab mvp verify --release <公开文件> --preregistration sha256:3dae55dcedcdd240512c8008dfca838721c1fb8e5aa35a109ed69da8c76bff1d`
