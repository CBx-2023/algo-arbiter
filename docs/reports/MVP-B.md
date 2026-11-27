# MVP-B 交付报告 · holdout 配对评测（`lab/mvp/holdout_eval.py`）

- **线**：MVP-0.1 的 B 线（`docs/design/MVP.md` §2、§3、§4B、§5）。分支 `mvp-eval`。
- **改动范围**：`lab/mvp/holdout_eval.py`、`lab/mvp/tests/test_holdout_eval_{unit,docker}.py`、空的 `lab/mvp/__init__.py` 与 `lab/mvp/tests/__init__.py`、`ci/check.sh` 中新增的一段、本报告。`lab/holdout/`、`lab/referee/`、`lab/runner/`、`lab/ledger/`、`spec/` 和 `conformance/` 均未改动。

## 1. 接口

```python
run_holdout_comparison(authority, study, candidate, baseline, *,
                       seeds=(1001, 1002, 1003), concurrency=4, budget) -> dict
decide(result, rule) -> dict
RULE            # "mvp-paired-signflip@1"，纯 JSON，可在没有任何数据之前嵌入研究文件
PROTOCOL        # 评测用的 runspec 协议（oneshot）
BUDGET_FAKE = {"cpu_seconds": 60, "wall_seconds": 45, "total_wall_seconds": 60, "mem_mib": 512}
BUDGET_REAL = {"cpu_seconds": 240, "wall_seconds": 180, "total_wall_seconds": 210, "mem_mib": 512}
bga_baseline(params=None)   # 用本仓库 solvers/bga/{__init__,__main__,model,decoder,bga,cli}.py 组装基线 artifact
```

- `authority` 是 `Holdout(authority)` 所用的私有根目录。前置条件是该 study 的 batch 已经派生：没有 `holdout-batches` 记录时直接拒绝（`EvalError`），**不会**顺带派生。已派生时调用一次 `Holdout.derive(study)` 做只读复核：对已完成的 batch，它不需要批准，也不写入，只重新核对承诺值、暂存清单，以及 Runner 中恰好是这批实例。
- `candidate` 和 `baseline` 的形状都是 `{"files": {relpath: bytes}, "entry": [...], "params": {...}}`。`budget` 必须恰好含 `cpu_seconds / wall_seconds / total_wall_seconds / mem_mib` 四个正整数；`threads = 1`、`counted_phases = ["load","solve"]` 固定。并发只能取 1..4（D-009）。所有参数检查都在触碰 authority 之前完成。
- 只在 `Holdout(authority).runner_path(study)` 的私有 Runner 中运行，后端为 `DockerBackend`；判分只走 `Referee.judge_capture` → `publish_verdict` → `select_attempt`。

返回值（严格 JSON，不含 NaN 或 Infinity；以下示例的结构取自一次 9 对试跑，摘要与目标值为示意）：

```json
{"schema": "lab/mvp-holdout-comparison@1", "study": "Probe", "batch": "sha256:71b0…", "rules": "sha256:…", "instances": 9,
 "pairs": [{"index": 0, "instance": "sha256:87c5…", "stratum": {"L": 1, "m": 3, "n": 6}, "seed": 1001,
            "candidate": {"status": "valid", "objective": 905, "verdict": "sha256:…", "run_id": "r-…", "attempt": 1,
                          "runner_state": "completed", "selection": "sha256:…", "selection_outcome": "selected"},
            "baseline":  {"status": "valid", "objective": 905, "verdict": "sha256:…", "…": "…"},
            "delta": 0}],
 "runs": {"protocol": {"mode": "oneshot", "…": "…"}, "budget": {"…": "…"}, "seeds": [1001], "concurrency": 4,
          "spacing_ms": 100, "order_seed": 20261127, "planned": 18, "attempts": 18,
          "ledger_streams": {"runs": 18, "verdicts": 18, "selections": 18, "…": 0},
          "candidate": {"idempotency_key": "mvp-holdout:Probe:candidate", "spec": "sha256:…", "bundle": "sha256:…",
                        "entry": ["python3", "-B", "-m", "solvers.bga"],
                        "params": {"pop_size": 10, "max_iter": 10, "decoder": "faithful", "mode": "oneshot"},
                        "children": 9, "status_counts": {"valid": 9}},
          "baseline": {"…": "…"}},
 "infra_failures": []}
```

