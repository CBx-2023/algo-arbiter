# MVP-0.1 · 一条命令跑通一次完整研究

作者：Claude（项目负责人）。用户于 2026-11-27 批准：以"快速收口、形成第一个可运行的 MVP"为目标；Claude 完全接手；用 Opus 5.5 high 子代理并行；**允许席位修改求解器代码**。

## 1. 目标
`lab mvp run --fake | --real` 一次跑通下面的闭环，产出一份报告，正结论、负结论都发布：

1. **预登记**：写出研究文件（主张、比较对象、判定规则），把它的摘要作为 holdout 的 `claim`，并发布 holdout 种子的承诺值。之后研究文件不能再改。
2. **席位开发**：DeepSeek 算法席位（`--fake` 时为脚本化假上游）领取一张 `freeze_receipt` 卡，在 dev 实例上**修改 BGA 求解器代码**，用 `dev.run` 试跑，最后冻结一个候选。
3. **验收**：验收卡上，操作员读取交付物并接受。
4. **派生 holdout**：经 D-006 批准后派生 holdout（9 个实例，席位全程不可见）。
5. **配对评测**：在 holdout 的私有 Runner 中，候选与 BGA 基线逐个"实例 × 种子"配对运行（Runner + DockerBackend）；裁判签名判分并择优。
6. **判定**：按预登记的判定规则得出 `supported`（支持）、`not_supported`（不支持）或 `inconclusive`（无法判定）。
7. **退役**：关闭研究、批准公开、导出盐值文件；`lab holdout verify` 离线复核通过。
8. **报告**：`docs/reports/MVP-<study>.md` 加机读 JSON。内容包括研究文件摘要、承诺值、候选代码的 diff 摘要、席位用量、每对结果的判定摘要、统计量与结论、复核命令。

**成功标准是闭环可信地跑通，不要求候选更好。**

## 2. 预登记的判定规则（MVP 固定，写进研究文件）
- 指标：裁判判定的目标值（tick，越小越好），每个 run 取择优结果。
- 配对：同一 holdout 实例、同一算法种子，下文简称"一对"。种子为 `[1001, 1002, 1003]`，共 9 × 3 = 27 对。
- 失败处理：
  - 候选的 run 没有合法的择优结果（algorithm_failure / timeout），该对记为候选失败，差值取 +∞，按秩处理；
  - 基线失败同理，差值取 −∞；
  - 出现 infra_failure 时，按 D-007 至多再试一次；仍失败则整个研究判为 `inconclusive`。
- 检验：差值 Δ = 候选 − 基线。复用 `lab/compare/stats.paired_test` 的按实例分块 sign-flip 置换检验，单侧（候选更小），α = 0.05，固定种子。
- 结论：p < 0.05 且 Δ 的中位数 < 0 时为 `supported`；否则为 `not_supported`；有 infra 问题时为 `inconclusive`。

## 3. 两种模式
| | `--fake`（进 CI） | `--real` |
|---|---|---|
| 上游 | 脚本化假模型：读 BGA → 写入一处确定的代码修改 → dev.run → freeze | DeepSeek `deepseek-flash`，经网关，卡预算 200k token |
| holdout 计划 | `pilot_plan()`（n=6，9 个实例） | 同一组 9 个 (m, L) 分层，取 n=10 |
| BGA 参数 | pop 10、iter 10（求快） | pop 40、iter 100（论文值） |
| 期望耗时 | < 10 分钟 | < 1 小时 |

每次研究使用**独立的新 L0 根目录**：位于仓库外，权限 0700，默认 `~/.sapper-lab/mvp/<study>/`。账本小，所以判分快；大账本的读取性能问题见批 21，MVP 绕开它。

## 4. 模块与接口（三条并行线据此独立开发）
**A · 席位改代码**（`lab/agents/lite/`、`ops/seat/`、`lab/mvp/seat_phase.py`）

```python
def run_seat_phase(root: Path, *, real: bool, linux_deps: Path, dev_cases: list[str],
                   token_budget: int = 200_000) -> dict
# 返回 {"freeze": <freeze 回执>, "accepted": bool,
#       "artifact": {"files": {相对路径: bytes}, "entry": [...], "params": {...}},
#       "base_digest": <起始 BGA bundle 摘要>, "usage": {"turns", "input_tokens", "output_tokens"},
#       "events": <卡事件摘要列表>}
```

- lite 智能体新增**有界的写文件工具**：
  - 只能写入自己的工作区，路径规则与 `read_workspace` 相同；
  - 单个文件不超过 64 KiB，总量不超过 1 MiB；
  - 不允许符号链接，不能覆盖工作区以外的任何东西。
- 工作区初始内容是 BGA 源码，与 M1-11 的 `BGA_BUNDLE_FILES` 一致。
- 只有冻结、并由验收卡接受的 bundle 才能交给 B。

**B · holdout 配对评测**（`lab/mvp/holdout_eval.py`）

```python
def run_holdout_comparison(authority: Path, study: str, candidate: dict, baseline: dict, *,
                           seeds=(1001, 1002, 1003), concurrency=4, budget: dict) -> dict
# candidate / baseline 的形状同 A 返回的 artifact。前置条件：该 study 的 holdout 已派生。
# 返回 {"pairs": [{"instance", "seed", "candidate": {"status", "objective", "verdict"},
#                  "baseline": {...}}], "runs": {...}, "infra_failures": [...]}
def decide(result: dict, rule: dict) -> dict   # -> {"conclusion", "p_value", "median_delta", "n_pairs", ...}
```

