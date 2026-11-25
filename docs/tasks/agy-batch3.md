# 批 3 · agy 名下的工作包

共用规则不变。先读 `answers.md` 的 **A6**。

| WP | worktree / 分支 | 目录所有权 | 优先级 |
|---|---|---|---|
| WP12b 解码器可达性缺口分析 | `sapper-lab-wt/wp12b-reach` / `wp12b-reach`（从 main 拉出） | `solvers/bga/`、`docs/reports/WP12b.md` | 高 |

## WP12b · 为什么 BGA 在 odd-pair、buffer-detour 上到不了最优
1. 把 tiny-v1.1 中这两例的最优见证（`packages/scheduling/refs/.../tiny-v1.1/reference.json` 里的 schedule），与 BGA 的最好解逐条对比，找出最优解用到、而解码器从不生成的结构。例如：主动回缓冲区、unblock 的时机、批的组成、机械臂的空闲等待。
2. 判断这个缺口属于哪一类：
   - (a) **忠实于论文 Algorithm 1 的限制**：论文的解码规则本身就到不了；
   - (b) **我们的实现偏离了论文**。
   要引用论文对应的段落或算法步骤。
3. 如果是 (b)，就修。如果是 (a)，**保留论文忠实版作为默认**，另加一个可选扩展，用 params 开关，默认关闭，命名要明确，例如 `decoder=extended`。复现实验必须用论文忠实版，扩展只用于 M1 的对照。
4. **验收（小批）**：tiny-v1.1 的 6 例，每例 3 个种子；忠实版与扩展版各报一次最好值，以及与最优值的差距。扩展版产出的全部候选都必须判为合法，且不低于最优值。另跑 3 个 WP11 实例，确认默认版的结果与 WP12 合入时逐字节一致（种子相同、预算相同、确定性不变）。
5. 报告 `docs/reports/WP12b.md`。