- 每一侧的 `status` 取 `valid | algorithm_failure | infra_failure`。`objective` 只在 `valid` 时为整数，否则为 `null`。`verdict` 是择优 verdict 的摘要；没有合法候选时，是最后一个被判分候选的 verdict 摘要，或 `null`（例如进程崩溃、没有提交）。
- `delta` 的取值：两侧都合法时为整数；只有候选失败时为 `"+inf"`；只有基线失败时为 `"-inf"`；两侧都失败时为 `0`；任一侧 infra 时为 `null`。
- `infra_failures` 列出每个出过 infra_failure 的 run：`{arm, instance, seed, run_id, attempts: [{attempt, state, detail, closed}], retry_refused, resolved}`。

`decide` 的返回值示例：`{"rule", "conclusion", "p_value", "p_exact": "1/1", "alpha": "0.05", "median_delta", "statistic", "n_pairs", "n_scored", "n_infra_pairs", "n_nonzero", "wins", "ties", "losses", "candidate_failures", "baseline_failures"}`。`median_delta` 是整数、浮点数（只在偶数对时出现 x.5），或字符串 `"+inf"` / `"-inf"`。

## 2. 协议：oneshot

评测用 `oneshot` 协议，与 daemon 的 `dev.run` 相同：`max_candidates = 1`、`max_candidate_bytes = 4 MiB`、`max_rejections = 16`、`close_tolerance_ms = 150`（D-005 / D-009）、择优规则为 `best_valid_before_deadline`。Runner 在 oneshot 下不做实时捕获，只在进程退出或截止冻结之后，从快照里取 `/output/solution.json`。所以每个 attempt 至多一条回执、一条判定，判分很快。实测在 C4 下，18 个 run 加判分约 10 秒，54 个 run 约 30 秒。

Runner 不把协议告诉求解器，而 BGA 从 `params.mode` 读取模式（默认 anytime，会写进 `candidates/`，在 oneshot 下等于没有提交）。因此评测对**两侧**一律设置 `params.mode = "oneshot"`；artifact 自带其他 mode 值时直接拒绝。实际生效的 params 写在 `result.runs.<arm>.params` 中。不读这个参数的求解器拿不到 `solution.json`，按候选失败计，这符合求解器契约。

## 3. 预登记的判定规则 `mvp-paired-signflip@1`

`RULE` 是一个纯 JSON 字典：只含字符串、整数、列表和 null，没有浮点数，`alpha` 写成十进制字符串 `"0.05"`，用 `Fraction` 精确比较。因此它能通过 `frozen.jcs` / `strict_loads`，可以在任何数据产生之前嵌入研究文件并计算摘要。`decide` 只接受这个 id，而且除 `pairing.seeds` 和 `alpha` 两个设计参数以外，其余字段必须与 `RULE` 逐字相同。

1. **指标**：裁判签名判定的目标值（tick，越小越好），取各 run 最后一个 attempt 的择优结果。
2. **配对与分块**：一对 = 同一 holdout 实例 × 同一算法种子，种子为 `[1001, 1002, 1003]`，9 个实例共 27 对；按实例分块。`Δ = 候选 − 基线`。
3. **失败处理**：
   - 某侧 run 没有合法的择优结果（selection 为 `no_submission` 或 `no_valid_candidate`；崩溃、超时、OOM、超预算都在此列），记为该侧的 algorithm_failure；
   - 只有候选失败时 Δ = +∞，计入候选的不利一侧；只有基线失败时 Δ = −∞；两侧都失败时记为平局 Δ = 0。
