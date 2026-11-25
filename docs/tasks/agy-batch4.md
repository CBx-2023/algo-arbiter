# 批 4 · agy 名下的工作包

共用规则不变。先读 `docs/design/decisions.md`（D-001 至 D-004）。

| WP | worktree / 分支 | 目录所有权 | 优先级 |
|---|---|---|---|
| WP15 M0 小批试运行 | `sapper-lab-wt/wp15-pilot` / `wp15-pilot`（从 main 拉出） | `experiments/m0-pilot/`、`docs/reports/WP15.md` | 高 |

## WP15 · 用真实全链路跑一小批 BGA，看真实效果
目的：第一次用**全部生产组件**跑通真实算法，暴露接口、性能和可用性问题。组件包括：Runner（WP8）+ DockerBackend（WP8b）+ 沙箱（WP2）+ 裁判生产入口（WP9：`judge_capture` / `publish_verdict` / `select_attempt`）+ 图投影（`lab.notes.publish_notes`）。你是这些接口的**使用者**，不是作者：遇到难用、文档不清或行为可疑的地方，**直接记下来，不要绕过，也不要改 `lab/` 下的代码**。

**范围（小批，不跑全量）**：
- 实例：tiny-v1.1 的 6 个，加上 `sample_54` 中 3 个 n6 的 WP11 实例。规则用实例对应的 ding-m0 规则。
- 求解器：BGA，`decoder=faithful`（D-003），以 bundle 的方式交给 Runner，在 `sapper-lab-solver:v1` 容器里运行。不要用宿主上的 Python。
- 种子 2 个；每个 run 墙钟 3 秒（WP11 实例可以 10 秒）；`close_tolerance_ms = 150`（D-004 暂定）；并发 ≤ 4，截止时间错开 ≥ 50 ms。
- 判定和选取只走生产入口。图投影写到一个**临时的**新 sapper 图。
- L0 放在仓库外的私有目录（0700），**绝不进 git**。跑完后删除，或者在报告里写明位置。

**要报告的数据**：
1. 每个 run：close 的 F−D、是否 `within_tolerance`、收据数（accepted / duplicate / 拒收）、选中候选的目标值，与已证最优值（tiny）或下界（WP11）的差距。
2. 汇总：attempt 成功率，infra_failure 的个数和原因，总耗时，CPU 秒。
3. **与宿主直接运行的结果对照**：同一实例、同一种子，用 WP12 的宿主 CLI 跑出的最好值，与 Runner 全链路选中的值比较，解释差异。差异通常来自截止时间与迭代次数的关系。
4. 接口和可用性问题清单：每条写现象、复现步骤和建议。这是本 WP 最重要的产出之一。
5. 跑完之后：没有残留容器，没有残留的暂存目录，图里的 note 数等于 accepted verdict 数。

可以用 subagent 并行准备脚本和数据，但所有 run 都要经过 Runner。
