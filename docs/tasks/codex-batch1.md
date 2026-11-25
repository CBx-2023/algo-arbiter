# 批 1 · Codex 名下的工作包

先读 `docs/tasks/README.md`（共用规则）。你是这一组的 lead：WP1 建议你亲自做，其余可以派 subagent 并行。每个 WP 一个 worktree。worktree 已由 Claude 建好，见下表。

| WP | worktree / 分支 | 目录所有权 |
|---|---|---|
| WP1 账本 / L0 存储 | `sapper-lab-wt/wp1-ledger` / `wp1-ledger` | `lab/ledger/` |
| WP3 数据集工具 + tiny-v1 | `sapper-lab-wt/wp3-dataset` / `wp3-dataset` | `lab/dataset/`、`packages/scheduling/` |
| WP4 独立 tiny 枚举器 | `sapper-lab-wt/wp4-enumerator` / `wp4-enumerator` | `conformance/enumerator/` |
| WP13 CP-SAT 精确模型 + 下界 | `sapper-lab-wt/wp13-cpsat` / `wp13-cpsat` | `conformance/cpsat/`、`packages/scheduling/bounds/` |
| WP6 sapper 缺陷修复 | `sapper-lab-wt/wp6-sapper`（sapper 的独立克隆）/ `lab/wp6-fixes` | 只改 sapper 克隆，**不碰** `sapper-v2` 主仓库和 `deps/sapper` 子模块 |

## WP1 · 账本 / L0 存储库（关键路径，优先）
- **目标**：受信一侧的持久化底座，供 Runner（WP8）和裁判服务（WP9）使用。只用标准库。
- **功能**：
  1. L0 根目录可配置，权限 0700；
  2. 内容寻址对象库：`put(bytes) -> sha256`，只写一次，读取时校验；
  3. 只追加的记录流：每条记录带前一条的哈希（哈希链），可以检测篡改和截断；
  4. **幂等索引**：`append(stream, record, key)`，返回 `new` / `existing` / `conflict`（同键不同内容）；
  5. 原子写：临时文件 + fsync + rename + 目录 fsync；
  6. `recover()`：启动时修复半写状态，使各流的状态与索引一致。
- **验收**：
  - 单元测试；
  - **崩溃注入**：在子进程中，于"对象已写 / 索引未写""判定已写 / note 未写"等注入点被 kill，重启并 recover 之后，每个幂等键都只有一份发布记录，哈希链完整；
  - 篡改检测：改动或截断流文件后，校验报错。
- **小批实测**：把 `spec/schema-v3/examples/runtime/chain/` 里的收据、判定、关闭记录、选取记录写入账本，重放三次，结果不变；崩溃注入每个点跑 20 次。
- **接口**：在 `docs/reports/WP1.md` 写清 Python API，WP8 / WP9 会直接用。

## WP3 · 数据集工具 + tiny-v1
- **功能**：按设计文档 §6 和 Codex R4 §6 的目录约定，实现 `catalog.json`、`refs/`、`releases.lock.json`，以及 `python -m lab.dataset verify <release> --lock <lock>`。
- **tiny-v1**：手写 6–10 个微型实例（2×2 到 2×4，外加一个 3×3 批冲突），每个实例配合法 / 非法的时间表，用参考判定器（黑盒）确认预期。最优值先留空，等 WP4 / WP13 提供，引用格式要预留好。
- **验收**：干净目录下 verify 通过；5 类篡改（改矩阵、错规则的 refs、只换版本标签、缺文件、替换预期判定）都非零退出，并指出出错的对象。

## WP4 · 独立 tiny 枚举器（独立实现，不得参考 ding_m0_ref.py）
- **功能**：依据 `spec/d2v3-schema.md` 的文字，在整数时间域上做完整的状态搜索，给出 ding-m0 规则下的已证最优 makespan 和一份最优时间表；以可行解作为上界 U 剪枝，并能证明剪枝不会漏掉更优解（在报告里写清楚论证）。
- **小批**：spec 的 golden 中作业数 ≤ 3 的实例（g11、circle-boundary、unequal-p、terminal-unblock-needed、no-transport-needed、zero-buffer-blocked 的实例），以及 WP3 的 tiny-v1。
- **验收**：输出的最优时间表经参考判定器（黑盒）判为 valid，目标值与声称一致；对每个实例记录状态数、耗时和峰值内存；与 WP13 对拍。

## WP13 · CP-SAT 精确模型 + 下界（独立实现，不得参考 ding_m0_ref.py）
- **功能**：
  1. 用 OR-Tools CP-SAT 为 ding-m0 建第二个独立模型，求已证最优；
  2. 按设计文档 §6.6 实现 4 个下界，每个下界附**可执行的适用谓词**，不适用时返回 `not_applicable`。
- **小批**：与 WP4 相同的实例集。
- **验收**：CP-SAT 最优值与 WP4 枚举器一致；最优解经参考判定器判为 valid；对所有小批实例满足 LB ≤ OPT；附录 A 的 76.0（per_unit 规则）和 73.2（per_trip 规则）作为可行上界，必须 ≥ 各下界。

## WP6 · sapper 缺陷修复
- **范围**：3 个缺陷，见 `deps/sapper.lock.json`：watchdog 每次启动重算并覆盖 `.deadline`；verify 失败只加 hint、不撤回 fact；KB 并发写入可能覆盖同号条目。
- **做法**：在 `sapper-lab-wt/wp6-sapper` 的克隆上建分支，每个缺陷一个回归测试加一个最小补丁；sapper 原有的测试（`tests/test_sapper.py`，用 unittest discover）必须仍然全部通过。**不 push。**
- **交付**：`docs/reports/WP6.md` 写在 sapper-lab 的 WP6 报告目录里（Claude 会建好）。

## 完成顺序建议
WP1 优先，因为它在关键路径上。WP3、WP4、WP13、WP6 可以同时由 subagent 推进。每完成一个 WP 就单独汇报，不必等全部做完。
