# WP4 · tiny 整数时间域完整枚举

分支 `wp4-enumerator`。7 组冻结输入/规则和 6 个 WP3 tiny-v1 均得到已证最优的 makespan，13 份见证全部由冻结裁判黑盒重算为 valid，且与独立 WP13 CP-SAT 分支逐例核对一致。单位均为 0.1 min 的整数 tick。完整可提交解和逐例计量在 `conformance/enumerator/evidence.json`。

## 用法与复跑

在 worktree 根目录执行，使用项目既有的 Python 3.12 / jsonschema，无新增依赖。

```sh
PY=/Users/hihi/Projects/Search/sapper-lab/.venv/bin/python
"$PY" -B -m unittest discover -s conformance/enumerator -p 'test_*.py' -v
"$PY" -B -m conformance.enumerator.batch
"$PY" -B -m conformance.enumerator.batch --dataset /Users/hihi/Projects/Search/sapper-lab-wt/wp3-dataset/packages/scheduling
"$PY" -B -m conformance.enumerator spec/schema-v3/examples/cases/g11-trip/instance.json spec/schema-v3/examples/cases/g11-trip/rules.json
```

6 个测试全部通过，退出码 0；带 WP3 数据集的批次驱动退出码 0。数据集路径可以指定任意相同版本的干净检出。批次驱动可加 `--output <path>` 保存完整见证；不传不会写结果文件。独立调用可直接使用 `from conformance.enumerator import solve`，返回 status、objective、schedule、first_feasible_upper 和搜索计数。预算耗尽抛出 `SearchLimit`，CLI 返回 2 和 unproven。只有完整耗尽可行性搜索才会报告 infeasible。

## 搜索与证明

实现只根据冻结文字和 schema 建模，搜索代码不加载裁判、CP-SAT 或其他求解器。黑盒适配器在 `batch.py`，只在搜索结束后核验完整见证。搜索的三个层次如下。

1. 对每台批机的所有批工序枚举无标号的集合划分。每次取第一个尚未覆盖的工序，选择同机其余作业的任意子集加入；不允许同一批有同一作业的两道工序。组内真实数量决定是否需要唯一虚拟单位，装载量检查含虚拟单位。这一构造对每个合法批划分恰有一条路径；暂时不能单独配平的作业仍可能加入合法大批。
2. 对每道非缓冲工序（下一工序不在缓冲区）枚举是否 unblock；末道也可选。从初始缓冲区开始沿实例路线铺设运输和加工，整件位置变更才需要 route，同机连续离散加工共用一次物理占位。连续批加工未卸离前不能换批，此分支直接剪去。虚拟件进场、必要的返 SUPPLY 均显式建节点。每个固定选择得到一个有限先后图：弧 u→v 表示 start[v] ≥ start[u]+duration[u]。同批真实成员使用同一加工节点，时长取最大 p。时间表中的 ID 由全局去重分配；虚拟件、批和每道加工都有可查引用。
3. 暂不指定资源访问顺序，对先后图求整数最长路径，得到所有活动的分量最早开始时刻。每个可行解都不可能有任一节点比该时刻更早。若此时有两个资源占用区间重叠，任何合法排程必且只可能取两种相对次序之一；分别加入“前者所有出站结束 ≤ 后者全部入站开始”再搜索。对无限占用的一方，禁止它出现在另一方前面。单臂搬运区间只需一个出/入锚点；离散机从首个搬入 start 保留到实际运离 end；批机从最早搬入 start 保留到所有真实/虚拟件离场的最晚 end，缺少真实离场时为无穷。缓冲容量在输入注册时 ≥ 真实作业数，位置连续且途中不占缓冲，因此搜索不用再为缓冲槽位排序。

