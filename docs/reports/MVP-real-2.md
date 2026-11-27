# MVP 真实运行 2（mvp-real-2）· pi + DeepSeek 真的改了代码，候选在计分对上占优，但 7 对受 Docker 故障影响

**按预登记规则，结论为 `inconclusive`。本记录如实保留，同一研究不重跑。**

## 结果
- **席位**（pi 1.5.2 + `deepseek-flash`，非思考模式）：
  - 17 轮，**140,272 输入 + 2,083 输出 = 142,355 token**，与网关账本的 17 行记录一致；全局累计 179,822 → **322,177**（上限 5,000,000）；
  - 交付被验收。pi 在 `solvers/bga/bga.py` 中新增了一段"强化"局部搜索（+24 行）：每一代对当前最好的 1–2 个个体额外做一轮三点置换搜索，只接受更优的结果。
- **配对评测**（holdout 9 个实例，n=10，27 对）：
  - 计分的 20 对里，候选赢 13 对、输 7 对，Δ 中位数为 **−29.5 tick**（候选的 makespan 更短）；
  - 精确单侧 p = 288821/1048576 ≈ **0.275**，在 α = 0.05 下不显著；
  - **7 对受 infra 影响**（候选 6 个 run、基线 5 个 run），因此按规则判为 `inconclusive`。
- **故障原因**：评测期间 Docker 的 `GET /images/<tag 或 id>/json` 反复返回 500，而空闲时连续 80 次、并发 40 次查询全部正常。D-015 的修复生效了，这次没有再重建镜像，故障如实记为 infra；但每个 run 都要查两次镜像，查询又发生在 manifest 封存之后，于是 Docker 一抖就要失败。

## 修复（D-017，用于后续研究）
1. 镜像标签在进程内只解析一次，此后按缓存的 ID 使用：封存之后不再查询镜像，也顺带把同一研究的镜像固定下来。
2. 只读的 Docker GET 请求遇到 5xx 或套接字错误时，有界重试 3 次（0.25 / 0.5 / 1 秒，最多多等 1.75 秒）；POST 等非幂等请求一律不重试。

## 自动生成的报告

**结论：无法判定（inconclusive）**　模式：`real`

## 预登记
- 主张：在预登记的 holdout 上，席位在 dev 上修改并冻结的 BGA 求解器，在相同入口、参数与预算下，目标值显著优于原版 BGA（按 rule 判定）。
- 研究文件摘要：`sha256:834ba1624153483c1ddd9cc9c36f9f6acfab990dab2692a8045dcd71f21cdf7a`（holdout claim 绑定此摘要）
- holdout 预登记：`sha256:b2e472ecf0a7d5baf8962805470f09736dd3b1ffdced9f9dcd00c4e2be4e4206`
- 种子承诺：`sha256:930291f48a94cce990b50454a5ff755f6bd8bb2a6354c3980b7b15422f860d12`
- 判定规则：`mvp-paired-signflip@1`

## 席位开发
- 交付被验收：True
- 用量：`{"input_tokens": 140272, "output_tokens": 2083, "turns": 17}`
- 起始 BGA bundle：`sha256:b962292985a0…`；冻结回执：`sha256:273621b203e1…`
- 代码改动：1 个文件，+24 / −0 行（solvers/bga/bga.py）

```diff
--- baseline/solvers/bga/bga.py
+++ candidate/solvers/bga/bga.py
@@ -746,6 +746,30 @@
             population.extend(offspring_pop)
             fitness.extend(offspring_fit)
 
+            # Intensification: extra 5-permutation local search passes on the current
+            # best individual(s), which yields cheap, reliable makespan reductions.
+            if cfg.local_search and L >= 6 and n_jobs >= 2:
+                order_b = sorted(range(len(population)), key=lambda idx: fitness[idx])
+                for _pass in range(1):
+                    for idx_ind in order_b[: max(1, min(2, len(order_b)))]:
+                        if deadline_hit():
+                            break
+                        ind = population[idx_ind]
+                        ind_fit = fitness[idx_ind]
+                        pos0, pos1, pos2 = sorted(rng.sample(range(L), 3))
+                        vals = (ind[pos0], ind[pos1], ind[pos2])
+                        unique_perms = {p for p in itertools.permutations(vals) if p != vals}
+                        for perm in unique_perms:
+                            if deadline_hit():
+                                break
+                            cand = list(ind)
+                            cand[pos0], cand[pos1], cand[pos2] = perm
+                            c_fit = evaluate(cand)
+                            if c_fit < ind_fit:
+                                ind_fit = c_fit
+                                population[idx_ind] = cand
+                                fitness[idx_ind] = c_fit
+
             # 5. Local Search (§4.6.3): 3 random positions -> up to 5 unique
             # permutations; accept strictly better replacement.
             if cfg.local_search and L >= 3 and n_jobs >= 2:
```