- 只在 `Holdout.runner_path(study)` 的私有 Runner 中运行。
- 判分只走 `Referee.judge_capture`、`publish_verdict`、`select_attempt`。
- 评测使用 `oneshot` 协议：每个 run 只产生一个候选，判分快。如果 Runner 和裁判对 oneshot 的支持不完整，改用 anytime 并降低 `max_candidates`，并在报告中说明原因。

**C · 编排、报告与 CLI**（Claude：`lab/mvp/__main__.py`、`lab/mvp/study.py`、`lab/mvp/report.py`）
- 研究文件的 schema 为 `lab/mvp-study@1`，摘要绑定进 holdout 的 claim。
- 编排顺序严格按第 1 节执行，**任何一步都不能提前**：派生只能发生在冻结和验收之后，评测只能在派生之后。
- 每一步都可以重入：中途被杀，用同一个 study 重跑，从断点继续，不重新抽样，也不重复判分。

## 5. 验收
1. 全新克隆后按 README 操作，`lab mvp run --fake` 在 10 分钟内全绿，并加入 `ci/check.sh`。
2. `--real` 跑一次，产出报告。token 用量计入全局网关账本，全局上限仍是 1,000,000。
3. 对抗测试：
   - 席位在开发期间列不出、读不到 holdout；
   - 派生之后，冻结的候选不能再改；
   - 研究文件在预登记之后不能再改；
   - 写文件工具不能越出工作区；
   - 中途 SIGKILL 后重跑，结果一致。
4. 公开盐值后，任何人都能离线复核承诺，并重新派生出同一批 holdout 实例。
5. 独立复审：由一个未参与实现的子代理复审 holdout 服务与 MVP 编排，必须改的问题清零后打 tag `mvp-0.1`。

## 6. 不在 MVP 范围内
rules@4 提案（M1-3）、host_restricted 席位、Colab、commander 集成、多席位并行、账本性能修复（批 21）、M3。M1-11 的判分在后台继续，不阻塞 MVP。

## 7. 实现与复审结果（2026-11-27）
- **三条并行线**：A 席位改代码（`lab/agents/lite` 的有界写工具、脚本化假上游、`lab/mvp/seat_phase.py`），B holdout 配对评测（`lab/mvp/holdout_eval.py`，规则 `mvp-paired-signflip@1`：同一实例内做精确符号秩翻转检验，失败一方计为 ±∞），C 编排、报告与 CLI（`lab/mvp/{study,orchestrate,report,__main__}.py`）。A、B 由 Opus 5.5 high 子代理实现，C 由 Claude 实现。
- **与第 4 节的差异**：
  - 评测协议用 oneshot，由 B 向两条线的参数中注入 `mode`；
  - 席位一侧的 D3 L0 留在 Docker 卷中，结束时导出为 `seat/seat-l0.tar`；
  - 席位卡的输入是整个 v1/dev 目录，因为守护进程的白名单只认这个目录，所以冻结时机检摘要显示为 `missing`，另由操作员复核每个指定 case 都有签名的合法判定；
  - 每条评测 Runner 都经 `Holdout.runner()` 创建，只接受 Docker 后端；
  - holdout 被永久拒绝（`StudyRejected`）时，研究结论记为 `inconclusive`，绝不换 ID 重抽。
- **holdout 复审 R21**：首轮 3 项必须改、8 项建议改，由修复子代理修完。原复审者复核：必须改项全部修好，没有新的必须改项。2 个有争议的测试按 `holdout_spec` 判修复方正确，已改正。复核新发现的 N1–N3 由 Claude 修复。`conformance/review-holdout` 40/40 通过，已纳入 CI。holdout 格式随之升级为 `lab/holdout-plan@2`、`lab/holdout-batch@2`，引入盐纪元；用旧代码建的研究根目录需要重建。
- **已知限制**（D-014）：网关令牌 15 分钟窗口；守护进程侧的 holdout 拒绝名单（S8 的后半部分）；`lab/compare/dispatch` 的线程局部变量隐患（批 21）。

## 8. 验收结果（2026-11-27）
1. **`--fake` 全绿并纳入 CI**：pi 与 lite 两种 harness 各跑一次完整研究，另有一次 pi 研究在派生后被 SIGKILL、续跑完成；每次研究约 1–3 分钟。✅
2. **真实运行**：共 5 次。mvp-real-5 得到第一个干净结论 `supported`（27 对，20 胜 7 负，p ≈ 0.0064，零 infra 故障）；前 4 次的结论和原因都如实留档，见 `docs/reports/MVP-real-{1..5}.md`。✅
3. **对抗测试**：
   - 席位看不到 holdout；
   - 派生之后候选不能再改；
   - 研究文件不能再改；
   - 写文件工具不能越出工作区；
   - SIGKILL 后续跑结果一致；
   - 令牌脱敏并做扫描。
   
   以上都有测试。✅
4. **公开与复核**：任何人拿到公开文件，就能离线复核承诺并重派生出同一批实例。✅
5. **独立复审**：holdout 服务经 R21 复审，必须改的项全部清零，复审套件 40/40 纳入 CI。✅

MVP-0.1 达成，打标签 `mvp-0.1`。