**为什么穷尽。** 一个合法时间表映射到一组上述划分、unblock 决策和冲突的相对顺序。每个二分分支新增至少一条当前最早排程尚不能满足的弧；节点/弧有限。给定可行的相对次序后，延迟某活动只能推迟后继，不会降低 makespan。若最早时间表本身没有资源冲突，它已是该分支最优，允许任意额外空等也不会更好。若有环，则环含正时长活动（唯一的零时长节点是各作业的缓冲工序，它们自身只依路线向前，不会形成零长度环），该分支不可行。这种搜索覆盖整数可行域中所有可能更优的时间表，省略的是仅含无益空等或节点标签置换的等价方案。

**为什么上界安全。** 只以实际生成的可行时间表初始化并收紧 U。分支下界取所有真实作业终点节点最早结束时刻的最大值；只有该值 ≥ U 才因目标剪枝。**不**以机械臂完成全部搬运的最晚时刻剪枝：末批的虚拟件可能必须在目标达成之后才运回。另有独立的 schema tick 上限检查：某个必需活动在最早排程中已超过允许的最大 tick，则任何延迟也无法使见证可提交。报告的状态数合计了批划分搜索、批/卸载候选和先后图搜索节点（不是整数时刻网格点数）；详见证据中的 plans、pruned_bound、pruned_cycles。

## 小批实测

独立子进程逐例从磁盘读输入，验证输入并搜索；elapsed 是这段墙钟时间，不含解释器/依赖冷启和外部黑盒验证，RSS 是该子进程整个生命周期的峰值（含解释器及依赖）。绝对耗时和 RSS 随机器状态浮动。表中 U 是本枚举器遇到的首份可行见证，非 WP3 提供的上界数字。

| 输入 | 初次 U | 枚举 OPT | WP13 OPT | 搜索状态 | 耗时 ms | 峰值 RSS MiB |
|---|---:|---:|---:|---:|---:|---:|
| golden/g11-none | 24 | 24 | 24 | 50 | 1.12 | 28.28 |
| golden/g11-trip | 25 | 25 | 25 | 82 | 1.27 | 28.58 |
| golden/circle-boundary | 12 | 12 | 12 | 11 | 0.80 | 28.25 |
| golden/unequal-p | 17 | 17 | 17 | 35 | 1.09 | 28.30 |
| golden/terminal-unblock-needed | 7 | 7 | 7 | 13 | 0.97 | 28.48 |
| golden/no-transport-needed | 6 | 6 | 6 | 9 | 0.79 | 28.50 |
| golden/zero-buffer-blocked | 9 | 9 | 9 | 8 | 1.15 | 28.25 |
| tiny/odd-pair | 10 | 9 | 9 | 145 | 1.69 | 28.25 |
| tiny/buffer-detour | 8 | 7 | 7 | 94 | 1.42 | 28.20 |
| tiny/same-machine | 7 | 7 | 7 | 16 | 0.97 | 28.48 |
| tiny/four-ops | 10 | 7 | 7 | 25 | 1.15 | 28.34 |
| tiny/circle-unload | 15 | 14 | 14 | 16 | 1.04 | 28.56 |
| tiny/batch-window | 10 | 9 | 9 | 128 | 1.75 | 28.31 |

其中 buffer-detour 和 four-ops 等例的初始可行上界确有收紧；没有把“找到了一个 valid 解”当成最优性。回归还覆盖非度量矩阵导致绕经缓冲区更快、强制虚拟件收尾超过真实 makespan、连续两道批工序必须卸离、无解和未证两种不同状态。

## 限制与下一步

这是小实例见证器。入口限制最多 24 道工序，默认最多 500,000 个搜索状态 / 60 秒；时间或状态预算耗尽时不签最优。批划分、unblock 子集和冲突顺序最坏均有指数增长，不用于论文规模全量评测。输出 JSON 中的最优状态记录的是本程序完整搜索结果，不是独立可验的形式证明文件；可通过冻结输入重跑枚举，并对比 CP-SAT 与黑盒裁判。建议集成时由可信发布者将二者一致的 OPT、见证摘要和证明日志绑定到相应实例 × 规则的 refs，避免跨规则重用最优值。