## holdout
- 成员数：9；批次：`sha256:cc8a8c0dd2b69ff4a739da6c3b96982b66a42a1b40c7931616b2305c10fb2a2e`

## 配对评测

| 实例 | 种子 | 候选 | 基线 | Δ |
|---|---:|---|---|---:|
| `ec2685439556` | 1001 | valid 708 | valid 714 | -6 |
| `ec2685439556` | 1002 | valid 717 | infra_failure  | — |
| `ec2685439556` | 1003 | valid 720 | valid 724 | -4 |
| `0e77f313097d` | 1001 | infra_failure  | infra_failure  | — |
| `0e77f313097d` | 1002 | valid 1194 | valid 1230 | -36 |
| `0e77f313097d` | 1003 | valid 1189 | valid 1269 | -80 |
| `d75d64916d5f` | 1001 | valid 2200 | valid 2180 | 20 |
| `d75d64916d5f` | 1002 | infra_failure  | infra_failure  | — |
| `d75d64916d5f` | 1003 | valid 2118 | valid 2214 | -96 |
| `53e7ec18b37f` | 1001 | valid 1150 | valid 1226 | -76 |
| `53e7ec18b37f` | 1002 | infra_failure  | valid 1284 | — |
| `53e7ec18b37f` | 1003 | valid 1275 | valid 1158 | 117 |
| `3eab5f75cc3e` | 1001 | valid 2007 | valid 2048 | -41 |
| `3eab5f75cc3e` | 1002 | valid 1961 | valid 2046 | -85 |
| `3eab5f75cc3e` | 1003 | valid 2045 | valid 2041 | 4 |
| `c7bb4a4c8ba4` | 1001 | valid 4100 | valid 4153 | -53 |
| `c7bb4a4c8ba4` | 1002 | valid 4010 | valid 4034 | -24 |
| `c7bb4a4c8ba4` | 1003 | valid 4277 | valid 4192 | 85 |
| `469c2492b3df` | 1001 | infra_failure  | valid 1762 | — |
| `469c2492b3df` | 1002 | valid 1787 | valid 1829 | -42 |
| `469c2492b3df` | 1003 | infra_failure  | infra_failure  | — |
| `16f19a09372f` | 1001 | infra_failure  | infra_failure  | — |
| `16f19a09372f` | 1002 | valid 2714 | valid 2619 | 95 |
| `16f19a09372f` | 1003 | valid 2658 | valid 2693 | -35 |
| `b07f46e54462` | 1001 | valid 6117 | valid 6236 | -119 |
| `b07f46e54462` | 1002 | valid 6319 | valid 6178 | 141 |
| `b07f46e54462` | 1003 | valid 6260 | valid 6028 | 232 |

infra_failure：12 个

## 判定
```json
{
  "alpha": "0.05",
  "baseline_failures": 0,
  "candidate_failures": 0,
  "conclusion": "inconclusive",
  "losses": 7,
  "median_delta": -29.5,
  "n_infra_pairs": 7,
  "n_nonzero": 20,
  "n_pairs": 27,
  "n_scored": 20,
  "p_exact": "288821/1048576",
  "p_value": 0.27544116973876953,
  "rule": "mvp-paired-signflip@1",
  "statistic": -6.0,
  "ties": 0,
  "wins": 13
}
```

## 公开与复核
- 公开文件：`release/mvp-real-2-holdout-release.json`（`sha256:5920f4d81c05db9fe5442dccdc73d81a9779485b242cc43a790592acb1bb241d`）
- 离线复核：承诺可打开，重派生得到同一批 9 个实例（`sha256:cc8a8c0dd2b69ff4a739da6c3b96982b66a42a1b40c7931616b2305c10fb2a2e`）
- 任何人可复核：
  `bin/lab mvp verify --release <公开文件> --preregistration sha256:b2e472ecf0a7d5baf8962805470f09736dd3b1ffdced9f9dcd00c4e2be4e4206`