4. **infra_failure**：在同一个 worker 中立即按 D-007 显式再试一次（attempt 2）。attempt 2 仍是 infra，或 Runner 拒绝开 attempt 2（见 §6.4），该对就记为持续 infra，整个研究判为 `inconclusive`。已经恢复的 infra 仍列在 `infra_failures` 中，并标 `resolved: true`。
5. **检验**：精确的块内符号秩 sign-flip 检验，单侧。
   - 去掉 Δ = 0 的对；
   - 在每个实例块内，对其余各对的 |Δ| 取 midrank，±∞ 秩最高，相同值取平均秩；
   - 统计量 `T = Σ sign(Δ)·rank`；
   - 零假设：同一对内两侧可交换，即每个非零对独立、等概率地翻转符号；
   - `p = P(T* ≤ T)`，在整数化的秩（2 × midrank）上用动态规划精确枚举全部 2^k 种符号组合，没有 Monte Carlo；
   - 没有非零对时 p = 1。
6. **结论**：出现任何持续的 infra 时为 `inconclusive`；否则 p < α 且 Δ 的中位数 < 0 时为 `supported`；其余情况为 `not_supported`。中位数在扩展实数上计算；偶数个对时取中间两个值的平均，若这两个值是 −∞ 和 +∞，取 0。

**为什么不直接复用 `stats.paired_test`**：它是双侧检验；用 `isfinite` 筛选时会丢掉 ±∞，也就是丢掉所有失败；它的输入是按实例聚合后的值；它还会根据数据在 sign 和 signed-rank 两种检验之间切换。这样一来，失败无法计入不利一侧，单侧的 α 也不正确。新规则只复用了它的 `midranks`。用秩处理 ±∞ 是可靠的：一次失败的分量总是大于同一块内任何有限的改进，正是 MVP.md §2 中"按秩处理"的含义。

## 4. 可重入（中途被杀后重跑）

`run_holdout_comparison` 的每一步都以 holdout Runner L0 中的记录为准：

1. 先调用 `Runner.recover()`，用 DockerBackend 把被杀驱动留下的未完成 attempt 跑完或收尾；detach 的 broker 和容器可能仍在运行。
2. `submit` 用固定的 `idempotency_key = mvp-holdout:<study>:<arm>`。同键同规格时返回 `reused`；用同一个 study 换候选、预算或种子，会因 `P.idempotency_conflict` 被拒。
3. 只调度从未开始的 attempt：最后一个 attempt 没有 plan；或者它以 infra_failure 结束、且还没到 attempt 2。recover 之后仍未收尾的 attempt 不再碰，记为持续 infra。
4. 判分时跳过已有 verdict 的回执；已经择优的 attempt 不重复 select。
5. Runner 的 package-ref 对象写明所属的一侧（candidate / baseline）。所以即使两侧 bundle 完全相同，child run ID 也不同，每一对都是两个独立的 run，不会出现"自己跟自己比"。

测试中驱动进程被 SIGKILL 了两次：一次在 run 进行中（已有 8 个 run-outcome 时），一次在判分中（已有 5 条 selection 时）。之后在进程内跑完；再跑一次，结果逐字节相同，账本各流计数不变。每个 (run, attempt) 的 plan、outcome、close、selection、finished 各恰好一条，每个回执恰好一条 verdict，attempt 2 只出现在 attempt 1 为 infra 之后。

## 5. 隔离（Containment）

- 写入只发生在 authority 目录内（holdout Runner L0 是它的子目录），外加 DockerBackend 自己的 `/tmp/sl-dk-*` broker socket 目录。后者每个 attempt 结束时删除，测试逐一检查已删除。
- 模块不打印、不写日志。测试检查：仓库的 `git status --porcelain --ignored` 前后一致；子进程的 stdout/stderr 和返回值 JSON 中都不含任何 holdout 实例的原始字节、`json.dumps` 形式或 `jobs` 数组；不残留任何本次 run 的容器。
- 返回值包含实例**摘要**（不含字节）。按 §1，这份结果由受信的编排器保存，报告在 retire 之后公开。

## 6. 偏离 MVP.md 之处及原因

1. **检验方法**：不复用 `paired_test`，原因见 §3。精确枚举不需要随机数，所以"固定种子"这一要求以更强的形式满足：结果完全确定，`RULE.test.randomization = null`。
2. **`params.mode = "oneshot"`** 由评测统一注入两侧，原因见 §2。
3. **D-009 调度**：没有直接调用 `lab.compare.dispatch.retained_schedule`，因为它只能跑 attempt 1。本模块用同样的闸门（manifest 封存串行化，相邻截止时间至少间隔 `SPACING_MS = 100`），扩展到任意 attempt，从而让 infra 重试立即在同一闸门下进行。调度顺序用固定种子 `ORDER_SEED = 20261127` 打乱：先按（实例 × 种子）块打乱，块内两侧再交错打乱。
4. **重试窗口受 D-007 第 4 条限制**：attempt 2 不得延长原定的绝对截止时间。截止时刻才发生的 infra（例如关闭超出容差）通常已经没有剩余窗口，Runner 会拒绝 attempt 2（`RunnerError`）。这种情况记为 `retry_refused`，按持续 infra 处理，研究判为 inconclusive。同理，驱动被杀后过了很久才重跑，那些过了总截止时间的孤儿 attempt 也会变成 infra。
5. **`decide` 的参数化**：只有 `pairing.seeds` 和 `alpha` 两个设计参数可变，其余字段固定为方法本身。`decide` 还要求结果恰好是规则所定的完整"实例 × 种子"设计，缺一对就拒绝。
6. **CI**：`ci/check.sh` 第 5 步的通用循环已经会自动发现并运行 `lab/mvp/tests`。新增的一段只确认两个 MVP-B 测试套件存在、可以导入、并且至少有 15 个用例，避免同样的约 3 分钟 Docker 测试跑两遍。

## 7. 测试

| 文件 | 用例 | 耗时 |
|---|---|---|
| `lab/mvp/tests/test_holdout_eval_unit.py` | 12 个：RULE 是严格 JSON，可 JCS；规则字段校验；全平局；两侧都失败；候选失败计入候选的不利一侧（包括"巨大改进抵不过失败"）；基线失败；一致改进时为 supported；p < α 但中位数为 0 时仍为 not_supported；infra 时为 inconclusive；精确 p 值（3/8、7/8）与分块无关；输入在触碰 authority 之前即被拒绝；未派生（含已批准但未派生）时拒绝，且不会顺带派生 | < 1 s |
| `lab/mvp/tests/test_holdout_eval_docker.py` | 3 个：①生命周期（预登记 → 批准 → 派生 → 比较），BGA 对完全相同的 BGA，27 对，两次 SIGKILL 后重跑一致、无重复记录、隔离检查，结论 not_supported（27 平，p = 1）；②故意损坏的候选（约一半实例上崩溃，其余写入非法 schedule；裁判判 `invalid_format`），27 对 Δ = +∞，结论 not_supported；③同一 BGA、同一种群，候选 `max_iter = 20`、基线 `max_iter = 0`：每一对都有 Δ ≤ 0，中位数 ≤ 0，结论与规则一致（支持与否取决于新加盐的批次，因此只断言两者一致，不断言 supported） | 141–181 s |

本机（Docker Desktop，C4）两次完整运行：15 个用例，分别耗时 141 s 和 181 s。

## 8. 对已有模块的发现

- `lab/compare/dispatch.retained_schedule`（潜在问题，不阻塞）：`ScheduledRunner._at("before_manifest_seal")` 读取线程局部的 `local.start` / `local.origin` / `local.load`，而这些值只在本线程发布 `attempt-plans` / `attempt-inputs-ready` 时才设置，每个 run 开始时不会重置。续跑一个 plan 已存在、但还没有 manifest 的 attempt 时，若这是该线程的第一个 run，会抛出 `AttributeError`（闸门由 `execute` 的 finally 释放）；否则会沿用该线程上一个 run 的旧值，算出错误的间隔延迟。此外它只支持 attempt 1。本模块的调度器在每个 run 开始时重置这些值、对缺失的值做了兜底，并且只调度从未开始的 attempt，所以不受影响。没有修改 `lab/compare/`。
- 除此之外，Runner、Referee 和 holdout 服务在 oneshot + DockerBackend 下工作正常，没有发现阻塞性问题。账本 `records()` 每次调用都全量重新校验，这个问题已知（批 21）；评测每个 study 使用新的小 L0，不受影响。
